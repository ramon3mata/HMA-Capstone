"""Sprint 5 US3 validation for memory-aware AI drafts.

Uses the shared normalized Meta event interface with synthetic conversations.
No live Meta API access is required.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rag_service as memory
from memory_event_adapter import get_event_identity
from whatsapp_event_normalizer import normalize_meta_event


class Sprint5MemoryAwareDraftValidationTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        root = Path(self.temp.name)
        self.memory_db = str(root / "customer_memory.sqlite")
        self.team_b_db = str(root / "team_b.sqlite")

        patcher = patch.object(
            memory,
            "FEEDBACK_DB_PATH",
            self.memory_db,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_event(
        self,
        customer_id="15550100001",
        message="Can you recommend a training option for me?",
    ):
        payload = {
            "contacts": [{
                "wa_id": customer_id,
                "profile": {"name": "Synthetic Customer"},
            }],
            "messages": [{
                "from": customer_id,
                "id": "wamid.s5-us3-001",
                "timestamp": "1762704000",
                "type": "text",
                "text": {"body": message},
            }],
        }

        return normalize_meta_event(
            payload,
            team_b_db_path=self.team_b_db,
            memory_db_path=self.memory_db,
        )

    def capture_draft(
        self,
        event,
        conversation_history=None,
        rag_context="HMA RAG CONTEXT SENTINEL",
    ):
        captured = {}
        chat_id, _ = get_event_identity(event)

        def fake_ollama_chat(messages):
            captured["messages"] = messages
            return "Which program would you like the team to verify?"

        with (
            patch.object(memory, "hybrid_search", return_value=[]),
            patch.object(memory, "search_approved_replies", return_value=[]),
            patch.object(memory, "build_evidence", return_value=[]),
            patch.object(memory, "build_feedback_evidence", return_value=[]),
            patch.object(memory, "build_context", return_value=rag_context),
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
                conversation_history=conversation_history or [],
            )

        return result, captured["messages"][1]["content"]

    def test_memory_enabled_draft_keeps_context_sources_separate(self):
        memory.save_customer_fact(
            "15550100001@s.whatsapp.net",
            "Customer prefers morning training sessions.",
        )

        event = self.make_event()

        # Simulate Team B profile data coexisting with the normalized event.
        # Team A memory/draft handling must not insert it into its prompt.
        event["team_b_profile"] = "TEAM B PROFILE SENTINEL"

        result, prompt = self.capture_draft(
            event,
            conversation_history=[
                {
                    "role": "user",
                    "content": "RECENT HISTORY SENTINEL",
                }
            ],
        )

        self.assertEqual(
            result["customer_fact"],
            "Customer prefers morning training sessions.",
        )
        self.assertTrue(result["customer_fact_used"])
        self.assertEqual(
            result["draft_reply"],
            "Which program would you like the team to verify?",
        )

        memory_start = prompt.index(
            "Persistent customer memory summary"
        )
        memory_end = prompt.index("</customer_fact>")
        history_start = prompt.index(
            "Recent conversation history:"
        )
        rag_start = prompt.index(
            "Retrieved historical context from rag.sqlite:"
        )

        self.assertLess(memory_start, memory_end)
        self.assertLess(memory_end, history_start)
        self.assertLess(history_start, rag_start)

        memory_block = prompt[memory_start:memory_end]

        # History and RAG context must still reach the draft, but remain
        # separate from the persistent customer-memory block.
        self.assertIn(
            "RECENT HISTORY SENTINEL",
            prompt,
        )
        self.assertIn(
            "HMA RAG CONTEXT SENTINEL",
            prompt,
        )

        self.assertIn(
            "Customer prefers morning training sessions.",
            memory_block,
        )
        self.assertNotIn(
            "RECENT HISTORY SENTINEL",
            memory_block,
        )
        self.assertNotIn(
            "HMA RAG CONTEXT SENTINEL",
            memory_block,
        )
        self.assertNotIn(
            "TEAM B PROFILE SENTINEL",
            prompt,
        )

    def test_no_memory_event_uses_normal_draft_without_other_customer_memory(self):
        memory.save_customer_fact(
            "15550100002@s.whatsapp.net",
            "Other customer prefers virtual meetings.",
        )

        event = self.make_event(
            customer_id="15550100001",
            message="What training programs are available?",
        )

        result, prompt = self.capture_draft(event)

        self.assertEqual(
            result["draft_reply"],
            "Which program would you like the team to verify?",
        )
        self.assertIsNone(result["customer_fact"])
        self.assertFalse(result["customer_fact_used"])

        self.assertNotIn(
            "Persistent customer memory summary",
            prompt,
        )
        self.assertNotIn(
            "Other customer prefers virtual meetings.",
            prompt,
        )
        self.assertIn(
            "HMA RAG CONTEXT SENTINEL",
            prompt,
        )


if __name__ == "__main__":
    unittest.main()
