"""Sprint 4 tests for the standalone Meta WhatsApp webhook service.

These tests call the FastAPI route function directly with synthetic payloads.
They do not require live Meta credentials, network access, or TestClient.
"""

import asyncio
import sqlite3
from contextlib import closing
import tempfile
import unittest
from unittest.mock import patch
from signed_webhook_request import SignedWebhookRequest, TEST_APP_SECRET
from pathlib import Path

from fastapi import HTTPException

import meta_whatsapp_webhook as webhook


FakeRequest = SignedWebhookRequest


def meta_payload(
    *,
    wa_id="15550100001",
    sender_id=None,
    message="Estamos interesados en capacitación de liderazgo.",
    message_id="wamid.synthetic-webhook-001",
):
    if sender_id is None:
        sender_id = wa_id

    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "synthetic-business-account",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "contacts": [
                                {
                                    "profile": {
                                        "name": "Synthetic Customer"
                                    },
                                    "wa_id": wa_id,
                                }
                            ],
                            "messages": [
                                {
                                    "from": sender_id,
                                    "id": message_id,
                                    "timestamp": "1793133000",
                                    "text": {
                                        "body": message,
                                    },
                                    "type": "text",
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


class Sprint4MetaWebhookTests(unittest.TestCase):

    def setUp(self):
        signing = patch.dict("os.environ", {"META_APP_SECRET": TEST_APP_SECRET})
        signing.start()
        self.addCleanup(signing.stop)

    def run_webhook(self, payload):
        return asyncio.run(
            webhook.receive_meta_webhook(
                FakeRequest(payload)
            )
        )

    def test_valid_inbound_event_returns_success(self):
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)

            webhook.TEAM_B_DB_PATH = temp_path / "team_b.sqlite"
            webhook.MEMORY_DB_PATH = temp_path / "memory.sqlite"

            result = self.run_webhook(meta_payload())

            self.assertTrue(result["ok"])
            self.assertEqual(
                result["event"]["chat_id"],
                "15550100001",
            )
            self.assertEqual(
                result["profile"]["chat_id"],
                "15550100001",
            )
            self.assertIn(
                "Training",
                result["classification"]["categories"],
            )

    def test_missing_or_invalid_customer_id_returns_400(self):
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)

            webhook.TEAM_B_DB_PATH = temp_path / "team_b.sqlite"
            webhook.MEMORY_DB_PATH = temp_path / "memory.sqlite"

            for invalid_id in (None, "", "abc"):
                with self.subTest(customer_id=invalid_id):
                    with self.assertRaises(HTTPException) as context:
                        self.run_webhook(
                            meta_payload(
                                wa_id=invalid_id,
                                sender_id=invalid_id,
                            )
                        )

                    self.assertEqual(
                        context.exception.status_code,
                        400,
                    )

    def test_malformed_payload_returns_400(self):
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)

            webhook.TEAM_B_DB_PATH = temp_path / "team_b.sqlite"
            webhook.MEMORY_DB_PATH = temp_path / "memory.sqlite"

            with self.assertRaises(HTTPException) as context:
                self.run_webhook(
                    {
                        "object": "whatsapp_business_account",
                        "entry": [],
                    }
                )

            self.assertEqual(
                context.exception.status_code,
                400,
            )

    def test_invalid_json_returns_400(self):
        request = FakeRequest(
            error=ValueError("synthetic invalid JSON")
        )

        with self.assertRaises(HTTPException) as context:
            asyncio.run(
                webhook.receive_meta_webhook(request)
            )

        self.assertEqual(
            context.exception.status_code,
            400,
        )

    def test_repeated_event_does_not_duplicate_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)

            webhook.TEAM_B_DB_PATH = temp_path / "team_b.sqlite"
            webhook.MEMORY_DB_PATH = temp_path / "memory.sqlite"

            payload = meta_payload(
                message_id="wamid.synthetic-duplicate-001"
            )

            first = self.run_webhook(payload)
            second = self.run_webhook(payload)

            self.assertEqual(
                first["profile"]["id"],
                second["profile"]["id"],
            )

            with closing(sqlite3.connect(
                webhook.TEAM_B_DB_PATH
            )) as connection, connection:
                count = connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM customer_profiles
                    WHERE chat_id = ?
                    """,
                    ("15550100001",),
                ).fetchone()[0]

            self.assertEqual(count, 1)

    def test_webhook_handoff_persists_profile_interest(self):
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)

            webhook.TEAM_B_DB_PATH = temp_path / "team_b.sqlite"
            webhook.MEMORY_DB_PATH = temp_path / "memory.sqlite"

            result = self.run_webhook(meta_payload())

            with closing(sqlite3.connect(
                webhook.TEAM_B_DB_PATH
            )) as connection, connection:
                row = connection.execute(
                    """
                    SELECT i.interest_key
                    FROM customer_profile_interests AS i
                    JOIN customer_profiles AS p
                      ON p.id = i.profile_id
                    WHERE p.chat_id = ?
                      AND i.interest_key = ?
                      AND i.status = 'active'
                    """,
                    (
                        result["event"]["chat_id"],
                        "training.subject.leadership",
                    ),
                ).fetchone()

            self.assertIsNotNone(row)


    def test_s5_inbound_message_is_persisted(self):
        """An incoming Meta message must be saved in the messages table."""
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)

            webhook.TEAM_B_DB_PATH = temp_path / "team_b.sqlite"
            webhook.MEMORY_DB_PATH = temp_path / "memory.sqlite"

            result = self.run_webhook(
                meta_payload(message_id="wamid.s5-persist-001")
            )

            with closing(sqlite3.connect(webhook.TEAM_B_DB_PATH)) as connection, connection:
                row = connection.execute(
                    """
                    SELECT chat_id, message, direction
                    FROM messages
                    WHERE whatsapp_message_id = ?
                    """,
                    ("wamid.s5-persist-001",),
                ).fetchone()

            self.assertIsNotNone(row)
            self.assertEqual(row[0], result["event"]["chat_id"])
            self.assertEqual(
                row[1],
                "Estamos interesados en capacitación de liderazgo.",
            )
            self.assertEqual(row[2], "inbound")


    def test_s5_multiple_messages_are_persisted(self):
        """All messages in one Meta payload must be saved."""
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)

            webhook.TEAM_B_DB_PATH = temp_path / "team_b.sqlite"
            webhook.MEMORY_DB_PATH = temp_path / "memory.sqlite"

            payload = meta_payload(
                message_id="wamid.s5-multi-001"
            )

            value = payload["entry"][0]["changes"][0]["value"]

            value["messages"].append({
                "from": "15550100001",
                "id": "wamid.s5-multi-002",
                "timestamp": "1793133001",
                "text": {
                    "body": "También me interesa investigación."
                },
                "type": "text",
            })

            self.run_webhook(payload)

            with closing(sqlite3.connect(webhook.TEAM_B_DB_PATH)) as connection, connection:
                rows = connection.execute(
                    """
                    SELECT whatsapp_message_id
                    FROM messages
                    WHERE whatsapp_message_id IN (?, ?)
                    ORDER BY whatsapp_message_id
                    """,
                    (
                        "wamid.s5-multi-001",
                        "wamid.s5-multi-002",
                    ),
                ).fetchall()

            self.assertEqual(
                [row[0] for row in rows],
                [
                    "wamid.s5-multi-001",
                    "wamid.s5-multi-002",
                ],
            )


    def test_s5_status_only_webhook_is_acknowledged(self):
        """Delivery statuses must not become customer messages."""
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)

            webhook.TEAM_B_DB_PATH = temp_path / "team_b.sqlite"
            webhook.MEMORY_DB_PATH = temp_path / "memory.sqlite"

            payload = meta_payload()
            value = payload["entry"][0]["changes"][0]["value"]

            value.pop("messages")
            value.pop("contacts")

            value["statuses"] = [{
                "id": "wamid.s5-status-001",
                "status": "delivered",
                "timestamp": "1793133002",
                "recipient_id": "15550100001",
            }]

            result = self.run_webhook(payload)

            self.assertTrue(result["ok"])
            self.assertEqual(result["processed_count"], 0)

            if webhook.TEAM_B_DB_PATH.exists():
                with closing(sqlite3.connect(
                    webhook.TEAM_B_DB_PATH
                )) as connection, connection:
                    count = connection.execute(
                        "SELECT COUNT(*) FROM messages"
                    ).fetchone()[0]

                self.assertEqual(count, 0)


    def test_s5_duplicate_delivery_does_not_reclassify(self):
        """Retrying the same Meta message must not repeat classification."""
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)

            webhook.TEAM_B_DB_PATH = temp_path / "team_b.sqlite"
            webhook.MEMORY_DB_PATH = temp_path / "memory.sqlite"

            message_id = "wamid.s5-duplicate-001"
            payload = meta_payload(message_id=message_id)

            with patch.object(
                webhook,
                "classify_profile_text",
                wraps=webhook.classify_profile_text,
            ) as classifier:
                first = self.run_webhook(payload)
                second = self.run_webhook(payload)

            self.assertTrue(first["ok"])
            self.assertTrue(second["ok"])

            with closing(sqlite3.connect(webhook.TEAM_B_DB_PATH)) as connection, connection:
                count = connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM messages
                    WHERE whatsapp_message_id = ?
                    """,
                    (message_id,),
                ).fetchone()[0]

            self.assertEqual(count, 1)
            self.assertEqual(classifier.call_count, 1)


    def test_s5_concurrent_duplicate_delivery(self):
        """Concurrent retries must not process the same message twice."""
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)

            webhook.TEAM_B_DB_PATH = temp_path / "team_b.sqlite"
            webhook.MEMORY_DB_PATH = temp_path / "memory.sqlite"

            message_id = "wamid.s5-concurrent-001"
            payload = meta_payload(message_id=message_id)

            # Prepare the database before starting concurrent requests.
            webhook.ensure_database(webhook.TEAM_B_DB_PATH)
            webhook.load_completed_meta_message(
                webhook.TEAM_B_DB_PATH,
                message_id,
            )

            original_classifier = webhook.classify_profile_text
            start_barrier = threading.Barrier(2)

            def slow_classifier(message):
                time.sleep(0.15)
                return original_classifier(message)

            def deliver():
                start_barrier.wait(timeout=5)
                return self.run_webhook(payload)

            with patch.object(
                webhook,
                "classify_profile_text",
                side_effect=slow_classifier,
            ) as classifier:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(deliver) for _ in range(2)]
                    results = [future.result(timeout=10) for future in futures]

            self.assertTrue(all(result["ok"] for result in results))

            with closing(sqlite3.connect(webhook.TEAM_B_DB_PATH)) as connection, connection:
                count = connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM messages
                    WHERE whatsapp_message_id = ?
                    """,
                    (message_id,),
                ).fetchone()[0]

            self.assertEqual(count, 1)
            self.assertEqual(classifier.call_count, 1)


if __name__ == "__main__":
    unittest.main()
