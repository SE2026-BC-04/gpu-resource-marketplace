from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from gpu_marketplace.common.a_rpc_manifest import ManifestPurpose, ManifestValidationResult


class AnvilProfileFailureCode(StrEnum):
    PROVENANCE = "provenance"
    DEPENDENCY = "dependency"
    MANIFEST_CLASS = "manifest_class"
    CHAIN_ID = "chain_id"


class AnvilProfileFailure(ValueError):
    def __init__(self, code: AnvilProfileFailureCode) -> None:
        self.code = code
        super().__init__(f"Anvil preparation profile rejected ({code.value}).")


@dataclass(frozen=True, slots=True)
class AnvilProfile:
    profile_status: str
    manifest_class: str
    chain_id: int
    cabi_revision: str
    cabi_tree: str
    cabi_status: str
    foundry_source_revision: str
    foundry_source_tree: str
    foundry_toolchain_blob: str
    foundry_version: str
    foundry_commit: str
    foundry_linux_archive_sha256: str
    foundry_windows_archive_sha256: str
    required_contracts: tuple[str, ...]
    available_implementations: tuple[str, ...]
    implementation_sources: tuple[tuple[str, int, str, str], ...]
    missing_contracts: tuple[str, ...]
    deployment_allowed: bool
    deployment_status: str


@dataclass(frozen=True, slots=True)
class AnvilManifestAssessment:
    status: str
    missing_contracts: tuple[str, ...]
    deployment_allowed: bool


_EXPECTED_CABI = {
    "pullRequest": 198,
    "revision": "26240d0b366cf02d55961deaed22a7b107434d14",
    "tree": "fe0316fa721a437ed1b44d77ce4e5a48f7caafc6",
    "status": "FROZEN",
}
_EXPECTED_FOUNDRY = {
    "sourcePullRequest": 211,
    "sourceRevision": "7d3da6867791843e7fc4d9a50c50f29108403023",
    "sourceTree": "afb8dd9d8d1765f165db17d39852068400e38d34",
    "toolchainPath": "contracts/foundry-toolchain.txt",
    "toolchainBlob": "53f9166aefe0a2299584bfe6707f3b6b71ff3e87",
    "version": "v1.10.1",
    "commit": "7c15a1dd0ca75f2b4d6d7961ac55aacbe5cf6378",
    "linuxArchiveSha256": "577ba5548f74748c7e75bd324a98084b8812b1a34001b5c9527c832975ad06bc",
    "windowsArchiveSha256": "997c006ff3ba51f685886c1cb4d4a81eae3643b531ede0a1b84b312507f46d8e",
}
_REQUIRED_CONTRACTS = ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor")
_EXPECTED_IMPLEMENTATION_SOURCES = (
    ("ComputeToken", 211, "7d3da6867791843e7fc4d9a50c50f29108403023", "afb8dd9d8d1765f165db17d39852068400e38d34"),
    ("GPURegistry", 211, "7d3da6867791843e7fc4d9a50c50f29108403023", "afb8dd9d8d1765f165db17d39852068400e38d34"),
    ("ResultAnchor", 232, "1eec439f7a208096ee78a02ce60668ddd5bd1169", "9bb62d4e5f43f20f2ae0b096a9ecb2f01212b658"),
)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def load_anvil_profile(path: Path) -> AnvilProfile:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        raise AnvilProfileFailure(AnvilProfileFailureCode.PROVENANCE) from None
    if not isinstance(raw, dict):
        raise AnvilProfileFailure(AnvilProfileFailureCode.PROVENANCE)
    cabi = raw.get("cabi")
    foundry = raw.get("foundry")
    implementation_sources = raw.get("implementationSources")
    if cabi != _EXPECTED_CABI or foundry != _EXPECTED_FOUNDRY:
        raise AnvilProfileFailure(AnvilProfileFailureCode.PROVENANCE)
    expected_sources = [
        {"contract": contract, "pullRequest": pr, "revision": revision, "tree": tree}
        for contract, pr, revision, tree in _EXPECTED_IMPLEMENTATION_SOURCES
    ]
    if implementation_sources != expected_sources:
        raise AnvilProfileFailure(AnvilProfileFailureCode.PROVENANCE)
    chain_id = raw.get("chainId")
    if type(chain_id) is not int or chain_id != 31337:
        raise AnvilProfileFailure(AnvilProfileFailureCode.CHAIN_ID)
    if (
        raw.get("profileStatus") != "PREPARATION_ONLY"
        or raw.get("manifestClass") != "anvil-verification"
        or raw.get("deploymentAllowed") is not False
        or raw.get("deploymentStatus") != "NOT_RUN"
    ):
        raise AnvilProfileFailure(AnvilProfileFailureCode.DEPENDENCY)
    required = raw.get("requiredContracts")
    available = raw.get("availableImplementations")
    missing = raw.get("missingImplementations")
    if (
        not isinstance(required, list)
        or not isinstance(available, list)
        or not isinstance(missing, list)
        or any(not isinstance(item, str) for item in [*required, *available, *missing])
    ):
        raise AnvilProfileFailure(AnvilProfileFailureCode.DEPENDENCY)
    if (
        len(set(required)) != len(required)
        or len(set(available)) != len(available)
        or len(set(missing)) != len(missing)
        or tuple(required) != _REQUIRED_CONTRACTS
        or set(available) & set(missing)
        or set(available) | set(missing) != set(required)
        or set(missing) != {"JobEscrow"}
    ):
        raise AnvilProfileFailure(AnvilProfileFailureCode.DEPENDENCY)
    return AnvilProfile(
        profile_status=raw["profileStatus"],
        manifest_class=raw["manifestClass"],
        chain_id=raw["chainId"],
        cabi_revision=cabi["revision"],
        cabi_tree=cabi["tree"],
        cabi_status=cabi["status"],
        foundry_source_revision=foundry["sourceRevision"],
        foundry_source_tree=foundry["sourceTree"],
        foundry_toolchain_blob=foundry["toolchainBlob"],
        foundry_version=foundry["version"],
        foundry_commit=foundry["commit"],
        foundry_linux_archive_sha256=foundry["linuxArchiveSha256"],
        foundry_windows_archive_sha256=foundry["windowsArchiveSha256"],
        required_contracts=tuple(required),
        available_implementations=tuple(available),
        implementation_sources=_EXPECTED_IMPLEMENTATION_SOURCES,
        missing_contracts=tuple(missing),
        deployment_allowed=False,
        deployment_status=raw["deploymentStatus"],
    )


def assess_anvil_manifest(
    profile: AnvilProfile,
    result: ManifestValidationResult,
) -> AnvilManifestAssessment:
    if result.purpose is not ManifestPurpose.ANVIL_VERIFICATION or result.manifest.get("manifestClass") != profile.manifest_class:
        raise AnvilProfileFailure(AnvilProfileFailureCode.MANIFEST_CLASS)
    if result.manifest.get("chainId") != profile.chain_id:
        raise AnvilProfileFailure(AnvilProfileFailureCode.CHAIN_ID)
    if profile.deployment_allowed:
        raise AnvilProfileFailure(AnvilProfileFailureCode.DEPENDENCY)
    if profile.missing_contracts:
        status = "BLOCKED_MISSING_CONTRACT_ARTIFACTS"
    else:
        status = "BLOCKED_DEPLOYMENT_NOT_AUTHORIZED"
    return AnvilManifestAssessment(
        status=status,
        missing_contracts=profile.missing_contracts,
        deployment_allowed=False,
    )
