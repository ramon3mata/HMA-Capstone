"""Private RAG connectivity; synthetic responses only, no live infrastructure."""
import io
import json
import os
import runpy
import socket
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import gateway_health
import rag_api
import rag_client
import rag_service
import rag_transport
from test_s5_outreach_review import windows_main
from ollama_service import OllamaService


class MemorySocket:
    """OS socket double; HTTPConnection still serializes/parses real HTTP bytes."""
    def __init__(self, data=b'{"ok": true}', status=200):
        self.sent = []
        self.address = None
        self.closed = False
        self.raw = b'HTTP/1.1 ' + str(status).encode() + b' Status\r\nContent-Length: ' + str(len(data)).encode() + b'\r\n\r\n' + data

    def settimeout(self, value):
        self.timeout = value

    def connect(self, address):
        self.address = address

    def sendall(self, data):
        self.sent.append(bytes(data))

    def makefile(self, *args):
        return io.BytesIO(self.raw)

    def close(self):
        self.closed = True


class RagTransportTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": "", "RAG_API_URL": "http://127.0.0.1:8011"})
        env.start()
        self.addCleanup(env.stop)

    def test_unix_serializes_http_utf8_and_does_not_contact_tcp(self):
        connection = MemorySocket()
        with patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": "/isolated/private.sock", "RAG_API_URL": "https://unused.invalid"}), \
                patch.object(socket, "AF_UNIX", 999, create=True), patch.object(socket, "socket", return_value=connection) as factory, \
                patch("requests.post") as tcp:
            result = rag_client.draft_reply("Información", chat_id="synthetic-chat")
        self.assertEqual(result, {"ok": True})
        factory.assert_called_once_with(999, socket.SOCK_STREAM)
        self.assertEqual(connection.address, "/isolated/private.sock")
        self.assertEqual(connection.timeout, 180)
        self.assertTrue(connection.closed)
        raw = b"".join(connection.sent)
        self.assertTrue(raw.startswith(b"POST /draft-reply HTTP/1.1\r\n"))
        self.assertEqual(json.loads(raw.split(b"\r\n\r\n", 1)[1])["message"], "Información")
        self.assertNotIn(b"Authorization", raw)
        tcp.assert_not_called()

    def test_all_client_routes_use_selected_unix_socket(self):
        calls = [lambda: rag_client.ask_rag("synthetic question"),
                 lambda: rag_client.health_check(), lambda: rag_client.classify_profile("synthetic text"),
                 lambda: rag_client.get_customer_fact("a&b"),
                 lambda: rag_client.save_customer_fact("a&b", "synthetic fact"),
                 lambda: rag_client.clear_customer_fact("a&b")]
        starts = []
        with patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": "/isolated/private.sock"}), patch.object(socket, "AF_UNIX", 999, create=True):
            for call in calls:
                connection = MemorySocket()
                with patch.object(socket, "socket", return_value=connection):
                    self.assertTrue(call()["ok"])
                starts.append(b"".join(connection.sent).split(b"\r\n")[0])
        self.assertEqual(starts, [b"POST /ask HTTP/1.1", b"GET /health HTTP/1.1", b"POST /profile-classify HTTP/1.1",
                                  b"GET /customer-fact?chat_id=a%26b HTTP/1.1", b"POST /customer-fact HTTP/1.1",
                                  b"DELETE /customer-fact?chat_id=a%26b HTTP/1.1"])

    def test_unix_failures_never_fall_back_to_http(self):
        for failure in (FileNotFoundError(), PermissionError(), TimeoutError()):
            connection = Mock()
            connection.connect.side_effect = failure
            with patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": "/isolated/private.sock"}), \
                    patch.object(socket, "AF_UNIX", 999, create=True), patch.object(socket, "socket", return_value=connection), \
                    patch("requests.get") as http:
                self.assertEqual(rag_client.model_health_check(), {"available": False})
                http.assert_not_called()
                connection.close.assert_called_once()

    def test_unsupported_platform_and_relative_path_fail_closed(self):
        with patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": "relative.sock"}), patch("requests.get") as http:
            with self.assertRaisesRegex(rag_transport.RagTransportError, "absolute"):
                rag_client.health_check()
            http.assert_not_called()
        with patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": "/isolated/private.sock"}), patch.object(rag_transport, "socket") as sockets:
            del sockets.AF_UNIX
            self.assertEqual(rag_client.model_health_check(), {"available": False})

    def test_unix_rejects_redirect_error_non_object_and_invalid_json(self):
        for data, status in ((b'{}', 302), (b'{}', 503), (b'[]', 200), (b'{bad', 200)):
            with self.subTest(status=status, data=data), patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": "/isolated/private.sock"}), \
                    patch.object(socket, "AF_UNIX", 999, create=True), patch.object(socket, "socket", return_value=MemorySocket(data, status)):
                with self.assertRaises(rag_transport.RagTransportError):
                    rag_client.health_check()

    def test_http_prefix_and_payload_contract_remain_supported(self):
        response = Mock(status_code=200)
        response.json.return_value = {"draft_reply": "synthetic draft"}
        with patch.dict(os.environ, {"RAG_API_URL": "https://rag.invalid/private"}), patch("requests.post", return_value=response) as post:
            self.assertEqual(rag_client.draft_reply("question", chat_id="synthetic")["draft_reply"], "synthetic draft")
        self.assertEqual(post.call_args.args[0], "https://rag.invalid/private/draft-reply")
        self.assertEqual(post.call_args.kwargs["timeout"], 180)
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
        self.assertEqual(post.call_args.kwargs["json"]["chat_id"], "synthetic")
        response.close.assert_called_once()

    def test_http_errors_and_malformed_health_never_report_available(self):
        for result in ({"segments": 17916}, {"available": "true"}, {"available": False}):
            response = Mock(status_code=200)
            response.json.return_value = result
            with patch("requests.get", return_value=response):
                self.assertFalse(rag_client.model_health_check()["available"])

    def test_real_http_connectivity_and_redirect_refusal(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                body = json.dumps({"ok": True, "received": payload}, ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://untrusted.invalid/")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with patch.dict(os.environ, {"RAG_API_URL": f"http://127.0.0.1:{server.server_port}"}):
                result = rag_client.ask_rag("Información sintética")
                self.assertEqual(result["received"]["question"], "Información sintética")
                self.assertFalse(rag_client.model_health_check()["available"])
        finally:
            server.shutdown()
            server.server_close()
            worker.join()
        with patch("requests.get", side_effect=rag_transport.requests.ConnectionError("synthetic failure")):
            self.assertFalse(rag_client.model_health_check()["available"])
        for status in (302, 401, 503):
            with patch("requests.get", return_value=Mock(status_code=status)):
                self.assertFalse(rag_client.model_health_check()["available"])

    def test_feedback_and_memory_select_socket_without_http_url(self):
        feedback = {"approved": True, "chat_id": "15550100123", "question": "Information about leadership training?",
                    "answer": "Please share your preferred training date."}
        with patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": "/isolated/private.sock", "RAG_API_URL": ""}), \
                patch.object(socket, "AF_UNIX", 999, create=True):
            for call, expected in ((lambda: windows_main.send_feedback_to_spark(feedback, timeout=5), b"POST /feedback"),
                                   (lambda: windows_main._spark_customer_fact_request("POST", "15550100123", "synthetic fact"), b"POST /customer-fact"),
                                   (lambda: windows_main._spark_customer_fact_request("DELETE", "15550100123"), b"DELETE /customer-fact")):
                connection = MemorySocket()
                with patch.object(socket, "socket", return_value=connection):
                    self.assertTrue(call()["ok"])
                self.assertTrue(b"".join(connection.sent).startswith(expected))

    @unittest.skipUnless(hasattr(socket, "AF_UNIX"), "Native AF_UNIX unavailable in this Windows Python build; run on Linux before deployment")
    def test_native_unix_socket_roundtrip(self):
        import socketserver

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"available": true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory(prefix="rag-uds-") as tmp:
            location = str(Path(tmp) / "r.sock")
            server = socketserver.UnixStreamServer(location, Handler)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": location}):
                    self.assertEqual(rag_client.model_health_check(), {"available": True})
            finally:
                server.shutdown()
                server.server_close()
                worker.join()


class GatewayHealthTests(unittest.TestCase):
    def setUp(self):
        gateway_health._cache.clear()
        env = patch.dict(os.environ, {"RAG_MODEL_HEALTH_TIMEOUT": "5", "RAG_MODEL_HEALTH_TTL": "30", "EMBED_DIMENSIONS": "768"})
        env.start()
        self.addCleanup(env.stop)
        self.post = Mock(side_effect=lambda url, payload, timeout: {"message": {"content": "OK"}} if url.endswith("/api/chat") else {"embeddings": [[0.1] * 768]})

    def probe(self):
        return gateway_health.model_health(self.post, "http://gateway.invalid:11434", "qwen2.5:7b", "nomic-embed-text")

    def test_allowed_routes_real_response_validation_and_cached_readiness(self):
        result = self.probe()
        self.assertTrue(result["available"])
        self.assertEqual(result["embedding_dimensions"], 768)
        self.assertFalse(result["cached"])
        self.assertEqual([c.args[0] for c in self.post.call_args_list], ["http://gateway.invalid:11434/api/chat", "http://gateway.invalid:11434/api/embed"])
        self.assertTrue(self.probe()["cached"])
        self.assertEqual(self.post.call_count, 2)
        result["available"] = False
        self.assertTrue(self.probe()["available"])

    def test_malformed_empty_wrong_dimension_and_nonfinite_results_fail_closed(self):
        for embedding in ([], [0.1], [float("nan")] * 768, [True] * 768):
            gateway_health._cache.clear()
            self.post.side_effect = [{"message": {"content": "OK"}}, {"embeddings": [embedding]}]
            self.assertFalse(self.probe()["available"])
        gateway_health._cache.clear()
        self.post.side_effect = [{"models": ["qwen2.5:7b"]}, {"embeddings": [[0.1] * 768]}]
        self.assertFalse(self.probe()["available"])

    def test_connections_failure_and_cache_expiry(self):
        self.post.side_effect = TimeoutError()
        with patch.object(gateway_health.time, "monotonic", return_value=100):
            self.assertFalse(self.probe()["available"])
        with patch.object(gateway_health.time, "monotonic", return_value=106):
            self.assertFalse(self.probe()["available"])
        self.assertEqual(self.post.call_count, 4)

    def test_legacy_embedding_protocol_only_on_404_without_changing_model(self):
        self.post.side_effect = [{"message": {"content": "OK"}}, HTTPError("http://gateway.invalid/api/embed", 404, "missing", None, None), {"embedding": [0.1] * 768}]
        self.assertTrue(self.probe()["available"])
        self.assertTrue(self.post.call_args.args[0].endswith("/api/embeddings"))
        self.assertEqual(self.post.call_args.args[1]["model"], "nomic-embed-text")
        gateway_health._cache.clear()
        self.post.reset_mock()
        self.post.side_effect = [{"message": {"content": "OK"}}, HTTPError("http://gateway.invalid/api/embed", 403, "denied", None, None)]
        self.assertFalse(self.probe()["available"])
        self.assertEqual(self.post.call_count, 2)

    def test_invalid_health_configuration_fails_without_probing(self):
        for config in ({"RAG_MODEL_HEALTH_TIMEOUT": "nan"}, {"RAG_MODEL_HEALTH_TTL": "infinite"}, {"EMBED_DIMENSIONS": "-1"}):
            with patch.dict(os.environ, config):
                self.assertFalse(self.probe()["available"])
        self.post.assert_not_called()

    def test_concurrent_polling_coalesces_expensive_model_probes(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.probe(), range(4)))
        self.assertTrue(all(result["available"] for result in results))
        self.assertEqual(self.post.call_count, 2)

    def test_rag_api_model_health_delegates_to_approved_routes(self):
        with patch.object(rag_service, "post_json", self.post):
            self.assertTrue(rag_api.model_health()["available"])
        self.assertTrue(all(c.args[0].endswith(("/api/chat", "/api/embed")) for c in self.post.call_args_list))

    def test_private_launcher_does_not_listen_on_tcp_when_socket_selected(self):
        with patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": "/isolated/private.sock", "RAG_API_PORT": "unused-invalid"}), patch("uvicorn.run") as serve:
            runpy.run_module("rag_api", run_name="__main__")
        self.assertEqual(serve.call_args.kwargs, {"uds": "/isolated/private.sock", "reload": False})

    def test_http_launcher_loopback_default_and_configurable_private_bind(self):
        for host in ("127.0.0.1", "192.0.2.1"):
            with patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": "", "RAG_API_HOST": host, "RAG_API_PORT": "8012"}), patch("uvicorn.run") as serve:
                runpy.run_module("rag_api", run_name="__main__")
            self.assertEqual(serve.call_args.kwargs["host"], host)
            self.assertEqual(serve.call_args.kwargs["port"], 8012)

    def test_private_launcher_rejects_relative_socket_without_tcp_fallback(self):
        with patch.dict(os.environ, {"RAG_API_UNIX_SOCKET": "relative.sock"}), patch("uvicorn.run") as serve:
            with self.assertRaisesRegex(ValueError, "absolute"):
                runpy.run_module("rag_api", run_name="__main__")
        serve.assert_not_called()

    def test_optional_local_model_is_disabled_without_explicit_opt_in(self):
        with patch("urllib.request.urlopen") as network:
            model = OllamaService(enabled=False)
            self.assertFalse(model.health_check()["available"])
            self.assertIsNone(model.generate("synthetic question"))
            network.assert_not_called()

    def test_optional_local_model_probe_and_generation_use_chat_not_tags_or_generate(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b'{"message":{"content":"Synthetic model response"}}'
        with patch("urllib.request.urlopen", return_value=response) as network:
            model = OllamaService(enabled=True)
            self.assertTrue(model.available)
            self.assertEqual(model.generate("synthetic question"), "Synthetic model response")
        self.assertTrue(all(c.args[0].full_url.endswith("/api/chat") for c in network.call_args_list))
        self.assertTrue(all(json.loads(c.args[0].data)["model"] == "qwen2.5:7b" for c in network.call_args_list))
