"""Sprint 4: Team B profiling behavior through the normalized Meta event path.

Extends test_s4_meta_profile_integration.py (one happy-path test) to check that
existing Sprint 3 profiling behavior still holds when messages arrive as
Meta-style webhook events instead of the legacy FastAPI/Baileys path.

All events are synthetic. No real customer data. Each test uses its own
temporary database.
"""

import os
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from pathlib import Path

# Make imports work when this file is run on its own, not only via discover.
_TESTS_DIR = Path(__file__).resolve().parent
_BACKEND_DIR = _TESTS_DIR.parent
_APP_BACKEND_DIR = _BACKEND_DIR.parent / "apps" / "windows-client" / "backend"
for _p in (_BACKEND_DIR, _APP_BACKEND_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

_DATA_DIR = tempfile.mkdtemp(prefix="s4_meta_behavior_")
os.environ.setdefault("VALENTINA_DATA_DIR", _DATA_DIR)

from db import ensure_database, apply_customer_profile_update  # noqa: E402
from profile_classifier import classify_profile_text  # noqa: E402
from whatsapp_event_normalizer import normalize_meta_event  # noqa: E402


CUSTOMER_A = "15550100001"
CUSTOMER_B = "15550100002"


def meta_payload(wa_id, message_id, body, timestamp="1793133000"):
    """Build a synthetic Meta WhatsApp text-message webhook payload."""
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
                                    "profile": {"name": "Synthetic Customer"},
                                    "wa_id": wa_id,
                                }
                            ],
                            "messages": [
                                {
                                    "from": wa_id,
                                    "id": message_id,
                                    "timestamp": timestamp,
                                    "text": {"body": body},
                                    "type": "text",
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


class MetaProfileTestBase(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "team_b.sqlite"
        ensure_database(self.db_path)

    def tearDown(self):
        self._tmp.cleanup()

    def send(self, wa_id, message_id, body, timestamp="1793133000"):
        """Meta payload -> normalize -> classify -> save. Returns (event, classification)."""
        event = normalize_meta_event(
            meta_payload(wa_id, message_id, body, timestamp),
            team_b_db_path=self.db_path,
        )
        classification = classify_profile_text(event["message"])
        apply_customer_profile_update(self.db_path, event["chat_id"], classification)
        return event, classification

    def query(self, sql, params=()):
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            return connection.execute(sql, params).fetchall()

    def categories(self, chat_id):
        rows = self.query(
            """
            SELECT c.category
            FROM customer_profile_categories AS c
            JOIN customer_profiles AS p ON p.id = c.profile_id
            WHERE p.chat_id = ?
            """,
            (chat_id,),
        )
        return [r[0] for r in rows]

    def active_interest_keys(self, chat_id):
        rows = self.query(
            """
            SELECT i.interest_key
            FROM customer_profile_interests AS i
            JOIN customer_profiles AS p ON p.id = i.profile_id
            WHERE p.chat_id = ? AND i.status = 'active'
            """,
            (chat_id,),
        )
        return [r[0] for r in rows]

    def do_not_contact(self, chat_id):
        rows = self.query(
            "SELECT do_not_contact FROM customer_profiles WHERE chat_id = ?",
            (chat_id,),
        )
        return bool(rows[0][0]) if rows and rows[0][0] is not None else False

    def profile_count(self, chat_id=None):
        if chat_id is None:
            return self.query("SELECT COUNT(*) FROM customer_profiles")[0][0]
        return self.query(
            "SELECT COUNT(*) FROM customer_profiles WHERE chat_id = ?", (chat_id,)
        )[0][0]


class SameCustomerThroughMeta(MetaProfileTestBase):

    def test_two_messages_same_customer_one_profile(self):
        e1, _ = self.send(CUSTOMER_A, "wamid.s4b-001",
                          "Hola, necesito información sobre capacitación.")
        e2, _ = self.send(CUSTOMER_A, "wamid.s4b-002",
                          "También queremos aplicar una encuesta en nuestro hospital.",
                          timestamp="1793136600")
        self.assertEqual(e1["chat_id"], e2["chat_id"])
        self.assertEqual(self.profile_count(e1["chat_id"]), 1)

    def test_categories_accumulate_across_messages(self):
        e1, _ = self.send(CUSTOMER_A, "wamid.s4b-003",
                          "Hola, necesito información sobre capacitación.")
        self.send(CUSTOMER_A, "wamid.s4b-004",
                  "También queremos aplicar una encuesta en nuestro hospital.",
                  timestamp="1793136600")
        self.assertIn("Training", self.categories(e1["chat_id"]))
        self.assertIn("Research", self.categories(e1["chat_id"]))

    def test_redelivered_event_does_not_duplicate_rows(self):
        body = "Estamos interesados en capacitación de liderazgo para nuestros gerentes."
        e1, _ = self.send(CUSTOMER_A, "wamid.s4b-005", body)
        self.send(CUSTOMER_A, "wamid.s4b-005", body)  # Meta retries the same event
        cats = self.categories(e1["chat_id"])
        keys = self.active_interest_keys(e1["chat_id"])
        self.assertEqual(self.profile_count(e1["chat_id"]), 1)
        self.assertEqual(len(cats), len(set(cats)))
        self.assertEqual(len(keys), len(set(keys)))


class CustomerSeparationThroughMeta(MetaProfileTestBase):

    def test_different_wa_ids_get_different_profiles(self):
        ea, _ = self.send(CUSTOMER_A, "wamid.s4b-010",
                          "Hola, necesito información sobre capacitación.")
        eb, _ = self.send(CUSTOMER_B, "wamid.s4b-011",
                          "Queremos aplicar una encuesta en nuestro hospital.")
        self.assertNotEqual(ea["chat_id"], eb["chat_id"])
        self.assertEqual(self.profile_count(), 2)
        self.assertNotIn("Research", self.categories(ea["chat_id"]))
        self.assertNotIn("Training", self.categories(eb["chat_id"]))

    def test_opt_out_does_not_leak_to_other_customer(self):
        ea, _ = self.send(CUSTOMER_A, "wamid.s4b-012",
                          "Por favor no me contacten más.")
        eb, _ = self.send(CUSTOMER_B, "wamid.s4b-013",
                          "Hola, necesito información sobre capacitación.")
        self.assertTrue(self.do_not_contact(ea["chat_id"]))
        self.assertFalse(self.do_not_contact(eb["chat_id"]))


class DoNotContactThroughMeta(MetaProfileTestBase):

    def test_opt_out_is_saved(self):
        e, c = self.send(CUSTOMER_A, "wamid.s4b-020",
                         "Por favor no me contacten más.")
        self.assertTrue(c["do_not_contact"])
        self.assertTrue(self.do_not_contact(e["chat_id"]))

    def test_opt_out_survives_later_interest_message(self):
        e, _ = self.send(CUSTOMER_A, "wamid.s4b-021",
                         "Por favor no me contacten más.")
        self.send(CUSTOMER_A, "wamid.s4b-022",
                  "Hola, necesito información sobre capacitación.",
                  timestamp="1793136600")
        self.assertTrue(self.do_not_contact(e["chat_id"]))


class ClassificationThroughMeta(MetaProfileTestBase):

    def test_portuguese_training_message(self):
        e, c = self.send(CUSTOMER_A, "wamid.s4b-030",
                         "Olá, temos interesse em treinamento de liderança para nossa equipe.")
        self.assertIn("Training", c["categories"])
        self.assertIn("Training", self.categories(e["chat_id"]))

    # Known Sprint 4 gap (reported to Ramon): reworded mixed request returns
    # Research only. Sprint 1 case 4 wording passes; this wording does not.
    @unittest.expectedFailure
    def test_mixed_training_and_research_in_one_message(self):
        e, c = self.send(CUSTOMER_A, "wamid.s4b-031",
                         "Queremos aplicar una encuesta en nuestro hospital y también "
                         "nos interesa una capacitación para el personal.")
        self.assertIn("Training", c["categories"])
        self.assertIn("Research", c["categories"])
        self.assertCountEqual(self.categories(e["chat_id"]), ["Training", "Research"])

    # Known Sprint 4 gap (reported to Ramon): reworded vendor offer is tagged
    # Training. Sprint 1 case 5 wording passes; this wording does not.
    @unittest.expectedFailure
    def test_vendor_offer_does_not_create_interest(self):
        e, c = self.send(CUSTOMER_A, "wamid.s4b-032",
                         "Buenas tardes, somos proveedores y queremos ofrecerles "
                         "nuestros materiales de capacitación.")
        self.assertEqual(c["categories"], [])
        self.assertEqual(self.active_interest_keys(e["chat_id"]), [])

    def test_no_signal_message_changes_nothing(self):
        e, c = self.send(CUSTOMER_A, "wamid.s4b-033", "Ok, gracias.")
        self.assertEqual(c["categories"], [])
        self.assertEqual(self.categories(e["chat_id"]), [])
        self.assertEqual(self.active_interest_keys(e["chat_id"]), [])


if __name__ == "__main__":
    unittest.main()
