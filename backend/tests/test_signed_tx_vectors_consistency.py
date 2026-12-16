"""Data-consistency test for the C-PREFLIGHT signed-transaction vectors (C05A, slice 1).

This test checks the vector files against the frozen C-ABI artifacts and against themselves. It contains no
transaction validator and imports no relay code: it reads ``chain_relay/ports.py`` as text only.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from Crypto.Hash import keccak

ROOT = Path(__file__).resolve().parents[2]
CABI = ROOT / "docs" / "architecture" / "phases" / "phase3-mvp" / "c-abi"
VECTORS = ROOT / "docs" / "architecture" / "phases" / "phase3-mvp" / "c-preflight" / "signed-tx-vectors"
PORTS = ROOT / "backend" / "src" / "gpu_marketplace" / "chain_relay" / "ports.py"

ACTION_DOMAIN_STRING = b"FOXISM:ACTION:V1"
PADDED_TYPES = ("address", "uint64", "uint16", "uint8")
GAS_FEE_FIELDS = ("gasLimit", "maxFeePerGas", "maxPriorityFeePerGas")
EXPECTED_ABI_HASH_ENDS = {
    "JobEscrow": ("0x3dd77bd5", "2660"),
    "ResultAnchor": ("0xe7489cf5", "59f76b"),
    "ComputeToken": ("0xab6af90f", "79c1"),
    "GPURegistry": ("0x6fd013c2", "d64d"),
}


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _keccak(data: bytes) -> bytes:
    return keccak.new(digest_bits=256, data=data).digest()


def _hex(data: bytes) -> str:
    return "0x" + data.hex()


def _unhex(value: str) -> bytes:
    assert value.startswith("0x")
    return bytes.fromhex(value[2:])


def _word(type_name: str, value: Any) -> bytes:
    if type_name == "address":
        raw = _unhex(value)
        assert len(raw) == 20
        return raw.rjust(32, b"\x00")
    if type_name == "bytes32":
        raw = _unhex(value)
        assert len(raw) == 32
        return raw
    assert type_name.startswith("uint") and isinstance(value, int) and value >= 0
    return value.to_bytes(32, "big")


def _encode(selector: str, params: list[dict[str, Any]], values: dict[str, Any]) -> bytes:
    return _unhex(selector) + b"".join(_word(p["type"], values[p["name"]]) for p in params)


SIGNATURES = _load(CABI / "abi" / "signatures.json")
ACTION_MAP = _load(VECTORS / "action_map.json")
POSITIVE = _load(VECTORS / "positive_cases.json")
NEGATIVE = _load(VECTORS / "negative_cases.json")
AD_VECTORS = _load(CABI / "vectors" / "action_digest.json")

ROWS = {row["kind"]: row for row in ACTION_MAP["kinds"]}
POSITIVE_CASES = {case["id"]: case for case in POSITIVE["cases"] + POSITIVE["replacementCases"]}
NEGATIVE_CASES = NEGATIVE["cases"]


def _ports_tree() -> ast.Module:
    return ast.parse(PORTS.read_text(encoding="utf-8"))


def _class_members(tree: ast.Module, name: str) -> dict[str, str]:
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return {
                target.id: ast.literal_eval(stmt.value)
                for stmt in node.body
                if isinstance(stmt, ast.Assign)
                for target in stmt.targets
                if isinstance(target, ast.Name)
            }
    raise AssertionError(f"{name} not found in ports.py")


def _signer_role_of(tree: ast.Module) -> dict[str, str]:
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "SIGNER_ROLE_OF":
            assert isinstance(node.value, ast.Dict)
            return {key.attr: value.attr for key, value in zip(node.value.keys, node.value.values, strict=True)}
    raise AssertionError("SIGNER_ROLE_OF not found in ports.py")


# ---------------------------------------------------------------- action map


def test_action_map_covers_exactly_the_eight_action_kinds_of_ports() -> None:
    tree = _ports_tree()
    assert set(ROWS) == set(_class_members(tree, "ActionKind"))
    assert len(ROWS) == 8 and len(ACTION_MAP["kinds"]) == 8
    roles = _signer_role_of(tree)
    assert {kind: row["signerRole"] for kind, row in ROWS.items()} == roles
    assert set(roles.values()) <= set(_class_members(tree, "SignerRole"))


def test_action_map_selectors_and_argument_order_match_the_frozen_abi() -> None:
    for kind, row in ROWS.items():
        contract = SIGNATURES["contracts"][row["contract"]]
        entries = [f for f in contract["functions"] if f["signature"] == row["function"]]
        assert len(entries) == 1, kind
        entry = entries[0]
        assert row["selector"] == entry["selector"], kind
        assert _hex(_keccak(row["function"].encode())[:4]) == row["selector"], kind
        assert [f"{a['type']} {a['name']}" for a in row["arguments"]] == entry["inputs"], kind
        assert entry["stateMutability"] == "nonpayable", kind


def test_action_map_roles_events_and_digest_arguments_are_consistent() -> None:
    role_ids = SIGNATURES["roleIds"]
    for kind, row in ROWS.items():
        assert row["onChainRole"] in role_ids, kind
        assert row["onChainRole"] == row["signerRole"] + "_ROLE", kind
        names = [a["name"] for a in row["arguments"]]
        assert row["businessIdArgument"] == names[0], kind
        if kind == "MINT_CLAIM":
            assert row["actionIdArgument"] == "claimId" == names[0], kind
        else:
            assert row["actionIdArgument"] == "actionId" == names[-1], kind
        action_id_index = names.index(row["actionIdArgument"])
        assert row["digestArguments"] == [n for i, n in enumerate(names) if i != action_id_index], kind
        event_names = {e["signature"].split("(")[0] for e in SIGNATURES["contracts"][row["contract"]]["events"]}
        for event in row["matchingEvents"].values():
            assert event in event_names, (kind, event)
    assert ROWS["SETTLE"]["matchingEvents"] == {"1": "EscrowPaid", "2": "EscrowRefunded"}


def test_abi_sha256_values_match_the_artifacts_and_signatures() -> None:
    assert set(ACTION_MAP["abiSha256"]) == set(EXPECTED_ABI_HASH_ENDS)
    for name, value in ACTION_MAP["abiSha256"].items():
        contract = SIGNATURES["contracts"][name]
        data = (CABI / "abi" / contract["abiFile"]).read_bytes().replace(b"\r\n", b"\n")
        assert len(value) == 66 and value == value.lower()
        assert value == contract["abiSha256"], name
        assert value == "0x" + hashlib.sha256(data).hexdigest(), name
        prefix, suffix = EXPECTED_ABI_HASH_ENDS[name]
        assert value.startswith(prefix) and value.endswith(suffix), name


def test_action_map_has_no_excluded_function() -> None:
    excluded = ("fund", "reclaimExpired", "pauseFunding", "resumeFunding", "grantRole", "revokeRole", "renounceRole")
    for row in ROWS.values():
        assert row["function"].split("(")[0] not in excluded
    assert set(ACTION_MAP["excluded"]) >= {"fund", "reclaimExpired", "pauseFunding", "resumeFunding"}


# ------------------------------------------------------------ positive cases


def test_positive_ids_are_unique_and_cover_every_kind_and_both_settle_decisions() -> None:
    ids = [c["id"] for c in POSITIVE["cases"] + POSITIVE["replacementCases"]]
    assert len(ids) == len(set(ids))
    assert {c["kind"] for c in POSITIVE["cases"]} == set(ROWS)
    settle = sorted(c["stored"]["decision"] for c in POSITIVE["cases"] if c["kind"] == "SETTLE")
    assert settle == [1, 2]
    assert len(POSITIVE["cases"]) == 9


def _case_values(case: dict[str, Any]) -> dict[str, Any]:
    return case["arguments"]


@pytest.mark.parametrize("case", POSITIVE["cases"] + POSITIVE["replacementCases"], ids=lambda c: c["id"])
def test_positive_calldata_is_encoded_from_the_abi_and_context_is_coherent(case: dict[str, Any]) -> None:
    row = ROWS[case["kind"]]
    stored, tx, pin = case["stored"], case["tx"], case["pin"]
    expected = _encode(row["selector"], row["arguments"], _case_values(case))
    assert tx["data"] == _hex(expected) == stored["calldata"]
    words = [expected[4 + 32 * i : 36 + 32 * i] for i in range(len(row["arguments"]))]
    assert len(expected) == 4 + 32 * len(row["arguments"])
    assert _hex(words[0]) == stored["businessId"]
    assert _hex(words[[a["name"] for a in row["arguments"]].index(row["actionIdArgument"])]) == stored["actionId"]
    if case["kind"] == "SETTLE":
        assert stored["decision"] == int.from_bytes(words[1], "big") in (1, 2)
    else:
        assert stored["decision"] is None
    if case["kind"] == "MINT_CLAIM":
        assert stored["actionId"] == stored["businessId"] == case["arguments"]["claimId"]
        epoch, expires = case["arguments"]["claimEpoch"], case["arguments"]["expiresAt"]
        assert epoch * 86400 < expires < (epoch + 1) * 86400
    assert stored["kind"] == case["kind"]
    contract_address = pin["contracts"][row["contract"]]
    assert len({*pin["contracts"].values()}) == 4
    assert tx["to"] == contract_address == stored["deployment"]["contract"]
    assert tx["chainId"] == pin["chainId"] == stored["deployment"]["chainId"] == case["lane"]["chainId"]
    assert stored["deployment"]["deploymentId"] == pin["deploymentId"]
    holder = pin["roleHolders"][row["signerRole"]]
    assert holder["contract"] == row["contract"]
    assert tx["recoveredSigner"] == holder["holder"] == case["lane"]["signer"]
    assert case["lane"]["role"] == row["signerRole"]
    assert tx["nonce"] == stored["nonce"]
    assert tx["type"] == "0x02" and tx["value"] == "0" and tx["accessList"] == []
    assert tx["hashMatchesStored"] is True
    for field in GAS_FEE_FIELDS:
        assert tx[field] == "PENDING_PARAMS" or case in POSITIVE["replacementCases"]
    previous = pin["previousDeployment"]
    assert previous["chainId"] != pin["chainId"] and previous["deploymentId"] != pin["deploymentId"]
    assert set(previous["contracts"].values()).isdisjoint(pin["contracts"].values())


@pytest.mark.parametrize("case", POSITIVE["cases"], ids=lambda c: c["id"])
def test_positive_action_digest_is_recomputed_and_matches_the_ad_vectors(case: dict[str, Any]) -> None:
    row = ROWS[case["kind"]]
    values = case["arguments"]
    parts = [
        _keccak(ACTION_DOMAIN_STRING),
        _unhex(case["pin"]["deploymentId"]),
        _word("address", case["tx"]["to"]),
        _unhex(row["selector"]).ljust(32, b"\x00"),
        *(_word(a["type"], values[a["name"]]) for a in row["arguments"] if a["name"] in row["digestArguments"]),
    ]
    digest = _hex(_keccak(b"".join(parts)))
    assert case["stored"]["expectedDigest"] == digest
    ad_id = case["adCase"]
    if ad_id is not None:
        ad = next(c for c in AD_VECTORS["cases"] if c["id"] == ad_id)
        assert ad["actionDigest"] == digest
        assert ad["function"] == row["function"] and ad["contract"] == row["contract"]
    else:
        assert case["kind"] == "SETTLE" and case["stored"]["decision"] == 2


# ------------------------------------------------------------- negative cases


def _get(document: Any, path: str) -> Any:
    for part in path.split("."):
        document = document[part]
    return document


def _set(document: Any, path: str, value: Any) -> None:
    *head, last = path.split(".")
    for part in head:
        document = document[part]
    document[last] = value


def _leaves(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict) and value:
        out: dict[str, Any] = {}
        for key, item in value.items():
            out.update(_leaves(item, f"{prefix}.{key}" if prefix else key))
        return out
    return {prefix: value}


def _apply_edit(base: dict[str, Any], edit: dict[str, Any]) -> str:
    data = bytearray(_unhex(base["tx"]["data"]))
    op = edit["op"]
    if op == "flip_byte":
        data[4 + 32 * edit["word"] + 31] ^= 0x01
    elif op == "append_byte":
        data.append(0x00)
    elif op == "drop_last_byte":
        data.pop()
    elif op == "drop_selector":
        data = data[4:]
    elif op == "set_pad_byte":
        data[4 + 32 * edit["word"]] = 0x01
    elif op == "set_decision":
        data[4 + 32 + 31] = edit["value"]
    elif op == "swap_selector":
        data[:4] = _unhex(ROWS[edit["toKind"]]["selector"])
    elif op == "use_calldata_of_case":
        data = bytearray(_unhex(POSITIVE_CASES[edit["case"]]["tx"]["data"]))
    else:
        raise AssertionError(op)
    return _hex(bytes(data))


def test_negative_ids_are_unique_and_cover_n01_to_n23() -> None:
    ids = [c["id"] for c in NEGATIVE_CASES]
    assert len(ids) == len(set(ids))
    assert {c["n"] for c in NEGATIVE_CASES} == {f"N-{i:02d}" for i in range(1, 24)}
    assert set(NEGATIVE["nCatalog"]) == {f"N-{i:02d}" for i in range(1, 24)}
    for n, entry in NEGATIVE["nCatalog"].items():
        assert all(1 <= check <= 12 for check in entry["checks"]), n


@pytest.mark.parametrize("case", NEGATIVE_CASES, ids=lambda c: c["id"])
def test_negative_case_differs_from_its_base_in_exactly_one_point(case: dict[str, Any]) -> None:
    base = POSITIVE_CASES[case["base"]]
    mutation = case["mutation"]
    path = mutation["path"]
    assert isinstance(path, str) and path and set(mutation) <= {"path", "from", "to", "edit"}
    assert _get(base, path) == mutation["from"]
    assert mutation["to"] != mutation["from"]
    if "edit" in mutation:
        assert path == "tx.data"
        assert _apply_edit(base, mutation["edit"]) == mutation["to"]
    mutated = copy.deepcopy(base)
    _set(mutated, path, copy.deepcopy(mutation["to"]))
    before, after = _leaves(base), _leaves(mutated)
    changed = {k for k in before.keys() | after.keys() if before.get(k, object()) != after.get(k, object())}
    assert len(changed) >= 1
    assert all(k == path or k.startswith(path + ".") for k in changed), changed
    assert mutated != base
    assert case["n"] in NEGATIVE["nCatalog"]
    assert case["violatedChecks"] and set(case["violatedChecks"]) <= set(NEGATIVE["nCatalog"][case["n"]]["checks"])
    assert case["expected"] == {"result": "REFUSE", "storedStateChange": "NONE"}


def test_calldata_edits_change_exactly_what_they_claim() -> None:
    edits = [c for c in NEGATIVE_CASES if "edit" in c["mutation"]]
    assert edits
    for case in edits:
        base = _unhex(POSITIVE_CASES[case["base"]]["tx"]["data"])
        new = _unhex(case["mutation"]["to"])
        op = case["mutation"]["edit"]["op"]
        if op in ("flip_byte", "set_pad_byte", "set_decision"):
            assert len(new) == len(base)
            assert sum(a != b for a, b in zip(base, new, strict=True)) == 1, case["id"]
        elif op in ("append_byte", "drop_last_byte"):
            assert abs(len(new) - len(base)) == 1, case["id"]
        elif op == "drop_selector":
            assert new == base[4:], case["id"]
        elif op == "swap_selector":
            assert new[4:] == base[4:] and new[:4] != base[:4], case["id"]
        if op in ("set_pad_byte",):
            word = case["mutation"]["edit"]["word"]
            row = ROWS[POSITIVE_CASES[case["base"]]["kind"]]
            assert row["arguments"][word]["type"] in PADDED_TYPES, case["id"]


def test_pending_params_cases_are_not_run_and_no_number_is_invented() -> None:
    for case in NEGATIVE_CASES:
        path = case["mutation"]["path"]
        gas_related = path.split(".")[-1] in GAS_FEE_FIELDS or case["mutation"].get("pendingParams") is True
        if gas_related:
            assert case["status"] == "NOT_RUN" and case["notRunReason"].startswith("PENDING_PARAMS"), case["id"]
        else:
            assert case["status"] == "READY" and "notRunReason" not in case, case["id"]
    gas_cases = [c for c in NEGATIVE_CASES if c["status"] == "NOT_RUN"]
    assert {c["n"] for c in gas_cases} >= {"N-20", "N-22"}
    for case in POSITIVE["cases"]:
        assert all(case["tx"][f] == "PENDING_PARAMS" for f in GAS_FEE_FIELDS)
    text = (VECTORS / "positive_cases.json").read_text(encoding="utf-8")
    assert "privateKey" not in text and "mnemonic" not in text


def test_every_n_case_has_at_least_one_negative_vector() -> None:
    count: dict[str, int] = {}
    for case in NEGATIVE_CASES:
        count[case["n"]] = count.get(case["n"], 0) + 1
    assert set(count) == {f"N-{i:02d}" for i in range(1, 24)}
    n05_pairs = {
        (POSITIVE_CASES[c["base"]]["lane"]["role"], c["mutation"]["to"]) for c in NEGATIVE_CASES if c["n"] == "N-05"
    }
    assert len(n05_pairs) == 20
    n12_words = sum(len(ROWS[c["kind"]]["arguments"]) for c in POSITIVE["cases"])
    assert count["N-12"] == n12_words
