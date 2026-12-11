from __future__ import annotations 

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from operator_state import ensure_schema, delivery_for_message

DEFAULT_SEED_MESSAGES = []

def _resolve_data_dir() -> Path:
    env_dir = os.environ.get("VALENTINA_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    # Windows packaged app default: per-user writable directory.
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return (Path(local_app_data) / "ValentinaReview").resolve()

    # Dev fallback in repository.
    return (Path(__file__).resolve().parents[1] / "data").resolve()

DATA_DIR = _resolve_data_dir()
TRAIN_FEEDBACK_PATH = DATA_DIR / "train" / "valentina_feedback_auto.jsonl"

class _ClosingConnection(sqlite3.Connection):
    """Commit/rollback like SQLite's context manager and release the file handle."""

    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path, factory=_ClosingConnection)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    return connection

def is_ignored_chat_id(value: str) -> bool:
    raw = str(value or "").strip().lower()
    return raw in {"status", "status@broadcast"} or raw.endswith("@broadcast")

def _make_last_activated_nullable(
    connection: sqlite3.Connection,
    table_name: str,
) -> None:
    columns = connection.execute(
        f"PRAGMA table_info({table_name})"
    ).fetchall()

    last_activated = next(
        (
            column
            for column in columns
            if column["name"] == "last_activated_at"
        ),
        None,
    )

    if not last_activated or not last_activated["notnull"]:
        return

    if table_name == "customer_profile_interests":
        connection.execute(
            """
            ALTER TABLE customer_profile_interests
            RENAME TO customer_profile_interests_old
            """
        )

        connection.execute(
            """
            CREATE TABLE customer_profile_interests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                interest_key TEXT NOT NULL,
                interest_label TEXT NOT NULL,
                category TEXT NOT NULL
                    CHECK (category IN ('Training', 'Research', 'Other')),
                interest_group_key TEXT,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'inactive')),
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                last_activated_at TEXT,
                last_deactivated_at TEXT,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (profile_id)
                    REFERENCES customer_profiles(id)
                    ON DELETE CASCADE,
                UNIQUE (profile_id, interest_key)
            )
            """
        )

        connection.execute(
            """
            INSERT INTO customer_profile_interests (
                id,
                profile_id,
                interest_key,
                interest_label,
                category,
                interest_group_key,
                status,
                first_seen_at,
                last_seen_at,
                last_activated_at,
                last_deactivated_at,
                updated_at
            )
            SELECT
                id,
                profile_id,
                interest_key,
                interest_label,
                category,
                interest_group_key,
                status,
                first_seen_at,
                last_seen_at,
                last_activated_at,
                last_deactivated_at,
                updated_at
            FROM customer_profile_interests_old
            """
        )

        connection.execute(
            "DROP TABLE customer_profile_interests_old"
        )

    elif table_name == "customer_profile_program_interests":
        connection.execute(
            """
            ALTER TABLE customer_profile_program_interests
            RENAME TO customer_profile_program_interests_old
            """
        )

        connection.execute(
            """
            CREATE TABLE customer_profile_program_interests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                program_key TEXT NOT NULL,
                program_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'inactive')),
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                last_activated_at TEXT,
                last_deactivated_at TEXT,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (profile_id)
                    REFERENCES customer_profiles(id)
                    ON DELETE CASCADE,
                UNIQUE (profile_id, program_key)
            )
            """
        )

        connection.execute(
            """
            INSERT INTO customer_profile_program_interests (
                id,
                profile_id,
                program_key,
                program_name,
                status,
                first_seen_at,
                last_seen_at,
                last_activated_at,
                last_deactivated_at,
                updated_at
            )
            SELECT
                id,
                profile_id,
                program_key,
                program_name,
                status,
                first_seen_at,
                last_seen_at,
                last_activated_at,
                last_deactivated_at,
                updated_at
            FROM customer_profile_program_interests_old
            """
        )

        connection.execute(
            "DROP TABLE customer_profile_program_interests_old"
        )

def ensure_database(db_path: Path, seed_messages=None) -> None:
    seed_messages = seed_messages or DEFAULT_SEED_MESSAGES
    with _connect(db_path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                chat_name TEXT NOT NULL,
                sender_name TEXT NOT NULL,
                message TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                direction TEXT NOT NULL DEFAULT 'inbound',
                whatsapp_message_id TEXT,
                has_media INTEGER NOT NULL DEFAULT 0,
                file_name TEXT,
                media_url TEXT,
                mime_type TEXT,
                message_type TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER,
                approved INTEGER NOT NULL DEFAULT 0,
                note TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS response_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                outbound_id INTEGER NOT NULL,
                inbound_id INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_chat_id_id
            ON messages (chat_id, id DESC)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_direction_status_chat_id
            ON messages (direction, status, chat_id)
            """
        )
        for column_sql in [
            "ALTER TABLE messages ADD COLUMN whatsapp_message_id TEXT",
            "ALTER TABLE messages ADD COLUMN has_media INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE messages ADD COLUMN file_name TEXT",
            "ALTER TABLE messages ADD COLUMN media_url TEXT",
            "ALTER TABLE messages ADD COLUMN mime_type TEXT",
            "ALTER TABLE messages ADD COLUMN message_type TEXT",
        ]:
            try:
                connection.execute(column_sql)
            except sqlite3.OperationalError:
                pass

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                phone TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                notes TEXT,
                source TEXT NOT NULL DEFAULT 'local',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_contacts_chat_id
            ON contacts (chat_id)
            """
        )
        ensure_schema(connection)
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS customer_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                categories TEXT NOT NULL DEFAULT '[]',
                interests TEXT NOT NULL DEFAULT '[]',
                do_not_contact INTEGER NOT NULL DEFAULT 0,
                do_not_contact_updated_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        for column_sql in [
            "ALTER TABLE customer_profiles ADD COLUMN categories TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE customer_profiles ADD COLUMN interests TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE customer_profiles ADD COLUMN do_not_contact INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE customer_profiles ADD COLUMN do_not_contact_updated_at TEXT",
        ]:
            try:
                connection.execute(column_sql)
            except sqlite3.OperationalError:
                pass

        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_customer_profiles_chat_id
            ON customer_profiles (chat_id)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS customer_profile_categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                category TEXT NOT NULL
                    CHECK (category IN ('Training', 'Research', 'Other')),
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                FOREIGN KEY (profile_id)
                    REFERENCES customer_profiles(id)
                    ON DELETE CASCADE,
                UNIQUE (profile_id, category)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS customer_profile_interests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                interest_key TEXT NOT NULL,
                interest_label TEXT NOT NULL,
                category TEXT NOT NULL
                    CHECK (category IN ('Training', 'Research', 'Other')),
                interest_group_key TEXT,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'inactive')),
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                last_activated_at TEXT,
                last_deactivated_at TEXT,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (profile_id)
                    REFERENCES customer_profiles(id)
                    ON DELETE CASCADE,
                UNIQUE (profile_id, interest_key)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS customer_profile_program_interests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                program_key TEXT NOT NULL,
                program_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'inactive')),
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                last_activated_at TEXT,
                last_deactivated_at TEXT,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (profile_id)
                    REFERENCES customer_profiles(id)
                    ON DELETE CASCADE,
                UNIQUE (profile_id, program_key)
            )
            """
        )

        _make_last_activated_nullable(
            connection,
            "customer_profile_interests",
        )

        _make_last_activated_nullable(
            connection,
            "customer_profile_program_interests",
        )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_customer_profiles_do_not_contact
            ON customer_profiles (do_not_contact)
            """
        )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_profile_categories_category
            ON customer_profile_categories (category, profile_id)
            """
        )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_profile_interests_category_status
            ON customer_profile_interests (category, status, profile_id)
            """
        )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_profile_interests_key_status
            ON customer_profile_interests (interest_key, status)
            """
        )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_profile_programs_key_status
            ON customer_profile_program_interests (program_key, status)
            """
        )

        # Team B proactive-outreach lifecycle state, kept separate from the
        # profile itself. A profile with no row here is treated as ELIGIBLE
        # with zero attempts. Operator rejection is its own flag and never
        # changes customer_profiles.do_not_contact.
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS customer_outreach_state (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL UNIQUE,
                outreach_status TEXT NOT NULL DEFAULT 'ELIGIBLE'
                    CHECK (outreach_status IN (
                        'ELIGIBLE',
                        'PENDING_APPROVAL',
                        'CONTACTED',
                        'IN_COOLDOWN',
                        'ENGAGED',
                        'OPTED_OUT'
                    )),
                outreach_attempt_count INTEGER NOT NULL DEFAULT 0
                    CHECK (outreach_attempt_count >= 0),
                last_outreach_sent_at TEXT,
                last_outreach_topic TEXT,
                manual_review INTEGER NOT NULL DEFAULT 0,
                flagged_for_deletion INTEGER NOT NULL DEFAULT 0,
                operator_rejected INTEGER NOT NULL DEFAULT 0,
                operator_rejected_at TEXT,
                operator_rejection_note TEXT,
                last_inbound_at TEXT,
                operator_approved_at TEXT,
                outreach_locked_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (profile_id)
                    REFERENCES customer_profiles(id)
                    ON DELETE CASCADE
            )
            """
        )

        # Meta timestamp of the customer's latest inbound
        # message, since the Meta webhook doesn't store messages.
        try:
            connection.execute(
                "ALTER TABLE customer_outreach_state ADD COLUMN last_inbound_at TEXT"
            )
        except sqlite3.OperationalError:
            pass

        # When an operator approved the customer for the next outreach message.
        try:
            connection.execute(
                "ALTER TABLE customer_outreach_state ADD COLUMN operator_approved_at TEXT"
            )
        except sqlite3.OperationalError:
            pass

        # Last approval time, kept after the approval is used or revoked so
        # sends stay checked until the customer writes again.
        try:
            connection.execute(
                "ALTER TABLE customer_outreach_state ADD COLUMN outreach_locked_at TEXT"
            )
        except sqlite3.OperationalError:
            pass

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_customer_outreach_state_status
            ON customer_outreach_state (outreach_status)
            """
        )
        legacy_category_map = {
            "training": "Training",
            "research": "Research",
            "other": "Other",
        }

        migration_time = datetime.now(timezone.utc).isoformat()

        legacy_profiles = connection.execute(
            """
            SELECT id, categories
            FROM customer_profiles
            """
        ).fetchall()

        for profile_row in legacy_profiles:
            try:
                legacy_categories = json.loads(
                    profile_row["categories"] or "[]"
                )
            except (TypeError, json.JSONDecodeError):
                continue

            if not isinstance(legacy_categories, list):
                continue

            for legacy_category in legacy_categories:
                normalized_category = legacy_category_map.get(
                    str(legacy_category).strip().lower()
                )

                if not normalized_category:
                    continue

                connection.execute(
                    """
                    INSERT OR IGNORE INTO customer_profile_categories (
                        profile_id,
                        category,
                        first_seen_at,
                        last_seen_at
                    )
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        profile_row["id"],
                        normalized_category,
                        migration_time,
                        migration_time,
                    ),
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_whatsapp_message_id
            ON messages (whatsapp_message_id)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_response_links_outbound
            ON response_links (outbound_id)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_response_links_inbound
            ON response_links (inbound_id)
            """
        )
        existing = connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        if existing == 0:
            for item in seed_messages:
                insert_message(db_path, item, direction=item.get("direction", "inbound"), connection=connection)


def insert_message(db_path: Path, item: dict, direction: str = "inbound", connection=None) -> dict:
    chat_id = str(item.get("chat_id") or item.get("thread") or "general").strip()
    if is_ignored_chat_id(chat_id):
        return {"ignored": True, "reason": "ignored_chat", "chat_id": chat_id}

    own_connection = connection is None
    if own_connection:
        connection = _connect(db_path)
    try:
        whatsapp_message_id = (
            item.get("whatsapp_message_id")
            or item.get("message_id")
            or item.get("bridge_message_id")
            or None
        )
        payload = {
            "chat_id": chat_id,
            "chat_name": item.get("chat_name") or item.get("thread") or "General",
            "sender_name": item.get("sender_name") or item.get("sender") or "Usuario",
            "message": item.get("message") or item.get("text") or item.get("body") or "",
            "timestamp": item.get("timestamp") or datetime.now(timezone.utc).isoformat(),
            "status": item.get("status") or ("sent" if direction == "outbound" else "pending"),
            "direction": direction,
            "whatsapp_message_id": whatsapp_message_id,
            "has_media": 1 if item.get("has_media") else 0,
            "file_name": item.get("file_name") or item.get("filename") or item.get("attachment_name"),
            "media_url": item.get("media_url"),
            "mime_type": item.get("mime_type"),
            "message_type": item.get("message_type"),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

        # A message sent by the app is inserted locally before WhatsApp confirms it.
        # When message_create arrives, attach its real WhatsApp ID to that local row
        # instead of creating a duplicate outbound message.
        if whatsapp_message_id and direction == "outbound":
            candidates = connection.execute(
                """
                SELECT id, message, has_media, file_name
                FROM messages
                WHERE chat_id = ?
                  AND direction = 'outbound'
                  AND COALESCE(TRIM(whatsapp_message_id), '') = ''
                ORDER BY id DESC
                LIMIT 20
                """,
                (payload["chat_id"],),
            ).fetchall()

            def _norm_text(value):
                return " ".join(str(value or "").strip().lower().split())

            payload_text = _norm_text(payload["message"])
            payload_file = Path(str(payload["file_name"] or "")).name.lower()
            matched = None

            for candidate in candidates:
                candidate_media = bool(candidate["has_media"])
                candidate_text = _norm_text(candidate["message"])
                candidate_file = Path(str(candidate["file_name"] or "")).name.lower()

                if payload["has_media"] and candidate_media:
                    if payload_file and candidate_file and payload_file == candidate_file:
                        matched = candidate
                        break
                    if payload_file and payload_file in candidate_text:
                        matched = candidate
                        break
                    if candidate_file and candidate_file in payload_text:
                        matched = candidate
                        break
                elif not payload["has_media"] and not candidate_media:
                    if payload_text and payload_text == candidate_text:
                        matched = candidate
                        break

            if matched:
                matched_id = int(matched["id"])
                connection.execute(
                    """
                    UPDATE messages
                    SET chat_name = COALESCE(NULLIF(?, ''), chat_name),
                        sender_name = COALESCE(NULLIF(?, ''), sender_name),
                        timestamp = COALESCE(NULLIF(?, ''), timestamp),
                        status = 'sent',
                        whatsapp_message_id = ?,
                        has_media = MAX(has_media, ?),
                        file_name = COALESCE(NULLIF(?, ''), file_name),
                        media_url = COALESCE(NULLIF(?, ''), media_url),
                        mime_type = COALESCE(NULLIF(?, ''), mime_type),
                        message_type = COALESCE(NULLIF(?, ''), message_type)
                    WHERE id = ?
                    """,
                    (
                        payload["chat_name"], payload["sender_name"], payload["timestamp"],
                        whatsapp_message_id, payload["has_media"], payload["file_name"] or "",
                        payload["media_url"] or "", payload["mime_type"] or "",
                        payload["message_type"] or "", matched_id,
                    ),
                )
                connection.commit()
                row = connection.execute(
                    """
                    SELECT id, chat_id, chat_name, sender_name, message, timestamp, status, direction,
                           whatsapp_message_id, has_media, file_name, media_url, mime_type, message_type
                    FROM messages WHERE id = ?
                    """,
                    (matched_id,),
                ).fetchone()
                return dict(row)

        if whatsapp_message_id:
            existing = connection.execute(
                "SELECT id FROM messages WHERE whatsapp_message_id = ? ORDER BY id ASC LIMIT 1",
                (whatsapp_message_id,),
            ).fetchone()
            if existing:
                existing_id = int(existing["id"])
                connection.execute(
                    """
                    UPDATE messages
                    SET chat_id = ?,
                        chat_name = COALESCE(NULLIF(?, ''), chat_name),
                        sender_name = COALESCE(NULLIF(?, ''), sender_name),
                        message = COALESCE(NULLIF(?, ''), message),
                        timestamp = COALESCE(NULLIF(?, ''), timestamp),
                        status = COALESCE(NULLIF(?, ''), status),
                        direction = COALESCE(NULLIF(?, ''), direction),
                        has_media = MAX(has_media, ?),
                        file_name = COALESCE(NULLIF(?, ''), file_name),
                        media_url = COALESCE(NULLIF(?, ''), media_url),
                        mime_type = COALESCE(NULLIF(?, ''), mime_type),
                        message_type = COALESCE(NULLIF(?, ''), message_type)
                    WHERE id = ?
                    """,
                    (
                        payload["chat_id"], payload["chat_name"], payload["sender_name"],
                        payload["message"], payload["timestamp"], payload["status"],
                        payload["direction"], payload["has_media"], payload["file_name"] or "",
                        payload["media_url"] or "", payload["mime_type"] or "",
                        payload["message_type"] or "", existing_id,
                    ),
                )
                connection.commit()
                row = connection.execute(
                    """
                    SELECT id, chat_id, chat_name, sender_name, message, timestamp, status, direction,
                           whatsapp_message_id, has_media, file_name, media_url, mime_type, message_type
                    FROM messages WHERE id = ?
                    """,
                    (existing_id,),
                ).fetchone()
                return dict(row)

        connection.execute(
            """
            INSERT INTO messages (
                chat_id, chat_name, sender_name, message, timestamp, status, direction,
                whatsapp_message_id, has_media, file_name, media_url, mime_type, message_type, created_at
            )
            VALUES (
                :chat_id, :chat_name, :sender_name, :message, :timestamp, :status, :direction,
                :whatsapp_message_id, :has_media, :file_name, :media_url, :mime_type, :message_type, :created_at
            )
            """,
            payload,
        )
        connection.commit()
        payload["id"] = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        return payload
    finally:
        if own_connection:
            connection.close()

def fetch_messages(db_path: Path) -> list[dict]:
    with _connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT id, chat_id, chat_name, sender_name, message, timestamp, status, direction,
                   whatsapp_message_id, has_media, file_name, media_url, mime_type, message_type
            FROM messages
            WHERE LOWER(COALESCE(chat_id, '')) NOT IN ('status', 'status@broadcast')
              AND LOWER(COALESCE(chat_id, '')) NOT LIKE '%@broadcast'
              AND LOWER(COALESCE(chat_name, '')) <> 'status'
            ORDER BY id DESC
            """
        ).fetchall()
        messages = []
        for row in rows:
            item = dict(row)
            item.update(delivery_for_message(connection, item))
            ts = str(item.get("timestamp") or "")
            if ts.isdigit():
                item["timestamp"] = datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat()
            messages.append(item)
        return messages


def save_feedback(db_path: Path, payload: dict) -> None:
    approved = 1 if payload.get("approved") else 0
    question = str(payload.get("question") or "").strip()
    answer = str(payload.get("answer") or "").strip()

    # Persist training sample first so we do not commit DB feedback when JSONL write fails.
    if approved and question and answer:
        TRAIN_FEEDBACK_PATH.parent.mkdir(parents=True, exist_ok=True)
        sample = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source": "auto_feedback",
            "chat_id": payload.get("chat_id"),
            "messages": [
                {
                    "role": "system",
                    "content": "Eres Valentina de HMA. Responde con tono profesional, claro y comercial.",
                },
                {"role": "user", "content": question},
                {"role": "assistant", "content": answer},
            ],
        }
        line = json.dumps(sample, ensure_ascii=False) + "\n"
        with TRAIN_FEEDBACK_PATH.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())

    with _connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO feedback (message_id, approved, note, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                payload.get("message_id"),
                approved,
                payload.get("note"),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        connection.commit()


def update_message_delivery(db_path: Path, message_id: int, *, whatsapp_message_id: str | None = None, status: str = "sent") -> None:
    if not message_id:
        return
    with _connect(db_path) as connection:
        wid = str(whatsapp_message_id or "").strip()
        if wid:
            duplicate = connection.execute(
                "SELECT id FROM messages WHERE whatsapp_message_id = ? AND id <> ? ORDER BY id ASC LIMIT 1",
                (wid, int(message_id)),
            ).fetchone()
            if duplicate:
                duplicate_id = int(duplicate["id"])
                connection.execute(
                    """
                    UPDATE messages
                    SET has_media = MAX(has_media, COALESCE((SELECT has_media FROM messages WHERE id = ?), 0)),
                        file_name = COALESCE(file_name, (SELECT file_name FROM messages WHERE id = ?)),
                        media_url = COALESCE(media_url, (SELECT media_url FROM messages WHERE id = ?)),
                        mime_type = COALESCE(mime_type, (SELECT mime_type FROM messages WHERE id = ?)),
                        message_type = COALESCE(message_type, (SELECT message_type FROM messages WHERE id = ?))
                    WHERE id = ?
                    """,
                    (duplicate_id, duplicate_id, duplicate_id, duplicate_id, duplicate_id, int(message_id)),
                )
                connection.execute("DELETE FROM messages WHERE id = ?", (duplicate_id,))

        connection.execute(
            """
            UPDATE messages
            SET status = ?, whatsapp_message_id = COALESCE(NULLIF(?, ''), whatsapp_message_id)
            WHERE id = ?
            """,
            (status, wid, int(message_id)),
        )
        connection.commit()


def mark_message_deleted(db_path: Path, whatsapp_message_id: str) -> int:
    wid = str(whatsapp_message_id or "").strip()
    if not wid:
        return 0
    with _connect(db_path) as connection:
        cur = connection.execute(
            """
            UPDATE messages
            SET message = 'Este mensaje fue eliminado',
                status = 'deleted',
                has_media = 0,
                file_name = NULL,
                media_url = NULL
            WHERE whatsapp_message_id = ?
            """,
            (wid,),
        )
        connection.commit()
        return int(cur.rowcount or 0)

def list_contacts(db_path: Path) -> list[dict]:
    with _connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT id, name, phone, chat_id, notes, source, created_at, updated_at
            FROM contacts
            ORDER BY updated_at DESC, name COLLATE NOCASE ASC
            """
        ).fetchall()
        return [dict(row) for row in rows]


def upsert_contact(db_path: Path, payload: dict) -> dict:
    name = str(payload.get("name") or payload.get("chat_name") or "").strip()
    phone = str(payload.get("phone") or payload.get("number") or "").strip()
    chat_id = str(payload.get("chat_id") or payload.get("id") or "").strip()
    notes = str(payload.get("notes") or "").strip()
    source = str(payload.get("source") or "local").strip() or "local"

    if not chat_id:
        digits = "".join(ch for ch in phone if ch.isdigit())
        if digits:
            chat_id = f"{digits}@c.us"

    if not name:
        name = phone or chat_id or "Contacto"

    if not phone and chat_id:
        phone = chat_id.split("@", 1)[0]

    if not chat_id:
        raise ValueError("chat_id_or_phone_required")

    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO contacts (name, phone, chat_id, notes, source, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                name=excluded.name,
                phone=excluded.phone,
                notes=CASE WHEN ? = 1 THEN excluded.notes ELSE contacts.notes END,
                source=excluded.source,
                updated_at=excluded.updated_at
            """,
            (name, phone, chat_id, notes, source, now, now, int("notes" in payload)),
        )
        connection.commit()
        row = connection.execute(
            """
            SELECT id, name, phone, chat_id, notes, source, created_at, updated_at
            FROM contacts
            WHERE chat_id = ?
            """,
            (chat_id,),
        ).fetchone()
        return dict(row)

def ensure_customer_profile(
    db_path: Path,
    chat_id: str,
    categories: list[str] | None = None,
    interests: list[str] | None = None,
) -> dict:
    chat_id = str(chat_id or "").strip()

    if not chat_id:
        raise ValueError("chat_id_required")

    new_categories = [
        str(item).strip()
        for item in (categories or [])
        if str(item).strip()
    ]
    new_interests = [
        str(item).strip()
        for item in (interests or [])
        if str(item).strip()
    ]

    now = datetime.now(timezone.utc).isoformat()

    with _connect(db_path) as connection:
        existing = connection.execute(
            """
            SELECT categories, interests
            FROM customer_profiles
            WHERE chat_id = ?
            """,
            (chat_id,),
        ).fetchone()

        existing_categories = json.loads(existing["categories"] or "[]") if existing else []
        existing_interests = json.loads(existing["interests"] or "[]") if existing else []

        merged_categories = list(dict.fromkeys(existing_categories + new_categories))
        merged_interests = list(dict.fromkeys(existing_interests + new_interests))

        connection.execute(
            """
            INSERT INTO customer_profiles (
                chat_id, categories, interests, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                categories = excluded.categories,
                interests = excluded.interests,
                updated_at = excluded.updated_at
            """,
            (
                chat_id,
                json.dumps(merged_categories, ensure_ascii=False),
                json.dumps(merged_interests, ensure_ascii=False),
                now,
                now,
            ),
        )
        connection.commit()

        row = connection.execute(
            """
            SELECT id, chat_id, categories, interests, created_at, updated_at
            FROM customer_profiles
            WHERE chat_id = ?
            """,
            (chat_id,),
        ).fetchone()

        result = dict(row)
        result["categories"] = json.loads(result["categories"] or "[]")
        result["interests"] = json.loads(result["interests"] or "[]")

        return result

def _normalize_profile_category(value: str) -> str | None:
    normalized = str(value or "").strip().lower()

    category_map = {
        "training": "Training",
        "research": "Research",
        "other": "Other",
    }

    return category_map.get(normalized)

def apply_customer_profile_update(
    db_path: Path,
    chat_id: str,
    update: dict,
) -> dict:
    chat_id = str(chat_id or "").strip()

    if not chat_id:
        raise ValueError("chat_id_required")

    if not isinstance(update, dict):
        raise ValueError("profile_update_required")

    now = datetime.now(timezone.utc).isoformat()

    categories = []

    for value in update.get("categories") or []:
        category = _normalize_profile_category(value)

        if category and category not in categories:
            categories.append(category)

    do_not_contact = update.get("do_not_contact")

    with _connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO customer_profiles (
                chat_id,
                categories,
                interests,
                created_at,
                updated_at
            )
            VALUES (?, '[]', '[]', ?, ?)
            ON CONFLICT(chat_id) DO NOTHING
            """,
            (chat_id, now, now),
        )

        profile_row = connection.execute(
            """
            SELECT id
            FROM customer_profiles
            WHERE chat_id = ?
            """,
            (chat_id,),
        ).fetchone()

        profile_id = int(profile_row["id"])

        activate_interests = update.get("activate_interests") or []

        if not isinstance(activate_interests, list):
            activate_interests = []
        
        deactivate_interests = update.get("deactivate_interests") or []

        if not isinstance(deactivate_interests, list):
            deactivate_interests = []

        activate_programs = update.get("activate_programs") or []

        if not isinstance(activate_programs, list):
            activate_programs = []

        deactivate_programs = update.get("deactivate_programs") or []

        if not isinstance(deactivate_programs, list):
            deactivate_programs = []

        for category in categories:
            connection.execute(
                """
                INSERT INTO customer_profile_categories (
                    profile_id,
                    category,
                    first_seen_at,
                    last_seen_at
                )
                VALUES (?, ?, ?, ?)
                ON CONFLICT(profile_id, category) DO UPDATE SET
                    last_seen_at = excluded.last_seen_at
                """,
                (profile_id, category, now, now),
            )

        for interest in activate_interests:
            if not isinstance(interest, dict):
                continue

            interest_key = str(interest.get("key") or "").strip()
            interest_label = str(interest.get("label") or "").strip()
            category = _normalize_profile_category(
                interest.get("category")
            )
            group_key = str(interest.get("group") or "").strip() or None

            if not interest_key or not interest_label or not category:
                continue

            connection.execute(
                """
                INSERT INTO customer_profile_interests (
                    profile_id,
                    interest_key,
                    interest_label,
                    category,
                    interest_group_key,
                    status,
                    first_seen_at,
                    last_seen_at,
                    last_activated_at,
                    last_deactivated_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, NULL, ?)
                ON CONFLICT(profile_id, interest_key) DO UPDATE SET
                    interest_label = excluded.interest_label,
                    category = excluded.category,
                    interest_group_key = excluded.interest_group_key,
                    status = 'active',
                    last_seen_at = excluded.last_seen_at,
                    last_activated_at = excluded.last_activated_at,
                    updated_at = excluded.updated_at
                """,
                (
                    profile_id,
                    interest_key,
                    interest_label,
                    category,
                    group_key,
                    now,
                    now,
                    now,
                    now,
                ),
            )

        for interest in deactivate_interests:
            if not isinstance(interest, dict):
                continue

            interest_key = str(interest.get("key") or "").strip()
            interest_label = str(interest.get("label") or "").strip()
            category = _normalize_profile_category(
                interest.get("category")
            )
            group_key = str(interest.get("group") or "").strip() or None

            if not interest_key or not interest_label or not category:
                continue

            connection.execute(
                """
                INSERT INTO customer_profile_interests (
                    profile_id,
                    interest_key,
                    interest_label,
                    category,
                    interest_group_key,
                    status,
                    first_seen_at,
                    last_seen_at,
                    last_activated_at,
                    last_deactivated_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'inactive', ?, ?, NULL, ?, ?)
                ON CONFLICT(profile_id, interest_key) DO UPDATE SET
                    interest_label = excluded.interest_label,
                    category = excluded.category,
                    interest_group_key = excluded.interest_group_key,
                    status = 'inactive',
                    last_seen_at = excluded.last_seen_at,
                    last_deactivated_at = excluded.last_deactivated_at,
                    updated_at = excluded.updated_at
                """,
                (
                    profile_id,
                    interest_key,
                    interest_label,
                    category,
                    group_key,
                    now,
                    now,
                    now,
                    now,
                ),
            )

        for program in activate_programs:
            if not isinstance(program, dict):
                continue

            program_key = str(program.get("key") or "").strip()
            program_name = str(
                program.get("name") or program.get("label") or ""
            ).strip()

            if not program_key or not program_name:
                continue

            connection.execute(
                """
                INSERT INTO customer_profile_program_interests (
                    profile_id,
                    program_key,
                    program_name,
                    status,
                    first_seen_at,
                    last_seen_at,
                    last_activated_at,
                    last_deactivated_at,
                    updated_at
                )
                VALUES (?, ?, ?, 'active', ?, ?, ?, NULL, ?)
                ON CONFLICT(profile_id, program_key) DO UPDATE SET
                    program_name = excluded.program_name,
                    status = 'active',
                    last_seen_at = excluded.last_seen_at,
                    last_activated_at = excluded.last_activated_at,
                    updated_at = excluded.updated_at
                """,
                (
                    profile_id,
                    program_key,
                    program_name,
                    now,
                    now,
                    now,
                    now,
                ),
            )

        for program in deactivate_programs:
            if not isinstance(program, dict):
                continue

            program_key = str(program.get("key") or "").strip()
            program_name = str(
                program.get("name") or program.get("label") or ""
            ).strip()

            if not program_key or not program_name:
                continue

            connection.execute(
                """
                INSERT INTO customer_profile_program_interests (
                    profile_id,
                    program_key,
                    program_name,
                    status,
                    first_seen_at,
                    last_seen_at,
                    last_activated_at,
                    last_deactivated_at,
                    updated_at
                )
                VALUES (?, ?, ?, 'inactive', ?, ?, NULL, ?, ?)
                ON CONFLICT(profile_id, program_key) DO UPDATE SET
                    program_name = excluded.program_name,
                    status = 'inactive',
                    last_seen_at = excluded.last_seen_at,
                    last_deactivated_at = excluded.last_deactivated_at,
                    updated_at = excluded.updated_at
                """,
                (
                    profile_id,
                    program_key,
                    program_name,
                    now,
                    now,
                    now,
                    now,
                ),
            )

        if do_not_contact is True:
            connection.execute(
                """
                UPDATE customer_profiles
                SET do_not_contact = 1,
                    do_not_contact_updated_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, now, profile_id),
            )
        else:
            connection.execute(
                """
                UPDATE customer_profiles
                SET updated_at = ?
                WHERE id = ?
                """,
                (now, profile_id),
            )

        connection.commit()

        row = connection.execute(
            """
            SELECT
                id,
                chat_id,
                do_not_contact,
                do_not_contact_updated_at,
                created_at,
                updated_at
            FROM customer_profiles
            WHERE id = ?
            """,
            (profile_id,),
        ).fetchone()

        result = dict(row)
        result["do_not_contact"] = bool(result["do_not_contact"])

        return result

def confirm_outbound_response(
    db_path: Path,
    chat_id: str,
    whatsapp_message_id: str,
    inbound_ids: list[int],
) -> dict:
    """Confirm which inbound messages were answered by an already-sent WhatsApp message."""
    chat_id = str(chat_id or "").strip()
    whatsapp_message_id = str(whatsapp_message_id or "").strip()
    ids = [int(i) for i in inbound_ids if str(i).isdigit()]

    if not chat_id:
        raise ValueError("missing_chat_id")
    if not whatsapp_message_id:
        raise ValueError("missing_whatsapp_message_id")

    with _connect(db_path) as connection:
        connection.execute("BEGIN IMMEDIATE")

        outbound = connection.execute(
            """
            SELECT id
            FROM messages
            WHERE chat_id = ?
              AND direction = 'outbound'
              AND whatsapp_message_id = ?
            ORDER BY id ASC
            LIMIT 1
            """,
            (chat_id, whatsapp_message_id),
        ).fetchone()

        if outbound is None:
            raise ValueError("outbound_message_not_found")

        outbound_id = int(outbound["id"])

        if not ids:
            return {
                "outbound_id": outbound_id,
                "resolved": 0,
                "linked": 0,
            }

        placeholders = ",".join(["?"] * len(ids))

        valid_rows = connection.execute(
            f"""
            SELECT id
            FROM messages
            WHERE chat_id = ?
              AND direction = 'inbound'
              AND id IN ({placeholders})
            """,
            [chat_id, *ids],
        ).fetchall()

        valid_ids = [int(row["id"]) for row in valid_rows]

        if not valid_ids:
            return {
                "outbound_id": outbound_id,
                "resolved": 0,
                "linked": 0,
            }

        valid_placeholders = ",".join(["?"] * len(valid_ids))

        resolved_cursor = connection.execute(
            f"""
            UPDATE messages
            SET status = 'sent'
            WHERE chat_id = ?
              AND direction = 'inbound'
              AND status = 'pending'
              AND id IN ({valid_placeholders})
            """,
            [chat_id, *valid_ids],
        )

        linked = 0
        now = datetime.now(timezone.utc).isoformat()

        for inbound_id in valid_ids:
            existing = connection.execute(
                """
                SELECT 1
                FROM response_links
                WHERE outbound_id = ?
                  AND inbound_id = ?
                LIMIT 1
                """,
                (outbound_id, inbound_id),
            ).fetchone()

            if existing is not None:
                continue

            connection.execute(
                """
                INSERT INTO response_links (outbound_id, inbound_id, created_at)
                VALUES (?, ?, ?)
                """,
                (outbound_id, inbound_id, now),
            )
            linked += 1

        connection.commit()

        return {
            "outbound_id": outbound_id,
            "resolved": resolved_cursor.rowcount,
            "linked": linked,
        }


def resolve_pending_inbound_for_chat(db_path: Path, chat_id: str) -> int:
    if not chat_id:
        return 0
    raw = str(chat_id).strip()
    handle = raw.split("@", 1)[0].lstrip("+")
    candidate_cus = f"{handle}@c.us" if handle else raw
    candidate_lid = f"{handle}@lid" if handle else raw

    with _connect(db_path) as connection:
        cur = connection.execute(
            """
            UPDATE messages
            SET status = 'sent'
            WHERE direction = 'inbound'
              AND status = 'pending'
              AND (
                  chat_id = ?
                  OR chat_id = ?
                  OR chat_id = ?
                  OR (
                      CASE
                          WHEN instr(chat_id, '@') > 0 THEN substr(chat_id, 1, instr(chat_id, '@') - 1)
                          ELSE chat_id
                      END
                  ) = ?
              )
            """,
            (raw, candidate_cus, candidate_lid, handle),
        )
        connection.commit()
        return cur.rowcount


def resolve_pending_inbound_by_ids(db_path: Path, chat_id: str, inbound_ids: list[int]) -> int:
    if not chat_id or not inbound_ids:
        return 0

    ids = [int(i) for i in inbound_ids if str(i).isdigit()]
    if not ids:
        return 0

    placeholders = ",".join(["?"] * len(ids))
    with _connect(db_path) as connection:
        cur = connection.execute(
            f"""
            UPDATE messages
            SET status = 'sent'
            WHERE direction = 'inbound'
              AND status = 'pending'
              AND chat_id = ?
              AND id IN ({placeholders})
            """,
            [chat_id, *ids],
        )
        connection.commit()
        return cur.rowcount


def link_outbound_to_inbound(db_path: Path, outbound_id: int, inbound_ids: list[int]) -> int:
    if not outbound_id or not inbound_ids:
        return 0

    rows = []
    now = datetime.now(timezone.utc).isoformat()
    for inbound_id in inbound_ids:
        if not str(inbound_id).isdigit():
            continue
        rows.append((int(outbound_id), int(inbound_id), now))

    if not rows:
        return 0

    with _connect(db_path) as connection:
        connection.executemany(
            """
            INSERT INTO response_links (outbound_id, inbound_id, created_at)
            VALUES (?, ?, ?)
            """,
            rows,
        )
        connection.commit()
        return len(rows)
