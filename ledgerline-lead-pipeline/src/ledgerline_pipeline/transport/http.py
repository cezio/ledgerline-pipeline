"""Real network transport backed by httpx."""

from __future__ import annotations

import httpx

from .base import TransportRequest, TransportResponse


class HttpxTransport:
    def __init__(self, timeout_s: float = 20.0, client: httpx.AsyncClient | None = None):
        self._client = client or httpx.AsyncClient(timeout=timeout_s)

    async def send(self, request: TransportRequest) -> TransportResponse:
        resp = await self._client.request(
            request.method,
            request.url,
            headers=request.headers,
            params=request.params or None,
            json=request.json,
            data=request.data,
        )
        return TransportResponse(status=resp.status_code, body=resp.content, headers=dict(resp.headers))

    async def aclose(self) -> None:
        await self._client.aclose()
