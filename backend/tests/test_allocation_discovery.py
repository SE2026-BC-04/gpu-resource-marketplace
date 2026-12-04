from types import SimpleNamespace
from uuid import UUID

import pytest
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from sqlalchemy.exc import SQLAlchemyError

from gpu_marketplace.repositories.allocation_discovery import PostgresListingDiscovery


class ReadUnit:
    def __init__(self, rows: tuple[tuple[int, int], ...]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.reads = 0

    def read(self, work):  # type: ignore[no-untyped-def]
        self.reads += 1
        try:
            return work(self)
        except SQLAlchemyError:
            # The real shared UoW sanitizes statement faults before the adapter
            # sees them; the fake must model the same boundary.
            raise DependencyUnavailable() from None

    def execute(self, statement, parameters):  # type: ignore[no-untyped-def]
        sql = str(statement)
        values = dict(parameters)
        self.calls.append((sql, values))
        cursor = values.get("cursor")
        selected = [
            (listing, worker)
            for listing, worker in self.rows
            if cursor is None
            or (listing > cursor.int if "id >" in sql else listing <= cursor.int)
        ][: values["limit"]]
        return SimpleNamespace(
            all=lambda: [
                SimpleNamespace(listing_id=UUID(int=listing), worker_id=UUID(int=worker))
                for listing, worker in selected
            ]
        )


def test_discovery_wraps_with_two_bounded_queries_in_one_read() -> None:
    unit = ReadUnit(((1, 11), (3, 13), (5, 15), (7, 17)))
    batch = PostgresListingDiscovery(unit).discover_listings(cursor=UUID(int=5), max_listings=3)

    assert tuple(x.listing_id.int for x in batch.locators) == (7, 1, 3)
    assert tuple(x.worker_id.int for x in batch.locators) == (17, 11, 13)
    assert batch.starting_cursor == UUID(int=5)
    assert batch.cursor_after(2) == UUID(int=1)
    assert unit.reads == 1
    assert len(unit.calls) == 2
    assert [params["limit"] for _, params in unit.calls] == [3, 2]
    for sql, _ in unit.calls:
        assert "SELECT id AS listing_id, worker_id" in sql
        assert "ORDER BY id ASC LIMIT" in sql
        assert "OFFSET" not in sql and "SKIP LOCKED" not in sql


def test_discovery_stops_after_full_first_segment() -> None:
    unit = ReadUnit(((1, 11), (3, 13), (5, 15)))
    batch = PostgresListingDiscovery(unit).discover_listings(cursor=UUID(int=1), max_listings=1)

    assert tuple(x.listing_id.int for x in batch.locators) == (3,)
    assert len(unit.calls) == 1


@pytest.mark.parametrize("cursor,bound", [(None, 0), (None, True), (None, 1.5), ("1", 1)])
def test_bad_arguments_fail_before_database_checkout(cursor: object, bound: object) -> None:
    unit = ReadUnit(())
    with pytest.raises(ValueError):
        PostgresListingDiscovery(unit).discover_listings(
            cursor=cursor, max_listings=bound  # type: ignore[arg-type]
        )
    assert unit.reads == 0


def test_empty_table_preserves_missing_cursor() -> None:
    unit = ReadUnit(())
    batch = PostgresListingDiscovery(unit).discover_listings(cursor=UUID(int=9), max_listings=2)

    assert batch.locators == ()
    assert batch.cursor_after(0) == UUID(int=9)
    assert unit.reads == 1


def test_second_segment_failure_does_not_return_a_partial_batch() -> None:
    class FailingRead(ReadUnit):
        def execute(self, statement, parameters):  # type: ignore[no-untyped-def]
            if self.calls:
                raise SQLAlchemyError("private driver detail")
            return super().execute(statement, parameters)

    unit = FailingRead(((1, 11), (3, 13)))
    with pytest.raises(DependencyUnavailable) as caught:
        PostgresListingDiscovery(unit).discover_listings(cursor=UUID(int=3), max_listings=2)

    assert "private driver detail" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert unit.reads == 1
