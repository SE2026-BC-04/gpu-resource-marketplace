from __future__ import annotations

import pytest

from gpu_marketplace.chain_index.domain_events import (
    DomainContract,
    DomainEventFault,
    FinalizedBoundary,
    FaucetMintObservation,
    ProviderEventKind,
    ProviderFinalizedObservation,
    ResultAnchorObservation,
    decode_finalized_domain_batch,
    decode_finalized_domain_log,
    domain_event_topics_from_cabi,
    require_current_generation,
)
from gpu_marketplace.common.a_rpc_manifest import load_cabi_artifacts
from gpu_marketplace.common.chain_values import DeploymentKey


REGISTRY = DeploymentKey(31337, bytes.fromhex("11" * 20), bytes.fromhex("aa" * 32))
TOKEN = DeploymentKey(31337, bytes.fromhex("22" * 20), bytes.fromhex("bb" * 32))
ANCHOR = DeploymentKey(31337, bytes.fromhex("33" * 20), bytes.fromhex("cc" * 32))
BLOCKS = {0: bytes.fromhex("01" * 32), 1: bytes.fromhex("02" * 32)}
GENERATION = 7


def hx(value: bytes) -> str:
    return "0x" + value.hex()


def word(value: int | bytes) -> bytes:
    return value.to_bytes(32, "big") if isinstance(value, int) else value


def address_word(value: bytes) -> bytes:
    assert len(value) == 20
    return bytes(12) + value


@pytest.fixture(scope="module")
def topics():
    artifacts = load_cabi_artifacts()
    result = domain_event_topics_from_cabi(artifacts)
    assert set(result[DomainContract.GPU_REGISTRY].values()) == {
        "ProviderRegistered", "ProviderUpdated", "ProviderDeactivated", "ProviderReactivated"
    }
    assert set(result[DomainContract.COMPUTE_TOKEN].values()) == {"FaucetClaimMinted"}
    assert set(result[DomainContract.RESULT_ANCHOR].values()) == {"ResultAnchored"}
    return result


def boundary(stream: DeploymentKey, contract: DomainContract, generation: int = GENERATION):
    return FinalizedBoundary(stream, contract, stream.chain_id, generation, BLOCKS)


def event_log(stream, topic, topics_after, data, *, block=1, tx=101, index=2):
    return {
        "address": hx(stream.contract),
        "blockNumber": hex(block),
        "blockHash": hx(BLOCKS[block]),
        "transactionHash": hx(word(tx)),
        "logIndex": hex(index),
        "topics": [hx(topic), *(hx(item) for item in topics_after)],
        "data": hx(data),
        "removed": False,
    }


def event_topic(inventory, contract, name):
    return next(topic for topic, event_name in inventory[contract].items() if event_name == name)


@pytest.mark.parametrize(
    "name,kind,wallet",
    [
        ("ProviderRegistered", ProviderEventKind.REGISTER, bytes.fromhex("44" * 20)),
        ("ProviderUpdated", ProviderEventKind.UPDATE, bytes.fromhex("45" * 20)),
        ("ProviderReactivated", ProviderEventKind.REACTIVATE, bytes.fromhex("46" * 20)),
    ],
)
def test_registry_finalized_events_decode_exact_pending_action_identity(topics, name, kind, wallet):
    provider_ref, action_id, digest = word(5), word(6), word(7)
    raw = event_log(
        REGISTRY, event_topic(topics, DomainContract.GPU_REGISTRY, name),
        [provider_ref, address_word(wallet), action_id], word(9) + digest,
    )
    decoded = decode_finalized_domain_log(raw, boundary(REGISTRY, DomainContract.GPU_REGISTRY), topics)

    assert isinstance(decoded, ProviderFinalizedObservation)
    assert decoded.kind is kind
    assert decoded.provider_ref == provider_ref
    assert decoded.wallet == wallet
    assert decoded.chain_version == 9
    assert decoded.action_id == action_id
    assert decoded.action_digest == digest
    assert decoded.identity.event_key == (REGISTRY.chain_id, word(101), 2)
    assert decoded.identity.generation == GENERATION


def test_registry_deactivation_has_no_wallet_and_retains_canonical_event_key(topics):
    provider_ref, action_id, digest = word(5), word(6), word(7)
    raw = event_log(
        REGISTRY, event_topic(topics, DomainContract.GPU_REGISTRY, "ProviderDeactivated"),
        [provider_ref, action_id], word(10) + digest,
    )
    decoded = decode_finalized_domain_log(raw, boundary(REGISTRY, DomainContract.GPU_REGISTRY), topics)

    assert isinstance(decoded, ProviderFinalizedObservation)
    assert decoded.kind is ProviderEventKind.DEACTIVATE
    assert decoded.wallet is None
    assert decoded.chain_version == 10
    assert decoded.identity.event.block_number == 1


def test_faucet_mint_observation_preserves_claim_recipient_amount_and_digest(topics):
    claim_id, recipient, digest = word(12), bytes.fromhex("66" * 20), word(13)
    raw = event_log(
        TOKEN, event_topic(topics, DomainContract.COMPUTE_TOKEN, "FaucetClaimMinted"),
        [claim_id, address_word(recipient)], word(500) + digest,
    )
    decoded = decode_finalized_domain_log(raw, boundary(TOKEN, DomainContract.COMPUTE_TOKEN), topics)

    assert isinstance(decoded, FaucetMintObservation)
    assert (decoded.claim_id, decoded.recipient, decoded.amount, decoded.action_digest) == (
        claim_id, recipient, 500, digest
    )
    assert decoded.identity.stream == TOKEN


def test_result_anchor_observation_preserves_anchor_commitment_scheme_and_action(topics):
    anchor_id, action_id, digest, commitment = word(21), word(22), word(23), word(24)
    raw = event_log(
        ANCHOR, event_topic(topics, DomainContract.RESULT_ANCHOR, "ResultAnchored"),
        [anchor_id, action_id], commitment + word(2) + digest,
    )
    decoded = decode_finalized_domain_log(raw, boundary(ANCHOR, DomainContract.RESULT_ANCHOR), topics)

    assert isinstance(decoded, ResultAnchorObservation)
    assert (decoded.anchor_id, decoded.commitment, decoded.scheme_version) == (anchor_id, commitment, 2)
    assert (decoded.action_id, decoded.action_digest) == (action_id, digest)
    assert decoded.identity.event_key == (ANCHOR.chain_id, word(101), 2)


def test_replay_has_the_same_immutable_canonical_identity(topics):
    raw = event_log(
        TOKEN, event_topic(topics, DomainContract.COMPUTE_TOKEN, "FaucetClaimMinted"),
        [word(12), address_word(bytes.fromhex("66" * 20))], word(500) + word(13),
    )
    stream = boundary(TOKEN, DomainContract.COMPUTE_TOKEN)
    first = decode_finalized_domain_log(raw, stream, topics)
    replay = decode_finalized_domain_log(dict(raw), stream, topics)

    assert replay == first
    assert replay.identity.event_key == first.identity.event_key


def test_domain_batch_sorts_log_order_and_rejects_duplicate_event_identity(topics):
    first = event_log(
        TOKEN, event_topic(topics, DomainContract.COMPUTE_TOKEN, "FaucetClaimMinted"),
        [word(12), address_word(bytes.fromhex("66" * 20))], word(500) + word(13),
        block=1, tx=101, index=3,
    )
    earlier = event_log(
        TOKEN, event_topic(topics, DomainContract.COMPUTE_TOKEN, "FaucetClaimMinted"),
        [word(14), address_word(bytes.fromhex("67" * 20))], word(600) + word(15),
        block=0, tx=100, index=4,
    )
    decoded = decode_finalized_domain_batch(
        [first, earlier], boundary(TOKEN, DomainContract.COMPUTE_TOKEN), topics
    )
    assert [(item.identity.event.block_number, item.identity.event.log_index) for item in decoded] == [
        (0, 4), (1, 3)
    ]

    with pytest.raises(DomainEventFault, match="DUPLICATE_EVENT_IDENTITY"):
        decode_finalized_domain_batch(
            [first, dict(first)], boundary(TOKEN, DomainContract.COMPUTE_TOKEN), topics
        )


def test_malformed_item_aborts_whole_batch_without_partial_result(topics):
    good = event_log(
        TOKEN, event_topic(topics, DomainContract.COMPUTE_TOKEN, "FaucetClaimMinted"),
        [word(12), address_word(bytes.fromhex("66" * 20))], word(500) + word(13),
    )
    malformed = dict(good)
    malformed["data"] = "0x01"

    with pytest.raises(DomainEventFault, match="MALFORMED_EVENT_DATA"):
        decode_finalized_domain_batch(
            [good, malformed], boundary(TOKEN, DomainContract.COMPUTE_TOKEN), topics
        )


def test_wrong_deployment_address_is_rejected(topics):
    raw = event_log(
        TOKEN, event_topic(topics, DomainContract.COMPUTE_TOKEN, "FaucetClaimMinted"),
        [word(12), address_word(bytes.fromhex("66" * 20))], word(500) + word(13),
    )
    with pytest.raises(DomainEventFault, match="WRONG_DEPLOYMENT"):
        decode_finalized_domain_log(raw, boundary(REGISTRY, DomainContract.GPU_REGISTRY), topics)


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("removed", "REMOVED_FINALIZED_LOG"),
        ("bad_topics", "MALFORMED_TOPICS"),
        ("bad_topic_address", "MALFORMED_ADDRESS_TOPIC"),
        ("zero_claim", "MALFORMED_CLAIM_ID"),
        ("zero_amount", "MALFORMED_MINT_AMOUNT"),
        ("bad_digest", "MALFORMED_ACTION_DIGEST"),
        ("unknown_topic", "UNKNOWN_DOMAIN_EVENT"),
    ],
)
def test_malformed_or_untrusted_event_is_rejected_with_typed_reason(topics, mutation, reason):
    raw = event_log(
        TOKEN, event_topic(topics, DomainContract.COMPUTE_TOKEN, "FaucetClaimMinted"),
        [word(12), address_word(bytes.fromhex("66" * 20))], word(500) + word(13),
    )
    if mutation == "removed":
        raw["removed"] = True
    elif mutation == "bad_topics":
        raw["topics"] = []
    elif mutation == "bad_topic_address":
        raw["topics"][2] = hx(b"\x01" + bytes(31))
    elif mutation == "zero_claim":
        raw["topics"][1] = hx(bytes(32))
    elif mutation == "zero_amount":
        raw["data"] = hx(bytes(32) + word(13))
    elif mutation == "bad_digest":
        raw["data"] = hx(word(500) + bytes(32))
    elif mutation == "unknown_topic":
        raw["topics"][0] = hx(word(999))
    with pytest.raises(DomainEventFault, match=reason):
        decode_finalized_domain_log(raw, boundary(TOKEN, DomainContract.COMPUTE_TOKEN), topics)


def test_pending_height_is_never_decoded_or_projected(topics):
    raw = event_log(
        TOKEN, event_topic(topics, DomainContract.COMPUTE_TOKEN, "FaucetClaimMinted"),
        [word(12), address_word(bytes.fromhex("66" * 20))], word(500) + word(13),
    )
    raw["blockNumber"] = "0x2"
    raw["blockHash"] = hx(word(2))
    with pytest.raises(DomainEventFault, match="NOT_FINALIZED"):
        decode_finalized_domain_log(raw, boundary(TOKEN, DomainContract.COMPUTE_TOKEN), topics)


def test_finalized_block_hash_mismatch_is_classified_for_quarantine(topics):
    raw = event_log(
        TOKEN, event_topic(topics, DomainContract.COMPUTE_TOKEN, "FaucetClaimMinted"),
        [word(12), address_word(bytes.fromhex("66" * 20))], word(500) + word(13),
    )
    raw["blockHash"] = hx(word(99))
    with pytest.raises(DomainEventFault, match="FINALIZED_REORG"):
        decode_finalized_domain_log(raw, boundary(TOKEN, DomainContract.COMPUTE_TOKEN), topics)


def test_generation_fence_rejects_stale_projection_batch(topics):
    raw = event_log(
        TOKEN, event_topic(topics, DomainContract.COMPUTE_TOKEN, "FaucetClaimMinted"),
        [word(12), address_word(bytes.fromhex("66" * 20))], word(500) + word(13),
    )
    decoded = decode_finalized_domain_log(raw, boundary(TOKEN, DomainContract.COMPUTE_TOKEN), topics)

    require_current_generation([decoded], GENERATION)
    with pytest.raises(DomainEventFault, match="STALE_GENERATION"):
        require_current_generation([decoded], GENERATION + 1)


def test_deployment_block_zero_is_a_valid_finalized_boundary(topics):
    boundary_zero = FinalizedBoundary(
        TOKEN, DomainContract.COMPUTE_TOKEN, TOKEN.chain_id, 0, {0: bytes.fromhex("01" * 32)}
    )
    raw = event_log(
        TOKEN, event_topic(topics, DomainContract.COMPUTE_TOKEN, "FaucetClaimMinted"),
        [word(12), address_word(bytes.fromhex("66" * 20))], word(500) + word(13), block=0,
    )
    decoded = decode_finalized_domain_log(raw, boundary_zero, topics)
    assert decoded.identity.event.block_number == 0
    assert decoded.identity.generation == 0


def test_chain_id_mismatch_fails_closed():
    with pytest.raises(DomainEventFault, match="CHAIN_ID_MISMATCH"):
        FinalizedBoundary(TOKEN, DomainContract.COMPUTE_TOKEN, 1, 0, BLOCKS)


def test_generation_boundary_rejects_noncontiguous_or_mutable_hash_input():
    mutable = dict(BLOCKS)
    result = FinalizedBoundary(TOKEN, DomainContract.COMPUTE_TOKEN, TOKEN.chain_id, 0, mutable)
    mutable[2] = bytes.fromhex("03" * 32)
    assert 2 not in result.block_hashes
    with pytest.raises(DomainEventFault, match="NONCONTIGUOUS_FINALIZED_BOUNDARY"):
        FinalizedBoundary(
            TOKEN, DomainContract.COMPUTE_TOKEN, TOKEN.chain_id, 0,
            {0: BLOCKS[0], 2: BLOCKS[1]},
        )
