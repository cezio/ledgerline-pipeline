"""Webhook signature verification for HubSpot (v3) and Stripe."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time

MAX_SKEW_S = 300


def verify_hubspot_v3(
    *, client_secret: str, method: str, uri: str, body: bytes, timestamp: str, signature: str, now: float | None = None
) -> bool:
    """`X-HubSpot-Signature-v3`: base64(HMAC-SHA256(secret, method + uri + body + timestamp)), timestamp in ms."""
    try:
        ts_ms = int(timestamp)
    except ValueError:
        return False
    if abs((now or time.time()) * 1000 - ts_ms) > MAX_SKEW_S * 1000:
        return False
    message = method.encode() + uri.encode() + body + timestamp.encode()
    expected = base64.b64encode(hmac.new(client_secret.encode(), message, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(expected, signature)


def verify_stripe(*, secret: str, body: bytes, header: str, now: float | None = None) -> bool:
    """`Stripe-Signature: t=<ts>,v1=<hex>[,v1=...]`: hex(HMAC-SHA256(secret, f"{t}.{body}"))."""
    parts = [p.split("=", 1) for p in header.split(",") if "=" in p]
    ts = next((v for k, v in parts if k == "t"), None)
    sigs = [v for k, v in parts if k == "v1"]
    if ts is None or not sigs or not ts.isdigit():
        return False
    if abs((now or time.time()) - int(ts)) > MAX_SKEW_S:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, s) for s in sigs)
