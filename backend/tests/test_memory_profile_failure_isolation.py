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
    "windows_client_db_for_failure_tests",
    WINDOWS_DB_FILE,
)

windows_db = importlib.util.module_from_spec(spec)

assert spec.loader is not None
spec.loader.exec_module(windows_db)


class MemoryProfileFailureIsolationTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        temp_root = Path(self.temp_dir.name)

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

    def _persist_profile(self, chat_id: str, text: str):
        classification = rag_api.profile_classify(
            rag_api.ProfileClassificationRequest(
                text=text
            )
        )

        profile = windows_db.apply_customer_profile_update(
            self.profile_db,
            chat_id,
            classification,
        )

        return profile

    def test_no_memory_does_not_prevent_profile_creation(self):
        chat_id = "s3-failure-customer-001"

        memory_result = rag_api.read_customer_fact(chat_id)

        self.assertTrue(memory_result["ok"])
        self.assertIsNone(memory_result["fact"])

        profile = self._persist_profile(
            chat_id,
            "I am interested in leadership training.",
        )

        self.assertEqual(profile["chat_id"], chat_id)

    def test_profile_classifier_failure_does_not_remove_existing_memory(self):
        chat_id = "s3-failure-customer-002"

        memory = (
            "Customer previously asked about certification pricing."
        )

        rag_api.write_customer_fact(
            rag_api.CustomerFactRequest(
                chat_id=chat_id,
                fact=memory,
                message_id=4001,
            )
        )

        with patch.object(
            rag_api,
            "profile_classify",
            side_effect=RuntimeError(
                "simulated profile failure"
            ),
        ):
            with self.assertRaises(RuntimeError):
                rag_api.profile_classify(
                    rag_api.ProfileClassificationRequest(
                        text="I am interested in training."
                    )
                )

        stored_memory = rag_api.read_customer_fact(chat_id)

        self.assertTrue(stored_memory["ok"])
        self.assertEqual(
            stored_memory["fact"],
            memory,
        )

    def test_memory_clear_does_not_remove_persisted_profile(self):
        chat_id = "s3-failure-customer-003"

        profile = self._persist_profile(
            chat_id,
            "I am interested in leadership training.",
        )

        self.assertEqual(
            profile["chat_id"],
            chat_id,
        )

        rag_api.write_customer_fact(
            rag_api.CustomerFactRequest(
                chat_id=chat_id,
                fact=(
                    "Customer asked about leadership certification."
                ),
                message_id=4002,
            )
        )

        result = rag_api.delete_customer_fact(chat_id)

        self.assertTrue(result["ok"])

        connection = sqlite3.connect(
            self.profile_db
        )

        try:
            row = connection.execute(
                """
                SELECT chat_id
                FROM customer_profiles
                WHERE chat_id = ?
                """,
                (chat_id,),
            ).fetchone()

        finally:
            connection.close()

        self.assertIsNotNone(row)

    def test_customer_a_memory_does_not_appear_for_customer_b(self):
        customer_a = "s3-isolation-customer-a"
        customer_b = "s3-isolation-customer-b"

        rag_api.write_customer_fact(
            rag_api.CustomerFactRequest(
                chat_id=customer_a,
                fact=(
                    "Customer A is interested in "
                    "leadership certification."
                ),
                message_id=4003,
            )
        )

        customer_b_memory = rag_api.read_customer_fact(
            customer_b
        )

        self.assertTrue(
            customer_b_memory["ok"]
        )

        self.assertIsNone(
            customer_b_memory["fact"]
        )


if __name__ == "__main__":
    unittest.main()