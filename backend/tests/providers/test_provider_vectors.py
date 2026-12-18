"""The fixed provider-action vectors handed to TV2 for #295 (DEC-P3-B04BP-HANDOFF-04, item 1).

The file is the consumer contract: full argument order, selector, calldata, digest and identity per kind.
Test inputs only; no value here names a real deployment, key or registration.
"""

import json
from pathlib import Path
from uuid import UUID

from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.providers.action import ProviderActionBuilder
from gpu_marketplace.providers.ports import ProviderKind

VECTORS = json.loads((Path(__file__).parent / "vectors" / "provider_actions.json").read_text(encoding="utf-8"))


def _raw(value: str) -> bytes:
    return bytes.fromhex(value.removeprefix("0x"))


def test_builder_reproduces_every_vector():
    deployment = VECTORS["deployment"]
    builder = ProviderActionBuilder(
        DeploymentKey(deployment["chainId"], _raw(deployment["contract"]), _raw(deployment["deploymentId"]))
    )
    assert [case["kind"] for case in VECTORS["cases"]] == [
        "REGISTER_PROVIDER",
        "UPDATE_PROVIDER",
        "DEACTIVATE_PROVIDER",
        "REACTIVATE_PROVIDER",
    ]
    for case in VECTORS["cases"]:
        arguments = case["arguments"]
        action = builder.build(
            ProviderKind[case["kind"].removesuffix("_PROVIDER")],
            provider_ref=_raw(arguments["ref"]),
            wallet=_raw(arguments["wallet"]) if "wallet" in arguments else None,
            expected_version=arguments.get("expectedVersion", 0),
            action_id=_raw(arguments["actionId"]),
            obligation_id=UUID(case["obligationId"]),
        )
        assert action.kind.value == case["kind"]
        assert action.selector == _raw(case["selector"])
        assert action.calldata == _raw(case["calldata"])
        assert action.expected_digest == _raw(case["expectedDigest"])
        assert action.business_id == _raw(case["businessId"])
        assert action.decision is None
        assert case["argumentOrder"][-1] == "actionId"
        assert case["argumentOrder"] == list(arguments)
