"""Trace one synthetic customer through Team B profiling and Team A memory.

Runs in-process against temporary databases; touches no real data.

Usage (from the repo root):
    python3 backend/tests/s608_same_customer_trace.py
"""
import importlib.util, json, os, sqlite3, sys, tempfile
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
tmp = Path(tempfile.mkdtemp(prefix="s608_"))
os.environ["VALENTINA_DB_PATH"] = str(tmp / "valentina.db")
os.environ["VALENTINA_DATA_DIR"] = str(tmp)
os.environ["CUSTOMER_MEMORY_DB_PATH"] = str(tmp / "feedback.sqlite")
sys.path[:0] = [str(REPO / "backend"), str(REPO / "apps/windows-client/backend")]

import db as team_b_db
import rag_api, rag_service
import main as win_main
from whatsapp_event_normalizer import normalize_meta_event

PROFILE_DB = Path(os.environ["VALENTINA_DB_PATH"])
MEMORY_DB = Path(os.environ["CUSTOMER_MEMORY_DB_PATH"])
patch.object(rag_service, "FEEDBACK_DB_PATH", str(MEMORY_DB)).start()
team_b_db.ensure_database(PROFILE_DB)

WA_ID = "15550100001"
LEGACY_CHAT_ID = f"{WA_ID}@c.us"
TEXT = "Hola, necesito informacion sobre capacitacion en liderazgo."
log = lambda step, data: print(f"[{step}] " + json.dumps(data, ensure_ascii=False, default=str))

# 1. Legacy /webhook: parse the WhatsApp payload exactly as main.py does.
payload = {"object": "whatsapp_business_account", "entry": [{"id": "synthetic", "changes": [{"field": "messages", "value": {
    "contacts": [{"wa_id": LEGACY_CHAT_ID, "profile": {"name": "Synthetic Customer"}}],
    "messages": [{"from": LEGACY_CHAT_ID, "id": "wamid.s608-001", "timestamp": "1793133000", "type": "text", "text": {"body": TEXT}}]}}]}]}
mapped = win_main.parse_whatsapp_webhook(payload)
log("1 parse_whatsapp_webhook", {"chat_id": mapped.get("chat_id"), "direction": mapped.get("direction")})

# 2. Message persistence (main.py /webhook -> db.insert_message).
stored = team_b_db.insert_message(PROFILE_DB, mapped, direction="inbound")
log("2 insert_message -> messages", {"id": stored.get("id"), "chat_id": stored.get("chat_id")})

# 3. Team B profiling (classify -> apply_customer_profile_update).
classification = rag_api.profile_classify(rag_api.ProfileClassificationRequest(text=stored["message"]))
profile = team_b_db.apply_customer_profile_update(PROFILE_DB, stored["chat_id"], classification)
log("3 profile-classify -> customer_profiles", {"chat_id": profile.get("chat_id"), "classification": {k: v for k, v in classification.items() if v}, "profile_keys": sorted(profile)})

# 4. Team A memory: reviewer saves a fact for the same chat_id, draft path reads it back.
saved = rag_service.save_customer_fact(stored["chat_id"], "Prefers evening calls; asked about leadership training.", stored["id"])
fact = rag_service.get_customer_fact(stored["chat_id"])
log("4 save/get_customer_fact -> customer_facts", {"chat_id": stored["chat_id"], "fact": fact})

# 5. Confirm the identical chat_id in both stores.
with sqlite3.connect(PROFILE_DB) as c:
    b_ids = [r[0] for r in c.execute("SELECT chat_id FROM customer_profiles")]
    m_ids = sorted({r[0] for r in c.execute("SELECT chat_id FROM messages")})
with sqlite3.connect(MEMORY_DB) as c:
    a_ids = [r[0] for r in c.execute("SELECT chat_id FROM customer_facts")]
log("5 same chat_id check", {"messages": m_ids, "customer_profiles": b_ids, "customer_facts": a_ids,
    "identical": m_ids == b_ids == a_ids == [LEGACY_CHAT_ID]})

# 6. Sprint 4: Meta event for the same customer resolves to the existing legacy chat_id.
meta = normalize_meta_event({"contacts": [{"wa_id": WA_ID, "profile": {"name": "Synthetic Customer"}}],
    "messages": [{"from": WA_ID, "id": "wamid.s608-002", "timestamp": "1793136600", "type": "text", "text": {"body": "Sigo interesado."}}]},
    team_b_db_path=PROFILE_DB, memory_db_path=MEMORY_DB)
log("6 normalize_meta_event", {"wa_id": WA_ID, "resolved_chat_id": meta["chat_id"], "preserved_legacy": meta["chat_id"] == LEGACY_CHAT_ID})

# 7. Duplicate-identity risk: an @lid form of the same person is not collapsed.
team_b_db.apply_customer_profile_update(PROFILE_DB, f"{WA_ID}@lid", {"categories": [], "activate_interests": []})
with sqlite3.connect(PROFILE_DB) as c:
    ids = [r[0] for r in c.execute("SELECT chat_id FROM customer_profiles ORDER BY id")]
log("7 @lid duplicate risk", {"customer_profiles": ids, "profiles_for_one_person": len(ids)})
