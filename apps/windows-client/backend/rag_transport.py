"""Private RAG JSON transport. An explicit Unix socket never falls back to TCP."""
import http.client
import json
import os
import socket
from pathlib import PurePosixPath
from urllib.parse import urlencode, urlsplit

import requests

DEFAULT_URL = "http://127.0.0.1:8011"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
ROUTES = {"/ask", "/draft-reply", "/health", "/model-health", "/profile-classify", "/customer-fact", "/feedback"}


class RagTransportError(RuntimeError):
    """A sanitized connectivity/configuration error, without customer data/paths."""


def configured() -> bool:
    return bool(os.environ.get("RAG_API_UNIX_SOCKET", "").strip()
                or os.environ.get("RAG_API_URL", "").strip())


def transport_name() -> str:
    return "unix" if os.environ.get("RAG_API_UNIX_SOCKET", "").strip() else "http"


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.socket_path = socket_path

    def connect(self):
        if not hasattr(socket, "AF_UNIX"):
            raise RagTransportError("rag_unix_not_supported")
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(self.timeout)
            connection.connect(self.socket_path)
        except Exception:
            connection.close()
            raise
        self.sock = connection


def request_json(method, path, *, payload=None, params=None, timeout=30, base_url=None):
    if path not in ROUTES or method not in {"GET", "POST", "DELETE"}:
        raise RagTransportError("rag_route_not_permitted")
    socket_path = os.environ.get("RAG_API_UNIX_SOCKET", "").strip()
    try:
        if socket_path:
            if "\x00" in socket_path or not (os.path.isabs(socket_path) or PurePosixPath(socket_path).is_absolute()):
                raise RagTransportError("rag_unix_path_must_be_absolute")
            target = path + ("?" + urlencode(params) if params else "")
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
            connection = UnixHTTPConnection(socket_path, timeout)
            try:
                connection.request(method, target, body=body, headers={"Accept": "application/json", "Content-Type": "application/json"})
                response = connection.getresponse()
                if not 200 <= response.status < 300:
                    raise RagTransportError(f"rag_http_error_{response.status}")
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise RagTransportError("rag_response_too_large")
                result = json.loads(raw)
            finally:
                connection.close()
        else:
            base = (base_url if base_url is not None else os.environ.get("RAG_API_URL", DEFAULT_URL)).strip().rstrip("/")
            target = urlsplit(base)
            if (target.scheme not in {"http", "https"} or not target.hostname
                    or target.username or target.password or target.query or target.fragment):
                raise RagTransportError("rag_http_url_invalid")
            options = {"timeout": timeout, "allow_redirects": False}
            if payload is not None:
                options["json"] = payload
            if params:
                options["params"] = params
            response = getattr(requests, method.lower())(base + path, **options)
            try:
                if isinstance(response.status_code, int) and not 200 <= response.status_code < 300:
                    raise RagTransportError(f"rag_http_error_{response.status_code}")
                response.raise_for_status()
                result = response.json()
            finally:
                response.close()
        if not isinstance(result, dict):
            raise RagTransportError("rag_json_object_required")
        return result
    except RagTransportError:
        raise
    except (OSError, http.client.HTTPException, requests.RequestException):
        raise RagTransportError("rag_connection_failed") from None
    except (ValueError, UnicodeError):
        raise RagTransportError("rag_invalid_json_or_configuration") from None
