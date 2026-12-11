"""Sprint 4 tests for Team A's normalized-event memory adapter.

Uses synthetic events and temporary SQLite databases.
Does not depend on the live Meta API or Team B's webhook.
"""

import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import memory_event_adapter as adapter
import rag_service as memory


def normalized_event(
    chat_id="15550100001@s.whatsapp.net",
    customer_id="15550100001",
):
    """Create a synthetic event following the agreed Team A/B contract."""

    return {
        "chat_id": chat_id,
        "customer_id": customer_id,
        "message": "Hola, necesito información.",
        "timestamp": "2026-10-27T16:30:00Z",
        "whatsapp_message_id": "wamid.synthetic-001",
        "direction": "inbound",
        "sender_name": "Synthetic Customer",
    }


class Sprint4NormalizedMemoryAdapterTests(unittest.TestCase):

    def test_identity_uses_shared_chat_id_without_remapping(self):
        event = normalized_event()

        chat_id, customer_id = adapter.get_event_identity(event)

        self.assertEqual(
            chat_id,
            "15550100001@s.whatsapp.net",
        )
        self.assertEqual(customer_id, "15550100001")

    def test_retrieves_matching_customer_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(memory, "FEEDBACK_DB_PATH", db_path):
                memory.save_customer_fact(
                    "15550100001@s.whatsapp.net",
                    "Customer prefers morning appointments.",
                )
                memory.save_customer_fact(
                    "15550100002@s.whatsapp.net",
                    "Customer prefers virtual meetings.",
                )

                result = adapter.get_memory_for_event(
                    normalized_event()
                )

                self.assertEqual(
                    result,
                    "Customer prefers morning appointments.",
                )

    def test_missing_memory_returns_none(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(memory, "FEEDBACK_DB_PATH", db_path):
                result = adapter.get_memory_for_event(
                    normalized_event()
                )

                self.assertIsNone(result)

    def test_save_updates_only_target_customer_and_records_message_id(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(memory, "FEEDBACK_DB_PATH", db_path):
                memory.save_customer_fact(
                    "15550100001@s.whatsapp.net",
                    "Customer prefers morning appointments.",
                )
                memory.save_customer_fact(
                    "15550100002@s.whatsapp.net",
                    "Customer prefers virtual meetings.",
                )

                result = adapter.save_memory_for_event(
                    normalized_event(),
                    "Customer now prefers afternoon appointments.",
                )

                self.assertEqual(
                    result,
                    "Customer now prefers afternoon appointments.",
                )
                self.assertEqual(
                    adapter.get_memory_for_event(normalized_event()),
                    "Customer now prefers afternoon appointments.",
                )
                self.assertEqual(
                    memory.get_customer_fact(
                        "15550100002@s.whatsapp.net"
                    ),
                    "Customer prefers virtual meetings.",
                )

                with closing(sqlite3.connect(db_path)) as conn, conn:
                    row = conn.execute(
                        """
                        SELECT source_message_id
                        FROM customer_facts
                        WHERE chat_id = ?
                        """,
                        ("15550100001@s.whatsapp.net",),
                    ).fetchone()

                self.assertEqual(
                    row[0],
                    "wamid.synthetic-001",
                )

    def test_missing_or_blank_chat_id_cannot_read_memory(self):
        with patch.object(
            memory,
            "get_customer_fact",
        ) as mock_get:

            for invalid_id in (None, "", "   ", 123):
                with self.subTest(chat_id=invalid_id):
                    event = normalized_event(chat_id=invalid_id)

                    with self.assertRaises(
                        adapter.InvalidNormalizedEvent
                    ):
                        adapter.get_memory_for_event(event)

            mock_get.assert_not_called()

    def test_missing_or_blank_customer_id_cannot_write_memory(self):
        with patch.object(
            memory,
            "save_customer_fact",
        ) as mock_save:

            for invalid_id in (None, "", "   ", 123):
                with self.subTest(customer_id=invalid_id):
                    event = normalized_event(customer_id=invalid_id)

                    with self.assertRaises(
                        adapter.InvalidNormalizedEvent
                    ):
                        adapter.save_memory_for_event(
                            event,
                            "This should not be stored.",
                        )

            mock_save.assert_not_called()

    def test_invalid_payload_is_rejected(self):
        for payload in (None, [], "invalid event", 123):
            with self.subTest(payload=payload):
                with self.assertRaises(
                    adapter.InvalidNormalizedEvent
                ):
                    adapter.get_event_identity(payload)

    def test_invalid_fact_and_message_id_rejected_without_writing(self):
        with patch.object(
            memory,
            "save_customer_fact",
        ) as mock_save:

            with self.assertRaises(ValueError):
                adapter.save_memory_for_event(
                    normalized_event(),
                    "   ",
                )

            event = normalized_event()
            event["whatsapp_message_id"] = {"invalid": "value"}

            with self.assertRaises(
                adapter.InvalidNormalizedEvent
            ):
                adapter.save_memory_for_event(
                    event,
                    "Customer prefers morning appointments.",
                )

            mock_save.assert_not_called()


if __name__ == "__main__":
    unittest.main()