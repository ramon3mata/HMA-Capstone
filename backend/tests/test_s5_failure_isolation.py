import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import memory_event_adapter as adapter
import rag_service as memory


def normalized_event(
    chat_id="15550150001@s.whatsapp.net",
    customer_id="15550150001",
    message_id="wamid.s5-test-001",
):
    return {
        "chat_id": chat_id,
        "customer_id": customer_id,
        "message": "Please provide details about leadership training.",
        "timestamp": "2026-11-09T16:30:00Z",
        "whatsapp_message_id": message_id,
        "direction": "inbound",
        "sender_name": "Sprint 5 Fictional Contact",
    }


class Sprint5FailureIsolationTests(unittest.TestCase):

    def test_memory_read_failure_does_not_corrupt_other_customer_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(memory, "FEEDBACK_DB_PATH", db_path):
                memory.save_customer_fact(
                    "15550150002@s.whatsapp.net",
                    "Fictional customer B prefers online meetings.",
                )

                with patch.object(
                    memory,
                    "get_customer_fact",
                    side_effect=RuntimeError("simulated memory read failure"),
                ):
                    with self.assertRaises(RuntimeError):
                        adapter.get_memory_for_event(
                            normalized_event()
                        )

                # After the simulated failure ends, Customer B's
                # previously stored memory must still be intact.
                result = memory.get_customer_fact(
                    "15550150002@s.whatsapp.net"
                )

                self.assertEqual(
                    result,
                    "Fictional customer B prefers online meetings.",
                )

    def test_memory_write_failure_does_not_change_existing_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(memory, "FEEDBACK_DB_PATH", db_path):
                chat_id = "15550150001@s.whatsapp.net"

                memory.save_customer_fact(
                    chat_id,
                    "Fictional contact prefers morning meetings.",
                )

                with patch.object(
                    memory,
                    "save_customer_fact",
                    side_effect=RuntimeError("simulated memory write failure"),
                ):
                    with self.assertRaises(RuntimeError):
                        adapter.save_memory_for_event(
                            normalized_event(chat_id=chat_id),
                            "Fictional contact now prefers afternoon meetings.",
                        )

                # The failed write must not replace the existing value.
                result = memory.get_customer_fact(chat_id)

                self.assertEqual(
                    result,
                    "Fictional contact prefers morning meetings.",
                )

    def test_invalid_event_does_not_break_next_valid_event(self):
        invalid_event = {
            "chat_id": "",
            "customer_id": "",
            "message": "Fictional invalid event",
        }

        with self.assertRaises(adapter.InvalidNormalizedEvent):
            adapter.get_memory_for_event(invalid_event)

        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(memory, "FEEDBACK_DB_PATH", db_path):
                memory.save_customer_fact(
                    "15550150001@s.whatsapp.net",
                    "Fictional contact requests leadership training.",
                )

                result = adapter.get_memory_for_event(
                    normalized_event()
                )

                self.assertEqual(
                    result,
                    "Fictional contact requests leadership training.",
                )

    def test_one_customer_failure_does_not_change_another_customer(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "memory.sqlite")

            with patch.object(memory, "FEEDBACK_DB_PATH", db_path):
                customer_a = "15550150001@s.whatsapp.net"
                customer_b = "15550150002@s.whatsapp.net"

                memory.save_customer_fact(
                    customer_a,
                    "Fictional customer A requests leadership details.",
                )

                memory.save_customer_fact(
                    customer_b,
                    "Fictional customer B requests patient safety details.",
                )

                event_a = normalized_event(
                    chat_id=customer_a,
                    customer_id="15550150001",
                )

                with patch.object(
                    memory,
                    "save_customer_fact",
                    side_effect=RuntimeError("simulated subsystem failure"),
                ):
                    with self.assertRaises(RuntimeError):
                        adapter.save_memory_for_event(
                            event_a,
                            "This fictional update should fail.",
                        )

                self.assertEqual(
                    memory.get_customer_fact(customer_b),
                    "Fictional customer B requests patient safety details.",
                )


if __name__ == "__main__":
    unittest.main()
