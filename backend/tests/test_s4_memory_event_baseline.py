"""Sprint 4 baseline tests for webhook/customer-memory identifiers.

These describe existing behavior, not the final Meta API event contract.
Only synthetic events and temporary memory storage are used.
"""

import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rag_service as memory


WINDOWS_BACKEND = (
    Path(__file__).resolve().parents[2]
    / "apps"
    / "windows-client"
    / "backend"
)
sys.path.insert(0, str(WINDOWS_BACKEND))

import ollama_service

with patch.object(ollama_service, "get_ollama_service", return_value=object()):
    windows = importlib.import_module("main")


def webhook(chat_id=None, bridge_chat_id=None):
    """Build a synthetic Meta-style WhatsApp webhook payload."""
    contact = {"profile": {"name": "Synthetic Customer"}}
    message = {
        "id": "wamid.synthetic-001",
        "timestamp": "1760000000",
        "type": "text",
        "text": {"body": "Interested in training"},
    }

    if chat_id is not None:
        contact["wa_id"] = chat_id
        message["from"] = chat_id

    if bridge_chat_id is not None:
        message["metadata"] = {"chat_id": bridge_chat_id}

    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "contacts": [contact],
                            "messages": [message],
                        }
                    }
                ]
            }
        ],
    }


class Sprint4MemoryEventBaselineTests(unittest.TestCase):

    def test_meta_style_message_preserves_wa_id(self):
        event = windows.parse_whatsapp_webhook(
            webhook("15550100001")
        )

        self.assertFalse(event.get("ignore", False))
        self.assertEqual(event["chat_id"], "15550100001")
        self.assertEqual(event["message"], "Interested in training")

    def test_old_bridge_identifier_behavior(self):
        event = windows.parse_whatsapp_webhook(
            webhook(
                "15550100001",
                bridge_chat_id="15550100001@s.whatsapp.net",
            )
        )

        self.assertEqual(
            event["chat_id"],
            "15550100001@s.whatsapp.net",
        )

    def test_missing_customer_identifier_is_ignored(self):
        event = windows.parse_whatsapp_webhook(webhook())

        self.assertTrue(event["ignore"])
        self.assertEqual(event["reason"], "invalid_webhook_payload")
        self.assertEqual(event["chat_id"], "")

    def test_parsed_id_reads_matching_customer_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(memory, "FEEDBACK_DB_PATH", db_path):
                memory.save_customer_fact(
                    "15550100001",
                    "Customer prefers morning appointments.",
                )
                memory.save_customer_fact(
                    "15550100002",
                    "Customer prefers virtual meetings.",
                )

                event = windows.parse_whatsapp_webhook(
                    webhook("15550100001")
                )

                self.assertEqual(
                    memory.get_customer_fact(event["chat_id"]),
                    "Customer prefers morning appointments.",
                )
                self.assertNotEqual(
                    memory.get_customer_fact(event["chat_id"]),
                    memory.get_customer_fact("15550100002"),
                )

    def test_memory_update_does_not_change_another_customer(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(memory, "FEEDBACK_DB_PATH", db_path):
                memory.save_customer_fact(
                    "15550100001",
                    "Customer prefers morning appointments.",
                )
                memory.save_customer_fact(
                    "15550100002",
                    "Customer prefers virtual meetings.",
                )

                updated = memory.save_customer_fact(
                    "15550100001",
                    "Customer now prefers afternoon appointments.",
                )

                self.assertEqual(
                    updated,
                    "Customer now prefers afternoon appointments.",
                )
                self.assertEqual(
                    memory.get_customer_fact("15550100001"),
                    "Customer now prefers afternoon appointments.",
                )
                self.assertEqual(
                    memory.get_customer_fact("15550100002"),
                    "Customer prefers virtual meetings.",
                )

    def test_invalid_customer_id_cannot_change_existing_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(memory, "FEEDBACK_DB_PATH", db_path):
                memory.save_customer_fact(
                    "15550100001",
                    "Customer prefers morning appointments.",
                )

                self.assertIsNone(
                    memory.save_customer_fact(
                        None,
                        "This should not be saved.",
                    )
                )
                self.assertIsNone(
                    memory.save_customer_fact(
                        "   ",
                        "This should not be saved either.",
                    )
                )

                self.assertEqual(
                    memory.get_customer_fact("15550100001"),
                    "Customer prefers morning appointments.",
                )
                self.assertIsNone(memory.get_customer_fact(""))


if __name__ == "__main__":
    unittest.main()