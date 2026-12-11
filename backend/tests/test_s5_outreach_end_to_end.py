"""
Team B Sprint 5: outreach and human review, validated end to end.

Each test follows customers through the real pieces of the Sprint 5 flow:
simulated Meta events go through the real webhook handler, and the
operator side goes through the real main.py HTTP routes (GET /outreach,
the /outreach/* actions and /send-whatsapp). No outreach logic is added
here; these tests only check that the integrated flow keeps the Sprint 4
rules and never sends anything without an operator.

The WhatsApp bridge is replaced by a mock, so a "send" here only means the
operator called /send-whatsapp. The outreach clock is moved forward with a
patched datetime so cooldown and the attempt limit can be checked without
waiting.

Run from the backend directory:
    cd ~/outlook-ai/backend
    python3 -m unittest discover -s tests -p "test_s5_outreach_end_to_end.py" -v
"""

import base64
import http.client
import itertools
import json
import sqlite3
import threading
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

from test_outreach_candidates import OutreachCandidateTestCase
from outreach_sample_profiles import (
    LEADERSHIP_TEXT,
    OPT_OUT_TEXT,
    PATIENT_SAFETY_TEXT,
    PRICE_TEXT,
    SURVEY_TEXT,
    _seed_legacy_customer,
    send_meta_event,
)
from test_s5_outreach_review import windows_main

import outreach_candidates  # noqa: E402


class _Clock(datetime):
    """Stands in for datetime inside outreach_candidates so tests can move time."""

    current = None

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)


class EndToEndTestCase(OutreachCandidateTestCase):
    # Starts in the past so customer replies after moving the clock are
    # never future Meta timestamps.
    CLOCK_DAYS_BACK = 60

    def setUp(self):
        super().setUp()
        start = (datetime.now(timezone.utc).replace(microsecond=0)
                 - timedelta(days=self.CLOCK_DAYS_BACK))
        _Clock.current = start
        self._message_ids = itertools.count(1)
        self.bridge = mock.Mock(side_effect=lambda to, text: {"id": f"wamid.out-{to}"})

        for target, name, value in (
            (outreach_candidates, "datetime", _Clock),
            (windows_main, "DB_PATH", self.db_path),
            (windows_main, "log_event", mock.Mock()),
            (windows_main, "send_to_bridge", self.bridge),
            (windows_main, "send_file_to_bridge",
             mock.Mock(side_effect=AssertionError("file send attempted"))),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), windows_main.Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    # Customer side

    def customer_writes(self, wa_id, text, days_ago=0):
        sent_at = _Clock.current - timedelta(days=days_ago)
        send_meta_event(self.db_path, wa_id, text, sent_at,
                        f"wamid.in-{wa_id}-{next(self._message_ids)}")

    def advance(self, days=0, minutes=0):
        _Clock.current += timedelta(days=days, minutes=minutes)

    # Operator side

    def request(self, method, path, payload=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_address[1], timeout=10
        )
        try:
            body = json.dumps(payload) if payload is not None else None
            connection.request(method, path, body=body,
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, json.loads(response.read().decode("utf-8"))
        finally:
            connection.close()

    def outreach(self, chat_id):
        status, body = self.request("GET", "/outreach")
        self.assertEqual(status, 200)
        results = {r["chat_id"]: r for r in body["results"]}
        return results[chat_id]

    def action(self, name, chat_id, **extra):
        return self.request("POST", f"/outreach/{name}", {"chat_id": chat_id, **extra})

    def operator_sends(self, chat_id, text):
        status, body = self.request("POST", "/send-whatsapp", {"chat_id": chat_id, "message": text})
        self.assertEqual(status, 200, body)
        return body

    def send_approved_outreach(self, chat_id):
        """The backend records the attempt itself when the send goes out."""
        body = self.operator_sends(chat_id, "Saludos, ¿seguimos en contacto sobre la capacitación?")
        self.assertEqual(body["outreach"], "outreach")
        return self.outreach(chat_id)

    def codes(self, result):
        return [reason["code"] for reason in result["exclusion_reasons"]]

    def do_not_contact(self, chat_id):
        with closing(sqlite3.connect(self.db_path)) as connection:
            return connection.execute(
                "SELECT do_not_contact FROM customer_profiles WHERE chat_id = ?", (chat_id,)
            ).fetchone()[0]


class EligibleCustomerFlowTests(EndToEndTestCase):
    WA_ID = "15550201001"

    def setUp(self):
        super().setUp()
        self.customer_writes(self.WA_ID, LEADERSHIP_TEXT, days_ago=120)

    def test_inbound_meta_message_makes_a_candidate(self):
        result = self.outreach(self.WA_ID)
        self.assertTrue(result["is_candidate"], result["exclusion_reasons"])
        self.assertEqual(result["days_inactive"], 120)
        self.assertEqual(result["last_inbound_at"],
                         (_Clock.current - timedelta(days=120)).isoformat())
        self.assertEqual(result["eligible_categories"], ["Training"])
        self.assertFalse(result["operator_approved"])

    def test_operator_can_review_before_any_send(self):
        self.assertTrue(self.outreach(self.WA_ID)["is_candidate"])

        status, body = self.request("GET", "/messages")
        self.assertEqual(status, 200)
        chat = [m for m in body["messages"] if m["chat_id"] == self.WA_ID]
        self.assertEqual([m["message"] for m in chat], [LEADERSHIP_TEXT])
        self.assertEqual(chat[0]["direction"], "inbound")
        self.bridge.assert_not_called()

    def test_approve_send_and_cooldown(self):
        status, body = self.action("approve", self.WA_ID)
        self.assertEqual(status, 200)
        self.assertTrue(body["result"]["operator_approved"])
        self.bridge.assert_not_called()

        result = self.send_approved_outreach(self.WA_ID)
        self.bridge.assert_called_once()
        self.assertEqual(result["outreach_attempt_count"], 1)
        self.assertIn("COOLDOWN_ACTIVE", self.codes(result))
        self.assertFalse(result["operator_approved"])

        # A second send right away doesn't count as another attempt.
        status, body = self.action("sent", self.WA_ID)
        self.assertEqual((status, body["error"]), (400, "not_approved"))

        self.advance(6)
        self.assertIn("COOLDOWN_ACTIVE", self.codes(self.outreach(self.WA_ID)))

        self.advance(2)
        result = self.outreach(self.WA_ID)
        self.assertTrue(result["is_candidate"], result["exclusion_reasons"])
        self.assertFalse(result["operator_approved"])
        self.assertEqual(result["outreach_attempt_count"], 1)

    def test_outbound_messages_do_not_reset_inactivity(self):
        self.operator_sends(self.WA_ID, "Respuesta de prueba del operador")
        result = self.outreach(self.WA_ID)
        self.assertEqual(result["days_inactive"], 120)
        self.assertTrue(result["is_candidate"])
        # A regular reply is not an outreach attempt.
        self.assertEqual(result["outreach_attempt_count"], 0)

        self.action("approve", self.WA_ID)
        result = self.send_approved_outreach(self.WA_ID)
        self.assertEqual(result["days_inactive"], 120)

        self.advance(8)
        self.assertEqual(self.outreach(self.WA_ID)["days_inactive"], 128)

    def test_customer_reply_ends_the_sequence(self):
        self.action("approve", self.WA_ID)
        self.send_approved_outreach(self.WA_ID)

        self.advance(2)
        self.customer_writes(self.WA_ID, "Sí, nos interesa. ¿Hay fechas?")
        result = self.outreach(self.WA_ID)
        self.assertFalse(result["is_candidate"])
        self.assertEqual(result["days_inactive"], 0)
        self.assertIn("CUSTOMER_ENGAGED", self.codes(result))
        self.assertIn("TOO_RECENT", self.codes(result))

        status, body = self.action("approve", self.WA_ID)
        self.assertEqual((status, body["error"]), (400, "not_a_candidate"))

    def test_new_customer_message_cancels_an_approval(self):
        self.action("approve", self.WA_ID)
        self.advance(1)
        self.customer_writes(self.WA_ID, "Gracias")

        result = self.outreach(self.WA_ID)
        self.assertFalse(result["is_candidate"])
        self.assertFalse(result["operator_approved"])
        self.assertEqual(self.codes(result), ["TOO_RECENT"])

        status, body = self.action("sent", self.WA_ID)
        self.assertEqual((status, body["error"]), (400, "not_approved"))

    def test_attempt_limit_after_three_approved_sends(self):
        for attempt in (1, 2, 3):
            status, body = self.action("approve", self.WA_ID)
            self.assertEqual(status, 200, f"attempt {attempt}: {body}")
            result = self.send_approved_outreach(self.WA_ID)
            self.assertEqual(result["outreach_attempt_count"], attempt)
            self.advance(8)

        result = self.outreach(self.WA_ID)
        self.assertFalse(result["is_candidate"])
        self.assertEqual(self.codes(result), ["ATTEMPT_CAP_REACHED"])
        self.assertEqual(self.bridge.call_count, 3)

        status, body = self.action("approve", self.WA_ID)
        self.assertEqual((status, body["error"]), (400, "not_a_candidate"))


class IneligibleCustomerFlowTests(EndToEndTestCase):
    def test_opted_out_customer_is_blocked(self):
        wa_id = "15550202001"
        self.customer_writes(wa_id, PATIENT_SAFETY_TEXT, days_ago=300)
        self.customer_writes(wa_id, OPT_OUT_TEXT, days_ago=150)

        result = self.outreach(wa_id)
        self.assertFalse(result["is_candidate"])
        self.assertIn("DO_NOT_CONTACT", self.codes(result))
        self.assertEqual(self.do_not_contact(wa_id), 1)

        status, body = self.action("approve", wa_id)
        self.assertEqual((status, body["error"]), (400, "not_a_candidate"))
        status, body = self.action("sent", wa_id)
        self.assertEqual((status, body["error"]), (400, "not_approved"))
        self.bridge.assert_not_called()

    def test_opt_out_after_approval_blocks_the_attempt(self):
        wa_id = "15550202002"
        self.customer_writes(wa_id, LEADERSHIP_TEXT, days_ago=120)
        self.action("approve", wa_id)

        self.advance(1)
        self.customer_writes(wa_id, OPT_OUT_TEXT)
        result = self.outreach(wa_id)
        self.assertIn("DO_NOT_CONTACT", self.codes(result))
        self.assertFalse(result["operator_approved"])

        status, body = self.action("sent", wa_id)
        self.assertEqual((status, body["error"]), (400, "not_approved"))

    def test_recent_and_unclear_customers_keep_their_reasons(self):
        self.customer_writes("15550202003", SURVEY_TEXT, days_ago=10)
        self.customer_writes("15550202004", PRICE_TEXT, days_ago=150)

        recent = self.outreach("15550202003")
        self.assertEqual(self.codes(recent), ["TOO_RECENT"])
        self.assertEqual(recent["days_inactive"], 10)

        unclear = self.outreach("15550202004")
        self.assertEqual(self.codes(unclear), ["INSUFFICIENT_TOPIC_CLARITY"])

        # Time alone makes the recent customer eligible, with the same profile.
        self.advance(80)
        recent = self.outreach("15550202003")
        self.assertTrue(recent["is_candidate"], recent["exclusion_reasons"])
        self.assertEqual(recent["eligible_categories"], ["Research"])

    def test_operator_rejection_blocks_until_restored(self):
        wa_id = "15550202005"
        self.customer_writes(wa_id, LEADERSHIP_TEXT, days_ago=120)

        status, _ = self.action("reject", wa_id, note="Motivo ficticio de rechazo")
        self.assertEqual(status, 200)
        result = self.outreach(wa_id)
        self.assertEqual(self.codes(result), ["OPERATOR_REJECTED"])
        self.assertEqual(result["operator_rejection_note"], "Motivo ficticio de rechazo")
        self.assertEqual(self.do_not_contact(wa_id), 0)

        status, body = self.action("approve", wa_id)
        self.assertEqual((status, body["error"]), (400, "not_a_candidate"))
        status, body = self.action("sent", wa_id)
        self.assertEqual((status, body["error"]), (400, "not_approved"))

        status, _ = self.action("restore", wa_id)
        self.assertEqual(status, 200)
        self.assertTrue(self.outreach(wa_id)["is_candidate"])
        self.bridge.assert_not_called()

    def test_rejection_stays_after_new_customer_activity(self):
        wa_id = "15550202006"
        self.customer_writes(wa_id, LEADERSHIP_TEXT, days_ago=300)
        self.action("reject", wa_id)

        self.customer_writes(wa_id, "Gracias", days_ago=100)
        result = self.outreach(wa_id)
        self.assertEqual(result["days_inactive"], 100)
        self.assertEqual(self.codes(result), ["OPERATOR_REJECTED"])


class SharedChatIdAndIsolationTests(EndToEndTestCase):
    def test_legacy_chat_id_is_used_through_the_whole_flow(self):
        wa_id = "15550203001"
        legacy_chat_id = f"{wa_id}@c.us"
        _seed_legacy_customer(self.db_path, legacy_chat_id, LEADERSHIP_TEXT,
                              _Clock.current - timedelta(days=300))
        self.customer_writes(wa_id, "Gracias", days_ago=150)

        status, body = self.request("GET", "/outreach")
        chat_ids = [r["chat_id"] for r in body["results"]]
        self.assertEqual(chat_ids, [legacy_chat_id])

        result = self.outreach(legacy_chat_id)
        self.assertTrue(result["is_candidate"], result["exclusion_reasons"])
        self.assertEqual(result["days_inactive"], 150)

        self.action("approve", legacy_chat_id)
        result = self.send_approved_outreach(legacy_chat_id)
        self.assertEqual(result["outreach_attempt_count"], 1)
        self.assertEqual(self.bridge.call_args.args[0], legacy_chat_id)

    def test_customers_stay_isolated(self):
        first, second = "15550203002", "15550203003"
        self.customer_writes(first, LEADERSHIP_TEXT, days_ago=120)
        self.customer_writes(second, SURVEY_TEXT, days_ago=200)

        self.action("approve", first)
        self.assertFalse(self.outreach(second)["operator_approved"])

        self.send_approved_outreach(first)
        other = self.outreach(second)
        self.assertTrue(other["is_candidate"])
        self.assertEqual(other["outreach_attempt_count"], 0)
        self.assertIsNone(other["last_outreach_sent_at"])

        self.action("reject", second)
        self.customer_writes(second, "Gracias")
        result = self.outreach(first)
        self.assertEqual(result["outreach_attempt_count"], 1)
        self.assertEqual(result["days_inactive"], 120)
        self.assertNotIn("OPERATOR_REJECTED", self.codes(result))


class HumanApprovalTests(EndToEndTestCase):
    def test_nothing_is_sent_without_the_operator(self):
        self.customer_writes("15550204001", LEADERSHIP_TEXT, days_ago=120)
        self.customer_writes("15550204002", OPT_OUT_TEXT, days_ago=120)
        self.request("GET", "/outreach")
        self.action("approve", "15550204001")
        self.action("reject", "15550204002")
        self.action("restore", "15550204002")
        self.advance(30)
        self.request("GET", "/outreach")

        self.bridge.assert_not_called()
        with closing(sqlite3.connect(self.db_path)) as connection:
            outbound = connection.execute(
                "SELECT COUNT(*) FROM messages WHERE direction = 'outbound'"
            ).fetchone()[0]
        self.assertEqual(outbound, 0)

    def test_send_only_counts_as_outreach_after_approval(self):
        wa_id = "15550204003"
        self.customer_writes(wa_id, LEADERSHIP_TEXT, days_ago=120)

        self.operator_sends(wa_id, "Saludos")
        status, body = self.action("sent", wa_id)
        self.assertEqual((status, body["error"]), (400, "not_approved"))
        self.assertEqual(self.outreach(wa_id)["outreach_attempt_count"], 0)

        self.action("approve", wa_id)
        self.assertEqual(self.send_approved_outreach(wa_id)["outreach_attempt_count"], 1)


class BackendSendGuardTests(EndToEndTestCase):
    """
    The send routes enforce the outreach rules themselves. These call
    /send-whatsapp directly, the way a client that skipped the UI check would.
    """

    WA_ID = "15550206001"

    def setUp(self):
        super().setUp()
        self.customer_writes(self.WA_ID, LEADERSHIP_TEXT, days_ago=120)
        self.file_bridge = mock.Mock(return_value={"id": "wamid.file-out"})
        patcher = mock.patch.object(windows_main, "send_file_to_bridge", self.file_bridge)
        patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, chat_id=WA_ID):
        return self.request("POST", "/send-whatsapp", {"chat_id": chat_id, "message": "Saludos"})

    def send_file(self, chat_id=WA_ID):
        return self.request("POST", "/send-whatsapp-file", {
            "chat_id": chat_id, "file_name": "info.txt", "caption": "Info",
            "file_b64": base64.b64encode(b"info").decode("ascii"),
        })

    def assertBlocked(self, response, error):
        status, body = response
        self.assertEqual((status, body.get("error")), (403, error), body)

    def test_outreach_send_is_recorded_by_the_backend(self):
        self.action("approve", self.WA_ID)
        status, body = self.send()
        self.assertEqual((status, body["outreach"]), (200, "outreach"))
        result = self.outreach(self.WA_ID)
        self.assertEqual(result["outreach_attempt_count"], 1)
        self.assertFalse(result["operator_approved"])

    def test_approval_from_before_the_lock_column_still_counts(self):
        self.action("approve", self.WA_ID)
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            connection.execute("UPDATE customer_outreach_state SET outreach_locked_at = NULL")

        status, body = self.send()
        self.assertEqual((status, body["outreach"]), (200, "outreach"))
        self.assertEqual(self.outreach(self.WA_ID)["outreach_attempt_count"], 1)
        self.advance(minutes=16)
        self.assertBlocked(self.send(), "outreach_awaiting_reply")

    def test_follow_up_window_is_enforced(self):
        self.action("approve", self.WA_ID)
        self.send()

        self.advance(minutes=14)
        status, body = self.send()
        self.assertEqual((status, body["outreach"]), (200, "follow_up"))
        self.assertEqual(self.outreach(self.WA_ID)["outreach_attempt_count"], 1)

        self.advance(minutes=2)
        self.assertBlocked(self.send(), "outreach_awaiting_reply")
        self.assertEqual(self.bridge.call_count, 2)

        self.customer_writes(self.WA_ID, "Gracias, deseo participar")
        status, body = self.send()
        self.assertEqual((status, body["outreach"]), (200, "regular"))

    def test_revoked_approval_blocks_until_a_new_one(self):
        self.action("approve", self.WA_ID)
        self.action("reject", self.WA_ID)
        self.assertBlocked(self.send(), "outreach_approval_expired")
        self.assertBlocked(self.send(), "outreach_approval_expired")

        self.action("restore", self.WA_ID)
        self.assertBlocked(self.send(), "outreach_approval_expired")

        self.action("approve", self.WA_ID)
        status, body = self.send()
        self.assertEqual((status, body["outreach"]), (200, "outreach"))
        self.assertEqual(self.bridge.call_count, 1)

    def test_window_cannot_override_a_rejection(self):
        self.action("approve", self.WA_ID)
        self.send()
        self.action("reject", self.WA_ID)
        self.advance(minutes=1)
        self.assertBlocked(self.send(), "outreach_approval_expired")
        self.assertEqual(self.bridge.call_count, 1)

    def test_opt_out_blocks_every_send(self):
        self.action("approve", self.WA_ID)
        self.send()
        self.advance(minutes=1)
        self.customer_writes(self.WA_ID, OPT_OUT_TEXT)

        # Inside the window and after the customer wrote: still blocked.
        self.assertBlocked(self.send(), "outreach_customer_opted_out")
        self.assertBlocked(self.send_file(), "outreach_customer_opted_out")
        self.advance(days=30)
        self.assertBlocked(self.send(), "outreach_customer_opted_out")
        self.assertEqual(self.bridge.call_count, 1)
        self.file_bridge.assert_not_called()

    def test_opt_out_after_approval_blocks_before_any_send(self):
        self.action("approve", self.WA_ID)
        self.advance(minutes=1)
        self.customer_writes(self.WA_ID, OPT_OUT_TEXT)
        self.assertBlocked(self.send(), "outreach_customer_opted_out")
        self.bridge.assert_not_called()

    def test_failed_send_undoes_the_attempt(self):
        self.action("approve", self.WA_ID)
        self.bridge.side_effect = RuntimeError("bridge offline")
        status, _ = self.send()
        self.assertEqual(status, 502)

        result = self.outreach(self.WA_ID)
        self.assertEqual(result["outreach_attempt_count"], 0)
        self.assertTrue(result["operator_approved"])

        self.bridge.side_effect = lambda to, text: {"id": "wamid.retry"}
        status, body = self.send()
        self.assertEqual((status, body["outreach"]), (200, "outreach"))
        self.assertEqual(self.outreach(self.WA_ID)["outreach_attempt_count"], 1)

    def test_attachments_follow_the_same_rules(self):
        self.action("approve", self.WA_ID)
        status, body = self.send_file()
        self.assertEqual((status, body["outreach"]), (200, "outreach"))
        self.assertEqual(self.outreach(self.WA_ID)["outreach_attempt_count"], 1)

        status, body = self.send_file()
        self.assertEqual((status, body["outreach"]), (200, "follow_up"))
        self.advance(minutes=16)
        self.assertBlocked(self.send_file(), "outreach_awaiting_reply")
        self.assertEqual(self.file_bridge.call_count, 2)

    def test_failed_attachment_undoes_the_attempt(self):
        self.action("approve", self.WA_ID)
        self.file_bridge.side_effect = RuntimeError("bridge offline")
        status, _ = self.send_file()
        self.assertEqual(status, 502)
        self.assertEqual(self.outreach(self.WA_ID)["outreach_attempt_count"], 0)
        self.assertTrue(self.outreach(self.WA_ID)["operator_approved"])

    def test_chats_outside_outreach_send_as_before(self):
        self.customer_writes("15550206002", "Saludos, tengo una consulta", days_ago=2)
        for _ in range(3):
            status, body = self.send("15550206002")
            self.assertEqual((status, body["outreach"]), (200, "regular"))
        # A candidate nobody approved is a normal chat too.
        status, body = self.send()
        self.assertEqual((status, body["outreach"]), (200, "regular"))
        self.assertEqual(self.outreach(self.WA_ID)["outreach_attempt_count"], 0)


class MetaProviderCompatibilityTests(EndToEndTestCase):
    """The same flow with the Meta provider on and the Meta API mocked."""

    # Meta's 24-hour reply window is checked against the real time.
    CLOCK_DAYS_BACK = 0

    def setUp(self):
        super().setUp()
        self.meta = mock.Mock(return_value={"ok": True, "id": "wamid.meta-out", "status": "accepted"})
        for name, value in (
            ("WHATSAPP_PROVIDER", "meta"),
            ("meta_configured", mock.Mock(return_value=True)),
            ("send_meta_text", self.meta),
        ):
            patcher = mock.patch.object(windows_main, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def meta_reply(self, chat_id, text="Gracias por su consulta"):
        return self.request("POST", "/send-whatsapp", {
            "chat_id": chat_id,
            "message": text,
            "request_id": f"outreach-e2e-{next(self._message_ids):06d}",
        })

    def test_free_text_cannot_be_used_for_outreach(self):
        wa_id = "15550205001"
        self.customer_writes(wa_id, LEADERSHIP_TEXT, days_ago=120)
        status, _ = self.action("approve", wa_id)
        self.assertEqual(status, 200)

        status, body = self.meta_reply(wa_id, "Saludos, ¿seguimos en contacto?")
        self.assertEqual((status, body["error"]), (403, "meta_template_required"))
        self.meta.assert_not_called()
        self.bridge.assert_not_called()

        # Nothing was used up, so the approval is still there.
        result = self.outreach(wa_id)
        self.assertTrue(result["operator_approved"])
        self.assertEqual(result["outreach_attempt_count"], 0)

    def test_reply_after_customer_writes_keeps_outreach_timing(self):
        wa_id = "15550205002"
        self.customer_writes(wa_id, LEADERSHIP_TEXT, days_ago=120)
        self.customer_writes(wa_id, "Saludos, ¿tienen cursos este mes?")

        status, body = self.meta_reply(wa_id)
        self.assertEqual(status, 200, body)
        self.meta.assert_called_once()

        result = self.outreach(wa_id)
        self.assertEqual(result["days_inactive"], 0)
        self.assertEqual(result["outreach_attempt_count"], 0)
        self.assertEqual(self.codes(result), ["TOO_RECENT"])

        # The Meta reply doesn't count as customer activity.
        self.advance(100)
        result = self.outreach(wa_id)
        self.assertEqual(result["days_inactive"], 100)
        self.assertTrue(result["is_candidate"], result["exclusion_reasons"])

    def test_follow_up_window_cannot_override_the_24_hour_rule(self):
        wa_id = "15550205004"
        self.customer_writes(wa_id, LEADERSHIP_TEXT, days_ago=120)
        self.action("approve", wa_id)
        # Stands in for an outreach message that already went out.
        status, _ = self.action("sent", wa_id)
        self.assertEqual(status, 200)

        self.advance(minutes=1)
        status, body = self.meta_reply(wa_id)
        self.assertEqual(body["error"], "meta_template_required")
        self.assertNotEqual(status, 200)
        self.meta.assert_not_called()

    def test_revoked_approval_is_blocked_before_meta(self):
        wa_id = "15550205005"
        self.customer_writes(wa_id, LEADERSHIP_TEXT, days_ago=120)
        self.action("approve", wa_id)
        self.action("reject", wa_id)

        status, body = self.meta_reply(wa_id)
        self.assertEqual((status, body["error"]), (403, "outreach_approval_expired"))
        self.meta.assert_not_called()

    def test_opt_out_after_outreach_is_blocked_in_meta_too(self):
        wa_id = "15550205006"
        self.customer_writes(wa_id, LEADERSHIP_TEXT, days_ago=120)
        self.action("approve", wa_id)
        self.action("sent", wa_id)
        self.advance(minutes=1)
        self.customer_writes(wa_id, OPT_OUT_TEXT)

        status, body = self.meta_reply(wa_id)
        self.assertEqual((status, body["error"]), (403, "outreach_customer_opted_out"))
        self.meta.assert_not_called()

    def test_opted_out_customer_is_refused_by_both(self):
        wa_id = "15550205003"
        self.customer_writes(wa_id, PATIENT_SAFETY_TEXT, days_ago=120)
        self.customer_writes(wa_id, OPT_OUT_TEXT)

        status, body = self.meta_reply(wa_id)
        self.assertEqual((status, body["error"]), (400, "meta_customer_opted_out"))
        self.meta.assert_not_called()
        self.assertIn("DO_NOT_CONTACT", self.codes(self.outreach(wa_id)))


if __name__ == "__main__":
    unittest.main()
