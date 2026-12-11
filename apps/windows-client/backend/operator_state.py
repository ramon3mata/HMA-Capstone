"""Operational receipt and note state, separate from AI memory and send approvals."""
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

RANK = {"sent": 1, "failed": 2, "delivered": 3, "read": 4}


def ensure_schema(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS meta_delivery_receipts (
        whatsapp_message_id TEXT PRIMARY KEY, recipient_id TEXT NOT NULL,
        delivery_status TEXT NOT NULL, event_timestamp INTEGER NOT NULL,
        error_code TEXT, received_at TEXT NOT NULL)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS meta_document_media (
        message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
        media_id TEXT NOT NULL, original_name TEXT NOT NULL, mime_type TEXT NOT NULL,
        sha256 TEXT NOT NULL, storage_name TEXT)""")


def validate_receipts(statuses):
    parsed = []
    for item in statuses:
        if not isinstance(item, dict):
            raise ValueError("meta_invalid_status")
        wid, recipient, status = item.get("id"), item.get("recipient_id"), item.get("status")
        stamp = str(item.get("timestamp", ""))
        if (not isinstance(wid, str) or not wid.startswith("wamid.") or len(wid) > 512
                or not isinstance(recipient, str) or not re.fullmatch(r"[1-9][0-9]{6,14}", recipient)
                or status not in RANK or not re.fullmatch(r"[0-9]{1,12}", stamp)):
            raise ValueError("meta_invalid_status")
        timestamp = int(stamp)
        if timestamp > int(datetime.now(timezone.utc).timestamp()) + 300:
            raise ValueError("meta_invalid_status_timestamp")
        errors = item.get("errors") or []
        code = str(errors[0].get("code", "")) if isinstance(errors, list) and errors and isinstance(errors[0], dict) else ""
        code = code if re.fullmatch(r"[0-9]{1,12}", code) else None
        parsed.append((wid, recipient, status, timestamp, code))
    return parsed


def apply_receipts(db_path, statuses):
    """Authenticated caller only. Never change workflow status, approvals or learning."""
    parsed = validate_receipts(statuses)
    changed = 0
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # Keep unmatched early receipts briefly to cover webhook/Graph response races.
        conn.execute("""DELETE FROM meta_delivery_receipts
            WHERE received_at < datetime('now', '-7 days') AND NOT EXISTS
            (SELECT 1 FROM messages m WHERE m.whatsapp_message_id=meta_delivery_receipts.whatsapp_message_id
             AND m.direction='outbound')""")
        for wid, recipient, status, timestamp, code in parsed:
            old = conn.execute("SELECT recipient_id, delivery_status FROM meta_delivery_receipts WHERE whatsapp_message_id=?", (wid,)).fetchone()
            if old and (old[0] != recipient or RANK[old[1]] >= RANK[status]):
                continue
            conn.execute("""INSERT INTO meta_delivery_receipts VALUES (?,?,?,?,?,datetime('now'))
                ON CONFLICT(whatsapp_message_id) DO UPDATE SET delivery_status=excluded.delivery_status,
                event_timestamp=excluded.event_timestamp, error_code=excluded.error_code,
                received_at=excluded.received_at""", (wid, recipient, status, timestamp, code if status == "failed" else None))
            changed += 1
        conn.execute("""DELETE FROM meta_delivery_receipts WHERE whatsapp_message_id IN
            (SELECT r.whatsapp_message_id FROM meta_delivery_receipts r WHERE NOT EXISTS
             (SELECT 1 FROM messages m WHERE m.whatsapp_message_id=r.whatsapp_message_id AND m.direction='outbound')
             ORDER BY received_at DESC LIMIT -1 OFFSET 10000)""")
    return changed


def delivery_for_message(connection, message):
    if message.get("direction") != "outbound":
        return {}
    try:
        row = connection.execute("""SELECT recipient_id, delivery_status, event_timestamp, error_code
            FROM meta_delivery_receipts WHERE whatsapp_message_id=?""", (message.get("whatsapp_message_id"),)).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return {}  # Read-only compatibility with an older database snapshot.
        raise
    if not row:
        return {}
    recipient, status, stamp, code = row
    if message.get("chat_id") not in (recipient, "+" + recipient, recipient + "@c.us", recipient + "@s.whatsapp.net"):
        return {}
    return {"delivery_status": status, "delivery_timestamp": stamp, "delivery_error_code": code}


def customer_notes(db_path, chat_id, note=None):
    if not isinstance(chat_id, str) or not chat_id.strip() or len(chat_id) > 128:
        raise ValueError("invalid_chat_id")
    if note is not None and (not isinstance(note, str) or len(note) > 4000 or "\x00" in note):
        raise ValueError("invalid_note")
    with closing(sqlite3.connect(db_path)) as conn, conn:
        contact = conn.execute("SELECT notes FROM contacts WHERE chat_id=?", (chat_id,)).fetchone()
        message = conn.execute("SELECT chat_name FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 1", (chat_id,)).fetchone()
        if not contact and not message:
            raise ValueError("customer_not_found")
        if note is not None:
            now = datetime.now(timezone.utc).isoformat()
            if contact:
                conn.execute("UPDATE contacts SET notes=?, updated_at=? WHERE chat_id=?", (note, now, chat_id))
            else:
                conn.execute("""INSERT INTO contacts (name,phone,chat_id,notes,source,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?)""", (message[0] or chat_id, chat_id.split('@')[0], chat_id, note, "operator", now, now))
            return {"chat_id": chat_id, "notes": note}
        return {"chat_id": chat_id, "notes": (contact[0] or "") if contact else ""}
