"""Slack Web API client (chat.postMessage)."""

from __future__ import annotations

from typing import Any

from ..transport import Transport, TransportError, TransportRequest, TransportResponse
from .base import ApiClient


class SlackClient(ApiClient):
    def __init__(self, transport: Transport, base_url: str, bot_token: str | None):
        super().__init__(transport, base_url, {"Authorization": f"Bearer {bot_token}"} if bot_token else {})

    async def post_message(self, channel: str, text: str) -> dict[str, Any]:
        res = await self.request("POST", "/chat.postMessage", json={"channel": channel, "text": text})
        if not res.get("ok"):
            # Slack reports errors with HTTP 200 and ok=false.
            req = TransportRequest("POST", f"{self.base_url}/chat.postMessage")
            raise TransportError(req, TransportResponse.from_json(200, res))
        return res
