"""Transport abstraction used by every integration client.

Clients build a `TransportRequest` and hand it to whatever `Transport` they were given. Swapping the
transport (real HTTP, in-memory mock, a recording proxy, a queue...) never touches client code.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class TransportRequest:
    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    json: Any = None
    data: dict[str, Any] | None = None
    """Form-encoded body (Stripe)."""


@dataclass
class TransportResponse:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)

    def json(self) -> Any:
        return json.loads(self.body) if self.body else None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @classmethod
    def from_json(cls, status: int, payload: Any) -> TransportResponse:
        return cls(status=status, body=json.dumps(payload).encode(), headers={"content-type": "application/json"})


class TransportError(RuntimeError):
    def __init__(self, request: TransportRequest, response: TransportResponse):
        self.request = request
        self.response = response
        super().__init__(f"{request.method} {request.url} -> {response.status}: {response.body[:300]!r}")


@runtime_checkable
class Transport(Protocol):
    async def send(self, request: TransportRequest) -> TransportResponse: ...

    async def aclose(self) -> None: ...
