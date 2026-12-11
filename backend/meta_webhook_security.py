"""Fail-closed signature/challenge helpers for the validation-only ingress.

The processing receiver remains meta_whatsapp_webhook:app. This module does
not load secrets, forward events, write customer records or send messages.
"""

import hashlib
import hmac
import re


def verify_challenge(mode, supplied_token, challenge, expected_token):
    if (mode != "subscribe" or not isinstance(expected_token, str)
            or not expected_token or not isinstance(supplied_token, str)
            or not supplied_token or not isinstance(challenge, str)
            or not challenge or len(challenge) > 1024):
        return None
    if not hmac.compare_digest(supplied_token.encode(), expected_token.encode()):
        return None
    return challenge


def verify_signature(body, signature, app_secret):
    if (not isinstance(body, bytes) or not isinstance(app_secret, str)
            or not app_secret or not isinstance(signature, str)
            or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature)):
        return False
    expected = "sha256=" + hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)
