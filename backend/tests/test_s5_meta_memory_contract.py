
"""Sprint 5: Meta normalization and Team A memory integration tests.

Uses synthetic events and temporary customer-memory storage.
Does not contact the live Meta API.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rag_service as memory
from memory_event_adapter import (
    InvalidNormalizedEvent,
    get_event_identity,
    get_memory_for_event,
    save_memory_for_event,
)
from whatsapp_event_normalizer import (
    InvalidCustomerId,
    normalize_meta_event,
)


class Sprint5MetaMemoryContractTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        root = Path(self.temp.name)
        self.memory_db = str(root / "customer_memory.sqlite")
        self.team_b_db = str(root / "team_b.sqlite")

        patcher = patch.object(
            memory, "FEEDBACK_DB_PATH", self.memory_db
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_event(self, customer_id="15550100001"):
        payload = {
            "contacts": [{
                "wa_id": customer_id,
                "profile": {"name": "Synthetic Customer"},
            }],
            "messages": [{
                "from": customer_id,
                "id": "wamid.s5-test-001",
                "timestamp": "1762704000",
                "type": "text",
                "text": {"body": "I need information."},
            }],
        }

        return normalize_meta_event(
            payload,
            team_b_db_path=self.team_b_db,
            memory_db_path=self.memory_db,
        )

    def test_legacy_identity_and_memory_retrieval(self):
        legacy_id = "15550100001@s.whatsapp.net"

        memory.save_customer_fact(
            legacy_id,
            "Customer prefers morning appointments.",
        )

        event = self.make_event()
        chat_id, customer_id = get_event_identity(event)

        self.assertEqual(chat_id, legacy_id)
        self.assertEqual(customer_id, "15550100001")
        self.assertEqual(
            get_memory_for_event(event),
            "Customer prefers morning appointments.",
        )

    def test_explicit_update_preserves_other_customer(self):
        first = "15550100001@s.whatsapp.net"
        second = "15550100002@s.whatsapp.net"

        memory.save_customer_fact(
            first,
            "Morning appointments.",
        )
        memory.save_customer_fact(
            second,
            "Virtual meetings.",
        )

        event = self.make_event()

        save_memory_for_event(
            event,
            "Customer now prefers afternoon appointments.",
        )

        self.assertEqual(
            get_memory_for_event(event),
            "Customer now prefers afternoon appointments.",
        )
        self.assertEqual(
            memory.get_customer_fact(second),
            "Virtual meetings.",
        )

    def test_missing_identity_rejected(self):
        event = self.make_event()
        event["chat_id"] = ""

        with self.assertRaises(InvalidNormalizedEvent):
            get_memory_for_event(event)

        with self.assertRaises(InvalidNormalizedEvent):
            save_memory_for_event(
                event,
                "Do not store.",
            )

    def test_invalid_meta_customer_rejected(self):
        with self.assertRaises(InvalidCustomerId):
            self.make_event("invalid-customer")

    def test_new_customer_has_no_unrelated_memory(self):
        memory.save_customer_fact(
            "15550100002@s.whatsapp.net",
            "Second customer's private memory.",
        )

        event = self.make_event()

        self.assertIsNone(
            get_memory_for_event(event)
        )

    def test_normalized_meta_event_reaches_memory_aware_draft(self):
        """Verify a normalized Meta event uses only its customer's memory."""
        first = "15550100001@s.whatsapp.net"
        second = "15550100002@s.whatsapp.net"

        memory.save_customer_fact(
            first,
            "Customer prefers morning appointments.",
        )
        memory.save_customer_fact(
            second,
            "Other customer prefers virtual meetings.",
        )

        event = self.make_event()
        chat_id, customer_id = get_event_identity(event)

        self.assertEqual(chat_id, first)
        self.assertEqual(customer_id, "15550100001")

        captured = {}

        def fake_ollama_chat(messages):
            captured["messages"] = messages
            return "Test draft for operator review."

        with (
            patch.object(memory, "hybrid_search", return_value=[]),
            patch.object(memory, "search_approved_replies", return_value=[]),
            patch.object(memory, "build_evidence", return_value=[]),
            patch.object(memory, "build_feedback_evidence", return_value=[]),
            patch.object(memory, "build_context", return_value=""),
            patch.object(
                memory,
                "build_approved_reply_examples",
                return_value="",
            ),
            patch.object(
                memory,
                "should_directly_use_feedback",
                return_value=False,
            ),
            patch.object(
                memory,
                "ollama_chat",
                side_effect=fake_ollama_chat,
            ),
        ):
            result = memory.draft_reply(
                message=event["message"],
                chat_id=chat_id,
                conversation_history=[],
            )

        self.assertEqual(
            result["customer_fact"],
            "Customer prefers morning appointments.",
        )
        self.assertTrue(result["customer_fact_used"])

        prompt = captured["messages"][1]["content"]

        self.assertIn(
            "Customer prefers morning appointments.",
            prompt,
        )
        self.assertNotIn(
            "Other customer prefers virtual meetings.",
            prompt,
        )

    def test_long_conversation_preserves_customer_memory(self):
        """Verify persistent memory across multiple normalized Meta messages."""
        first = "15550100001@s.whatsapp.net"
        second = "15550100002@s.whatsapp.net"

        memory.save_customer_fact(
            first,
            "Customer is interested in training programs.",
        )
        memory.save_customer_fact(
            second,
            "Other customer prefers evening training.",
        )

        messages = [
            "Hello, I would like information about training programs.",
            "Morning sessions work best for my schedule.",
            "What subjects do your programs cover?",
            "Do you offer online training?",
            "How long does a typical program last?",
            "What is the enrollment process?",
            "Which training schedule would you recommend for me?",
        ]

        events = []

        for index, text in enumerate(messages):
            payload = {
                "contacts": [{
                    "wa_id": "15550100001",
                    "profile": {
                        "name": "Synthetic Customer",
                    },
                }],
                "messages": [{
                    "from": "15550100001",
                    "id": f"wamid.s5-conversation-{index + 1}",
                    "timestamp": str(1762704000 + index * 60),
                    "type": "text",
                    "text": {
                        "body": text,
                    },
                }],
            }

            event = normalize_meta_event(
                payload,
                team_b_db_path=self.team_b_db,
                memory_db_path=self.memory_db,
            )

            events.append(event)

            chat_id, customer_id = get_event_identity(event)

            self.assertEqual(chat_id, first)
            self.assertEqual(customer_id, "15550100001")

            # Explicitly save the customer's preference when stated.
            if index == 1:
                save_memory_for_event(
                    event,
                    "Customer prefers morning training sessions.",
                )

        # Verify the preference survives subsequent messages.
        last_event = events[-1]

        self.assertEqual(
            get_memory_for_event(last_event),
            "Customer prefers morning training sessions.",
        )

        # Verify another customer's memory remains unchanged.
        self.assertEqual(
            memory.get_customer_fact(second),
            "Other customer prefers evening training.",
        )

        # Exclude the original preference from recent history.
        # The later draft must retrieve it from persistent storage.
        history = [
            {
                "role": "user",
                "content": event["message"],
            }
            for event in events[2:-1]
        ]

        captured = {}

        # Corrected mock signature: rag_service passes
        # the keyword argument "messages".
        def fake_ollama_chat(messages):
            captured["messages"] = messages
            return "Test recommendation for operator review."

        with (
            patch.object(memory, "hybrid_search", return_value=[]),
            patch.object(memory, "search_approved_replies", return_value=[]),
            patch.object(memory, "build_evidence", return_value=[]),
            patch.object(memory, "build_feedback_evidence", return_value=[]),
            patch.object(memory, "build_context", return_value=""),
            patch.object(
                memory,
                "build_approved_reply_examples",
                return_value="",
            ),
            patch.object(
                memory,
                "should_directly_use_feedback",
                return_value=False,
            ),
            patch.object(
                memory,
                "ollama_chat",
                side_effect=fake_ollama_chat,
            ),
        ):
            result = memory.draft_reply(
                message=last_event["message"],
                chat_id=first,
                conversation_history=history,
            )

        # Verify the correct customer's memory was retrieved.
        self.assertEqual(
            result["customer_fact"],
            "Customer prefers morning training sessions.",
        )
        self.assertTrue(result["customer_fact_used"])

        prompt = captured["messages"][1]["content"]

        # Verify persistent memory is available to the AI draft.
        self.assertIn(
            "Customer prefers morning training sessions.",
            prompt,
        )

        # Verify another customer's memory is excluded.
        self.assertNotIn(
            "Other customer prefers evening training.",
            prompt,
        )

        # Verify the final customer question reaches the draft.
        self.assertIn(
            "Which training schedule would you recommend for me?",
            prompt,
        )


if __name__ == "__main__":
    unittest.main()
