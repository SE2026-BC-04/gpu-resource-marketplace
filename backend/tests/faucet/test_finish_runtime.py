from __future__ import annotations

import pytest
from gpu_marketplace.chain_relay.runtime import (
    RelayFinishTailUnresolved,
    create_relay_finish_tail_cycle,
)
from gpu_marketplace.faucet.finish_sweep import StopReason, SweepReport


@pytest.mark.anyio
async def test_finish_tail_runs_once_after_one_relay_cycle_and_preserves_result() -> (
    None
):
    calls: list[str] = []

    async def resume():
        calls.append("resume")
        return "SUBMITTED"

    async def finish():
        calls.append("finish")
        return SweepReport(
            asked=0,
            minted=0,
            released=0,
            still_open=0,
            refused=0,
            failed=0,
            skipped_not_due=0,
            pages=0,
            stuck_alarms=0,
            stop=StopReason.DISCOVERY_UNAVAILABLE,
        )

    def record(report: SweepReport) -> None:
        calls.append(f"report:{report.stop.value}")

    cycle = create_relay_finish_tail_cycle(
        resume_cycle=resume,
        finish_sweep_cycle=finish,
        on_finish_sweep_report=record,
        on_finish_sweep_error=lambda: calls.append("alarm"),
    )

    assert await cycle() == "SUBMITTED"
    assert calls == ["resume", "finish", "report:DISCOVERY_UNAVAILABLE"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "stop",
    [
        StopReason.BUDGET,
        StopReason.FAILURES,
        StopReason.DISCOVERY_UNAVAILABLE,
        StopReason.DISCOVERY_REFUSED,
    ],
)
async def test_finish_tail_surfaces_non_exception_sweep_reports(
    stop: StopReason,
) -> None:
    observed: list[tuple[StopReason, int, int]] = []
    report = SweepReport(
        asked=2,
        minted=0,
        released=0,
        still_open=1,
        refused=0,
        failed=1 if stop is StopReason.FAILURES else 0,
        skipped_not_due=0,
        pages=1,
        stuck_alarms=0,
        stop=stop,
    )

    async def resume():
        return "RELAY_RESULT"

    async def finish():
        return report

    def record(value: SweepReport) -> None:
        observed.append((value.stop, value.asked, value.failed))

    cycle = create_relay_finish_tail_cycle(
        resume_cycle=resume,
        finish_sweep_cycle=finish,
        on_finish_sweep_report=record,
        on_finish_sweep_error=lambda: pytest.fail(
            "normal SweepReport must not take the exception path"
        ),
    )

    assert await cycle() == "RELAY_RESULT"
    assert observed == [(stop, 2, report.failed)]


@pytest.mark.anyio
async def test_finish_tail_failure_is_reported_without_changing_relay_result() -> None:
    calls: list[str] = []

    async def resume():
        calls.append("resume")
        return "OPEN_UNKNOWN"

    async def finish():
        calls.append("finish")
        raise RuntimeError("db details must not escape")

    def report() -> None:
        calls.append("alarm")

    cycle = create_relay_finish_tail_cycle(
        resume_cycle=resume,
        finish_sweep_cycle=finish,
        on_finish_sweep_report=lambda _report: calls.append("report"),
        on_finish_sweep_error=report,
    )

    assert await cycle() == "OPEN_UNKNOWN"
    assert calls == ["resume", "finish", "alarm"]


@pytest.mark.anyio
async def test_unresolved_manager_finish_tail_propagates_to_supervisor() -> None:
    calls: list[str] = []

    async def resume():
        calls.append("resume")
        return "SUBMITTED"

    async def finish():
        calls.append("finish")
        raise RelayFinishTailUnresolved

    cycle = create_relay_finish_tail_cycle(
        resume_cycle=resume,
        finish_sweep_cycle=finish,
        on_finish_sweep_report=lambda _report: calls.append("report"),
        on_finish_sweep_error=lambda: calls.append("error-callback"),
    )

    with pytest.raises(RelayFinishTailUnresolved):
        await cycle()
    assert calls == ["resume", "finish"]


@pytest.mark.anyio
async def test_relay_failure_does_not_run_finish_tail() -> None:
    calls: list[str] = []

    async def resume():
        calls.append("resume")
        raise RuntimeError("relay error")

    async def finish():
        calls.append("finish")

    cycle = create_relay_finish_tail_cycle(
        resume_cycle=resume,
        finish_sweep_cycle=finish,
        on_finish_sweep_report=lambda _report: calls.append("report"),
        on_finish_sweep_error=lambda: calls.append("alarm"),
    )

    with pytest.raises(RuntimeError, match="relay error"):
        await cycle()
    assert calls == ["resume"]


@pytest.mark.anyio
async def test_finish_error_reporter_failure_is_isolated_for_the_next_cycle(
    caplog,
) -> None:
    calls: list[str] = []

    async def resume():
        calls.append("resume")
        return len(calls)

    async def finish():
        calls.append("finish")
        raise RuntimeError("private detail")

    def report(_value: object) -> None:
        calls.append("report")

    def broken_reporter() -> None:
        raise RuntimeError("alarm detail")

    cycle = create_relay_finish_tail_cycle(
        resume_cycle=resume,
        finish_sweep_cycle=finish,
        on_finish_sweep_report=report,
        on_finish_sweep_error=broken_reporter,
    )

    assert await cycle() == 1
    assert await cycle() == 3
    assert "faucet_finish_tail_report_failed" in caplog.text
    assert "private detail" not in caplog.text and "alarm detail" not in caplog.text


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
