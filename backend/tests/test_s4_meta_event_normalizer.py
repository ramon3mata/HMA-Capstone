"""Sprint 4 tests for Team B's Meta WhatsApp event normalizer.

Uses only synthetic Meta-style payloads and temporary SQLite databases.
No live WhatsApp credentials, webhook traffic, or raw customer data are used.
"""

import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from whatsapp_event_normalizer import (
    InvalidCustomerId,
    InvalidMetaEvent,
    LegacyChatIdConflict,
    normalize_meta_event,
    resolve_shared_chat_id,
)


def meta_payload(
    *,
    wa_id="15550100001",
    sender_id=None,
    message="Hola, necesito información sobre capacitación.",
    message_id="wamid.synthetic-001",
    timestamp="1793133000",
    sender_name="Synthetic Customer",
):
    """Build a synthetic Meta WhatsApp inbound text payload."""

    if sender_id is None:
        sender_id = wa_id

    contact = {
        "wa_id": wa_id,
    }

    if sender_name is not None:
        contact["profile"] = {
            "name": sender_name,
        }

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
                            "contacts": [contact],
                            "messages": [
                                {
                                    "from": sender_id,
                                    "id": message_id,
                                    "timestamp": timestamp,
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


class Sprint4MetaEventNormalizerTests(unittest.TestCase):

    def test_valid_inbound_event_normalizes_to_shared_contract(self):
        result = normalize_meta_event(meta_payload())

        self.assertEqual(result["chat_id"], "15550100001")
        self.assertEqual(result["customer_id"], "15550100001")
        self.assertEqual(
            result["message"],
            "Hola, necesito información sobre capacitación.",
        )
        self.assertEqual(
            result["timestamp"],
            "2026-10-27T20:30:00Z",
        )
        self.assertEqual(
            result["whatsapp_message_id"],
            "wamid.synthetic-001",
        )
        self.assertEqual(result["direction"], "inbound")
        self.assertEqual(
            result["sender_name"],
            "Synthetic Customer",
        )

    def test_sender_name_is_optional(self):
        result = normalize_meta_event(
            meta_payload(sender_name=None)
        )

        self.assertNotIn("sender_name", result)

    def test_missing_or_invalid_customer_ids_are_rejected(self):
        invalid_ids = (
            None,
            "",
            "   ",
            "abc",
            "1555-010-0001",
        )

        for invalid_id in invalid_ids:
            with self.subTest(customer_id=invalid_id):
                with self.assertRaises(
                    (InvalidCustomerId, InvalidMetaEvent)
                ):
                    normalize_meta_event(
                        meta_payload(
                            wa_id=invalid_id,
                            sender_id=invalid_id,
                        )
                    )

    def test_contact_and_message_sender_must_match(self):
        with self.assertRaises(InvalidMetaEvent):
            normalize_meta_event(
                meta_payload(
                    wa_id="15550100001",
                    sender_id="15550100002",
                )
            )

    def test_same_customer_maps_consistently(self):
        first = normalize_meta_event(
            meta_payload(
                wa_id="15550100001",
                message_id="wamid.synthetic-001",
            )
        )

        second = normalize_meta_event(
            meta_payload(
                wa_id="15550100001",
                message_id="wamid.synthetic-002",
            )
        )

        self.assertEqual(first["chat_id"], second["chat_id"])
        self.assertEqual(first["customer_id"], second["customer_id"])

    def test_different_customers_remain_isolated(self):
        customer_a = normalize_meta_event(
            meta_payload(
                wa_id="15550100001",
                message_id="wamid.synthetic-a",
            )
        )

        customer_b = normalize_meta_event(
            meta_payload(
                wa_id="15550100002",
                message_id="wamid.synthetic-b",
            )
        )

        self.assertNotEqual(
            customer_a["chat_id"],
            customer_b["chat_id"],
        )

        self.assertNotEqual(
            customer_a["customer_id"],
            customer_b["customer_id"],
        )

    def test_existing_team_b_c_us_id_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "team_b.sqlite"

            with closing(sqlite3.connect(db_path)) as connection, connection:
                connection.execute(
                    """
                    CREATE TABLE customer_profiles (
                        id INTEGER PRIMARY KEY,
                        chat_id TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO customer_profiles (chat_id)
                    VALUES (?)
                    """,
                    ("15550100001@c.us",),
                )

            result = normalize_meta_event(
                meta_payload(),
                team_b_db_path=db_path,
            )

            self.assertEqual(
                result["chat_id"],
                "15550100001@c.us",
            )

    def test_existing_team_a_s_whatsapp_net_id_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "memory.sqlite"

            with closing(sqlite3.connect(db_path)) as connection, connection:
                connection.execute(
                    """
                    CREATE TABLE customer_facts (
                        chat_id TEXT PRIMARY KEY,
                        fact TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO customer_facts (chat_id, fact)
                    VALUES (?, ?)
                    """,
                    (
                        "15550100001@s.whatsapp.net",
                        "Synthetic memory.",
                    ),
                )

            result = normalize_meta_event(
                meta_payload(),
                memory_db_path=db_path,
            )

            self.assertEqual(
                result["chat_id"],
                "15550100001@s.whatsapp.net",
            )

    def test_lid_is_not_automatically_collapsed(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "team_b.sqlite"

            with closing(sqlite3.connect(db_path)) as connection, connection:
                connection.execute(
                    """
                    CREATE TABLE customer_profiles (
                        id INTEGER PRIMARY KEY,
                        chat_id TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO customer_profiles (chat_id)
                    VALUES (?)
                    """,
                    ("15550100001@lid",),
                )

            result = normalize_meta_event(
                meta_payload(),
                team_b_db_path=db_path,
            )

            self.assertEqual(
                result["chat_id"],
                "15550100001",
            )

    def test_conflicting_legacy_ids_fail_safely(self):
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)

            team_b_db = temp_path / "team_b.sqlite"
            memory_db = temp_path / "memory.sqlite"

            with closing(sqlite3.connect(team_b_db)) as connection, connection:
                connection.execute(
                    """
                    CREATE TABLE customer_profiles (
                        id INTEGER PRIMARY KEY,
                        chat_id TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO customer_profiles (chat_id)
                    VALUES (?)
                    """,
                    ("15550100001@c.us",),
                )

            with closing(sqlite3.connect(memory_db)) as connection, connection:
                connection.execute(
                    """
                    CREATE TABLE customer_facts (
                        chat_id TEXT PRIMARY KEY,
                        fact TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO customer_facts (chat_id, fact)
                    VALUES (?, ?)
                    """,
                    (
                        "15550100001@s.whatsapp.net",
                        "Synthetic memory.",
                    ),
                )

            with self.assertRaises(LegacyChatIdConflict):
                resolve_shared_chat_id(
                    "15550100001",
                    team_b_db_path=team_b_db,
                    memory_db_path=memory_db,
                )

    def test_missing_message_body_is_rejected(self):
        payload = meta_payload()

        del payload["entry"][0]["changes"][0]["value"][
            "messages"
        ][0]["text"]["body"]

        with self.assertRaises(InvalidMetaEvent):
            normalize_meta_event(payload)

    def test_missing_message_id_is_rejected(self):
        payload = meta_payload()

        del payload["entry"][0]["changes"][0]["value"][
            "messages"
        ][0]["id"]

        with self.assertRaises(InvalidMetaEvent):
            normalize_meta_event(payload)


if __name__ == "__main__":
    unittest.main()
