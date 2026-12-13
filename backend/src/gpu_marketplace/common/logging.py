from datetime import datetime, timezone
import json
import logging
import math
import sys
from typing import Any


_STRING_METRIC_FIELDS = frozenset(
    {
        "http_method",
        "http_route",
        "dependency",
        "dependency_status",
        "manager_group",
        "manager_lifecycle",
        "error_type",
    }
)
_INTEGER_METRIC_FIELDS = frozenset(
    {
        "http_status",
        "progress_count",
        "queued_jobs",
        "running_jobs",
        "completed_jobs",
        "failed_jobs",
    }
)
_FLOAT_METRIC_FIELDS = frozenset({"duration_ms", "progress_interval_ms"})


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        request_id = getattr(record, "request_id", None)
        if request_id:
            payload["request_id"] = request_id
        exception_type = getattr(record, "exception_type", None)
        if exception_type:
            payload["exception_type"] = exception_type
        for field in _STRING_METRIC_FIELDS:
            value = getattr(record, field, None)
            if isinstance(value, str) and len(value) <= 160:
                payload[field] = value
        for field in _INTEGER_METRIC_FIELDS:
            value = getattr(record, field, None)
            if type(value) is int and value >= 0:
                payload[field] = value
        for field in _FLOAT_METRIC_FIELDS:
            value = getattr(record, field, None)
            if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                payload[field] = float(value)
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)
