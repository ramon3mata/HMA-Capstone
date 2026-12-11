"""
Team B profile classifier regression tests (Sprint 3).

Covers the Sprint 1 test conversations (cases 1-8) and the Sprint 2 edge
cases (cases 9-15) from docs/test-conversations.md and
docs/test-conversations-edge-cases.md.

The classifier is called directly, so no API server needs to be running.

Run from the backend directory:
    cd ~/outlook-ai/backend
    python3 -m unittest discover -s tests -p "test_profile_regression.py" -v

Known Sprint 2 gaps (cases 3, 4 and 8) are marked expectedFailure. While the
gap exists they report "expected failure" and do not break the run. When the
classifier fix lands they will report "unexpected success": that is the signal
the fix worked, and the expectedFailure decorator should then be removed.
"""

import unittest

import profile_classifier as pc


def classify_turns(turns):
    """Classify each contact message separately and combine the results,
    the same way a profile builds up over a conversation. HMA replies are
    never sent to the classifier."""
    categories = []
    interests = []
    do_not_contact = None

    for turn in turns:
        result = pc.classify_profile_text(turn)

        for category in result.get("categories") or []:
            if category not in categories:
                categories.append(category)

        interests.extend(result.get("activate_interests") or [])

        if result.get("do_not_contact"):
            do_not_contact = True

    return {
        "categories": categories,
        "interests": interests,
        "do_not_contact": do_not_contact,
    }


def interest_keys(result):
    return [str(i.get("key", "")) for i in result["interests"]]


def interest_categories(result):
    return [str(i.get("category", "")) for i in result["interests"]]


class Sprint1Cases(unittest.TestCase):
    """The original eight test conversations."""

    def test_case01_patient_safety_course(self):
        r = classify_turns([
            "Buenas tardes, quisiera información sobre el curso de seguridad "
            "del paciente. ¿Cuándo inicia la próxima cohorte y cuál es el costo?",
            "Perfecto, gracias. Lo consulto con mi jefe y le escribo.",
        ])
        self.assertCountEqual(r["categories"], ["Training"])
        self.assertTrue(
            any("patient_safety" in k for k in interest_keys(r)),
            f"expected a patient safety interest, got {interest_keys(r)}",
        )
        self.assertIsNone(r["do_not_contact"])

    def test_case02_hospital_survey(self):
        r = classify_turns([
            "Hola, soy de calidad del Hospital Nacional. Nos invitaron a "
            "participar en la encuesta de cultura de seguridad. ¿Cómo la "
            "aplicamos al personal?",
            "Gracias, lo reviso con el comité de calidad.",
        ])
        self.assertCountEqual(r["categories"], ["Research"])
        self.assertIn("Research", interest_categories(r))
        self.assertIsNone(r["do_not_contact"])

    def test_case03_leadership_training_portuguese(self):
        # Known Sprint 2 gap: Portuguese Training messages return nothing.
        r = classify_turns([
            "Boa tarde. Temos interesse em formação em liderança para gestores "
            "hospitalares. Vocês oferecem algo nessa linha?",
            "Por favor, envie.",
        ])
        self.assertCountEqual(r["categories"], ["Training"])

    def test_case04_survey_and_training_together(self):
        # Known Sprint 2 gap: mixed requests return Research only.
        r = classify_turns([
            "Estamos aplicando la encuesta de cultura de seguridad este año y "
            "además queremos capacitar a 20 jefes de servicio. ¿Se puede hacer "
            "todo con ustedes?",
            "Idealmente antes de fin de año. Les escribo cuando tenga la aprobación.",
        ])
        self.assertCountEqual(r["categories"], ["Training", "Research"])

    def test_case05_vendor_gets_no_category(self):
        # Sprint 3 planning: no automatic Other. Empty is the correct result.
        r = classify_turns([
            "Good morning, we're a translation services company and would like "
            "to offer our services for your training materials.",
        ])
        self.assertEqual(r["categories"], [])
        self.assertEqual(r["interests"], [])

    def test_case06_too_short_is_not_guessed(self):
        r = classify_turns(["Info?"])
        self.assertEqual(r["categories"], [])
        self.assertEqual(r["interests"], [])

    def test_case07_opt_out_sets_do_not_contact(self):
        r = classify_turns(["Gracias, pero por favor no me contacten más."])
        self.assertTrue(r["do_not_contact"])
        self.assertEqual(r["categories"], [])

    def test_case08_generic_course_inquiry(self):
        # Known Sprint 2 gap: "curso" with no named subject returns nothing.
        r = classify_turns([
            "¿Todavía hay cupo para el curso de octubre?",
            "Gracias, me inscribo esta semana.",
        ])
        self.assertCountEqual(r["categories"], ["Training"])


class Sprint2EdgeCases(unittest.TestCase):
    """The additional edge cases reviewed by Ramon in Sprint 2."""

    @unittest.skip("Group chats are not a classifier decision; nothing to "
                   "classify. Belongs with chat-type filtering.")
    def test_case09_group_chat(self):
        pass

    @unittest.skip("Returning contact is a same-chat_id persistence check, "
                   "not a classifier check. Covered by the persistence tests.")
    def test_case10_returning_contact(self):
        pass

    @unittest.skip("Known limitation: identity resolution across phone-number "
                   "formats is a future concern, likely Team A's.")
    def test_case11_two_number_formats(self):
        pass

    def test_case12_interest_changes_between_conversations(self):
        january = classify_turns([
            "¿Tienen algo de liderazgo para jefes de enfermería?",
        ])
        june = classify_turns([
            "Ya no estoy en ese rol. Ahora llevo calidad y me interesa la "
            "encuesta de cultura de seguridad.",
        ])
        self.assertIn("Training", january["categories"])
        self.assertIn("Research", june["categories"])

    def test_case13_voice_note_invents_nothing(self):
        r = classify_turns(["[audio]", "[audio]"])
        self.assertEqual(r["categories"], [])
        self.assertEqual(r["interests"], [])

    def test_case14_forwarded_for_a_friend(self):
        # The interest is real, so Training is expected here. Whether this is
        # a weak lead (it is for a third party) is an outreach decision, not a
        # classifier one, and is not tested at this layer.
        r = classify_turns([
            "Hola, me reenviaron esto de un colega: \"Inscripciones abiertas "
            "para el diplomado de seguridad del paciente.\" ¿Es de ustedes?",
            "Es para una amiga, yo se lo paso.",
        ])
        self.assertIn("Training", r["categories"])

    def test_case15_opt_out_after_real_interest(self):
        r = classify_turns([
            "Buenas, ¿cuánto cuesta el diplomado de seguridad del paciente?",
            "Gracias. Está fuera de nuestro presupuesto por ahora, mejor no me "
            "escriban más sobre cursos.",
        ])
        self.assertIn("Training", r["categories"])
        self.assertTrue(r["do_not_contact"])


class DoNotContactWins(unittest.TestCase):
    """An opt-out in the same message as a real interest must still win."""

    def test_opt_out_beats_interest_in_one_message(self):
        result = pc.classify_profile_text(
            "Me interesa el diplomado de seguridad del paciente, pero por favor "
            "no me contacten más."
        )
        self.assertTrue(result["do_not_contact"])
        self.assertEqual(result["categories"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
