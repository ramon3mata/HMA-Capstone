"""Isolated Sprint 5 audit runner. Never use this as an application launcher.

Runs the unmodified backend tests or synthetic audit suites. Actual sockets may
only bind loopback port 0 and connect to ports allocated in this process. SQLite
may only open disposable databases beneath this runner's temporary directory.
No application records, credentials, live model calls or WhatsApp sends are used.
"""
from __future__ import annotations

import argparse
import ipaddress
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname


ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "backend/tests"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=("existing", "diagnostic", "functional", "acceptance", "all"))
    args = parser.parse_args()
    for directory in (ROOT, ROOT / "backend", ROOT / "apps/windows-client/backend", TESTS):
        sys.path.insert(0, str(directory))

    # Do not inherit application credentials or live service configuration.
    prefixes = ("VALENTINA_", "META_", "WHATSAPP_", "RAG_", "OLLAMA_", "CUSTOMER_",
                "HMA_", "ALLOW_", "EMBED_", "FEEDBACK_", "SPARK_")
    for key in list(os.environ):
        if key.startswith(prefixes) or key in {"AI_PROVIDER", "CHAT_MODEL"}:
            del os.environ[key]

    with tempfile.TemporaryDirectory(prefix="ai-quality-", dir=ROOT / ".venv") as raw:
        scratch = Path(raw).resolve()
        tempfile.tempdir = str(scratch)
        os.environ.update({
            "TEMP": str(scratch), "TMP": str(scratch),
            "VALENTINA_DATA_DIR": str(scratch / "operator"),
            "VALENTINA_DB_PATH": str(scratch / "operator.sqlite"),
            "VALENTINA_HIST_DB_PATH": str(scratch / "absent-history.sqlite"),
            "VALENTINA_TRAIN_FEEDBACK_PATHS": str(scratch / "absent-training.jsonl"),
            "VALENTINA_SYNC_INBOX_DIR": str(scratch / "sync"),
            "CUSTOMER_MEMORY_DB_PATH": str(scratch / "memory.sqlite"),
            "AI_PROVIDER": "spark", "WHATSAPP_PROVIDER": "baileys",
            "ALLOW_LOCAL_OLLAMA_FALLBACK": "false", "ALLOW_PATTERN_FALLBACK": "false",
            "RAG_API_URL": "http://rag.invalid", "RAG_API_UNIX_SOCKET": "",
            "OLLAMA_BASE_URL": "http://model.invalid:11434",
            "CHAT_MODEL": "qwen2.5:7b", "EMBED_MODEL": "nomic-embed-text",
            "FEEDBACK_DIRECT_REPLY_THRESHOLD": "0.82",
            "FEEDBACK_CASUAL_DIRECT_REPLY_THRESHOLD": "0.62",
        })

        allocated_ports: set[int] = set()
        real_bind = socket.socket.bind

        def loopback(host):
            try:
                return ipaddress.ip_address(host).is_loopback
            except ValueError:
                return host == "localhost"

        def guarded_bind(sock, address):
            if isinstance(address, tuple):
                if not loopback(address[0]) or address[1] != 0:
                    raise AssertionError("Audit permits only loopback port 0 binds")
                result = real_bind(sock, address)
                allocated_ports.add(sock.getsockname()[1])
                return result
            if not Path(address).resolve().is_relative_to(scratch):
                raise AssertionError("Audit Unix socket must be disposable")
            return real_bind(sock, address)

        socket.socket.bind = guarded_bind

        def audit(event, event_args):
            if event == "sqlite3.connect":
                database = str(event_args[0])
                if database.startswith("file:"):
                    parsed = urlsplit(database)
                    if parsed.netloc not in {"", "localhost"}:
                        raise AssertionError("Audit blocked a remote SQLite URI")
                    database = url2pathname(unquote(parsed.path))
                if database != ":memory:" and not Path(database).resolve().is_relative_to(scratch):
                    raise AssertionError("Audit blocked a non-disposable SQLite path")
            elif event == "socket.connect":
                address = event_args[1]
                if isinstance(address, tuple):
                    if not loopback(address[0]) or address[1] not in allocated_ports:
                        raise AssertionError("Audit blocked external/shared-port connection")
                elif not Path(address).resolve().is_relative_to(scratch):
                    raise AssertionError("Audit blocked non-disposable Unix connection")
            elif event == "socket.getaddrinfo":
                if not loopback(event_args[0]):
                    raise AssertionError("Audit blocked external DNS lookup")

        sys.addaudithook(audit)
        import rag_service
        import rag_api
        rag_service.DB_PATH = str(scratch / "rag.sqlite")
        rag_service.FEEDBACK_DB_PATH = str(scratch / "feedback.sqlite")
        rag_api.FEEDBACK_DB_PATH = scratch / "feedback.sqlite"

        suite = unittest.TestSuite()
        loader = unittest.TestLoader()
        if args.suite in {"existing", "all"}:
            for file in sorted(TESTS.glob("test_*.py")):
                if not file.name.startswith("test_s5_ai_quality_"):
                    suite.addTests(loader.loadTestsFromName(file.stem))
        if args.suite in {"diagnostic", "all"}:
            suite.addTests(loader.loadTestsFromName("test_s5_ai_quality_diagnostics"))
        if args.suite in {"functional", "all"}:
            suite.addTests(loader.loadTestsFromName("test_s5_ai_quality_functional"))
        if args.suite in {"acceptance", "all"}:
            suite.addTests(loader.loadTestsFromName("test_s5_ai_quality_acceptance"))
        print(f"Suite: {args.suite}; synthetic storage; external networking blocked", flush=True)
        result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
        print(f"AUDIT_RESULT run={result.testsRun} failures={len(result.failures)} "
              f"errors={len(result.errors)} skipped={len(result.skipped)} "
              f"expected_failures={len(result.expectedFailures)}", flush=True)
        return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
