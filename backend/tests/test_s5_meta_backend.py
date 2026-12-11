"""Meta HTTP integration tests with no external message delivery."""

import json
import http.client
import sqlite3
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

from test_s5_outreach_review import windows_main
from test_outreach_candidates import OutreachCandidateTestCase


class MetaBackendTests(OutreachCandidateTestCase):

    def setUp(self):
        super().setUp()
        self.chat_id = "15550100123"

        self.transport = mock.Mock(return_value={
            "ok": True,
            "id": "wamid.synthetic.outbound",
            "status": "accepted",
        })

        self.bridge = mock.Mock(
            side_effect=AssertionError("Unexpected Baileys call")
        )

        patches = {
            "DB_PATH": self.db_path,
            "WHATSAPP_PROVIDER": "meta",
            "meta_configured": mock.Mock(return_value=True),
            "send_meta_text": self.transport,
            "send_to_bridge": self.bridge,
            "send_file_to_bridge": self.bridge,
            "delete_message_from_bridge": self.bridge,
            "log_event": mock.Mock(),
        }

        for name, value in patches.items():
            patcher = mock.patch.object(windows_main, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), windows_main.Handler
        )

        thread = threading.Thread(
            target=self.server.serve_forever,
            daemon=True,
        )
        thread.start()

        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def seed_customer(self, hours=1, opted_out=False):
        timestamp = (
            datetime.now(timezone.utc)
            - timedelta(hours=hours)
        ).isoformat()

        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO customer_profiles
                (chat_id, do_not_contact, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (self.chat_id, int(opted_out), timestamp, timestamp),
            )

        windows_main.insert_message(
            self.db_path,
            {
                "chat_id": self.chat_id,
                "chat_name": "Synthetic Customer",
                "sender_name": "Synthetic Customer",
                "message": "Necesito informacion.",
                "timestamp": timestamp,
                "whatsapp_message_id": "wamid.synthetic.inbound",
            },
            direction="inbound",
        )

    def post(self, path="/send-whatsapp", payload=None):
        if payload is None:
            payload = {
                "chat_id": self.chat_id,
                "message": "Gracias por contactarnos.",
            }

        if path == "/send-whatsapp":
            payload = dict(payload)
            payload.setdefault(
                "request_id", "synthetic-request-001"
            )

        conn = http.client.HTTPConnection(
            "127.0.0.1",
            self.server.server_address[1],
            timeout=10,
        )

        try:
            conn.request(
                "POST", path,
                body=json.dumps(payload),
                headers={"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def outbound_rows(self):
        with sqlite3.connect(self.db_path) as conn:
            return conn.execute(
                """
                SELECT status, whatsapp_message_id
                FROM messages
                WHERE direction = 'outbound'
                """
            ).fetchall()

    def test_successful_meta_reply(self):
        self.seed_customer()
        status, body = self.post()

        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["delivery_status"], "accepted")
        self.assertEqual(self.outbound_rows(), [
            ("accepted", "wamid.synthetic.outbound")
        ])
        self.transport.assert_called_once()
        self.bridge.assert_not_called()

    def test_opted_out_customer_blocked(self):
        self.seed_customer(opted_out=True)
        status, body = self.post()

        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "meta_customer_opted_out")
        self.transport.assert_not_called()
        self.assertEqual(self.outbound_rows(), [])

    def test_expired_window_blocked(self):
        self.seed_customer(hours=25)
        status, body = self.post()

        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "meta_template_required")
        self.transport.assert_not_called()
        self.assertEqual(self.outbound_rows(), [])

    def test_missing_credentials_blocked(self):
        self.seed_customer()
        windows_main.meta_configured.return_value = False

        status, body = self.post()

        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "meta_not_configured")
        self.transport.assert_not_called()
        self.assertEqual(self.outbound_rows(), [])

    def test_transport_failure_no_fallback(self):
        self.seed_customer()
        self.transport.side_effect = windows_main.MetaSendError(
            "meta_request_failed"
        )

        status, body = self.post()

        self.assertEqual(status, 502)
        self.assertFalse(body["ok"])
        self.bridge.assert_not_called()
        self.assertEqual(self.outbound_rows(), [
            ("unknown", None)
        ])

    def test_response_bookkeeping(self):
        self.seed_customer()

        with sqlite3.connect(self.db_path) as conn:
            inbound_id = conn.execute(
                "SELECT id FROM messages WHERE chat_id = ?",
                (self.chat_id,),
            ).fetchone()[0]

        status, body = self.post(payload={
            "chat_id": self.chat_id,
            "message": "Gracias por contactarnos.",
            "responded_message_ids": [inbound_id],
        })

        self.assertEqual(status, 200)
        self.assertEqual(body["resolved"], 1)
        self.assertEqual(body["linked"], 1)

        with sqlite3.connect(self.db_path) as conn:
            result = conn.execute(
                "SELECT status FROM messages WHERE id = ?",
                (inbound_id,),
            ).fetchone()

            self.assertEqual(result[0], "sent")

    def test_cross_customer_link_blocked(self):
        self.seed_customer()

        other = windows_main.insert_message(
            self.db_path,
            {
                "chat_id": "15550100124",
                "message": "Separate customer.",
                "whatsapp_message_id": "wamid.other.synthetic",
            },
            direction="inbound",
        )

        status, body = self.post(payload={
            "chat_id": self.chat_id,
            "message": "Gracias.",
            "responded_message_ids": [other["id"]],
        })

        self.assertEqual(status, 200)
        self.assertEqual(body["resolved"], 0)
        self.assertEqual(body["linked"], 0)

        with sqlite3.connect(self.db_path) as conn:
            result = conn.execute(
                "SELECT status FROM messages WHERE id = ?",
                (other["id"],),
            ).fetchone()

            self.assertEqual(result[0], "pending")

    def test_legacy_webhook_routes_blocked(self):
        for path in ("/webhook", "/test-webhook"):
            status, body = self.post(path)
            self.assertEqual(status, 403)
            self.assertEqual(
                body["error"],
                "meta_legacy_ingress_disabled",
            )

        self.transport.assert_not_called()
        self.bridge.assert_not_called()

    def test_duplicate_accepted_request(self):
        self.seed_customer()

        first_status, first = self.post()
        second_status, second = self.post()

        self.assertEqual(first_status, 200)
        self.assertEqual(second_status, 200)
        self.assertTrue(second["duplicate_request"])
        self.transport.assert_called_once()
        self.assertEqual(len(self.outbound_rows()), 1)

    def test_unknown_outcome_cannot_be_retried(self):
        self.seed_customer()

        self.transport.side_effect = windows_main.MetaSendError(
            "meta_request_failed"
        )

        first_status, first = self.post()
        second_status, second = self.post()

        self.assertEqual(first_status, 502)
        self.assertEqual(second_status, 409)
        self.assertEqual(second["request_status"], "unknown")
        self.transport.assert_called_once()
        self.assertEqual(len(self.outbound_rows()), 1)

    def test_request_content_conflict(self):
        self.seed_customer()
        self.post()

        status, body = self.post(payload={
            "chat_id": self.chat_id,
            "message": "Different message.",
            "request_id": "synthetic-request-001",
        })

        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "meta_request_conflict")
        self.transport.assert_called_once()

    def test_invalid_request_id_blocked(self):
        self.seed_customer()

        status, body = self.post(payload={
            "chat_id": self.chat_id,
            "message": "Gracias.",
            "request_id": "",
        })

        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "meta_invalid_request_id")
        self.transport.assert_not_called()
        self.assertEqual(self.outbound_rows(), [])

    def test_unsupported_operations_blocked(self):
        for path in (
            "/send-whatsapp-file",
            "/delete-whatsapp-message",
            "/confirm-whatsapp-send",
        ):
            status, body = self.post(path)

            self.assertEqual(status, 501)
            self.assertEqual(
                body["error"],
                "meta_operation_not_supported",
            )

        self.transport.assert_not_called()
        self.bridge.assert_not_called()


if __name__ == "__main__":
    unittest.main()
