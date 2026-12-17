"""TV5 admission consumer against the canonical B-ADMIT PostgreSQL providers.

These cases reuse #292's disposable database and exact provider fixtures. The
provider-owned tests exercise the SQL capability directly; this module adds
only consumer-to-provider wiring and authenticated principal behavior.
"""

from __future__ import annotations

from uuid import uuid4

from pytest import FixtureRequest
from test_escrow_admission_postgres import (  # noqa: F401
    admission,
    candidate,
    counts,
    database,
    decision,
    funded_intent,
    logins,
    market,
    owner,
    rolled_out,
    script,
    seed_escrow,
    shipped,
    store,
    terms,
    unit,
)

from gpu_marketplace.escrow_intents.admission import AdmitOutcome, AdmitResult
from gpu_marketplace.escrow_intents.admission_consumer import AdmissionConsumer
from gpu_marketplace.identity.principal import AuthenticatedPrincipal


def test_consumer_does_not_queue_a_funded_intent_before_finalized_bound(
    request: FixtureRequest,
) -> None:
    candidate_engine = request.getfixturevalue("candidate")
    admission_provider = request.getfixturevalue("admission")
    market_value = request.getfixturevalue("market")
    intent_store = request.getfixturevalue("store")
    intent_id = funded_intent(intent_store, market_value)
    seed_escrow(candidate_engine, terms(), state=1)
    consumer = AdmissionConsumer(store=intent_store, admission=admission_provider)

    outcome = consumer.admit(
        principal=AuthenticatedPrincipal(user_id=market_value[0], role="CLIENT"),
        intent_id=intent_id,
    )

    assert outcome == AdmitOutcome(AdmitResult.ESCROW_NOT_FINALIZED, None)
    assert decision(candidate_engine, intent_id) == ("PENDING", None, False)
    assert counts(candidate_engine) == {
        "jobs": 0,
        "simulation_references": 0,
        "allocations": 0,
        "chain_actions": 0,
    }


def test_consumer_exposes_only_the_canonical_job_after_bound_and_replays_it(
    request: FixtureRequest,
) -> None:
    candidate_engine = request.getfixturevalue("candidate")
    admission_provider = request.getfixturevalue("admission")
    market_value = request.getfixturevalue("market")
    intent_store = request.getfixturevalue("store")
    intent_id = funded_intent(intent_store, market_value)
    seed_escrow(candidate_engine, terms())
    consumer = AdmissionConsumer(store=intent_store, admission=admission_provider)
    principal = AuthenticatedPrincipal(user_id=market_value[0], role="CLIENT")

    first = consumer.admit(principal=principal, intent_id=intent_id)
    replay = consumer.admit(principal=principal, intent_id=intent_id)

    assert first.result is AdmitResult.ADMITTED
    assert first.job_id is not None
    assert replay.result is AdmitResult.ALREADY_ADMITTED
    assert replay.job_id == first.job_id
    assert decision(candidate_engine, intent_id) == (
        "ADMITTED",
        first.job_id,
        True,
    )
    assert counts(candidate_engine) == {
        "jobs": 1,
        "simulation_references": 1,
        "allocations": 0,
        "chain_actions": 0,
    }


def test_consumer_cross_client_readback_is_not_found_and_creates_no_job(
    request: FixtureRequest,
) -> None:
    candidate_engine = request.getfixturevalue("candidate")
    admission_provider = request.getfixturevalue("admission")
    market_value = request.getfixturevalue("market")
    intent_store = request.getfixturevalue("store")
    intent_id = funded_intent(intent_store, market_value)
    consumer = AdmissionConsumer(store=intent_store, admission=admission_provider)

    outcome = consumer.admit(
        principal=AuthenticatedPrincipal(user_id=uuid4(), role="CLIENT"),
        intent_id=intent_id,
    )

    assert outcome == AdmitOutcome(AdmitResult.INTENT_NOT_FOUND, None)
    assert decision(candidate_engine, intent_id) == ("PENDING", None, False)
    assert counts(candidate_engine)["jobs"] == 0
