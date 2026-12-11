#!/usr/bin/env python3
from __future__ import annotations

import sqlite3
from pathlib import Path
from datetime import datetime, timezone


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = PROJECT_ROOT / "data" / "processed" / "feedback.sqlite"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def main() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    try:
        c = conn.cursor()

        c.execute(
            """
            CREATE TABLE IF NOT EXISTS approved_replies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                chat_id TEXT,
                message_id TEXT,

                incoming_message TEXT NOT NULL,
                ai_draft TEXT,
                human_final TEXT NOT NULL,

                topic TEXT,
                label TEXT,
                keywords_json TEXT,
                response_weight REAL DEFAULT 3,

                approved INTEGER DEFAULT 1,
                source TEXT DEFAULT 'windows_app',

                created_at_utc TEXT NOT NULL
            )
            """
        )

        c.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_approved_replies_chat_id
            ON approved_replies(chat_id)
            """
        )

        c.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_approved_replies_label
            ON approved_replies(label)
            """
        )

        c.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_approved_replies_created_at
            ON approved_replies(created_at_utc)
            """
        )

        conn.commit()

        c.execute("SELECT COUNT(*) FROM approved_replies")
        total = c.fetchone()[0]

        print("Feedback DB initialized")
        print(f"DB: {DB_PATH}")
        print(f"approved_replies rows: {total}")

    finally:
        conn.close()


if __name__ == "__main__":
    main()