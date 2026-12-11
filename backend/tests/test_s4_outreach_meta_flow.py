"""
Team B outreach candidate selection under the Meta webhook flow (Sprint 4).

Builds realistic customer profiles only through simulated Meta events sent
to the real webhook handler (normalize -> classify -> profile update ->
inbound activity), then checks that candidate selection still applies the
Sprint 2 rules correctly. Also covers legacy Baileys-path customers, since
their history lives in the old `messages` table.

All scenarios share one temporary database, like real local storage. The
real project database is never opened, and nothing is sent.

Run from the backend directory:
    cd ~/outlook-ai/backend
    python3 -m unittest discover -s tests -p "test_s4_outreach_meta_flow.py" -v
"""

import gc
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from outreach_sample_profiles import (
    META_SCENARIOS,
    NOW,
    compare_with_expected,
    evaluate_meta_scenarios,
)

from db import ensure_database  # noqa: E402  (path set by test_outreach_candidates)


class MetaFlowOutreachTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(
            prefix="teamb-outreach-meta-", ignore_cleanup_errors=True
        )
        cls.db_path = Path(cls._tmp.name) / "valentina.sqlite3"
        ensure_database(cls.db_path)

        cls.results = evaluate_meta_scenarios(cls.db_path, NOW)
        cls.scenarios = {scenario["id"]: scenario for scenario in META_SCENARIOS}

    @classmethod
    def tearDownClass(cls):
        gc.collect()
        cls._tmp.cleanup()

    def assertScenario(self, scenario_id: str):
        scenario = self.scenarios[scenario_id]
        comparison = compare_with_expected(scenario, self.results[scenario["chat_id"]])
        detail = (
            f"{scenario_id} ({scenario['title']}): expected {comparison['expected']} "
            f"{scenario['expected_codes']}, got {comparison['actual']} "
            f"{comparison['actual_codes']}"
        )
        self.assertTrue(comparison["passed"], detail)
        return comparison["result"]

    def _count(self, sql: str, *params) -> int:
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            return connection.execute(sql, params).fetchone()[0]

    def test_one_profile_per_customer(self):
        self.assertEqual(
            set(self.results),
            {scenario["chat_id"] for scenario in META_SCENARIOS},
        )

    def test_m1_training_interest_from_meta_qualifies(self):
        result = self.assertScenario("M1")
        self.assertIn("training.subject.leadership", result["topic_tags"])
        self.assertEqual(result["days_inactive"], 120)

    def test_m2_research_interest_from_meta_qualifies(self):
        result = self.assertScenario("M2")
        self.assertEqual(result["eligible_categories"], ["Research"])

    def test_m3_price_question_is_not_a_topic(self):
        self.assertScenario("M3")

    def test_m4_opt_out_message_excludes_profile(self):
        self.assertScenario("M4")
        self.assertEqual(
            self._count(
                "SELECT do_not_contact FROM customer_profiles WHERE chat_id = ?",
                "15550109004",
            ),
            1,
        )

    def test_m5_newest_event_resets_inactivity(self):
        self.assertEqual(self.assertScenario("M5")["days_inactive"], 10)

    def test_m6_out_of_order_event_does_not_move_inactivity_back(self):
        self.assertEqual(self.assertScenario("M6")["days_inactive"], 10)

    def test_m7_duplicate_event_does_not_duplicate_data(self):
        self.assertScenario("M7")
        self.assertEqual(
            self._count(
                """
                SELECT COUNT(*)
                FROM customer_outreach_state AS s
                JOIN customer_profiles AS p ON p.id = s.profile_id
                WHERE p.chat_id = ?
                """,
                "15550109007",
            ),
            1,
        )

    def test_m8_legacy_messages_still_count(self):
        result = self.assertScenario("M8")
        self.assertEqual(result["days_inactive"], 150)

    def test_m9_meta_event_keeps_legacy_chat_id(self):
        self.assertEqual(self.assertScenario("M9")["days_inactive"], 5)
        self.assertEqual(
            self._count(
                "SELECT COUNT(*) FROM customer_profiles WHERE chat_id LIKE ?",
                "15550109009%",
            ),
            1,
        )

    def test_m10_reply_during_sequence_ends_it(self):
        self.assertScenario("M10")

    def test_m11_stale_meta_customer_is_excluded(self):
        self.assertScenario("M11")


if __name__ == "__main__":
    unittest.main()
