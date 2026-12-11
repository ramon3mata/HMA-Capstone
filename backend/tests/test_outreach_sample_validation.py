"""
Team B outreach sample-profile validation (Sprint 3, adapted in Sprint 4).

Runs the eight Sprint 2 sample profiles through the implemented
candidate-selection logic and checks each actual decision against the
decision the Sprint 2 document expects. A profile passes only when the
YES/NO decision, the failing rule numbers, and the exclusion codes all match.

All eight samples are stored together in one temporary database built with
the real ensure_database() schema. Each sample's last inbound message is sent
as a simulated Meta event through the real webhook handler, then everything
is evaluated by select_outreach_candidates().

Run from the backend directory:
    cd ~/outlook-ai/backend
    python3 -m unittest discover -s tests -p "test_outreach_sample_validation.py" -v

Generate the written report:
    python3 tests/outreach_validation_report.py
"""

import gc
import tempfile
import unittest
from pathlib import Path

from outreach_sample_profiles import (
    DEFAULT_INBOUND_TEXT,
    NOW,
    SAMPLE_INBOUND_TEXT,
    SAMPLE_PROFILES,
    compare_with_expected,
    evaluate_sample_profiles,
    sample_wa_id,
)

from db import ensure_database  # noqa: E402  (path set by test_outreach_candidates)
from profile_classifier import classify_profile_text  # noqa: E402


class SampleProfileValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(
            prefix="teamb-outreach-samples-", ignore_cleanup_errors=True
        )
        cls.db_path = Path(cls._tmp.name) / "valentina.sqlite3"
        ensure_database(cls.db_path)

        # Keyed by the anon_user label from Sprint 2.
        cls.results = evaluate_sample_profiles(cls.db_path, NOW)
        cls.samples = {sample["chat_id"]: sample for sample in SAMPLE_PROFILES}

    @classmethod
    def tearDownClass(cls):
        gc.collect()
        cls._tmp.cleanup()

    def assertMatchesSprint2(self, chat_id: str):
        comparison = compare_with_expected(self.samples[chat_id], self.results[chat_id])
        sample = comparison["sample"]
        detail = (
            f"{chat_id} ({sample['title']}): expected {comparison['expected']} "
            f"{sample['expected_codes']}, got {comparison['actual']} "
            f"{comparison['actual_codes']}"
        )
        self.assertTrue(comparison["decision_matches"], detail)
        self.assertTrue(comparison["rules_match"], detail)
        self.assertTrue(comparison["codes_match"], detail)

    def test_all_sample_profiles_are_evaluated(self):
        self.assertEqual(set(self.results), set(self.samples))
        self.assertEqual(len(self.results), 8)

    def test_samples_were_created_through_the_meta_webhook(self):
        for label, result in self.results.items():
            with self.subTest(sample=label):
                self.assertEqual(result["chat_id"], sample_wa_id(self.samples[label]))
                self.assertEqual(
                    result["days_inactive"], self.samples[label]["days_inactive"]
                )

    def test_inbound_texts_do_not_add_tags(self):
        # Otherwise the classifier would change the Sprint 2 profiles.
        for text in set(SAMPLE_INBOUND_TEXT.values()) | {DEFAULT_INBOUND_TEXT}:
            with self.subTest(text=text):
                classification = classify_profile_text(text)
                self.assertEqual(classification["categories"], [])
                self.assertEqual(classification["activate_interests"], [])
                self.assertIsNone(classification["do_not_contact"])

    def test_profile_1_standard_training_candidate(self):
        self.assertMatchesSprint2("fictional_user_101")
        self.assertEqual(self.results["fictional_user_101"]["eligible_categories"], ["Training"])

    def test_profile_2_standard_research_candidate(self):
        self.assertMatchesSprint2("fictional_user_102")
        self.assertEqual(self.results["fictional_user_102"]["eligible_categories"], ["Research"])

    def test_profile_3_training_and_research_multi_category(self):
        self.assertMatchesSprint2("fictional_user_103")
        self.assertEqual(
            self.results["fictional_user_103"]["eligible_categories"],
            ["Research", "Training"],
        )

    def test_profile_4_too_recent_contact(self):
        self.assertMatchesSprint2("fictional_user_104")

    def test_profile_5_explicit_opt_out(self):
        self.assertMatchesSprint2("fictional_user_105")

    def test_profile_6_vague_insufficient_topic(self):
        self.assertMatchesSprint2("fictional_user_106")

    def test_profile_7_stale_beyond_maximum_window(self):
        self.assertMatchesSprint2("fictional_user_107")

    def test_profile_8_cooldown_between_attempts(self):
        self.assertMatchesSprint2("fictional_user_108")

    def test_candidates_have_reasons_and_non_candidates_have_exclusions(self):
        for chat_id, result in self.results.items():
            with self.subTest(chat_id=chat_id):
                self.assertTrue(result["primary_reason"])
                if result["is_candidate"]:
                    self.assertEqual(len(result["qualification_reasons"]), 5)
                    self.assertEqual(result["proposed_outreach_status"], "PENDING_APPROVAL")
                else:
                    self.assertTrue(result["exclusion_reasons"])
                    self.assertIsNone(result["proposed_outreach_status"])


if __name__ == "__main__":
    unittest.main()
