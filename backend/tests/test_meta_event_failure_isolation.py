import importlib.util
import sys
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
WINDOWS_BACKEND = REPO_ROOT / "apps" / "windows-client" / "backend"
MAIN_FILE = WINDOWS_BACKEND / "main.py"

# Allow main.py to resolve local imports such as db and ollama_service.
sys.path.insert(0, str(WINDOWS_BACKEND))

spec = importlib.util.spec_from_file_location(
    "windows_client_main_for_meta_tests",
    MAIN_FILE,
)

windows_main = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(windows_main)


class MetaEventFailureIsolationTests(unittest.TestCase):

    def _valid_event(
        self,
        chat_id="15550000001",
        message="Please provide details about leadership training.",
        message_id="wamid-test-001",
    ):
        return {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "test-entry",
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "contacts": [
                                    {
                                        "wa_id": chat_id,
                                        "profile": {
                                            "name": "Fictional Contact"
                                        },
                                    }
                                ],
                                "messages": [
                                    {
                                        "from": chat_id,
                                        "id": message_id,
                                        "timestamp": "1760000000",
                                        "type": "text",
                                        "text": {
                                            "body": message
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                }
            ],
        }

    def test_valid_meta_event_is_normalized(self):
        payload = self._valid_event()

        result = windows_main.parse_whatsapp_webhook(payload)

        self.assertFalse(result.get("ignore", False))
        self.assertEqual(result["chat_id"], "15550000001")
        self.assertEqual(
            result["message"],
            "Please provide details about leadership training.",
        )
        self.assertEqual(result["whatsapp_message_id"], "wamid-test-001")
        self.assertEqual(result["direction"], "inbound")
        self.assertEqual(result["status"], "pending")

    def test_missing_chat_id_is_safely_ignored(self):
        payload = self._valid_event(chat_id="")

        result = windows_main.parse_whatsapp_webhook(payload)

        self.assertTrue(result["ignore"])
        self.assertEqual(
            result["reason"],
            "invalid_webhook_payload",
        )
        self.assertEqual(result["chat_id"], "")

    def test_malformed_meta_event_is_safely_ignored(self):
        payload = {
            "object": "whatsapp_business_account",
            "entry": [],
        }

        result = windows_main.parse_whatsapp_webhook(payload)

        self.assertTrue(result["ignore"])
        self.assertEqual(
            result["reason"],
            "invalid_webhook_payload",
        )

    def test_two_customer_events_keep_chat_ids_separate(self):
        event_a = self._valid_event(
            chat_id="15550000001",
            message="Fictional customer A requests training details.",
            message_id="wamid-customer-a",
        )

        event_b = self._valid_event(
            chat_id="15550000002",
            message="Fictional customer B requests research details.",
            message_id="wamid-customer-b",
        )

        result_a = windows_main.parse_whatsapp_webhook(event_a)
        result_b = windows_main.parse_whatsapp_webhook(event_b)

        self.assertEqual(result_a["chat_id"], "15550000001")
        self.assertEqual(result_b["chat_id"], "15550000002")
        self.assertNotEqual(result_a["chat_id"], result_b["chat_id"])

        self.assertEqual(
            result_a["message"],
            "Fictional customer A requests training details.",
        )
        self.assertEqual(
            result_b["message"],
            "Fictional customer B requests research details.",
        )

    def test_invalid_direction_defaults_to_inbound(self):
        payload = self._valid_event()

        payload["entry"][0]["changes"][0]["value"]["messages"][0][
            "metadata"
        ] = {
            "direction": "something-invalid"
        }

        result = windows_main.parse_whatsapp_webhook(payload)

        self.assertEqual(result["direction"], "inbound")
        self.assertEqual(result["status"], "pending")


if __name__ == "__main__":
    unittest.main()
