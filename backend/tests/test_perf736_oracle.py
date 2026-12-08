from types import SimpleNamespace

import pytest

from perf736_oracle import ORACLE_QUERIES, build_oracle_report


def snapshot_with(checks: dict[str, int], revision: str = "0008") -> SimpleNamespace:
    rows = {name: ((count,),) for name, count in checks.items()}
    rows["observed_alembic_revision"] = ((revision,),)
    return SimpleNamespace(rows=rows)


def test_oracle_report_requires_complete_native_revision_matched_snapshot() -> None:
    clean = {name: 0 for name in ORACLE_QUERIES}
    report = build_oracle_report(
        snapshot_with(clean),
        source_revision="a" * 40,
        expected_alembic_revision="0008",
        observed_alembic_revision="0008",
        fixture_sha256="b" * 64,
    )
    assert report["evidence_source"] == "native_postgres_read_only_snapshot"
    assert report["checks"] == clean

    with pytest.raises(ValueError, match="Alembic revision"):
        build_oracle_report(
            snapshot_with(clean),
            source_revision="a" * 40,
            expected_alembic_revision="0008",
            observed_alembic_revision="0007",
            fixture_sha256="b" * 64,
        )
    with pytest.raises(ValueError, match="incomplete"):
        build_oracle_report(
            snapshot_with({"capacity_consistent": 0}),
            source_revision="a" * 40,
            expected_alembic_revision="0008",
            observed_alembic_revision="0008",
            fixture_sha256="b" * 64,
        )


def test_oracle_report_carries_violations_without_reclassifying_them() -> None:
    checks = {name: 0 for name in ORACLE_QUERIES}
    checks["allocation_unique"] = 1
    report = build_oracle_report(
        snapshot_with(checks),
        source_revision="a" * 40,
        expected_alembic_revision="0008",
        observed_alembic_revision="0008",
        fixture_sha256="b" * 64,
    )
    assert report["checks"]["allocation_unique"] == 1
