"""Security boundaries, using synthetic secrets and disposable SQLite only."""
import hashlib
import hmac
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import meta_whatsapp_webhook as webhook
from test_s5_outreach_review import windows_main
from http_security import urlopen_no_redirect
from urllib.request import Request


class MetaSignatureTests(unittest.TestCase):
    def setUp(self):
        self.secret = "synthetic-security-test-secret"
        self.signing = patch.dict(os.environ, {"META_APP_SECRET": self.secret})
        self.signing.start()
        self.addCleanup(self.signing.stop)
        self.client = TestClient(webhook.app)
        self.addCleanup(self.client.close)
        self.processing = patch.object(webhook, "normalize_meta_event")
        self.normalize = self.processing.start()
        self.addCleanup(self.processing.stop)
        self.raw = b'{ "statuses": [{"id":"synthetic-receipt"}] }'

    def signature(self, raw):
        return "sha256=" + hmac.new(self.secret.encode(), raw, hashlib.sha256).hexdigest()

    def post(self, raw=None, signature=None):
        raw = self.raw if raw is None else raw
        headers = {} if signature is None else {"x-hub-signature-256": signature}
        return self.client.post("/webhook", content=raw, headers=headers)

    def test_missing_wrong_malformed_and_duplicate_signatures_never_process(self):
        for signature in (None, "", "sha1=" + "a" * 40, "sha256=" + "a" * 64,
                          "sha256=" + "a" * 63, "sha256=" + "g" * 64):
            with self.subTest(signature=signature):
                self.assertEqual(self.post(signature=signature).status_code, 403)
        non_ascii = self.client.post("/webhook", content=self.raw,
            headers=[(b"x-hub-signature-256", b"sha256=" + b"\xe9" * 64)])
        self.assertEqual(non_ascii.status_code, 403)
        duplicate = self.client.post("/webhook", content=self.raw, headers=[
            ("x-hub-signature-256", self.signature(self.raw)),
            ("x-hub-signature-256", self.signature(self.raw))])
        self.assertEqual(duplicate.status_code, 403)
        self.normalize.assert_not_called()

    def test_sign_exact_raw_bytes_before_parsing(self):
        # A status receipt has no DB side effects but still requires signing.
        raw = b'{ "contacts": [], "statuses": [{"id":"synthetic"}] }'
        result = self.post(raw, self.signature(raw))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), {"ok": True, "processed_count": 0})
        self.assertEqual(self.post(raw + b" ", self.signature(raw)).status_code, 403)
        self.assertEqual(self.post(b"{bad", self.signature(b"{bad")).status_code, 400)
        self.assertEqual(self.post(b"{bad").status_code, 403)
        self.normalize.assert_not_called()

    def test_missing_app_secret_fails_closed_even_with_verify_token(self):
        with patch.dict(os.environ, {"META_APP_SECRET": "", "META_WEBHOOK_VERIFY_TOKEN": self.secret}):
            self.assertEqual(self.post(signature=self.signature(self.raw)).status_code, 503)
        self.normalize.assert_not_called()

    def test_body_size_is_bounded(self):
        raw = b" " * (1024 * 1024 + 1)
        self.assertEqual(self.post(raw, self.signature(raw)).status_code, 413)
        self.normalize.assert_not_called()

    def test_gateway_preserves_raw_signed_body_and_rejects_reserialization(self):
        client = self.client
        forwarded = []

        class Gateway(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                forwarded.append(raw)
                if self.path == "/rewrite":
                    raw = json.dumps(json.loads(raw)).encode()
                headers = {"x-hub-signature-256": self.headers.get("x-hub-signature-256", "")}
                result = client.post("/webhook", content=raw, headers=headers)
                self.send_response(result.status_code)
                self.send_header("Content-Length", str(len(result.content)))
                self.end_headers()
                self.wfile.write(result.content)

            def log_message(self, *args):
                pass

        gateway = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
        thread = threading.Thread(target=gateway.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(gateway.server_close)
        self.addCleanup(gateway.shutdown)
        raw = ' { "contacts": [], "statuses": [{"id":"synthetic-é"}] } \n'.encode("utf-8")
        for route, signature, expected_status in (
            ("/raw", self.signature(raw), 200),
            ("/rewrite", self.signature(raw), 403),
            ("/raw", "", 403),
        ):
            conn = http.client.HTTPConnection(*gateway.server_address, timeout=3)
            try:
                conn.request("POST", route, body=raw, headers={"x-hub-signature-256": signature})
                response = conn.getresponse()
                self.assertEqual(response.status, expected_status)
                response.read()
            finally:
                conn.close()
        self.assertEqual(forwarded, [raw, raw, raw])
        self.normalize.assert_not_called()


class OperatorSecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "security.sqlite"
        windows_main.ensure_database(self.db)
        for name, value in {"DB_PATH": self.db, "HOST": "127.0.0.1", "WHATSAPP_PROVIDER": "meta",
                            "SYNC_API_KEY": "", "send_meta_text": Mock(), "send_to_bridge": Mock()}.items():
            p = patch.object(windows_main, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.dict(os.environ, {"VALENTINA_OPERATOR_TOKEN": "synthetic-operator-token", "HMA_ENV": "production"})
        p.start()
        self.addCleanup(p.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), windows_main.Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method="GET", path="/messages", body=None, headers=None):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), json.loads(response.read() or b"{}")
        finally:
            conn.close()

    def auth(self, **headers):
        return {"Authorization": "Bearer synthetic-operator-token", **headers}

    def test_all_sensitive_routes_require_authentication_before_processing(self):
        for method, path in [("GET", "/messages"), ("GET", "/documents/1"), ("GET", "/customer-profile"),
                             ("POST", "/send-whatsapp"), ("POST", "/feedback"), ("POST", "/webhook"),
                             ("POST", "/sync-trigger"), ("POST", "/sync-upload")]:
            self.assertEqual(self.request(method, path, "{}")[0], 401, path)
        self.assertEqual(self.request(headers={"Authorization": "Bearer wrong"})[0], 401)
        self.assertEqual(self.request(headers=self.auth())[0], 200)
        windows_main.send_meta_text.assert_not_called()
        windows_main.send_to_bridge.assert_not_called()

    def test_production_and_network_access_fail_closed_without_token(self):
        with patch.dict(os.environ, {"VALENTINA_OPERATOR_TOKEN": ""}):
            self.assertEqual(self.request()[0], 503)
            with self.assertRaisesRegex(RuntimeError, "VALENTINA_OPERATOR_TOKEN"):
                windows_main.main()
        with patch.dict(os.environ, {"VALENTINA_OPERATOR_TOKEN": "", "HMA_ENV": " PRODUCTION "}):
            self.assertEqual(self.request()[0], 503)
        with patch.dict(os.environ, {"VALENTINA_OPERATOR_TOKEN": "", "HMA_ENV": "development"}), patch.object(windows_main, "HOST", "0.0.0.0"):
            self.assertEqual(self.request()[0], 503)

    def test_cors_and_dns_rebinding(self):
        status, headers, _ = self.request(headers=self.auth(Origin="https://untrusted.invalid"))
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        status, headers, _ = self.request(headers=self.auth(Origin="null"))
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "null")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.request("OPTIONS", headers={"Origin": "https://untrusted.invalid"})[0], 403)
        self.assertEqual(self.request("OPTIONS", headers={"Origin": "null"})[0], 204)
        with patch.dict(os.environ, {"VALENTINA_OPERATOR_TOKEN": "", "HMA_ENV": "development"}):
            self.assertEqual(self.request(headers={"Host": "attacker.invalid"})[0], 403)

    def test_malformed_non_object_and_unbounded_json_rejected(self):
        for raw in ("[]", "null", '"string"', "{invalid"):
            status, _, payload = self.request("POST", "/send-whatsapp", raw, self.auth())
            self.assertEqual(status, 400)
            self.assertIn(payload["error"], ("invalid_json", "json_object_required"))
        for headers in ({"Content-Length": "-1"}, {"Content-Length": str(windows_main.SYNC_UPLOAD_MAX_BYTES + 1)},
                        {"Transfer-Encoding": "chunked"}):
            self.assertEqual(self.request("POST", "/send-whatsapp", None, self.auth(**headers))[0], 400)
        windows_main.send_meta_text.assert_not_called()

    def test_sync_cannot_redirect_database_or_credentials_to_request_url(self):
        with patch.object(windows_main, "SYNC_ENDPOINT", "https://sync.example.invalid/upload"), patch.object(windows_main, "_build_training_bundle") as bundle:
            status, _, payload = self.request("POST", "/sync-trigger", json.dumps({"sync_endpoint": "http://169.254.169.254/"}), self.auth())
            self.assertEqual(status, 400)
            self.assertEqual(payload["error"], "sync_endpoint_not_permitted")
            bundle.assert_not_called()
            for endpoint in ("http://169.254.169.254/", "https://user:pass@sync.example.invalid/upload", "https://sync.example.invalid/upload?secret=x"):
                with self.assertRaisesRegex(ValueError, "sync_endpoint_not_permitted"):
                    windows_main._post_bundle_to_remote(endpoint, "test.zip", b"test", {})

    def test_logging_redacts_credentials_and_customer_fact_payloads(self):
        output = io.StringIO()
        with patch.object(windows_main, "LOG_PATH", Path(self.temp.name) / "backend.log"), patch("sys.stdout", output):
            windows_main.log_event("security_test", "synthetic-operator-token Bearer unconfigured-secret",
                authorization="secret-header", nested={"customer_fact": "Private customer fact"})
        logged = output.getvalue() + (Path(self.temp.name) / "backend.log").read_text(encoding="utf-8")
        for secret in ("synthetic-operator-token", "unconfigured-secret", "secret-header", "Private customer fact"):
            self.assertNotIn(secret, logged)
        self.assertIn("[REDACTED]", logged)

    def test_sync_refuses_redirects_and_sends_api_key_only_in_header(self):
        requests = []

        class RedirectServer(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                requests.append((self.path, self.headers.get("X-API-Key"), body, self.headers.get("Authorization")))
                self.send_response(302)
                self.send_header("Location", "/exfiltrate")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                requests.append((self.path, None, b""))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectServer)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        endpoint = f"http://127.0.0.1:{server.server_port}/upload"
        with patch.object(windows_main, "SYNC_ENDPOINT", endpoint), patch.object(windows_main, "SYNC_API_KEY", "synthetic-sync-key"):
            with self.assertRaises(HTTPError):
                windows_main._post_bundle_to_remote(endpoint, "synthetic.zip", b"synthetic", {})
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0][:2], ("/upload", "synthetic-sync-key"))
        self.assertNotIn(b"synthetic-sync-key", requests[0][2])
        # The same transport protects Graph and bridge bearer credentials.
        for sender in (
            lambda: urlopen_no_redirect(Request(endpoint, data=b"{}", headers={"Authorization": "Bearer synthetic-transport-token"}), timeout=3),
            lambda: windows_main._post_json(endpoint, {}, timeout=3),
        ):
            with patch.dict(os.environ, {"VALENTINA_BRIDGE_TOKEN": "synthetic-transport-token"}):
                with self.assertRaises(HTTPError):
                    sender()
        self.assertEqual(len(requests), 3)
        self.assertTrue(all(item[0] == "/upload" for item in requests))
        self.assertTrue(all(item[3] == "Bearer synthetic-transport-token" for item in requests[1:]))

    def test_production_debug_ingress_is_disabled_for_baileys(self):
        with patch.object(windows_main, "WHATSAPP_PROVIDER", "baileys"), patch.object(windows_main, "insert_message") as insert:
            status, _, payload = self.request("POST", "/test-webhook", "{}", self.auth())
            self.assertEqual(status, 403)
            self.assertEqual(payload["error"], "test_ingress_disabled")
            insert.assert_not_called()

    def test_duplicate_authorization_headers_do_not_authenticate(self):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            conn.putrequest("GET", "/messages")
            conn.putheader("Authorization", "Bearer synthetic-operator-token")
            conn.putheader("Authorization", "Bearer wrong")
            conn.endheaders()
            response = conn.getresponse()
            self.assertEqual(response.status, 401)
            response.read()
        finally:
            conn.close()

    def test_sync_upload_key_remains_scoped_to_upload_only(self):
        with patch.object(windows_main, "SYNC_API_KEY", "synthetic-sync-key"), patch.object(windows_main, "_store_incoming_bundle", return_value={}) as store:
            self.assertEqual(self.request("POST", "/sync-upload", "{}")[0], 401)
            store.assert_not_called()
            self.assertEqual(self.request("POST", "/sync-upload", "{}", {"X-API-Key": "wrong"})[0], 401)
            store.assert_not_called()
            self.assertEqual(self.request("POST", "/sync-upload", "{}", {"X-API-Key": "synthetic-sync-key"})[0], 200)
            self.assertEqual(self.request("POST", "/sync-upload", json.dumps({"api_key": "synthetic-sync-key"}))[0], 200)
            self.assertEqual(store.call_count, 2)
            self.assertEqual(self.request(headers={"X-API-Key": "synthetic-sync-key"})[0], 401)

    def test_upload_rejects_invalid_base64_and_cannot_choose_directory(self):
        with patch.object(windows_main, "DATA_DIR", Path(self.temp.name)):
            with self.assertRaisesRegex(ValueError, "invalid_file_b64"):
                windows_main._save_outgoing_file({"file_name": "test.txt", "file_b64": "aGVsbG8=!!!"})
            target = windows_main._save_outgoing_file({"file_name": "../../outside.txt", "file_b64": "aGVsbG8="})
            self.assertEqual(target.parent, Path(self.temp.name) / "outgoing_files")
            self.assertEqual(target.read_bytes(), b"hello")
