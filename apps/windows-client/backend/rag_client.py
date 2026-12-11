import os
from rag_transport import RagTransportError, request_json


# HTTP remains supported; RAG_API_UNIX_SOCKET selects the private server socket.
RAG_API_URL = os.getenv("RAG_API_URL", "http://127.0.0.1:8011")


def ask_rag(question: str, label: str | None = None, intent: str | None = None, limit: int = 3) -> dict:
    payload = {
        "question": question,
        "label": label,
        "intent": intent,
        "limit": limit,
    }

    return request_json("POST", "/ask", payload=payload, timeout=180, base_url=os.getenv("RAG_API_URL", RAG_API_URL))


def draft_reply(
    message: str,
    contact_name: str | None = None,
    conversation_history: list[dict] | None = None,
    label: str | None = None,
    intent: str | None = None,
    limit: int = 3,
    chat_id: str | None = None,
    ) -> dict:
    payload = {
        "message": message,
        "contact_name": contact_name,
        "conversation_history": conversation_history or [],
        "label": label,
        "intent": intent,
        "limit": limit,
        "chat_id": chat_id,
    }

    return request_json("POST", "/draft-reply", payload=payload, timeout=180, base_url=os.getenv("RAG_API_URL", RAG_API_URL))

def get_customer_fact(chat_id: str) -> dict:
    return request_json("GET", "/customer-fact", params={"chat_id": chat_id}, timeout=30, base_url=os.getenv("RAG_API_URL", RAG_API_URL))


def save_customer_fact(chat_id: str, fact: str, message_id: str | int | None = None) -> dict:
    payload = {"chat_id": chat_id, "fact": fact, "message_id": message_id}

    return request_json("POST", "/customer-fact", payload=payload, timeout=30, base_url=os.getenv("RAG_API_URL", RAG_API_URL))


def clear_customer_fact(chat_id: str) -> dict:
    return request_json("DELETE", "/customer-fact", params={"chat_id": chat_id}, timeout=30, base_url=os.getenv("RAG_API_URL", RAG_API_URL))

def model_health_check() -> dict:
    try:
        result = request_json("GET", "/model-health", timeout=12, base_url=os.getenv("RAG_API_URL", RAG_API_URL))
        if result.get("available") is True:
            return {"available": True}
        return {"available": False, "rag_available": True, "model_status": "unavailable"}
    except RagTransportError as exc:
        if str(exc) == "rag_http_error_404":
            try:
                health = request_json("GET", "/health", timeout=5, base_url=os.getenv("RAG_API_URL", RAG_API_URL))
                connected = health.get("status") == "ok" or health.get("ok") is True
                return {"available": False, "rag_available": connected,
                        "model_status": "unknown" if connected else "unavailable",
                        "health_capability": "legacy"}
            except (RagTransportError, ValueError, AttributeError):
                pass
        return {"available": False}
    except (ValueError, AttributeError):
        return {"available": False}


def health_check() -> dict:
    return request_json("GET", "/health", timeout=30, base_url=os.getenv("RAG_API_URL", RAG_API_URL))

def classify_profile(text: str) -> dict:
    payload = {
        "text": text,
    }

    return request_json("POST", "/profile-classify", payload=payload, timeout=30, base_url=os.getenv("RAG_API_URL", RAG_API_URL))
