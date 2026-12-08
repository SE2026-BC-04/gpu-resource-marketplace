"""Shared strict JSON hooks for internal Simulator request parsers."""
from __future__ import annotations


def reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON property")
        result[key] = value
    return result


def reject_non_json_constant(value: str) -> None:
    raise ValueError("invalid JSON constant")
