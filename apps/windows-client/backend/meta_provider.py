"""Server-side WhatsApp Cloud API transport."""

import json
import os
import re
from urllib import request, error
from http_security import urlopen_no_redirect


class MetaSendError(RuntimeError):
    pass


def meta_configured():
    phone_id = os.getenv("META_PHONE_NUMBER_ID", "").strip()
    token = os.getenv("META_ACCESS_TOKEN", "").strip()
    version = os.getenv("META_GRAPH_API_VERSION", "v26.0")
    return bool(
        re.fullmatch(r"[0-9]+", phone_id)
        and token
        and re.fullmatch(r"v[0-9]+\.[0-9]+", version)
    )


def normalize_recipient(chat_id):
    value = str(chat_id or "").strip()

    for suffix in ("@c.us", "@s.whatsapp.net"):
        if value.endswith(suffix):
            value = value[:-len(suffix)]
            break

    value = value.removeprefix("+")

    if not re.fullmatch(r"[1-9][0-9]{6,14}", value):
        raise MetaSendError("meta_invalid_recipient")

    return value


def send_meta_text(chat_id, text):
    if not meta_configured():
        raise MetaSendError("meta_not_configured")

    recipient = normalize_recipient(chat_id)
    body = str(text or "").strip()

    if not body or len(body) > 4096:
        raise MetaSendError("meta_invalid_message")

    phone_id = os.environ["META_PHONE_NUMBER_ID"].strip()
    token = os.environ["META_ACCESS_TOKEN"].strip()
    version = os.getenv("META_GRAPH_API_VERSION", "v26.0")

    url = f"https://graph.facebook.com/{version}/{phone_id}/messages"

    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": recipient,
        "type": "text",
        "text": {
            "preview_url": False,
            "body": body,
        },
    }

    req = request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urlopen_no_redirect(req, timeout=20) as response:
            result = json.loads(response.read().decode("utf-8"))

    except error.HTTPError as exc:
        raise MetaSendError(
            f"meta_http_error_{exc.code}"
        ) from None

    except Exception:
        raise MetaSendError("meta_request_failed") from None

    messages = result.get("messages") if isinstance(result, dict) else None

    if not isinstance(messages, list) or not messages:
        raise MetaSendError("meta_missing_message_id")

    first = messages[0]
    message_id = first.get("id") if isinstance(first, dict) else None

    if not isinstance(message_id, str) or not message_id.startswith("wamid."):
        raise MetaSendError("meta_invalid_message_id")

    return {
        "ok": True,
        "id": message_id,
        "message_id": message_id,
        "provider": "meta",
        "status": "accepted",
    }
