"""
Outreach Candidate Selection.

Evaluates stored customer profiles against the Sprint 2 outreach-candidate
rules and reports, for every profile, whether it is an outreach candidate and
why. Selection is read-only: it never writes to the database, never changes
outreach status, and never sends WhatsApp messages. Every candidate still has
to be reviewed and approved by a human operator before anything is sent.

The writes in this module are record_inbound_activity(), which the Meta
webhook calls to save the timestamp of each inbound message (Rule 2's
inactivity date), and the operator actions used by the review screen:
approve, reject, restore, and recording that an approved outreach message
was sent. Approval never overrides the rules, and nothing here sends a
message; the operator writes and sends it from the regular chat. The send
routes call begin_outreach_send() first, so the backend decides whether a
message to an outreach customer is allowed.

Rules (all five must pass):
    1. Consent & governance  - do_not_contact, OPTED_OUT, manual review,
                               deletion flag, operator rejection
    2. Inactivity window     - 90 to 1,095 days since the last inbound message
                               (Meta event, or legacy messages table)
    3. Attempts & cadence    - fewer than 3 attempts, 7 days between attempts,
                               no reply since the last outreach
    4. Category              - Training and/or Research, never Other/unknown
    5. Topic clarity         - at least one concrete interest or program
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from typing import Any

from db import is_ignored_chat_id


MIN_INACTIVITY = timedelta(days=90)
MAX_INACTIVITY = timedelta(days=1095)
OUTREACH_COOLDOWN = timedelta(days=7)
MAX_OUTREACH_ATTEMPTS = 3

ELIGIBLE_CATEGORIES = ("Training", "Research")
RESTRICTED_CATEGORY = "Other"

# Interests the classifier saves for generic questions ("Price?", "Is it
# online?"). They do not identify a topic, so they never satisfy Rule 5.
GENERIC_INTEREST_KEYS = frozenset(
    {
        "training.prices_financial_options",
        "training.delivery_mode_duration",
        "training.language",
        "training.program_catalog_formats",
        "research.cost_benefits",
        "research.timeline_logistics",
    }
)

# Statuses in which an outreach sequence is still running. A reply received
# during one of these ends the sequence (Sprint 2 "Interruption on Inbound").
ACTIVE_SEQUENCE_STATUSES = ("CONTACTED", "IN_COOLDOWN")

RULE_NAMES = {
    1: "Consent & governance",
    2: "Inactivity window",
    3: "Attempts & cadence",
    4: "Category",
    5: "Topic clarity",
}


def _parse_timestamp(value: Any) -> datetime | None:
    if value is None:
        return None

    if isinstance(value, datetime):
        parsed = value
    else:
        raw = str(value).strip()

        if not raw:
            return None

        if raw.isdigit():
            epoch = int(raw)
            # WhatsApp sends seconds; tolerate milliseconds as well.
            if epoch > 10_000_000_000:
                epoch = epoch // 1000
            return datetime.fromtimestamp(epoch, tz=timezone.utc)

        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed


def _reason(rule: int, code: str, message: str) -> dict[str, Any]:
    return {
        "rule": rule,
        "rule_name": RULE_NAMES[rule],
        "code": code,
        "message": message,
    }


def _check_consent(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    reasons = []

    if snapshot.get("do_not_contact"):
        reasons.append(
            _reason(
                1,
                "DO_NOT_CONTACT",
                "Customer asked not to be contacted (do_not_contact is set).",
            )
        )

    if snapshot.get("outreach_status") == "OPTED_OUT":
        reasons.append(
            _reason(
                1,
                "OPTED_OUT",
                "Outreach status is OPTED_OUT; the contact is permanently excluded.",
            )
        )

    if snapshot.get("manual_review"):
        reasons.append(
            _reason(
                1,
                "MANUAL_REVIEW",
                "Profile is flagged for manual operator review.",
            )
        )

    if snapshot.get("flagged_for_deletion"):
        reasons.append(
            _reason(
                1,
                "FLAGGED_FOR_DELETION",
                "Profile is flagged for deletion.",
            )
        )

    if snapshot.get("operator_rejected"):
        reasons.append(
            _reason(
                1,
                "OPERATOR_REJECTED",
                "An operator rejected this contact for outreach; it stays excluded "
                "until an operator clears the rejection. This is not a customer opt-out.",
            )
        )

    return reasons


def _check_inactivity(
    last_inbound_at: datetime | None,
    now: datetime,
) -> list[dict[str, Any]]:
    if last_inbound_at is None:
        return [
            _reason(
                2,
                "NO_INTERACTION_HISTORY",
                "No inbound message is recorded, so inactivity cannot be measured.",
            )
        ]

    inactive_for = now - last_inbound_at
    days = inactive_for.days

    if inactive_for < MIN_INACTIVITY:
        return [
            _reason(
                2,
                "TOO_RECENT",
                f"Last inbound message was {days} days ago; at least "
                f"{MIN_INACTIVITY.days} days of inactivity are required.",
            )
        ]

    if inactive_for > MAX_INACTIVITY:
        return [
            _reason(
                2,
                "STALE",
                f"Last inbound message was {days} days ago; contacts inactive for more "
                f"than {MAX_INACTIVITY.days} days are aged out.",
            )
        ]

    return []


def _check_cadence(
    snapshot: dict[str, Any],
    last_inbound_at: datetime | None,
    last_outreach_sent_at: datetime | None,
    now: datetime,
) -> list[dict[str, Any]]:
    reasons = []
    status = snapshot.get("outreach_status") or "ELIGIBLE"
    attempts = int(snapshot.get("outreach_attempt_count") or 0)

    if status == "PENDING_APPROVAL":
        reasons.append(
            _reason(
                3,
                "ALREADY_PENDING_APPROVAL",
                "An outreach draft is already waiting for operator approval.",
            )
        )

    # Only checked while a sequence is running, so an operator who resets a
    # profile to ELIGIBLE lets it start a new sequence once Rule 2 allows it.
    replied_after_outreach = (
        status in ACTIVE_SEQUENCE_STATUSES
        and last_inbound_at is not None
        and last_outreach_sent_at is not None
        and last_inbound_at > last_outreach_sent_at
    )

    if status == "ENGAGED" or replied_after_outreach:
        reasons.append(
            _reason(
                3,
                "CUSTOMER_ENGAGED",
                "Customer replied to outreach; the sequence has ended and the "
                "conversation belongs to the regular chat flow.",
            )
        )

    if attempts >= MAX_OUTREACH_ATTEMPTS:
        reasons.append(
            _reason(
                3,
                "ATTEMPT_CAP_REACHED",
                f"{attempts} outreach attempts already sent; the maximum is "
                f"{MAX_OUTREACH_ATTEMPTS}.",
            )
        )

    if last_outreach_sent_at is not None:
        since_last = now - last_outreach_sent_at

        if since_last < OUTREACH_COOLDOWN:
            reasons.append(
                _reason(
                    3,
                    "COOLDOWN_ACTIVE",
                    f"Last outreach was sent {since_last.days} days ago; "
                    f"{OUTREACH_COOLDOWN.days} days must pass between attempts.",
                )
            )

    return reasons


def _check_category(categories: list[str]) -> list[dict[str, Any]]:
    if not categories:
        return [
            _reason(
                4,
                "CATEGORY_UNKNOWN",
                "Profile has no category, so the domain is unknown.",
            )
        ]

    if RESTRICTED_CATEGORY in categories:
        return [
            _reason(
                4,
                "CATEGORY_OTHER",
                "Profile includes the Other category, which requires manual operator "
                "handling instead of automatic outreach.",
            )
        ]

    if not any(category in ELIGIBLE_CATEGORIES for category in categories):
        return [
            _reason(
                4,
                "CATEGORY_UNKNOWN",
                "Profile has no Training or Research category.",
            )
        ]

    return []


def _concrete_topic_tags(snapshot: dict[str, Any]) -> list[str]:
    tags = []

    for interest in snapshot.get("interests") or []:
        key = str(interest.get("key") or "").strip()
        category = interest.get("category")

        if not key or key in GENERIC_INTEREST_KEYS:
            continue

        if category not in ELIGIBLE_CATEGORIES:
            continue

        if key not in tags:
            tags.append(key)

    for program_key in snapshot.get("programs") or []:
        program_key = str(program_key or "").strip()

        if program_key and program_key not in tags:
            tags.append(program_key)

    return tags


def _check_topic_clarity(topic_tags: list[str]) -> list[dict[str, Any]]:
    if topic_tags:
        return []

    return [
        _reason(
            5,
            "INSUFFICIENT_TOPIC_CLARITY",
            "No concrete topic interest or program is recorded; outreach would "
            "require guessing what the customer wants.",
        )
    ]


def evaluate_outreach_candidate(
    snapshot: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Apply all five outreach rules to one profile snapshot.

    Every rule is evaluated (no short-circuit) so that a non-candidate lists
    every rule it fails. Nothing is written; proposed_outreach_status is only
    a suggestion for the later approval workflow.
    """
    now = _parse_timestamp(now) or datetime.now(timezone.utc)

    last_inbound_at = _parse_timestamp(snapshot.get("last_inbound_at"))
    last_outreach_sent_at = _parse_timestamp(snapshot.get("last_outreach_sent_at"))
    categories = list(snapshot.get("categories") or [])
    topic_tags = _concrete_topic_tags(snapshot)

    failures_by_rule = {
        1: _check_consent(snapshot),
        2: _check_inactivity(last_inbound_at, now),
        3: _check_cadence(snapshot, last_inbound_at, last_outreach_sent_at, now),
        4: _check_category(categories),
        5: _check_topic_clarity(topic_tags),
    }

    exclusion_reasons = [
        reason
        for rule in sorted(failures_by_rule)
        for reason in failures_by_rule[rule]
    ]

    is_candidate = not exclusion_reasons

    days_inactive = (
        (now - last_inbound_at).days if last_inbound_at is not None else None
    )
    eligible_categories = [
        category for category in categories if category in ELIGIBLE_CATEGORIES
    ]
    attempts = int(snapshot.get("outreach_attempt_count") or 0)

    qualification_reasons = []

    if is_candidate:
        qualification_reasons = [
            _reason(1, "CONSENT_OK", "No opt-out, review, deletion or operator-rejection flag."),
            _reason(
                2,
                "INACTIVITY_IN_WINDOW",
                f"Inactive for {days_inactive} days, within the "
                f"{MIN_INACTIVITY.days}-{MAX_INACTIVITY.days} day window.",
            ),
            _reason(
                3,
                "CADENCE_OK",
                f"{attempts} of {MAX_OUTREACH_ATTEMPTS} attempts used and no "
                "outreach sent in the last "
                f"{OUTREACH_COOLDOWN.days} days.",
            ),
            _reason(
                4,
                "ELIGIBLE_CATEGORY",
                "Eligible category: " + " + ".join(eligible_categories) + ".",
            ),
            _reason(
                5,
                "TOPIC_CLEAR",
                "Concrete topics: " + ", ".join(topic_tags) + ".",
            ),
        ]

    if is_candidate:
        primary_reason = (
            "Qualified: passes all five outreach rules "
            f"({' + '.join(eligible_categories)}, {days_inactive} days inactive)."
        )
    else:
        primary_reason = exclusion_reasons[0]["message"]

    # Display-only operator fields. An approval only counts while the
    # customer is still a candidate and hasn't written since it was given.
    approved_at = _parse_timestamp(snapshot.get("operator_approved_at"))
    operator_approved = (
        is_candidate
        and approved_at is not None
        and (last_inbound_at is None or approved_at > last_inbound_at)
    )

    return {
        "chat_id": snapshot.get("chat_id"),
        "profile_id": snapshot.get("profile_id"),
        "is_candidate": is_candidate,
        "decision": "CANDIDATE" if is_candidate else "NOT_CANDIDATE",
        "primary_reason": primary_reason,
        "qualification_reasons": qualification_reasons,
        "exclusion_reasons": exclusion_reasons,
        "failed_rules": sorted(rule for rule, failed in failures_by_rule.items() if failed),
        "days_inactive": days_inactive,
        "eligible_categories": eligible_categories,
        "topic_tags": topic_tags,
        "outreach_status": snapshot.get("outreach_status") or "ELIGIBLE",
        "outreach_attempt_count": attempts,
        "proposed_outreach_status": "PENDING_APPROVAL" if is_candidate else None,
        "last_inbound_at": last_inbound_at.isoformat() if last_inbound_at else None,
        "last_outreach_sent_at": (
            last_outreach_sent_at.isoformat() if last_outreach_sent_at else None
        ),
        "operator_approved": operator_approved,
        "approved_at": approved_at.isoformat() if operator_approved else None,
        "operator_rejected_at": snapshot.get("operator_rejected_at"),
        "operator_rejection_note": snapshot.get("operator_rejection_note"),
        "evaluated_at": now.isoformat(),
    }


def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table' AND name = ?
        """,
        (table_name,),
    ).fetchone()
    return row is not None


def _connect_read_only(db_path: Path) -> sqlite3.Connection:
    # mode=ro makes SQLite itself reject any write, so candidate selection
    # cannot change profile data even by accident.
    connection = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def load_profile_snapshots(db_path: Path) -> list[dict[str, Any]]:
    """
    Read every stored customer profile plus the data the rules need.

    Opens the database read-only. Profiles without an outreach-state row are
    treated as ELIGIBLE with zero attempts.
    """
    db_path = Path(db_path)

    if not db_path.exists():
        return []

    with closing(_connect_read_only(db_path)) as connection:
        if not _table_exists(connection, "customer_profiles"):
            return []

        snapshots: dict[int, dict[str, Any]] = {}

        for row in connection.execute(
            """
            SELECT id, chat_id, do_not_contact
            FROM customer_profiles
            ORDER BY id
            """
        ).fetchall():
            chat_id = str(row["chat_id"] or "").strip()

            if not chat_id or is_ignored_chat_id(chat_id):
                continue

            snapshots[int(row["id"])] = {
                "profile_id": int(row["id"]),
                "chat_id": chat_id,
                "do_not_contact": bool(row["do_not_contact"]),
                "categories": [],
                "interests": [],
                "programs": [],
                "last_inbound_at": None,
                "outreach_status": "ELIGIBLE",
                "outreach_attempt_count": 0,
                "last_outreach_sent_at": None,
                "last_outreach_topic": None,
                "manual_review": False,
                "flagged_for_deletion": False,
                "operator_rejected": False,
                "operator_rejected_at": None,
                "operator_rejection_note": None,
                "operator_approved_at": None,
                "outreach_locked_at": None,
            }

        if not snapshots:
            return []

        if _table_exists(connection, "customer_profile_categories"):
            for row in connection.execute(
                """
                SELECT profile_id, category
                FROM customer_profile_categories
                ORDER BY profile_id, category
                """
            ).fetchall():
                snapshot = snapshots.get(int(row["profile_id"]))

                if snapshot is not None:
                    snapshot["categories"].append(row["category"])

        if _table_exists(connection, "customer_profile_interests"):
            for row in connection.execute(
                """
                SELECT profile_id, interest_key, category
                FROM customer_profile_interests
                WHERE status = 'active'
                ORDER BY profile_id, interest_key
                """
            ).fetchall():
                snapshot = snapshots.get(int(row["profile_id"]))

                if snapshot is not None:
                    snapshot["interests"].append(
                        {"key": row["interest_key"], "category": row["category"]}
                    )

        if _table_exists(connection, "customer_profile_program_interests"):
            for row in connection.execute(
                """
                SELECT profile_id, program_key
                FROM customer_profile_program_interests
                WHERE status = 'active'
                ORDER BY profile_id, program_key
                """
            ).fetchall():
                snapshot = snapshots.get(int(row["profile_id"]))

                if snapshot is not None:
                    snapshot["programs"].append(row["program_key"])

        if _table_exists(connection, "customer_outreach_state"):
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(customer_outreach_state)")
            }
            # Older databases won't have these columns until ensure_database runs.
            optional_columns = ", ".join(
                f"{name if name in columns else 'NULL'} AS {name}"
                for name in ("last_inbound_at", "operator_approved_at", "outreach_locked_at")
            )

            for row in connection.execute(
                f"""
                SELECT
                    profile_id,
                    outreach_status,
                    outreach_attempt_count,
                    last_outreach_sent_at,
                    last_outreach_topic,
                    manual_review,
                    flagged_for_deletion,
                    operator_rejected,
                    operator_rejected_at,
                    operator_rejection_note,
                    {optional_columns}
                FROM customer_outreach_state
                """
            ).fetchall():
                snapshot = snapshots.get(int(row["profile_id"]))

                if snapshot is None:
                    continue

                snapshot.update(
                    {
                        "outreach_status": row["outreach_status"] or "ELIGIBLE",
                        "outreach_attempt_count": int(row["outreach_attempt_count"] or 0),
                        "last_outreach_sent_at": row["last_outreach_sent_at"],
                        "last_outreach_topic": row["last_outreach_topic"],
                        "manual_review": bool(row["manual_review"]),
                        "flagged_for_deletion": bool(row["flagged_for_deletion"]),
                        "operator_rejected": bool(row["operator_rejected"]),
                        "operator_rejected_at": row["operator_rejected_at"],
                        "operator_rejection_note": row["operator_rejection_note"],
                        "operator_approved_at": row["operator_approved_at"],
                        "outreach_locked_at": row["outreach_locked_at"],
                        "last_inbound_at": _parse_timestamp(row["last_inbound_at"]),
                    }
                )

        # Legacy fallback: customers from the old Baileys path only have
        # inbound history in `messages`. The later of the two dates wins.
        if _table_exists(connection, "messages"):
            by_chat_id = {
                snapshot["chat_id"]: snapshot for snapshot in snapshots.values()
            }

            # Timestamps are parsed in Python because stored formats vary
            # (ISO with offset, trailing Z, or epoch seconds), so a SQL MAX()
            # on the text column would not be reliable.
            for row in connection.execute(
                """
                SELECT chat_id, timestamp
                FROM messages
                WHERE direction = 'inbound'
                """
            ).fetchall():
                snapshot = by_chat_id.get(str(row["chat_id"] or "").strip())

                if snapshot is None:
                    continue

                parsed = _parse_timestamp(row["timestamp"])

                if parsed is None:
                    continue

                current = snapshot["last_inbound_at"]

                if current is None or parsed > current:
                    snapshot["last_inbound_at"] = parsed

    return list(snapshots.values())


def record_inbound_activity(
    db_path: Path,
    event: dict[str, Any],
) -> bool:
    """
    Save the timestamp of one normalized inbound Meta event for its chat_id.

    Called by the Meta webhook after the profile update. Only the latest
    timestamp is kept, so duplicate or out-of-order events can't move it
    backwards. Returns True when the stored timestamp changed.
    """
    if str(event.get("direction") or "inbound") != "inbound":
        return False

    chat_id = str(event.get("chat_id") or "").strip()
    received_at = _parse_timestamp(event.get("timestamp"))

    if not chat_id or received_at is None:
        return False

    # Same format for every stored value, so the SQL comparison below is safe.
    received_at_text = received_at.astimezone(timezone.utc).isoformat(timespec="seconds")
    now = datetime.now(timezone.utc).isoformat()

    with closing(sqlite3.connect(Path(db_path))) as connection, connection:
        connection.execute("PRAGMA foreign_keys=ON")
        # Locks the database so two events for the same customer can't race.
        connection.execute("BEGIN IMMEDIATE")

        profile = connection.execute(
            "SELECT id FROM customer_profiles WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()

        if profile is None:
            return False

        existing = connection.execute(
            "SELECT 1 FROM customer_outreach_state WHERE profile_id = ?",
            (profile[0],),
        ).fetchone()

        if existing is None:
            connection.execute(
                """
                INSERT INTO customer_outreach_state (
                    profile_id, last_inbound_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (profile[0], received_at_text, now, now),
            )
            return True

        cursor = connection.execute(
            """
            UPDATE customer_outreach_state
            SET last_inbound_at = ?,
                updated_at = ?
            WHERE profile_id = ?
              AND (last_inbound_at IS NULL OR last_inbound_at < ?)
            """,
            (received_at_text, now, profile[0], received_at_text),
        )

        return cursor.rowcount > 0


def select_outreach_candidates(
    db_path: Path,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """
    Evaluate every stored profile and return one result per profile,
    candidates first. Read-only: no status changes, no messages sent.
    """
    now = _parse_timestamp(now) or datetime.now(timezone.utc)

    results = [
        evaluate_outreach_candidate(snapshot, now)
        for snapshot in load_profile_snapshots(db_path)
    ]

    results.sort(key=lambda result: (not result["is_candidate"], result["chat_id"] or ""))
    return results


def _evaluate_chat(
    db_path: Path,
    chat_id: str,
    now: datetime,
) -> dict[str, Any] | None:
    for snapshot in load_profile_snapshots(db_path):
        if snapshot["chat_id"] == chat_id:
            return evaluate_outreach_candidate(snapshot, now)
    return None


def _operator_action(
    db_path: Path,
    chat_id: str,
    now: datetime | None,
    build_update,
) -> dict[str, Any]:
    """
    Shared transaction for the operator actions. build_update receives the
    customer's current evaluation and returns the columns to set, or raises
    ValueError if the action isn't allowed. Returns the new evaluation.
    """
    chat_id = str(chat_id or "").strip()
    now = _parse_timestamp(now) or datetime.now(timezone.utc)
    now_text = now.astimezone(timezone.utc).isoformat(timespec="seconds")

    if not chat_id:
        raise ValueError("missing_chat_id")

    with closing(sqlite3.connect(Path(db_path))) as connection, connection:
        connection.execute("PRAGMA foreign_keys=ON")
        # Held while we evaluate, so the check and the write see the same data.
        connection.execute("BEGIN IMMEDIATE")

        profile = connection.execute(
            "SELECT id FROM customer_profiles WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
        current = _evaluate_chat(db_path, chat_id, now) if profile else None

        if current is None:
            raise ValueError("profile_not_found")

        updates = build_update(current, now_text)
        updates["updated_at"] = now_text

        existing = connection.execute(
            "SELECT 1 FROM customer_outreach_state WHERE profile_id = ?",
            (profile[0],),
        ).fetchone()

        if existing is None:
            connection.execute(
                """
                INSERT INTO customer_outreach_state (profile_id, created_at, updated_at)
                VALUES (?, ?, ?)
                """,
                (profile[0], now_text, now_text),
            )

        assignments = ", ".join(f"{column} = ?" for column in updates)
        connection.execute(
            f"UPDATE customer_outreach_state SET {assignments} WHERE profile_id = ?",
            (*updates.values(), profile[0]),
        )

    return _evaluate_chat(db_path, chat_id, now)


def approve_outreach_candidate(
    db_path: Path,
    chat_id: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Approve a current candidate for one outreach message."""

    def build_update(current, now_text):
        if not current["is_candidate"]:
            raise ValueError("not_a_candidate")
        return {"operator_approved_at": now_text, "outreach_locked_at": now_text}

    return _operator_action(db_path, chat_id, now, build_update)


def reject_outreach_candidate(
    db_path: Path,
    chat_id: str,
    note: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Exclude a customer from outreach by operator decision. This is not an
    opt-out: do_not_contact is left alone and restore undoes it.
    """
    note = str(note or "").strip() or None

    def build_update(current, now_text):
        return {
            "operator_rejected": 1,
            "operator_rejected_at": now_text,
            "operator_rejection_note": note,
            "operator_approved_at": None,
        }

    return _operator_action(db_path, chat_id, now, build_update)


def restore_outreach_candidate(
    db_path: Path,
    chat_id: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Clear an operator rejection so the rules decide again."""

    def build_update(current, now_text):
        codes = {reason["code"] for reason in current["exclusion_reasons"]}
        if "OPERATOR_REJECTED" not in codes:
            raise ValueError("not_rejected")
        return {
            "operator_rejected": 0,
            "operator_rejected_at": None,
            "operator_rejection_note": None,
        }

    return _operator_action(db_path, chat_id, now, build_update)


def record_outreach_sent(
    db_path: Path,
    chat_id: str,
    topic: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Record that the operator sent an outreach message to an approved
    candidate. Called by the UI after the regular send succeeds; the approval
    is used up, so the next attempt needs a new one.
    """

    def build_update(current, now_text):
        if not current["operator_approved"]:
            raise ValueError("not_approved")
        return _sent_update(current, now_text, topic)

    return _operator_action(db_path, chat_id, now, build_update)


def _sent_update(current: dict[str, Any], now_text: str, topic: str | None) -> dict[str, Any]:
    return {
        "outreach_attempt_count": current["outreach_attempt_count"] + 1,
        "last_outreach_sent_at": now_text,
        "last_outreach_topic": (
            str(topic or "").strip() or ", ".join(current["topic_tags"]) or None
        ),
        "outreach_status": "CONTACTED",
        "operator_approved_at": None,
    }


# Extra messages right after an outreach message count as the same attempt.
OUTREACH_FOLLOW_UP_WINDOW = timedelta(minutes=15)


def _outreach_send_action(snapshot: dict[str, Any], current: dict[str, Any], now: datetime) -> str:
    """
    How the backend treats a message the operator is about to send to this
    customer: 'outreach', 'follow_up' or 'regular'. Raises ValueError with
    the reason when the send is not allowed.
    """
    last_inbound_at = snapshot["last_inbound_at"]
    # Approvals given before outreach_locked_at existed still count.
    locked_at = _parse_timestamp(
        snapshot.get("outreach_locked_at") or snapshot.get("operator_approved_at")
    )
    sent_at = _parse_timestamp(snapshot.get("last_outreach_sent_at"))

    def after_last_inbound(moment):
        return moment is not None and (last_inbound_at is None or moment > last_inbound_at)

    # Approved since the customer last wrote, or sent outreach they haven't answered.
    locked = after_last_inbound(locked_at)
    awaiting_reply = after_last_inbound(sent_at)
    consent_codes = {
        reason["code"] for reason in current["exclusion_reasons"] if reason["rule"] == 1
    }

    # Once a customer has been part of outreach, an opt-out blocks every message.
    was_in_outreach = locked_at is not None or current["outreach_attempt_count"] > 0
    if was_in_outreach and consent_codes & {"DO_NOT_CONTACT", "OPTED_OUT"}:
        raise ValueError("outreach_customer_opted_out")

    if current["operator_approved"]:
        return "outreach"

    if not locked and not awaiting_reply:
        return "regular"

    # A rejection, review or deletion flag also ends the follow-up window.
    if consent_codes:
        raise ValueError("outreach_approval_expired")

    if awaiting_reply:
        if now - sent_at < OUTREACH_FOLLOW_UP_WINDOW:
            return "follow_up"
        raise ValueError("outreach_awaiting_reply")

    raise ValueError("outreach_approval_expired")


def check_outreach_send(
    db_path: Path,
    chat_id: str,
    now: datetime | None = None,
) -> str:
    """Read-only version of begin_outreach_send(), for paths that can't record."""
    chat_id = str(chat_id or "").strip()
    now = _parse_timestamp(now) or datetime.now(timezone.utc)

    for snapshot in load_profile_snapshots(db_path):
        if snapshot["chat_id"] == chat_id:
            return _outreach_send_action(snapshot, evaluate_outreach_candidate(snapshot, now), now)
    return "regular"


def begin_outreach_send(
    db_path: Path,
    chat_id: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Called by the send routes before a message goes out. Raises ValueError
    if the send is blocked. For an outreach message the attempt is recorded
    here, before sending, so a failed record can never let a second message
    out under the same approval; cancel_outreach_send() undoes it if the
    send fails.
    """
    chat_id = str(chat_id or "").strip()
    now = _parse_timestamp(now) or datetime.now(timezone.utc)
    now_text = now.astimezone(timezone.utc).isoformat(timespec="seconds")

    with closing(sqlite3.connect(Path(db_path))) as connection, connection:
        connection.execute("PRAGMA foreign_keys=ON")
        # Two sends at once can't both use the same approval.
        connection.execute("BEGIN IMMEDIATE")

        snapshot = next(
            (s for s in load_profile_snapshots(db_path) if s["chat_id"] == chat_id), None
        )
        if snapshot is None:
            return {"action": "regular"}

        current = evaluate_outreach_candidate(snapshot, now)
        action = _outreach_send_action(snapshot, current, now)
        if action != "outreach":
            return {"action": action}

        # The approval check above guarantees the outreach row exists.
        updates = _sent_update(current, now_text, None)
        undo = {
            "outreach_attempt_count": current["outreach_attempt_count"],
            "last_outreach_sent_at": snapshot["last_outreach_sent_at"],
            "last_outreach_topic": snapshot["last_outreach_topic"],
            "outreach_status": snapshot["outreach_status"],
            "operator_approved_at": snapshot["operator_approved_at"],
        }
        assignments = ", ".join(f"{column} = ?" for column in updates)
        connection.execute(
            f"UPDATE customer_outreach_state SET {assignments}, updated_at = ? WHERE profile_id = ?",
            (*updates.values(), now_text, snapshot["profile_id"]),
        )

    return {"action": "outreach", "sent_at": now_text, "undo": undo}


def cancel_outreach_send(db_path: Path, chat_id: str, reservation: dict[str, Any]) -> bool:
    """Undo begin_outreach_send() when the message didn't go out."""
    if reservation.get("action") != "outreach":
        return False

    chat_id = str(chat_id or "").strip()
    undo = reservation["undo"]
    assignments = ", ".join(f"{column} = ?" for column in undo)

    with closing(sqlite3.connect(Path(db_path))) as connection, connection:
        # Only if nothing else has recorded a send since.
        cursor = connection.execute(
            f"""
            UPDATE customer_outreach_state SET {assignments}
            WHERE profile_id = (SELECT id FROM customer_profiles WHERE chat_id = ?)
              AND last_outreach_sent_at = ?
            """,
            (*undo.values(), chat_id, reservation["sent_at"]),
        )
        return cursor.rowcount > 0
