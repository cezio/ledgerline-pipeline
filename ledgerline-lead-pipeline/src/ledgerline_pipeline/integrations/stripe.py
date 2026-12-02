"""Stripe client (customers and subscriptions)."""

from __future__ import annotations

from typing import Any

from ..transport import Transport
from .base import ApiClient


def _quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class StripeClient(ApiClient):
    def __init__(self, transport: Transport, base_url: str, api_key: str | None):
        super().__init__(transport, base_url, {"Authorization": f"Bearer {api_key}"} if api_key else {})

    async def find_customers_by_email(self, email: str) -> list[dict[str, Any]]:
        res = await self.request("GET", "/v1/customers/search", params={"query": f"email:'{_quote(email)}'"})
        return res.get("data", [])

    async def find_customers_by_email_domain(self, domain: str) -> list[dict[str, Any]]:
        res = await self.request("GET", "/v1/customers/search", params={"query": f"email~'@{_quote(domain)}'"})
        return res.get("data", [])

    async def active_subscriptions(self, customer_id: str) -> list[dict[str, Any]]:
        res = await self.request("GET", "/v1/subscriptions", params={"customer": customer_id, "status": "active"})
        return res.get("data", [])
