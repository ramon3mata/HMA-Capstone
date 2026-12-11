"""
Sprint 5 operator UI remote-mode integration tests.

These tests verify the response bookkeeping used after the local Baileys bridge
has already sent a WhatsApp message. They use temporary SQLite databases only;
no real WhatsApp message or external service is contacted.

Run from the backend directory:
    cd ~/outlook-ai/backend
    python3 -m unittest discover -s tests -p "test_s5_remote_operator_integration.py" -v
"""

import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path


_REPO_ROOT = Path(__file__).resolve().parents[2]
_CLIENT_BACKEND = _REPO_ROOT / "apps" / "windows-client" / "backend"

if str(_CLIENT_BACKEND) not in sys.path:
    sys.path.append(str(_CLIENT_BACKEND))

import db as windows_db  # noqa: E402


CHAT_ID = "15550100001@c.us"
WHATSAPP_MESSAGE_ID = "wamid.s5.remote.001"


class RemoteSendBookkeepingTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp_dir.cleanup)
        self.db_path = Path(temp_dir.name) / "operator.sqlite"

        windows_db.ensure_database(self.db_path)

        self.inbound = windows_db.insert_message(
            self.db_path,
            {
                "chat_id": CHAT_ID,
                "chat_name": "Fictional Contact",
                "sender_name": "Customer",
                "message": "Quisiera detalles del curso",
                "status": "pending",
            },
            direction="inbound",
        )

        self.outbound = windows_db.insert_message(
            self.db_path,
            {
                "chat_id": CHAT_ID,
                "chat_name": "Fictional Contact",
                "sender_name": "Valentina",
                "message": "Con gusto enviaremos los detalles.",
                "status": "sent",
                "whatsapp_message_id": WHATSAPP_MESSAGE_ID,
            },
            direction="outbound",
        )

    def _link_count(self):
        with sqlite3.connect(self.db_path) as connection:
            return connection.execute(
                """
                SELECT COUNT(*)
                FROM response_links
                WHERE outbound_id = ?
                  AND inbound_id = ?
                """,
                (self.outbound["id"], self.inbound["id"]),
            ).fetchone()[0]

    def _inbound_status(self):
        with sqlite3.connect(self.db_path) as connection:
            return connection.execute(
                "SELECT status FROM messages WHERE id = ?",
                (self.inbound["id"],),
            ).fetchone()[0]

    def test_confirmation_resolves_and_links_selected_inbound(self):
        result = windows_db.confirm_outbound_response(
            self.db_path,
            CHAT_ID,
            WHATSAPP_MESSAGE_ID,
            [self.inbound["id"]],
        )

        self.assertEqual(result["outbound_id"], self.outbound["id"])
        self.assertEqual(result["resolved"], 1)
        self.assertEqual(result["linked"], 1)
        self.assertEqual(self._inbound_status(), "sent")
        self.assertEqual(self._link_count(), 1)

    def test_confirmation_retry_is_idempotent(self):
        first = windows_db.confirm_outbound_response(
            self.db_path,
            CHAT_ID,
            WHATSAPP_MESSAGE_ID,
            [self.inbound["id"]],
        )
        second = windows_db.confirm_outbound_response(
            self.db_path,
            CHAT_ID,
            WHATSAPP_MESSAGE_ID,
            [self.inbound["id"]],
        )

        self.assertEqual(first["resolved"], 1)
        self.assertEqual(first["linked"], 1)
        self.assertEqual(second["resolved"], 0)
        self.assertEqual(second["linked"], 0)
        self.assertEqual(self._link_count(), 1)

    def test_concurrent_confirmations_create_one_link(self):
        results = []
        errors = []

        def worker():
            try:
                result = windows_db.confirm_outbound_response(
                    self.db_path,
                    CHAT_ID,
                    WHATSAPP_MESSAGE_ID,
                    [self.inbound["id"]],
                )
                results.append(result)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(sum(result["resolved"] for result in results), 1)
        self.assertEqual(sum(result["linked"] for result in results), 1)
        self.assertEqual(self._inbound_status(), "sent")
        self.assertEqual(self._link_count(), 1)

    def test_confirmation_rejects_unknown_outbound_message(self):
        with self.assertRaisesRegex(ValueError, "outbound_message_not_found"):
            windows_db.confirm_outbound_response(
                self.db_path,
                CHAT_ID,
                "wamid.does.not.exist",
                [self.inbound["id"]],
            )


if __name__ == "__main__":
    unittest.main()
