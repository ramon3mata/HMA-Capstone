"""
Generate the outreach candidate-selection validation report.

Sends the eight Sprint 2 sample profiles and the realistic Meta scenarios
through the Meta webhook into temporary databases, runs the implemented
candidate-selection logic, compares each actual decision with the expected
one, and writes docs/outreach_candidate_validation.md.

Run from the repository root or the backend directory:
    python3 backend/tests/outreach_validation_report.py

Exit code is 0 when everything passes and 1 otherwise.
"""

from __future__ import annotations

import gc
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from outreach_sample_profiles import (
    META_SCENARIOS,
    NOW,
    SAMPLE_PROFILES,
    compare_with_expected,
    evaluate_meta_scenarios,
    evaluate_sample_profiles,
)

from db import ensure_database  # noqa: E402  (path set by test_outreach_candidates)
from outreach_candidates import (  # noqa: E402
    MAX_INACTIVITY,
    MAX_OUTREACH_ATTEMPTS,
    MIN_INACTIVITY,
    OUTREACH_COOLDOWN,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
REPORT_PATH = REPO_ROOT / "docs" / "outreach_candidate_validation.md"

MISMATCHES = [
    (
        "Interest tag names",
        "Sample tags such as `patient-safety` or `bls-recertification` are "
        "free-text labels. Team B's classifier produces keys such as "
        "`training.subject.patient_safety`, and most sample tags have no "
        "classifier equivalent.",
        "Sample tags are stored directly as active interest rows. Rule 5 only "
        "needs a non-generic active interest, so decisions are unaffected.",
    ),
    (
        "UNKNOWN category",
        "Profile 6 lists `['UNKNOWN']` as its category.",
        "The schema only allows Training, Research and Other. UNKNOWN is "
        "represented as a profile with no category row and reported as "
        "`CATEGORY_UNKNOWN`.",
    ),
    (
        "last_interaction_at",
        "Rule 2 is measured against a `last_interaction_at` field.",
        "No such field exists. Inactivity is measured from the Meta timestamp "
        "of the customer's latest inbound message "
        "(`customer_outreach_state.last_inbound_at`), or from the newest inbound "
        "row in the legacy `messages` table, whichever is later. Outbound "
        "messages are ignored.",
    ),
    (
        "Outreach fields",
        "Rules 1 and 3 read `outreach_status`, `outreach_attempt_count`, "
        "`last_outreach_sent_at`, and manual-review / deletion flags.",
        "These live in the new `customer_outreach_state` table. A profile with "
        "no row is treated as ELIGIBLE with 0 attempts.",
    ),
    (
        "Two opt-out signals",
        "Rule 1 names one opt-out signal, `outreach_status = OPTED_OUT`; "
        "Profile 5 uses it.",
        "Team B's classifier records a \"STOP\" message as "
        "`customer_profiles.do_not_contact`, so that column also excludes a "
        "profile (`DO_NOT_CONTACT`). Profile 5 is seeded exactly as in Sprint 2 "
        "(OPTED_OUT only); unit tests cover `do_not_contact` separately.",
    ),
    (
        "Reply ends the sequence",
        "A reply switches the status to ENGAGED and ends the sequence; Sprint 2 "
        "does not say whether a new sequence may start later.",
        "ENGAGED profiles stay excluded. A reply after the last outreach also "
        "excludes the profile while a sequence is running (CONTACTED / "
        "IN_COOLDOWN). If an operator resets the profile to ELIGIBLE, it can "
        "qualify again once it has been inactive for 90 days.",
    ),
    (
        "Profile 6 primary factor",
        "The Sprint 2 summary table names \"Lacks topic clarity / empty tags\" "
        "(Rule 5) as the primary factor; the justification cites Rules 4 and 5.",
        "Both rules fail and both are reported. Because reasons are listed in "
        "rule order, the first (primary) reason shown is Rule 4 "
        "(`CATEGORY_UNKNOWN`). The decision is the same.",
    ),
    (
        "CONTACTED follow-ups",
        "The Sprint 2 state table lists ELIGIBLE and IN_COOLDOWN as the states "
        "detection starts from; CONTACTED moves to IN_COOLDOWN after 7 days "
        "without a reply.",
        "Nothing performs that transition yet, so a CONTACTED profile with fewer "
        "than 3 attempts and at least 7 days since the last send is treated as "
        "eligible for its next follow-up. Profile 8 (3 days) is excluded as "
        "expected.",
    ),
    (
        "Operator rejection",
        "The Sprint 2 state table maps operator rejection to IN_COOLDOWN or "
        "OPTED_OUT.",
        "Per the Sprint 3 criterion that rejection stay separate from customer "
        "opt-out, rejection is a separate `operator_rejected` flag with its own "
        "`OPERATOR_REJECTED` code. It never sets `do_not_contact` or OPTED_OUT "
        "and lasts until an operator clears it. No sample profile covers it; "
        "unit tests do.",
    ),
    (
        "Move to PENDING_APPROVAL",
        "Sprint 2 says a qualifying contact is moved to PENDING_APPROVAL and a "
        "draft is created.",
        "Sprint 3 scope is eligibility only. Selection is read-only and reports "
        "`proposed_outreach_status = PENDING_APPROVAL`; no status is written, no "
        "draft is created, and nothing is sent.",
    ),
]

# Sprint 4: what changed when moving from the Baileys path to the Meta webhook.
MIGRATION_CHANGES = [
    (
        "Inactivity source",
        "Newest inbound row in `messages`, written by the old Baileys webhook "
        "in the Windows-client `main.py`.",
        "The Meta webhook doesn't store messages. It now calls "
        "`record_inbound_activity()`, which saves the event's own Meta "
        "timestamp in `customer_outreach_state.last_inbound_at`. `messages` is "
        "still read for legacy customers; the later date wins.",
        "Same decisions (samples 1-8, M1-M11).",
    ),
    (
        "Webhook hook",
        "None.",
        "`backend/meta_whatsapp_webhook.py` calls `record_inbound_activity()` "
        "right after the profile update, inside the same `try`. If recording "
        "fails, the webhook returns 500, the same as a profile failure.",
        "One call added to the Meta webhook.",
    ),
    (
        "Repeated or late events",
        "Not a concern with the old path.",
        "Only the latest timestamp is kept, so a duplicate or out-of-order Meta "
        "delivery can't move inactivity backwards.",
        "Covered by M6 and M7.",
    ),
    (
        "Legacy chat_ids",
        "Profiles keyed by `<number>@c.us` or `@s.whatsapp.net`.",
        "The Meta normalizer keeps an existing legacy chat_id, so the Meta "
        "timestamp and the old `messages` history land on the same profile.",
        "Covered by M8 and M9.",
    ),
    (
        "Sample identities",
        "Samples stored directly as `fictional_user_101` to `fictional_user_108`.",
        "Meta only accepts digit-only wa_ids, so each sample is sent with a "
        "synthetic wa_id (`1555010101` to `1555010108`). The anon_user labels "
        "are kept in this report.",
        "None on decisions.",
    ),
    (
        "Sample inbound message",
        "Inserted straight into `messages`.",
        "Sent through the real webhook as a Meta event. The texts used "
        "(\"Thank you\", \"Info?\", \"Gracias\") classify to nothing, so each "
        "profile keeps exactly its Sprint 2 tags.",
        "None on decisions.",
    ),
    (
        "Existing databases",
        "No `last_inbound_at` column.",
        "`ensure_database()` adds the column. Until then, selection still works "
        "using the legacy `messages` history.",
        "No migration step needed.",
    ),
    (
        "Tests",
        "Inbound activity seeded as `messages` rows.",
        "Seeded through `record_inbound_activity()` like the webhook does. Two "
        "tests now use legacy inbound on purpose: the \"no outreach row\" test "
        "(recording a Meta event creates the row) and the unknown-status test "
        "(so it fails on the status check, not on a duplicate row).",
        "Test behavior unchanged.",
    ),
]


def _steps_summary(scenario: dict) -> str:
    parts = []
    for step in scenario["steps"]:
        if step[0] == "meta":
            parts.append(f"Meta {step[1]}d")
        elif step[0] == "legacy":
            parts.append(f"legacy {step[1]}d")
        else:
            parts.append(f"outreach {step[1]['status']}")
    return ", ".join(parts)


def run_validation() -> tuple[list[dict], list[dict]]:
    with tempfile.TemporaryDirectory(
        prefix="teamb-outreach-report-", ignore_cleanup_errors=True
    ) as tmp:
        sample_db = Path(tmp) / "samples.sqlite3"
        ensure_database(sample_db)
        sample_results = evaluate_sample_profiles(sample_db, NOW)

        meta_db = Path(tmp) / "meta_scenarios.sqlite3"
        ensure_database(meta_db)
        meta_results = evaluate_meta_scenarios(meta_db, NOW)
        gc.collect()

    samples = [
        compare_with_expected(sample, sample_results[sample["chat_id"]])
        for sample in SAMPLE_PROFILES
    ]
    scenarios = [
        compare_with_expected(scenario, meta_results[scenario["chat_id"]])
        for scenario in META_SCENARIOS
    ]
    return samples, scenarios


def _yes_no(flag: bool) -> str:
    return "PASS" if flag else "FAIL"


def _codes(c: dict) -> str:
    return ", ".join(f"`{code}`" for code in c["actual_codes"]) or "-"


def _rules(c: dict) -> str:
    return ", ".join(str(rule) for rule in c["result"]["failed_rules"]) or "-"


def build_report(comparisons: list[dict], scenarios: list[dict]) -> str:
    passed = sum(1 for c in comparisons if c["passed"])
    total = len(comparisons)
    scenarios_passed = sum(1 for c in scenarios if c["passed"])
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines = [
        "# Outreach Candidate Selection - Sample Profile Validation",
        "",
        "The eight Sprint 2 sample profiles were stored in a temporary database "
        "using the real `ensure_database()` schema and evaluated with "
        "`select_outreach_candidates()` from "
        "`apps/windows-client/backend/outreach_candidates.py`. A profile passes "
        "only when the YES/NO decision, the failing rule numbers, and the "
        "exclusion codes all match the Sprint 2 expectation.",
        "",
        "Since Sprint 4, each sample's last inbound message is sent as a "
        "simulated Meta event through the real Meta webhook handler "
        "(`backend/meta_whatsapp_webhook.py`) instead of being written to the "
        "old `messages` table. A second set of realistic scenarios is built "
        "entirely through the webhook from customer-style messages.",
        "",
        f"- **Sample profiles: {passed}/{total} passed.**",
        f"- **Meta event scenarios: {scenarios_passed}/{len(scenarios)} passed.**",
        f"- Evaluation date (fixed, so day offsets are reproducible): "
        f"{NOW.strftime('%Y-%m-%d %H:%M UTC')}",
        f"- Report generated: {generated}",
        f"- Thresholds: minimum inactivity {MIN_INACTIVITY.days} days, maximum "
        f"{MAX_INACTIVITY.days} days, cooldown {OUTREACH_COOLDOWN.days} days, "
        f"attempt cap {MAX_OUTREACH_ATTEMPTS}.",
        "",
        "## Results",
        "",
        "| # | chat_id | Meta chat_id | Categories | Days inactive | Attempts | Status | "
        "Expected | Actual | Failed rules | Exclusion codes | Result |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    for c in comparisons:
        sample = c["sample"]
        result = c["result"]
        lines.append(
            f"| {sample['id']} | `{sample['chat_id']}` | `{result['chat_id']}` | "
            f"{', '.join(sample['categories'])} | {sample['days_inactive']} | "
            f"{sample['attempt_count']} | {sample['outreach_status']} | "
            f"{c['expected']} | {c['actual']} | {_rules(c)} | {_codes(c)} | "
            f"**{_yes_no(c['passed'])}** |"
        )

    lines += ["", "## Profile details", ""]

    for c in comparisons:
        sample = c["sample"]
        result = c["result"]
        lines += [
            f"### Profile {sample['id']}: {sample['title']} (`{sample['chat_id']}`)",
            "",
            f"- Behavior verified: {sample['behavior']}",
            f"- Sprint 2 primary factor: {sample['primary_factor']}",
            f"- Expected: **{c['expected']}**"
            + (
                f" (rules {', '.join(map(str, sample['expected_failed_rules']))})"
                if sample["expected_failed_rules"]
                else ""
            ),
            f"- Actual: **{c['actual']}**, {result['primary_reason']}",
        ]

        reasons = result["qualification_reasons"] or result["exclusion_reasons"]
        label = "Qualification reasons" if result["is_candidate"] else "Exclusion reasons"
        lines.append(f"- {label}:")
        for reason in reasons:
            lines.append(
                f"  - Rule {reason['rule']} ({reason['rule_name']}), "
                f"`{reason['code']}`: {reason['message']}"
            )

        lines += [
            f"- Decision match: {_yes_no(c['decision_matches'])}; "
            f"rule match: {_yes_no(c['rules_match'])}; "
            f"code match: {_yes_no(c['codes_match'])}",
            f"- **Result: {_yes_no(c['passed'])}**",
            "",
        ]

    lines += [
        "## Meta event scenarios",
        "",
        "Built only through the Meta webhook (normalize, classify, update the "
        "profile, record the inbound timestamp), all in one shared database. "
        "\"Legacy\" steps recreate what the old Baileys path left behind. "
        "\"Outreach\" steps set the outreach state directly, since nothing in "
        "the app writes it yet.",
        "",
        "| ID | Scenario | chat_id | Steps | Verifies | Expected | Actual | "
        "Failed rules | Exclusion codes | Result |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]

    for c in scenarios:
        scenario = c["sample"]
        lines.append(
            f"| {scenario['id']} | {scenario['title']} | `{c['result']['chat_id']}` | "
            f"{_steps_summary(scenario)} | {scenario['verifies']} | "
            f"{c['expected']} | {c['actual']} | {_rules(c)} | {_codes(c)} | "
            f"**{_yes_no(c['passed'])}** |"
        )

    lines += [
        "",
        "## Sprint 4 architecture migration: differences and regressions",
        "",
    ]

    if passed == total and scenarios_passed == len(scenarios):
        lines += [
            "**No regressions found.** All eight sample profiles give the same "
            "decision, failing rules, and exclusion codes as before the "
            "migration, and every Meta scenario matches its expected result.",
            "",
        ]
    else:
        lines += [
            "**Regressions found:** see the FAIL rows in the tables above.",
            "",
        ]

    lines += ["| Area | Before (Baileys path) | Now (Meta webhook) | Effect |", "|---|---|---|---|"]
    for area, before, now, effect in MIGRATION_CHANGES:
        lines.append(f"| {area} | {before} | {now} | {effect} |")

    lines += [
        "",
        "## Mismatches between Sprint 2 rules and implementation",
        "",
    ]

    failed = [c for c in comparisons if not c["passed"]]
    if failed:
        lines += ["**Decision mismatches found:**", ""]
        for c in failed:
            lines.append(
                f"- Profile {c['sample']['id']} (`{c['sample']['chat_id']}`): expected "
                f"{c['expected']} {c['sample']['expected_codes']}, actual "
                f"{c['actual']} {c['actual_codes']}."
            )
        lines.append("")
    else:
        lines += [
            "No decision mismatches: every sample profile produced the decision "
            "Sprint 2 expects. The differences below are in how the rules are "
            "represented or applied; none changes a sample's decision.",
            "",
        ]

    lines += ["| Topic | Sprint 2 rules | Implementation |", "|---|---|---|"]
    for topic, spec, implementation in MISMATCHES:
        lines.append(f"| {topic} | {spec} | {implementation} |")

    lines += [
        "",
        "## How to reproduce",
        "",
        "```bash",
        "cd ~/outlook-ai/backend",
        'python3 -m unittest discover -s tests -p "test_*outreach*.py" -v',
        "python3 tests/outreach_validation_report.py",
        "```",
        "",
        "Raw test output from the run that produced this report: "
        "`docs/outreach-validation-run.txt`.",
        "",
    ]

    return "\n".join(lines)


def main() -> int:
    comparisons, scenarios = run_validation()
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(build_report(comparisons, scenarios), encoding="utf-8")

    for c in comparisons:
        print(
            f"{_yes_no(c['passed'])}  {c['sample']['chat_id']}  "
            f"expected={c['expected']} actual={c['actual']} codes={c['actual_codes']}"
        )
    for c in scenarios:
        print(
            f"{_yes_no(c['passed'])}  {c['sample']['id']} {c['result']['chat_id']}  "
            f"expected={c['expected']} actual={c['actual']} codes={c['actual_codes']}"
        )

    passed = sum(1 for c in comparisons if c["passed"])
    scenarios_passed = sum(1 for c in scenarios if c["passed"])
    print(
        f"\nSample profiles: {passed}/{len(comparisons)} passed. "
        f"Meta scenarios: {scenarios_passed}/{len(scenarios)} passed. Report written to "
        f"{REPORT_PATH.relative_to(REPO_ROOT).as_posix()}"
    )
    all_passed = passed == len(comparisons) and scenarios_passed == len(scenarios)
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
