import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps/windows-client/backend"))

from meta_provider import MetaSendError
from meta_send_requests import reserve_request, finish_request


class TestMetaSendRequests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "test.sqlite"
        self.request_id = "synthetic-request-001"
        self.chat_id = "15550100123"
        self.message = "Gracias por contactarnos."

    def reserve(self):
        return reserve_request(
            self.db,
            self.request_id,
            self.chat_id,
            self.message,
        )

    def test_new_request(self):
        result = self.reserve()
        self.assertTrue(result["reserved"])
        self.assertEqual(result["status"], "processing")

    def test_processing_request_blocked(self):
        self.reserve()
        result = self.reserve()
        self.assertFalse(result["reserved"])
        self.assertEqual(result["status"], "processing")

    def test_accepted_request_reused(self):
        self.reserve()

        finish_request(
            self.db,
            self.request_id,
            "accepted",
            "wamid.synthetic",
        )

        result = self.reserve()
        self.assertFalse(result["reserved"])
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(
            result["whatsapp_message_id"],
            "wamid.synthetic",
        )

    def test_unknown_request_blocked(self):
        self.reserve()
        finish_request(self.db, self.request_id, "unknown")

        result = self.reserve()
        self.assertFalse(result["reserved"])
        self.assertEqual(result["status"], "unknown")

    def test_failed_request_blocked(self):
        self.reserve()
        finish_request(self.db, self.request_id, "failed")

        result = self.reserve()
        self.assertFalse(result["reserved"])
        self.assertEqual(result["status"], "failed")

    def test_changed_message_rejected(self):
        self.reserve()

        with self.assertRaisesRegex(
            MetaSendError, "meta_request_conflict"
        ):
            reserve_request(
                self.db,
                self.request_id,
                self.chat_id,
                "Different message",
            )

    def test_invalid_request_id(self):
        with self.assertRaisesRegex(
            MetaSendError, "meta_invalid_request_id"
        ):
            reserve_request(
                self.db, "invalid",
                self.chat_id, self.message,
            )

    def test_concurrent_requests(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(
                pool.map(lambda _: self.reserve(), range(8))
            )

        self.assertEqual(
            sum(result["reserved"] for result in results),
            1,
        )

    def test_completed_request_cannot_be_overwritten(self):
        self.reserve()
        finish_request(self.db, self.request_id, "accepted")

        with self.assertRaisesRegex(
            MetaSendError, "meta_request_update_failed"
        ):
            finish_request(self.db, self.request_id, "unknown")


if __name__ == "__main__":
    unittest.main()
