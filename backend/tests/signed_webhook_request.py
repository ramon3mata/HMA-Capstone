"""Synthetic signed request bytes for direct receiver contract tests."""
import hashlib
import hmac
import json
from starlette.datastructures import Headers

TEST_APP_SECRET = "synthetic-test-app-secret"


class SignedWebhookRequest:
    def __init__(self, payload=None, *, error=None):
        self.raw = b"{invalid-json" if error else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.headers = Headers({"x-hub-signature-256": "sha256=" + hmac.new(
            TEST_APP_SECRET.encode(), self.raw, hashlib.sha256).hexdigest()})

    async def stream(self):
        yield self.raw
