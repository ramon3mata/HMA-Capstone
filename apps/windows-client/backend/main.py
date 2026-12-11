#!/usr/bin/env python3
from __future__ import annotations

import json
import hmac
import ipaddress
import base64
import io
import os
import random
import re
import sqlite3
import socket
import sys
import zipfile
from contextlib import closing
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime, timezone
from urllib import request
from urllib.parse import urlparse, quote, parse_qs

from db import (
    DEFAULT_SEED_MESSAGES,
    ensure_database,
    apply_customer_profile_update,
    confirm_outbound_response,
    fetch_messages,
    insert_message,
    link_outbound_to_inbound,
    list_contacts,
    resolve_pending_inbound_by_ids,
    resolve_pending_inbound_for_chat,
    save_feedback,
    update_message_delivery,
    upsert_contact,
)
from outreach_candidates import (
    approve_outreach_candidate,
    begin_outreach_send,
    cancel_outreach_send,
    check_outreach_send,
    record_outreach_sent,
    reject_outreach_candidate,
    restore_outreach_candidate,
    select_outreach_candidates,
)
from ollama_service import get_ollama_service
from meta_provider import MetaSendError, meta_configured, send_meta_text
from meta_send_policy import validate_meta_reply
from meta_send_requests import reserve_request, finish_request
from customer_profiles import get_customer_profile
from documents import read_message_document
from meta_documents import read_meta_document, cleanup_meta_documents
from operator_state import customer_notes
from http_security import urlopen_no_redirect
from rag_transport import configured as rag_configured, request_json as rag_request_json, transport_name as rag_transport_name

try:
    from rag_client import (
        classify_profile as spark_classify_profile,
        draft_reply as spark_draft_reply,
        model_health_check as spark_model_health,
    )
except Exception as exc:
    spark_classify_profile = None
    spark_draft_reply = None
    spark_model_health = None
    SPARK_IMPORT_ERROR = str(exc)
else:
    SPARK_IMPORT_ERROR = ""


HOST = os.environ.get("VALENTINA_BACKEND_HOST", "127.0.0.1")
PORT = int(os.environ.get("VALENTINA_BACKEND_PORT", "8000"))
BRIDGE_URL = os.environ.get("WHATSAPP_BRIDGE_URL", "http://127.0.0.1:3002")
WHATSAPP_PROVIDER = os.environ.get("WHATSAPP_PROVIDER", "baileys").strip().lower()

if WHATSAPP_PROVIDER not in ("baileys", "meta"):
    raise ValueError("unsupported_whatsapp_provider")

# Initialize Ollama service on startup.
# NOTE: In production, generation should use Spark RAG API by default.
# Local Ollama is only used if ALLOW_LOCAL_OLLAMA_FALLBACK=true.
OLLAMA = get_ollama_service()


def resolve_data_dir() -> Path:
    env_dir = os.environ.get("VALENTINA_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return (Path(local_app_data) / "ValentinaReview").resolve()

    return (Path(__file__).resolve().parents[1] / "data").resolve()


def resolve_db_path(data_dir: Path) -> Path:
    env_db = os.environ.get("VALENTINA_DB_PATH", "").strip()
    if env_db:
        return Path(env_db).expanduser().resolve()

    preferred = (data_dir / "valentina.db").resolve()
    legacy = Path(__file__).with_name("valentina.db").resolve()

    # Backward compatibility: keep old DB if it already exists.
    if not preferred.exists() and legacy.exists():
        return legacy
    return preferred


DATA_DIR = resolve_data_dir()
DB_PATH = resolve_db_path(DATA_DIR)
LOG_PATH = DATA_DIR / "logs" / "backend.log"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
SYNC_INBOX_DIR = Path(
    os.environ.get("VALENTINA_SYNC_INBOX_DIR", str((DATA_DIR / "sync_inbox").resolve()))
).expanduser().resolve()
VERSIONS_PATH = Path(
    os.environ.get("VALENTINA_VERSIONS_PATH", str((PROJECT_ROOT / "config" / "versions.json").resolve()))
).expanduser().resolve()
SYNC_ENDPOINT = os.environ.get("VALENTINA_SYNC_ENDPOINT", "").strip()
SYNC_API_KEY = os.environ.get("VALENTINA_SYNC_API_KEY", "").strip()
SYNC_UPLOAD_MAX_BYTES = int(os.environ.get("VALENTINA_SYNC_UPLOAD_MAX_BYTES", str(30 * 1024 * 1024)))
SYNC_RATE_LIMIT_MAX_PER_MIN = int(os.environ.get("VALENTINA_SYNC_RATE_LIMIT_MAX_PER_MIN", "30"))
_allowed_clients_raw = os.environ.get("VALENTINA_SYNC_ALLOWED_CLIENT_IDS", "").strip()
SYNC_ALLOWED_CLIENT_IDS = {
    re.sub(r"[^a-zA-Z0-9_.-]+", "_", item).strip("._") or "unknown"
    for item in [part.strip() for part in _allowed_clients_raw.split(",")]
    if item
}
SYNC_RATE_WINDOW: dict[str, list[float]] = {}


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"


def _operator_token() -> str:
    return os.environ.get("VALENTINA_OPERATOR_TOKEN", "").strip()


def _requires_operator_token() -> bool:
    return (not _is_loopback(HOST)
            or os.environ.get("HMA_ENV", "").strip().lower() == "production")


def _allowed_origins() -> set[str]:
    return {"null", "http://127.0.0.1:5173", "http://localhost:5173",
            "http://127.0.0.1:4173", "http://localhost:4173"} | {
        value.strip() for value in os.environ.get("VALENTINA_ALLOWED_ORIGINS", "").split(",")
        if value.strip() and value.strip() != "*"
    }

RUNTIME_SOURCE_PRIORITY = float(os.environ.get("VALENTINA_PRIORITY_RUNTIME", "1.00"))
HISTORICAL_SOURCE_PRIORITY = float(os.environ.get("VALENTINA_PRIORITY_HISTORICAL", "0.85"))
JSONL_SOURCE_PRIORITY = float(os.environ.get("VALENTINA_PRIORITY_JSONL", "0.80"))


def resolve_historical_db_path(project_root: Path) -> Path:
    env_db = os.environ.get("VALENTINA_HIST_DB_PATH", "").strip()
    if env_db:
        return Path(env_db).expanduser().resolve()

    # Usar historicaldata.sqlite como histórico principal
    candidate = (project_root / "data" / "processed" / "historicaldata.sqlite").resolve()
    if candidate.exists():
        return candidate
    return candidate


def resolve_train_feedback_paths(project_root: Path, data_dir: Path) -> list[Path]:
    env_paths = os.environ.get("VALENTINA_TRAIN_FEEDBACK_PATHS", "").strip()
    if env_paths:
        raw = [p.strip() for p in env_paths.split(os.pathsep) if p.strip()]
        return [Path(p).expanduser().resolve() for p in raw]

    candidates = [
        (data_dir / "train" / "valentina_feedback_auto.jsonl").resolve(),
        (data_dir / "train" / "valentina_feedback.jsonl").resolve(),
        (project_root / "data" / "train" / "valentina_feedback_auto.jsonl").resolve(),
        (project_root / "data" / "train" / "valentina_feedback.jsonl").resolve(),
    ]

    # Keep order stable and remove duplicates.
    deduped = []
    seen = set()
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(path)
    return deduped


HIST_DB_PATH = resolve_historical_db_path(PROJECT_ROOT)
TRAIN_FEEDBACK_PATHS = resolve_train_feedback_paths(PROJECT_ROOT, DATA_DIR)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_fragment(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(raw or "").strip())
    return cleaned.strip("._") or "unknown"


def _default_versions_payload() -> dict:
    return {
        "current": "v1",
        "available": ["v1"],
        "v1": {
            "released_at": _utc_now_iso(),
            "description": "Baseline production profile",
        },
    }


def _load_versions_payload() -> dict:
    VERSIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not VERSIONS_PATH.exists():
        default_payload = _default_versions_payload()
        VERSIONS_PATH.write_text(json.dumps(default_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return default_payload
    try:
        data = json.loads(VERSIONS_PATH.read_text(encoding="utf-8") or "{}")
        if not isinstance(data, dict):
            raise ValueError("versions config must be a JSON object")
        if "current" not in data:
            data["current"] = "v1"
        if "available" not in data:
            data["available"] = [str(data.get("current") or "v1")]
        return data
    except Exception:
        fallback = _default_versions_payload()
        VERSIONS_PATH.write_text(json.dumps(fallback, ensure_ascii=False, indent=2), encoding="utf-8")
        return fallback


def _resolve_sync_client_id(payload: dict | None = None) -> str:
    payload = payload or {}
    explicit = str(payload.get("client_id") or os.environ.get("VALENTINA_SYNC_CLIENT_ID") or "").strip()
    if explicit:
        return _safe_fragment(explicit)
    host = _safe_fragment(socket.gethostname())
    user = _safe_fragment(os.environ.get("USERNAME") or os.environ.get("USER") or "user")
    return f"{host}_{user}"


def _build_training_bundle(payload: dict | None = None) -> tuple[str, bytes, dict]:
    payload = payload or {}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    client_id = _resolve_sync_client_id(payload)
    bundle_name = f"training_bundle_{client_id}_{stamp}.zip"

    existing_feedback_paths = [p for p in TRAIN_FEEDBACK_PATHS if p.exists()]
    metadata = {
        "created_at": _utc_now_iso(),
        "client_id": client_id,
        "hostname": socket.gethostname(),
        "db_path": str(DB_PATH),
        "db_exists": DB_PATH.exists(),
        "feedback_paths": [str(p) for p in existing_feedback_paths],
    }

    mem = io.BytesIO()
    with zipfile.ZipFile(mem, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if DB_PATH.exists():
            zf.write(DB_PATH, arcname="valentina.db")
        for idx, feedback_path in enumerate(existing_feedback_paths, start=1):
            suffix = feedback_path.suffix or ".jsonl"
            zf.write(feedback_path, arcname=f"feedback_{idx}{suffix}")
        zf.writestr("bundle_metadata.json", json.dumps(metadata, ensure_ascii=False, indent=2))
    return bundle_name, mem.getvalue(), metadata


def _post_bundle_to_remote(sync_endpoint: str, bundle_name: str, bundle_bytes: bytes, metadata: dict) -> dict:
    target = urlparse(sync_endpoint)
    if (not SYNC_ENDPOINT or sync_endpoint != SYNC_ENDPOINT
            or target.username or target.password or target.query or target.fragment
            or not target.hostname or (target.scheme != "https" and not (
                target.scheme == "http" and _is_loopback(target.hostname)))):
        raise ValueError("sync_endpoint_not_permitted")
    encoded = base64.b64encode(bundle_bytes).decode("ascii")
    request_payload = {
        "client_id": metadata.get("client_id"),
        "bundle_name": bundle_name,
        "bundle_b64": encoded,
        "metadata": metadata,
    }
    headers = {"Content-Type": "application/json"}
    if SYNC_API_KEY:
        headers["X-API-Key"] = SYNC_API_KEY
    req = request.Request(
        sync_endpoint,
        data=json.dumps(request_payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urlopen_no_redirect(req, timeout=60) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw or "{}")


def _store_incoming_bundle(payload: dict) -> dict:
    encoded = str(payload.get("bundle_b64") or payload.get("bundle_base64") or "").strip()
    if not encoded:
        raise ValueError("bundle_b64 is required")

    try:
        content = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise ValueError("bundle_b64 is not valid base64") from exc

    client_id = _resolve_sync_client_id(payload)
    if SYNC_ALLOWED_CLIENT_IDS and client_id not in SYNC_ALLOWED_CLIENT_IDS:
        raise ValueError("client_id_not_allowed")

    bundle_name = _safe_fragment(str(payload.get("bundle_name") or ""))
    if not bundle_name.lower().endswith(".zip"):
        bundle_name = f"{bundle_name or 'training_bundle'}.zip"

    target_dir = (SYNC_INBOX_DIR / client_id).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    zip_path = target_dir / bundle_name
    zip_path.write_bytes(content)

    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    sidecar_path = target_dir / f"{Path(bundle_name).stem}.meta.json"
    sidecar = {
        "received_at": _utc_now_iso(),
        "client_id": client_id,
        "bundle_name": bundle_name,
        "size_bytes": len(content),
        "metadata": metadata,
    }
    sidecar_path.write_text(json.dumps(sidecar, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "client_id": client_id,
        "bundle_path": str(zip_path),
        "meta_path": str(sidecar_path),
        "size_bytes": len(content),
    }


def _rate_limited(ip: str, limit_per_minute: int) -> bool:
    now = datetime.now(timezone.utc).timestamp()
    history = SYNC_RATE_WINDOW.get(ip, [])
    history = [ts for ts in history if (now - ts) <= 60.0]
    if len(history) >= max(1, int(limit_per_minute)):
        SYNC_RATE_WINDOW[ip] = history
        return True
    history.append(now)
    SYNC_RATE_WINDOW[ip] = history
    return False


def log_event(event_type: str, message: str, **kwargs):
    """Log events to both stdout and file"""
    timestamp = datetime.now(timezone.utc).isoformat()
    log_data = {
        "timestamp": timestamp,
        "type": event_type,
        "message": message,
        **kwargs
    }
    # Runtime secrets are read only for redaction, never serialized as config.
    secrets = [os.environ.get(name, "") for name in (
        "VALENTINA_OPERATOR_TOKEN", "VALENTINA_BRIDGE_TOKEN", "VALENTINA_SYNC_API_KEY",
        "META_APP_SECRET", "META_ACCESS_TOKEN", "META_WEBHOOK_VERIFY_TOKEN")]

    def redact(value):
        if isinstance(value, dict):
            return {key: ("[REDACTED]" if any(word in key.lower() for word in
                    ("token", "secret", "password", "authorization", "api_key", "customer_fact"))
                    else redact(item)) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [redact(item) for item in value]
        if isinstance(value, str):
            for secret in secrets:
                if secret:
                    value = value.replace(secret, "[REDACTED]")
            value = re.sub(r"(?i)Bearer\s+[^\s\"']+", "Bearer [REDACTED]", value)
        return value

    log_data = redact(log_data)
    log_line = json.dumps(log_data, ensure_ascii=False)
    print(log_line, flush=True)

    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(log_line + "\n")
    except Exception as e:
        print(f"[WARNING] Could not write to log file: {e}", file=sys.stderr)


def _normalize_chat_history_for_spark(history_items) -> list[dict[str, str]]:
    """
    Converts local DB chat history into the simple format expected by Spark:
    [{"role": "user"|"assistant", "content": "..."}]
    """
    normalized = []

    for item in history_items or []:
        role = "user"
        content = ""

        if isinstance(item, dict):
            raw_role = str(
                item.get("role")
                or item.get("direction")
                or item.get("type")
                or item.get("sender")
                or ""
            ).lower()

            if raw_role in {"assistant", "outbound", "bot", "system", "yo"}:
                role = "assistant"
            else:
                role = "user"

            content = str(
                item.get("content")
                or item.get("message")
                or item.get("text")
                or ""
            ).strip()
        else:
            content = str(item or "").strip()

        if content:
            normalized.append(
                {
                    "role": role,
                    "content": content,
                }
            )

    return normalized[-8:]


def build_suggested_response(
    question: str,
    chat_id: str = None,
    db_path: Path = None,
    mode: str = "default",
    previous_response: str = "",
    recent_responses: list[str] | None = None,
) -> str:
    """
    Generate response suggestion.

    Production design:
    1. Use Spark RAG API as the main AI provider.
    2. Do NOT depend on local Ollama for the final user's PC.
    3. Optional local Ollama fallback only if explicitly enabled.
    4. Optional lightweight pattern fallback only if explicitly enabled.
    """

    blocked_responses = [
        str(r or "").strip()
        for r in (recent_responses or [])
        if str(r or "").strip()
    ]

    if previous_response.strip():
        blocked_responses.append(previous_response.strip())

    blocked_norm = {
        " ".join(resp.lower().split())
        for resp in blocked_responses
        if resp
    }

    ai_provider = os.environ.get("AI_PROVIDER", "spark").strip().lower()
    use_spark = ai_provider in {"spark", "remote", "rag", "spark_rag"}

    spark_limit = int(os.environ.get("SPARK_RAG_LIMIT", "3"))

    # Main production path: Spark RAG API.
    if use_spark:
        if spark_draft_reply is None:
            print(f"Spark RAG client import failed: {SPARK_IMPORT_ERROR}")
        else:
            try:
                chat_history = (
                    _get_chat_context(db_path, chat_id, limit=8)
                    if db_path and chat_id
                    else []
                )

                normalized_history = _normalize_chat_history_for_spark(chat_history)

                result = spark_draft_reply(
                    message=question,
                    contact_name="",
                    conversation_history=normalized_history,
                    label=None,
                    intent=None,
                    limit=spark_limit,
                    chat_id=chat_id or None,
                )

                log_event(
                    "spark_draft_received",
                    "Spark draft received for operator review",
                    chat_id=chat_id or None,
                    reply_source=result.get("reply_source"),
                    needs_human_review=result.get("needs_human_review"),
                    customer_fact_used=bool(result.get("customer_fact_used")),
                )

                response = str(result.get("draft_reply") or "").strip()

                if response:
                    if response:
                        normalized = " ".join(response.lower().split())

                        # Avoid repeating when possible, but do not fail if Spark returns a duplicate.
                        # For short messages like "Hola", repeated suggestions are normal.
                        if normalized not in blocked_norm:
                            return response

                        print("Spark returned a duplicate suggestion. Returning it anyway because Spark is available.")
                        return response

            except Exception as exc:
                print(f"Spark RAG generation failed: {exc}")

        # In production, do not silently use local Ollama unless explicitly allowed.
        allow_local_ollama = (
            os.environ.get("ALLOW_LOCAL_OLLAMA_FALLBACK", "false").lower() == "true"
        )
        allow_pattern_fallback = (
            os.environ.get("ALLOW_PATTERN_FALLBACK", "false").lower() == "true"
        )

        if not allow_local_ollama and not allow_pattern_fallback:
            return (
                "No se pudo generar la respuesta porque la IA remota en Spark no está disponible. "
                "Verifica que la Spark esté encendida, que la API RAG esté corriendo y que la conexión Tailscale funcione."
            )

    # Optional local Ollama fallback. Disabled by default.
    allow_local_ollama = (
        os.environ.get("ALLOW_LOCAL_OLLAMA_FALLBACK", "false").lower() == "true"
    )

    if allow_local_ollama and OLLAMA.available and db_path:
        try:
            approved_responses = _collect_approved_responses(
                runtime_db_path=db_path,
                historical_db_path=HIST_DB_PATH,
                train_feedback_paths=TRAIN_FEEDBACK_PATHS,
                limit=6,
            )

            chat_history = _get_chat_context(db_path, chat_id, limit=5) if chat_id else []

            context = _build_context_summary(
                runtime_db_path=db_path,
                historical_db_path=HIST_DB_PATH,
                question=question,
            )

            active_mode = mode
            active_previous = previous_response

            for _ in range(3):
                response = OLLAMA.generate(
                    question=question,
                    context=context,
                    chat_history=chat_history,
                    approved_responses=approved_responses,
                    mode=active_mode,
                    previous_response=active_previous,
                    recent_responses=blocked_responses,
                )

                if not response:
                    break

                normalized = " ".join(response.lower().split())

                if normalized not in blocked_norm and _passes_quality(response, question):
                    return response

                active_mode = "alternate"
                active_previous = response

        except Exception as e:
            print(f"Local Ollama generation failed: {e}")

    # Optional pattern fallback. Disabled by default.
    allow_pattern_fallback = (
        os.environ.get("ALLOW_PATTERN_FALLBACK", "false").lower() == "true"
    )

    if allow_pattern_fallback:
        return _pattern_match_response(
            question,
            mode=mode,
            previous_response=previous_response,
            recent_responses=blocked_responses,
        )

    return (
        "No se pudo generar la respuesta porque la IA remota en Spark no está disponible. "
        "Verifica la conexión con la Spark antes de responder este mensaje."
    )


def _table_exists(db_path: Path, table_name: str) -> bool:
    if not db_path or not db_path.exists():
        return False
    try:
        conn = sqlite3.connect(db_path)
        try:
            c = conn.cursor()
            c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (table_name,))
            found = c.fetchone() is not None
            return found
        finally:
            conn.close()
    except Exception:
        return False


def _passes_quality(response: str, question: str) -> bool:
    text = str(response or "").strip()
    if not text:
        return False

    # Require a lightweight CTA to avoid vague suggestions.
    cta_re = re.compile(r"registr|inscri|agenda|responde|escrib|envi|contact|compart", re.IGNORECASE)
    if not cta_re.search(text):
        return False

    # If multiple intents are detected in the customer message, encourage structured response.
    lowered = str(question or "").lower()
    intent_hits = 0
    for token in ["precio", "costo", "fecha", "cronograma", "inscrip", "matric", "acceso", "plataforma", "beca", "descuento"]:
        if token in lowered:
            intent_hits += 1
    if intent_hits >= 2:
        structured = ("\n" in text) or ("- " in text) or ("1." in text)
        if not structured:
            return False

    return True


def _to_int_list(values) -> list[int]:
    out = []
    for raw in values or []:
        try:
            value = int(raw)
        except Exception:
            continue
        if value > 0:
            out.append(value)
    return out


def _metrics_snapshot(db_path: Path) -> dict:
    try:
        conn = sqlite3.connect(db_path)
        try:
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM messages WHERE direction='inbound'")
            inbound_total = int(c.fetchone()[0])
            c.execute("SELECT COUNT(*) FROM messages WHERE direction='outbound'")
            outbound_total = int(c.fetchone()[0])
            c.execute("SELECT COUNT(*) FROM messages WHERE direction='inbound' AND status='pending'")
            pending_total = int(c.fetchone()[0])
            c.execute("SELECT COUNT(*) FROM feedback WHERE approved=1")
            approved_total = int(c.fetchone()[0])
            c.execute("SELECT COUNT(*) FROM response_links")
            linked_total = int(c.fetchone()[0])

            covered = inbound_total - pending_total
            coverage_pct = round((covered / inbound_total) * 100.0, 2) if inbound_total else 0.0
            return {
                "inbound_total": inbound_total,
                "outbound_total": outbound_total,
                "pending_total": pending_total,
                "approved_total": approved_total,
                "linked_total": linked_total,
                "coverage_pct": coverage_pct,
            }
        finally:
            conn.close()
    except Exception as e:
        return {"error": str(e)}


def _collect_approved_responses(
    runtime_db_path: Path,
    historical_db_path: Path,
    train_feedback_paths: list[Path],
    limit: int = 6,
) -> list[str]:
    candidates = []

    # 1. Prioridad: runtime_db_path (valentina.db)
    runtime_rows = _get_approved_responses_with_meta(runtime_db_path, limit=limit * 2)
    for row in runtime_rows:
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        score = _priority_score(
            source_weight=RUNTIME_SOURCE_PRIORITY,
            timestamp_value=row.get("timestamp"),
            fallback_freshness=0.60,
        )
        candidates.append({"text": text, "score": score})

    # 2. Solo si no hay suficientes, usar histórico
    if len(candidates) < limit:
        historical_rows = _get_historical_response_examples(historical_db_path, limit=(limit * 2 - len(candidates)))
        for idx, text in enumerate(historical_rows):
            cleaned = str(text or "").strip()
            if not cleaned:
                continue
            positional_freshness = max(0.35, 0.55 - (idx * 0.03))
            score = _priority_score(
                source_weight=HISTORICAL_SOURCE_PRIORITY,
                timestamp_value=None,
                fallback_freshness=positional_freshness,
            )
            candidates.append({"text": cleaned, "score": score})

    jsonl_rows = _load_feedback_jsonl_examples(train_feedback_paths, limit=limit * 2)
    for idx, text in enumerate(jsonl_rows):
        cleaned = str(text or "").strip()
        if not cleaned:
            continue
        positional_freshness = max(0.40, 0.62 - (idx * 0.03))
        score = _priority_score(
            source_weight=JSONL_SOURCE_PRIORITY,
            timestamp_value=None,
            fallback_freshness=positional_freshness,
        )
        candidates.append({"text": cleaned, "score": score})

    candidates.sort(key=lambda item: item.get("score", 0.0), reverse=True)

    unique = []
    seen = set()
    for item in candidates:
        normalized = " ".join(str(item.get("text") or "").strip().split())
        if not normalized:
            continue
        key = normalized.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(normalized)
        if len(unique) >= limit:
            break
    return unique


def _priority_score(source_weight: float, timestamp_value: str | None, fallback_freshness: float = 0.5) -> float:
    freshness = _freshness_score(timestamp_value, fallback=fallback_freshness)
    # 60% source trust + 40% recency. Tunable through env source weights.
    return (source_weight * 0.60) + (freshness * 0.40)


def _freshness_score(timestamp_value: str | None, fallback: float = 0.5) -> float:
    epoch = _to_epoch(timestamp_value)
    if epoch is None:
        return max(0.0, min(1.0, fallback))

    age_days = max(0.0, (datetime.now(timezone.utc).timestamp() - epoch) / 86400.0)
    # Full score at day 0, decays linearly through 180 days.
    freshness = 1.0 - (age_days / 180.0)
    return max(0.0, min(1.0, freshness))


def _to_epoch(timestamp_value: str | None) -> float | None:
    raw = str(timestamp_value or "").strip()
    if not raw:
        return None
    try:
        if raw.isdigit():
            return float(raw)
        normalized = raw.replace("Z", "+00:00")
        return datetime.fromisoformat(normalized).timestamp()
    except Exception:
        return None


def _get_approved_responses_with_meta(db_path: Path, limit: int = 6) -> list[dict[str, str]]:
    """
    Retrieve approved outbound responses plus best-effort timestamp for recency ranking.
    """
    try:
        conn = sqlite3.connect(db_path)
        try:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute(
                """
                SELECT DISTINCT
                    COALESCE(m.message, '') AS response,
                    COALESCE(f.created_at, m.timestamp, '') AS source_ts
                FROM feedback f
                JOIN messages m ON f.message_id = m.id
                WHERE f.approved = 1
                  AND m.direction = 'outbound'
                  AND m.message IS NOT NULL
                ORDER BY COALESCE(f.created_at, m.timestamp, '') DESC, f.created_at DESC
                LIMIT ?
            """,
                (limit,),
            )
            rows = [{"text": str(row["response"] or ""), "timestamp": str(row["source_ts"] or "")} for row in c.fetchall()]
            return rows
        finally:
            conn.close()
    except Exception as e:
        print(f"Failed to get approved responses with meta: {e}")
        return []


def _get_approved_responses(db_path: Path, limit: int = 3) -> list:
    """
    Retrieve previously approved responses from feedback table.
    """
    try:
        conn = sqlite3.connect(db_path)
        try:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute(
                """
                SELECT DISTINCT COALESCE(m.message, '') as response
                FROM feedback f
                JOIN messages m ON f.message_id = m.id
                WHERE f.approved = 1
                  AND m.direction = 'outbound'
                  AND m.message IS NOT NULL
                ORDER BY f.created_at DESC
                LIMIT ?
            """,
                (limit,),
            )
            responses = [str(row["response"]) for row in c.fetchall()]
            return responses
        finally:
            conn.close()
    except Exception as e:
        print(f"Failed to get approved responses: {e}")
        return []


def _get_historical_response_examples(db_path: Path, limit: int = 3) -> list[str]:
    if not db_path or not db_path.exists():
        return []
    try:
        conn = sqlite3.connect(db_path)
        try:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute(
                """
                SELECT text_clean
                FROM messages_curated_tagged
                WHERE text_clean IS NOT NULL
                  AND TRIM(text_clean) <> ''
                ORDER BY COALESCE(relevance_score, 0) DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            )
            rows = c.fetchall()
            return [str(r["text_clean"]).strip() for r in rows if str(r["text_clean"] or "").strip()]
        finally:
            conn.close()
    except Exception as e:
        print(f"Failed to get historical responses: {e}")
        return []


def _load_feedback_jsonl_examples(paths: list[Path], limit: int = 3) -> list[str]:
    examples = []
    for path in paths:
        if not path.exists():
            continue
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    if len(examples) >= limit:
                        return examples
                    raw = line.strip()
                    if not raw:
                        continue
                    sample = json.loads(raw)
                    messages = sample.get("messages") if isinstance(sample, dict) else None
                    if isinstance(messages, list):
                        for msg in reversed(messages):
                            if msg.get("role") == "assistant":
                                text = str(msg.get("content") or "").strip()
                                if text:
                                    examples.append(text)
                                break
        except Exception:
            continue
    return examples[:limit]


def _get_chat_context(db_path: Path, chat_id: str, limit: int = 5) -> list:
    """
    Get recent messages from a specific chat for context.
    """
    try:
        conn = sqlite3.connect(db_path)
        try:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute(
                """
                SELECT direction, COALESCE(message, '') AS text, timestamp
                FROM messages
                WHERE chat_id = ?
                ORDER BY id DESC
                LIMIT ?
            """,
                (chat_id, limit),
            )
            messages = [
                {
                    "sender": "Yo" if row["direction"] == "outbound" else "Cliente",
                    "text": str(row["text"] or ""),
                    "timestamp": row["timestamp"],
                }
                for row in reversed(c.fetchall())
            ]
            return messages
        finally:
            conn.close()
    except Exception as e:
        print(f"Failed to get chat context: {e}")
        return []


def _extract_keywords(question: str, limit: int = 4) -> list[str]:
    tokens = re.findall(r"[a-zA-Z0-9áéíóúñÁÉÍÓÚÑ]{3,}", (question or "").lower())
    stop = {
        "para", "como", "esta", "este", "hola", "gracias", "favor", "donde", "cuando", "sobre",
        "porque", "tengo", "necesito", "puedo", "quiero", "usted", "ustedes", "ellos", "ellas", "nosotros",
    }
    out = []
    seen = set()
    for token in tokens:
        if token in stop or token in seen:
            continue
        seen.add(token)
        out.append(token)
        if len(out) >= limit:
            break
    return out


def _build_runtime_context(runtime_db_path: Path, keywords: list[str], limit: int = 3) -> list[str]:
    if not runtime_db_path or not runtime_db_path.exists() or not keywords:
        return []
    try:
        conn = sqlite3.connect(runtime_db_path)
        try:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()

            clauses = " OR ".join(["LOWER(COALESCE(message, '')) LIKE ?" for _ in keywords])
            params = [f"%{kw}%" for kw in keywords] + [limit]
            c.execute(
                f"""
                SELECT DISTINCT chat_name, COALESCE(message, '') AS text
                FROM messages
                WHERE direction = 'inbound'
                  AND ({clauses})
                ORDER BY id DESC
                LIMIT ?
                """,
                params,
            )
            rows = c.fetchall()
            return [f"- {r['chat_name']}: {str(r['text'])[:120]}" for r in rows if str(r['text'] or '').strip()]
        finally:
            conn.close()
    except Exception as e:
        print(f"Failed to build runtime context: {e}")
        return []


def _build_historical_context(historical_db_path: Path, keywords: list[str], limit: int = 3) -> list[str]:
    if not historical_db_path or not historical_db_path.exists() or not keywords:
        return []
    try:
        conn = sqlite3.connect(historical_db_path)
        try:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            clauses = " OR ".join(["LOWER(COALESCE(text_clean, '')) LIKE ?" for _ in keywords])
            params = [f"%{kw}%" for kw in keywords] + [limit]
            c.execute(
                f"""
                SELECT DISTINCT thread, COALESCE(text_clean, '') AS text
                FROM messages_curated_tagged
                WHERE ({clauses})
                ORDER BY COALESCE(relevance_score, 0) DESC, id DESC
                LIMIT ?
                """,
                params,
            )
            rows = c.fetchall()
            return [f"- {r['thread']}: {str(r['text'])[:120]}" for r in rows if str(r['text'] or '').strip()]
        finally:
            conn.close()
    except Exception as e:
        print(f"Failed to build historical context: {e}")
        return []


def _build_context_summary(runtime_db_path: Path, historical_db_path: Path, question: str) -> str:
    """
    Build a summary of relevant context from the database.
    Searches for similar messages and their responses.
    """
    keywords = _extract_keywords(question)
    if not keywords:
        return ""

    runtime_lines = _build_runtime_context(runtime_db_path, keywords, limit=3)
    historical_lines = _build_historical_context(historical_db_path, keywords, limit=4)

    blocks = []
    if runtime_lines:
        blocks.append("Mensajes recientes del chat activo:\n" + "\n".join(runtime_lines))
    if historical_lines:
        blocks.append("Histórico limpio relevante (emails/WhatsApp):\n" + "\n".join(historical_lines))
    return "\n\n".join(blocks)


def _pick_variant(
    options: list[str],
    mode: str = "default",
    previous_response: str = "",
    recent_responses: list[str] | None = None,
) -> str:
    if not options:
        return ""

    blocked = {
        " ".join(str(resp or "").strip().lower().split())
        for resp in (recent_responses or [])
        if str(resp or "").strip()
    }
    previous = " ".join((previous_response or "").strip().lower().split())
    if previous:
        blocked.add(previous)

    if mode == "alternate" and len(options) > 1:
        candidates = [opt for opt in options if " ".join(opt.strip().lower().split()) not in blocked]
        if candidates:
            return random.choice(candidates)

    no_repeat = [opt for opt in options if " ".join(opt.strip().lower().split()) not in blocked]
    if no_repeat:
        return random.choice(no_repeat)

    # If all base options are already blocked, synthesize a fresh phrasing variant.
    variants_prefix = [
        "Perfecto,",
        "Con gusto,",
        "Claro,",
        "Excelente,",
        "Entendido,",
    ]
    variants_suffix = [
        "Si deseas, te comparto el detalle completo en el siguiente mensaje.",
        "Si te parece, te envío ahora el resumen más puntual para avanzar.",
        "También puedo ajustarlo según tu caso específico.",
        "Y si quieres, lo adapto en formato breve para responder al cliente de inmediato.",
        "Si prefieres, te lo ordeno paso a paso para que quede listo para enviar.",
    ]

    for base in options:
        cleaned = base.strip()
        for pref in variants_prefix:
            for suf in variants_suffix:
                candidate = f"{pref} {cleaned} {suf}".strip()
                norm = " ".join(candidate.lower().split())
                if norm not in blocked:
                    return candidate

    return random.choice(options)


def _pattern_match_response(
    question: str,
    mode: str = "default",
    previous_response: str = "",
    recent_responses: list[str] | None = None,
) -> str:
    """
    Legacy pattern-matching fallback for when Ollama is unavailable.
    """
    text = (question or "").strip().lower()
    if not text:
        return _pick_variant([
            "Gracias por escribirnos. ¿Podrías contarme un poco más para ayudarte mejor?",
            "Gracias por tu mensaje. Si me das un poco más de detalle, te ayudo con una respuesta más precisa.",
            "Con gusto te apoyo. ¿Me compartes más contexto para orientarte mejor?",
        ], mode=mode, previous_response=previous_response, recent_responses=recent_responses)
    if "precio" in text or "costo" in text:
        return _pick_variant([
            "Gracias por tu consulta. Te comparto la información comercial actualizada del programa y las opciones de pago disponibles.",
            "Con gusto. Te resumo costos vigentes y las modalidades de pago para que evalúes la mejor opción.",
            "Perfecto, te comparto el detalle de inversión y alternativas de pago actualmente habilitadas.",
        ], mode=mode, previous_response=previous_response, recent_responses=recent_responses)
    if "fecha" in text or "cronograma" in text or "cuando" in text:
        return _pick_variant([
            "Claro. Te comparto el cronograma referencial del curso y las próximas fechas confirmadas para matrícula.",
            "Con gusto. Te indico las fechas más cercanas y el calendario general para que te organices.",
            "Perfecto, te comparto el cronograma actualizado y las próximas fechas de inicio disponibles.",
        ], mode=mode, previous_response=previous_response, recent_responses=recent_responses)
    if "inscrip" in text or "matric" in text or "registro" in text:
        return _pick_variant([
            "Perfecto. Te explico el proceso de inscripción paso a paso para que puedas completar tu matrícula sin inconvenientes.",
            "Excelente, te detallo los pasos de registro y los requisitos para matricularte correctamente.",
            "Claro, te guío con el proceso de inscripción de forma simple para que avances sin problemas.",
        ], mode=mode, previous_response=previous_response, recent_responses=recent_responses)
    if "acceso" in text or "plataforma" in text or "enlace" in text:
        return _pick_variant([
            "Con gusto. Te indico el flujo de acceso a plataforma y los pasos recomendados para iniciar correctamente.",
            "Claro, te comparto cómo ingresar a la plataforma y qué validar en el primer acceso.",
            "Perfecto, te explico la ruta de acceso y una guía rápida para empezar sin contratiempos.",
        ], mode=mode, previous_response=previous_response, recent_responses=recent_responses)
    return _pick_variant([
        "Gracias por tu mensaje. Te comparto un resumen claro del programa y la mejor guía para tu siguiente paso.",
        "Gracias por escribirnos. Te envío una orientación breve y clara para que sepas cómo continuar.",
        "Con gusto. Te doy una guía práctica del siguiente paso según tu consulta.",
    ], mode=mode, previous_response=previous_response, recent_responses=recent_responses)


def is_ignored_chat_id(chat_id: str, chat_name: str = "") -> bool:
    chat_id_norm = str(chat_id or "").strip().lower()
    chat_name_norm = str(chat_name or "").strip().lower()

    if chat_id_norm in {"status", "status@broadcast"}:
        return True
    if chat_id_norm.endswith("@broadcast"):
        return True
    if chat_name_norm in {"status", "estados"}:
        return True
    return False


def parse_whatsapp_webhook(payload: dict) -> dict:
    try:
        entries = payload.get("entry") or []
        if not entries:
            raise ValueError("missing_entry")

        changes = entries[0].get("changes") or []
        if not changes:
            raise ValueError("missing_changes")

        value = changes[0].get("value") or {}
        contacts = value.get("contacts") or [{}]
        messages = value.get("messages") or []
        if not messages:
            raise ValueError("missing_messages")

        contact = contacts[0] if contacts else {}
        message = messages[0] or {}
        metadata = message.get("metadata") or {}

        wa_id = str(
            metadata.get("chat_id")
            or contact.get("wa_id")
            or message.get("from")
            or ""
        ).strip()
        profile_name = str(
            metadata.get("chat_name")
            or (contact.get("profile") or {}).get("name")
            or metadata.get("sender_name")
            or wa_id
        ).strip()
        sender_name = str(
            metadata.get("sender_name")
            or ("Yo" if metadata.get("from_me") else profile_name)
            or profile_name
        ).strip()
        body = str((message.get("text") or {}).get("body") or "").strip()

        if not wa_id:
            raise ValueError("missing_chat_id")
        if not body:
            raise ValueError("empty_message")

        if is_ignored_chat_id(wa_id, profile_name):
            return {
                "ignore": True,
                "reason": "ignored_chat",
                "chat_id": wa_id,
                "chat_name": profile_name,
                "message": body,
            }

        direction = str(metadata.get("direction") or "inbound").strip().lower()
        if direction not in {"inbound", "outbound"}:
            direction = "inbound"

        raw_ts = str(message.get("timestamp") or "")
        if raw_ts.isdigit():
            timestamp = datetime.fromtimestamp(int(raw_ts), tz=timezone.utc).isoformat()
        else:
            timestamp = datetime.now(timezone.utc).isoformat()

        return {
            "chat_id": wa_id,
            "chat_name": profile_name,
            "sender_name": sender_name,
            "message": body,
            "timestamp": timestamp,
            "status": "sent" if direction == "outbound" else "pending",
            "direction": direction,
            "whatsapp_message_id": str(message.get("id") or "").strip() or None,
            "has_media": bool(metadata.get("has_media")),
            "file_name": metadata.get("file_name") or None,
            "mime_type": metadata.get("mimetype") or metadata.get("mime_type") or None,
            "message_type": metadata.get("message_type") or message.get("type") or None,
        }
    except Exception as exc:
        log_event(
            "webhook_parse_failed",
            "Could not parse WhatsApp webhook",
            error=str(exc),
        )
        return {
            "ignore": True,
            "reason": "invalid_webhook_payload",
            "chat_id": "",
            "chat_name": "",
            "sender_name": "",
            "message": "",
            "status": "pending",
            "direction": "inbound",
        }


def send_to_bridge(to: str, text: str) -> dict:
    return _post_json(f"{BRIDGE_URL}/send", {"to": to, "text": text}, timeout=20)


def _post_json(url: str, payload: dict, timeout: int = 30) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    bridge_token = os.environ.get("VALENTINA_BRIDGE_TOKEN", "").strip()
    if bridge_token:
        headers["Authorization"] = "Bearer " + bridge_token
    req = request.Request(
        url,
        data=body,
        headers=headers,
        method="POST",
    )
    with urlopen_no_redirect(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw or "{}")


def send_file_to_bridge(to: str, file_path: str, caption: str = "") -> dict:
    return _post_json(
        f"{BRIDGE_URL}/send-file",
        {"to": to, "filePath": file_path, "caption": caption},
        timeout=60,
    )


def delete_message_from_bridge(chat_id: str, message_id: str) -> dict:
    return _post_json(
        f"{BRIDGE_URL}/delete-message",
        {"chat_id": chat_id, "message_id": message_id},
        timeout=30,
    )


def _safe_upload_name(name: str) -> str:
    raw = Path(str(name or "archivo")).name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", raw).strip(" .")
    return cleaned or "archivo"


def _save_outgoing_file(data: dict) -> Path:
    file_name = _safe_upload_name(str(data.get("file_name") or data.get("filename") or "archivo"))
    encoded = str(data.get("file_b64") or data.get("file_base64") or "").strip()
    if not encoded:
        raise ValueError("file_b64_required")
    if "," in encoded and encoded.lower().startswith("data:"):
        encoded = encoded.split(",", 1)[1]
    try:
        content = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise ValueError("invalid_file_b64") from exc
    if not content:
        raise ValueError("empty_file")
    max_bytes = int(os.environ.get("VALENTINA_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))
    if len(content) > max_bytes:
        raise ValueError(f"file_too_large_max_{max_bytes}_bytes")
    target_dir = DATA_DIR.resolve() / "outgoing_files"
    target_dir.mkdir(parents=True, exist_ok=True)
    if target_dir.is_symlink() or target_dir.resolve() != target_dir:
        raise ValueError("file_invalid_storage_path")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    target = target_dir / f"{stamp}_{file_name}"
    with target.open("xb") as handle:
        handle.write(content)
    return target


def should_send_feedback_to_spark(feedback: dict) -> tuple[bool, str]:
    chat_id = str(feedback.get("chat_id") or "").strip().lower()
    question = str(feedback.get("question") or feedback.get("incoming_message") or "").strip()
    answer = str(feedback.get("answer") or feedback.get("human_final") or "").strip()

    if not answer:
        return False, "empty_answer"

    if len(answer) < 12:
        return False, "answer_too_short"

    if "test" in chat_id:
        return False, "test_chat"

    blocked_exact = {
        "ok",
        "okay",
        "si",
        "sí",
        "no",
        "gracias",
        "thanks",
        "jaja",
        "jeje",
        "test",
        "prueba",
        ".",
        "...",
    }

    normalized_answer = " ".join(answer.lower().split()).strip("!¡?¿.,;: ")

    if normalized_answer in blocked_exact:
        return False, "blocked_generic_answer"

    normalized_question = " ".join(question.lower().split()).strip("!¡?¿.,;: ")

    if normalized_question in {"test", "prueba"}:
        return False, "blocked_test_question"

    return True, "ok"


def send_feedback_to_spark(feedback: dict, *, timeout: float = 30) -> dict:
    """
    Sends approved/edit feedback from the local Windows backend to the Spark RAG API.

    This keeps the local valentina.db feedback behavior, but also mirrors only useful
    approved replies to Spark so future responses can learn from human edits.
    """
    rag_api_url = os.environ.get("RAG_API_URL", "").strip().rstrip("/")

    should_send, reason = should_send_feedback_to_spark(feedback)
    if not should_send:
        return {
            "ok": False,
            "skipped": True,
            "reason": reason,
        }

    if not rag_configured():
        return {
            "ok": False,
            "skipped": True,
            "reason": "RAG_API_URL or RAG_API_UNIX_SOCKET not configured",
        }

    raw_keywords = feedback.get("keywords")
    if isinstance(raw_keywords, list):
        keywords = [str(k).strip() for k in raw_keywords if str(k).strip()]
    elif isinstance(raw_keywords, str):
        keywords = [k.strip() for k in raw_keywords.split(",") if k.strip()]
    else:
        keywords = []

    payload = {
        "chat_id": feedback.get("chat_id"),
        "message_id": feedback.get("message_id"),
        "question": feedback.get("question") or feedback.get("incoming_message") or "",
        "ai_draft": feedback.get("ai_draft") or feedback.get("draft") or feedback.get("suggestion") or "",
        "answer": feedback.get("answer") or feedback.get("human_final") or "",
        "topic": feedback.get("topic"),
        "label": feedback.get("label"),
        "keywords": keywords,
        "response_weight": feedback.get("response_weight") or 3,
        "approved": bool(feedback.get("approved", True)),
        "source": "windows_app",
    }

    return rag_request_json("POST", "/feedback", payload=payload, timeout=timeout, base_url=rag_api_url)

def _spark_customer_fact_request(
    method: str,
    chat_id: str,
    fact: str | None = None,
    message_id=None,
) -> dict:
    """Read (GET), set (POST) or clear (DELETE) a customer's fact on the Spark RAG API."""
    rag_api_url = os.environ.get("RAG_API_URL", "").strip().rstrip("/")

    if not rag_configured():
        return {"ok": False, "skipped": True, "reason": "RAG_API_URL or RAG_API_UNIX_SOCKET not configured"}

    chat_id = str(chat_id or "").strip()
    if not chat_id:
        return {"ok": False, "error": "chat_id is required"}

    if method == "POST":
        return rag_request_json("POST", "/customer-fact", payload={"chat_id": chat_id, "fact": fact or "", "message_id": message_id}, timeout=15, base_url=rag_api_url)
    else:
        return rag_request_json(method, "/customer-fact", params={"chat_id": chat_id}, timeout=15, base_url=rag_api_url)

# def finished
class Handler(BaseHTTPRequestHandler):
    server_version = "HMA"
    sys_version = ""

    def _cors_headers(self):
        origin = self.headers.get("Origin")
        if origin in _allowed_origins():
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type,X-API-Key,Authorization")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")

    def _authorize(self, path):
        origin = self.headers.get("Origin")
        if origin and origin not in _allowed_origins():
            self._send_json({"ok": False, "error": "origin_not_permitted"}, HTTPStatus.FORBIDDEN)
            return False
        # Prevent browser DNS rebinding against the unauthenticated local mode.
        if not _operator_token() and _is_loopback(HOST):
            try:
                host = urlparse("//" + self.headers.get("Host", "")).hostname or ""
            except ValueError:
                host = ""
            if not _is_loopback(host):
                self._send_json({"ok": False, "error": "host_not_permitted"}, HTTPStatus.FORBIDDEN)
                return False
        if path == "/health":
            return True
        if path == "/sync-upload" and self.command == "POST" and SYNC_API_KEY:
            # This dedicated credential authorizes upload only. do_POST checks
            # its header/body value after the bounded JSON read, before storage.
            return True
        token = _operator_token()
        if not token:
            if _requires_operator_token() or not _is_loopback(self.client_address[0]):
                self._send_json({"ok": False, "error": "operator_auth_not_configured"}, HTTPStatus.SERVICE_UNAVAILABLE)
                return False
            return True
        authorization = self.headers.get_all("Authorization", [])
        supplied = authorization[0] if len(authorization) == 1 else ""
        if not hmac.compare_digest(supplied.encode(), ("Bearer " + token).encode()):
            self._send_json({"ok": False, "error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
            return False
        return True

    def _send_json(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):  # noqa: N802
        if self.headers.get("Origin") not in _allowed_origins():
            self._send_json({"ok": False, "error": "origin_not_permitted"}, HTTPStatus.FORBIDDEN)
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self._cors_headers()
        self.end_headers()

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        if not self._authorize(path):
            return
        if path == "/health":
            model = spark_model_health() if spark_model_health is not None else {"available": False}
            self._send_json({
                "ok": True,
                "service": "backend",
                "whatsapp_provider": WHATSAPP_PROVIDER,
                "meta_configured": (
                    meta_configured() if WHATSAPP_PROVIDER == "meta" else False
                ),
                "spark_model_available": model.get("available") is True,
                "spark_model_status": model.get("model_status", "available" if model.get("available") is True else "unavailable"),
                "rag_service_available": model.get("rag_available", model.get("available") is True),
                "spark_generation_allowed": model.get("available") is True or (
                    model.get("rag_available") is True and model.get("model_status") == "unknown"),
                "ollama": {"available": bool(OLLAMA.health_check().get("available"))},
                "ai_provider": os.environ.get("AI_PROVIDER", "spark"),
                "rag_api_url_configured": rag_configured(),
                "rag_transport": rag_transport_name() if rag_configured() else None,
            })
            return
        if path == "/messages":
            self._send_json({"messages": fetch_messages(DB_PATH)})
            return
        if path.startswith("/documents/"):
            identifier = path.removeprefix("/documents/")
            try:
                if not identifier.isascii() or not identifier.isdigit() or len(identifier) > 12:
                    raise ValueError("document_invalid_id")
                document = read_meta_document(DB_PATH, DATA_DIR, int(identifier))
                name, mime, content = document or read_message_document(DB_PATH, DATA_DIR, int(identifier))
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name, safe=""))
                self._cors_headers()
                self.end_headers()
                self.wfile.write(content)
            except ValueError as exc:
                allowed = {"document_media_expired_or_unavailable", "document_meta_not_configured",
                           "document_meta_download_failed", "document_active_content", "document_invalid_size_or_type"}
                code = str(exc) if str(exc) in allowed else "document_unavailable_or_not_permitted"
                self._send_json({"ok": False, "error": code}, HTTPStatus.NOT_FOUND)
            except Exception:
                self._send_json({"ok": False, "error": "document_unavailable"}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        if path == "/contacts":
            self._send_json({"ok": True, "contacts": list_contacts(DB_PATH)})
            return
        if path == "/customer-profile":
            chat_id = (parse_qs(urlparse(self.path).query).get("chat_id") or [""])[0].strip()
            try:
                self._send_json({"ok": True, "profile": get_customer_profile(DB_PATH, chat_id)})
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception:
                self._send_json({"ok": False, "error": "profile_unavailable"}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if path == "/customer-notes":
            chat = (parse_qs(urlparse(self.path).query).get("chat_id") or [""])[0]
            try:
                self._send_json({"ok": True, **customer_notes(DB_PATH, chat)})
            except ValueError:
                self._send_json({"ok": False, "error": "customer_not_found"}, HTTPStatus.NOT_FOUND)
            return
        if path == "/metrics":
            self._send_json({"ok": True, "metrics": _metrics_snapshot(DB_PATH)})
            return
        if path == "/version-check":
            versions = _load_versions_payload()
            current = str(versions.get("current") or "v1")
            self._send_json(
                {
                    "ok": True,
                    "current": current,
                    "available": versions.get("available") or [current],
                    "profile": versions.get(current) or {},
                    "source": str(VERSIONS_PATH),
                }
            )
            return
        
        if path == "/customer-fact":
            chat_id = (parse_qs(urlparse(self.path).query).get("chat_id") or [""])[0].strip()
            try:
                self._send_json(_spark_customer_fact_request("GET", chat_id))
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_GATEWAY)
            return

        if path == "/outreach":
            self._send_json({"ok": True, "results": select_outreach_candidates(DB_PATH)})
            return

        self._send_json({"error": "not_found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self):  # noqa: N802
        path = urlparse(self.path).path
        if not self._authorize(path):
            return

        if path == "/sync-upload":
            remote_ip = str(getattr(self, "client_address", ["unknown"])[0] or "unknown")
            if _rate_limited(remote_ip, SYNC_RATE_LIMIT_MAX_PER_MIN):
                self._send_json({"ok": False, "error": "rate_limited"}, HTTPStatus.TOO_MANY_REQUESTS)
                return

            content_len_raw = str(self.headers.get("Content-Length", "0") or "0")
            content_len = int(content_len_raw) if content_len_raw.isdigit() else 0
            if content_len and content_len > SYNC_UPLOAD_MAX_BYTES:
                self._send_json(
                    {"ok": False, "error": "payload_too_large", "max_bytes": SYNC_UPLOAD_MAX_BYTES},
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                )
                return

        try:
            payload = self._read_json()
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if path == "/sync-upload" and SYNC_API_KEY:
            body_key = ""
            if isinstance(payload, dict):
                body_key = str(payload.get("api_key") or "").strip()
            header_key = str(self.headers.get("X-API-Key") or "").strip()
            provided = header_key or body_key
            if not hmac.compare_digest(provided.encode(), SYNC_API_KEY.encode()):
                self._send_json({"ok": False, "error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                return

        if path == "/test-webhook":
            if WHATSAPP_PROVIDER == "meta" or os.environ.get("HMA_ENV", "").strip().lower() == "production":
                self._send_json({
                    "ok": False,
                    "error": "meta_legacy_ingress_disabled" if WHATSAPP_PROVIDER == "meta" else "test_ingress_disabled",
                }, HTTPStatus.FORBIDDEN)
                return

            """Debugging endpoint: Inject test message as if from WhatsApp"""
            log_event("test_injection", "Test message injected via /test-webhook")
            test_payload = {
                "object": "whatsapp_business_account",
                "entry": [{
                    "id": "test-entry",
                    "changes": [{
                        "field": "messages",
                        "value": {
                            "contacts": [{
                                "wa_id": payload.get("from_number", "1234567890@c.us"),
                                "profile": {"name": payload.get("from_name", "Test User")},
                            }],
                            "messages": [{
                                "from": payload.get("from_number", "1234567890@c.us"),
                                "id": f"test-{datetime.now(timezone.utc).timestamp()}",
                                "timestamp": str(int(datetime.now(timezone.utc).timestamp())),
                                "type": "text",
                                "text": {"body": payload.get("message", "Test message")},
                            }],
                        },
                    }],
                }],
            }
            mapped = parse_whatsapp_webhook(test_payload)
            log_event("test_parsed", "Test message parsed", message_len=len(mapped.get('message') or ''))
            stored = insert_message(DB_PATH, mapped, direction="inbound")
            self._send_json({"ok": True, "stored": stored, "type": "test_injection"})
            return

        if path == "/sync-upload":
            data = payload if isinstance(payload, dict) else {}
            try:
                stored = _store_incoming_bundle(data)
                log_event("sync_upload_received", "Training bundle stored", **stored)
                self._send_json({"ok": True, "stored": stored})
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                self._send_json({"ok": False, "error": f"sync_upload_failed: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if path == "/sync-trigger":
            data = payload if isinstance(payload, dict) else {}
            sync_endpoint = SYNC_ENDPOINT
            if data.get("sync_endpoint") and data["sync_endpoint"] != SYNC_ENDPOINT:
                self._send_json({"ok": False, "error": "sync_endpoint_not_permitted"}, HTTPStatus.BAD_REQUEST)
                return
            if not sync_endpoint:
                self._send_json(
                    {
                        "ok": False,
                        "error": "sync_endpoint_missing",
                        "hint": "Configure VALENTINA_SYNC_ENDPOINT on the server",
                    },
                    HTTPStatus.BAD_REQUEST,
                )
                return

            try:
                bundle_name, bundle_bytes, metadata = _build_training_bundle(data)
                remote_resp = _post_bundle_to_remote(sync_endpoint, bundle_name, bundle_bytes, metadata)
                result = {
                    "sync_endpoint": sync_endpoint,
                    "bundle_name": bundle_name,
                    "bundle_size_bytes": len(bundle_bytes),
                    "metadata": metadata,
                    "remote_response": remote_resp,
                }
                log_event("sync_trigger_sent", "Training bundle sent to remote endpoint", **result)
                self._send_json({"ok": True, **result})
            except Exception as exc:
                self._send_json({"ok": False, "error": f"sync_trigger_failed: {exc}"}, HTTPStatus.BAD_GATEWAY)
            return

        if path == "/webhook":
            if WHATSAPP_PROVIDER == "meta":
                self._send_json({
                    "ok": False,
                    "error": "meta_legacy_ingress_disabled",
                }, HTTPStatus.FORBIDDEN)
                return

            log_event("webhook_received", "Incoming WhatsApp message", from_path=path)
            mapped = parse_whatsapp_webhook(payload if isinstance(payload, dict) else {})
            log_event("webhook_parsed", f"Parsed message from {mapped.get('chat_id')}",
                     chat_id=mapped.get('chat_id'),
                     sender=mapped.get('sender_name'),
                     message_len=len(mapped.get('message', '')))
            if mapped.get("ignore"):
                log_event("message_ignored", "Ignored non-chat WhatsApp message", chat_id=mapped.get("chat_id"), reason=mapped.get("reason"))
                self._send_json({"ok": True, "ignored": True, "reason": mapped.get("reason")})
                return
            direction = str(mapped.get("direction") or "inbound").strip().lower()
            if direction not in {"inbound", "outbound"}:
                direction = "inbound"
            stored = insert_message(DB_PATH, mapped, direction=direction)
            if stored.get("ignored"):
                log_event("message_ignored", "Ignored non-chat WhatsApp message", chat_id=stored.get("chat_id"), reason=stored.get("reason"))
                self._send_json({"ok": True, "ignored": True, "stored": stored})
                return
            if direction == "inbound":
                try:
                    classification = {
                        "categories": [],
                        "activate_interests": [],
                        "deactivate_interests": [],
                        "activate_programs": [],
                        "deactivate_programs": [],
                        "do_not_contact": None,
                    }

                    if spark_classify_profile is not None:
                        try:
                            classification = spark_classify_profile(
                                str(stored.get("message") or "")
                            )
                        except Exception as exc:
                            log_event(
                                "customer_profile_classification_failed",
                                "Customer profile classification unavailable",
                                chat_id=stored.get("chat_id"),
                                error=str(exc),
                            )

                    profile = apply_customer_profile_update(
                        DB_PATH,
                        stored.get("chat_id"),
                        classification,
                    )

                    log_event(
                        "customer_profile_ensured",
                        "Customer profile shell created or updated",
                        profile_id=profile.get("id"),
                        chat_id=profile.get("chat_id"),
                        categories=profile.get("categories"),
                        interests=profile.get("interests"),
                    )
                except Exception as exc:
                    log_event(
                        "customer_profile_failed",
                        "Customer profile shell could not be created or updated",
                        chat_id=stored.get("chat_id"),
                        error=str(exc),
                    )
            log_event("message_stored", "Message persisted to database",
                     msg_id=stored.get('id'),
                     chat_id=stored.get('chat_id'),
                     status=stored.get('status'))
            self._send_json({"ok": True, "stored": stored})
            return

        if path == "/contacts":
            data = payload if isinstance(payload, dict) else {}
            try:
                contact = upsert_contact(DB_PATH, data)
                log_event("contact_saved", "Contact saved", chat_id=contact.get("chat_id"), name=contact.get("name"))
                self._send_json({"ok": True, "contact": contact})
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if path == "/send-whatsapp-file":
            if WHATSAPP_PROVIDER == "meta":
                self._send_json({
                    "ok": False,
                    "error": "meta_operation_not_supported",
                    "provider": "meta",
                }, HTTPStatus.NOT_IMPLEMENTED)
                return

            data = payload if isinstance(payload, dict) else {}
            chat_id = str(data.get("chat_id") or "").strip()
            caption = str(data.get("caption") or data.get("message") or "").strip()
            chat_name = str(data.get("chat_name") or "Chat")
            if not chat_id:
                self._send_json({"ok": False, "error": "missing_chat_id"}, HTTPStatus.BAD_REQUEST)
                return
            outreach = self._begin_outreach_send(chat_id)
            if outreach is None:
                return
            try:
                saved_path = _save_outgoing_file(data)
                stored = insert_message(
                    DB_PATH,
                    {
                        "chat_id": chat_id,
                        "chat_name": chat_name,
                        "sender_name": data.get("sender_name") or "Valentina",
                        "message": caption or f"Archivo adjunto: {saved_path.name}",
                        "status": "pending",
                        "has_media": True,
                        "file_name": saved_path.name,
                        "mime_type": str(data.get("file_type") or ""),
                    },
                    direction="outbound",
                )
                bridge = send_file_to_bridge(chat_id, str(saved_path), caption)
                bridge_id = bridge.get("id") or bridge.get("message_id")
                update_message_delivery(DB_PATH, int(stored.get("id") or 0), whatsapp_message_id=bridge_id, status="sent")
                stored["status"] = "sent"
                stored["whatsapp_message_id"] = bridge_id
                log_event("file_sent_success", "File sent via bridge", chat_id=chat_id, file_name=saved_path.name, msg_id=stored.get("id"))
                self._send_json({"ok": True, "queued": stored, "bridge": bridge,
                                 "outreach": outreach["action"]})
            except ValueError as exc:
                cancel_outreach_send(DB_PATH, chat_id, outreach)
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                cancel_outreach_send(DB_PATH, chat_id, outreach)
                log_event("file_sent_failed", f"Bridge file delivery failed: {str(exc)}", chat_id=chat_id, error=str(exc))
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_GATEWAY)
            return

        if path == "/delete-whatsapp-message":
            if WHATSAPP_PROVIDER == "meta":
                self._send_json({
                    "ok": False,
                    "error": "meta_operation_not_supported",
                    "provider": "meta",
                }, HTTPStatus.NOT_IMPLEMENTED)
                return

            data = payload if isinstance(payload, dict) else {}
            chat_id = str(data.get("chat_id") or "").strip()
            message_id = str(data.get("message_id") or data.get("whatsapp_message_id") or "").strip()
            if not chat_id or not message_id:
                self._send_json({"ok": False, "error": "missing_chat_id_or_message_id"}, HTTPStatus.BAD_REQUEST)
                return
            try:
                bridge = delete_message_from_bridge(chat_id, message_id)
                log_event("message_delete_requested", "Delete sent to bridge", chat_id=chat_id, message_id=message_id)
                self._send_json({"ok": True, "bridge": bridge})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_GATEWAY)
            return

        if path == "/customer-fact":
            data = payload if isinstance(payload, dict) else {}
            chat_id = str(data.get("chat_id") or "").strip()
            fact = str(data.get("fact") or "").strip()

            try:
                if fact:
                    result = _spark_customer_fact_request("POST", chat_id, fact, data.get("message_id"))
                else:
                    result = _spark_customer_fact_request("DELETE", chat_id)

                log_event("customer_fact_updated", "Customer fact updated by reviewer", chat_id=chat_id, cleared=not fact)
                self._send_json(result)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_GATEWAY)
            return

        if path == "/customer-notes":
            try:
                if not isinstance(payload.get("notes"), str):
                    raise ValueError("invalid_note")
                result = customer_notes(DB_PATH, payload.get("chat_id"), payload["notes"])
                self._send_json({"ok": True, **result})
            except ValueError:
                self._send_json({"ok": False, "error": "invalid_customer_note"}, HTTPStatus.BAD_REQUEST)
            return

        if path == "/feedback":
            data = payload if isinstance(payload, dict) else {}

            save_feedback(DB_PATH, data)

            spark_feedback_result = None
            try:
                spark_feedback_result = send_feedback_to_spark(data)
            except Exception as exc:
                spark_feedback_result = {
                    "ok": False,
                    "error": str(exc),
                }

            # The fact is sent on its own, so it is never lost when
            # should_send_feedback_to_spark() skips a short or generic reply.
            customer_fact_result = None
            fact_text = str(data.get("customer_fact") or "").strip()
            fact_chat_id = str(data.get("chat_id") or "").strip()

            if fact_text and fact_chat_id:
                try:
                    customer_fact_result = _spark_customer_fact_request(
                        "POST", fact_chat_id, fact_text, data.get("message_id")
                    )
                except Exception as exc:
                    customer_fact_result = {"ok": False, "error": str(exc)}

            log_event(
                "feedback_saved",
                "Learning feedback saved",
                approved=data.get("approved"),
                chat_id=data.get("chat_id"),
                spark_feedback=spark_feedback_result,
                customer_fact=customer_fact_result,
            )

            self._send_json({
                "ok": True,
                "spark_feedback": spark_feedback_result,
                "customer_fact": customer_fact_result,
            })
            return

        if path == "/generate-response":
            data = payload if isinstance(payload, dict) else {}
            question = str(data.get("question") or "")
            chat_id = str(data.get("chat_id") or "")
            mode = str(data.get("mode") or "default")
            previous_response = str(data.get("previous_response") or "")
            raw_recent = data.get("recent_responses") or []
            recent_responses = [str(item or "").strip() for item in raw_recent if str(item or "").strip()]
            response = build_suggested_response(
                question,
                chat_id=chat_id,
                db_path=DB_PATH,
                mode=mode,
                previous_response=previous_response,
                recent_responses=recent_responses,
            )
            log_event("response_generated", "IA suggestion generated",
                     question_len=len(question),
                     response_len=len(response),
                     using_ollama=bool(os.environ.get("ALLOW_LOCAL_OLLAMA_FALLBACK", "false").lower() == "true" and OLLAMA.available),
                     ai_provider=os.environ.get("AI_PROVIDER", "spark"),
                     mode=mode)
            generated = bool(response.strip()) and not response.startswith("No se pudo generar la respuesta")
            self._send_json({"ok": generated, "response": response,
                             **({} if generated else {"error": "spark_generation_unavailable"})},
                            HTTPStatus.OK if generated else HTTPStatus.BAD_GATEWAY)
            return

        if path == "/confirm-whatsapp-send":
            if WHATSAPP_PROVIDER == "meta":
                self._send_json({
                    "ok": False,
                    "error": "meta_operation_not_supported",
                    "provider": "meta",
                }, HTTPStatus.NOT_IMPLEMENTED)
                return

            data = payload if isinstance(payload, dict) else {}
            chat_id = str(data.get("chat_id") or "").strip()
            whatsapp_message_id = str(
                data.get("whatsapp_message_id")
                or data.get("message_id")
                or ""
            ).strip()
            responded_ids = _to_int_list(
                data.get("responded_message_ids") or []
            )

            try:
                result = confirm_outbound_response(
                    DB_PATH,
                    chat_id,
                    whatsapp_message_id,
                    responded_ids,
                )
                log_event(
                    "whatsapp_send_confirmed",
                    "Confirmed outbound response bookkeeping",
                    chat_id=chat_id,
                    whatsapp_message_id=whatsapp_message_id,
                    resolved_count=result.get("resolved"),
                    linked_count=result.get("linked"),
                )
                self._send_json({"ok": True, **result})
            except ValueError as exc:
                self._send_json(
                    {"ok": False, "error": str(exc)},
                    HTTPStatus.BAD_REQUEST,
                )
            except Exception as exc:
                log_event(
                    "whatsapp_send_confirmation_failed",
                    "Could not confirm outbound response bookkeeping",
                    chat_id=chat_id,
                    whatsapp_message_id=whatsapp_message_id,
                    error=str(exc),
                )
                self._send_json(
                    {"ok": False, "error": str(exc)},
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                )
            return

        if path == "/send-whatsapp":
            data = payload if isinstance(payload, dict) else {}

            if WHATSAPP_PROVIDER == "meta":
                self._send_meta_reply(data)
                return
            chat_id = str(data.get("chat_id") or "")
            message = str(data.get("message") or "")
            responded_ids = _to_int_list(data.get("responded_message_ids") or [])
            log_event("send_whatsapp_initiated", "User sending WhatsApp message",
                     chat_id=chat_id,
                     message_len=len(message))
            outreach = self._begin_outreach_send(chat_id)
            if outreach is None:
                return
            stored = insert_message(DB_PATH, data, direction="outbound")
            try:
                bridge = send_to_bridge(chat_id, message)
                bridge_id = bridge.get("id") or bridge.get("message_id")
                update_message_delivery(DB_PATH, int(stored.get("id") or 0), whatsapp_message_id=bridge_id, status="sent")
                stored["status"] = "sent"
                stored["whatsapp_message_id"] = bridge_id
                # Only mark pending inbound as sent AFTER bridge confirms delivery (no race condition)
                if responded_ids:
                    resolved = resolve_pending_inbound_by_ids(DB_PATH, chat_id, responded_ids)
                    linked = link_outbound_to_inbound(DB_PATH, int(stored.get("id") or 0), responded_ids)
                else:
                    resolved = resolve_pending_inbound_for_chat(DB_PATH, chat_id)
                    linked = 0
                log_event("message_sent_success", "Message sent via bridge",
                         msg_id=stored.get('id'),
                         chat_id=chat_id,
                         resolved_count=resolved,
                         linked_count=linked)
                self._send_json({"ok": True, "queued": stored, "bridge": bridge, "resolved": resolved,
                                 "linked": linked, "outreach": outreach["action"]})
            except Exception as exc:
                cancel_outreach_send(DB_PATH, chat_id, outreach)
                log_event("message_sent_failed", f"Bridge delivery failed: {str(exc)}",
                         msg_id=stored.get('id'),
                         error=str(exc))
                self._send_json({"ok": False, "queued": stored, "bridge_error": str(exc), "resolved": 0}, HTTPStatus.BAD_GATEWAY)
            return

        if path in ("/outreach/approve", "/outreach/reject",
                    "/outreach/restore", "/outreach/sent"):
            data = payload if isinstance(payload, dict) else {}
            chat_id = str(data.get("chat_id") or "").strip()
            try:
                if path == "/outreach/approve":
                    result = approve_outreach_candidate(DB_PATH, chat_id)
                elif path == "/outreach/reject":
                    result = reject_outreach_candidate(DB_PATH, chat_id, note=data.get("note"))
                elif path == "/outreach/restore":
                    result = restore_outreach_candidate(DB_PATH, chat_id)
                else:
                    result = record_outreach_sent(DB_PATH, chat_id, topic=data.get("topic"))
                log_event("outreach_action", "Outreach operator action saved",
                          action=path, chat_id=chat_id)
                self._send_json({"ok": True, "result": result})
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)},
                                HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        self._send_json({"error": "not_found"}, HTTPStatus.NOT_FOUND)

    def _begin_outreach_send(self, chat_id):
        """Outreach check before a send. Returns None after answering if it's blocked."""
        try:
            return begin_outreach_send(DB_PATH, chat_id)
        except ValueError as exc:
            log_event("outreach_send_blocked", "Send blocked by outreach rules",
                      chat_id=chat_id, reason=str(exc))
            self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.FORBIDDEN)
        except Exception as exc:
            # Fails closed: nothing is sent if the check itself breaks.
            log_event("outreach_send_check_failed", "Outreach send check failed",
                      chat_id=chat_id, error=str(exc))
            self._send_json({"ok": False, "error": "outreach_check_failed"},
                            HTTPStatus.INTERNAL_SERVER_ERROR)
        return None

    def _send_meta_reply(self, data):
        chat_id = str(data.get("chat_id") or "").strip()
        message = str(data.get("message") or "").strip()
        stored = None
        reserved = False
        request_id = str(data.get("request_id") or "").strip()

        # Checked before the Meta request is reserved, so a blocked send
        # leaves nothing behind. An outreach message needs a Meta template.
        try:
            if check_outreach_send(DB_PATH, chat_id) == "outreach":
                raise ValueError("meta_template_required")
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc), "provider": "meta"},
                            HTTPStatus.FORBIDDEN)
            return
        except Exception:
            self._send_json({"ok": False, "error": "outreach_check_failed", "provider": "meta"},
                            HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        try:
            if not message or len(message) > 4096:
                raise MetaSendError("meta_invalid_message")

            reservation = reserve_request(
                DB_PATH, request_id, chat_id, message
            )

            if not reservation["reserved"]:
                if reservation["status"] == "accepted":
                    self._send_json({
                        "ok": True,
                        "provider": "meta",
                        "delivery_status": "accepted",
                        "duplicate_request": True,
                        # A replay confirms Meta acceptance, but cannot prove
                        # that original response bookkeeping/learning completed.
                        "bookkeeping_warning": True,
                        "whatsapp_message_id": reservation["whatsapp_message_id"],
                    })
                else:
                    self._send_json({
                        "ok": False,
                        "error": "meta_request_already_attempted",
                        "request_status": reservation["status"],
                    }, HTTPStatus.CONFLICT)
                return

            reserved = True

            if not meta_configured():
                raise MetaSendError("meta_not_configured")

            validate_meta_reply(DB_PATH, chat_id)

            stored = insert_message(DB_PATH, {
                "chat_id": chat_id,
                "chat_name": str(data.get("chat_name") or chat_id),
                "sender_name": "Valentina",
                "message": message,
                "status": "pending",
            }, direction="outbound")

            if not stored.get("id"):
                raise MetaSendError("meta_message_storage_failed")

            result = send_meta_text(chat_id, message)

        except Exception as exc:
            if reserved:
                try:
                    finish_request(
                        DB_PATH, request_id,
                        "unknown" if stored else "failed",
                    )
                except Exception:
                    # Keep the reservation blocked if finalization fails.
                    pass

            if stored and stored.get("id"):
                try:
                    update_message_delivery(
                        DB_PATH, int(stored["id"]), status="unknown"
                    )
                except Exception:
                    # A bookkeeping failure must not permit retransmission.
                    pass

            self._send_json({
                "ok": False,
                "error": str(exc) if isinstance(exc, MetaSendError)
                    else "meta_send_failed",
                "provider": "meta",
            }, HTTPStatus.BAD_REQUEST if stored is None
                else HTTPStatus.BAD_GATEWAY)
            return

        request_warning = False

        try:
            finish_request(
                DB_PATH, request_id, "accepted", result["id"]
            )
        except Exception:
            request_warning = True

        try:
            update_message_delivery(
                DB_PATH,
                int(stored["id"]),
                whatsapp_message_id=result["id"],
                status="accepted",
            )
            stored["status"] = "accepted"
            stored["whatsapp_message_id"] = result["id"]

            requested_ids = _to_int_list(
                data.get("responded_message_ids") or []
            )

            valid_ids = []

            if requested_ids:
                placeholders = ",".join("?" for _ in requested_ids)

                with closing(sqlite3.connect(DB_PATH)) as conn:
                    rows = conn.execute(
                        f"""
                        SELECT id FROM messages
                        WHERE chat_id = ?
                          AND direction = 'inbound'
                          AND status = 'pending'
                          AND id IN ({placeholders})
                        """,
                        [chat_id, *requested_ids],
                    ).fetchall()

                valid_ids = [int(row[0]) for row in rows]

            resolved = resolve_pending_inbound_by_ids(
                DB_PATH, chat_id, valid_ids
            )

            linked = link_outbound_to_inbound(
                DB_PATH, int(stored["id"]), valid_ids
            )

            # Only this original accepted request may learn. Replays return above.
            # Derive customer question and final answer from persisted rows, not
            # renderer-provided identity/question/approval fields.
            learning = None
            if valid_ids and isinstance(data.get("learning"), dict):
                try:
                    with closing(sqlite3.connect(DB_PATH)) as conn:
                        questions = conn.execute(
                            "SELECT message FROM messages WHERE chat_id = ? AND direction = 'inbound' "
                            "AND id IN (" + ",".join("?" for _ in valid_ids) + ") ORDER BY id",
                            [chat_id, *valid_ids],
                        ).fetchall()
                    options = data["learning"]
                    feedback = {key: options[key] for key in
                                ("ai_draft", "topic", "label", "keywords", "response_weight") if key in options}
                    feedback.update({
                        "approved": True, "chat_id": chat_id, "message_id": stored["id"],
                        "question": "\n".join(row[0] for row in questions),
                        "answer": message, "note": "meta_accepted_operator_reply",
                    })
                    save_feedback(DB_PATH, feedback)
                    learning = {"ok": True, "spark_feedback": send_feedback_to_spark(feedback, timeout=5)}
                except Exception:
                    learning = {"ok": False, "error": "meta_feedback_incomplete"}

            self._send_json({
                "resolved": resolved,
                "linked": linked,
                "bookkeeping_warning": request_warning,
                "ok": True,
                "provider": "meta",
                "queued": stored,
                "delivery_status": "accepted",
                "learning": learning,
            })

        except Exception:
            self._send_json({
                "ok": True,
                "provider": "meta",
                "delivery_status": "accepted",
                "bookkeeping_warning": True,
                "whatsapp_message_id": result["id"],
            })

    def _read_json(self):
        length_raw = str(self.headers.get("Content-Length", "0") or "0")
        if self.headers.get("Transfer-Encoding") or not re.fullmatch(r"[0-9]{1,9}", length_raw):
            raise ValueError("invalid_content_length")
        length = int(length_raw)
        if length > SYNC_UPLOAD_MAX_BYTES:
            raise ValueError("payload_too_large")

        if not length:
            return {}

        raw_bytes = self.rfile.read(length)
        if len(raw_bytes) != length:
            raise ValueError("incomplete_json_body")

        # Try UTF-8 first, then Windows latin-1 fallback.
        try:
            raw = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raw = raw_bytes.decode("latin-1", errors="replace")

        raw = raw.strip()

        if not raw:
            return {}

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("invalid_json") from exc
        if not isinstance(payload, dict):
            raise ValueError("json_object_required")
        return payload

    def log_message(self, format, *args):  # noqa: A003
        return


def main() -> None:
    if _requires_operator_token() and not _operator_token():
        raise RuntimeError("VALENTINA_OPERATOR_TOKEN is required for production or network binding")
    ensure_database(DB_PATH, DEFAULT_SEED_MESSAGES)
    cleanup_meta_documents(DATA_DIR)
    log_event("backend_starting", f"Server starting on {HOST}:{PORT}",
             host=HOST, port=PORT, db_path=str(DB_PATH))
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Valentina backend running on http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log_event("backend_stopping", "Server shutdown requested")
        pass
    finally:
        server.server_close()
        log_event("backend_stopped", "Server stopped")


if __name__ == "__main__":
    main()
