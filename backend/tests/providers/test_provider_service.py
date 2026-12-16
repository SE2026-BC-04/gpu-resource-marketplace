"""Contract tests of the provider service against DISPOSABLE seams.

``DisposableAuthority`` stands in for the provider store and ``DisposableBindings`` for the wallet store. They
prove the service's own decisions only: nothing here is evidence about the real provider, its guards or its locks.
"""

from __future__ import annotations

import copy
from dataclasses import replace
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.chain_relay.ports import (
    ActionKind,
    ActionState,
    EnqueueResult,
    FinalizedProof,
    PreconditionCode,
    StoredAction,
)
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.providers.ports import PendingIntent, ProviderKind, ProviderRecord, ProviderState
from gpu_marketplace.providers.service import (
    ProviderRegistrationService,
    ProviderServiceError,
    lawful_no_event_close,
)

REGISTRY = DeploymentKey(31337, b"\x22" * 20, b"\xdd" * 32)
USER = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
WORKER = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
ROW = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
REF = b"\x07" * 32
WALLET = b"\x31" * 20
OTHER_WALLET = b"\x32" * 20
TRANSACTION = object()
MUTATIONS = ["register", "update", "deactivate", "reactivate"]


class DisposableGuardRefused(Exception):
    pass


class DisposableBindings:
    def __init__(self) -> None:
        self.active = {(USER, REGISTRY.chain_id): CurrentBinding(uuid4(), WALLET, 1)}
        self.calls = []

    def read_binding(self, user_id, chain_id):
        self.calls.append((user_id, chain_id))
        return self.active.get((user_id, chain_id))


class DisposableWorkers:
    def __init__(self) -> None:
        self.by_user = {USER: WORKER}

    def find_worker_id(self, user_id):
        return self.by_user.get(user_id)


class DisposableAuthority:
    """One row per Worker. ``prepare`` is atomic: nothing is kept when ``enqueue`` raises."""

    def __init__(self) -> None:
        self.rows: dict[UUID, ProviderRecord] = {}
        self.fail: str | None = None
        self.refuse = False

    def seed(self, *, version, active, pending=None):
        finalized = version > 0
        self.rows[WORKER] = ProviderRecord(
            REF,
            ProviderState(
                ROW,
                version,
                active,
                WALLET if finalized else None,
                uuid4() if finalized else None,
                1 if finalized else None,
                pending,
                1,
            ),
        )

    def read(self, stream, provider_ref):
        assert stream == REGISTRY
        if self.fail == "unreadable":
            raise DisposableGuardRefused
        return next((row.state for row in self.rows.values() if row.provider_ref == provider_ref), None)

    def read_for_worker(self, stream, worker_id):
        assert stream == REGISTRY
        return self.rows.get(worker_id)

    def prepare(self, stream, *, row_id, worker_id, provider_ref, intent, enqueue):
        assert stream == REGISTRY
        if self.refuse:
            raise DisposableGuardRefused
        if self.fail == "rolled_back":
            raise CommitOutcomeUnknown
        enqueue(TRANSACTION)
        old = self.rows.get(worker_id)
        state = (
            ProviderState(row_id, 0, False, None, None, None, intent, 1)
            if old is None
            else replace(old.state, pending=intent, version=old.state.version + 1)
        )
        self.rows[worker_id] = ProviderRecord(provider_ref, state)
        if self.fail in ("committed", "unreadable"):
            raise CommitOutcomeUnknown
        return state


class Harness:
    def __init__(self) -> None:
        self.authority = DisposableAuthority()
        self.bindings = DisposableBindings()
        self.workers = DisposableWorkers()
        self.actions = []
        self.held = False
        self.hold_reads = []
        self.enqueue_result = EnqueueResult.CREATED
        self.service = ProviderRegistrationService(
            REGISTRY,
            workers=self.workers,
            bindings=self.bindings,
            authority=self.authority,
            worker_is_held=self._held,
            enqueue_action=self._enqueue,
        )

    def _held(self, transaction, worker_id):
        self.hold_reads.append((transaction, worker_id))
        return self.held

    def _enqueue(self, transaction, action):
        assert transaction is TRANSACTION
        self.actions.append(action)
        return self.enqueue_result

    def run(self, operation, principal=None, *, expected_version=3):
        principal = principal or AuthenticatedPrincipal(USER, "WORKER")
        method = getattr(self.service, operation)
        if operation == "register":
            return method(principal)
        return method(principal, expected_version=expected_version)

    def ready(self, operation):
        """The finalized state in which ``operation`` is legal."""
        if operation != "register":
            self.authority.seed(version=3, active=operation != "reactivate")
        return self

    def refused(self, operation, code, **arguments):
        before = dict(self.authority.rows)
        with pytest.raises(ProviderServiceError) as error:
            self.run(operation, **arguments)
        assert error.value.code == code
        assert self.authority.rows == before


@pytest.fixture
def harness():
    return Harness()


@pytest.mark.parametrize(
    ("operation", "kind", "action_kind"),
    [
        ("register", ProviderKind.REGISTER, ActionKind.REGISTER_PROVIDER),
        ("update", ProviderKind.UPDATE, ActionKind.UPDATE_PROVIDER),
        ("deactivate", ProviderKind.DEACTIVATE, ActionKind.DEACTIVATE_PROVIDER),
        ("reactivate", ProviderKind.REACTIVATE, ActionKind.REACTIVATE_PROVIDER),
    ],
)
def test_accepted_request_records_one_canonical_intent(harness, operation, kind, action_kind):
    harness.ready(operation)
    accepted = harness.run(operation)
    (action,) = harness.actions
    record = harness.authority.rows[WORKER]
    intent = record.state.pending

    assert (accepted.kind, accepted.action_id, accepted.row_id) == (kind, action.action_id, record.state.row_id)
    assert accepted.provider_ref == record.provider_ref == action.business_id
    assert action.kind is action_kind
    assert action.obligation_id == record.state.row_id
    assert (intent.kind, intent.action_id, intent.action_digest) == (kind, action.action_id, action.expected_digest)
    assert intent.expected_version == (0 if operation == "register" else 3)
    if operation == "deactivate":
        assert (intent.binding_id, intent.binding_version, intent.wallet) == (None, None, None)
    else:
        binding = harness.bindings.active[(USER, REGISTRY.chain_id)]
        assert (intent.binding_id, intent.binding_version, intent.wallet) == (binding.binding_id, 1, WALLET)


@pytest.mark.parametrize("operation", MUTATIONS)
def test_finalized_columns_are_never_written_optimistically(harness, operation):
    harness.ready(operation)
    before = harness.authority.rows.get(WORKER)
    harness.run(operation)
    state = harness.authority.rows[WORKER].state
    finalized = (state.chain_version, state.chain_active, state.wallet)
    assert finalized == ((0, False, None) if before is None else (3, before.state.chain_active, WALLET))


def test_register_identifiers_are_fresh_random_values(harness):
    first = harness.run("register")
    second = Harness().run("register")
    assert first.provider_ref != second.provider_ref and first.action_id != second.action_id
    assert first.provider_ref != first.action_id and any(first.provider_ref)


@pytest.mark.parametrize("operation", MUTATIONS)
@pytest.mark.parametrize(
    ("principal", "code"),
    [
        (None, "UNAUTHORIZED"),
        (AuthenticatedPrincipal(USER, "CLIENT"), "FORBIDDEN"),
        (AuthenticatedPrincipal(USER, "ADMIN"), "FORBIDDEN"),
        (AuthenticatedPrincipal(USER, "WORKER", "SUSPENDED"), "UNAUTHORIZED"),
    ],
)
def test_only_an_active_worker_account_may_ask(harness, operation, principal, code):
    harness.ready(operation)
    with pytest.raises(ProviderServiceError) as error:
        method = getattr(harness.service, operation)
        method(principal) if operation == "register" else method(principal, expected_version=3)
    assert error.value.code == code
    assert harness.actions == []


@pytest.mark.parametrize("operation", MUTATIONS)
def test_another_account_reaches_no_registration(harness, operation):
    harness.ready(operation)
    harness.refused(operation, "WORKER_PROFILE_REQUIRED", principal=AuthenticatedPrincipal(uuid4(), "WORKER"))
    assert harness.actions == []


@pytest.mark.parametrize("operation", ["update", "deactivate", "reactivate"])
def test_unregistered_worker_cannot_change_a_provider(harness, operation):
    harness.refused(operation, "NOT_REGISTERED")


def test_a_second_registration_is_refused(harness):
    harness.authority.seed(version=3, active=True)
    harness.refused("register", "ALREADY_REGISTERED")


@pytest.mark.parametrize("operation", ["update", "deactivate", "reactivate"])
@pytest.mark.parametrize("expected", [0, 2, 4, True, "3"])
def test_stale_or_malformed_version_is_refused(harness, operation, expected):
    harness.ready(operation)
    harness.refused(operation, "STALE_VERSION", expected_version=expected)
    assert harness.actions == []


def test_a_wallet_that_returned_to_its_old_value_does_not_revive_an_old_version(harness):
    """ABA: A -> B -> A on chain is version 3; a request made at version 1 sees the same wallet and is still stale."""
    harness.authority.seed(version=3, active=True)
    harness.refused("update", "STALE_VERSION", expected_version=1)


def test_rebinding_the_same_address_uses_the_new_binding_identity(harness):
    harness.authority.seed(version=3, active=True)
    old = harness.authority.rows[WORKER].state.binding_id
    current = CurrentBinding(uuid4(), WALLET, 3)
    harness.bindings.active[(USER, REGISTRY.chain_id)] = current
    harness.run("update")
    intent = harness.authority.rows[WORKER].state.pending
    assert (intent.binding_id, intent.binding_version) == (current.binding_id, 3)
    assert intent.binding_id != old


def test_a_new_wallet_comes_only_from_the_current_binding(harness):
    harness.authority.seed(version=3, active=True)
    harness.bindings.active[(USER, REGISTRY.chain_id)] = CurrentBinding(uuid4(), OTHER_WALLET, 2)
    harness.run("update")
    assert harness.authority.rows[WORKER].state.pending.wallet == OTHER_WALLET
    assert OTHER_WALLET in harness.actions[0].calldata


@pytest.mark.parametrize(("operation", "active"), [("update", False), ("deactivate", False), ("reactivate", True)])
def test_transition_the_contract_cannot_make_is_refused(harness, operation, active):
    harness.authority.seed(version=3, active=active)
    harness.refused(operation, "INVALID_TRANSITION")
    assert harness.actions == []


@pytest.mark.parametrize("operation", ["register", "update", "reactivate"])
@pytest.mark.parametrize("bound_on_chain", [None, 1])
def test_without_an_active_binding_on_this_chain_nothing_is_recorded(harness, operation, bound_on_chain):
    harness.ready(operation)
    binding = harness.bindings.active.pop((USER, REGISTRY.chain_id))
    if bound_on_chain is not None:
        harness.bindings.active[(USER, bound_on_chain)] = binding
    harness.refused(operation, "NO_ACTIVE_BINDING")
    assert harness.actions == [] and harness.bindings.calls == [(USER, REGISTRY.chain_id)]


def test_deactivation_needs_no_wallet_and_no_cleared_hold(harness):
    harness.ready("deactivate")
    harness.bindings.active.clear()
    harness.held = True
    harness.run("deactivate")
    assert harness.bindings.calls == [] and len(harness.actions) == 1


@pytest.mark.parametrize("operation", ["register", "update", "reactivate"])
def test_a_held_worker_is_refused_inside_the_preparing_transaction(harness, operation):
    harness.ready(operation)
    harness.held = True
    harness.refused(operation, "WORKER_HELD")
    assert harness.actions == [] and harness.hold_reads == [(TRANSACTION, WORKER)]


@pytest.mark.parametrize("result", [EnqueueResult.ACTION_CONFLICT, EnqueueResult.ALREADY_RECORDED])
def test_an_action_that_was_not_newly_created_leaves_no_intent(harness, result):
    harness.ready("update")
    harness.enqueue_result = result
    harness.refused("update", "ACTION_CONFLICT")


@pytest.mark.parametrize("operation", ["update", "deactivate"])
def test_a_refusal_of_the_authority_propagates_and_fails_closed(harness, operation):
    harness.ready(operation)
    harness.authority.refuse = True
    with pytest.raises(DisposableGuardRefused):
        harness.run(operation)
    assert harness.actions == []


@pytest.mark.parametrize("operation", MUTATIONS)
def test_unknown_commit_that_did_commit_is_read_back_as_the_same_action(harness, operation):
    harness.ready(operation)
    harness.authority.fail = "committed"
    accepted = harness.run(operation)
    assert [action.action_id for action in harness.actions] == [accepted.action_id]


@pytest.mark.parametrize("failure", ["rolled_back", "unreadable"])
def test_unknown_commit_without_a_readback_of_our_action_is_unknown(harness, failure):
    harness.ready("update")
    harness.authority.fail = failure
    with pytest.raises(ProviderServiceError) as error:
        harness.run("update")
    assert error.value.code == "OUTCOME_UNKNOWN"
    assert len(harness.actions) <= 1


class ContradictingAuthority(DisposableAuthority):
    """The COMMIT answer is lost and the readback shows our action id with something else changed."""

    def __init__(self, **changes) -> None:
        super().__init__()
        self.changes = changes

    def read(self, stream, provider_ref):
        state = super().read(stream, provider_ref)
        row_id = self.changes.get("row_id", state.row_id)
        pending = dict(self.changes.get("pending", {}))
        intent = copy.copy(state.pending)
        for name, value in pending.items():
            object.__setattr__(intent, name, value)  # past the type's own checks: a readback that contradicts itself
        return replace(state, row_id=row_id, pending=intent)


@pytest.mark.parametrize(
    "changes",
    [
        {"row_id": uuid4()},
        {"pending": {"kind": ProviderKind.REACTIVATE}},
        {"pending": {"action_digest": b"\x09" * 32}},
        {"pending": {"expected_version": 2}},
        {"pending": {"binding_id": uuid4()}},
        {"pending": {"binding_version": 2}},
        {"pending": {"wallet": OTHER_WALLET}},
        {"pending": {"binding_id": None, "binding_version": None, "wallet": None}},
    ],
)
def test_unknown_commit_read_back_with_a_contradicting_field_is_unknown(harness, changes):
    harness.authority = ContradictingAuthority(**changes)
    harness.service._authority = harness.authority
    harness.ready("update")
    harness.authority.fail = "committed"
    with pytest.raises(ProviderServiceError) as error:
        harness.run("update")
    assert error.value.code == "OUTCOME_UNKNOWN"
    assert len(harness.actions) == 1


def _pending(kind=ProviderKind.UPDATE):
    bound = kind is not ProviderKind.DEACTIVATE
    return PendingIntent(
        kind,
        b"\x01" * 32,
        b"\x02" * 32,
        0 if kind is ProviderKind.REGISTER else 3,
        uuid4() if bound else None,
        1 if bound else None,
        WALLET if bound else None,
    )


@pytest.mark.parametrize("operation", MUTATIONS)
def test_an_open_action_blocks_every_further_request(harness, operation):
    harness.authority.seed(version=3, active=True, pending=_pending())
    harness.refused(operation, "ALREADY_REGISTERED" if operation == "register" else "PENDING_ACTION")
    assert harness.actions == []


def _closing(kind=ProviderKind.UPDATE, **changes):
    """A pending intent with the stored action and state that lawfully close it."""
    pending = _pending(kind)
    stored = StoredAction(
        uuid4(),
        REGISTRY,
        pending.action_id,
        ActionKind(f"{kind.value}_PROVIDER"),
        pending.action_digest,
        ROW,
        b"\x03" * 32,
    )
    state = ActionState(stored.action_ref, "NOT_APPLICABLE", 2, None)
    return pending, replace(stored, **changes.get("stored", {})), replace(state, **changes.get("state", {}))


def _proof(pending, **changes):
    """The reconciliation proof of the same action; a disposable value, not A-RELAY's."""
    proof = FinalizedProof(
        REGISTRY,
        pending.action_id,
        9,
        b"\x04" * 32,
        b"\x00" * 32,
        None,
        PreconditionCode.PROVIDER_VERSION_PASSED,
    )
    return replace(proof, **changes)


CLOSABLE = [ProviderKind.UPDATE, ProviderKind.DEACTIVATE, ProviderKind.REACTIVATE]


@pytest.mark.parametrize("kind", CLOSABLE)
def test_only_reconciled_not_applicable_evidence_allows_a_no_event_close(kind):
    pending, stored, state = _closing(kind)
    assert lawful_no_event_close(REGISTRY, ROW, pending, stored, state, _proof(pending)) is True


@pytest.mark.parametrize("kind", CLOSABLE)
def test_a_not_applicable_state_without_the_proof_is_not_enough(kind):
    pending, stored, state = _closing(kind)
    assert lawful_no_event_close(REGISTRY, ROW, pending, stored, state) is False
    assert lawful_no_event_close(REGISTRY, ROW, pending, stored, state, None) is False


@pytest.mark.parametrize(
    "changes",
    [
        {"precondition_code": None},
        {"precondition_code": "PROVIDER_VERSION_PASSED"},
        {"precondition_code": PreconditionCode.ESCROW_STATE_PASSED},
        {"precondition_code": PreconditionCode.ESCROW_EXPIRED},
        {"precondition_code": PreconditionCode.CLAIM_EXPIRED},
        {"action_id": b"\x09" * 32},
        {"deployment": DeploymentKey(31337, b"\x23" * 20, b"\xdd" * 32)},
        {"digest_at_block": b"\x02" * 32},
        {"event": (b"\x05" * 32, 0)},
    ],
)
def test_a_missing_wrong_or_foreign_proof_is_refused(changes):
    pending, stored, state = _closing()
    assert lawful_no_event_close(REGISTRY, ROW, pending, stored, state, _proof(pending, **changes)) is False


@pytest.mark.parametrize(
    "changes",
    [
        {"state": {"state": "PENDING"}},
        {"state": {"state": "SUCCEEDED"}},
        {"state": {"state": "CONFLICT"}},
        {"state": {"quarantine_reason": "operator"}},
        {"state": {"action_ref": uuid4()}},
        {"stored": {"action_id": b"\x09" * 32}},
        {"stored": {"expected_digest": b"\x09" * 32}},
        {"stored": {"obligation_id": uuid4()}},
        {"stored": {"kind": ActionKind.DEACTIVATE_PROVIDER}},
        {"stored": {"deployment": DeploymentKey(31337, b"\x23" * 20, b"\xdd" * 32)}},
    ],
)
def test_no_event_close_refuses_anything_else(changes):
    pending, stored, state = _closing(**changes)
    assert lawful_no_event_close(REGISTRY, ROW, pending, stored, state, _proof(pending)) is False


def test_registration_has_no_lawful_no_event_close_and_absence_is_not_evidence():
    pending, stored, state = _closing(ProviderKind.REGISTER)
    assert lawful_no_event_close(REGISTRY, ROW, pending, stored, state, _proof(pending)) is False
    pending, stored, state = _closing()
    assert lawful_no_event_close(REGISTRY, ROW, pending, None, state, _proof(pending)) is False
    assert lawful_no_event_close(REGISTRY, ROW, pending, stored, None, _proof(pending)) is False
