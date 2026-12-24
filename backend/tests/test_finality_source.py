"""D1 finalized-block source: the declared source only, canonical proof, and fail-closed on anything else."""

import asyncio
import hashlib
import json
from pathlib import Path

import pytest
import rfc8785

from gpu_marketplace.chain_index.finality_source import (
    FinalitySource,
    observe_finalized_block,
)
from gpu_marketplace.common.a_rpc_chain_verifier import _thaw
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    ManifestValidationResult,
    ReadinessDisposition,
    load_and_validate_manifest_json,
)
from gpu_marketplace.common.a_rpc_readonly import BlockRef, RpcErrorKind, RpcFailure

ANVIL = json.loads(
    (
        Path(__file__).parent
        / "fixtures/a02a/manifest_synthetic_anvil_verification.json"
    ).read_text(encoding="utf-8")
)
VALIDATION = load_and_validate_manifest_json(
    json.dumps(ANVIL), purpose=ManifestPurpose.ANVIL_VERIFICATION
)
PIN = hashlib.sha256(rfc8785.dumps(_thaw(VALIDATION.manifest))).hexdigest()
DEPLOY = int(ANVIL["contracts"]["JobEscrow"]["provenance"]["deployBlock"])
NUMBER = DEPLOY + 10
HASH = "0x" + "ab" * 32


class Rpc:
    def __init__(self, *, chain_id=31337, block_hash=HASH, code=b"\x60", fail=False):
        self.chain_id, self.block_hash, self.code, self.fail = (
            chain_id,
            block_hash,
            code,
            fail,
        )
        self.calls = []

    async def get_chain_id(self):
        self.calls.append("chainId")
        if self.fail:
            raise RpcFailure(RpcErrorKind.TRANSPORT, attempts=1)
        return self.chain_id

    async def request(self, method, params):
        self.calls.append(("tag", params[0]))
        return {"number": hex(NUMBER), "hash": HASH}

    async def get_block_by_number(self, number):
        self.calls.append(("number", number))
        return BlockRef(number, self.block_hash)

    async def get_code(self, address, block):
        self.calls.append("code")
        return self.code


def _checkpoint(tmp_path, **changes):
    document = {
        "schemaVersion": 1,
        "simulatedFinality": True,
        "chainId": 31337,
        "manifestSha256": PIN,
        "deploymentId": ANVIL["deploymentId"].lower(),
        "blockNumber": NUMBER,
        "blockHash": HASH,
    } | changes
    path = tmp_path / "checkpoint.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _observe(rpc, **arguments):
    arguments = {
        "manifest_sha256": PIN,
        "source": FinalitySource.SIMULATED_CHECKPOINT,
    } | arguments
    return asyncio.run(observe_finalized_block(rpc, VALIDATION, **arguments))


def test_a_configured_checkpoint_on_the_canonical_chain_is_accepted_and_marked_simulated(
    tmp_path,
):
    rpc = Rpc()
    seen = _observe(rpc, checkpoint_file=_checkpoint(tmp_path))
    assert (seen.number, seen.block_hash, seen.reason, seen.simulated) == (
        NUMBER,
        bytes.fromhex(HASH[2:]),
        None,
        True,
    )
    assert ("number", NUMBER) in rpc.calls and not any(
        call[0] == "tag" for call in rpc.calls if type(call) is tuple
    )


@pytest.mark.parametrize(
    ("changes", "rpc", "reason"),
    [
        ({}, Rpc(block_hash="0x" + "cd" * 32), "FINALIZED_BLOCK_NOT_CANONICAL"),
        ({}, Rpc(chain_id=1), "CHAIN_ID_MISMATCH"),
        ({}, Rpc(code=b""), "CONTRACT_NOT_PRESENT"),
        ({}, Rpc(fail=True), "RPC_UNAVAILABLE"),
        ({"blockNumber": DEPLOY - 1}, Rpc(), "BEFORE_DEPLOYMENT"),
        ({"chainId": 1}, Rpc(), "CHECKPOINT_OTHER_DEPLOYMENT"),
        ({"manifestSha256": "0" * 64}, Rpc(), "CHECKPOINT_OTHER_DEPLOYMENT"),
        ({"deploymentId": "0x" + "00" * 32}, Rpc(), "CHECKPOINT_OTHER_DEPLOYMENT"),
        ({"simulatedFinality": False}, Rpc(), "CHECKPOINT_MALFORMED"),
        ({"schemaVersion": True}, Rpc(), "CHECKPOINT_MALFORMED"),
        ({"blockNumber": "7"}, Rpc(), "CHECKPOINT_MALFORMED"),
        ({"extra": 1}, Rpc(), "CHECKPOINT_MALFORMED"),
    ],
)
def test_anything_missing_or_mismatching_gives_no_block(tmp_path, changes, rpc, reason):
    seen = _observe(rpc, checkpoint_file=_checkpoint(tmp_path, **changes))
    assert (seen.number, seen.block_hash, seen.reason) == (None, None, reason)


def test_an_absent_relative_or_oversized_checkpoint_gives_no_block(tmp_path):
    assert _observe(Rpc()).reason == "CHECKPOINT_NOT_CONFIGURED"
    assert (
        _observe(Rpc(), checkpoint_file=Path("checkpoint.json")).reason
        == "CHECKPOINT_NOT_CONFIGURED"
    )
    assert (
        _observe(Rpc(), checkpoint_file=tmp_path / "absent.json").reason
        == "CHECKPOINT_UNREADABLE"
    )
    large = tmp_path / "large.json"
    large.write_text(" " * 5000, encoding="utf-8")
    assert _observe(Rpc(), checkpoint_file=large).reason == "CHECKPOINT_MALFORMED"


def test_an_unproven_manifest_sends_nothing(tmp_path):
    rpc = Rpc()
    seen = _observe(
        rpc, manifest_sha256="0" * 64, checkpoint_file=_checkpoint(tmp_path)
    )
    assert seen.reason == "MANIFEST_UNPROVEN" and rpc.calls == []


def test_anvil_has_no_rpc_finality_and_nothing_falls_back(tmp_path):
    rpc = Rpc()
    seen = _observe(
        rpc, source=FinalitySource.RPC_FINALIZED, checkpoint_file=_checkpoint(tmp_path)
    )
    assert seen.reason == "NO_CONSENSUS_FINALITY_ON_ANVIL" and rpc.calls == []


def test_an_undeclared_source_is_refused():
    with pytest.raises(TypeError):
        _observe(Rpc(), source="RPC_FINALIZED")


def _public_chain():
    """The same manifest content declared for another chain: the identity checks only, not a validated release."""
    manifest = json.loads(json.dumps(ANVIL)) | {"chainId": 11155111}
    validation = ManifestValidationResult(
        manifest,
        ManifestPurpose.RELEASE,
        ReadinessDisposition.REQUIRES_RPC_VERIFICATION,
    )
    return validation, hashlib.sha256(rfc8785.dumps(manifest)).hexdigest()


def test_the_rpc_finalized_tag_is_reread_by_number_and_is_not_marked_simulated():
    validation, pin = _public_chain()
    rpc = Rpc(chain_id=11155111)
    seen = asyncio.run(
        observe_finalized_block(
            rpc, validation, manifest_sha256=pin, source=FinalitySource.RPC_FINALIZED
        )
    )
    assert (seen.number, seen.simulated, seen.reason) == (NUMBER, False, None)
    assert rpc.calls == ["chainId", ("tag", "finalized"), ("number", NUMBER), "code"]


def test_a_simulated_checkpoint_is_refused_outside_the_disposable_profile(tmp_path):
    validation, pin = _public_chain()
    seen = asyncio.run(
        observe_finalized_block(
            Rpc(chain_id=11155111),
            validation,
            manifest_sha256=pin,
            source=FinalitySource.SIMULATED_CHECKPOINT,
            checkpoint_file=_checkpoint(tmp_path),
        )
    )
    assert seen.reason == "SIMULATED_FINALITY_NOT_ALLOWED"
