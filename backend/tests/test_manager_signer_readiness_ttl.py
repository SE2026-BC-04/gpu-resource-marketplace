"""P2C-SIGN / KL-34, review R01: the proof TTL also bounds the exchange itself.

``proof_expires_at`` stays the snapshot's database time plus the TTL. Independently, the
monotonic time spent since just before the snapshot read must stay below the TTL, both when
the request is sent and when readiness is granted; equality is expired.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from gpu_marketplace.manager.allocation_ports import SignerReadiness
from gpu_marketplace.manager.signer_readiness import SignerNotReadyReason as Reason
from test_manager_signer_readiness import DB_NOW, World, _assert_not_ready


@pytest.fixture
def world() -> World:
    return World()


def _slow_snapshot(world: World, seconds: float) -> None:
    read = world.keys.read_active_worker_keys

    def slow(worker_id):
        snapshot = read(worker_id)
        world.clock.elapsed += seconds
        return snapshot

    world.keys.read_active_worker_keys = slow


def _verify(world: World, **budgets):
    # TTL shorter than the nonce lifetime: only the TTL check can refuse these.
    return world.verifier(proof_ttl_seconds=2.0, nonce_lifetime_seconds=3.0, **budgets).verify(world.worker_id)


@pytest.mark.parametrize("seconds", [2.0, 5.0], ids=["boundary", "past"])
def test_kl34_a_snapshot_as_slow_as_the_ttl_sends_nothing(world, seconds) -> None:
    _slow_snapshot(world, seconds)

    _assert_not_ready(world, _verify(world), Reason.PROOF_EXPIRED)
    assert "http" not in world.events


@pytest.mark.parametrize("delay", [2.0, 2.5], ids=["boundary", "past"])
def test_kl34_a_response_as_late_as_the_ttl_grants_nothing(world, delay) -> None:
    world.signer.delay = delay

    _assert_not_ready(world, _verify(world), Reason.PROOF_EXPIRED)


def test_kl34_snapshot_and_response_time_are_added_together(world) -> None:
    _slow_snapshot(world, 1.0)
    world.signer.delay = 1.0

    _assert_not_ready(world, _verify(world), Reason.PROOF_EXPIRED)
    assert "http" in world.events


def test_kl34_just_inside_the_ttl_is_ready_with_the_database_expiry(world) -> None:
    _slow_snapshot(world, 1.0)
    world.signer.delay = 0.5

    outcome = _verify(world)

    assert type(outcome) is SignerReadiness
    assert outcome.proof_expires_at == DB_NOW + timedelta(seconds=2.0)
