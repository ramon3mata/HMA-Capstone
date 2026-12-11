"""Sprint 5: Portuguese classification fixes in profile_classifier.py.

Covers the three Portuguese gaps found in Sprint 4/5 validation:
  1. Portuguese opt-out requests must set do_not_contact.
  2. Portuguese research/survey requests must be classified as Research.
  3. Portuguese congress / registration requests must be classified as Training.

Also guards against the fixes leaking into other cases: Portuguese, Spanish
and English messages that only look similar must NOT become opt-outs, and
existing Spanish/English opt-outs must still work.

All text is synthetic. Calls the classifier directly (no database).
"""

import sys
import unittest
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from profile_classifier import classify_profile_text  # noqa: E402


class PortugueseOptOut(unittest.TestCase):

    PHRASES = [
        "Por favor, não entrem mais em contato comigo.",
        "Não entre em contato comigo.",
        "Não quero mais receber mensagens.",
        "Não queremos receber mensagens.",
        "Parem de me enviar mensagens, por favor.",
        "Pare de me mandar mensagens.",
        "Não me mandem mais mensagens.",
        "Não me contatem mais.",
        "Por favor, me removam da lista.",
        "Removam-me da lista, obrigado.",
        "NÃO ME LIGUEM MAIS",
    ]

    def test_portuguese_opt_out_sets_do_not_contact(self):
        for text in self.PHRASES:
            with self.subTest(text=text):
                r = classify_profile_text(text)
                self.assertTrue(r["do_not_contact"])
                self.assertEqual(r["categories"], [])
                self.assertEqual(r["activate_interests"], [])

    def test_opt_out_wins_over_interest_in_same_message(self):
        r = classify_profile_text(
            "Já fiz o treinamento de liderança, agora não quero mais receber mensagens."
        )
        self.assertTrue(r["do_not_contact"])


class PortugueseResearch(unittest.TestCase):

    def test_survey_request_is_research(self):
        for text in (
            "Queremos aplicar uma pesquisa de cultura de segurança do paciente no nosso hospital.",
            "Vocês podem me enviar o questionário?",
            "Queremos fazer um estudo sobre segurança do paciente.",
        ):
            with self.subTest(text=text):
                r = classify_profile_text(text)
                self.assertIn("Research", r["categories"])
                self.assertIsNone(r["do_not_contact"])


class PortugueseCongressRegistration(unittest.TestCase):

    def test_congress_and_registration_are_training(self):
        for text in (
            "Gostaria de mais informações sobre o congresso.",
            "Como faço para fazer a inscrição?",
            "Quero me inscrever no congresso, como faço a inscrição?",
            "Temos interesse no treinamento para nossa equipe.",
        ):
            with self.subTest(text=text):
                r = classify_profile_text(text)
                self.assertIn("Training", r["categories"])
                self.assertIsNone(r["do_not_contact"])


class NoFalseOptOuts(unittest.TestCase):
    """Messages that share words with the new patterns must not opt out."""

    def test_similar_messages_are_not_opt_outs(self):
        for text in (
            "Pode me enviar a lista de cursos?",
            "Não quero perder o congresso, como faço a inscrição?",
            "Não tenho interesse nesse curso, mas quero saber da pesquisa.",
            "¿Me pueden enviar la lista de cursos?",
            "No quiero perderme el congreso.",
            "Más que nada para saber y no molestar luego.",
            "Please send me the list of courses.",
            "Ok, obrigado.",
        ):
            with self.subTest(text=text):
                self.assertIsNone(classify_profile_text(text)["do_not_contact"])

    def test_existing_spanish_and_english_opt_outs_still_work(self):
        for text in (
            "Por favor no me contacten más.",
            "No me escriban más.",
            "Please stop contacting me.",
            "Do not contact me.",
        ):
            with self.subTest(text=text):
                self.assertTrue(classify_profile_text(text)["do_not_contact"])


if __name__ == "__main__":
    unittest.main()
