"""
Team B outreach candidate selection tests (Sprint 3, adapted in Sprint 4).

Covers the acceptance criteria for "Implement Initial Outreach Candidate
Selection Logic": every Sprint 2 rule, its boundaries, the reasons reported
for each decision, operator rejection vs. customer opt-out, and the
guarantee that selection is read-only and sends nothing.

Sprint 4: inbound activity is recorded the way the Meta webhook records it
(record_inbound_activity). The legacy `messages` table is still covered as
a fallback for customers from the old Baileys path.

Every test uses its own temporary database built with the real
ensure_database() schema. The real project database is never opened.

Run from the backend directory:
    cd ~/outlook-ai/backend
    python3 -m unittest discover -s tests -p "test_outreach_candidates.py" -v
"""

import ast
import gc
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Point the app's default data directory at a temp folder before importing
# db.py, so nothing can be created in the real data directory by accident.
_SAFE_DATA_DIR = tempfile.mkdtemp(prefix="teamb-outreach-tests-")
os.environ["VALENTINA_DATA_DIR"] = _SAFE_DATA_DIR

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CLIENT_BACKEND = _REPO_ROOT / "apps" / "windows-client" / "backend"
_SPARK_BACKEND = _REPO_ROOT / "backend"

for _path in (_CLIENT_BACKEND, _SPARK_BACKEND):
    if str(_path) not in sys.path:
        sys.path.append(str(_path))

from db import apply_customer_profile_update, ensure_database  # noqa: E402
from outreach_candidates import (  # noqa: E402
    evaluate_outreach_candidate,
    load_profile_snapshots,
    record_inbound_activity,
    select_outreach_candidates,
)
from profile_classifier import classify_profile_text  # noqa: E402


NOW = datetime(2026, 10, 18, 12, 0, 0, tzinfo=timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def seed_profile(
    db_path: Path,
    chat_id: str,
    *,
    categories=("Training",),
    interests=(("training.subject.patient_safety", "Training"),),
    inactive_interests=(),
    programs=(),
    do_not_contact=False,
    last_inbound_days_ago: int | None = 150,
    legacy_inbound=False,
    outreach=None,
    now: datetime = NOW,
) -> int:
    """
    Insert one profile into a database already created by ensure_database().

    `interests` are (interest_key, category) pairs stored as active rows.
    `last_inbound_days_ago` records one inbound Meta event that many days
    before `now`, the same way the webhook does (None means no inbound
    activity). With `legacy_inbound=True` it is stored as an old-style row in
    `messages` instead. `outreach` is an optional dict of
    customer_outreach_state columns; when omitted no outreach row is created.
    """
    stamp = now.isoformat()

    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys=ON")

        cursor = connection.execute(
            """
            INSERT INTO customer_profiles (
                chat_id, categories, interests, do_not_contact,
                created_at, updated_at
            )
            VALUES (?, '[]', '[]', ?, ?, ?)
            """,
            (chat_id, 1 if do_not_contact else 0, stamp, stamp),
        )
        assert cursor.lastrowid is not None
        profile_id = cursor.lastrowid

        for category in categories:
            connection.execute(
                """
                INSERT INTO customer_profile_categories (
                    profile_id, category, first_seen_at, last_seen_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (profile_id, category, stamp, stamp),
            )

        for status, rows in (("active", interests), ("inactive", inactive_interests)):
            for key, category in rows:
                connection.execute(
                    """
                    INSERT INTO customer_profile_interests (
                        profile_id, interest_key, interest_label, category,
                        status, first_seen_at, last_seen_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (profile_id, key, key, category, status, stamp, stamp, stamp),
                )

        for program_key in programs:
            connection.execute(
                """
                INSERT INTO customer_profile_program_interests (
                    profile_id, program_key, program_name, status,
                    first_seen_at, last_seen_at, updated_at
                )
                VALUES (?, ?, ?, 'active', ?, ?, ?)
                """,
                (profile_id, program_key, program_key, stamp, stamp, stamp),
            )

        inbound_at = (
            now - timedelta(days=last_inbound_days_ago)
            if last_inbound_days_ago is not None
            else None
        )

        if inbound_at is not None and legacy_inbound:
            connection.execute(
                """
                INSERT INTO messages (
                    chat_id, chat_name, sender_name, message, timestamp,
                    status, direction, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'sent', 'inbound', ?)
                """,
                (chat_id, chat_id, chat_id, "invented inbound message",
                 inbound_at.isoformat(), inbound_at.isoformat()),
            )

        if outreach is not None:
            last_sent_days_ago = outreach.get("last_sent_days_ago")
            last_sent_at = (
                now - timedelta(days=last_sent_days_ago)
                if last_sent_days_ago is not None
                else None
            )
            connection.execute(
                """
                INSERT INTO customer_outreach_state (
                    profile_id, outreach_status, outreach_attempt_count,
                    last_outreach_sent_at, last_outreach_topic,
                    manual_review, flagged_for_deletion, operator_rejected,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    outreach.get("status", "ELIGIBLE"),
                    outreach.get("attempt_count", 0),
                    _iso(last_sent_at),
                    outreach.get("topic"),
                    1 if outreach.get("manual_review") else 0,
                    1 if outreach.get("flagged_for_deletion") else 0,
                    1 if outreach.get("operator_rejected") else 0,
                    stamp,
                    stamp,
                ),
            )

    # Recorded after the inserts above are committed, like the webhook does
    # after the profile update.
    if inbound_at is not None and not legacy_inbound:
        record_inbound_activity(db_path, meta_event(chat_id, inbound_at))

    return profile_id


def meta_event(chat_id: str, timestamp: datetime) -> dict:
    """A normalized inbound event, shaped like normalize_meta_event() output."""
    return {
        "chat_id": chat_id,
        "customer_id": chat_id.split("@")[0],
        "message": "invented inbound message",
        "timestamp": timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "whatsapp_message_id": f"wamid.test-{chat_id}-{int(timestamp.timestamp())}",
        "direction": "inbound",
    }


def _dump(db_path: Path) -> list[str]:
    with closing(sqlite3.connect(db_path)) as connection, connection:
        return list(connection.iterdump())


class OutreachCandidateTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(
            prefix="teamb-outreach-", ignore_cleanup_errors=True
        )
        self.db_path = Path(self._tmp.name) / "valentina.sqlite3"
        ensure_database(self.db_path)

    def tearDown(self):
        # db._connect() leaves connections to be closed by the garbage
        # collector; on Windows the file cannot be removed while one is open.
        gc.collect()
        self._tmp.cleanup()

    def evaluate(self, chat_id: str = "c1", **kwargs) -> dict:
        seed_profile(self.db_path, chat_id, **kwargs)
        results = {r["chat_id"]: r for r in select_outreach_candidates(self.db_path, now=NOW)}
        return results[chat_id]

    def assertCandidate(self, result: dict):
        self.assertTrue(result["is_candidate"], result["exclusion_reasons"])
        self.assertEqual(result["decision"], "CANDIDATE")
        self.assertEqual(result["exclusion_reasons"], [])
        self.assertEqual(result["proposed_outreach_status"], "PENDING_APPROVAL")

    def assertExcludedBy(self, result: dict, code: str):
        self.assertFalse(result["is_candidate"])
        self.assertEqual(result["decision"], "NOT_CANDIDATE")
        self.assertIsNone(result["proposed_outreach_status"])
        codes = [reason["code"] for reason in result["exclusion_reasons"]]
        self.assertIn(code, codes)


class CategoryQualificationTests(OutreachCandidateTestCase):
    def test_training_profile_qualifies(self):
        result = self.evaluate(categories=("Training",))
        self.assertCandidate(result)
        self.assertEqual(result["eligible_categories"], ["Training"])

    def test_research_profile_qualifies(self):
        result = self.evaluate(
            categories=("Research",),
            interests=(("research.survey_instrument", "Research"),),
        )
        self.assertCandidate(result)
        self.assertEqual(result["eligible_categories"], ["Research"])

    def test_training_and_research_profile_qualifies(self):
        result = self.evaluate(
            categories=("Training", "Research"),
            interests=(
                ("training.subject.hospital_management", "Training"),
                ("research.survey_instrument", "Research"),
            ),
        )
        self.assertCandidate(result)
        self.assertEqual(result["eligible_categories"], ["Research", "Training"])
        self.assertEqual(len(result["topic_tags"]), 2)

    def test_profile_without_category_is_excluded(self):
        result = self.evaluate(categories=())
        self.assertExcludedBy(result, "CATEGORY_UNKNOWN")

    def test_other_only_profile_is_excluded(self):
        result = self.evaluate(
            categories=("Other",),
            interests=(("other.vendor", "Other"),),
        )
        self.assertExcludedBy(result, "CATEGORY_OTHER")

    def test_other_plus_training_profile_is_excluded(self):
        result = self.evaluate(categories=("Training", "Other"))
        self.assertExcludedBy(result, "CATEGORY_OTHER")


class ConsentTests(OutreachCandidateTestCase):
    def test_do_not_contact_profile_is_excluded(self):
        result = self.evaluate(do_not_contact=True)
        self.assertExcludedBy(result, "DO_NOT_CONTACT")
        self.assertEqual(result["failed_rules"], [1])

    def test_do_not_contact_from_real_classifier_is_excluded(self):
        seed_profile(self.db_path, "c-stop")
        classification = classify_profile_text("Please stop contacting me")
        self.assertTrue(classification["do_not_contact"])
        apply_customer_profile_update(self.db_path, "c-stop", classification)

        result = select_outreach_candidates(self.db_path, now=NOW)[0]
        self.assertExcludedBy(result, "DO_NOT_CONTACT")

    def test_opted_out_status_is_excluded(self):
        result = self.evaluate(outreach={"status": "OPTED_OUT"})
        self.assertExcludedBy(result, "OPTED_OUT")

    def test_manual_review_flag_is_excluded(self):
        result = self.evaluate(outreach={"manual_review": True})
        self.assertExcludedBy(result, "MANUAL_REVIEW")

    def test_flagged_for_deletion_is_excluded(self):
        result = self.evaluate(outreach={"flagged_for_deletion": True})
        self.assertExcludedBy(result, "FLAGGED_FOR_DELETION")


class OperatorRejectionTests(OutreachCandidateTestCase):
    def test_operator_rejection_has_its_own_reason(self):
        result = self.evaluate(outreach={"operator_rejected": True})
        self.assertExcludedBy(result, "OPERATOR_REJECTED")
        codes = {reason["code"] for reason in result["exclusion_reasons"]}
        self.assertNotIn("DO_NOT_CONTACT", codes)
        self.assertNotIn("OPTED_OUT", codes)

    def test_operator_rejection_does_not_mark_customer_opted_out(self):
        self.evaluate(outreach={"operator_rejected": True})
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            do_not_contact = connection.execute(
                "SELECT do_not_contact FROM customer_profiles WHERE chat_id = 'c1'"
            ).fetchone()[0]
            status = connection.execute(
                "SELECT outreach_status FROM customer_outreach_state"
            ).fetchone()[0]
        self.assertEqual(do_not_contact, 0)
        self.assertEqual(status, "ELIGIBLE")

    def test_cleared_operator_rejection_qualifies_again(self):
        self.evaluate(outreach={"operator_rejected": True})
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            connection.execute("UPDATE customer_outreach_state SET operator_rejected = 0")
        result = select_outreach_candidates(self.db_path, now=NOW)[0]
        self.assertCandidate(result)


class InactivityWindowTests(OutreachCandidateTestCase):
    def test_too_recent_contact_is_excluded(self):
        result = self.evaluate(last_inbound_days_ago=21)
        self.assertExcludedBy(result, "TOO_RECENT")

    def test_89_days_is_excluded(self):
        self.assertExcludedBy(self.evaluate(last_inbound_days_ago=89), "TOO_RECENT")

    def test_exactly_90_days_qualifies(self):
        self.assertCandidate(self.evaluate(last_inbound_days_ago=90))

    def test_exactly_1095_days_qualifies(self):
        self.assertCandidate(self.evaluate(last_inbound_days_ago=1095))

    def test_1096_days_is_excluded(self):
        self.assertExcludedBy(self.evaluate(last_inbound_days_ago=1096), "STALE")

    def test_stale_contact_is_excluded(self):
        self.assertExcludedBy(self.evaluate(last_inbound_days_ago=1280), "STALE")

    def test_no_inbound_history_is_excluded(self):
        result = self.evaluate(last_inbound_days_ago=None)
        self.assertExcludedBy(result, "NO_INTERACTION_HISTORY")

    def test_latest_inbound_message_is_used(self):
        seed_profile(self.db_path, "c1", last_inbound_days_ago=400)
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            recent = (NOW - timedelta(days=10)).isoformat()
            connection.execute(
                """
                INSERT INTO messages (chat_id, chat_name, sender_name, message,
                    timestamp, status, direction, created_at)
                VALUES ('c1', 'c1', 'c1', 'newer', ?, 'sent', 'inbound', ?)
                """,
                (recent, recent),
            )
        result = select_outreach_candidates(self.db_path, now=NOW)[0]
        self.assertExcludedBy(result, "TOO_RECENT")
        self.assertEqual(result["days_inactive"], 10)

    def test_outbound_messages_do_not_count_as_interaction(self):
        seed_profile(self.db_path, "c1", last_inbound_days_ago=150)
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            recent = (NOW - timedelta(days=2)).isoformat()
            connection.execute(
                """
                INSERT INTO messages (chat_id, chat_name, sender_name, message,
                    timestamp, status, direction, created_at)
                VALUES ('c1', 'c1', 'HMA', 'reply', ?, 'sent', 'outbound', ?)
                """,
                (recent, recent),
            )
        self.assertCandidate(select_outreach_candidates(self.db_path, now=NOW)[0])

    def test_epoch_and_zulu_timestamps_are_parsed(self):
        seed_profile(self.db_path, "c-epoch", last_inbound_days_ago=None)
        seed_profile(self.db_path, "c-zulu", last_inbound_days_ago=None)
        epoch = str(int((NOW - timedelta(days=120)).timestamp()))
        zulu = (NOW - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            for chat_id, stamp in (("c-epoch", epoch), ("c-zulu", zulu)):
                connection.execute(
                    """
                    INSERT INTO messages (chat_id, chat_name, sender_name, message,
                        timestamp, status, direction, created_at)
                    VALUES (?, ?, ?, 'hi', ?, 'sent', 'inbound', ?)
                    """,
                    (chat_id, chat_id, chat_id, stamp, NOW.isoformat()),
                )
        results = {r["chat_id"]: r for r in select_outreach_candidates(self.db_path, now=NOW)}
        self.assertEqual(results["c-epoch"]["days_inactive"], 120)
        self.assertEqual(results["c-zulu"]["days_inactive"], 30)


class InboundActivityTests(OutreachCandidateTestCase):
    def _record(self, chat_id: str, days_ago: int) -> bool:
        return record_inbound_activity(
            self.db_path, meta_event(chat_id, NOW - timedelta(days=days_ago))
        )

    def _stored(self, chat_id: str = "c1"):
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            return connection.execute(
                """
                SELECT s.last_inbound_at, s.outreach_status, s.outreach_attempt_count
                FROM customer_outreach_state AS s
                JOIN customer_profiles AS p ON p.id = s.profile_id
                WHERE p.chat_id = ?
                """,
                (chat_id,),
            ).fetchone()

    def test_meta_event_timestamp_drives_inactivity(self):
        seed_profile(self.db_path, "c1", last_inbound_days_ago=None)
        self.assertTrue(self._record("c1", 120))
        result = select_outreach_candidates(self.db_path, now=NOW)[0]
        self.assertCandidate(result)
        self.assertEqual(result["days_inactive"], 120)

    def test_newer_event_replaces_older_one(self):
        seed_profile(self.db_path, "c1", last_inbound_days_ago=200)
        self.assertTrue(self._record("c1", 10))
        result = select_outreach_candidates(self.db_path, now=NOW)[0]
        self.assertExcludedBy(result, "TOO_RECENT")
        self.assertEqual(result["days_inactive"], 10)

    def test_out_of_order_event_does_not_move_activity_back(self):
        seed_profile(self.db_path, "c1", last_inbound_days_ago=10)
        self.assertFalse(self._record("c1", 200))
        self.assertEqual(
            select_outreach_candidates(self.db_path, now=NOW)[0]["days_inactive"], 10
        )

    def test_duplicate_event_changes_nothing(self):
        seed_profile(self.db_path, "c1", last_inbound_days_ago=120)
        before = _dump(self.db_path)
        self.assertFalse(self._record("c1", 120))
        self.assertEqual(_dump(self.db_path), before)

    def test_meta_event_newer_than_legacy_message_wins(self):
        seed_profile(self.db_path, "c1", last_inbound_days_ago=200, legacy_inbound=True)
        self._record("c1", 20)
        result = select_outreach_candidates(self.db_path, now=NOW)[0]
        self.assertEqual(result["days_inactive"], 20)

    def test_event_for_unknown_chat_id_is_ignored(self):
        self.assertFalse(self._record("not-a-profile", 120))
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            rows = connection.execute("SELECT COUNT(*) FROM customer_outreach_state").fetchone()[0]
        self.assertEqual(rows, 0)

    def test_outbound_or_undated_event_is_ignored(self):
        seed_profile(self.db_path, "c1", last_inbound_days_ago=None)
        event = meta_event("c1", NOW - timedelta(days=120))
        self.assertFalse(record_inbound_activity(self.db_path, dict(event, direction="outbound")))
        self.assertFalse(record_inbound_activity(self.db_path, dict(event, timestamp="not a date")))
        self.assertIsNone(self._stored())

    def test_recording_keeps_existing_outreach_state(self):
        seed_profile(
            self.db_path,
            "c1",
            last_inbound_days_ago=None,
            outreach={"status": "CONTACTED", "attempt_count": 1, "last_sent_days_ago": 30},
        )
        self._record("c1", 20)
        last_inbound_at, status, attempts = self._stored()
        self.assertEqual((status, attempts), ("CONTACTED", 1))
        self.assertEqual(last_inbound_at, (NOW - timedelta(days=20)).isoformat())
        # A reply after the outreach ends the sequence.
        result = select_outreach_candidates(self.db_path, now=NOW)[0]
        self.assertExcludedBy(result, "CUSTOMER_ENGAGED")

    def test_sprint3_database_without_new_column_still_works(self):
        seed_profile(self.db_path, "c1", legacy_inbound=True, outreach={"status": "ELIGIBLE"})
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            connection.execute("ALTER TABLE customer_outreach_state DROP COLUMN last_inbound_at")

        self.assertCandidate(select_outreach_candidates(self.db_path, now=NOW)[0])

        ensure_database(self.db_path)
        self.assertTrue(self._record("c1", 100))
        self.assertEqual(
            select_outreach_candidates(self.db_path, now=NOW)[0]["days_inactive"], 100
        )


class TopicClarityTests(OutreachCandidateTestCase):
    def test_profile_without_interests_is_excluded(self):
        result = self.evaluate(interests=())
        self.assertExcludedBy(result, "INSUFFICIENT_TOPIC_CLARITY")

    def test_generic_interest_only_is_excluded(self):
        result = self.evaluate(
            interests=(("training.prices_financial_options", "Training"),)
        )
        self.assertExcludedBy(result, "INSUFFICIENT_TOPIC_CLARITY")

    def test_price_question_from_real_classifier_is_excluded(self):
        seed_profile(self.db_path, "c-price", interests=())
        classification = classify_profile_text("How much does the training program cost?")
        apply_customer_profile_update(self.db_path, "c-price", classification)

        snapshot = load_profile_snapshots(self.db_path)[0]
        self.assertTrue(snapshot["interests"], "classifier should store a generic interest")

        result = select_outreach_candidates(self.db_path, now=NOW)[0]
        self.assertExcludedBy(result, "INSUFFICIENT_TOPIC_CLARITY")

    def test_concrete_topic_from_real_classifier_qualifies(self):
        seed_profile(self.db_path, "c-topic", categories=(), interests=())
        classification = classify_profile_text(
            "Please provide patient safety training details"
        )
        apply_customer_profile_update(self.db_path, "c-topic", classification)

        result = select_outreach_candidates(self.db_path, now=NOW)[0]
        self.assertCandidate(result)
        self.assertIn("training.subject.patient_safety", result["topic_tags"])

    def test_inactive_interest_does_not_count(self):
        result = self.evaluate(
            interests=(),
            inactive_interests=(("training.subject.leadership", "Training"),),
        )
        self.assertExcludedBy(result, "INSUFFICIENT_TOPIC_CLARITY")

    def test_program_interest_counts_as_topic(self):
        result = self.evaluate(interests=(), programs=("leadership-certificate",))
        self.assertCandidate(result)
        self.assertEqual(result["topic_tags"], ["leadership-certificate"])


class AttemptAndCooldownTests(OutreachCandidateTestCase):
    def test_profile_without_outreach_row_defaults_to_eligible(self):
        # Legacy inbound, because recording a Meta event creates the row.
        result = self.evaluate(outreach=None, legacy_inbound=True)
        self.assertCandidate(result)
        self.assertEqual(result["outreach_status"], "ELIGIBLE")
        self.assertEqual(result["outreach_attempt_count"], 0)

    def test_cooldown_between_attempts_is_respected(self):
        result = self.evaluate(
            outreach={"status": "CONTACTED", "attempt_count": 1, "last_sent_days_ago": 3}
        )
        self.assertExcludedBy(result, "COOLDOWN_ACTIVE")

    def test_follow_up_qualifies_exactly_seven_days_after_last_attempt(self):
        result = self.evaluate(
            outreach={"status": "CONTACTED", "attempt_count": 1, "last_sent_days_ago": 7}
        )
        self.assertCandidate(result)

    def test_third_attempt_is_still_allowed(self):
        result = self.evaluate(
            outreach={"status": "IN_COOLDOWN", "attempt_count": 2, "last_sent_days_ago": 8}
        )
        self.assertCandidate(result)

    def test_attempt_cap_is_respected(self):
        result = self.evaluate(
            outreach={"status": "IN_COOLDOWN", "attempt_count": 3, "last_sent_days_ago": 30}
        )
        self.assertExcludedBy(result, "ATTEMPT_CAP_REACHED")

    def test_engaged_status_is_excluded(self):
        result = self.evaluate(
            outreach={"status": "ENGAGED", "attempt_count": 1, "last_sent_days_ago": 30}
        )
        self.assertExcludedBy(result, "CUSTOMER_ENGAGED")

    def test_reply_after_outreach_is_excluded(self):
        result = self.evaluate(
            last_inbound_days_ago=100,
            outreach={"status": "CONTACTED", "attempt_count": 1, "last_sent_days_ago": 120},
        )
        self.assertExcludedBy(result, "CUSTOMER_ENGAGED")

    def test_reply_during_cooldown_is_excluded(self):
        result = self.evaluate(
            last_inbound_days_ago=100,
            outreach={"status": "IN_COOLDOWN", "attempt_count": 2, "last_sent_days_ago": 110},
        )
        self.assertExcludedBy(result, "CUSTOMER_ENGAGED")

    def test_reset_to_eligible_after_reply_can_qualify_again(self):
        # Customer replied to an earlier sequence, an operator reset the
        # profile to ELIGIBLE, and the customer has now been quiet 120 days.
        result = self.evaluate(
            last_inbound_days_ago=120,
            outreach={"status": "ELIGIBLE", "attempt_count": 0, "last_sent_days_ago": 121},
        )
        self.assertCandidate(result)

    def test_pending_approval_is_not_selected_again(self):
        result = self.evaluate(outreach={"status": "PENDING_APPROVAL"})
        self.assertExcludedBy(result, "ALREADY_PENDING_APPROVAL")


class ReasonReportingTests(OutreachCandidateTestCase):
    def test_candidate_includes_reason_for_every_rule(self):
        result = self.evaluate()
        self.assertCandidate(result)
        self.assertEqual(
            [reason["rule"] for reason in result["qualification_reasons"]],
            [1, 2, 3, 4, 5],
        )
        self.assertTrue(result["primary_reason"].startswith("Qualified"))
        for reason in result["qualification_reasons"]:
            self.assertTrue(reason["message"])

    def test_non_candidate_includes_clear_exclusion_reason(self):
        result = self.evaluate(last_inbound_days_ago=21)
        self.assertEqual(result["qualification_reasons"], [])
        reason = result["exclusion_reasons"][0]
        self.assertEqual(reason["rule"], 2)
        self.assertEqual(reason["rule_name"], "Inactivity window")
        self.assertIn("21 days", reason["message"])
        self.assertEqual(result["primary_reason"], reason["message"])

    def test_all_failing_rules_are_reported(self):
        result = self.evaluate(categories=(), interests=(), last_inbound_days_ago=21)
        self.assertEqual(result["failed_rules"], [2, 4, 5])

    def test_candidates_are_listed_first(self):
        seed_profile(self.db_path, "a-not", last_inbound_days_ago=10)
        seed_profile(self.db_path, "z-yes")
        results = select_outreach_candidates(self.db_path, now=NOW)
        self.assertEqual([r["chat_id"] for r in results], ["z-yes", "a-not"])

    def test_pure_evaluation_accepts_snapshot_dict(self):
        result = evaluate_outreach_candidate(
            {
                "chat_id": "dict-only",
                "categories": ["Research"],
                "interests": [{"key": "safety-culture-survey", "category": "Research"}],
                "last_inbound_at": (NOW - timedelta(days=120)).isoformat(),
            },
            now=NOW,
        )
        self.assertCandidate(result)


class SafetyGuaranteeTests(OutreachCandidateTestCase):
    def test_selection_does_not_modify_database(self):
        seed_profile(self.db_path, "c1")
        seed_profile(self.db_path, "c2", do_not_contact=True)
        seed_profile(self.db_path, "c3", outreach={"status": "CONTACTED",
                                                   "attempt_count": 1,
                                                   "last_sent_days_ago": 10})
        before = _dump(self.db_path)
        select_outreach_candidates(self.db_path, now=NOW)
        self.assertEqual(_dump(self.db_path), before)

    def test_missing_database_is_not_created(self):
        missing = Path(self._tmp.name) / "does-not-exist.sqlite3"
        self.assertEqual(select_outreach_candidates(missing, now=NOW), [])
        self.assertFalse(missing.exists())

    def test_module_has_no_messaging_or_network_imports(self):
        source = (_CLIENT_BACKEND / "outreach_candidates.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertLessEqual(
            imported,
            {"__future__", "contextlib", "datetime", "pathlib", "sqlite3", "typing", "db"},
        )
        for forbidden in ("send_to_bridge", "send_whatsapp", "WHATSAPP_BRIDGE_URL"):
            self.assertNotIn(forbidden, source)

    def test_ensure_database_is_idempotent_with_outreach_table(self):
        seed_profile(self.db_path, "c1", outreach={"status": "CONTACTED", "attempt_count": 1})
        ensure_database(self.db_path)
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(customer_outreach_state)")
            }
            rows = connection.execute("SELECT COUNT(*) FROM customer_outreach_state").fetchone()[0]
        self.assertIn("operator_rejected", columns)
        self.assertIn("outreach_attempt_count", columns)
        self.assertIn("last_inbound_at", columns)
        self.assertEqual(rows, 1)

    def test_outreach_state_rejects_unknown_status(self):
        profile_id = seed_profile(self.db_path, "c1", last_inbound_days_ago=None)
        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    INSERT INTO customer_outreach_state (
                        profile_id, outreach_status, created_at, updated_at
                    )
                    VALUES (?, 'SENT_AUTOMATICALLY', 'x', 'x')
                    """,
                    (profile_id,),
                )


if __name__ == "__main__":
    unittest.main()
