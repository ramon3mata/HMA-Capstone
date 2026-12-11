"""Team B normalization helpers for Meta WhatsApp events.

Sprint 4 responsibilities:
- Validate Meta WhatsApp customer identifiers.
- Resolve Meta wa_id values to the shared chat_id used by Team A and Team B.
- Preserve existing legacy phone-based chat IDs when possible.

This module does not receive HTTP webhooks and does not depend on the
legacy FastAPI/Baileys incoming-message path.
"""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path


class InvalidCustomerId(ValueError):
    """Raised when a Meta customer identifier is missing or invalid."""


class LegacyChatIdConflict(ValueError):
    """Raised when multiple legacy IDs exist for the same Meta customer."""


_WA_ID_PATTERN = re.compile(r"^[0-9]+$")


def normalize_customer_id(value: object) -> str:
    """Validate and normalize a Meta WhatsApp wa_id.

    Meta wa_id values are treated as digit-only customer identifiers.

    Example:
        "15550100001" -> "15550100001"
    """

    if not isinstance(value, str):
        raise InvalidCustomerId("customer_id must be a string.")

    customer_id = value.strip()

    if not customer_id or not _WA_ID_PATTERN.fullmatch(customer_id):
        raise InvalidCustomerId(
            "customer_id must contain only phone-number digits."
        )

    return customer_id


def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table'
          AND name = ?
        LIMIT 1
        """,
        (table_name,),
    ).fetchone()

    return row is not None


def _find_team_b_legacy_ids(
    db_path: str | os.PathLike[str] | None,
    candidates: tuple[str, str],
) -> set[str]:
    """Return matching legacy chat IDs found in Team B local storage."""

    if db_path is None:
        return set()

    path = Path(db_path)

    if not path.is_file():
        return set()

    matches: set[str] = set()

    with closing(sqlite3.connect(path)) as connection:
        for table_name in ("customer_profiles", "contacts", "messages"):
            if not _table_exists(connection, table_name):
                continue

            placeholders = ", ".join("?" for _ in candidates)

            rows = connection.execute(
                f"""
                SELECT DISTINCT chat_id
                FROM {table_name}
                WHERE chat_id IN ({placeholders})
                """,
                candidates,
            ).fetchall()

            for row in rows:
                chat_id = str(row[0] or "").strip()

                if chat_id:
                    matches.add(chat_id)

    return matches


def _find_team_a_legacy_ids(
    memory_db_path: str | os.PathLike[str] | None,
    candidates: tuple[str, str],
) -> set[str]:
    """Return matching legacy chat IDs found in Team A customer memory."""

    if memory_db_path is None:
        return set()

    path = Path(memory_db_path)

    if not path.is_file():
        return set()

    matches: set[str] = set()

    with closing(sqlite3.connect(path)) as connection:
        if not _table_exists(connection, "customer_facts"):
            return matches

        placeholders = ", ".join("?" for _ in candidates)

        rows = connection.execute(
            f"""
            SELECT DISTINCT chat_id
            FROM customer_facts
            WHERE chat_id IN ({placeholders})
            """,
            candidates,
        ).fetchall()

        for row in rows:
            chat_id = str(row[0] or "").strip()

            if chat_id:
                matches.add(chat_id)

    return matches


def resolve_shared_chat_id(
    customer_id: object,
    *,
    team_b_db_path: str | os.PathLike[str] | None = None,
    memory_db_path: str | os.PathLike[str] | None = None,
) -> str:
    """Resolve a Meta wa_id to the shared chat_id.

    Mapping rules:

    1. Validate and normalize the Meta wa_id.
    2. Search existing local data for these legacy phone-based forms:
         <wa_id>@c.us
         <wa_id>@s.whatsapp.net
    3. Preserve the exact existing legacy chat_id when one is found.
    4. Do not infer or collapse @lid identifiers.
    5. If no legacy record exists, use raw wa_id as the canonical chat_id.

    If both supported legacy forms already exist for the same customer,
    the resolver raises LegacyChatIdConflict rather than silently choosing
    one and potentially splitting Team A and Team B identity.
    """

    normalized_customer_id = normalize_customer_id(customer_id)

    legacy_candidates = (
        f"{normalized_customer_id}@c.us",
        f"{normalized_customer_id}@s.whatsapp.net",
    )

    existing_ids = set()

    existing_ids.update(
        _find_team_b_legacy_ids(
            team_b_db_path,
            legacy_candidates,
        )
    )

    existing_ids.update(
        _find_team_a_legacy_ids(
            memory_db_path,
            legacy_candidates,
        )
    )

    if len(existing_ids) > 1:
        raise LegacyChatIdConflict(
            "Multiple legacy chat_id values exist for customer_id "
            f"{normalized_customer_id}: {sorted(existing_ids)}"
        )

    if existing_ids:
        return next(iter(existing_ids))

    return normalized_customer_id


class InvalidMetaEvent(ValueError):
    """Raised when a Meta webhook event cannot be normalized safely."""


def _extract_meta_value(payload: object) -> dict:
    """Return the Meta webhook value object from a simulated webhook payload.

    Accepts either:
    - the full Meta webhook envelope, or
    - the inner ``value`` object directly for isolated testing.
    """

    if not isinstance(payload, dict):
        raise InvalidMetaEvent("Meta event payload must be a mapping.")

    # Allow direct value objects in unit tests and internal callers.
    if "messages" in payload or "contacts" in payload:
        return payload

    try:
        value = payload["entry"][0]["changes"][0]["value"]
    except (KeyError, IndexError, TypeError):
        raise InvalidMetaEvent(
            "Meta event payload does not contain entry[0].changes[0].value."
        ) from None

    if not isinstance(value, dict):
        raise InvalidMetaEvent("Meta webhook value must be a mapping.")

    return value


def _meta_timestamp_to_utc(value: object) -> str:
    """Convert a Meta Unix timestamp to an ISO-8601 UTC timestamp."""

    from datetime import datetime, timezone

    if isinstance(value, bool):
        raise InvalidMetaEvent("Meta message timestamp is invalid.")

    try:
        timestamp = int(str(value).strip())
    except (TypeError, ValueError):
        raise InvalidMetaEvent("Meta message timestamp is invalid.") from None

    try:
        result = datetime.fromtimestamp(timestamp, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        raise InvalidMetaEvent("Meta message timestamp is invalid.") from None

    return result.isoformat().replace("+00:00", "Z")


def normalize_meta_event(
    payload: object,
    *,
    team_b_db_path: str | os.PathLike[str] | None = None,
    memory_db_path: str | os.PathLike[str] | None = None,
) -> dict:
    """Normalize one inbound Meta WhatsApp text event.

    Output contract:
        chat_id
        customer_id
        message
        timestamp
        whatsapp_message_id
        direction
        optional sender_name

    This function performs normalization only. It does not persist the
    message, update customer profiles, update memory, or call an HTTP route.
    """

    value = _extract_meta_value(payload)

    contacts = value.get("contacts")
    messages = value.get("messages")

    if not isinstance(contacts, list) or not contacts:
        raise InvalidMetaEvent("Meta event is missing contact information.")

    if not isinstance(messages, list) or not messages:
        raise InvalidMetaEvent("Meta event is missing message information.")

    contact = contacts[0]
    message_record = messages[0]

    if not isinstance(contact, dict):
        raise InvalidMetaEvent("Meta contact must be a mapping.")

    if not isinstance(message_record, dict):
        raise InvalidMetaEvent("Meta message must be a mapping.")

    customer_id = normalize_customer_id(contact.get("wa_id"))

    # Meta normally supplies the same phone identity in messages[].from.
    # If present, validate that it agrees with contacts[].wa_id.
    sender_id = message_record.get("from")

    if sender_id is not None:
        normalized_sender_id = normalize_customer_id(sender_id)

        if normalized_sender_id != customer_id:
            raise InvalidMetaEvent(
                "Meta contact wa_id does not match the message sender."
            )

    message_type = str(message_record.get("type") or "").strip().lower()

    if message_type != "text":
        raise InvalidMetaEvent(
            f"Unsupported Meta message type: {message_type or 'missing'}."
        )

    text_payload = message_record.get("text")

    if not isinstance(text_payload, dict):
        raise InvalidMetaEvent("Meta text message body is missing.")

    message_text = text_payload.get("body")

    if not isinstance(message_text, str) or not message_text.strip():
        raise InvalidMetaEvent("Meta text message body is empty.")

    whatsapp_message_id = message_record.get("id")

    if (
        not isinstance(whatsapp_message_id, str)
        or not whatsapp_message_id.strip()
    ):
        raise InvalidMetaEvent(
            "Meta whatsapp_message_id is missing or invalid."
        )

    timestamp = _meta_timestamp_to_utc(
        message_record.get("timestamp")
    )

    chat_id = resolve_shared_chat_id(
        customer_id,
        team_b_db_path=team_b_db_path,
        memory_db_path=memory_db_path,
    )

    normalized = {
        "chat_id": chat_id,
        "customer_id": customer_id,
        "message": message_text.strip(),
        "timestamp": timestamp,
        "whatsapp_message_id": whatsapp_message_id.strip(),
        "direction": "inbound",
    }

    profile = contact.get("profile")

    if isinstance(profile, dict):
        sender_name = profile.get("name")

        if isinstance(sender_name, str) and sender_name.strip():
            normalized["sender_name"] = sender_name.strip()

    return normalized
