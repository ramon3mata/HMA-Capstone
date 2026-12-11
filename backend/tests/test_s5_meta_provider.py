import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps/windows-client/backend"))

from meta_provider import (
    MetaSendError,
    meta_configured,
    normalize_recipient,
    send_meta_text,
)


class TestMetaProvider(unittest.TestCase):

    def setUp(self):
        self.env = patch.dict("os.environ", {
            "META_PHONE_NUMBER_ID": "123456789",
            "META_ACCESS_TOKEN": "synthetic-test-token",
            "META_GRAPH_API_VERSION": "v26.0",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

        self.network = patch("meta_provider.urlopen_no_redirect")
        self.urlopen = self.network.start()
        self.addCleanup(self.network.stop)

    def mock_response(self, payload):
        response = MagicMock()
        response.read.return_value = json.dumps(payload).encode()
        self.urlopen.return_value.__enter__.return_value = response

    def test_configuration(self):
        self.assertTrue(meta_configured())

    def test_missing_credentials(self):
        with patch.dict("os.environ", {"META_ACCESS_TOKEN": ""}):
            self.assertFalse(meta_configured())
            with self.assertRaisesRegex(MetaSendError, "meta_not_configured"):
                send_meta_text("15550100123", "Test")
        self.urlopen.assert_not_called()

    def test_recipient_normalization(self):
        for value in (
            "15550100123",
            "+15550100123",
            "15550100123@c.us",
            "15550100123@s.whatsapp.net",
        ):
            self.assertEqual(normalize_recipient(value), "15550100123")

    def test_invalid_recipients(self):
        for value in ("", "abc", "123@g.us", "123456789@lid"):
            with self.assertRaises(MetaSendError):
                send_meta_text(value, "Test")
        self.urlopen.assert_not_called()

    def test_empty_message(self):
        with self.assertRaisesRegex(MetaSendError, "meta_invalid_message"):
            send_meta_text("15550100123", " ")
        self.urlopen.assert_not_called()

    def test_oversized_message(self):
        with self.assertRaises(MetaSendError):
            send_meta_text("15550100123", "x" * 4097)
        self.urlopen.assert_not_called()

    def test_successful_send(self):
        self.mock_response({"messages": [{"id": "wamid.synthetic"}]})
        result = send_meta_text("15550100123", "Hola")
        self.assertTrue(result["ok"])
        self.assertEqual(result["id"], "wamid.synthetic")
        self.assertEqual(result["status"], "accepted")

        req = self.urlopen.call_args.args[0]
        payload = json.loads(req.data)

        self.assertEqual(payload["to"], "15550100123")
        self.assertEqual(payload["text"]["body"], "Hola")
        self.assertEqual(payload["type"], "text")
        self.assertEqual(
            req.get_header("Authorization"),
            "Bearer synthetic-test-token",
        )

    def test_missing_message_id(self):
        self.mock_response({"messages": []})
        with self.assertRaises(MetaSendError):
            send_meta_text("15550100123", "Test")

    def test_http_failure(self):
        self.urlopen.side_effect = HTTPError(
            "https://graph.facebook.com", 401,
            "Unauthorized", None, None
        )
        with self.assertRaisesRegex(MetaSendError, "meta_http_error_401"):
            send_meta_text("15550100123", "Test")

    def test_network_failure(self):
        self.urlopen.side_effect = TimeoutError()
        with self.assertRaisesRegex(MetaSendError, "meta_request_failed"):
            send_meta_text("15550100123", "Test")


if __name__ == "__main__":
    unittest.main()
