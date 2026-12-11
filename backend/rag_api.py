import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal
from profile_classifier import classify_profile_text

from fastapi import FastAPI
from pydantic import AfterValidator, BaseModel, Field, StrictBool
import ai_quality as quality

from rag_service import (
    answer_question,
    clear_customer_fact,
    draft_reply,
    get_customer_fact,
    health_check,
    hybrid_search,
    save_customer_fact,
)


app = FastAPI(title="Outlook HMA RAG API", version="1.0.0")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FEEDBACK_DB_PATH = PROJECT_ROOT / "data" / "processed" / "feedback.sqlite"
QualityText = Annotated[str, Field(min_length=1, max_length=6000), AfterValidator(quality.valid_text)]


class AskRequest(BaseModel):
    question: QualityText
    label: str | None = None
    intent: str | None = None
    min_confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    limit: int = Field(default=5, ge=1, le=20, strict=True)


class DraftReplyRequest(BaseModel):
    message: QualityText
    contact_name: str | None = None
    contact_name_verified: StrictBool = False
    conversation_history: list[dict[str, str]] | None = None
    label: str | None = None
    intent: str | None = None
    limit: int = Field(default=5, ge=1, le=20, strict=True)
    chat_id: str | None = None

class ProfileClassificationRequest(BaseModel):
    text: str

class SearchRequest(BaseModel):
    query: QualityText
    label: str | None = None
    intent: str | None = None
    min_confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    limit: int = Field(default=5, ge=1, le=20, strict=True)


class FeedbackPayload(BaseModel):
    chat_id: str | None = None
    message_id: str | int | None = None

    question: str = Field(default="")
    ai_draft: str | None = None
    answer: str = Field(default="")

    topic: str | None = None
    label: str | None = None
    keywords: list[str] | None = None
    response_weight: float | None = 3

    approved: bool = True
    source: str = "windows_app"

    customer_fact: str | None = None
    # Sending approval is not global-reuse approval. Old clients always default off.
    reusable_template: StrictBool = False
    privacy_reviewed: StrictBool = False
    template_language: Literal["en", "es", "pt"] | None = None

class CustomerFactRequest(BaseModel):
    chat_id: str
    fact: str
    message_id: str | int | None = None

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_feedback_db() -> None:
    FEEDBACK_DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(FEEDBACK_DB_PATH)
    try:
        # Serialize additive schema initialization across concurrent health/feedback
        # requests; never promote or rewrite an existing approval's content.
        conn.execute("BEGIN IMMEDIATE")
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

        columns = {row[1] for row in c.execute("PRAGMA table_info(approved_replies)")}
        for name, declaration in (
            ("reusable_template", "INTEGER NOT NULL DEFAULT 0"),
            ("privacy_reviewed", "INTEGER NOT NULL DEFAULT 0"),
            ("template_language", "TEXT"),
        ):
            if name not in columns:
                c.execute(f"ALTER TABLE approved_replies ADD COLUMN {name} {declaration}")
        conn.commit()
    finally:
        conn.close()


def save_feedback_to_db(payload: FeedbackPayload) -> int:
    ensure_feedback_db()

    incoming_message = str(payload.question or "").strip()
    human_final = str(payload.answer or "").strip()

    if not incoming_message:
        raise ValueError("question is required")

    if not human_final:
        raise ValueError("answer is required")

    if payload.reusable_template and (not payload.approved or not quality.reusable_eligible({
            "incoming_message": incoming_message, "human_final": human_final,
            "reusable_template": payload.reusable_template, "privacy_reviewed": payload.privacy_reviewed,
            "template_language": payload.template_language}, payload.template_language or "en")):
        raise ValueError("global reuse requires an explicitly privacy-reviewed, language-matched safe template")

    keywords = payload.keywords or []
    keywords_json = json.dumps(keywords, ensure_ascii=False)

    conn = sqlite3.connect(FEEDBACK_DB_PATH)
    try:
        c = conn.cursor()

        c.execute(
            """
            INSERT INTO approved_replies (
                chat_id,
                message_id,
                incoming_message,
                ai_draft,
                human_final,
                topic,
                label,
                keywords_json,
                response_weight,
                approved,
                source,
                created_at_utc, reusable_template, privacy_reviewed, template_language
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.chat_id,
                str(payload.message_id or ""),
                incoming_message,
                str(payload.ai_draft or ""),
                human_final,
                payload.topic,
                payload.label,
                keywords_json,
                float(payload.response_weight or 3),
                1 if payload.approved else 0,
                payload.source,
                utc_now(),
                int(payload.reusable_template), int(payload.privacy_reviewed), payload.template_language,
            ),
        )

        conn.commit()
        return int(c.lastrowid)

    finally:
        conn.close()


@app.get("/health")
def health() -> dict[str, Any]:
    result = health_check()

    try:
        ensure_feedback_db()

        conn = sqlite3.connect(FEEDBACK_DB_PATH)
        try:
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM approved_replies")
            feedback_count = int(c.fetchone()[0])
        finally:
            conn.close()

        result["feedback_db_path"] = str(FEEDBACK_DB_PATH)
        result["feedback_count"] = feedback_count

    except Exception as exc:
        result["feedback_db_path"] = str(FEEDBACK_DB_PATH)
        result["feedback_error"] = str(exc)

    return result


@app.get("/model-health")
def model_health() -> dict[str, Any]:
    from gateway_health import model_health as probe_models
    from rag_service import OLLAMA_BASE_URL, EMBED_MODEL, CHAT_MODEL, post_json
    return probe_models(post_json, OLLAMA_BASE_URL, CHAT_MODEL, EMBED_MODEL)


@app.post("/search")
def search(req: SearchRequest) -> dict[str, Any]:
    results = hybrid_search(
        query=req.query,
        label=req.label,
        intent=req.intent,
        min_confidence=req.min_confidence,
        limit=req.limit,
    )

    compact_results = []

    for r in results:
        compact_results.append(
            {
                "segment_id": r["segment_id"],
                "score": round(float(r["final_score"]), 4),
                "semantic_score": round(float(r["semantic_score"]), 4),
                "keyword_score": round(float(r["keyword_score"]), 4),
                "label": r["primary_label"],
                "secondary_label": r["secondary_label"],
                "intent": r["intent"],
                "confidence": r["confidence"],
                "timestamp": r["timestamp"],
                "thread": r["thread"],
                "source_path": r["source_path"],
                "preview": (r["text"] or "")[:700],
            }
        )

    return {
        "query": req.query,
        "count": len(compact_results),
        "results": compact_results,
    }


@app.post("/profile-classify")
def profile_classify(req: ProfileClassificationRequest) -> dict[str, Any]:
    return classify_profile_text(req.text)

@app.post("/ask")
def ask(req: AskRequest) -> dict[str, Any]:
    return answer_question(
        question=req.question,
        label=req.label,
        intent=req.intent,
        min_confidence=req.min_confidence,
        limit=req.limit,
    )


@app.post("/draft-reply")
def draft(req: DraftReplyRequest) -> dict[str, Any]:
    return draft_reply(
        message=req.message,
        contact_name=req.contact_name,
        conversation_history=req.conversation_history,
        label=req.label,
        intent=req.intent,
        limit=req.limit,
        chat_id=req.chat_id,
        contact_name_verified=req.contact_name_verified,
    )


@app.post("/feedback")
def receive_feedback(payload: FeedbackPayload) -> dict[str, Any]:
    try:
        feedback_id = save_feedback_to_db(payload)

        # The fact is saved separately so a problem with it never loses the feedback.
        customer_fact_saved = None
        customer_fact_error = None

        if payload.customer_fact and payload.chat_id:
            try:
                customer_fact_saved = save_customer_fact(
                    payload.chat_id,
                    payload.customer_fact,
                    payload.message_id,
                )
            except Exception as exc:
                customer_fact_error = str(exc)

        return {
            "ok": True,
            "feedback_id": feedback_id,
            "customer_fact": customer_fact_saved,
            "customer_fact_error": customer_fact_error,
            "db_path": str(FEEDBACK_DB_PATH),
        }

    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "db_path": str(FEEDBACK_DB_PATH),
        }

@app.get("/customer-fact")
def read_customer_fact(chat_id: str) -> dict[str, Any]:
    return {
        "ok": True,
        "chat_id": chat_id,
        "fact": get_customer_fact(chat_id),
    }


@app.post("/customer-fact")
def write_customer_fact(req: CustomerFactRequest) -> dict[str, Any]:
    try:
        stored = save_customer_fact(req.chat_id, req.fact, req.message_id)

        if stored is None:
            return {"ok": False, "error": "chat_id and fact are required"}

        return {"ok": True, "chat_id": req.chat_id.strip(), "fact": stored}

    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/customer-fact")
def delete_customer_fact(chat_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "removed": clear_customer_fact(chat_id)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

@app.get("/feedback/count")
def feedback_count() -> dict[str, Any]:
    try:
        ensure_feedback_db()

        conn = sqlite3.connect(FEEDBACK_DB_PATH)
        try:
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM approved_replies")
            total = int(c.fetchone()[0])
        finally:
            conn.close()

        return {
            "ok": True,
            "count": total,
            "db_path": str(FEEDBACK_DB_PATH),
        }

    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "db_path": str(FEEDBACK_DB_PATH),
        }


@app.get("/feedback/recent")
def feedback_recent(limit: int = 10) -> dict[str, Any]:
    try:
        ensure_feedback_db()

        safe_limit = max(1, min(int(limit), 50))

        conn = sqlite3.connect(FEEDBACK_DB_PATH)
        try:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()

            c.execute(
                """
                SELECT
                    id,
                    chat_id,
                    message_id,
                    incoming_message,
                    ai_draft,
                    human_final,
                    topic,
                    label,
                    keywords_json,
                    response_weight,
                    approved,
                    source,
                    created_at_utc
                FROM approved_replies
                ORDER BY id DESC
                LIMIT ?
                """,
                (safe_limit,),
            )

            rows = []

            for row in c.fetchall():
                item = dict(row)

                try:
                    item["keywords"] = json.loads(item.get("keywords_json") or "[]")
                except Exception:
                    item["keywords"] = []

                rows.append(item)

        finally:
            conn.close()

        return {
            "ok": True,
            "count": len(rows),
            "results": rows,
            "db_path": str(FEEDBACK_DB_PATH),
        }

    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "db_path": str(FEEDBACK_DB_PATH),
        }


if __name__ == "__main__":
    import uvicorn

    socket_path = os.environ.get("RAG_API_UNIX_SOCKET", "").strip()
    if socket_path:
        if "\x00" in socket_path or not (os.path.isabs(socket_path) or PurePosixPath(socket_path).is_absolute()):
            raise ValueError("RAG_API_UNIX_SOCKET must be an absolute path")
        uvicorn.run("rag_api:app", uds=socket_path, reload=False)
    else:
        port = int(os.getenv("RAG_API_PORT", "8011"))
        uvicorn.run("rag_api:app", host=os.getenv("RAG_API_HOST", "127.0.0.1"), port=port, reload=False)
