"""Conservative server-side policy for Meta text replies."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from meta_provider import MetaSendError, normalize_recipient


def validate_meta_reply(db_path, chat_id, now=None):
    recipient = normalize_recipient(chat_id)
    now = now or datetime.now(timezone.utc)

    aliases = (
        recipient,
        "+" + recipient,
        recipient + "@c.us",
        recipient + "@s.whatsapp.net",
    )

    with closing(sqlite3.connect(
        Path(db_path).resolve().as_uri() + "?mode=ro",
        uri=True,
    )) as conn:

        profiles = conn.execute(
            """
            SELECT p.chat_id, p.do_not_contact, s.outreach_status
            FROM customer_profiles p
            LEFT JOIN customer_outreach_state s
                ON s.profile_id = p.id
            WHERE p.chat_id IN (?, ?, ?, ?)
            """,
            aliases,
        ).fetchall()

        if any(
            opted_out or status == "OPTED_OUT"
            for _, opted_out, status in profiles
        ):
            raise MetaSendError("meta_customer_opted_out")

        if not profiles:
            raise MetaSendError("meta_customer_unknown")

        if len(profiles) != 1 or profiles[0][0] != chat_id:
            raise MetaSendError("meta_customer_identity_conflict")

        rows = conn.execute(
            """
            SELECT timestamp
            FROM messages
            WHERE chat_id = ?
              AND direction = 'inbound'
              AND whatsapp_message_id LIKE 'wamid.%'
            """,
            (chat_id,),
        ).fetchall()

    valid_times = []

    for (timestamp,) in rows:
        try:
            parsed = datetime.fromisoformat(
                str(timestamp).replace("Z", "+00:00")
            )

            if parsed.tzinfo is not None and parsed <= now:
                valid_times.append(parsed)

        except (ValueError, TypeError):
            continue

    if not valid_times:
        raise MetaSendError("meta_no_inbound_history")

    if now - max(valid_times) >= timedelta(hours=24):
        raise MetaSendError("meta_template_required")

    return True
