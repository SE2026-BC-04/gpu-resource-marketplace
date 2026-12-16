"""TV3's fixed provider-action vectors (PV-002..PV-005, #294 / #295) against ``0025``: the intent, the action row, the apply.

The values are the literals TV3 published, written down here. Nothing is recomputed: no Keccak, no ABI encoding, no
builder. The stream is the vector deployment (chain 31337, registry ``0x2222...``, deployment ``0xdddd...``).

What the database CAN say: the action row carries the vector's selector, calldata, digest, ``business_id`` and
``obligation_id``; the intent's digest, kind and obligation must match that row; ``ck_chain_actions_values`` ties the
selector to ``calldata[0:4]``; the pending expected version is 0 for REGISTER (no ``expectedVersion`` ABI word) and the
row's current version (3 here) for the other three; the apply of the matching event advances the version by one.

What it CANNOT say, and does not test: that the selector belongs to the kind, that ``actionId`` is the LAST call
argument, and which expected version the calldata carries. Those are the relay builder's and validator's checks (TV3;
the version through the calldata-decoded word), see packet section 14. NOT_RUN here: the builder, the relay, the Manager
send path and TV4's snapshot consumer.

Written, not verified: CI is the test run.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, NoResultFound

import test_provider_registrations_postgres as base
from test_provider_registrations_postgres import (  # noqa: F401 - the fixtures are used by name
    GUARD,
    Scene,
    database,
    guard_refusal,
    manager_engine,
)
from test_rollout_readiness_postgres import logins, owner  # noqa: F401 - fixtures

VECTOR_CHAIN = 31337
VECTOR_REGISTRY = bytes.fromhex("22" * 20)
VECTOR_DEPLOYMENT = bytes.fromhex("dd" * 32)
VECTOR_WALLET = bytes.fromhex("3C44CdDdB6a900fa2b585dd299e03d12FA4293BC")
VECTOR_REF = bytes.fromhex("22" * 32)


@dataclass(frozen=True)
class Vector:
    kind: str
    selector: str
    action_id: bytes
    calldata: str
    digest: str
    obligation: str
    expected_version: int


VECTORS = {
    "REGISTER": Vector(
        "REGISTER",
        "ca027f5d",
        bytes.fromhex("a1" * 32),
        "ca027f5d22222222222222222222222222222222222222222222222222222222222222220000000000000000000000003c44cdddb6a900fa2b585dd299e03d12fa4293bca1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1",
        "246daeab38d2842096cf299be85610ada66c7973c6dceeb0cfda978bbb42d4a3",
        "00000000-0000-4000-8000-000000000002",
        0,  # REGISTER has no expectedVersion ABI word
    ),
    "UPDATE": Vector(
        "UPDATE",
        "43f716d4",
        bytes.fromhex("a2" * 32),
        "43f716d422222222222222222222222222222222222222222222222222222222222222220000000000000000000000003c44cdddb6a900fa2b585dd299e03d12fa4293bc0000000000000000000000000000000000000000000000000000000000000003a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2",
        "6f295fe476d05827232db1cbc94f153edb57b67fccd3d60f9207dc0ce8b7b136",
        "00000000-0000-4000-8000-000000000003",
        3,
    ),
    "DEACTIVATE": Vector(
        "DEACTIVATE",
        "bfaf3972",
        bytes.fromhex("a3" * 32),
        "bfaf397222222222222222222222222222222222222222222222222222222222222222220000000000000000000000000000000000000000000000000000000000000003a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3",
        "7603bdcb682ec2fd506ce15c544a288f3bfc02863486e1a5454e7c4e953b717b",
        "00000000-0000-4000-8000-000000000004",
        3,
    ),
    "REACTIVATE": Vector(
        "REACTIVATE",
        "609f33fb",
        bytes.fromhex("a4" * 32),
        "609f33fb22222222222222222222222222222222222222222222222222222222222222220000000000000000000000003c44cdddb6a900fa2b585dd299e03d12fa4293bc0000000000000000000000000000000000000000000000000000000000000003a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4",
        "0e22b95b4542cc4f24bc659df1bc626372ced2043f08cf7fa1663d900c02ae72",
        "00000000-0000-4000-8000-000000000005",
        3,
    ),
}


def test_the_typed_literals_are_the_published_words() -> None:
    """A copy check on the literals above (selector + the static words), not a recomputation of anything."""
    ref, wallet, version = "22" * 32, "0" * 24 + "3c44cdddb6a900fa2b585dd299e03d12fa4293bc", "0" * 63 + "3"
    words = {
        "REGISTER": (ref, wallet),
        "UPDATE": (ref, wallet, version),
        "DEACTIVATE": (ref, version),
        "REACTIVATE": (ref, wallet, version),
    }
    for kind, vector in VECTORS.items():
        assert vector.calldata == vector.selector + "".join(words[kind]) + vector.action_id.hex(), kind
        assert len(vector.digest) == 64


@pytest.fixture
def vector_scene(database, manager_engine, monkeypatch) -> Scene:  # noqa: ANN001, F811
    monkeypatch.setattr(base, "CHAIN", VECTOR_CHAIN)
    monkeypatch.setattr(base, "REGISTRY", VECTOR_REGISTRY)
    monkeypatch.setattr(base, "DEPLOYMENT", VECTOR_DEPLOYMENT)
    monkeypatch.setattr(base, "WALLET", VECTOR_WALLET)
    monkeypatch.setattr(base, "STREAM", {"chain": VECTOR_CHAIN, "contract": VECTOR_REGISTRY, "deployment": VECTOR_DEPLOYMENT})
    scene = Scene(database, manager_engine)
    scene.ref = VECTOR_REF
    return scene


def at_version_three(scene: Scene, kind: str) -> None:
    """The registration the vector is prepared on: absent for REGISTER, version 3 (active, or inactive for REACTIVATE)."""
    if kind == "REGISTER":
        return
    scene.register(wallet=VECTOR_WALLET)
    scene.apply()  # version 1
    scene.prepare("UPDATE")
    scene.apply()  # version 2
    scene.prepare("DEACTIVATE" if kind == "REACTIVATE" else "UPDATE")
    scene.apply()  # version 3
    assert scene.row()["chain_version"] == 3


def insert_action(scene: Scene, vector: Vector, **overrides: object) -> tuple[bytes, bytes]:
    values = base.STREAM | {
        "id": str(uuid4()),
        "action": vector.action_id,
        "kind": f"{vector.kind}_PROVIDER",
        "selector": bytes.fromhex(vector.selector),
        "calldata": bytes.fromhex(vector.calldata),
        "digest": bytes.fromhex(vector.digest),
        "business": VECTOR_REF,
        "obligation": vector.obligation,
    } | overrides
    with scene.owner.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO chain_actions (id, chain_id, target_contract, deployment_id, action_id, kind, selector,"
                " calldata, call_fingerprint, expected_digest, business_id, obligation_id) VALUES (:id, :chain,"
                " :contract, :deployment, :action, :kind, :selector, :calldata, :fingerprint, :digest, :business,"
                " :obligation)"
            ),
            values | {"fingerprint": b"\x00" * 32},
        )
    return values["action"], values["digest"]  # type: ignore[return-value]


def row_or_none(scene: Scene) -> dict[str, object] | None:
    """The registration row, or None before a REGISTER has created it."""
    try:
        return scene.row()
    except NoResultFound:
        return None


def submit(scene: Scene, vector: Vector, action: tuple[bytes, bytes], *, expected: int | None = None) -> None:
    if vector.kind == "REGISTER":
        scene.register(action=action, wallet=VECTOR_WALLET)
    else:
        scene.prepare(vector.kind, action=action, expected=expected)


@pytest.mark.parametrize("kind", tuple(VECTORS))
def test_a_vector_action_is_accepted_stored_exactly_and_applied_with_a_plus_one_version(vector_scene: Scene, kind: str) -> None:
    vector = VECTORS[kind]
    vector_scene.row_id = vector.obligation  # obligation_id = provider_registrations.id
    at_version_three(vector_scene, kind)
    action = insert_action(vector_scene, vector)

    submit(vector_scene, vector, action)

    row = vector_scene.row()
    assert row["pending_kind"] == kind
    assert bytes(row["pending_action_id"]) == vector.action_id
    assert bytes(row["pending_action_digest"]) == bytes.fromhex(vector.digest)
    assert row["pending_expected_version"] == vector.expected_version  # 0 for REGISTER, 3 for the other three
    with vector_scene.owner.connect() as connection:
        stored = connection.execute(
            text(
                "SELECT kind, selector, calldata, expected_digest, business_id, decision, obligation_id::text AS obligation"
                " FROM chain_actions WHERE action_id = :a"
            ),
            {"a": vector.action_id},
        ).one()
    assert stored.kind == f"{kind}_PROVIDER"
    assert bytes(stored.selector).hex() == vector.selector and bytes(stored.calldata).hex() == vector.calldata
    assert bytes(stored.expected_digest).hex() == vector.digest
    assert bytes(stored.business_id) == VECTOR_REF and stored.decision is None
    assert stored.obligation == vector.obligation == str(vector_scene.row_id)

    before = row["chain_version"]
    vector_scene.apply()
    after = vector_scene.row()
    assert after["chain_version"] == before + 1 and after["pending_action_id"] is None
    assert after["chain_active"] == (kind != "DEACTIVATE")


@pytest.mark.parametrize("kind", tuple(VECTORS))
@pytest.mark.parametrize("flaw", ("digest", "kind", "obligation", "expected-version"))
def test_a_vector_intent_that_disagrees_with_its_action_row_is_refused(vector_scene: Scene, kind: str, flaw: str) -> None:
    if flaw == "expected-version" and kind == "REGISTER":
        pytest.skip("REGISTER has no expected version to disagree about: the table CHECK pins it to 0")
    vector = VECTORS[kind]
    vector_scene.row_id = vector.obligation
    at_version_three(vector_scene, kind)
    other_kind = "DEACTIVATE" if kind != "DEACTIVATE" else "UPDATE"
    overrides = {"obligation": {"obligation": str(uuid4())}, "kind": {"kind": f"{other_kind}_PROVIDER"}}.get(flaw, {})
    action = insert_action(vector_scene, vector, **overrides)
    if flaw == "digest":
        action = (action[0], bytes.fromhex("11" * 32))
    before = row_or_none(vector_scene)
    guard_refusal(lambda: submit(vector_scene, vector, action, expected=2 if flaw == "expected-version" else None))
    assert row_or_none(vector_scene) == before  # nothing was taken from the refused intent


@pytest.mark.parametrize("kind", tuple(VECTORS))
def test_a_selector_that_is_not_the_first_four_calldata_bytes_cannot_be_stored(vector_scene: Scene, kind: str) -> None:
    vector = VECTORS[kind]
    vector_scene.row_id = vector.obligation
    with pytest.raises(DBAPIError) as refused:
        insert_action(vector_scene, vector, selector=bytes.fromhex("deadbeef"))
    assert refused.value.orig.diag.constraint_name == "ck_chain_actions_values"
