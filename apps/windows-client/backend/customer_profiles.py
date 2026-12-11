"""Read-only operator view of Team B data; never infers affirmative consent."""

import sqlite3
from contextlib import closing
from pathlib import Path

from outreach_candidates import select_outreach_candidates


def get_customer_profile(db_path: Path, chat_id: str) -> dict | None:
    if not chat_id:
        raise ValueError("missing_chat_id")
    if not db_path.exists():
        return None
    with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT id, chat_id, do_not_contact, updated_at FROM customer_profiles WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
        if row is None:
            return None
        profile = dict(row)
        profile["do_not_contact"] = bool(profile["do_not_contact"])
        profile["consent_status"] = "opted_out" if profile["do_not_contact"] else "not_confirmed"
        profile["categories"] = [r[0] for r in conn.execute(
            "SELECT category FROM customer_profile_categories WHERE profile_id = ? ORDER BY category", (row["id"],)
        )]
        profile["interests"] = [dict(r) for r in conn.execute(
            "SELECT interest_key AS key, interest_label AS label, category, status "
            "FROM customer_profile_interests WHERE profile_id = ? ORDER BY interest_label", (row["id"],)
        )]
        profile["programs"] = [dict(r) for r in conn.execute(
            "SELECT program_key AS key, program_name AS name, status "
            "FROM customer_profile_program_interests WHERE profile_id = ? ORDER BY program_name", (row["id"],)
        )]
    profile["outreach"] = next((r for r in select_outreach_candidates(db_path) if r["chat_id"] == chat_id), None)
    if (profile["outreach"] or {}).get("outreach_status") == "OPTED_OUT":
        profile["consent_status"] = "opted_out"
    return profile
