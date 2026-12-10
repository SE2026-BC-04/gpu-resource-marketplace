"""The CI shards of ``backend-postgres`` must together run exactly the tests one process would run."""

from pathlib import Path

import pytest
import yaml

from ci_shard import assign_files, item_weight, parse_shard

ROOT = Path(__file__).resolve().parents[2]
WEIGHTS = {"a.py": 200.0, "b.py": 90.0, "c.py": 80.0, "d.py": 30.0, "e.py": 0.5, "f.py": 0.5}


def test_every_file_lands_in_exactly_one_shard() -> None:
    assignment = assign_files(WEIGHTS, 4)

    assert set(assignment) == set(WEIGHTS)
    assert set(assignment.values()) == {0, 1, 2, 3}


def test_assignment_ignores_collection_order_so_independent_runners_agree() -> None:
    reordered = dict(reversed(list(WEIGHTS.items())))

    assert assign_files(reordered, 3) == assign_files(WEIGHTS, 3)


def test_heaviest_files_are_spread_over_the_shards() -> None:
    assignment = assign_files(WEIGHTS, 3)

    assert len({assignment["a.py"], assignment["b.py"], assignment["c.py"]}) == 3


def test_database_resetting_tests_outweigh_rollback_and_pure_tests() -> None:
    resetting = item_weight(("migrated_database", "db_engine"))
    rolled_back = item_weight(("conn", "baseline_database", "db_engine"))
    pure = item_weight(("tmp_path",))

    assert resetting > rolled_back > pure > 0


def test_shard_value_is_parsed_as_index_and_total() -> None:
    assert parse_shard(None) is None
    assert parse_shard("") is None
    assert parse_shard("0/4") == (0, 4)
    assert parse_shard("3/4") == (3, 4)


@pytest.mark.parametrize("value", ["4/4", "-1/4", "0/0", "1", "a/b", "1/2/3", " "])
def test_malformed_shard_value_is_refused_instead_of_running_a_partial_suite(value: str) -> None:
    with pytest.raises(ValueError):
        parse_shard(value)


def test_ci_derives_the_shard_total_from_the_matrix_itself() -> None:
    """A hand-written total that disagrees with the matrix would silently leave tests unrun."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci-cd.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["backend-postgres"]
    shards = job["strategy"]["matrix"]["shard"]
    steps = {step.get("name"): step for step in job["steps"]}
    run = steps["Run backend, database, browser E2E, and topology suites"]
    uploads = [step for step in job["steps"] if step.get("uses", "").startswith("actions/upload-artifact@")]

    assert job["strategy"]["fail-fast"] is False
    assert len(shards) > 1 and len(set(shards)) == len(shards)
    assert run["env"]["GPM_TEST_SHARD"] == "${{ strategy.job-index }}/${{ strategy.job-total }}"
    assert "pytest backend/tests tests " in run["run"]
    assert "${{ strategy.job-index }}" in uploads[0]["with"]["name"]
