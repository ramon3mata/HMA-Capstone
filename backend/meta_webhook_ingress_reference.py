
"""FIU validation-only Meta ingress.

Does not process customer records or modify databases.
"""

import json
import os

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from meta_webhook_security import (
    verify_challenge,
    verify_signature,
)

app = FastAPI(title="FIU Meta Staging Ingress")


@app.get("/health")
def health():
    return {"ok": True, "mode": "validation_only"}


@app.get("/webhook")
async def meta_verify(request: Request):
    q = request.query_params

    challenge = verify_challenge(
        q.get("hub.mode"),
        q.get("hub.verify_token"),
        q.get("hub.challenge"),
        # Preserve the validation gateway's older spelling; prefer the same
        # name as the processing receiver for new deployments.
        os.environ.get("META_WEBHOOK_VERIFY_TOKEN", "").strip()
        or os.environ.get("META_VERIFY_TOKEN", "").strip(),
    )

    if challenge is None:
        raise HTTPException(
            status_code=403,
            detail="Verification failed",
        )

    return PlainTextResponse(challenge)


@app.post("/webhook")
async def meta_receive(request: Request):
    secret = os.environ.get("META_APP_SECRET", "").strip()
    if not secret:
        raise HTTPException(status_code=503, detail="Webhook secret unavailable")
    signatures = request.headers.getlist("x-hub-signature-256")
    if len(signatures) != 1:
        raise HTTPException(status_code=403, detail="Invalid signature")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > 1024 * 1024:
            raise HTTPException(status_code=413, detail="Payload too large")

    if not verify_signature(
        body,
        signatures[0],
        secret,
    ):
        raise HTTPException(
            status_code=403,
            detail="Invalid signature",
        )

    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(
            status_code=400,
            detail="Invalid JSON",
        )

    if (
        not isinstance(payload, dict)
        or payload.get("object") != "whatsapp_business_account"
    ):
        raise HTTPException(
            status_code=400,
            detail="Unexpected event object",
        )

    entries = payload.get("entry")
    if not isinstance(entries, list):
        raise HTTPException(
            status_code=400,
            detail="Invalid entries",
        )

    messages = 0
    statuses = 0

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        changes = entry.get("changes")
        if not isinstance(changes, list):
            continue

        for change in changes:
            if (
                not isinstance(change, dict)
                or change.get("field") != "messages"
            ):
                continue

            value = change.get("value")
            if not isinstance(value, dict):
                continue

            msg_list = value.get("messages")
            status_list = value.get("statuses")

            if isinstance(msg_list, list):
                messages += len(msg_list)

            if isinstance(status_list, list):
                statuses += len(status_list)

    # No forwarding, database writes, or auto-replies yet.
    return {
        "ok": True,
        "mode": "validation_only",
        "messages_seen": messages,
        "statuses_seen": statuses,
    }
