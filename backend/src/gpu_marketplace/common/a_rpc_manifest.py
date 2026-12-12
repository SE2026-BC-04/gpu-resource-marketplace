"""Offline validation for the proposed Phase 3 C-ABI manifest.

This module is deliberately not an RPC client and does not establish chain
readiness.  It validates untrusted JSON, checks it against the exact bundled
C-ABI proposal, and can compare an explicitly synthetic observation fixture.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from importlib.resources import files
from types import MappingProxyType
from typing import Any

import jsonschema
import rfc8785
from Crypto.Hash import keccak


class ManifestPurpose(StrEnum):
    FIXTURE = "fixture"
    ANVIL_VERIFICATION = "anvil-verification"
    RELEASE = "release"


class ReadinessDisposition(StrEnum):
    """Offline outcomes; READY is reserved and is never returned by A02A."""

    NEVER_READY = "never-ready"
    REQUIRES_RPC_VERIFICATION = "requires-rpc-verification"
    OFFLINE_VALIDATION_ONLY = "offline-validation-only"
    READY = "ready"


class ManifestValidationError(ValueError):
    """Stable, value-free validation failure suitable for callers and tests."""

    def __init__(self, code: str, message: str, *, path: str = "$") -> None:
        self.code = code
        self.path = path
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class PinnedPriorManifest:
    """A prior manifest whose bytes matched an externally supplied pin.

    The pin is supplied by the caller from a trusted repository reference.  A
    candidate manifest cannot authorize its own prior data: it must match this
    independently provided digest and commit exactly.
    """

    manifest: Mapping[str, Any]
    sha256: str
    repository_commit: str

    @classmethod
    def from_pinned_bytes(
        cls,
        raw: bytes,
        *,
        expected_sha256: str,
        repository_commit: str,
    ) -> PinnedPriorManifest:
        if not isinstance(raw, bytes):
            raise ManifestValidationError("E_PRIOR_MANIFEST_MISSING", "Pinned prior bytes are invalid.")
        if not re.fullmatch(r"[0-9a-fA-F]{40}", repository_commit):
            raise ManifestValidationError("E_PRIOR_MANIFEST_MISSING", "Pinned prior commit is invalid.")
        expected = _normalize_hash(expected_sha256)
        try:
            document = _strict_json_loads(raw)
            canonical = rfc8785.dumps(document)
        except (ValueError, TypeError, UnicodeDecodeError) as exc:
            raise ManifestValidationError("E_PRIOR_MANIFEST_MISSING", "Pinned prior manifest is invalid.") from exc
        actual = hashlib.sha256(canonical).hexdigest()
        if actual != expected:
            raise ManifestValidationError("E_PRIOR_MANIFEST_MISSING", "Pinned prior manifest does not match its external digest.")
        if not isinstance(document, dict) or not isinstance(document.get("deploymentId"), str):
            raise ManifestValidationError("E_PRIOR_MANIFEST_MISSING", "Pinned prior manifest identity is missing.")
        return cls(_deep_freeze(document), actual, repository_commit.lower())


@dataclass(frozen=True, slots=True)
class ManifestValidationResult:
    manifest: Mapping[str, Any]
    purpose: ManifestPurpose
    readiness: ReadinessDisposition


@dataclass(frozen=True, slots=True)
class CabiArtifacts:
    source_revision: str
    source_tree: str
    source_status: str
    schema: Mapping[str, Any]
    pin: Mapping[str, Any]
    signatures: Mapping[str, Any]
    abis: Mapping[str, tuple[Mapping[str, Any], ...]]


@dataclass(frozen=True, slots=True)
class AbiCandidateValidation:
    callable_sha256: str
    constructor_matches: bool


_CONTRACTS = ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor")
_ADMIN_ROLE = "DEFAULT_ADMIN_ROLE"
_SERVICE_ROLE_PAIRS = (
    ("FAUCET_MINTER_ROLE", "ComputeToken"),
    ("REGISTRAR_ROLE", "GPURegistry"),
    ("QUOTE_SIGNER_ROLE", "JobEscrow"),
    ("BINDER_ROLE", "JobEscrow"),
    ("SETTLEMENT_ROLE", "JobEscrow"),
    ("PAUSER_ROLE", "JobEscrow"),
    ("ANCHOR_PUBLISHER_ROLE", "ResultAnchor"),
)
_SENDING_ROLES = frozenset(
    {"FAUCET_MINTER_ROLE", "REGISTRAR_ROLE", "BINDER_ROLE", "SETTLEMENT_ROLE", "PAUSER_ROLE", "ANCHOR_PUBLISHER_ROLE"}
)
_AMOUNT_PATHS = (
    ("config", "token", "supplyCapBaseUnits"),
    ("config", "faucet", "claimAmountBaseUnits"),
    ("config", "faucet", "dailyCapBaseUnits"),
)
_UINT256_MAX = (1 << 256) - 1
_UINT256_MAX_DECIMAL = str(_UINT256_MAX)
_UINT48_MAX = (1 << 48) - 1
_UINT64_MAX = (1 << 64) - 1
_STRICT_INTEGER_CHECKER = jsonschema.Draft202012Validator.TYPE_CHECKER.redefine(
    "integer", lambda _checker, instance: type(instance) is int
)
_STRICT_SCHEMA_VALIDATOR = jsonschema.validators.extend(
    jsonschema.Draft202012Validator, type_checker=_STRICT_INTEGER_CHECKER
)
_DOMAIN_TYPEHASH = bytes.fromhex("8b73c3c69bb8fe3d512ecc4cf759cc79239f7b179b0ffacaa9a75d522b39400f")
_QUOTE_TYPEHASH = "0x241b0d7102c2c91a1a4371d419320863f254fe4a3ad9745598bf98c0be7a52c8"
_COMMITMENT_DOMAIN = "0x0a9baef3d3f005b25319ac120ed9de248c53a3ce907699ae8b113e4042efe563"
_CABI_SOURCE_REVISION = "7ab0304f6a5220ae604b264def977690a6985d7b"
_CABI_SOURCE_TREE = "cea55210a1f150bd2de454a5df34cce575aa9e04"
_CABI_BUNDLED_BLOBS = {
    "manifest.schema.json": "b53dd531220422d8bf4e964fdb40182f7fd45c49",
    "abi/pin.json": "b4be72b3e33954ef34fc6c2ea979704cab6d770c",
    "abi/signatures.json": "7058f9ebacdcfe739f86e73cf05c95fd3b3593c8",
    "abi/ComputeToken.abi.json": "a48bd5e738b032ce76a789143478cb3bb5fae61c",
    "abi/GPURegistry.abi.json": "71d2b5750b3fc91fea6b86c4f71302bab3e80889",
    "abi/JobEscrow.abi.json": "8f4661255d3263cc9b643390ac848a9e5ef2a3c0",
    "abi/ResultAnchor.abi.json": "98a1e102320eaa1d414ed83abdddd8a2ddf0d39e",
}
_CABI_REFERENCE_BLOBS = {
    "MANIFEST_SEMANTICS.md": "5c5651d4b90f6a31aa435b3c3ef4ece1e3643432",
    "abi/tools/compare/cases.json": "570581bcb8ef2cd7e802cd8eca72d75bb3544efe",
    "vectors/manifest_negative.json": "6cb87abf4e3c802bc663a0d57b28ee082f43e5fc",
    "vectors/manifest_fixture_anvil.json": "efa39ed7d1af37870fca120b19ad06b82f574f7a",
    "vectors/manifest_synthetic_anvil_verification.json": "c134cac50778bd86b792a9396c96effb3912e145",
    "vectors/manifest_release_template.json": "abd0c145727d460ce9bcb572095d94b5bda3ca1c",
    "abi/README.md": "b7ec25f67b9c9a7e6c5e779d75384eb837d7d223",
    "vectors/README.md": "43fa6a55509454e3bbd3ef56a76cf4647f340fb0",
    "vectors/tools/validate_manifest.py": "123db8e9a3ca249d8c138e7066ce1a5f709a77c3",
    "SIGNING.md": "443bde86190848b6b5520c032ad32a4a17c0f451",
    "vectors/action_digest.json": "6070837de4a1d02e3e9f157d4cd4e69f0204ff8c",
}
_AMOUNT_RE = re.compile(r"^[1-9][0-9]*$")
_HEX_BYTES32_RE = re.compile(r"^0x[0-9a-f]{64}$")
_HEX_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_MISSING = object()


def _raise(code: str, message: str, path: str = "$") -> None:
    raise ManifestValidationError(code, message, path=path)


def _strict_json_loads(raw: str | bytes) -> Any:
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="strict")
        if not isinstance(raw, str):
            _raise("E_INVALID_JSON", "Manifest input must be UTF-8 JSON text.")

        def object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            value: dict[str, Any] = {}
            for key, item in pairs:
                if key in value:
                    _raise("E_DUPLICATE_KEY", "JSON object contains a duplicate member.", f"$.{key}")
                value[key] = item
            return value

        def reject_constant(_: str) -> Any:
            _raise("E_INVALID_JSON", "JSON contains a non-standard numeric constant.")

        def parse_float(text: str) -> float:
            value = float(text)
            if not math.isfinite(value):
                _raise("E_INVALID_JSON", "JSON number is outside the supported finite range.")
            return value

        return json.loads(
            raw,
            object_pairs_hook=object_pairs,
            parse_constant=reject_constant,
            parse_float=parse_float,
        )
    except ManifestValidationError:
        raise
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError, RecursionError) as exc:
        raise ManifestValidationError("E_INVALID_JSON", "Manifest is not valid UTF-8 JSON.") from exc


def _deep_freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _deep_freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_deep_freeze(item) for item in value)
    return value


def _deep_thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _deep_thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_deep_thaw(item) for item in value]
    return value


def _git_blob_sha1(raw: bytes) -> str:
    # Git's core.autocrlf checkout conversion must not change the pinned blob
    # identity of text artifacts when the package is loaded on Windows.
    normalized = raw.replace(b"\r\n", b"\n")
    header = f"blob {len(normalized)}\0".encode("ascii")
    return hashlib.sha1(header + normalized).hexdigest()


def _load_resource_json(package: Any, name: str) -> tuple[Any, bytes]:
    raw = package.joinpath(name).read_bytes()
    try:
        return _strict_json_loads(raw), raw
    except ManifestValidationError as exc:
        raise ManifestValidationError("E_CABI_ARTIFACT", "A bundled C-ABI JSON artifact is invalid.", path=name) from exc


@lru_cache(maxsize=1)
def load_cabi_artifacts() -> CabiArtifacts:
    """Load exact packaged C-ABI JSON and verify the recorded Git blob pins."""
    package = files("gpu_marketplace.common.cabi_manifest")
    provenance, _ = _load_resource_json(package, "provenance.json")
    if not isinstance(provenance, dict):
        _raise("E_CABI_ARTIFACT", "Bundled C-ABI provenance is malformed.")
    source = provenance.get("source")
    bundled = provenance.get("bundledBlobs")
    if not isinstance(source, dict) or not isinstance(bundled, dict):
        _raise("E_CABI_ARTIFACT", "Bundled C-ABI provenance is incomplete.")
    if (
        source.get("pullRequest") != 198
        or source.get("revision") != _CABI_SOURCE_REVISION
        or source.get("tree") != _CABI_SOURCE_TREE
        or source.get("status") != "PROPOSED_NOT_FROZEN"
        or bundled != _CABI_BUNDLED_BLOBS
        or provenance.get("referenceBlobs") != _CABI_REFERENCE_BLOBS
    ):
        _raise("E_CABI_ARTIFACT", "Bundled C-ABI source or artifact pins differ from the reviewed proposal.")
    ad001 = provenance.get("ad001")
    if not isinstance(ad001, dict) or (
        ad001.get("statusAtSourceRevision") != "CORRECTED"
        or ad001.get("case") != "AD-001"
        or ad001.get("expiresAt") != 1893499200
        or ad001.get("digest") != "0xe2df3b448a2d4ec4726afe46fe433f0303f66ba8e06d2d9286ddc0f72a4ec322"
        or ad001.get("artifactBlob") != _CABI_REFERENCE_BLOBS["vectors/action_digest.json"]
    ):
        _raise("E_CABI_ARTIFACT", "AD-001 provenance does not match the latest reviewed vector correction.")

    loaded: dict[str, Any] = {}
    for name, expected_blob in bundled.items():
        if not isinstance(name, str) or not isinstance(expected_blob, str):
            _raise("E_CABI_ARTIFACT", "Bundled C-ABI provenance entry is malformed.")
        _, raw = _load_resource_json(package, name)
        if _git_blob_sha1(raw) != expected_blob:
            _raise("E_CABI_ARTIFACT", "A bundled C-ABI artifact does not match its recorded Git blob.", name)
        loaded[name] = _strict_json_loads(raw)

    required = {"manifest.schema.json", "abi/pin.json", "abi/signatures.json"}
    if not required.issubset(loaded):
        _raise("E_CABI_ARTIFACT", "Required C-ABI artifacts are not bundled.")
    signatures = loaded["abi/signatures.json"]
    abis: dict[str, tuple[Mapping[str, Any], ...]] = {}
    for contract in _CONTRACTS:
        filename = f"abi/{contract}.abi.json"
        if filename not in loaded or contract not in signatures.get("contracts", {}):
            _raise("E_CABI_ARTIFACT", "A pinned contract ABI is missing.", filename)
        abi = loaded[filename]
        if not isinstance(abi, list):
            _raise("E_CABI_ARTIFACT", "A pinned contract ABI is malformed.", filename)
        expected = signatures["contracts"][contract].get("abiSha256")
        if callable_abi_sha256(abi) != _normalize_hash(expected):
            _raise("E_CABI_ARTIFACT", "A pinned contract ABI hash does not match signatures.json.", filename)
        abis[contract] = tuple(_deep_freeze(item) for item in abi)

    return CabiArtifacts(
        source_revision=str(source.get("revision", "")),
        source_tree=str(source.get("tree", "")),
        source_status=str(source.get("status", "")),
        schema=_deep_freeze(loaded["manifest.schema.json"]),
        pin=_deep_freeze(loaded["abi/pin.json"]),
        signatures=_deep_freeze(signatures),
        abis=MappingProxyType(abis),
    )


def _normalize_abi_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _normalize_abi_value(item) for key, item in value.items() if key != "internalType"}
    if isinstance(value, (list, tuple)):
        return [_normalize_abi_value(item) for item in value]
    return value


def _canonical_parameter_type(parameter: Mapping[str, Any]) -> str:
    abi_type = parameter.get("type")
    if not isinstance(abi_type, str):
        _raise("E_ABI_ENTRY", "ABI parameter type is missing.")
    if abi_type.startswith("tuple"):
        components = parameter.get("components")
        if not isinstance(components, (list, tuple)):
            _raise("E_ABI_ENTRY", "Tuple ABI parameter components are missing.")
        suffix = abi_type[len("tuple") :]
        return "(" + ",".join(_canonical_parameter_type(item) for item in components) + ")" + suffix
    return abi_type


def _abi_signature(entry: Mapping[str, Any]) -> str:
    name = entry.get("name")
    inputs = entry.get("inputs", [])
    if not isinstance(name, str) or not isinstance(inputs, (list, tuple)):
        _raise("E_ABI_ENTRY", "Callable ABI entry is malformed.")
    return name + "(" + ",".join(_canonical_parameter_type(item) for item in inputs) + ")"


def _callable_abi_payload(abi: Sequence[Mapping[str, Any]]) -> list[Any]:
    callable_entries: list[Mapping[str, Any]] = []
    constructor_count = 0
    for entry in abi:
        if not isinstance(entry, Mapping):
            _raise("E_ABI_ENTRY", "ABI entry must be an object.")
        kind = entry.get("type")
        if kind == "constructor":
            constructor_count += 1
            if constructor_count > 1:
                _raise("E_ABI_ENTRY", "ABI has more than one constructor.")
        elif kind in {"function", "event", "error"}:
            callable_entries.append(entry)
        else:
            _raise("E_ABI_ENTRY", "ABI contains a forbidden entry type.")
    normalized = [_normalize_abi_value(item) for item in callable_entries]
    ordered = sorted(
        normalized,
        key=lambda item: f"{item.get('type', 'function')} {_abi_signature(item)}",
    )
    return ordered


def callable_abi_sha256(abi: Sequence[Mapping[str, Any]]) -> str:
    """Hash the C-ABI normalized callable entries; constructor is excluded."""
    if not isinstance(abi, (list, tuple)):
        _raise("E_ABI_ENTRY", "ABI must be an array.")
    payload = _callable_abi_payload(abi)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _expected_constructor_items(constructor: Sequence[str | Mapping[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in constructor:
        if isinstance(item, str):
            try:
                abi_type, name = item.rsplit(" ", 1)
            except ValueError:
                _raise("E_CONSTRUCTOR", "Pinned constructor signature is malformed.")
            result.append({"type": abi_type, "name": name})
        elif isinstance(item, Mapping) and isinstance(item.get("type"), str) and isinstance(item.get("name"), str):
            result.append({"type": item["type"], "name": item["name"]})
        else:
            _raise("E_CONSTRUCTOR", "Pinned constructor signature is malformed.")
    return result


def validate_abi_candidate(
    candidate: Sequence[Mapping[str, Any]],
    *,
    expected_sha256: str,
    constructor: Sequence[str | Mapping[str, Any]],
) -> AbiCandidateValidation:
    """Validate callable hash and the separately pinned constructor inputs."""
    if not isinstance(candidate, (list, tuple)):
        _raise("E_ABI_ENTRY", "ABI candidate must be an array.")
    expected_constructor = _expected_constructor_items(constructor)
    constructors = [item for item in candidate if isinstance(item, Mapping) and item.get("type") == "constructor"]
    if len(constructors) != 1:
        _raise("E_CONSTRUCTOR", "ABI candidate must contain exactly one constructor.")
    inputs = constructors[0].get("inputs")
    if not isinstance(inputs, (list, tuple)):
        _raise("E_CONSTRUCTOR", "ABI constructor inputs are malformed.")
    actual_constructor: list[dict[str, Any]] = []
    try:
        for item in inputs:
            actual_constructor.append({"type": _canonical_parameter_type(item), "name": item.get("name")})
    except (AttributeError, TypeError) as exc:
        raise ManifestValidationError("E_CONSTRUCTOR", "ABI constructor inputs are malformed.") from exc
    if actual_constructor != expected_constructor:
        _raise("E_CONSTRUCTOR", "ABI constructor does not match its pinned types, names and order.")
    actual_hash = callable_abi_sha256(candidate)
    if actual_hash != _normalize_hash(expected_sha256):
        _raise("E_ABI_HASH", "ABI candidate callable hash differs from the pinned hash.")
    return AbiCandidateValidation(actual_hash, True)


def _normalize_hash(value: Any) -> str:
    if not isinstance(value, str):
        _raise("E_ABI_HASH", "Expected hash must be hexadecimal text.")
    normalized = value[2:] if value.startswith("0x") else value
    if not re.fullmatch(r"[0-9a-fA-F]{64}", normalized):
        _raise("E_ABI_HASH", "Expected hash must be 32-byte hexadecimal text.")
    return normalized.lower()


def _path_get(document: Any, parts: Sequence[str], default: Any = _MISSING) -> Any:
    value = document
    for part in parts:
        if not isinstance(value, Mapping) or part not in value:
            return default
        value = value[part]
    return value


def _path_name(parts: Sequence[str]) -> str:
    return "$" + "".join(f".{part}" for part in parts)


def _walk_values(value: Any, path: str = "$"):
    yield path, value
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield from _walk_values(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk_values(item, f"{path}[{index}]")


def _check_missing_immutable_fields(document: Mapping[str, Any]) -> None:
    required: list[tuple[str, ...]] = [
        ("config", "token", "name"),
        ("config", "token", "symbol"),
        ("config", "token", "decimals"),
        ("config", "token", "supplyCapBaseUnits"),
        ("config", "faucet", "claimAmountBaseUnits"),
        ("config", "faucet", "dailyCapBaseUnits"),
        ("config", "faucet", "backendCooldownSeconds"),
        ("config", "escrow", "token"),
        ("config", "escrow", "registry"),
        ("config", "escrow", "maxQuoteTtlSeconds"),
    ]
    for contract in _CONTRACTS:
        required.extend(
            (
                ("contracts", contract, "address"),
                ("contracts", contract, "provenance", "constructorArgs", "deploymentId_"),
                ("contracts", contract, "provenance", "constructorArgs", "initialAdminDelay"),
                ("contracts", contract, "provenance", "constructorArgs", "initialGovernance"),
            )
        )
    for parts in required:
        value = _path_get(document, parts)
        if value is _MISSING or value is None:
            _raise("E_MISSING_IMMUTABLE", "A required immutable or constructor value is missing.", _path_name(parts))


def _strict_amount(document: Mapping[str, Any], parts: Sequence[str]) -> int:
    value = _path_get(document, parts)
    path = _path_name(parts)
    if value == "0" and tuple(parts) in {
        ("config", "faucet", "claimAmountBaseUnits"),
        ("config", "faucet", "dailyCapBaseUnits"),
    }:
        _raise("E_FAUCET_ZERO", "Faucet amounts must be non-zero.", path)
    if not isinstance(value, str) or not _AMOUNT_RE.fullmatch(value):
        _raise("E_AMOUNT_NOT_CANONICAL", "Amount must be a positive canonical decimal string.", path)
    if len(value) > len(_UINT256_MAX_DECIMAL) or (
        len(value) == len(_UINT256_MAX_DECIMAL) and value > _UINT256_MAX_DECIMAL
    ):
        _raise("E_AMOUNT_UINT256_OVERFLOW", "Amount exceeds uint256.", path)
    amount = int(value)
    return amount


def _address_key(value: Any) -> str:
    return value.lower() if isinstance(value, str) else ""


def _keccak256(raw: bytes) -> bytes:
    digest = keccak.new(digest_bits=256)
    digest.update(raw)
    return digest.digest()


def _expected_domain_separator(chain_id: int, escrow_address: str) -> str:
    name_hash = _keccak256(b"Foxism Job Escrow")
    version_hash = _keccak256(b"1")
    address_bytes = bytes.fromhex(escrow_address[2:])
    encoded = (
        _DOMAIN_TYPEHASH
        + name_hash
        + version_hash
        + chain_id.to_bytes(32, "big")
        + address_bytes.rjust(32, b"\0")
    )
    return "0x" + _keccak256(encoded).hex()


def _is_repeated_placeholder(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    if _HEX_ADDRESS_RE.fullmatch(value):
        body = value[2:].lower()
        return len(set(bytes.fromhex(body))) == 1
    if _HEX_BYTES32_RE.fullmatch(value):
        body = value[2:]
        return len(set(bytes.fromhex(body))) == 1
    return False


def _validate_purpose_and_class(document: Mapping[str, Any], purpose: ManifestPurpose) -> ReadinessDisposition:
    manifest_class = document.get("manifestClass")
    if not isinstance(manifest_class, str) or manifest_class not in {"placeholder-fixture", "anvil-verification", "release"}:
        _raise("E_MANIFEST_CLASS", "Manifest class is unsupported.", "$.manifestClass")
    if manifest_class == "placeholder-fixture":
        if purpose is not ManifestPurpose.FIXTURE:
            _raise("E_FIXTURE_NEVER_READY", "Placeholder fixtures cannot be used for verification or release.", "$.manifestClass")
        return ReadinessDisposition.NEVER_READY
    if manifest_class == "anvil-verification":
        if purpose is ManifestPurpose.RELEASE:
            _raise("E_VERIFICATION_NOT_RELEASE", "Anvil verification manifests cannot be used for release.", "$.manifestClass")
        if purpose is not ManifestPurpose.ANVIL_VERIFICATION:
            _raise("E_MANIFEST_CLASS", "Anvil verification requires its dedicated purpose.", "$.manifestClass")
        if "approval" in document:
            _raise("E_VERIFICATION_NOT_RELEASE", "Anvil verification cannot carry release approval metadata.", "$.approval")
        return ReadinessDisposition.REQUIRES_RPC_VERIFICATION
    if purpose is ManifestPurpose.ANVIL_VERIFICATION:
        _raise("E_MANIFEST_CLASS", "Release manifests cannot be used for Anvil verification.", "$.manifestClass")
    if purpose is not ManifestPurpose.RELEASE:
        _raise("E_MANIFEST_CLASS", "Release manifests require the release purpose.", "$.manifestClass")
    return ReadinessDisposition.OFFLINE_VALIDATION_ONLY


def _schema_validate(document: Mapping[str, Any], schema: Mapping[str, Any]) -> None:
    try:
        schema_document = _deep_thaw(schema)
        validator = _STRICT_SCHEMA_VALIDATOR(schema_document)
        validator.check_schema(schema_document)
        error = next(iter(validator.iter_errors(document)), None)
    except Exception as exc:  # malformed schema/resource is a fail-closed internal error
        raise ManifestValidationError("E_CABI_ARTIFACT", "Pinned C-ABI schema cannot be used.") from exc
    if error is not None:
        path = "$" + "".join(f".{part}" if isinstance(part, str) else f"[{part}]" for part in error.absolute_path)
        _raise("E_SCHEMA", "Manifest does not match the pinned C-ABI schema.", path)


def _check_constructor_identity(document: Mapping[str, Any]) -> None:
    deployment_id = document.get("deploymentId")
    if not isinstance(deployment_id, str):
        _raise("E_DEPLOYMENT_ID", "Deployment identity is missing.", "$.deploymentId")
    for contract in _CONTRACTS:
        args = _path_get(document, ("contracts", contract, "provenance", "constructorArgs"), {})
        expected_id = deployment_id
        if contract == "ComputeToken" and _path_get(document, ("contracts", "ComputeToken", "reused"), False):
            prior_ref = _path_get(document, ("contracts", "ComputeToken", "priorManifest"), {})
            expected_id = prior_ref.get("deploymentId") if isinstance(prior_ref, Mapping) else None
        if args.get("deploymentId_") != expected_id:
            _raise("E_DEPLOYMENT_ID", "Constructor deployment identity differs from the manifest.", f"$.contracts.{contract}.provenance.constructorArgs.deploymentId_")


def _check_build_and_bindings(document: Mapping[str, Any], artifacts: CabiArtifacts) -> None:
    contracts = document["contracts"]
    addresses = [_address_key(contracts[name]["address"]) for name in _CONTRACTS]
    if len(set(addresses)) != len(addresses):
        _raise("E_CONTRACT_ADDRESS_DUPLICATE", "Contract deployment addresses must be distinct.", "$.contracts")
    if _address_key(document["config"]["escrow"]["token"]) != _address_key(contracts["ComputeToken"]["address"]):
        _raise("E_TOKEN_BINDING", "JobEscrow token binding differs from ComputeToken.", "$.config.escrow.token")
    if _address_key(document["config"]["escrow"]["registry"]) != _address_key(contracts["GPURegistry"]["address"]):
        _raise("E_REGISTRY_BINDING", "JobEscrow registry binding differs from GPURegistry.", "$.config.escrow.registry")
    if _address_key(document["commitment"]["anchorContract"]) != _address_key(contracts["ResultAnchor"]["address"]):
        _raise("E_ANCHOR_BINDING", "Commitment anchor binding differs from ResultAnchor.", "$.commitment.anchorContract")
    if _address_key(document["commitment"]["deploymentId"]) != _address_key(document["deploymentId"]):
        _raise("E_ANCHOR_BINDING", "Commitment deployment identity differs from the manifest.", "$.commitment.deploymentId")
    previous_deployment_id = document["previousDeploymentId"]
    if previous_deployment_id is not None and _address_key(previous_deployment_id) == _address_key(document["deploymentId"]):
        _raise("E_DEPLOYMENT_ID", "Previous and current deployment identities must differ.", "$.previousDeploymentId")
    if _address_key(previous_deployment_id) != _address_key(document["contracts"]["ComputeToken"].get("priorManifest", {}).get("deploymentId")):
        if document["contracts"]["ComputeToken"].get("reused"):
            _raise("E_DEPLOYMENT_ID", "Reused token reference differs from previousDeploymentId.", "$.previousDeploymentId")

    signatures = artifacts.signatures["contracts"]
    for contract in _CONTRACTS:
        build = contracts[contract]["provenance"]["build"]
        expected_abi = _normalize_hash(signatures[contract]["abiSha256"])
        if _normalize_hash(build["abiSha256"]) != expected_abi:
            _raise("E_ABI_HASH", "Manifest ABI hash differs from the pinned C-ABI artifact.", f"$.contracts.{contract}.provenance.build.abiSha256")
        if contract == "ComputeToken" and contracts[contract].get("reused"):
            continue
        if not _build_matches_pin(build, artifacts.pin):
            _raise("E_BUILD_PIN", "Contract build does not match the proposed C-ABI build pin.", f"$.contracts.{contract}.provenance.build")

    if document["commitment"]["domain"].lower() != _COMMITMENT_DOMAIN:
        _raise("E_COMMITMENT_DOMAIN", "Commitment domain differs from the C-ABI proposal.", "$.commitment.domain")
    if document["eip712"]["quoteTypeHash"].lower() != _QUOTE_TYPEHASH:
        _raise("E_QUOTE_TYPE_HASH", "Quote type hash differs from the C-ABI proposal.", "$.eip712.quoteTypeHash")
    domain = _expected_domain_separator(document["chainId"], contracts["JobEscrow"]["address"])
    if document["eip712"]["domainSeparator"].lower() != domain:
        _raise("E_EIP712_DOMAIN_SEPARATOR", "EIP-712 domain separator does not match its immutable inputs.", "$.eip712.domainSeparator")


def _build_matches_pin(build: Mapping[str, Any], pin: Mapping[str, Any]) -> bool:
    compiler = build.get("compiler")
    if not isinstance(compiler, Mapping):
        return False
    expected_compiler = pin.get("compiler", {})
    settings = expected_compiler.get("settings", {})
    if compiler.get("name") != expected_compiler.get("name"):
        return False
    if compiler.get("version") != expected_compiler.get("longVersion"):
        return False
    if compiler.get("evmVersion") != settings.get("evmVersion"):
        return False
    if compiler.get("optimizer") != settings.get("optimizer"):
        return False
    if compiler.get("viaIR") != settings.get("viaIR"):
        return False
    if compiler.get("metadataBytecodeHash") != settings.get("metadata", {}).get("bytecodeHash"):
        return False
    dependencies = build.get("dependencies")
    expected_dependency = {
        "name": "openzeppelin-contracts",
        "version": pin.get("openzeppelin", {}).get("version"),
        "commit": pin.get("openzeppelin", {}).get("gitCommit"),
    }
    return isinstance(dependencies, list) and dependencies == [expected_dependency]


def _check_role_matrix(document: Mapping[str, Any]) -> None:
    rows = document["roles"]
    by_pair: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in rows:
        pair = (row["role"], row["contract"])
        if pair in by_pair:
            _raise("E_ROLE_DUPLICATE", "Role matrix contains a duplicate role and contract pair.", "$.roles")
        by_pair[pair] = row
    expected = {( _ADMIN_ROLE, contract) for contract in _CONTRACTS} | set(_SERVICE_ROLE_PAIRS)
    actual = set(by_pair)
    if expected - actual:
        _raise("E_ROLE_MISSING", "Role matrix is missing a required role.", "$.roles")
    if actual - expected:
        _raise("E_ROLE_UNEXPECTED", "Role matrix contains an unexpected role.", "$.roles")

    governance = document["governance"]
    governance_address = _address_key(governance["address"])
    service_holders: list[str] = []
    all_role_holders: list[str] = []
    deployers = {
        _address_key(document["contracts"][contract]["provenance"]["deployer"]["address"])
        for contract in _CONTRACTS
    }
    contract_addresses = {_address_key(document["contracts"][contract]["address"]) for contract in _CONTRACTS}

    for pair, row in by_pair.items():
        role, contract = pair
        holder = _address_key(row["holder"])
        all_role_holders.append(holder)
        if role == _ADMIN_ROLE:
            if holder != governance_address or _address_key(document["contracts"][contract]["governanceState"]["defaultAdmin"]) != governance_address:
                _raise("E_ADMIN_MISMATCH", "Admin role and current default admin must match governance.address.", "$.roles")
            if row["holderKind"] != governance["kind"]:
                _raise("E_HOLDER_KIND", "Admin role holder kind must match governance kind.", "$.roles")
            if "lane" in row:
                _raise("E_LANE_NOT_ALLOWED", "Admin roles must not declare transaction lanes.", "$.roles")
        else:
            service_holders.append(holder)
            if row["holderKind"] != "eoa":
                _raise("E_HOLDER_KIND", "Service role holders must be EOAs.", "$.roles")
            if role in _SENDING_ROLES:
                lane = row.get("lane")
                if not isinstance(lane, str) or not lane:
                    _raise("E_LANE_MISSING", "Every transaction-sending service role needs a lane.", "$.roles")
            elif "lane" in row:
                _raise("E_LANE_NOT_ALLOWED", "Quote signers must not declare transaction lanes.", "$.roles")

    quote_signer_holders = [
        _address_key(row["holder"]) for pair, row in by_pair.items() if pair[0] == "QUOTE_SIGNER_ROLE"
    ]
    outgoing = document["quoteSigners"]["outgoing"]
    service_holders.extend(_address_key(item["address"]) for item in outgoing)
    if len(service_holders) != len(set(service_holders)) or governance_address in set(service_holders):
        _raise("E_ROLE_HOLDER_REUSED", "Service role holders, outgoing signer and governance must be distinct.", "$.roles")
    if any(holder in deployers for holder in all_role_holders + service_holders) or governance_address in deployers:
        _raise("E_DEPLOYER_HOLDS_ROLE", "A deployer cannot be a role holder, outgoing signer or governance.", "$.roles")
    if any(holder in contract_addresses for holder in all_role_holders + service_holders):
        _raise("E_HOLDER_IS_CONTRACT", "A service role holder cannot be one of the deployed contracts.", "$.roles")
    if any(_address_key(item["address"]) in {_address_key(retired["address"]) for retired in document["quoteSigners"]["retired"]} for item in outgoing):
        _raise("E_RETIRED_SIGNER", "A retired quote signer cannot be outgoing.", "$.quoteSigners.outgoing")
    retired = {_address_key(item["address"]) for item in document["quoteSigners"]["retired"]}
    if retired.intersection(service_holders):
        _raise("E_RETIRED_SIGNER", "A retired quote signer cannot hold a service role.", "$.quoteSigners.retired")

    sending_lanes = [row["lane"] for pair, row in by_pair.items() if pair[0] in _SENDING_ROLES]
    if len(sending_lanes) != len(set(sending_lanes)):
        _raise("E_LANE_REUSED", "Transaction-sending service roles need distinct lanes.", "$.roles")

    environment = document["environment"]
    if (environment == "anvil" and governance["kind"] != "eoa") or (environment == "sepolia" and governance["kind"] != "multisig"):
        _raise("E_GOVERNANCE_KIND", "Governance kind does not match the environment.", "$.governance.kind")
    if governance["kind"] == "multisig":
        multisig = governance.get("multisig")
        owners = multisig.get("owners", []) if isinstance(multisig, Mapping) else []
        if (
            not isinstance(multisig, Mapping)
            or multisig.get("threshold") != 2
            or len(owners) != 3
            or len({_address_key(item) for item in owners}) != 3
        ):
            _raise("E_MULTISIG_CONFIG", "Sepolia governance requires a two-of-three multisig with distinct owners.", "$.governance.multisig")
        owner_set = {_address_key(item) for item in owners}
        if owner_set.intersection(service_holders) or owner_set.intersection(deployers):
            _raise("E_MULTISIG_CONFIG", "Multisig owners cannot be service holders or deployers.", "$.governance.multisig.owners")


def _check_governance_and_ranges(document: Mapping[str, Any]) -> None:
    states: dict[str, Mapping[str, Any]] = {}
    for contract in _CONTRACTS:
        record = document["contracts"][contract]
        args = record["provenance"]["constructorArgs"]
        state = record["governanceState"]
        initial_delay = args["initialAdminDelay"]
        if initial_delay == 0 or state["defaultAdminDelaySeconds"] == 0:
            _raise("E_ADMIN_DELAY_ZERO", "Initial and current admin delays must be positive.", f"$.contracts.{contract}")
        if initial_delay > _UINT48_MAX or state["defaultAdminDelaySeconds"] > _UINT48_MAX:
            _raise("E_UINT_RANGE", "Admin delay does not fit uint48.", f"$.contracts.{contract}")
        pending_admin = state["pendingDefaultAdmin"]
        if pending_admin is not None and pending_admin["acceptSchedule"] > _UINT48_MAX:
            _raise("E_UINT_RANGE", "Admin transfer schedule does not fit uint48.", f"$.contracts.{contract}.governanceState.pendingDefaultAdmin")
        pending_delay = state["pendingDefaultAdminDelay"]
        if pending_delay is not None:
            if pending_delay["newDelaySeconds"] > _UINT48_MAX:
                _raise("E_UINT_RANGE", "Pending admin delay does not fit uint48.", f"$.contracts.{contract}.governanceState.pendingDefaultAdminDelay.newDelaySeconds")
            if pending_delay["effectSchedule"] > _UINT48_MAX:
                _raise("E_UINT_RANGE", "Admin delay schedule does not fit uint48.", f"$.contracts.{contract}.governanceState.pendingDefaultAdminDelay.effectSchedule")
        states[contract] = state

    changes = document["governanceChanges"]
    last_change: dict[str, Mapping[str, Any]] = {}
    for item in changes:
        last_change[item["contract"]] = item["resultingState"]
    for contract in _CONTRACTS:
        record = document["contracts"][contract]
        args = record["provenance"]["constructorArgs"]
        initial = {
            "defaultAdmin": args["initialGovernance"],
            "pendingDefaultAdmin": None,
            "defaultAdminDelaySeconds": args["initialAdminDelay"],
            "pendingDefaultAdminDelay": None,
        }
        expected = last_change.get(contract, initial)
        if dict(states[contract]) != dict(expected):
            _raise("E_GOVERNANCE_UNRECORDED", "Current governance state lacks a matching immutable change record.", f"$.contracts.{contract}.governanceState")

    ttl = document["config"]["escrow"]["maxQuoteTtlSeconds"]
    cooldown = document["config"]["faucet"]["backendCooldownSeconds"]
    if ttl == 0 or cooldown == 0:
        _raise("E_ZERO_PARAMETER", "Quote TTL and backend cooldown must be positive.", "$.config")
    if ttl > _UINT64_MAX:
        _raise("E_UINT_RANGE", "Quote TTL does not fit uint64.", "$.config.escrow.maxQuoteTtlSeconds")
    decimals = document["config"]["token"]["decimals"]
    if decimals > 255:
        _raise("E_UINT_RANGE", "Token decimals do not fit uint8.", "$.config.token.decimals")


def _check_amount_coherence(document: Mapping[str, Any]) -> None:
    cap = _strict_amount(document, ("config", "token", "supplyCapBaseUnits"))
    claim = _strict_amount(document, ("config", "faucet", "claimAmountBaseUnits"))
    daily = _strict_amount(document, ("config", "faucet", "dailyCapBaseUnits"))
    if not claim <= daily <= cap:
        _raise("E_AMOUNT_COHERENCE", "Claim amount, daily cap and supply cap are not ordered.", "$.config")


def _check_reused_token(
    document: Mapping[str, Any], prior_manifests: Mapping[str, PinnedPriorManifest] | None
) -> None:
    token = document["contracts"]["ComputeToken"]
    prior_ref = token.get("priorManifest")
    if not token.get("reused"):
        if prior_ref is not None:
            _raise("E_PRIOR_MANIFEST_MISSING", "A non-reused token cannot claim a prior manifest.", "$.contracts.ComputeToken.priorManifest")
        return
    if not isinstance(prior_ref, Mapping) or not isinstance(prior_manifests, Mapping):
        _raise("E_PRIOR_MANIFEST_MISSING", "A reused token requires a separately supplied pinned prior manifest.", "$.contracts.ComputeToken.priorManifest")
    prior = prior_manifests.get(_address_key(prior_ref.get("deploymentId")))
    if not isinstance(prior, PinnedPriorManifest):
        _raise("E_PRIOR_MANIFEST_MISSING", "A trusted prior manifest is not available.", "$.contracts.ComputeToken.priorManifest")
    if _address_key(document.get("previousDeploymentId")) != _address_key(prior_ref.get("deploymentId")):
        _raise("E_DEPLOYMENT_ID", "previousDeploymentId differs from the pinned prior token identity.", "$.previousDeploymentId")
    if (
        prior.sha256 != _normalize_hash(prior_ref.get("manifestSha256"))
        or prior.repository_commit != str(prior_ref.get("repositoryCommit", "")).lower()
        or _address_key(prior.manifest.get("deploymentId")) != _address_key(prior_ref.get("deploymentId"))
        or prior.manifest.get("manifestClass") != document.get("manifestClass")
    ):
        _raise("E_PRIOR_MANIFEST_MISSING", "Prior manifest identity or external pin does not match.", "$.contracts.ComputeToken.priorManifest")
    old_token = prior.manifest.get("contracts", {}).get("ComputeToken", {})
    old_config = prior.manifest.get("config", {})
    if (
        _address_key(token.get("address")) != _address_key(old_token.get("address"))
        or token.get("version") != old_token.get("version")
        or _deep_thaw(token.get("provenance")) != _deep_thaw(old_token.get("provenance"))
        or document["config"]["token"] != old_config.get("token")
        or document["config"]["faucet"]["claimAmountBaseUnits"] != old_config.get("faucet", {}).get("claimAmountBaseUnits")
        or document["config"]["faucet"]["dailyCapBaseUnits"] != old_config.get("faucet", {}).get("dailyCapBaseUnits")
    ):
        _raise("E_PROVENANCE_MISMATCH", "Reused token provenance and immutable configuration differ from its pinned manifest.", "$.contracts.ComputeToken")


def _load_and_validate_manifest_json(
    raw_json: str | bytes,
    *,
    purpose: ManifestPurpose | str,
    prior_manifests: Mapping[str, PinnedPriorManifest] | None = None,
) -> ManifestValidationResult:
    """Parse and validate offline; successful output is never chain readiness."""
    try:
        selected_purpose = purpose if isinstance(purpose, ManifestPurpose) else ManifestPurpose(purpose)
    except (TypeError, ValueError) as exc:
        raise ManifestValidationError("E_MANIFEST_CLASS", "Validation purpose is unsupported.") from exc
    document = _strict_json_loads(raw_json)
    if not isinstance(document, dict):
        _raise("E_SCHEMA", "Manifest root must be a JSON object.")
    if type(document.get("manifestVersion")) is not int:
        _raise("E_SCHEMA", "Manifest version must use an exact integer value.", "$.manifestVersion")

    if any(value == "PENDING_PARAMS" for _, value in _walk_values(document)):
        _raise("E_PENDING_PARAMS", "Manifest contains an unresolved PENDING_PARAMS value.")
    _check_missing_immutable_fields(document)

    amounts: dict[tuple[str, ...], int] = {}
    for parts in _AMOUNT_PATHS:
        amounts[parts] = _strict_amount(document, parts)

    chain_id = document.get("chainId")
    environment = document.get("environment")
    if type(chain_id) is not int or chain_id not in {31337, 11155111}:
        _raise("E_CHAIN_NOT_ALLOWED", "Chain is not in the C-ABI allowlist.", "$.chainId")
    if (environment, chain_id) not in {("anvil", 31337), ("sepolia", 11155111)}:
        _raise("E_CHAIN_ENVIRONMENT_MISMATCH", "Chain ID does not match the named environment.", "$.chainId")
    manifest_class = document.get("manifestClass")
    if not isinstance(manifest_class, str) or manifest_class not in {"placeholder-fixture", "anvil-verification", "release"}:
        _raise("E_MANIFEST_CLASS", "Manifest class is unsupported.", "$.manifestClass")
    if manifest_class == "anvil-verification" and chain_id != 31337:
        _raise("E_VERIFICATION_CHAIN", "Anvil verification must use chain 31337.", "$.chainId")

    for contract in _CONTRACTS:
        args = _path_get(document, ("contracts", contract, "provenance", "constructorArgs"), {})
        if isinstance(args, Mapping) and (
            {
                "defaultAdmin",
                "pendingDefaultAdmin",
                "defaultAdminDelay",
                "defaultAdminDelaySeconds",
                "pendingDefaultAdminDelay",
                "currentAdmin",
                "currentAdminDelay",
            }
            & set(args)
        ):
            _raise("E_GOVERNANCE_AS_CONSTRUCTOR", "Current governance state cannot be represented as constructor arguments.", f"$.contracts.{contract}.provenance.constructorArgs")

    artifacts = load_cabi_artifacts()
    _schema_validate(document, artifacts.schema)
    disposition = _validate_purpose_and_class(document, selected_purpose)

    if disposition is not ReadinessDisposition.NEVER_READY:
        if any(_is_repeated_placeholder(value) for _, value in _walk_values(document)):
            _raise("E_PLACEHOLDER_VALUE", "Repeated-byte placeholders cannot be verified or released.")
    if selected_purpose is ManifestPurpose.RELEASE:
        _raise("E_RELEASE_NOT_AUTHORIZED", "Offline A02A validation cannot authenticate release approval.", "$.approval")

    _check_reused_token(document, prior_manifests)
    _check_constructor_identity(document)
    _check_build_and_bindings(document, artifacts)
    _check_amount_coherence(document)
    _check_governance_and_ranges(document)
    _check_role_matrix(document)
    return ManifestValidationResult(_deep_freeze(document), selected_purpose, disposition)


def load_and_validate_manifest_json(
    raw_json: str | bytes,
    *,
    purpose: ManifestPurpose | str,
    prior_manifests: Mapping[str, PinnedPriorManifest] | None = None,
) -> ManifestValidationResult:
    """Normalize malformed parser/type failures without exposing Python errors."""
    try:
        return _load_and_validate_manifest_json(
            raw_json, purpose=purpose, prior_manifests=prior_manifests
        )
    except ManifestValidationError:
        raise
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise ManifestValidationError("E_SCHEMA", "Manifest contains malformed values.") from exc


def _equivalent(left: Any, right: Any) -> bool:
    if isinstance(left, str) and isinstance(right, str) and left.startswith("0x") and right.startswith("0x"):
        return left.lower() == right.lower()
    return left == right


def _expected_role_members(manifest: Mapping[str, Any]) -> dict[str, dict[str, list[str]]]:
    expected: dict[str, dict[str, list[str]]] = {contract: {} for contract in _CONTRACTS}
    for row in manifest["roles"]:
        expected[row["contract"]].setdefault(row["role"], []).append(_address_key(row["holder"]))
    for outgoing in manifest["quoteSigners"]["outgoing"]:
        expected["JobEscrow"].setdefault("QUOTE_SIGNER_ROLE", []).append(_address_key(outgoing["address"]))
    for contract in expected:
        for role in expected[contract]:
            expected[contract][role].sort()
    return expected


def compare_synthetic_observation(
    result: ManifestValidationResult,
    observation: Mapping[str, Any],
) -> None:
    """Compare test data only; success never proves an RPC read or readiness."""
    manifest = result.manifest
    if not isinstance(observation, Mapping):
        _raise("E_OBSERVED_GETTER", "Synthetic observation must be an object.")
    if observation.get("chainId") != manifest.get("chainId"):
        _raise("E_OBSERVED_CHAIN_ID", "Synthetic chain ID differs from manifest.", "$.observation.chainId")

    contracts = manifest["contracts"]
    code_hashes = observation.get("codeHashes")
    if not isinstance(code_hashes, Mapping) or any(
        not _equivalent(code_hashes.get(contract), contracts[contract]["provenance"]["build"]["runtimeBytecodeKeccak256"])
        for contract in _CONTRACTS
    ):
        _raise("E_OBSERVED_CODE_HASH", "Synthetic runtime code hash differs from manifest.", "$.observation.codeHashes")

    getters = observation.get("getters")
    if not isinstance(getters, Mapping):
        _raise("E_OBSERVED_GETTER", "Synthetic getter values are missing.", "$.observation.getters")
    expected_getters: dict[str, dict[str, Any]] = {
        "ComputeToken": {
            "deploymentId": contracts["ComputeToken"]["provenance"]["constructorArgs"]["deploymentId_"],
            "name": manifest["config"]["token"]["name"],
            "symbol": manifest["config"]["token"]["symbol"],
            "decimals": manifest["config"]["token"]["decimals"],
            "cap": manifest["config"]["token"]["supplyCapBaseUnits"],
            "claimAmount": manifest["config"]["faucet"]["claimAmountBaseUnits"],
            "dailyCap": manifest["config"]["faucet"]["dailyCapBaseUnits"],
        },
        "GPURegistry": {"deploymentId": manifest["deploymentId"]},
        "JobEscrow": {
            "deploymentId": manifest["deploymentId"],
            "token": manifest["config"]["escrow"]["token"],
            "registry": manifest["config"]["escrow"]["registry"],
            "maxQuoteTtl": manifest["config"]["escrow"]["maxQuoteTtlSeconds"],
            "quoteTypeHash": manifest["eip712"]["quoteTypeHash"],
            "domainSeparator": manifest["eip712"]["domainSeparator"],
        },
        "ResultAnchor": {"deploymentId": manifest["deploymentId"], "supportedSchemeVersion": manifest["commitment"]["schemeVersion"]},
    }
    for contract, fields in expected_getters.items():
        observed = getters.get(contract)
        if not isinstance(observed, Mapping) or any(not _equivalent(observed.get(name), expected) for name, expected in fields.items()):
            _raise("E_OBSERVED_GETTER", "Synthetic immutable getter differs from manifest.", f"$.observation.getters.{contract}")

    observed_roles = observation.get("roleMembers")
    if not isinstance(observed_roles, Mapping):
        _raise("E_OBSERVED_ROLE_MEMBERSHIP", "Synthetic role membership is missing.", "$.observation.roleMembers")
    deployers = {
        _address_key(contracts[name]["provenance"]["deployer"]["address"]) for name in _CONTRACTS
    }
    for roles in observed_roles.values():
        if isinstance(roles, Mapping):
            for members in roles.values():
                if isinstance(members, (list, tuple)) and any(_address_key(member) in deployers for member in members):
                    _raise("E_DEPLOYER_HOLDS_ROLE", "A synthetic observation grants a role to a deployer.", "$.observation.roleMembers")
    normalized_observed: dict[str, dict[str, list[str]]] = {}
    try:
        for contract, roles in observed_roles.items():
            if not isinstance(roles, Mapping):
                raise TypeError
            normalized_observed[contract] = {}
            for role, members in roles.items():
                if not isinstance(members, (list, tuple)):
                    raise TypeError
                normalized_observed[contract][role] = sorted(_address_key(member) for member in members)
    except (TypeError, AttributeError) as exc:
        raise ManifestValidationError("E_OBSERVED_ROLE_MEMBERSHIP", "Synthetic role observation is malformed.", path="$.observation.roleMembers") from exc
    if normalized_observed != _expected_role_members(manifest):
        _raise("E_OBSERVED_ROLE_MEMBERSHIP", "Synthetic role membership differs from the manifest.", "$.observation.roleMembers")

    governance_state = observation.get("governanceState")
    if not isinstance(governance_state, Mapping):
        _raise("E_OBSERVED_GOVERNANCE", "Synthetic governance state is missing.", "$.observation.governanceState")
    for contract in _CONTRACTS:
        if governance_state.get(contract) != _deep_thaw(contracts[contract]["governanceState"]):
            # MappingProxy/tuple conversion is normalized for regular JSON dictionaries.
            if _deep_thaw(governance_state.get(contract)) != _deep_thaw(contracts[contract]["governanceState"]):
                _raise("E_OBSERVED_GOVERNANCE", "Synthetic governance state differs from manifest.", f"$.observation.governanceState.{contract}")
