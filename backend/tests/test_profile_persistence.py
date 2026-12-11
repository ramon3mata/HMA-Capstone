"""
Team B profile persistence regression tests (Sprint 3).

Runs real classifier output through apply_customer_profile_update() into a
throwaway SQLite database and checks what was saved. This is the same path a
WhatsApp message takes: classify the text, then apply the result to the
profile for that chat_id.

Every test uses its own temporary database. The real project database is
never opened.

Run from the backend directory:
    cd ~/outlook-ai/backend
    python3 -m unittest discover -s tests -p "test_profile_persistence.py" -v
"""

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

# Point the app's default data directory at a temp folder before importing
# db.py, so nothing can be created in the real data directory by accident.
_SAFE_DATA_DIR = tempfile.mkdtemp(prefix="teamb-tests-")
os.environ["VALENTINA_DATA_DIR"] = _SAFE_DATA_DIR

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(_REPO_ROOT / "apps" / "windows-client" / "backend"))

import db  # noqa: E402  (apps/windows-client/backend/db.py)
import profile_classifier as pc  # noqa: E402  (backend/profile_classifier.py)


class ProfilePersistenceTestBase(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self._tmp.name) / "test.sqlite"
        db.ensure_database(self.db_path)

    def tearDown(self):
        self._tmp.cleanup()

    # --- helpers -----------------------------------------------------------

    def send(self, chat_id, text):
        """Classify one contact message and save the result to the profile."""
        update = pc.classify_profile_text(text)
        db.apply_customer_profile_update(self.db_path, chat_id, update)
        return update

    def _query(self, sql, params=()):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in connection.execute(sql, params).fetchall()]
        finally:
            connection.close()

    def profile_count(self, chat_id):
        return len(self._query(
            "SELECT id FROM customer_profiles WHERE chat_id = ?", (chat_id,)
        ))

    def do_not_contact(self, chat_id):
        rows = self._query(
            "SELECT do_not_contact FROM customer_profiles WHERE chat_id = ?",
            (chat_id,),
        )
        return rows[0]["do_not_contact"] if rows else None

    def categories(self, chat_id):
        rows = self._query(
            """
            SELECT c.category
            FROM customer_profile_categories c
            JOIN customer_profiles p ON p.id = c.profile_id
            WHERE p.chat_id = ?
            """,
            (chat_id,),
        )
        return sorted(r["category"] for r in rows)

    def interests(self, chat_id):
        """Return {interest_key: status} for a chat_id."""
        rows = self._query(
            """
            SELECT i.interest_key, i.status
            FROM customer_profile_interests i
            JOIN customer_profiles p ON p.id = i.profile_id
            WHERE p.chat_id = ?
            """,
            (chat_id,),
        )
        return {r["interest_key"]: r["status"] for r in rows}


class SameChatIdUpdates(ProfilePersistenceTestBase):

    def test_returning_contact_updates_one_profile(self):
        # Edge case 10: the same contact writes again later.
        chat = "1202555107@s.whatsapp.net"
        self.send(chat, "Buenas tardes, quisiera información sobre el curso de "
                        "seguridad del paciente. ¿Cuándo inicia la próxima cohorte?")
        self.send(chat, "Hola de nuevo. Al final no alcancé la cohorte de marzo. "
                        "¿Cuándo abren la siguiente?")

        self.assertEqual(self.profile_count(chat), 1,
                         "a second message created a second profile")
        self.assertIn("Training", self.categories(chat))
        self.assertTrue(
            any("patient_safety" in k and s == "active"
                for k, s in self.interests(chat).items()),
            f"patient safety interest lost after second message: {self.interests(chat)}",
        )

    def test_categories_accumulate_across_conversations(self):
        # Edge case 12: Training first, Research later, same contact.
        chat = "1202555100@s.whatsapp.net"
        self.send(chat, "¿Tienen algo de liderazgo para jefes de enfermería?")
        self.send(chat, "Ya no estoy en ese rol. Ahora llevo calidad y me interesa "
                        "la encuesta de cultura de seguridad.")

        self.assertEqual(self.profile_count(chat), 1)
        self.assertEqual(self.categories(chat), ["Research", "Training"])

    def test_message_with_no_signal_changes_nothing(self):
        chat = "1202555103@s.whatsapp.net"
        self.send(chat, "Buenas tardes, quisiera información sobre el curso de "
                        "seguridad del paciente.")
        before = (self.categories(chat), self.interests(chat))

        self.send(chat, "Info?")

        self.assertEqual((self.categories(chat), self.interests(chat)), before)


class DoNotContactPersistence(ProfilePersistenceTestBase):

    def test_opt_out_is_saved(self):
        chat = "1202555104@s.whatsapp.net"
        self.send(chat, "Gracias, pero por favor no me contacten más.")
        self.assertEqual(self.do_not_contact(chat), 1)

    def test_opt_out_survives_a_later_message(self):
        # Edge case 15, extended: real interest, then opt-out, then the contact
        # writes again about a course. The opt-out must not be cleared.
        chat = "1202555118@s.whatsapp.net"
        self.send(chat, "Buenas, ¿cuánto cuesta el diplomado de seguridad del paciente?")
        self.send(chat, "Gracias. Está fuera de nuestro presupuesto por ahora, "
                        "mejor no me escriban más sobre cursos.")
        self.assertEqual(self.do_not_contact(chat), 1, "opt-out was not saved")

        self.send(chat, "Una pregunta, ¿el curso de seguridad del paciente es en línea?")

        self.assertEqual(self.do_not_contact(chat), 1,
                         "a later message cleared the opt-out")


class CustomerSeparation(ProfilePersistenceTestBase):

    def test_two_contacts_never_share_profile_data(self):
        # Success measure: zero cases of one customer's information appearing
        # in another customer's profile.
        training_chat = "1202555108@s.whatsapp.net"
        research_chat = "1202555101@s.whatsapp.net"

        self.send(training_chat, "Quisiera información sobre el curso de "
                                 "seguridad del paciente.")
        self.send(research_chat, "Nos invitaron a participar en la encuesta de "
                                 "cultura de seguridad.")

        self.assertEqual(self.categories(training_chat), ["Training"])
        self.assertEqual(self.categories(research_chat), ["Research"])
        self.assertTrue(set(self.interests(training_chat)).isdisjoint(
            self.interests(research_chat)))

    def test_opt_out_does_not_leak_to_other_contacts(self):
        opted_out = "1202555105@s.whatsapp.net"
        other = "1202555106@s.whatsapp.net"

        self.send(opted_out, "Por favor no me contacten más.")
        self.send(other, "Quisiera información sobre el curso de seguridad del paciente.")

        self.assertEqual(self.do_not_contact(opted_out), 1)
        self.assertEqual(self.do_not_contact(other), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
