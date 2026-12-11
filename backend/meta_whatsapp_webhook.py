"""Standalone Sprint 4 Meta WhatsApp webhook service.

This service is the replacement-path receiver for simulated Meta-style
WhatsApp webhook events.

It does not depend on the legacy Baileys incoming-message route and does
not modify the existing Windows client backend server.
"""

from __future__ import annotations

import os
import hmac
import hashlib
import json
import re
from contextlib import closing
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from profile_classifier import classify_profile_text
from whatsapp_event_normalizer import (
    InvalidCustomerId,
    InvalidMetaEvent,
    LegacyChatIdConflict,
    normalize_meta_event,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WINDOWS_BACKEND_DIR = PROJECT_ROOT / "apps" / "windows-client" / "backend"

# Team B persistence currently lives in the Windows-client backend package.
# Add that directory explicitly without importing or starting main.py.
if str(WINDOWS_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(WINDOWS_BACKEND_DIR))

from db import apply_customer_profile_update, ensure_database, insert_message  # noqa: E402
from outreach_candidates import record_inbound_activity  # noqa: E402
from operator_state import apply_receipts, validate_receipts, RANK  # noqa: E402
from meta_documents import document_metadata, register_document  # noqa: E402


def resolve_data_dir() -> Path:
    """Resolve Team B's existing local data directory."""

    env_dir = os.environ.get("VALENTINA_DATA_DIR", "").strip()

    if env_dir:
        return Path(env_dir).expanduser().resolve()

    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()

    if local_app_data:
        return (Path(local_app_data) / "ValentinaReview").resolve()

    return (PROJECT_ROOT / "apps" / "windows-client" / "data").resolve()


def resolve_team_b_db_path(data_dir: Path) -> Path:
    """Resolve the same Team B database location used by the legacy app."""

    env_db = os.environ.get("VALENTINA_DB_PATH", "").strip()

    if env_db:
        return Path(env_db).expanduser().resolve()

    preferred = (data_dir / "valentina.db").resolve()
    legacy = (WINDOWS_BACKEND_DIR / "valentina.db").resolve()

    if not preferred.exists() and legacy.exists():
        return legacy

    return preferred


def resolve_memory_db_path() -> Path:
    """Resolve Team A's existing customer-memory database."""

    configured = os.environ.get("CUSTOMER_MEMORY_DB_PATH", "").strip()

    if configured:
        return Path(configured).expanduser().resolve()

    return (
        PROJECT_ROOT
        / "data"
        / "processed"
        / "feedback.sqlite"
    ).resolve()


DATA_DIR = resolve_data_dir()
TEAM_B_DB_PATH = resolve_team_b_db_path(DATA_DIR)
MEMORY_DB_PATH = resolve_memory_db_path()


app = FastAPI(
    title="Outlook HMA Meta WhatsApp Webhook",
    version="0.1.0",
)


@app.get("/health")
def health() -> dict:
    """Simple local-service health check."""

    return {
        "ok": True,
        "service": "meta-whatsapp-webhook",
    }


@app.get("/webhook", response_class=PlainTextResponse)
def verify_meta_webhook(request: Request):
    """Meta subscription verification; the secret stays on the receiver."""
    expected = os.environ.get("META_WEBHOOK_VERIFY_TOKEN", "").strip()
    query = request.query_params
    supplied = query.get("hub.verify_token", "")
    challenge = query.get("hub.challenge", "")
    if (not expected or not supplied or query.get("hub.mode") != "subscribe"
            or not challenge or len(challenge) > 1024
            or not hmac.compare_digest(supplied.encode(), expected.encode())):
        raise HTTPException(status_code=403, detail="Webhook verification rejected.")
    return PlainTextResponse(challenge)

import threading

_META_PROCESS_LOCK = threading.Lock()


def split_meta_messages(payload: object) -> list[dict]:
    """Separate a Meta webhook payload into individual message events."""

    if not isinstance(payload, dict):
        raise InvalidMetaEvent("Meta payload must be a mapping.")

    # Support the existing direct-value test format.
    if "messages" in payload or "contacts" in payload or "statuses" in payload:
        values = [payload]
    else:
        entries = payload.get("entry")

        if not isinstance(entries, list) or not entries:
            raise InvalidMetaEvent("Meta webhook entries are missing.")

        values = []

        for entry in entries:
            if not isinstance(entry, dict):
                raise InvalidMetaEvent("Invalid Meta entry.")

            changes = entry.get("changes")

            if not isinstance(changes, list):
                raise InvalidMetaEvent("Invalid Meta changes.")

            for change in changes:
                if not isinstance(change, dict):
                    raise InvalidMetaEvent("Invalid Meta change.")

                if change.get("field") != "messages":
                    continue

                value = change.get("value")

                if not isinstance(value, dict):
                    raise InvalidMetaEvent("Invalid Meta value.")

                values.append(value)

    individual_events = []

    for value in values:
        messages = value.get("messages")
        contacts = value.get("contacts")

        if not isinstance(messages, list):
            continue

        for message in messages:
            if not isinstance(message, dict):
                raise InvalidMetaEvent("Invalid Meta message.")

            sender = str(message.get("from") or "").strip()

            # Match the contact to the sender of this message.
            matching_contacts = [
                contact
                for contact in (contacts if isinstance(contacts, list) else [])
                if isinstance(contact, dict)
                and str(contact.get("wa_id") or "").strip() == sender
            ]

            # Let the normalizer reject missing or mismatched contacts.
            selected_contacts = (
                matching_contacts if matching_contacts else contacts
            )

            individual_events.append({
                "contacts": selected_contacts,
                "messages": [message],
            })

    if not individual_events:
        # A valid status-only notification has no customer messages.
        status_only = bool(values) and all(
            isinstance(value.get("statuses"), list)
            and bool(value["statuses"])
            and not value.get("messages")
            for value in values
        )

        if status_only:
            return []

        raise InvalidMetaEvent("Meta event contains no inbound messages.")

    return individual_events



def load_completed_meta_message(db_path, message_id):
    """Return a previously completed webhook result, if available."""
    import json
    import sqlite3

    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS meta_processed_messages (
                whatsapp_message_id TEXT PRIMARY KEY,
                result_json TEXT NOT NULL
            )
            """
        )

        row = connection.execute(
            """
            SELECT result_json
            FROM meta_processed_messages
            WHERE whatsapp_message_id = ?
            """,
            (message_id,),
        ).fetchone()

    return json.loads(row[0]) if row else None


def save_completed_meta_message(db_path, message_id, result):
    """Record completion only after all processing succeeds."""
    import json
    import sqlite3

    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute(
            """
            INSERT INTO meta_processed_messages (
                whatsapp_message_id,
                result_json
            )
            VALUES (?, ?)
            ON CONFLICT(whatsapp_message_id) DO NOTHING
            """,
            (message_id, json.dumps(result, ensure_ascii=False)),
        )


@app.post("/webhook")
async def receive_meta_webhook(request: Request) -> dict:
    """Normalize, save, and classify every inbound Meta text message."""

    # App secret, NOT the subscription verify token or Graph access token.
    # Fail closed in every environment; synthetic callers must sign too.
    secret = os.environ.get("META_APP_SECRET", "")
    if not secret:
        raise HTTPException(status_code=503, detail="Webhook signing is not configured.")
    signatures = request.headers.getlist("x-hub-signature-256")
    if len(signatures) != 1 or not re.fullmatch(r"sha256=[0-9a-f]{64}", signatures[0]):
        raise HTTPException(status_code=403, detail="Webhook signature rejected.")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 1024 * 1024:
            raise HTTPException(status_code=413, detail="Webhook payload too large.")
        raw.extend(chunk)
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signatures[0], expected):
        raise HTTPException(status_code=403, detail="Webhook signature rejected.")
    try:
        payload = json.loads(raw)
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail="Request body must contain valid JSON.",
        ) from exc

    try:
        individual_events = split_meta_messages(payload)
    except InvalidMetaEvent as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Signed status events affect delivery evidence only, never approvals/learning.
    values = [payload] if "messages" in payload or "contacts" in payload or "statuses" in payload else [
        change.get("value", {}) for entry in payload.get("entry", [])
        for change in entry.get("changes", []) if change.get("field") == "messages"]
    statuses = []
    for value in values:
        metadata = value.get("metadata") or {}
        if not isinstance(metadata, dict):
            raise HTTPException(status_code=400, detail="Invalid business metadata.")
        expected_phone = os.environ.get("META_PHONE_NUMBER_ID", "").strip()
        if expected_phone and metadata.get("phone_number_id") and metadata["phone_number_id"] != expected_phone:
            raise HTTPException(status_code=400, detail="Unexpected business phone number.")
        statuses.extend(value.get("statuses") or [])
    if any(not isinstance(status, dict) for status in statuses):
        raise HTTPException(status_code=400, detail="Invalid delivery status.")
    # Preserve acknowledgment of legacy/unknown receipt notifications without
    # creating state. Only recognized evidence with validated identifiers mutates DB.
    statuses = [status for status in statuses if status.get("status") in RANK]
    if statuses:
        try:
            validate_receipts(statuses)
            ensure_database(TEAM_B_DB_PATH)
            apply_receipts(TEAM_B_DB_PATH, statuses)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid delivery status.") from exc
    # Receipts never create customer messages, profiles or memory records.
    if not individual_events:
        return {
            "ok": True,
            "processed_count": 0,
        }

    results = []

    for individual_event in individual_events:
        record = individual_event["messages"][0]
        is_document = record.get("type") == "document"
        try:
            normalizer_input = individual_event
            if is_document:
                _, name, mime, _ = document_metadata(record)
                normalizer_input = {**individual_event, "messages": [{**record,
                    "type": "text", "text": {"body": "[Document]"}}]}
            normalized_event = normalize_meta_event(
                normalizer_input,
                team_b_db_path=TEAM_B_DB_PATH,
                memory_db_path=MEMORY_DB_PATH,
            )
            if is_document:
                normalized_event.update(has_media=True, file_name=name, mime_type=mime,
                                        message_type="document", status="received")
        except (
            InvalidCustomerId,
            InvalidMetaEvent,
            LegacyChatIdConflict,
            ValueError,
        ) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        # Serialize processing to prevent duplicate work in this process.
        with _META_PROCESS_LOCK:
            try:
                ensure_database(TEAM_B_DB_PATH)

                message_id = normalized_event["whatsapp_message_id"]

                # Completed deliveries do not need to be classified again.
                cached_result = load_completed_meta_message(
                    TEAM_B_DB_PATH,
                    message_id,
                )

                if cached_result is not None:
                    results.append(cached_result)
                    continue

                stored = insert_message(
                    TEAM_B_DB_PATH,
                    normalized_event,
                    direction="inbound",
                )
                if is_document:
                    register_document(TEAM_B_DB_PATH, stored["id"], record)
                # No document contents, captions or filenames enter classification.
                classification = {} if is_document else classify_profile_text(
                    normalized_event["message"]
                )

                profile = apply_customer_profile_update(
                    TEAM_B_DB_PATH,
                    normalized_event["chat_id"],
                    classification,
                )

                record_inbound_activity(
                    TEAM_B_DB_PATH,
                    normalized_event,
                )

            except Exception as exc:
                raise HTTPException(
                    status_code=500,
                    detail="Normalized event could not be processed.",
                ) from exc

            result = {
                "event": normalized_event,
                "profile": {
                    "id": profile.get("id"),
                    "chat_id": profile.get("chat_id"),
                },
                "classification": classification,
            }

            try:
                save_completed_meta_message(
                    TEAM_B_DB_PATH,
                    normalized_event["whatsapp_message_id"],
                    result,
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=500,
                    detail="Completed event could not be recorded.",
                ) from exc

            results.append(result)

    # Preserve the Sprint 4 single-event response contract.
    first = results[0]

    return {
        "ok": True,
        "event": first["event"],
        "profile": first["profile"],
        "classification": first["classification"],
        "processed_count": len(results),
    }
