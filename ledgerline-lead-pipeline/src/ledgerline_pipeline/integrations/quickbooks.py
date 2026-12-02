"""QuickBooks Online accounting API client (customers and invoices)."""

from __future__ import annotations

from typing import Any

from ..transport import Transport
from .base import ApiClient


def _quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class QuickBooksClient(ApiClient):
    def __init__(self, transport: Transport, base_url: str, access_token: str | None, realm_id: str | None, minor_version: int):
        super().__init__(transport, base_url, {"Authorization": f"Bearer {access_token}"} if access_token else {})
        self.realm_id = realm_id or "mock-realm"
        self.minor_version = minor_version

    async def query(self, sql: str) -> dict[str, Any]:
        res = await self.request(
            "GET",
            f"/v3/company/{self.realm_id}/query",
            params={"query": sql, "minorversion": self.minor_version},
        )
        return res.get("QueryResponse", {})

    async def find_customers_by_name(self, name: str) -> list[dict[str, Any]]:
        res = await self.query(f"select * from Customer where DisplayName = '{_quote(name)}'")
        return res.get("Customer", [])

    async def open_invoices(self, customer_id: str) -> list[dict[str, Any]]:
        res = await self.query(f"select * from Invoice where CustomerRef = '{_quote(customer_id)}' and Balance > '0'")
        return res.get("Invoice", [])
