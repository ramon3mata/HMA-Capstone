"""Persistent request tracking for Meta outbound messages."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from meta_provider import MetaSendError


def _now():
    return datetime.now(timezone.utc).isoformat()


def reserve_request(db_path, request_id, chat_id, message):
    request_id = str(request_id or "").strip()

    if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", request_id):
        raise MetaSendError("meta_invalid_request_id")

    fingerprint = hashlib.sha256(
        json.dumps(
            [chat_id, message],
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()

    with closing(sqlite3.connect(db_path, timeout=10)) as conn:
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS meta_send_requests (
                    request_id TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL,
                    whatsapp_message_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)

            conn.execute("BEGIN IMMEDIATE")

            existing = conn.execute(
                """
                SELECT fingerprint, status, whatsapp_message_id
                FROM meta_send_requests
                WHERE request_id = ?
                """,
                (request_id,),
            ).fetchone()

            if existing:
                if existing[0] != fingerprint:
                    raise MetaSendError("meta_request_conflict")

                return {
                    "reserved": False,
                    "status": existing[1],
                    "whatsapp_message_id": existing[2],
                }

            timestamp = _now()

            conn.execute(
                """
                INSERT INTO meta_send_requests
                (request_id, fingerprint, status,
                 created_at, updated_at)
                VALUES (?, ?, 'processing', ?, ?)
                """,
                (request_id, fingerprint, timestamp, timestamp),
            )

    return {
        "reserved": True,
        "status": "processing",
    }


def finish_request(db_path, request_id, status,
                   whatsapp_message_id=None):

    if status not in ("accepted", "unknown", "failed"):
        raise ValueError("invalid_meta_request_status")

    with closing(sqlite3.connect(db_path, timeout=10)) as conn:
        with conn:
            result = conn.execute(
                """
                UPDATE meta_send_requests
                SET status = ?,
                    whatsapp_message_id = ?,
                    updated_at = ?
                WHERE request_id = ?
                  AND status = 'processing'
                """,
                (
                    status,
                    whatsapp_message_id,
                    _now(),
                    request_id,
                ),
            )

            if result.rowcount != 1:
                raise MetaSendError("meta_request_update_failed")
