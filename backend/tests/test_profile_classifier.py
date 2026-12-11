import unittest

from profile_classifier import classify_profile_text


class TestProfileClassifierSprint3Gaps(unittest.TestCase):

    def test_portuguese_training_leadership(self):
        result = classify_profile_text(
            "Temos interesse em formação em liderança para gestores hospitalares"
        )

        self.assertIn("Training", result["categories"])

        active_keys = {
            interest["key"]
            for interest in result["activate_interests"]
        }

        self.assertIn(
            "training.subject.leadership",
            active_keys,
        )

    def test_mixed_training_and_research(self):
        result = classify_profile_text(
            "We are interested in the safety culture survey and also want "
            "to train our department heads."
        )

        self.assertIn("Training", result["categories"])
        self.assertIn("Research", result["categories"])

        active_keys = {
            interest["key"]
            for interest in result["activate_interests"]
        }

        self.assertIn(
            "training.organizational_group",
            active_keys,
        )
        self.assertIn(
            "research.survey_instrument",
            active_keys,
        )

    def test_generic_course_inquiry_is_training_without_specific_interest(self):
        result = classify_profile_text(
            "¿Todavía hay cupo para el curso de octubre?"
        )

        self.assertEqual(
            ["Training"],
            result["categories"],
        )
        self.assertEqual(
            [],
            result["activate_interests"],
        )
        self.assertEqual(
            [],
            result["deactivate_interests"],
        )


if __name__ == "__main__":
    unittest.main()