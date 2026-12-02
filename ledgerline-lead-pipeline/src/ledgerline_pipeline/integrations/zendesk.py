"""Zendesk Support client (tickets)."""

from __future__ import annotations

import base64
from typing import Any

from ..transport import Transport
from .base import ApiClient


class ZendeskClient(ApiClient):
    def __init__(self, transport: Transport, base_url: str, email: str | None, api_token: str | None):
        headers = {}
        if email and api_token:
            # API token auth: basic auth with "{email}/token:{api_token}".
            headers["Authorization"] = "Basic " + base64.b64encode(f"{email}/token:{api_token}".encode()).decode()
        super().__init__(transport, base_url, headers)

    async def create_ticket(
        self,
        *,
        subject: str,
        body: str,
        requester_name: str,
        requester_email: str,
        priority: str = "normal",
        tags: list[str] | None = None,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        ticket: dict[str, Any] = {
            "subject": subject,
            "comment": {"body": body},
            "requester": {"name": requester_name or requester_email, "email": requester_email},
            "priority": priority,
            "tags": tags or [],
        }
        if external_id:
            ticket["external_id"] = external_id
        res = await self.request("POST", "/api/v2/tickets.json", json={"ticket": ticket})
        return res["ticket"]

    async def search_tickets(self, query: str) -> list[dict[str, Any]]:
        """GET /api/v2/search.json, e.g. `type:ticket requester:a@b.com created>=2026-11-01`. First page only."""
        res = await self.request("GET", "/api/v2/search.json", params={"query": query})
        return res.get("results") or []
