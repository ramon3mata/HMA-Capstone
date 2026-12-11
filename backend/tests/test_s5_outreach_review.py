"""
Team B Sprint 5: outreach candidates in the operator review flow.

Covers the operator actions behind the outreach screen: approve, reject,
restore, and recording that an approved outreach message was sent. The
Sprint 4 rules are not changed here; these tests check that operator
decisions work on top of them and never override them.

Every test uses its own temporary database built with the real
ensure_database() schema. Nothing is sent and the real database is never
opened.

Run from the backend directory:
    cd ~/outlook-ai/backend
    python3 -m unittest discover -s tests -p "test_s5_outreach_review.py" -v
"""

import http.client
import importlib.util
import json
import os
import sqlite3
import sys
import threading
import types
import unittest
from contextlib import closing
from datetime import timedelta
from http.server import ThreadingHTTPServer
from unittest import mock

from test_outreach_candidates import (
    _CLIENT_BACKEND,
    _SAFE_DATA_DIR,
    NOW,
    OutreachCandidateTestCase,
    _dump,
    meta_event,
    seed_profile,
)

from outreach_candidates import (  # noqa: E402
    approve_outreach_candidate,
    record_inbound_activity,
    record_outreach_sent,
    reject_outreach_candidate,
    restore_outreach_candidate,
    select_outreach_candidates,
)


class OutreachReviewTestCase(OutreachCandidateTestCase):
    def result(self, chat_id="c1", now=NOW):
        results = {r["chat_id"]: r for r in select_outreach_candidates(self.db_path, now=now)}
        return results[chat_id]

    def codes(self, result):
        return [reason["code"] for reason in result["exclusion_reasons"]]

    def do_not_contact(self, chat_id="c1"):
        with closing(sqlite3.connect(self.db_path)) as connection:
            return connection.execute(
                "SELECT do_not_contact FROM customer_profiles WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()[0]


class ApproveTests(OutreachReviewTestCase):
    def test_candidate_can_be_approved(self):
        seed_profile(self.db_path, "c1")
        result = approve_outreach_candidate(self.db_path, "c1", now=NOW)
        self.assertTrue(result["is_candidate"])
        self.assertTrue(result["operator_approved"])
        self.assertIsNotNone(result["approved_at"])

    def test_profile_without_outreach_row_can_be_approved(self):
        seed_profile(self.db_path, "c1", legacy_inbound=True)
        self.assertTrue(approve_outreach_candidate(self.db_path, "c1", now=NOW)["operator_approved"])

    def test_non_candidate_cannot_be_approved(self):
        seed_profile(self.db_path, "c1", last_inbound_days_ago=10)
        before = _dump(self.db_path)
        with self.assertRaisesRegex(ValueError, "not_a_candidate"):
            approve_outreach_candidate(self.db_path, "c1", now=NOW)
        self.assertEqual(_dump(self.db_path), before)

    def test_opted_out_customer_cannot_be_approved(self):
        seed_profile(self.db_path, "c1", do_not_contact=True)
        with self.assertRaisesRegex(ValueError, "not_a_candidate"):
            approve_outreach_candidate(self.db_path, "c1", now=NOW)

    def test_unknown_customer_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "profile_not_found"):
            approve_outreach_candidate(self.db_path, "nobody", now=NOW)

    def test_approval_does_not_override_rules(self):
        seed_profile(self.db_path, "c1")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        # Approved, then flagged for review: the rules win and the approval
        # stops counting.
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            connection.execute("UPDATE customer_outreach_state SET manual_review = 1")
        result = self.result()
        self.assertFalse(result["is_candidate"])
        self.assertFalse(result["operator_approved"])
        self.assertIn("MANUAL_REVIEW", self.codes(result))

    def test_new_inbound_message_cancels_approval(self):
        seed_profile(self.db_path, "c1")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        record_inbound_activity(self.db_path, meta_event("c1", NOW + timedelta(hours=1)))
        result = self.result(now=NOW + timedelta(hours=2))
        self.assertFalse(result["operator_approved"])
        self.assertIn("TOO_RECENT", self.codes(result))

    def test_approval_is_per_customer(self):
        seed_profile(self.db_path, "c1")
        seed_profile(self.db_path, "c2")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        self.assertTrue(self.result("c1")["operator_approved"])
        self.assertFalse(self.result("c2")["operator_approved"])


class RejectAndRestoreTests(OutreachReviewTestCase):
    def test_reject_excludes_with_operator_reason(self):
        seed_profile(self.db_path, "c1")
        result = reject_outreach_candidate(self.db_path, "c1", note="Ya es cliente", now=NOW)
        self.assertFalse(result["is_candidate"])
        self.assertEqual(self.codes(result), ["OPERATOR_REJECTED"])
        self.assertEqual(result["operator_rejection_note"], "Ya es cliente")
        self.assertIsNotNone(result["operator_rejected_at"])

    def test_reject_is_not_an_opt_out(self):
        seed_profile(self.db_path, "c1")
        reject_outreach_candidate(self.db_path, "c1", now=NOW)
        self.assertEqual(self.do_not_contact(), 0)
        self.assertNotIn("DO_NOT_CONTACT", self.codes(self.result()))

    def test_reject_clears_approval(self):
        seed_profile(self.db_path, "c1")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        reject_outreach_candidate(self.db_path, "c1", now=NOW)
        restore_outreach_candidate(self.db_path, "c1", now=NOW)
        # Back to review, not straight back to approved.
        result = self.result()
        self.assertTrue(result["is_candidate"])
        self.assertFalse(result["operator_approved"])

    def test_restore_makes_customer_eligible_again(self):
        seed_profile(self.db_path, "c1")
        reject_outreach_candidate(self.db_path, "c1", note="x", now=NOW)
        result = restore_outreach_candidate(self.db_path, "c1", now=NOW)
        self.assertTrue(result["is_candidate"])
        self.assertIsNone(result["operator_rejection_note"])

    def test_restore_keeps_other_exclusions(self):
        seed_profile(self.db_path, "c1", do_not_contact=True)
        reject_outreach_candidate(self.db_path, "c1", now=NOW)
        result = restore_outreach_candidate(self.db_path, "c1", now=NOW)
        self.assertEqual(self.codes(result), ["DO_NOT_CONTACT"])
        self.assertEqual(self.do_not_contact(), 1)

    def test_restore_requires_a_rejection(self):
        seed_profile(self.db_path, "c1")
        with self.assertRaisesRegex(ValueError, "not_rejected"):
            restore_outreach_candidate(self.db_path, "c1", now=NOW)


class RecordSentTests(OutreachReviewTestCase):
    def test_send_requires_approval(self):
        seed_profile(self.db_path, "c1")
        with self.assertRaisesRegex(ValueError, "not_approved"):
            record_outreach_sent(self.db_path, "c1", now=NOW)

    def test_send_records_attempt_and_starts_cooldown(self):
        seed_profile(self.db_path, "c1")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        result = record_outreach_sent(self.db_path, "c1", now=NOW)
        self.assertEqual(result["outreach_attempt_count"], 1)
        self.assertEqual(result["outreach_status"], "CONTACTED")
        self.assertIsNotNone(result["last_outreach_sent_at"])
        self.assertFalse(result["operator_approved"])
        self.assertIn("COOLDOWN_ACTIVE", self.codes(result))

    def test_second_send_without_new_approval_is_refused(self):
        seed_profile(self.db_path, "c1")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        record_outreach_sent(self.db_path, "c1", now=NOW)
        with self.assertRaisesRegex(ValueError, "not_approved"):
            record_outreach_sent(self.db_path, "c1", now=NOW + timedelta(minutes=1))
        self.assertEqual(self.result()["outreach_attempt_count"], 1)

    def test_customer_returns_for_review_after_cooldown(self):
        seed_profile(self.db_path, "c1")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        record_outreach_sent(self.db_path, "c1", now=NOW)
        self.assertFalse(self.result(now=NOW + timedelta(days=6))["is_candidate"])
        result = self.result(now=NOW + timedelta(days=7))
        self.assertTrue(result["is_candidate"])
        self.assertFalse(result["operator_approved"])

    def test_reply_after_outreach_ends_sequence(self):
        seed_profile(self.db_path, "c1")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        record_outreach_sent(self.db_path, "c1", now=NOW)
        record_inbound_activity(self.db_path, meta_event("c1", NOW + timedelta(days=1)))
        result = self.result(now=NOW + timedelta(days=10))
        self.assertIn("CUSTOMER_ENGAGED", self.codes(result))

    def test_attempt_cap_after_third_send(self):
        seed_profile(self.db_path, "c1", last_inbound_days_ago=150)
        when = NOW
        for _ in range(3):
            approve_outreach_candidate(self.db_path, "c1", now=when)
            record_outreach_sent(self.db_path, "c1", now=when)
            when += timedelta(days=7)
        result = self.result(now=when)
        self.assertEqual(result["outreach_attempt_count"], 3)
        self.assertIn("ATTEMPT_CAP_REACHED", self.codes(result))
        with self.assertRaisesRegex(ValueError, "not_a_candidate"):
            approve_outreach_candidate(self.db_path, "c1", now=when)

    def test_outbound_message_never_resets_inactivity(self):
        seed_profile(self.db_path, "c1")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        record_outreach_sent(self.db_path, "c1", now=NOW)
        outbound = dict(meta_event("c1", NOW), direction="outbound")
        self.assertFalse(record_inbound_activity(self.db_path, outbound))
        self.assertEqual(self.result(now=NOW + timedelta(days=8))["days_inactive"], 158)

    def test_topic_defaults_to_profile_topics(self):
        seed_profile(self.db_path, "c1")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        record_outreach_sent(self.db_path, "c1", now=NOW)
        with closing(sqlite3.connect(self.db_path)) as connection:
            topic = connection.execute(
                "SELECT last_outreach_topic FROM customer_outreach_state"
            ).fetchone()[0]
        self.assertEqual(topic, "training.subject.patient_safety")

    def test_legacy_chat_id_works(self):
        chat_id = "15550100001@c.us"
        seed_profile(self.db_path, chat_id, legacy_inbound=True)
        approve_outreach_candidate(self.db_path, chat_id, now=NOW)
        result = record_outreach_sent(self.db_path, chat_id, now=NOW)
        self.assertEqual(result["chat_id"], chat_id)
        self.assertEqual(result["outreach_attempt_count"], 1)

    def test_send_only_changes_that_customer(self):
        seed_profile(self.db_path, "c1")
        seed_profile(self.db_path, "c2")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        approve_outreach_candidate(self.db_path, "c2", now=NOW)
        record_outreach_sent(self.db_path, "c1", now=NOW)
        other = self.result("c2")
        self.assertTrue(other["operator_approved"])
        self.assertEqual(other["outreach_attempt_count"], 0)


class SelectionStaysReadOnlyTests(OutreachReviewTestCase):
    def test_selection_with_operator_state_does_not_write(self):
        seed_profile(self.db_path, "c1")
        seed_profile(self.db_path, "c2")
        approve_outreach_candidate(self.db_path, "c1", now=NOW)
        reject_outreach_candidate(self.db_path, "c2", now=NOW)
        before = _dump(self.db_path)
        select_outreach_candidates(self.db_path, now=NOW + timedelta(days=30))
        self.assertEqual(_dump(self.db_path), before)

    def test_older_database_without_approval_column_still_loads(self):
        seed_profile(self.db_path, "c1")
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            connection.execute("ALTER TABLE customer_outreach_state DROP COLUMN operator_approved_at")
        result = self.result()
        self.assertTrue(result["is_candidate"])
        self.assertFalse(result["operator_approved"])


def _load_windows_main():
    """Load main.py without contacting Ollama or using the real data folder."""
    fake_ollama = types.ModuleType("ollama_service")
    fake_ollama.get_ollama_service = lambda: mock.Mock(available=False)
    original = sys.modules.get("ollama_service")
    sys.modules["ollama_service"] = fake_ollama

    try:
        with mock.patch.dict(os.environ, {"VALENTINA_DATA_DIR": _SAFE_DATA_DIR}):
            spec = importlib.util.spec_from_file_location(
                "windows_client_main_for_outreach_tests",
                _CLIENT_BACKEND / "main.py",
            )
            module = importlib.util.module_from_spec(spec)
            assert spec.loader is not None
            spec.loader.exec_module(module)
            return module
    finally:
        if original is None:
            sys.modules.pop("ollama_service", None)
        else:
            sys.modules["ollama_service"] = original


windows_main = _load_windows_main()


class OutreachRouteTests(OutreachReviewTestCase):
    """The real main.py Handler on a temporary port, with sending blocked."""

    def setUp(self):
        super().setUp()
        for name, value in (
            ("DB_PATH", self.db_path),
            ("log_event", mock.Mock()),
            ("send_to_bridge", mock.Mock(side_effect=AssertionError("send attempted"))),
            ("send_file_to_bridge", mock.Mock(side_effect=AssertionError("send attempted"))),
        ):
            patcher = mock.patch.object(windows_main, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), windows_main.Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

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

    def test_get_outreach_lists_every_profile(self):
        seed_profile(self.db_path, "c1")
        seed_profile(self.db_path, "c2", do_not_contact=True)
        status, body = self.request("GET", "/outreach")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        by_chat = {r["chat_id"]: r for r in body["results"]}
        self.assertTrue(by_chat["c1"]["is_candidate"])
        self.assertEqual(self.codes(by_chat["c2"]), ["DO_NOT_CONTACT"])

    def test_full_review_flow_over_http(self):
        seed_profile(self.db_path, "c1")
        status, body = self.request("POST", "/outreach/approve", {"chat_id": "c1"})
        self.assertEqual(status, 200)
        self.assertTrue(body["result"]["operator_approved"])

        status, body = self.request("POST", "/outreach/sent", {"chat_id": "c1"})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["outreach_attempt_count"], 1)
        self.assertIn("COOLDOWN_ACTIVE", self.codes(body["result"]))

    def test_reject_and_restore_over_http(self):
        seed_profile(self.db_path, "c1")
        status, body = self.request("POST", "/outreach/reject", {"chat_id": "c1", "note": "duplicado"})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["operator_rejection_note"], "duplicado")
        self.assertEqual(self.do_not_contact(), 0)

        status, body = self.request("POST", "/outreach/restore", {"chat_id": "c1"})
        self.assertEqual(status, 200)
        self.assertTrue(body["result"]["is_candidate"])

    def test_invalid_requests_return_400(self):
        seed_profile(self.db_path, "c1", last_inbound_days_ago=10)
        for path, payload, error in (
            ("/outreach/approve", {"chat_id": "c1"}, "not_a_candidate"),
            ("/outreach/sent", {"chat_id": "c1"}, "not_approved"),
            ("/outreach/restore", {"chat_id": "c1"}, "not_rejected"),
            ("/outreach/approve", {"chat_id": "nobody"}, "profile_not_found"),
            ("/outreach/reject", {}, "missing_chat_id"),
        ):
            status, body = self.request("POST", path, payload)
            self.assertEqual(status, 400, path)
            self.assertEqual(body, {"ok": False, "error": error})

    def test_routes_never_send_messages(self):
        seed_profile(self.db_path, "c1")
        self.request("POST", "/outreach/approve", {"chat_id": "c1"})
        self.request("POST", "/outreach/sent", {"chat_id": "c1"})
        windows_main.send_to_bridge.assert_not_called()
        windows_main.send_file_to_bridge.assert_not_called()


if __name__ == "__main__":
    unittest.main()
