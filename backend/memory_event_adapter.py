"""Team A adapter for normalized WhatsApp events.

Consumes events normalized by Team B.

Team B is responsible for:
- Receiving Meta WhatsApp webhook events.
- Mapping Meta customer IDs to shared chat_id values.
- Producing normalized events.

Team A is responsible for:
- Validating the identifiers supplied to its memory interface.
- Retrieving and updating customer memory by shared chat_id.

This module does not receive webhooks or generate customer-ID mappings.
"""

from collections.abc import Mapping
from typing import Any

import rag_service


class InvalidNormalizedEvent(ValueError):
    """Raised when an event lacks a usable customer identity."""


def get_event_identity(event: Mapping[str, Any]) -> tuple[str, str]:
    """Return the shared chat_id and original Meta customer_id."""

    if not isinstance(event, Mapping):
        raise InvalidNormalizedEvent(
            "Normalized event must be a mapping."
        )

    chat_id = event.get("chat_id")
    customer_id = event.get("customer_id")

    if not isinstance(chat_id, str) or not chat_id.strip():
        raise InvalidNormalizedEvent(
            "A valid chat_id is required."
        )

    if not isinstance(customer_id, str) or not customer_id.strip():
        raise InvalidNormalizedEvent(
            "A valid customer_id is required."
        )

    return chat_id.strip(), customer_id.strip()


def get_memory_for_event(event: Mapping[str, Any]) -> str | None:
    """Retrieve the existing customer memory for a normalized event."""

    chat_id, _ = get_event_identity(event)

    return rag_service.get_customer_fact(chat_id)


def save_memory_for_event(
    event: Mapping[str, Any],
    fact: str,
) -> str | None:
    """Save an explicitly provided customer-memory summary.

    This does not automatically generate or update customer memory
    on every incoming message.
    """

    chat_id, _ = get_event_identity(event)

    if not isinstance(fact, str) or not fact.strip():
        raise ValueError("A nonempty customer-memory fact is required.")

    message_id = event.get("whatsapp_message_id")

    if message_id is not None and (
        not isinstance(message_id, (str, int))
        or isinstance(message_id, bool)
    ):
        raise InvalidNormalizedEvent(
            "whatsapp_message_id must be a string or integer."
        )

    return rag_service.save_customer_fact(
        chat_id,
        fact,
        source_message_id=message_id,
    )

def draft_for_event(
    event: Mapping[str, Any],
    conversation_history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Prepare a memory-aware AI draft from a normalized Meta event.

    Team B owns normalization and shared chat_id resolution.
    Team A owns memory-aware drafting and human review.
    This function does not send messages or save new memory.
    """
    chat_id, _ = get_event_identity(event)

    message = event.get("message")
    if not isinstance(message, str) or not message.strip():
        raise InvalidNormalizedEvent(
            "A nonempty message is required."
        )

    sender_name = event.get("sender_name")
    if not isinstance(sender_name, str):
        sender_name = None

    result = rag_service.draft_reply(
        message=message.strip(),
        chat_id=chat_id,
        contact_name=sender_name,
        conversation_history=conversation_history or [],
    )

    return {
        **result,
        "needs_human_review": True,
    }
