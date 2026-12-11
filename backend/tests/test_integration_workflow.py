"""
Team B Sprint 3 integration regression tests: message ingestion, the combined
ingest -> classify -> profile workflow on a shared chat_id, and interest
lifecycle state.

Uses the same app database functions the WhatsApp backend uses
(apps/windows-client/backend/db.py), each test on its own temporary database.
The real project database is never opened.

Scope note: Team A's persistent memory (customer_facts) lives in a separate
store managed by backend/rag_service.py. Its isolation testing belongs to
Team A and is not duplicated here.

Run from the backend directory:
    cd ~/outlook-ai/backend
    python3 -m unittest discover -s tests -p "test_integration_workflow.py" -v
"""

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

_SAFE_DATA_DIR = tempfile.mkdtemp(prefix="teamb-integration-tests-")
os.environ["VALENTINA_DATA_DIR"] = _SAFE_DATA_DIR

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(_REPO_ROOT / "apps" / "windows-client" / "backend"))

import db  # noqa: E402
import profile_classifier as pc  # noqa: E402


class IntegrationTestBase(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self._tmp.name) / "test.sqlite"
        db.ensure_database(self.db_path)

    def tearDown(self):
        self._tmp.cleanup()

    # --- workflow steps ----------------------------------------------------

    def receive(self, chat_id, text, message_id=None):
        """An inbound WhatsApp message arrives: save it, then update the
        Team B profile from it, in the same order the backend does."""
        saved = db.insert_message(
            self.db_path,
            {
                "chat_id": chat_id,
                "sender_name": "Contacto",
                "message": text,
                "whatsapp_message_id": message_id,
            },
            direction="inbound",
        )
        update = pc.classify_profile_text(text)
        db.apply_customer_profile_update(self.db_path, chat_id, update)
        return saved

    def reply(self, chat_id, text):
        return db.insert_message(
            self.db_path,
            {"chat_id": chat_id, "sender_name": "HMA", "message": text},
            direction="outbound",
        )

    # --- reads -------------------------------------------------------------

    def _query(self, sql, params=()):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in connection.execute(sql, params).fetchall()]
        finally:
            connection.close()

    def messages_for(self, chat_id):
        return [m for m in db.fetch_messages(self.db_path) if m["chat_id"] == chat_id]

    def profile_count(self, chat_id):
        return len(self._query(
            "SELECT id FROM customer_profiles WHERE chat_id = ?", (chat_id,)))

    def categories(self, chat_id):
        rows = self._query(
            """
            SELECT c.category FROM customer_profile_categories c
            JOIN customer_profiles p ON p.id = c.profile_id
            WHERE p.chat_id = ?
            """,
            (chat_id,),
        )
        return sorted(r["category"] for r in rows)

    def interest_rows(self, chat_id, interest_key):
        return self._query(
            """
            SELECT i.status, i.last_activated_at, i.last_deactivated_at
            FROM customer_profile_interests i
            JOIN customer_profiles p ON p.id = i.profile_id
            WHERE p.chat_id = ? AND i.interest_key = ?
            """,
            (chat_id, interest_key),
        )

    def do_not_contact(self, chat_id):
        rows = self._query(
            "SELECT do_not_contact FROM customer_profiles WHERE chat_id = ?",
            (chat_id,),
        )
        return rows[0]["do_not_contact"] if rows else None


class MessageIngestion(IntegrationTestBase):
    """Normal WhatsApp message ingestion still works after integration."""

    def test_inbound_message_is_saved(self):
        chat = "1202555109@s.whatsapp.net"
        saved = db.insert_message(
            self.db_path,
            {"chat_id": chat, "sender_name": "Contacto", "message": "Saludos de prueba"},
            direction="inbound",
        )
        self.assertIn("id", saved)

        stored = self.messages_for(chat)
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["message"], "Saludos de prueba")
        self.assertEqual(stored[0]["direction"], "inbound")
        self.assertEqual(stored[0]["status"], "pending")

    def test_same_whatsapp_message_id_is_not_duplicated(self):
        chat = "1202555110@s.whatsapp.net"
        item = {"chat_id": chat, "message": "Saludos", "whatsapp_message_id": "WAMID-402"}
        db.insert_message(self.db_path, dict(item), direction="inbound")
        db.insert_message(self.db_path, dict(item), direction="inbound")

        self.assertEqual(len(self.messages_for(chat)), 1)

    def test_status_broadcast_is_ignored(self):
        result = db.insert_message(
            self.db_path,
            {"chat_id": "status@broadcast", "message": "fictional status update"},
            direction="inbound",
        )
        self.assertTrue(result.get("ignored"))
        self.assertEqual(
            [m for m in db.fetch_messages(self.db_path)
             if m["chat_id"] == "status@broadcast"],
            [],
        )


class CombinedWorkflow(IntegrationTestBase):
    """Messages and the Team B profile stay correct, and keyed to the same
    chat_id, across a full back-and-forth conversation."""

    def test_conversation_updates_messages_and_profile_together(self):
        chat = "1202555111@s.whatsapp.net"

        self.receive(chat, "Buenas tardes, quisiera información sobre el curso de "
                           "seguridad del paciente.", message_id="WAMID-501-1")
        self.reply(chat, "El equipo compartira el programa y su precio.")
        self.receive(chat, "Gracias. ¿También aplican la encuesta de cultura de "
                           "seguridad en hospitales?", message_id="WAMID-501-2")

        stored = self.messages_for(chat)
        self.assertEqual(len(stored), 3)
        self.assertEqual(sorted(m["direction"] for m in stored),
                         ["inbound", "inbound", "outbound"])

        self.assertEqual(self.profile_count(chat), 1)
        self.assertEqual(self.categories(chat), ["Research", "Training"])
        self.assertEqual(self.do_not_contact(chat), 0)

    def test_two_conversations_stay_separate(self):
        training_chat = "1202555112@s.whatsapp.net"
        research_chat = "1202555102@s.whatsapp.net"

        self.receive(training_chat, "Quisiera información sobre el curso de "
                                    "seguridad del paciente.")
        self.receive(research_chat, "Nos invitaron a participar en la encuesta de "
                                    "cultura de seguridad.")
        self.receive(research_chat, "Por favor dejen de contactarme.")

        self.assertEqual(len(self.messages_for(training_chat)), 1)
        self.assertEqual(len(self.messages_for(research_chat)), 2)
        self.assertEqual(self.categories(training_chat), ["Training"])
        self.assertEqual(self.categories(research_chat), ["Research"])
        self.assertEqual(self.do_not_contact(training_chat), 0)
        self.assertEqual(self.do_not_contact(research_chat), 1)

    def test_redelivered_message_does_not_duplicate_anything(self):
        chat = "1202555113@s.whatsapp.net"
        text = "Deseo conocer un curso de seguridad del paciente."

        self.receive(chat, text, message_id="WAMID-701")
        self.receive(chat, text, message_id="WAMID-701")

        self.assertEqual(len(self.messages_for(chat)), 1)
        self.assertEqual(self.profile_count(chat), 1)
        self.assertEqual(self.categories(chat), ["Training"])


class InterestLifecycle(IntegrationTestBase):
    """An interest can be activated, deactivated, and reactivated without
    creating duplicate rows, and its status and timestamps follow along."""

    def setUp(self):
        super().setUp()
        result = pc.classify_profile_text(
            "Deseo conocer un curso de seguridad del paciente."
        )
        self.assertTrue(result["activate_interests"],
                        "classifier returned no interest to use for the lifecycle test")
        self.interest = result["activate_interests"][0]
        self.chat = "1202555114@s.whatsapp.net"

    def _apply(self, **update):
        db.apply_customer_profile_update(self.db_path, self.chat, update)
        return self.interest_rows(self.chat, self.interest["key"])

    def test_active_then_inactive_then_active(self):
        rows = self._apply(activate_interests=[self.interest], categories=["Training"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "active")
        self.assertIsNotNone(rows[0]["last_activated_at"])

        rows = self._apply(deactivate_interests=[self.interest])
        self.assertEqual(len(rows), 1, "deactivation created a duplicate interest row")
        self.assertEqual(rows[0]["status"], "inactive")
        self.assertIsNotNone(rows[0]["last_deactivated_at"])

        rows = self._apply(activate_interests=[self.interest])
        self.assertEqual(len(rows), 1, "reactivation created a duplicate interest row")
        self.assertEqual(rows[0]["status"], "active")

    def test_deactivating_an_interest_keeps_the_profile(self):
        self._apply(activate_interests=[self.interest], categories=["Training"])
        self._apply(deactivate_interests=[self.interest])

        self.assertEqual(self.profile_count(self.chat), 1)
        self.assertIn("Training", self.categories(self.chat))


if __name__ == "__main__":
    unittest.main(verbosity=2)
