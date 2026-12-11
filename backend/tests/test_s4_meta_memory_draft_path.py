"""Sprint 4 US3 tests for normalized Meta events through AI draft generation.

Uses simulated normalized events and temporary Team A memory storage.
Does not require live Meta API access or modify Team B profile behavior.
"""

import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import memory_event_adapter as adapter
import rag_service as rs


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


def normalized_event(
    chat_id="15550100001@s.whatsapp.net",
    customer_id="15550100001",
):
    return {
        "chat_id": chat_id,
        "customer_id": customer_id,
        "message": "Can you tell me about the training program?",
        "timestamp": "2026-10-29T20:00:00Z",
        "whatsapp_message_id": "wamid.synthetic-us3-001",
        "direction": "inbound",
        "sender_name": "Synthetic Customer",
        "customer_profile": "TEAM B PROFILE SENTINEL",
    }


class Sprint4MetaMemoryDraftPathTests(unittest.TestCase):

    def _capture_rag_prompt(
        self,
        chat_id,
        message,
        conversation_history=None,
        rag_context="HMA RAG CONTEXT",
    ):
        captured = {}

        def fake_ollama_chat(messages):
            captured["messages"] = messages
            return "Test draft"

        with (
            patch.object(rs, "hybrid_search", return_value=[]),
            patch.object(rs, "search_approved_replies", return_value=[]),
            patch.object(rs, "build_evidence", return_value=[]),
            patch.object(rs, "build_feedback_evidence", return_value=[]),
            patch.object(rs, "build_context", return_value=rag_context),
            patch.object(rs, "build_approved_reply_examples", return_value=""),
            patch.object(rs, "should_directly_use_feedback", return_value=False),
            patch.object(rs, "ollama_chat", side_effect=fake_ollama_chat),
        ):
            result = rs.draft_reply(
                message=message,
                chat_id=chat_id,
                conversation_history=conversation_history or [],
            )

        return result, captured["messages"][1]["content"]

    def test_normalized_event_shared_chat_id_reaches_spark_draft(self):
        event = normalized_event()
        chat_id, customer_id = adapter.get_event_identity(event)

        with (
            patch.dict(os.environ, {"AI_PROVIDER": "spark"}, clear=False),
            patch.object(
                windows,
                "spark_draft_reply",
                return_value={
                    "draft_reply": "Test draft",
                    "reply_source": "test",
                    "needs_human_review": True,
                    "customer_fact_used": True,
                },
            ) as spark_draft,
        ):
            response = windows.build_suggested_response(
                event["message"],
                chat_id=chat_id,
                db_path=None,
            )

        self.assertEqual(response, "Test draft")

        kwargs = spark_draft.call_args.kwargs
        self.assertEqual(
            kwargs["chat_id"],
            "15550100001@s.whatsapp.net",
        )
        self.assertNotEqual(kwargs["chat_id"], customer_id)

    def test_memory_enabled_event_uses_correct_customer_memory(self):
        event = normalized_event()
        chat_id, _ = adapter.get_event_identity(event)

        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(rs, "FEEDBACK_DB_PATH", db_path):
                rs.save_customer_fact(
                    "15550100001@s.whatsapp.net",
                    "Customer prefers morning training sessions.",
                )
                rs.save_customer_fact(
                    "15550100002@s.whatsapp.net",
                    "Other customer prefers virtual meetings.",
                )

                result, prompt = self._capture_rag_prompt(
                    chat_id,
                    event["message"],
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

        self.assertIn(
            "Customer prefers morning training sessions.",
            prompt,
        )
        self.assertNotIn(
            "Other customer prefers virtual meetings.",
            prompt,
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
        self.assertNotIn("RECENT HISTORY SENTINEL", memory_block)
        self.assertNotIn("HMA RAG CONTEXT", memory_block)

        # Team B profile information from the normalized event is not
        # inserted into Team A persistent-memory prompt data.
        self.assertNotIn("TEAM B PROFILE SENTINEL", prompt)

    def test_no_memory_event_does_not_select_unrelated_memory(self):
        event = normalized_event()
        chat_id, _ = adapter.get_event_identity(event)

        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(rs, "FEEDBACK_DB_PATH", db_path):
                rs.save_customer_fact(
                    "15550100002@s.whatsapp.net",
                    "Other customer persistent memory.",
                )

                result, prompt = self._capture_rag_prompt(
                    chat_id,
                    event["message"],
                )

        self.assertIsNone(result["customer_fact"])
        self.assertFalse(result["customer_fact_used"])

        self.assertNotIn(
            "Persistent customer memory summary",
            prompt,
        )
        self.assertNotIn(
            "Other customer persistent memory.",
            prompt,
        )


if __name__ == "__main__":
    unittest.main()
