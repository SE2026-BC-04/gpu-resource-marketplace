"""Contract tests for the read-only RESERVED-claim discovery port values and the reusable adapter contract (C-FAUCET).

``ReservedClaimDiscoveryContract`` is a reusable suite: an adapter's test module subclasses it and supplies ``make``,
a factory returning ``(adapter, seed)`` where ``seed`` loads the RESERVED claims to be listed. The suite only uses the
public port, so it runs unchanged against an in-memory fake and against a PostgreSQL adapter.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey
from gpu_marketplace.faucet.discovery import (
    MAX_CURSOR_BYTES,
    ReservedClaimDiscovery,
    ReservedClaimPage,
    ReservedClaimRef,
)

DEPLOYMENT = DeploymentKey(31337, b"\x11" * 20, b"\x22" * 32)
OTHER = DeploymentKey(31337, b"\x11" * 20, b"\x23" * 32)


def cid(n: int) -> bytes:
    return n.to_bytes(32, "big")


def ref(n: int, version: int = 1, expires_at: int = 1_800_000_000) -> ReservedClaimRef:
    return ReservedClaimRef(cid(n), version, expires_at)


def test_ref_accepts_the_exact_shape() -> None:
    item = ref(1, version=3, expires_at=5)
    assert (item.claim_id, item.version, item.expires_at) == (cid(1), 3, 5)


@pytest.mark.parametrize(
    "args",
    [(b"\x00" * 32, 1, 1), (b"\x01" * 31, 1, 1), (cid(1), 0, 1), (cid(1), 1, 0), (cid(1), True, 1), ("x", 1, 1)],
)
def test_ref_refuses_malformed_values(args: tuple[object, ...]) -> None:
    with pytest.raises(ChainValueError):
        ReservedClaimRef(*args)  # type: ignore[arg-type]


def test_an_empty_page_has_no_next_cursor() -> None:
    page = ReservedClaimPage(DEPLOYMENT, (), None)
    assert page.items == () and page.next_cursor is None
    with pytest.raises(ChainValueError):
        ReservedClaimPage(DEPLOYMENT, (), b"\x01")


def test_a_page_is_a_tuple_of_distinct_refs_for_a_real_deployment() -> None:
    assert ReservedClaimPage(DEPLOYMENT, (ref(1), ref(2)), b"\x01").next_cursor == b"\x01"
    with pytest.raises(ChainValueError):
        ReservedClaimPage(DEPLOYMENT, [ref(1)], None)  # type: ignore[arg-type]
    with pytest.raises(ChainValueError):
        ReservedClaimPage(DEPLOYMENT, (ref(1), ref(1, version=2)), None)
    with pytest.raises(ChainValueError):
        ReservedClaimPage(object(), (ref(1),), None)  # type: ignore[arg-type]


@pytest.mark.parametrize("cursor", [b"", b"\x01" * (MAX_CURSOR_BYTES + 1), "x", 1])
def test_a_cursor_is_bounded_opaque_bytes(cursor: object) -> None:
    with pytest.raises(ChainValueError):
        ReservedClaimPage(DEPLOYMENT, (ref(1),), cursor)  # type: ignore[arg-type]
    assert ReservedClaimPage(DEPLOYMENT, (ref(1),), b"\x01" * MAX_CURSOR_BYTES).next_cursor is not None


Seed = Callable[[DeploymentKey, list[ReservedClaimRef]], None]


class ReservedClaimDiscoveryContract:
    """Subclass and implement ``make``; every test below must hold for any adapter of the port."""

    def make(self) -> tuple[ReservedClaimDiscovery, Seed]:
        raise NotImplementedError

    @staticmethod
    def traverse(adapter: ReservedClaimDiscovery, limit: int) -> list[ReservedClaimRef]:
        seen: list[ReservedClaimRef] = []
        cursor = None
        for _ in range(1000):
            page = adapter.list_reserved(DEPLOYMENT, cursor, limit)
            assert page.deployment == DEPLOYMENT and len(page.items) <= limit
            seen.extend(page.items)
            cursor = page.next_cursor
            if cursor is None:
                return seen
        raise AssertionError("traversal did not end")

    def test_nothing_reserved_is_an_empty_final_page(self) -> None:
        adapter, _ = self.make()
        page = adapter.list_reserved(DEPLOYMENT, None, 5)
        assert page.items == () and page.next_cursor is None

    @pytest.mark.parametrize("limit", [1, 2, 3, 7, 100])
    def test_every_claim_is_listed_once_in_one_stable_order(self, limit: int) -> None:
        adapter, seed = self.make()
        seed(DEPLOYMENT, [ref(n, version=n) for n in range(1, 8)])
        first = self.traverse(adapter, limit)
        assert sorted(item.claim_id for item in first) == [cid(n) for n in range(1, 8)]
        assert len({item.claim_id for item in first}) == 7
        assert [item.claim_id for item in self.traverse(adapter, limit)] == [item.claim_id for item in first]

    def test_versions_are_returned_exactly_as_stored(self) -> None:
        adapter, seed = self.make()
        seed(DEPLOYMENT, [ref(1, version=4, expires_at=9), ref(2, version=1, expires_at=7)])
        got = {item.claim_id: (item.version, item.expires_at) for item in self.traverse(adapter, 10)}
        assert got == {cid(1): (4, 9), cid(2): (1, 7)}

    def test_another_deployment_is_never_listed(self) -> None:
        adapter, seed = self.make()
        seed(OTHER, [ref(9)])
        seed(DEPLOYMENT, [ref(1)])
        assert [item.claim_id for item in self.traverse(adapter, 10)] == [cid(1)]

    def test_a_full_last_page_ends_the_traversal(self) -> None:
        adapter, seed = self.make()
        seed(DEPLOYMENT, [ref(1), ref(2)])
        pages = []
        cursor = None
        while True:
            page = adapter.list_reserved(DEPLOYMENT, cursor, 2)
            pages.append(page)
            cursor = page.next_cursor
            if cursor is None:
                break
        assert sum(len(p.items) for p in pages) == 2 and len(pages) <= 2

    @pytest.mark.parametrize("limit", [0, -1, True])
    def test_a_bad_limit_is_refused_before_any_read(self, limit: object) -> None:
        adapter, seed = self.make()
        seed(DEPLOYMENT, [ref(1)])
        with pytest.raises(ChainValueError):
            adapter.list_reserved(DEPLOYMENT, None, limit)  # type: ignore[arg-type]

    def test_a_foreign_deployment_object_is_refused(self) -> None:
        adapter, _ = self.make()
        with pytest.raises(ChainValueError):
            adapter.list_reserved(object(), None, 5)  # type: ignore[arg-type]


class _InMemory:
    """A deterministic fake ordered by claim id; a test double only, not an adapter for production."""

    def __init__(self) -> None:
        self.rows: dict[DeploymentKey, list[ReservedClaimRef]] = {}

    def seed(self, deployment: DeploymentKey, refs: list[ReservedClaimRef]) -> None:
        self.rows.setdefault(deployment, []).extend(refs)

    def list_reserved(self, deployment: DeploymentKey, after: bytes | None, limit: int) -> ReservedClaimPage:
        if not isinstance(deployment, DeploymentKey) or type(limit) is not int or limit < 1:
            raise ChainValueError("arguments")
        ordered = sorted(self.rows.get(deployment, []), key=lambda item: item.claim_id)
        rest = [item for item in ordered if after is None or item.claim_id > after]
        items = tuple(rest[:limit])
        more = len(rest) > limit
        return ReservedClaimPage(deployment, items, items[-1].claim_id if more else None)


class TestInMemoryFakeSatisfiesTheContract(ReservedClaimDiscoveryContract):
    def make(self) -> tuple[ReservedClaimDiscovery, Seed]:
        fake = _InMemory()
        return fake, fake.seed
