"""
S4 US5: human-review, feedback and no-memory compatibility after the backend
adaptation.

Runs the real code path a draft takes:

    main.py handlers -> rag_client.py -> rag_api.py -> rag_service.draft_reply

Only the outside world is replaced: Spark's HTTP transport, Ollama, retrieval
and the WhatsApp bridge. Every test uses temporary databases; the real project
databases are never opened and no real WhatsApp message can be sent.

Scope note: App.jsx is checked by reading its source, not by running the UI.
Outreach selection safety is covered by test_outreach_candidates.py.

Run from the backend directory:
    cd ~/outlook-ai/backend
    python3 -m unittest discover -s tests -p "test_human_review_compatibility.py" -v
"""

import http.client
import importlib.util
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import rag_api
import rag_service


_REPO_ROOT = Path(__file__).resolve().parents[2]
_CLIENT_BACKEND = _REPO_ROOT / "apps" / "windows-client" / "backend"
_APP_JSX = _REPO_ROOT / "apps" / "windows-client" / "webapp" / "src" / "App.jsx"
_SAFE_DATA_DIR = tempfile.mkdtemp(prefix="human-review-tests-")

if str(_CLIENT_BACKEND) not in sys.path:
    sys.path.append(str(_CLIENT_BACKEND))


def _load_windows_main():
    """Load main.py without contacting Ollama or resolving real data paths."""
    fake_ollama = types.ModuleType("ollama_service")
    fake_ollama.get_ollama_service = lambda: mock.Mock(available=False)
    original_ollama = sys.modules.get("ollama_service")
    sys.modules["ollama_service"] = fake_ollama

    safe_env = {
        "VALENTINA_DATA_DIR": _SAFE_DATA_DIR,
        "VALENTINA_DB_PATH": str(Path(_SAFE_DATA_DIR) / "unused.db"),
    }

    try:
        with mock.patch.dict(os.environ, safe_env):
            spec = importlib.util.spec_from_file_location(
                "windows_client_main_for_review_tests",
                _CLIENT_BACKEND / "main.py",
            )
            module = importlib.util.module_from_spec(spec)
            assert spec.loader is not None
            spec.loader.exec_module(module)
            return module
    finally:
        if original_ollama is None:
            sys.modules.pop("ollama_service", None)
        else:
            sys.modules["ollama_service"] = original_ollama


windows_main = _load_windows_main()

import db as windows_db  # noqa: E402  (path and data dir set above)


AI_DRAFT = "Con gusto comparto informacion del curso de liderazgo."
EDITED_REPLY = "Hola, gracias. Le envio informacion del curso de liderazgo."
CUSTOMER_FACT = "Fictional contact asked about leadership training."
MESSAGE = "Hola, quisiera informacion del curso de seguridad del paciente."
# Realistic IDs: main.py skips Spark feedback for any chat_id containing "test".
MEMORY_CHAT = "1202555115@s.whatsapp.net"
NO_MEMORY_CHAT = "1202555116@s.whatsapp.net"


class SparkFixture(unittest.TestCase):
    """Temporary memory database, with retrieval and Ollama replaced."""

    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp_dir.cleanup)
        self.temp_root = Path(temp_dir.name)
        self.memory_db = self.temp_root / "feedback.sqlite"

        self._patch(rag_service, "FEEDBACK_DB_PATH", str(self.memory_db))
        self._patch(rag_api, "FEEDBACK_DB_PATH", self.memory_db)
        self._patch(rag_service, "hybrid_search", mock.Mock(return_value=[]))
        self.approved_replies = self._patch(
            rag_service, "search_approved_replies", mock.Mock(return_value=[])
        )
        self.ollama = self._patch(
            rag_service, "ollama_chat", mock.Mock(return_value=AI_DRAFT)
        )

    def _patch(self, target, name, replacement):
        patcher = mock.patch.object(target, name, replacement)
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def _prompt(self):
        return self.ollama.call_args.kwargs["messages"][1]["content"]

    def _assert_no_memory_draft(self, result):
        self.assertEqual(result["draft_reply"], AI_DRAFT)
        self.assertIs(result["needs_human_review"], True)
        self.assertIsNone(result["customer_fact"])
        self.assertFalse(result["customer_fact_used"])
        self.assertNotIn("<customer_fact>", self._prompt())


class MemoryEnabledDrafts(SparkFixture):
    """AC1: drafts for customers with saved memory stay subject to review."""

    def test_generated_draft_uses_memory_and_requires_review(self):
        rag_service.save_customer_fact(MEMORY_CHAT, CUSTOMER_FACT)

        result = rag_service.draft_reply(MESSAGE, chat_id=MEMORY_CHAT)

        self.assertEqual(result["draft_reply"], AI_DRAFT)
        self.assertEqual(result["reply_source"], "ollama_with_feedback_guard")
        self.assertIs(result["needs_human_review"], True)
        self.assertTrue(result["customer_fact_used"])
        self.assertIn(CUSTOMER_FACT, self._prompt())

    def test_direct_feedback_draft_still_requires_review(self):
        rag_service.save_customer_fact(MEMORY_CHAT, CUSTOMER_FACT)
        self.approved_replies.return_value = [
            {
                "id": 1,
                "chat_id": "1202555117@s.whatsapp.net",
                "incoming_message": "Puede revisar el estado de una factura de ejemplo",
                "human_final": "Indique la referencia de factura de ejemplo.",
                "label": "finance_invoice",
                "topic": "finance",
                "feedback_score": 0.99,
                "generic_example": False,
                # This test exercises valid global reuse, not automatic promotion
                # of a different customer's legacy personalized approval.
                "reusable_template": True,
                "privacy_reviewed": True,
                "template_language": "es",
                "created_at_utc": "2026-10-01T00:00:00+00:00",
            }
        ]

        result = rag_service.draft_reply(
            "Puede revisar el estado de una factura de ejemplo",
            chat_id=MEMORY_CHAT,
        )

        self.assertEqual(result["reply_source"], "direct_feedback")
        self.assertEqual(
            result["draft_reply"], "Indique la referencia de factura de ejemplo."
        )
        self.assertIs(result["needs_human_review"], True)
        self.ollama.assert_not_called()

    def test_api_returns_review_and_memory_flags(self):
        rag_service.save_customer_fact(MEMORY_CHAT, CUSTOMER_FACT)

        result = rag_api.draft(
            rag_api.DraftReplyRequest(message=MESSAGE, chat_id=MEMORY_CHAT)
        )

        self.assertIs(result["needs_human_review"], True)
        self.assertTrue(result["customer_fact_used"])


class NoMemoryDrafts(SparkFixture):
    """AC2: each way of having no memory still drafts and still needs review."""

    def test_request_without_chat_id(self):
        self._assert_no_memory_draft(rag_service.draft_reply(MESSAGE))

    def test_feedback_database_does_not_exist(self):
        self.assertFalse(self.memory_db.exists())
        self._assert_no_memory_draft(
            rag_service.draft_reply(MESSAGE, chat_id=NO_MEMORY_CHAT)
        )

    def test_customer_facts_table_does_not_exist(self):
        sqlite3.connect(self.memory_db).close()
        self._assert_no_memory_draft(
            rag_service.draft_reply(MESSAGE, chat_id=NO_MEMORY_CHAT)
        )

    def test_other_customers_memory_is_not_used(self):
        rag_service.save_customer_fact(MEMORY_CHAT, CUSTOMER_FACT)

        result = rag_service.draft_reply(MESSAGE, chat_id=NO_MEMORY_CHAT)

        self._assert_no_memory_draft(result)
        self.assertNotIn(CUSTOMER_FACT, self._prompt())

    def test_expired_memory_is_not_used(self):
        rag_service.save_customer_fact(NO_MEMORY_CHAT, CUSTOMER_FACT)
        connection = sqlite3.connect(self.memory_db)
        try:
            connection.execute(
                "UPDATE customer_facts SET updated_at_utc = ? WHERE chat_id = ?",
                ("2020-01-01T00:00:00+00:00", NO_MEMORY_CHAT),
            )
            connection.commit()
        finally:
            connection.close()

        result = rag_service.draft_reply(MESSAGE, chat_id=NO_MEMORY_CHAT)

        self._assert_no_memory_draft(result)
        self.assertNotIn(CUSTOMER_FACT, self._prompt())


class HandlerFixture(SparkFixture):
    """The real main.py Handler on a temporary port, with sends recorded."""

    def setUp(self):
        super().setUp()
        self.app_db = self.temp_root / "valentina.db"
        windows_db.ensure_database(self.app_db)

        env = {
            "AI_PROVIDER": "spark",
            "ALLOW_LOCAL_OLLAMA_FALLBACK": "false",
            "ALLOW_PATTERN_FALLBACK": "false",
            "RAG_API_URL": "http://spark.invalid",
        }
        env_patcher = mock.patch.dict(os.environ, env)
        env_patcher.start()
        self.addCleanup(env_patcher.stop)

        self._patch(windows_main, "DB_PATH", self.app_db)
        self._patch(windows_main, "LOG_PATH", self.temp_root / "backend.log")
        self._patch(
            windows_db, "TRAIN_FEEDBACK_PATH", self.temp_root / "train.jsonl"
        )
        self.log_event = self._patch(windows_main, "log_event", mock.Mock())
        self.send_text = self._patch(
            windows_main,
            "send_to_bridge",
            mock.Mock(return_value={"id": "bridge-message-1"}),
        )
        self.send_file = self._patch(
            windows_main,
            "send_file_to_bridge",
            mock.Mock(return_value={"id": "bridge-file-1"}),
        )

        # Every urllib call is recorded and blocked, so a new direct call to
        # the bridge fails the no-send assertion even if it skips the helpers.
        self.outbound = []
        urlopen_patcher = mock.patch(
            "urllib.request.urlopen", side_effect=self._fake_urlopen
        )
        urlopen_patcher.start()
        self.addCleanup(urlopen_patcher.stop)
        # Credential-bearing transports use an explicit no-redirect opener.
        # Keep the same no-network/no-send guard for that path as well.
        opener_patcher = mock.patch(
            "urllib.request.OpenerDirector.open", side_effect=self._fake_urlopen
        )
        opener_patcher.start()
        self.addCleanup(opener_patcher.stop)

        requests_patcher = mock.patch(
            "requests.post", side_effect=self._fake_spark_post
        )
        self.spark_post = requests_patcher.start()
        self.addCleanup(requests_patcher.stop)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), windows_main.Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def _fake_urlopen(self, req, timeout=None):
        body = getattr(req, "data", None)
        self.outbound.append(
            {
                "url": getattr(req, "full_url", str(req)),
                "body": json.loads(body) if body else None,
            }
        )
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"ok": true, "feedback_id": 1}'
        )
        return response

    def _fake_spark_post(self, url, **kwargs):
        """Stands in for HTTP only: requests still reach the real rag_api."""
        payload = kwargs["json"]

        if url.endswith("/draft-reply"):
            result = rag_api.draft(rag_api.DraftReplyRequest(**payload))
        elif url.endswith("/profile-classify"):
            result = rag_api.profile_classify(
                rag_api.ProfileClassificationRequest(**payload)
            )
        elif url.endswith("/feedback"):
            self.outbound.append({"url": url, "body": payload})
            result = {"ok": True, "feedback_id": 1}
        else:
            raise AssertionError(f"Unexpected Spark call: {url}")

        response = mock.Mock()
        response.json.return_value = json.loads(json.dumps(result))
        return response

    def _post(self, path, payload):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_address[1], timeout=10
        )
        try:
            connection.request(
                "POST",
                path,
                body=json.dumps(payload),
                headers={"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read().decode("utf-8"))
        finally:
            connection.close()

    def _receive(self, chat_id, text=MESSAGE, message_id="WAMID-1"):
        status, body = self._post(
            "/webhook",
            {
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "contacts": [
                                        {
                                            "wa_id": chat_id,
                                            "profile": {"name": "Contacto"},
                                        }
                                    ],
                                    "messages": [
                                        {
                                            "from": chat_id,
                                            "id": message_id,
                                            "timestamp": "1790000000",
                                            "type": "text",
                                            "text": {"body": text},
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                ]
            },
        )
        self.assertEqual(status, 200)
        return int(body["stored"]["id"])

    def _generate(self, chat_id, question=MESSAGE):
        return self._post(
            "/generate-response",
            {"question": question, "chat_id": chat_id, "mode": "default"},
        )

    def _rows(self, sql, params=()):
        connection = sqlite3.connect(self.app_db)
        connection.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in connection.execute(sql, params).fetchall()]
        finally:
            connection.close()

    def _message_status(self, message_id):
        return self._rows(
            "SELECT status FROM messages WHERE id = ?", (message_id,)
        )[0]["status"]

    def _assert_nothing_sent(self):
        self.send_text.assert_not_called()
        self.send_file.assert_not_called()
        self.assertEqual(
            [
                call["url"]
                for call in self.outbound
                if call["url"].startswith(windows_main.BRIDGE_URL)
            ],
            [],
        )
        self.assertEqual(
            self._rows("SELECT id FROM messages WHERE direction = 'outbound'"),
            [],
        )

    def _logged_draft(self):
        events = [
            call.kwargs
            for call in self.log_event.call_args_list
            if call.args and call.args[0] == "spark_draft_received"
        ]
        self.assertEqual(len(events), 1)
        return events[0]


class NoAutomaticSend(HandlerFixture):
    """AC1, AC2, AC4: nothing is sent until the operator's send request."""

    def _assert_draft_flow_does_not_send(self, chat_id, memory_used):
        inbound_id = self._receive(chat_id)
        self._assert_nothing_sent()

        status, body = self._generate(chat_id)

        # main.py answers ok=True even when Spark fails, so the exact draft
        # text is what proves generation worked.
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "response": AI_DRAFT})
        logged = self._logged_draft()
        self.assertIs(logged["needs_human_review"], True)
        self.assertIs(logged["customer_fact_used"], memory_used)
        self._assert_nothing_sent()
        self.assertEqual(self._message_status(inbound_id), "pending")

    def test_memory_enabled_flow_waits_for_operator(self):
        rag_service.save_customer_fact(MEMORY_CHAT, CUSTOMER_FACT)
        self._assert_draft_flow_does_not_send(MEMORY_CHAT, True)
        self.assertIn(CUSTOMER_FACT, self._prompt())

    def test_no_memory_flow_waits_for_operator(self):
        self._assert_draft_flow_does_not_send(NO_MEMORY_CHAT, False)

    def test_repeated_drafts_do_not_send(self):
        inbound_id = self._receive(NO_MEMORY_CHAT)

        for _ in range(3):
            self.assertEqual(self._generate(NO_MEMORY_CHAT)[0], 200)

        self._assert_nothing_sent()
        self.assertEqual(self._message_status(inbound_id), "pending")

    def test_webhook_profiling_does_not_send(self):
        inbound_id = self._receive(NO_MEMORY_CHAT)

        profiles = self._rows(
            "SELECT id FROM customer_profiles WHERE chat_id = ?",
            (NO_MEMORY_CHAT,),
        )
        self.assertEqual(len(profiles), 1)
        self.assertEqual(self._message_status(inbound_id), "pending")
        self._assert_nothing_sent()

    def test_do_not_contact_message_does_not_send(self):
        inbound_id = self._receive(
            NO_MEMORY_CHAT, text="Por favor dejen de contactarme."
        )

        self.assertEqual(self._message_status(inbound_id), "pending")
        self._assert_nothing_sent()

    def test_classifier_failure_does_not_send(self):
        self.spark_post.side_effect = RuntimeError("Spark is down")

        inbound_id = self._receive(NO_MEMORY_CHAT)

        self.assertEqual(self._message_status(inbound_id), "pending")
        self._assert_nothing_sent()

    def test_spark_failure_returns_notice_and_does_not_send(self):
        self.spark_post.side_effect = RuntimeError("Spark is down")

        status, body = self._generate(NO_MEMORY_CHAT)

        self.assertEqual(status, 502)
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"], "spark_generation_unavailable")
        self.assertNotEqual(body["response"], AI_DRAFT)
        self.assertIn("No se pudo generar", body["response"])
        self._assert_nothing_sent()

    def test_feedback_does_not_send(self):
        status, _ = self._post(
            "/feedback",
            {
                "approved": True,
                "chat_id": NO_MEMORY_CHAT,
                "question": MESSAGE,
                "ai_draft": AI_DRAFT,
                "answer": EDITED_REPLY,
            },
        )

        self.assertEqual(status, 200)
        self._assert_nothing_sent()


class OperatorControlledSend(HandlerFixture):
    """AC3, AC4: the operator's final text is sent exactly once."""

    def test_edited_text_is_what_gets_sent(self):
        inbound_id = self._receive(NO_MEMORY_CHAT)
        self.assertEqual(self._generate(NO_MEMORY_CHAT)[1]["response"], AI_DRAFT)

        status, body = self._post(
            "/send-whatsapp",
            {
                "chat_id": NO_MEMORY_CHAT,
                "chat_name": "Contacto",
                "sender_name": "Valentina",
                "message": EDITED_REPLY,
                "responded_message_ids": [inbound_id],
            },
        )

        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.send_text.assert_called_once_with(NO_MEMORY_CHAT, EDITED_REPLY)
        self.send_file.assert_not_called()
        self.assertEqual(self._message_status(inbound_id), "sent")

        outbound = self._rows(
            "SELECT message FROM messages WHERE direction = 'outbound'"
        )
        self.assertEqual(outbound, [{"message": EDITED_REPLY}])

    def test_failed_delivery_leaves_inbound_pending(self):
        inbound_id = self._receive(NO_MEMORY_CHAT)
        self.send_text.side_effect = RuntimeError("Bridge is down")

        status, body = self._post(
            "/send-whatsapp",
            {
                "chat_id": NO_MEMORY_CHAT,
                "message": EDITED_REPLY,
                "responded_message_ids": [inbound_id],
            },
        )

        self.assertEqual(status, 502)
        self.assertFalse(body["ok"])
        self.assertEqual(self._message_status(inbound_id), "pending")


class FeedbackCompatibility(HandlerFixture):
    """AC3: feedback works for memory-enabled and no-memory drafts."""

    def _feedback_payload(self, chat_id, message_id):
        # Same fields App.jsx sends from saveLearningFromSend().
        return {
            "approved": True,
            "chat_id": chat_id,
            "message_id": message_id,
            "question": MESSAGE,
            "ai_draft": AI_DRAFT,
            "answer": EDITED_REPLY,
            "note": "auto_from_send",
            "topic": "curso",
            "label": "info",
            "keywords": ["liderazgo"],
            "response_weight": 3,
        }

    def _assert_feedback_round_trip(self, chat_id, memory_used):
        inbound_id = self._receive(chat_id)
        self.assertEqual(self._generate(chat_id)[1]["response"], AI_DRAFT)
        self.assertIs(self._logged_draft()["customer_fact_used"], memory_used)

        status, body = self._post(
            "/feedback", self._feedback_payload(chat_id, inbound_id)
        )

        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["spark_feedback"]["ok"])

        local = self._rows("SELECT message_id, approved, note FROM feedback")
        self.assertEqual(
            local,
            [{"message_id": inbound_id, "approved": 1, "note": "auto_from_send"}],
        )

        mirrored = [
            call for call in self.outbound
            if call["url"] == "http://spark.invalid/feedback"
        ]
        self.assertEqual(len(mirrored), 1)

        # The mirrored payload must be accepted by the real rag_api model and
        # keep the AI draft separate from the operator's final text.
        saved = rag_api.receive_feedback(
            rag_api.FeedbackPayload(**mirrored[0]["body"])
        )
        self.assertTrue(saved["ok"])

        connection = sqlite3.connect(self.memory_db)
        try:
            row = connection.execute(
                "SELECT chat_id, ai_draft, human_final, approved FROM approved_replies"
            ).fetchone()
        finally:
            connection.close()

        self.assertEqual(row, (chat_id, AI_DRAFT, EDITED_REPLY, 1))
        self._assert_nothing_sent()

    def test_feedback_for_no_memory_draft(self):
        self._assert_feedback_round_trip(NO_MEMORY_CHAT, memory_used=False)
        self.assertIsNone(rag_service.get_customer_fact(NO_MEMORY_CHAT))

    def test_feedback_for_memory_enabled_draft(self):
        rag_service.save_customer_fact(MEMORY_CHAT, CUSTOMER_FACT)

        self._assert_feedback_round_trip(MEMORY_CHAT, memory_used=True)

        # Feedback is saved in the same feedback.sqlite as customer memory,
        # so check that saving it did not change or remove the memory.
        self.assertEqual(rag_service.get_customer_fact(MEMORY_CHAT), CUSTOMER_FACT)



class ClientContract(SparkFixture):
    """AC3: rag_client requests match what rag_api accepts."""

    def _captured_request(self, **kwargs):
        import rag_client

        with mock.patch("requests.post") as post:
            post.return_value.json.return_value = {
                "draft_reply": AI_DRAFT,
                "needs_human_review": True,
                "customer_fact_used": False,
            }
            result = rag_client.draft_reply(message=MESSAGE, **kwargs)

        self.assertIs(result["needs_human_review"], True)
        return post.call_args.kwargs["json"]

    def test_draft_request_with_chat_id_is_valid(self):
        request = rag_api.DraftReplyRequest(
            **self._captured_request(chat_id=MEMORY_CHAT)
        )
        self.assertEqual(request.chat_id, MEMORY_CHAT)

    def test_draft_request_without_chat_id_is_valid(self):
        request = rag_api.DraftReplyRequest(**self._captured_request())
        self.assertIsNone(request.chat_id)

    def test_api_routes_used_by_windows_backend_exist(self):
        routes = {
            (method, route.path)
            for route in rag_api.app.routes
            for method in getattr(route, "methods", set())
        }

        self.assertIn(("POST", "/draft-reply"), routes)
        self.assertIn(("POST", "/feedback"), routes)
        self.assertIn(("POST", "/profile-classify"), routes)


class SendPathSourceGuards(unittest.TestCase):
    """AC4: fail if a new send call is added. Reads source; runs no UI."""

    @classmethod
    def setUpClass(cls):
        cls.main_source = (_CLIENT_BACKEND / "main.py").read_text(encoding="utf-8")
        cls.app_source = _APP_JSX.read_text(encoding="utf-8")

    def test_main_has_one_call_site_per_send_helper(self):
        # One definition plus one call for each helper.
        self.assertEqual(self.main_source.count("send_to_bridge("), 2)
        self.assertEqual(self.main_source.count("send_file_to_bridge("), 2)

    def test_send_message_is_only_wired_to_the_send_button(self):
        self.assertEqual(len(re.findall(r"\bsendMessage\b", self.app_source)), 2)
        self.assertIn("async function sendMessage()", self.app_source)
        self.assertIn("onClick={sendMessage}", self.app_source)

    def test_file_send_is_only_wired_to_the_file_picker(self):
        self.assertEqual(
            len(re.findall(r"\bsendFileFromInput\b", self.app_source)), 2
        )
        self.assertIn("async function sendFileFromInput(", self.app_source)
        self.assertIn("onChange={sendFileFromInput}", self.app_source)

    def test_ui_has_one_request_per_send_endpoint(self):
        self.assertEqual(self.app_source.count("${API}/send-whatsapp`"), 1)
        self.assertEqual(self.app_source.count("${API}/send-whatsapp-file`"), 1)

    def test_remote_bridge_send_stays_in_operator_send_path(self):
        # Sprint 5 remote mode sends through the laptop's local Baileys bridge.
        # It must remain a single call inside the human-controlled sendMessage path.
        self.assertEqual(self.app_source.count("${BRIDGE}/send`"), 1)

        send_start = self.app_source.index("  async function sendMessage()")
        send_end = self.app_source.index(
            "  function openContact(contact)",
            send_start,
        )
        send_source = self.app_source[send_start:send_end]

        self.assertIn("if (backendMode === 'remote')", send_source)
        self.assertEqual(send_source.count("${BRIDGE}/send`"), 1)
        self.assertIn("onClick={sendMessage}", self.app_source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
