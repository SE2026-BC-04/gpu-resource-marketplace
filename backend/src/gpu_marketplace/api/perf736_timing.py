"""Explicitly injected ASGI timing for disposable PERF-736 verification.

No middleware is mounted by this module. The caller owns a bounded sink and
must provision it only in the disposable benchmark deployment.
"""
from __future__ import annotations
import re
import time

_ID = re.compile(rb"perf736-SCA-[15]X-[123]-[1-9][0-9]*-(?:0|[1-9][0-9]*)(?:-r(?:0|[1-9][0-9]*))?\Z")

def _operation_for_request(scope):
    method, path = scope.get("method"), scope.get("path", "")
    if method == "GET" and path.startswith("/api/v1/"):
        return b"read"
    if method == "POST" and path == "/api/v1/jobs":
        return b"submit"
    if method == "POST" and re.fullmatch(
        r"/api/v1/escrow-intents/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}/admit", path
    ):
        return b"submit"
    if method == "PATCH" and re.fullmatch(r"/api/v1/gpu-listings/[^/]+", path):
        return b"write"
    return None


class Perf736TimingMiddleware:
    def __init__(self, app, sink, *, clock=time.monotonic, wall_clock=time.time):
        if not callable(app) or not callable(sink) or not callable(clock) or not callable(wall_clock):
            raise TypeError("benchmark timing requires explicit app, sink and clocks")
        self.app, self.sink, self.clock, self.wall_clock = app, sink, clock, wall_clock

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        headers = scope.get("headers", ())
        ids = [value for name, value in headers if name.lower() == b"x-perf736-request-id"]
        operations = [value for name, value in headers if name.lower() == b"x-perf736-operation"]
        valid = len(ids) == len(operations) == 1 and _ID.fullmatch(ids[0]) and operations[0] == _operation_for_request(scope)
        if not valid:
            return await self.app(scope, receive, send)
        started = self.clock()
        request_id, operation = ids[0].decode("ascii"), operations[0].decode("ascii")
        completed = False
        status = None
        async def timed_send(message):
            nonlocal completed, status
            if message.get("type") == "http.response.start":
                status = message.get("status")
            await send(message)
            if message.get("type") == "http.response.body" and not message.get("more_body", False) and not completed:
                completed = True
                self.sink({"request_id": request_id, "timestamp_ms": int(self.wall_clock() * 1000),
                           "duration_ms": (self.clock() - started) * 1000, "operation": operation, "status": status})
        return await self.app(scope, receive, timed_send)

class BoundedTimingSink:
    """Explicitly sized disposable collector; overflow invalidates the sample."""

    def __init__(self, capacity):
        if type(capacity) is not int or capacity <= 0:
            raise ValueError("capacity must be a positive integer")
        self._capacity = capacity
        self._records = []
        self.overflowed = False

    def __call__(self, record):
        if len(self._records) >= self._capacity:
            self.overflowed = True
            raise OverflowError("benchmark timing collector capacity exceeded")
        self._records.append(record)

    @property
    def records(self):
        return tuple(self._records)

    def evidence(self, start_ms, end_ms):
        if self.overflowed:
            raise OverflowError("benchmark timing evidence incomplete after overflow")
        if type(start_ms) is not int or type(end_ms) is not int or end_ms <= start_ms:
            raise ValueError("evidence requires an explicit valid time window")
        return {
            "schema": "perf736.server-timing.v1",
            "start_ms": start_ms,
            "end_ms": end_ms,
            "samples": [dict(record) for record in self._records
                        if start_ms <= record["timestamp_ms"] < end_ms],
        }
