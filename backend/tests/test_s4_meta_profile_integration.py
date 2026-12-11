"""Sprint 4 integration test for Meta normalization -> Team B profiling.

This test intentionally bypasses the legacy FastAPI/Baileys incoming path.
It uses synthetic Meta-style events and a temporary local database.
"""

import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from db import ensure_database, apply_customer_profile_update
from profile_classifier import classify_profile_text
from whatsapp_event_normalizer import normalize_meta_event


def meta_training_payload():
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
                                    "wa_id": "15550100001",
                                }
                            ],
                            "messages": [
                                {
                                    "from": "15550100001",
                                    "id": "wamid.synthetic-profile-001",
                                    "timestamp": "1793133000",
                                    "text": {
                                        "body": (
                                            "Estamos interesados en capacitación "
                                            "de liderazgo para nuestros gerentes."
                                        )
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


class Sprint4MetaProfileIntegrationTests(unittest.TestCase):

    def test_normalized_meta_event_updates_team_b_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "team_b.sqlite"

            ensure_database(db_path)

            event = normalize_meta_event(
                meta_training_payload(),
                team_b_db_path=db_path,
            )

            classification = classify_profile_text(
                event["message"]
            )

            profile = apply_customer_profile_update(
                db_path,
                event["chat_id"],
                classification,
            )

            self.assertEqual(
                profile["chat_id"],
                event["chat_id"],
            )

            self.assertIn(
                "Training",
                classification["categories"],
            )

            with closing(sqlite3.connect(db_path)) as connection, connection:
                category_row = connection.execute(
                    """
                    SELECT c.category
                    FROM customer_profile_categories AS c
                    JOIN customer_profiles AS p
                      ON p.id = c.profile_id
                    WHERE p.chat_id = ?
                      AND c.category = ?
                    """,
                    (
                        event["chat_id"],
                        "Training",
                    ),
                ).fetchone()

                interest_row = connection.execute(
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
                        event["chat_id"],
                        "training.subject.leadership",
                    ),
                ).fetchone()

            self.assertIsNotNone(category_row)
            self.assertIsNotNone(interest_row)


if __name__ == "__main__":
    unittest.main()
