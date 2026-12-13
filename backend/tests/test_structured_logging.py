from __future__ import annotations

import json
import logging

from gpu_marketplace.common.logging import JsonFormatter


def test_json_formatter_emits_only_the_approved_redacted_fields() -> None:
    record = logging.LogRecord(
        name="gpu_marketplace.api",
        level=logging.ERROR,
        pathname="app.py",
        lineno=10,
        msg="request_failed",
        args=(),
        exc_info=None,
    )
    record.request_id = "11111111-1111-4111-8111-111111111111"
    record.exception_type = "DatabaseError"
    record.access_token = "must-not-appear"
    record.password = "must-not-appear"

    payload = json.loads(JsonFormatter().format(record))

    assert set(payload) == {"timestamp", "level", "logger", "event", "request_id", "exception_type"}
    assert payload["event"] == "request_failed"
    assert payload["request_id"] == record.request_id
    assert payload["exception_type"] == "DatabaseError"
    assert "must-not-appear" not in json.dumps(payload)


def test_json_formatter_emits_bounded_operational_metrics_fields_only() -> None:
    record = logging.LogRecord(
        name="gpu_marketplace.api",
        level=logging.INFO,
        pathname="app.py",
        lineno=10,
        msg="api_request_completed",
        args=(),
        exc_info=None,
    )
    record.http_method = "GET"
    record.http_route = "/api/v1/jobs/{job_id}"
    record.http_status = 200
    record.duration_ms = 12.5
    record.database_url = "postgresql://must-not-appear"
    record.authorization = "Bearer must-not-appear"

    payload = json.loads(JsonFormatter().format(record))

    assert payload["http_method"] == "GET"
    assert payload["http_route"] == "/api/v1/jobs/{job_id}"
    assert payload["http_status"] == 200
    assert payload["duration_ms"] == 12.5
    assert "database_url" not in payload
    assert "authorization" not in payload
    assert "must-not-appear" not in json.dumps(payload)
