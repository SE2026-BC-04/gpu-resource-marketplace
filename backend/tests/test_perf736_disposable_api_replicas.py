from __future__ import annotations

import pytest

from benchmarks.perf736.disposable_api_replicas import (
    DisposableApiReplicaError,
    validate_replica_settings,
    wait_until_ready,
)


class AliveProcess:
    def is_alive(self) -> bool:
        return True


def test_disposable_api_replicas_are_loopback_only_and_bounded() -> None:
    assert validate_replica_settings("127.0.0.1", 59188, 3, 60) == (
        "http://127.0.0.1:59188",
        "http://127.0.0.1:59189",
        "http://127.0.0.1:59190",
    )
    for args in (("0.0.0.0", 59188, 3, 60), ("127.0.0.1", 65535, 2, 60), ("127.0.0.1", 59188, 9, 60)):
        with pytest.raises(DisposableApiReplicaError):
            validate_replica_settings(*args)


def test_replica_ready_check_requires_every_loopback_api() -> None:
    urls = ("http://127.0.0.1:59188", "http://127.0.0.1:59189")
    probes: list[str] = []
    wait_until_ready(
        urls,
        [AliveProcess(), AliveProcess()],
        timeout_seconds=1,
        probe=lambda url: probes.append(url) is None,
        sleep=lambda _delay: None,
    )
    assert probes == list(urls)
