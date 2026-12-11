import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rag_api
import rag_service


REPO_ROOT = Path(__file__).resolve().parents[2]
WINDOWS_DB_FILE = (
    REPO_ROOT / "apps" / "windows-client" / "backend" / "db.py"
)

spec = importlib.util.spec_from_file_location(
    "windows_client_db_for_integration_tests",
    WINDOWS_DB_FILE,
)
windows_db = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(windows_db)


class SharedIntegrationBaselineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        temp_root = Path(self.temp_dir.name)

        # Keep Team A memory and Team B profile persistence isolated,
        # matching the real combined architecture.
        self.memory_db = temp_root / "team_a_memory.sqlite"
        self.profile_db = temp_root / "team_b_profile.sqlite"

        self.memory_db_patch = patch.object(
            rag_service,
            "FEEDBACK_DB_PATH",
            self.memory_db,
        )
        self.memory_db_patch.start()

        windows_db.ensure_database(self.profile_db)

    def tearDown(self):
        self.memory_db_patch.stop()
        self.temp_dir.cleanup()

    def _classify_and_persist_profile(self, chat_id: str, text: str):
        classification = rag_api.profile_classify(
            rag_api.ProfileClassificationRequest(text=text)
        )

        profile = windows_db.apply_customer_profile_update(
            self.profile_db,
            chat_id,
            classification,
        )

        return classification, profile

    def _read_profile_state(self, chat_id: str) -> dict:
        connection = sqlite3.connect(self.profile_db)
        connection.row_factory = sqlite3.Row

        try:
            profile = connection.execute(
                """
                SELECT id, chat_id, do_not_contact
                FROM customer_profiles
                WHERE chat_id = ?
                """,
                (chat_id,),
            ).fetchone()

            self.assertIsNotNone(profile)

            profile_id = int(profile["id"])

            categories = [
                row["category"]
                for row in connection.execute(
                    """
                    SELECT category
                    FROM customer_profile_categories
                    WHERE profile_id = ?
                    ORDER BY category
                    """,
                    (profile_id,),
                ).fetchall()
            ]

            interests = [
                (
                    row["interest_key"],
                    row["interest_label"],
                    row["category"],
                    row["status"],
                )
                for row in connection.execute(
                    """
                    SELECT
                        interest_key,
                        interest_label,
                        category,
                        status
                    FROM customer_profile_interests
                    WHERE profile_id = ?
                    ORDER BY interest_key
                    """,
                    (profile_id,),
                ).fetchall()
            ]

            return {
                "chat_id": profile["chat_id"],
                "do_not_contact": bool(profile["do_not_contact"]),
                "categories": categories,
                "interests": interests,
            }

        finally:
            connection.close()

    def test_team_a_and_team_b_routes_exist_in_same_api(self):
        routes = {
            (method, route.path)
            for route in rag_api.app.routes
            for method in getattr(route, "methods", set())
        }

        self.assertIn(("POST", "/profile-classify"), routes)

        self.assertIn(("POST", "/customer-fact"), routes)
        self.assertIn(("GET", "/customer-fact"), routes)
        self.assertIn(("DELETE", "/customer-fact"), routes)

    def test_same_chat_id_supports_memory_and_persisted_profile(self):
        chat_id = "s3-shared-customer-001"
        memory = "Customer is interested in leadership certification."

        memory_result = rag_api.write_customer_fact(
            rag_api.CustomerFactRequest(
                chat_id=chat_id,
                fact=memory,
                message_id=3001,
            )
        )

        self.assertTrue(memory_result["ok"])

        classification, profile = self._classify_and_persist_profile(
            chat_id,
            "I am interested in leadership training.",
        )

        self.assertIn("Training", classification["categories"])
        self.assertEqual(profile["chat_id"], chat_id)

        profile_state = self._read_profile_state(chat_id)

        self.assertEqual(profile_state["chat_id"], chat_id)
        self.assertIn("Training", profile_state["categories"])

        self.assertTrue(
            any(
                label == "Leadership" and status == "active"
                for _, label, _, status in profile_state["interests"]
            )
        )

        stored_memory = rag_api.read_customer_fact(chat_id)

        self.assertTrue(stored_memory["ok"])
        self.assertEqual(stored_memory["fact"], memory)

    def test_profile_update_does_not_modify_team_a_memory(self):
        chat_id = "s3-shared-customer-002"
        memory = "Customer previously asked about HMA training."

        rag_api.write_customer_fact(
            rag_api.CustomerFactRequest(
                chat_id=chat_id,
                fact=memory,
                message_id=3002,
            )
        )

        before = rag_api.read_customer_fact(chat_id)["fact"]

        self._classify_and_persist_profile(
            chat_id,
            "I am interested in patient safety training.",
        )

        after = rag_api.read_customer_fact(chat_id)["fact"]

        self.assertEqual(before, memory)
        self.assertEqual(after, memory)

    def test_memory_update_does_not_modify_team_b_profile(self):
        chat_id = "s3-shared-customer-003"

        self._classify_and_persist_profile(
            chat_id,
            "I am interested in leadership training.",
        )

        profile_before = self._read_profile_state(chat_id)

        result = rag_api.write_customer_fact(
            rag_api.CustomerFactRequest(
                chat_id=chat_id,
                fact="Customer later asked about certification pricing.",
                message_id=3003,
            )
        )

        self.assertTrue(result["ok"])

        profile_after = self._read_profile_state(chat_id)

        self.assertEqual(profile_after, profile_before)


if __name__ == "__main__":
    unittest.main()