"""In-memory transport for development and tests.

Routes are matched on HTTP method plus a regex over the URL path. Every request is recorded in
`calls` so tests can assert on what a client sent.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from .base import TransportRequest, TransportResponse

Handler = Callable[[TransportRequest, re.Match[str]], TransportResponse | Awaitable[TransportResponse]]


@dataclass
class _Route:
    method: str
    pattern: re.Pattern[str]
    handler: Handler


class MockTransport:
    def __init__(self) -> None:
        self._routes: list[_Route] = []
        self.calls: list[TransportRequest] = []

    def add(self, method: str, path_regex: str, handler: Handler) -> None:
        self._routes.append(_Route(method.upper(), re.compile(path_regex), handler))

    def route(self, method: str, path_regex: str) -> Callable[[Handler], Handler]:
        def deco(fn: Handler) -> Handler:
            self.add(method, path_regex, fn)
            return fn

        return deco

    async def send(self, request: TransportRequest) -> TransportResponse:
        self.calls.append(request)
        path = urlsplit(request.url).path
        for r in self._routes:
            if r.method == request.method.upper() and (m := r.pattern.fullmatch(path)):
                result = r.handler(request, m)
                if isinstance(result, Awaitable):
                    result = await result
                return result
        return TransportResponse.from_json(404, {"error": f"no mock route for {request.method} {path}"})

    async def aclose(self) -> None:
        return None
