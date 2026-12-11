"""
Sprint 2 outreach sample profiles (fictional_user_101 - fictional_user_108).

Each entry represents an invented profile with an expected rule decision. Day offsets are relative to a fixed NOW so results are
reproducible.

Mapping to the stored Team B schema:
    - Categories 'TRAINING' / 'RESEARCH' are stored as 'Training' / 'Research'.
      'UNKNOWN' is stored as no category row (the schema has no UNKNOWN value).
    - Interest tags are stored as active customer_profile_interests rows.
    - "Last Inbound Interaction" is sent as a simulated Meta event through the
      real webhook handler. Meta needs a digit-only wa_id, so each
      sample gets a synthetic one; the fictional label is kept for reports.
    - Outreach status / attempts / last send go in customer_outreach_state.

The Meta scenarios at the bottom build realistic profiles entirely through
the webhook, from invented customer-style messages.
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Imported first: it sets up sys.path and points db.py at a temp data folder.
import test_outreach_candidates  # noqa: F401

import meta_whatsapp_webhook as webhook  # noqa: E402
from db import apply_customer_profile_update  # noqa: E402
from outreach_candidates import select_outreach_candidates  # noqa: E402
from profile_classifier import classify_profile_text  # noqa: E402


NOW = datetime(2026, 10, 18, 12, 0, 0, tzinfo=timezone.utc)

CATEGORY_MAP = {
    "TRAINING": "Training",
    "RESEARCH": "Research",
}

# Text of each sample's last inbound message. These classify to nothing, so
# the profile keeps exactly the Sprint 2 tags. 104 and 106 use the wording
# from invented neutral test messages.
SAMPLE_INBOUND_TEXT = {
    "fictional_user_104": "Acknowledged",
    "fictional_user_106": "Details?",
}
DEFAULT_INBOUND_TEXT = "Entendido"


SAMPLE_PROFILES = [
    {
        "id": 1,
        "chat_id": "fictional_user_101",
        "title": "Standard Training Inactivity",
        "professional_context": "Fictional training contact",
        "categories": ["TRAINING"],
        "interest_tags": [("fictional-workshop-alpha", "TRAINING"), ("fictional-course-beta", "TRAINING")],
        "days_inactive": 150,
        "outreach_status": "ELIGIBLE",
        "attempt_count": 0,
        "last_sent_days_ago": None,
        "last_outreach_topic": None,
        "do_not_contact": False,
        "expected_candidate": True,
        "expected_failed_rules": [],
        "expected_codes": [],
        "primary_factor": "Standard training candidate",
        "behavior": "Standard Training candidate",
    },
    {
        "id": 2,
        "chat_id": "fictional_user_102",
        "title": "Research Survey Participant",
        "professional_context": "Fictional research contact",
        "categories": ["RESEARCH"],
        "interest_tags": [("fictional-survey-gamma", "RESEARCH"), ("fictional-study-delta", "RESEARCH")],
        "days_inactive": 120,
        "outreach_status": "ELIGIBLE",
        "attempt_count": 0,
        "last_sent_days_ago": None,
        "last_outreach_topic": None,
        "do_not_contact": False,
        "expected_candidate": True,
        "expected_failed_rules": [],
        "expected_codes": [],
        "primary_factor": "Standard research candidate",
        "behavior": "Standard Research candidate",
    },
    {
        "id": 3,
        "chat_id": "fictional_user_103",
        "title": "Multi-Category Contact (Training & Research)",
        "professional_context": "Fictional mixed-interest contact",
        "categories": ["TRAINING", "RESEARCH"],
        "interest_tags": [("fictional-training-epsilon", "TRAINING"), ("fictional-research-zeta", "RESEARCH")],
        "days_inactive": 95,
        "outreach_status": "ELIGIBLE",
        "attempt_count": 0,
        "last_sent_days_ago": None,
        "last_outreach_topic": None,
        "do_not_contact": False,
        "expected_candidate": True,
        "expected_failed_rules": [],
        "expected_codes": [],
        "primary_factor": "Multi-category boundary pass (>= 90d)",
        "behavior": "Training + Research multi-category",
    },
    {
        "id": 4,
        "chat_id": "fictional_user_104",
        "title": "Too Recent (Fails Minimum Inactivity Threshold)",
        "professional_context": "Fictional recent contact",
        "categories": ["TRAINING"],
        "interest_tags": [("fictional-event-eta", "TRAINING")],
        "days_inactive": 21,
        "outreach_status": "ELIGIBLE",
        "attempt_count": 0,
        "last_sent_days_ago": None,
        "last_outreach_topic": None,
        "do_not_contact": False,
        "expected_candidate": False,
        "expected_failed_rules": [2],
        "expected_codes": ["TOO_RECENT"],
        "primary_factor": "Fails 90-day minimum inactivity",
        "behavior": "Too-recent contact",
    },
    {
        "id": 5,
        "chat_id": "fictional_user_105",
        "title": "Explicit Opt-Out / Do-Not-Contact",
        "professional_context": "Fictional opt-out contact",
        "categories": ["TRAINING"],
        "interest_tags": [("fictional-course-theta", "TRAINING")],
        "days_inactive": 210,
        "outreach_status": "OPTED_OUT",
        "attempt_count": 1,
        "last_sent_days_ago": 210,
        "last_outreach_topic": "fictional-course-theta",
        "do_not_contact": False,
        "expected_candidate": False,
        "expected_failed_rules": [1],
        "expected_codes": ["OPTED_OUT"],
        "primary_factor": "Explicit opt-out enforcement",
        "behavior": "Explicit opt-out",
    },
    {
        "id": 6,
        "chat_id": "fictional_user_106",
        "title": "Vague Inquiry / Lacks Topic Clarity",
        "professional_context": "Unknown",
        "categories": ["UNKNOWN"],
        "interest_tags": [],
        "days_inactive": 180,
        "outreach_status": "ELIGIBLE",
        "attempt_count": 0,
        "last_sent_days_ago": None,
        "last_outreach_topic": None,
        "do_not_contact": False,
        "expected_candidate": False,
        "expected_failed_rules": [4, 5],
        "expected_codes": ["CATEGORY_UNKNOWN", "INSUFFICIENT_TOPIC_CLARITY"],
        "primary_factor": "Lacks topic clarity / empty tags",
        "behavior": "Vague or insufficient-topic",
    },
    {
        "id": 7,
        "chat_id": "fictional_user_107",
        "title": "Stale Profile (Exceeds Maximum Retention Window)",
        "professional_context": "Fictional stale contact",
        "categories": ["RESEARCH"],
        "interest_tags": [("fictional-study-iota", "RESEARCH")],
        "days_inactive": 1280,
        "outreach_status": "ELIGIBLE",
        "attempt_count": 0,
        "last_sent_days_ago": None,
        "last_outreach_topic": None,
        "do_not_contact": False,
        "expected_candidate": False,
        "expected_failed_rules": [2],
        "expected_codes": ["STALE"],
        "primary_factor": "Exceeds 3-year maximum ceiling",
        "behavior": "Stale contact beyond maximum inactivity window",
    },
    {
        "id": 8,
        "chat_id": "fictional_user_108",
        "title": "Active Cadence / In Cooldown Between Attempts",
        "professional_context": "Fictional cooldown contact",
        "categories": ["TRAINING"],
        "interest_tags": [("fictional-workshop-kappa", "TRAINING")],
        "days_inactive": 150,
        "outreach_status": "CONTACTED",
        "attempt_count": 1,
        "last_sent_days_ago": 3,
        "last_outreach_topic": "fictional-workshop-kappa",
        "do_not_contact": False,
        "expected_candidate": False,
        "expected_failed_rules": [3],
        "expected_codes": ["COOLDOWN_ACTIVE"],
        "primary_factor": "Fails 7-day interval between attempts",
        "behavior": "Outreach cooldown between attempts",
    },
]


from signed_webhook_request import SignedWebhookRequest as _FakeRequest, TEST_APP_SECRET
from unittest.mock import patch


def meta_payload(wa_id: str, text: str, timestamp: datetime, message_id: str) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "synthetic-business-account",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "contacts": [
                                {"profile": {"name": "Synthetic Customer"}, "wa_id": wa_id}
                            ],
                            "messages": [
                                {
                                    "from": wa_id,
                                    "id": message_id,
                                    "timestamp": str(int(timestamp.timestamp())),
                                    "text": {"body": text},
                                    "type": "text",
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


def send_meta_event(
    db_path: Path,
    wa_id: str,
    text: str,
    timestamp: datetime,
    message_id: str,
) -> dict:
    """Run one simulated Meta event through the real webhook handler."""
    saved = (webhook.TEAM_B_DB_PATH, webhook.MEMORY_DB_PATH)
    webhook.TEAM_B_DB_PATH = Path(db_path)
    webhook.MEMORY_DB_PATH = Path(db_path).with_name("customer_memory.sqlite")

    try:
        payload = meta_payload(wa_id, text, timestamp, message_id)
        with patch.dict("os.environ", {"META_APP_SECRET": TEST_APP_SECRET}):
            return asyncio.run(webhook.receive_meta_webhook(_FakeRequest(payload)))
    finally:
        webhook.TEAM_B_DB_PATH, webhook.MEMORY_DB_PATH = saved


def sample_wa_id(sample: dict) -> str:
    return f"1555010{100 + sample['id']}"


def _add_sample_profile_data(db_path: Path, chat_id: str, sample: dict, now: datetime) -> None:
    """Give the webhook-created profile the Sprint 2 tags and outreach state."""
    stamp = now.isoformat()
    last_sent_at = (
        (now - timedelta(days=sample["last_sent_days_ago"])).isoformat()
        if sample["last_sent_days_ago"] is not None
        else None
    )

    with closing(sqlite3.connect(db_path)) as connection, connection:
        profile_id = connection.execute(
            "SELECT id FROM customer_profiles WHERE chat_id = ?", (chat_id,)
        ).fetchone()[0]

        connection.execute(
            "UPDATE customer_profiles SET do_not_contact = ? WHERE id = ?",
            (1 if sample["do_not_contact"] else 0, profile_id),
        )

        for category in sample["categories"]:
            if category in CATEGORY_MAP:
                connection.execute(
                    """
                    INSERT INTO customer_profile_categories (
                        profile_id, category, first_seen_at, last_seen_at
                    )
                    VALUES (?, ?, ?, ?)
                    """,
                    (profile_id, CATEGORY_MAP[category], stamp, stamp),
                )

        for tag, category in sample["interest_tags"]:
            connection.execute(
                """
                INSERT INTO customer_profile_interests (
                    profile_id, interest_key, interest_label, category,
                    status, first_seen_at, last_seen_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'active', ?, ?, ?)
                """,
                (profile_id, tag, tag, CATEGORY_MAP[category], stamp, stamp, stamp),
            )

        # The webhook already created this row when it recorded the event.
        connection.execute(
            """
            UPDATE customer_outreach_state
            SET outreach_status = ?,
                outreach_attempt_count = ?,
                last_outreach_sent_at = ?,
                last_outreach_topic = ?
            WHERE profile_id = ?
            """,
            (
                sample["outreach_status"],
                sample["attempt_count"],
                last_sent_at,
                sample["last_outreach_topic"],
                profile_id,
            ),
        )


def seed_sample_profiles(db_path: Path, now: datetime = NOW) -> dict[str, str]:
    """
    Store all eight samples in a database created by ensure_database().

    Returns {chat_id the webhook assigned: anon_user label}.
    """
    labels = {}

    for sample in SAMPLE_PROFILES:
        response = send_meta_event(
            db_path,
            sample_wa_id(sample),
            SAMPLE_INBOUND_TEXT.get(sample["chat_id"], DEFAULT_INBOUND_TEXT),
            now - timedelta(days=sample["days_inactive"]),
            f"wamid.sample-{sample['id']}",
        )
        chat_id = response["event"]["chat_id"]
        _add_sample_profile_data(db_path, chat_id, sample, now)
        labels[chat_id] = sample["chat_id"]

    return labels


def evaluate_sample_profiles(db_path: Path, now: datetime = NOW) -> dict[str, dict]:
    """Seed the samples, run selection, and return results by anon_user label."""
    labels = seed_sample_profiles(db_path, now)
    return {
        labels[result["chat_id"]]: result
        for result in select_outreach_candidates(db_path, now=now)
    }


def compare_with_expected(sample: dict, result: dict) -> dict:
    """Return the expected-vs-actual comparison for one sample profile."""
    actual_codes = [reason["code"] for reason in result["exclusion_reasons"]]

    decision_matches = result["is_candidate"] == sample["expected_candidate"]
    rules_match = result["failed_rules"] == sample["expected_failed_rules"]
    codes_match = sorted(actual_codes) == sorted(sample["expected_codes"])

    return {
        "sample": sample,
        "result": result,
        "expected": "YES" if sample["expected_candidate"] else "NO",
        "actual": "YES" if result["is_candidate"] else "NO",
        "actual_codes": actual_codes,
        "decision_matches": decision_matches,
        "rules_match": rules_match,
        "codes_match": codes_match,
        "passed": decision_matches and rules_match and codes_match,
    }


LEADERSHIP_TEXT = 'Please share information about leadership training for a team.'
SURVEY_TEXT = 'Could our group participate in a research survey?'
PRICE_TEXT = 'What is the cost of this training?'
PATIENT_SAFETY_TEXT = 'Please tell me about patient safety training.'
OPT_OUT_TEXT = 'Please do not contact me again.'

# Realistic profiles built only through the Meta webhook. Steps run in order:
#   ("meta", days_ago, text)             inbound Meta event
#   ("meta", days_ago, text, message_id) same, with a fixed id (duplicates)
#   ("legacy", days_ago, text)           old Baileys-path customer: profile
#                                        classified as before, plus a row in
#                                        `messages`
#   ("outreach", {...})                  outreach state set by the operator
#                                        side, which has no code yet
META_SCENARIOS = [
    {
        "id": "M1",
        "title": "Training interest arrives through Meta",
        "wa_id": "15550109001",
        "chat_id": "15550109001",
        "steps": [("meta", 120, LEADERSHIP_TEXT)],
        "expected_candidate": True,
        "expected_failed_rules": [],
        "expected_codes": [],
        "verifies": "Training profile qualifies from a real Meta event",
    },
    {
        "id": "M2",
        "title": "Research interest arrives through Meta",
        "wa_id": "15550109002",
        "chat_id": "15550109002",
        "steps": [("meta", 200, SURVEY_TEXT)],
        "expected_candidate": True,
        "expected_failed_rules": [],
        "expected_codes": [],
        "verifies": "Research profile qualifies from a real Meta event",
    },
    {
        "id": "M3",
        "title": "Price question only",
        "wa_id": "15550109003",
        "chat_id": "15550109003",
        "steps": [("meta", 150, PRICE_TEXT)],
        "expected_candidate": False,
        "expected_failed_rules": [5],
        "expected_codes": ["INSUFFICIENT_TOPIC_CLARITY"],
        "verifies": "Generic interest from the classifier is not a topic",
    },
    {
        "id": "M4",
        "title": "Opt-out after an earlier interest",
        "wa_id": "15550109004",
        "chat_id": "15550109004",
        "steps": [("meta", 300, PATIENT_SAFETY_TEXT), ("meta", 150, OPT_OUT_TEXT)],
        "expected_candidate": False,
        "expected_failed_rules": [1],
        "expected_codes": ["DO_NOT_CONTACT"],
        "verifies": "do_not_contact set by a Meta message excludes the profile",
    },
    {
        "id": "M5",
        "title": "Returning customer writes again",
        "wa_id": "15550109005",
        "chat_id": "15550109005",
        "steps": [("meta", 300, LEADERSHIP_TEXT), ("meta", 10, "Entendido")],
        "expected_candidate": False,
        "expected_failed_rules": [2],
        "expected_codes": ["TOO_RECENT"],
        "verifies": "The newest Meta event resets inactivity",
    },
    {
        "id": "M6",
        "title": "Events delivered out of order",
        "wa_id": "15550109006",
        "chat_id": "15550109006",
        "steps": [("meta", 10, "Entendido"), ("meta", 300, LEADERSHIP_TEXT)],
        "expected_candidate": False,
        "expected_failed_rules": [2],
        "expected_codes": ["TOO_RECENT"],
        "verifies": "A late, older event doesn't move inactivity back",
    },
    {
        "id": "M7",
        "title": "Same event delivered twice",
        "wa_id": "15550109007",
        "chat_id": "15550109007",
        "steps": [
            ("meta", 120, LEADERSHIP_TEXT, "wamid.duplicate-007"),
            ("meta", 120, LEADERSHIP_TEXT, "wamid.duplicate-007"),
        ],
        "expected_candidate": True,
        "expected_failed_rules": [],
        "expected_codes": [],
        "verifies": "A duplicate event doesn't change the decision",
    },
    {
        "id": "M8",
        "title": "Legacy Baileys customer, no Meta event yet",
        "wa_id": "15550109008",
        "chat_id": "15550109008@c.us",
        "steps": [("legacy", 150, LEADERSHIP_TEXT)],
        "expected_candidate": True,
        "expected_failed_rules": [],
        "expected_codes": [],
        "verifies": "Legacy inbound history in `messages` still counts",
    },
    {
        "id": "M9",
        "title": "Legacy customer now writes through Meta",
        "wa_id": "15550109009",
        "chat_id": "15550109009@c.us",
        "steps": [("legacy", 300, LEADERSHIP_TEXT), ("meta", 5, "Entendido")],
        "expected_candidate": False,
        "expected_failed_rules": [2],
        "expected_codes": ["TOO_RECENT"],
        "verifies": "Meta event lands on the existing legacy chat_id",
    },
    {
        "id": "M10",
        "title": "Customer replies during an outreach sequence",
        "wa_id": "15550109010",
        "chat_id": "15550109010",
        "steps": [
            ("meta", 200, LEADERSHIP_TEXT),
            ("outreach", {"status": "CONTACTED", "attempt_count": 1, "last_sent_days_ago": 30}),
            ("meta", 20, "Entendido"),
        ],
        "expected_candidate": False,
        "expected_failed_rules": [2, 3],
        "expected_codes": ["TOO_RECENT", "CUSTOMER_ENGAGED"],
        "verifies": "A Meta reply after outreach ends the sequence",
    },
    {
        "id": "M11",
        "title": "Meta customer inactive for over three years",
        "wa_id": "15550109011",
        "chat_id": "15550109011",
        "steps": [("meta", 1200, LEADERSHIP_TEXT)],
        "expected_candidate": False,
        "expected_failed_rules": [2],
        "expected_codes": ["STALE"],
        "verifies": "Stale Meta timestamp is excluded",
    },
]


def _seed_legacy_customer(db_path: Path, chat_id: str, text: str, inbound_at: datetime) -> None:
    """What the old Baileys path left behind: a classified profile and a message row."""
    apply_customer_profile_update(db_path, chat_id, classify_profile_text(text))

    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute(
            """
            INSERT INTO messages (
                chat_id, chat_name, sender_name, message, timestamp,
                status, direction, created_at
            )
            VALUES (?, ?, ?, ?, ?, 'sent', 'inbound', ?)
            """,
            (chat_id, chat_id, chat_id, text, inbound_at.isoformat(), inbound_at.isoformat()),
        )


def _set_outreach_state(db_path: Path, chat_id: str, outreach: dict, now: datetime) -> None:
    last_sent_at = (now - timedelta(days=outreach["last_sent_days_ago"])).isoformat()

    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute(
            """
            UPDATE customer_outreach_state
            SET outreach_status = ?,
                outreach_attempt_count = ?,
                last_outreach_sent_at = ?
            WHERE profile_id = (SELECT id FROM customer_profiles WHERE chat_id = ?)
            """,
            (outreach["status"], outreach["attempt_count"], last_sent_at, chat_id),
        )


def seed_meta_scenarios(db_path: Path, now: datetime = NOW) -> None:
    """Build every scenario in one shared database, step by step."""
    for scenario in META_SCENARIOS:
        for number, step in enumerate(scenario["steps"], start=1):
            kind = step[0]

            if kind == "meta":
                message_id = step[3] if len(step) > 3 else f"wamid.{scenario['id']}-{number}"
                send_meta_event(
                    db_path,
                    scenario["wa_id"],
                    step[2],
                    now - timedelta(days=step[1]),
                    message_id,
                )
            elif kind == "legacy":
                _seed_legacy_customer(
                    db_path, scenario["chat_id"], step[2], now - timedelta(days=step[1])
                )
            elif kind == "outreach":
                _set_outreach_state(db_path, scenario["chat_id"], step[1], now)


def evaluate_meta_scenarios(db_path: Path, now: datetime = NOW) -> dict[str, dict]:
    """Seed the scenarios, run selection, and return results by chat_id."""
    seed_meta_scenarios(db_path, now)
    return {
        result["chat_id"]: result
        for result in select_outreach_candidates(db_path, now=now)
    }

