"""Offline regression coverage for Team A's validation-only gateway reference."""

import hashlib
import hmac
import json
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import meta_webhook_ingress_reference as reference
from meta_webhook_security import verify_challenge, verify_signature


class ValidationIngressSecurityTests(unittest.TestCase):
    secret = "synthetic-reference-only-secret"
    raw = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [
        {"field": "messages", "value": {"messages": [{"id": "synthetic-reference-event"}],
                                        "statuses": [{"status": "read"}]}}
    ]}]}).encode()

    def setUp(self):
        self.environment = patch.dict(os.environ, {"META_APP_SECRET": self.secret,
            "META_VERIFY_TOKEN": "synthetic-reference-verify", "META_WEBHOOK_VERIFY_TOKEN": ""})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.client = TestClient(reference.app)
        self.addCleanup(self.client.close)

    def signature(self, raw=None):
        return "sha256=" + hmac.new(self.secret.encode(), self.raw if raw is None else raw,
                                    hashlib.sha256).hexdigest()

    def post(self, raw=None, headers=None):
        return self.client.post("/webhook", content=self.raw if raw is None else raw,
            headers=headers if headers is not None else {"x-hub-signature-256": self.signature()})

    def test_signed_event_only_reports_validation_counts(self):
        with patch("sqlite3.connect", side_effect=AssertionError("Database access forbidden")), \
                patch("requests.sessions.Session.request", side_effect=AssertionError("Network forbidden")):
            self.assertEqual(self.post().json(), {"ok": True, "mode": "validation_only",
                                                "messages_seen": 1, "statuses_seen": 1})
        self.assertEqual(self.client.get("/health").json()["mode"], "validation_only")

    def test_missing_secret_is_unavailable_even_with_a_signature(self):
        with patch.dict(os.environ, {"META_APP_SECRET": ""}):
            self.assertEqual(self.post().status_code, 503)

    def test_missing_invalid_duplicate_and_tampered_signatures_rejected(self):
        for headers in ({}, {"x-hub-signature-256": "sha256=" + "0" * 64},
                        [("x-hub-signature-256", self.signature())] * 2):
            self.assertEqual(self.post(headers=headers).status_code, 403)
        self.assertFalse(verify_signature(self.raw, "sha256=é", self.secret))
        self.assertEqual(self.post(self.raw + b" ").status_code, 403)

    def test_signed_bad_json_wrong_object_and_stream_size_rejected(self):
        for raw in (b"{bad", b"[]", b'{"object":"unexpected"}'):
            self.assertEqual(self.post(raw, {"x-hub-signature-256": self.signature(raw)}).status_code, 400)
        oversized = b"x" * (1024 * 1024 + 1)
        self.assertEqual(self.post(oversized).status_code, 413)

    def test_get_verification_supports_both_names_and_prefers_current_name(self):
        params = {"hub.mode": "subscribe", "hub.verify_token": "synthetic-reference-verify",
                  "hub.challenge": "1234"}
        self.assertEqual(self.client.get("/webhook", params=params).text, "1234")
        with patch.dict(os.environ, {"META_WEBHOOK_VERIFY_TOKEN": "synthetic-current-verify"}):
            self.assertEqual(self.client.get("/webhook", params=params).status_code, 403)
            params["hub.verify_token"] = "synthetic-current-verify"
            self.assertEqual(self.client.get("/webhook", params=params).text, "1234")
        for args in (("subscribe", "", "123", ""), ("other", "x", "123", "x"),
                     ("subscribe", "x", "x" * 1025, "x")):
            self.assertIsNone(verify_challenge(*args))


if __name__ == "__main__":
    unittest.main()
