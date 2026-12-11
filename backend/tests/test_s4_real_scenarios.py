"""Fictional multilingual conversation regression scenarios."""

import os
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent
_BACKEND_DIR = _TESTS_DIR.parent
_APP_BACKEND_DIR = _BACKEND_DIR.parent / "apps" / "windows-client" / "backend"
for _p in (_BACKEND_DIR, _APP_BACKEND_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

os.environ.setdefault("VALENTINA_DATA_DIR", tempfile.mkdtemp(prefix="s4_real_"))

from db import ensure_database, apply_customer_profile_update  # noqa: E402
from profile_classifier import classify_profile_text  # noqa: E402
from whatsapp_event_normalizer import normalize_meta_event  # noqa: E402


def meta_payload(wa_id, message_id, body, timestamp):
    return {
        "object": "whatsapp_business_account",
        "entry": [{
            "id": "synthetic-business-account",
            "changes": [{
                "field": "messages",
                "value": {
                    "messaging_product": "whatsapp",
                    "contacts": [{"profile": {"name": "Synthetic Customer"}, "wa_id": wa_id}],
                    "messages": [{
                        "from": wa_id,
                        "id": message_id,
                        "timestamp": str(timestamp),
                        "text": {"body": body},
                        "type": "text",
                    }],
                },
            }],
        }],
    }


class RealScenarioBase(unittest.TestCase):

    WA_ID = "15550200001"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "team_b.sqlite"
        ensure_database(self.db_path)
        self._n = 0

    def tearDown(self):
        self._tmp.cleanup()

    def conversation(self, turns):
        """Send each customer turn as its own Meta event. Returns chat_id."""
        chat_id = None
        for body in turns:
            self._n += 1
            event = normalize_meta_event(
                meta_payload(self.WA_ID, f"wamid.s4real-{self._n:03d}",
                             body, 1793133000 + self._n * 3600),
                team_b_db_path=self.db_path,
            )
            apply_customer_profile_update(
                self.db_path, event["chat_id"], classify_profile_text(event["message"])
            )
            chat_id = event["chat_id"]
        return chat_id

    def _rows(self, sql, params):
        with closing(sqlite3.connect(self.db_path)) as c, c:
            return c.execute(sql, params).fetchall()

    def categories(self, chat_id):
        return sorted({r[0] for r in self._rows(
            "SELECT c.category FROM customer_profile_categories c "
            "JOIN customer_profiles p ON p.id = c.profile_id WHERE p.chat_id = ?",
            (chat_id,))})

    def do_not_contact(self, chat_id):
        rows = self._rows("SELECT do_not_contact FROM customer_profiles WHERE chat_id = ?",
                          (chat_id,))
        return bool(rows and rows[0][0])


class RealScenariosThatPass(RealScenarioBase):
    """Fictional scenarios covering classifier behavior."""

    def test_r01_past_participant_asks_about_paid_program(self):
        chat = self.conversation(['Me interesa un curso de seguridad del paciente.', 'Cuanto dura el curso?', 'Cuando termina la inscripcion?'])
        self.assertIn("Training", self.categories(chat))
        self.assertFalse(self.do_not_contact(chat))

    def test_r02_survey_respondent_wants_free_course(self):
        chat = self.conversation(['Busco un curso de seguridad del paciente.', 'Complete una encuesta de investigacion.', 'Como puedo participar?'])
        self.assertEqual(self.categories(chat), ["Research", "Training"])

    def test_r03_english_enrolled_student_program_group(self):
        chat = self.conversation(['Could I join the leadership program discussion group?', 'Please share the group link.'])
        self.assertIn("Training", self.categories(chat))

    def test_r04_polite_no_molestar_is_not_an_opt_out(self):
        chat = self.conversation(['El resultado de mi evaluacion llega por correo?', 'Pregunto ahora para no molestar mas adelante. Gracias.'])
        self.assertFalse(self.do_not_contact(chat))

    def test_r05_enrolled_student_logistics_has_no_interest(self):
        chat = self.conversation(['Debo repetir la prueba de la primera unidad?', 'El ejercicio es individual?', 'Gracias por su ayuda.'])
        self.assertEqual(self.categories(chat), [])

    def test_r06_decline_then_return_keeps_training_and_no_opt_out(self):
        chat = self.conversation(['Busco informacion sobre un certificado de gestion de calidad.', 'Hay becas disponibles?', 'Esta vez no puedo participar.', 'Me interesa el curso del siguiente semestre.'])
        self.assertIn("Training", self.categories(chat))
        self.assertFalse(self.do_not_contact(chat))


class RealScenarioGaps(RealScenarioBase):
    """Fictional scenarios covering known classifier limitations."""

    @unittest.expectedFailure
    def test_g01_new_lead_health_courses_missed(self):
        chat = self.conversation(['Hola.', 'Busco informacion sobre cursos del area de la salud.', 'Me interesa la salud publica.', 'Como se paga y cuando inicia?', 'Hay una pasantia?'])
        self.assertIn("Training", self.categories(chat))

    # Fixed in Sprint 5: Portuguese congress/registration words added to the
    # classifier's training context. Kept as a regression guard.
    def test_g02_portuguese_congress_signup_missed(self):
        chat = self.conversation(['Ola.', 'Quero saber mais sobre o congresso.', 'Voltarei a falar mais tarde.', 'Como posso fazer minha inscricao?'])
        self.assertIn("Training", self.categories(chat))

    @unittest.expectedFailure
    def test_g03_vague_informes_is_not_research(self):
        chat = self.conversation(['Informes', 'Quisiera informes, por favor.', 'Pueden orientarme?'])
        self.assertEqual(self.categories(chat), [])

    @unittest.expectedFailure
    def test_g04_event_participation_is_not_research(self):
        chat = self.conversation(['Buen dia.', 'Deseo registrar mi participacion en el evento.', 'Ya me registre.'])
        self.assertNotIn("Research", self.categories(chat))

    @unittest.expectedFailure
    def test_g05_survey_plus_training_in_one_message(self):
        chat = self.conversation(['Hola.', 'Complete una encuesta y busco informacion sobre capacitacion.'])
        self.assertEqual(self.categories(chat), ["Research", "Training"])


if __name__ == "__main__":
    unittest.main()
