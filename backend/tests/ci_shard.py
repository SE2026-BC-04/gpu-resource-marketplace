"""Split one pytest collection into CI shards without a new dependency.

Every shard collects the whole suite and then keeps only its own files, so each runner computes the
same assignment from the same input: the shards are disjoint and together cover the collection.
Whole files stay together, which keeps module-scoped fixtures such as ``baseline_database`` intact.
Without ``GPM_TEST_SHARD`` nothing is deselected.
"""

from collections.abc import Collection, Mapping

SHARD_VAR = "GPM_TEST_SHARD"

# Rough relative costs, used only for balance: they never decide whether a test runs.
RESET_WEIGHT = 1.0  # rebuilds or touches the PostgreSQL schema
ROLLBACK_WEIGHT = 0.1  # shares one migrated schema per module and rolls back
PURE_WEIGHT = 0.015


def parse_shard(value: str | None) -> tuple[int, int] | None:
    """Parse ``"<zero-based index>/<total>"``; anything else malformed must stop the run."""
    if not value:
        return None
    index_text, separator, total_text = value.partition("/")
    if not (separator and index_text.isdecimal() and total_text.isdecimal()):
        raise ValueError(f"{SHARD_VAR} must be '<index>/<total>'")
    index, total = int(index_text), int(total_text)
    if index >= total:
        raise ValueError(f"{SHARD_VAR} index must be below the total")
    return index, total


def item_weight(fixture_names: Collection[str]) -> float:
    if "baseline_database" in fixture_names:
        return ROLLBACK_WEIGHT
    if "db_engine" in fixture_names:
        return RESET_WEIGHT
    return PURE_WEIGHT


def assign_files(weights: Mapping[str, float], total: int) -> dict[str, int]:
    """Greedy balance: heaviest file first into the lightest shard, ties broken by name and index."""
    loads = [0.0] * total
    assignment: dict[str, int] = {}
    for path in sorted(weights, key=lambda name: (-weights[name], name)):
        shard = min(range(total), key=lambda index: (loads[index], index))
        loads[shard] += weights[path]
        assignment[path] = shard
    return assignment
