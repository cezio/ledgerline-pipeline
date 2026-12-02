from __future__ import annotations

from typing import Any

from ..transport import Transport, TransportError, TransportRequest


class ApiClient:
    """Thin base: joins URLs, adds auth headers, raises on non-2xx."""

    def __init__(self, transport: Transport, base_url: str, headers: dict[str, str] | None = None):
        self.transport = transport
        self.base_url = base_url.rstrip("/")
        self.headers = headers or {}

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        data: dict[str, Any] | None = None,
    ) -> Any:
        req = TransportRequest(
            method=method,
            url=f"{self.base_url}{path}",
            headers={"Accept": "application/json", **self.headers},
            params=params or {},
            json=json,
            data=data,
        )
        resp = await self.transport.send(req)
        if not resp.ok:
            raise TransportError(req, resp)
        return resp.json()

    async def aclose(self) -> None:
        await self.transport.aclose()
