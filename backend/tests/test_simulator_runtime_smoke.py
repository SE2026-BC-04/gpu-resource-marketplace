from __future__ import annotations

import pytest

from tools.compose_smoke import parse_compose_ps_json_lines


def test_compose_ps_json_lines_parse_as_service_objects() -> None:
    output = (
        '{"Service":"api","State":"running","Health":"healthy"}\n'
        '{"Service":"manager","State":"running","Health":"healthy"}\n'
    )
    assert parse_compose_ps_json_lines(output) == [
        {"Service": "api", "State": "running", "Health": "healthy"},
        {"Service": "manager", "State": "running", "Health": "healthy"},
    ]


@pytest.mark.parametrize("output", ["", "not-json\n", "[]\n"])
def test_compose_ps_rejects_empty_invalid_or_non_object_output(output: str) -> None:
    with pytest.raises(RuntimeError, match="Compose ps returned"):
        parse_compose_ps_json_lines(output)
