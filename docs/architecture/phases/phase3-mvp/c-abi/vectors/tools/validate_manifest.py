"""Documentation tool: reference validator for the deployment manifest. Rules: ../../MANIFEST_SEMANTICS.md.

Not part of the application (the runtime validator is A-RPC's) and not run by CI. No network access: it reads only
files of this directory tree. It never says that a deployment is ready; it reports which offline rules fail.

  python validate_manifest.py                                    run every case of ../manifest_negative.json
  python validate_manifest.py <manifest.json> fixture|anvil-verification|release [earlier.json ...]
                                                                 check one manifest for that use; the earlier ones are
                                                                 the pinned manifests a reused token may refer to
"""
import copy
import hashlib
import json
import pathlib
import re
import sys

import jsonschema
from Crypto.Hash import keccak

VECTORS = pathlib.Path(__file__).resolve().parents[1]
CABI = VECTORS.parent
load = lambda p: json.loads(p.read_text(encoding="utf-8"))
SCHEMA = load(CABI / "manifest.schema.json")
SIGNATURES = load(CABI / "abi" / "signatures.json")
PIN = load(CABI / "abi" / "pin.json")

CONTRACTS = ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor")
CHAINS = {"anvil": 31337, "sepolia": 11155111}
MODES = ("fixture", "anvil-verification", "release")  # "fixture" tests the rules only and is never a readiness input
UINT256_MAX = 2**256 - 1
ADMIN, QUOTE_SIGNER = "DEFAULT_ADMIN_ROLE", "QUOTE_SIGNER_ROLE"
ROLE_MATRIX = [(ADMIN, c) for c in CONTRACTS] + [
    ("FAUCET_MINTER_ROLE", "ComputeToken"),
    ("REGISTRAR_ROLE", "GPURegistry"),
    (QUOTE_SIGNER, "JobEscrow"),
    ("BINDER_ROLE", "JobEscrow"),
    ("SETTLEMENT_ROLE", "JobEscrow"),
    ("PAUSER_ROLE", "JobEscrow"),
    ("ANCHOR_PUBLISHER_ROLE", "ResultAnchor"),
]
PLACEHOLDER = re.compile(r"0x([0-9a-fA-F]{2})(?:\1{19}|\1{31})")
NO_LANE = {ADMIN, QUOTE_SIGNER}  # every other holder sends transactions and needs its own lane

# constructor parameter -> manifest path
COMMON = ("deploymentId_", "initialAdminDelay", "initialGovernance")  # contracts/<name>/provenance/constructorArgs
CONSTRUCTORS = {
    "ComputeToken": {"name_": "config/token/name", "symbol_": "config/token/symbol", "decimals_": "config/token/decimals",
                     "cap_": "config/token/supplyCapBaseUnits", "claimAmount_": "config/faucet/claimAmountBaseUnits",
                     "dailyCap_": "config/faucet/dailyCapBaseUnits"},
    "GPURegistry": {},
    "JobEscrow": {"token_": "config/escrow/token", "registry_": "config/escrow/registry",
                  "maxQuoteTtl_": "config/escrow/maxQuoteTtlSeconds"},
    "ResultAnchor": {},
}
for _name, _paths in CONSTRUCTORS.items():
    _paths.update({p: f"contracts/{_name}/provenance/constructorArgs/{p}" for p in COMMON})
# mutable on chain, so never a constructor argument of the provenance
CURRENT_ONLY = {"defaultAdmin", "pendingDefaultAdmin", "defaultAdminDelay", "defaultAdminDelaySeconds", "pendingDefaultAdminDelay"}
BACKEND_REQUIRED = ["config/faucet/backendCooldownSeconds"]
FAUCET_AMOUNTS = ["config/faucet/claimAmountBaseUnits", "config/faucet/dailyCapBaseUnits"]
AMOUNTS = ["config/token/supplyCapBaseUnits", *FAUCET_AMOUNTS]

for _name, _paths in CONSTRUCTORS.items():  # the table must follow the ABI artifact
    _abi = [p.split()[-1] for p in SIGNATURES["contracts"][_name]["constructor"]]
    assert sorted(_abi) == sorted(_paths), f"constructor table of {_name} differs from abi/signatures.json"


def K(data: bytes) -> bytes:
    return keccak.new(digest_bits=256, data=data).digest()


def get(doc, path):
    for part in path.split("/"):
        if not isinstance(doc, dict) or part not in doc:
            return None
        doc = doc[part]
    return doc


def strings(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)
    elif isinstance(value, str):
        yield value


def domain_separator(chain_id: int, escrow: str) -> str:
    return "0x" + K(
        K(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")
        + K(b"Foxism Job Escrow") + K(b"1") + chain_id.to_bytes(32, "big") + bytes(12) + bytes.fromhex(escrow[2:])
    ).hex()


QUOTE_TYPE_HASH = "0x" + K(b"Quote(bytes32 escrowId,address payer,address payee,uint256 amount,uint64 expiresAt,bytes32 providerRef,uint64 providerVersion,bytes32 deploymentId)").hex()
COMMITMENT_DOMAIN = "0x" + K(b"FOXISM:RESULT-ANCHOR:V1").hex()


def role_holders(m):
    """(contract, role) -> set of lower-case addresses that must hold it on chain."""
    out = {}
    for r in m["roles"]:
        out.setdefault((r["contract"], r["role"]), set()).add(r["holder"].lower())
    for old in m["quoteSigners"]["outgoing"]:
        out.setdefault(("JobEscrow", QUOTE_SIGNER), set()).add(old["address"].lower())
    return out


def manifest_sha256(m) -> str:
    """Canonical serialization: object members sorted by name, no whitespace, UTF-8."""
    return "0x" + hashlib.sha256(json.dumps(m, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def lowered(value):
    """Addresses compare without their EIP-55 case."""
    if isinstance(value, dict):
        return {k: lowered(v) for k, v in value.items()}
    return value.lower() if isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]{40}", value) else value


def initial_state(contract):
    args = contract["provenance"]["constructorArgs"]
    return {"defaultAdmin": args["initialGovernance"], "pendingDefaultAdmin": None,
            "defaultAdminDelaySeconds": args["initialAdminDelay"], "pendingDefaultAdminDelay": None}


def check_reused_token(m, earlier):
    """The original provenance of a reused token is the one in the earlier manifest it names."""
    token = m["contracts"]["ComputeToken"]
    ref = token.get("priorManifest")
    if not token["reused"]:
        return ["E_PROVENANCE_MISMATCH"] if ref else []
    prior = next((p for p in earlier if ref and manifest_sha256(p) == ref["manifestSha256"]), None)
    if prior is None:
        return ["E_PRIOR_MANIFEST_MISSING"]
    original = prior["contracts"]["ComputeToken"]
    same = (prior["deploymentId"] == ref["deploymentId"] and prior["chainId"] == m["chainId"]
            and prior["manifestClass"] == m["manifestClass"]
            and lowered(original["address"]) == lowered(token["address"]) and original["version"] == token["version"]
            and lowered(original["provenance"]) == lowered(token["provenance"])
            and prior["config"]["token"] == m["config"]["token"]
            and all(prior["config"]["faucet"][k] == m["config"]["faucet"][k] for k in ("claimAmountBaseUnits", "dailyCapBaseUnits")))
    return [] if same else ["E_PROVENANCE_MISMATCH"]


def check_manifest(m, mode, earlier=()):
    """Returns the sorted error codes. Stages run in order; a failing stage stops the later ones."""
    assert mode in MODES
    # 1. nothing is left to be decided
    if any("PENDING_PARAMS" in s for s in strings(m)):
        return ["E_PENDING_PARAMS"]
    # 2. every immutable constructor parameter is present
    required = {p for paths in CONSTRUCTORS.values() for p in paths.values()} | set(BACKEND_REQUIRED)
    if any(get(m, p) is None for p in required):
        return ["E_MISSING_IMMUTABLE"]
    # 3. money is a canonical decimal string within uint256
    errors = set()
    for path in AMOUNTS:
        v = get(m, path)
        if v == "0" and path in FAUCET_AMOUNTS:
            errors.add("E_FAUCET_ZERO")  # the constructor refuses it too
        elif not isinstance(v, str) or not re.fullmatch(r"[1-9][0-9]*", v):
            errors.add("E_AMOUNT_NOT_CANONICAL")
        elif len(v) > 78 or int(v) > UINT256_MAX:
            errors.add("E_AMOUNT_UINT256_OVERFLOW")
    if errors:
        return sorted(errors)
    # 4. chain allowlist and exact environment
    if m.get("chainId") not in CHAINS.values():
        return ["E_CHAIN_NOT_ALLOWED"]
    if CHAINS.get(m.get("environment")) != m.get("chainId"):
        return ["E_CHAIN_ENVIRONMENT_MISMATCH"]
    if m.get("manifestClass") == "anvil-verification" and m.get("chainId") != CHAINS["anvil"]:
        return ["E_VERIFICATION_CHAIN"]
    # 5. structure
    if any(CURRENT_ONLY & set(get(m, f"contracts/{c}/provenance/constructorArgs") or {}) for c in CONTRACTS):
        return ["E_GOVERNANCE_AS_CONSTRUCTOR"]
    if list(jsonschema.Draft202012Validator(SCHEMA).iter_errors(m)):
        return ["E_SCHEMA"]
    # 6. semantics
    err = errors.add
    kind = m["manifestClass"]
    if mode != "fixture" and kind != mode:
        if kind == "placeholder-fixture":
            err("E_FIXTURE_NEVER_READY")
        else:
            err("E_VERIFICATION_NOT_RELEASE" if mode == "release" else "E_MANIFEST_CLASS")
    elif mode != "fixture" and any(PLACEHOLDER.fullmatch(s) for s in strings(m)):
        err("E_PLACEHOLDER_VALUE")  # an address or hash made of one repeated byte is a sample, not a deployment
    if kind == "anvil-verification" and "approval" in m:
        err("E_VERIFICATION_NOT_RELEASE")
    if kind == "release" and "approval" not in m:
        err("E_RELEASE_NOT_AUTHORIZED")

    contracts = m["contracts"]
    addresses = {c: contracts[c]["address"].lower() for c in CONTRACTS}
    if len(set(addresses.values())) != 4:
        err("E_CONTRACT_ADDRESS_DUPLICATE")
    provenance = {c: contracts[c]["provenance"] for c in CONTRACTS}
    deployers = {provenance[c]["deployer"]["address"].lower() for c in CONTRACTS}
    gov = m["governance"]
    gov_addr = gov["address"].lower()

    pairs = [(r["role"], r["contract"]) for r in m["roles"]]
    if any(p not in ROLE_MATRIX for p in pairs):
        err("E_ROLE_UNEXPECTED")
    if any(p not in pairs for p in ROLE_MATRIX):
        err("E_ROLE_MISSING")
    if len(set(pairs)) != len(pairs):
        err("E_ROLE_DUPLICATE")

    service = [r for r in m["roles"] if r["role"] != ADMIN]
    holders = [r["holder"].lower() for r in service]
    everyone = holders + [r["holder"].lower() for r in m["roles"] if r["role"] == ADMIN]
    if deployers & (set(everyone) | {gov_addr}):
        err("E_DEPLOYER_HOLDS_ROLE")
    if set(everyone) & set(addresses.values()):
        err("E_HOLDER_IS_CONTRACT")
    by_holder = {}
    for r in service:
        by_holder.setdefault(r["holder"].lower(), set()).add(r["role"])
    if any(len(roles) > 1 for roles in by_holder.values()) or gov_addr in by_holder:
        err("E_ROLE_HOLDER_REUSED")
    for r in m["roles"]:
        if r["role"] == ADMIN:
            if r["holder"].lower() != gov_addr:
                err("E_ADMIN_MISMATCH")
            if r["holderKind"] != gov["kind"]:
                err("E_HOLDER_KIND")
        elif r["holderKind"] != "eoa":
            err("E_HOLDER_KIND")
        if r["role"] in NO_LANE and "lane" in r:
            err("E_LANE_NOT_ALLOWED")
        if r["role"] not in NO_LANE and "lane" not in r:
            err("E_LANE_MISSING")
    lanes = [r["lane"] for r in m["roles"] if "lane" in r and r["role"] not in NO_LANE]
    if len(set(lanes)) != len(lanes):
        err("E_LANE_REUSED")

    if gov["kind"] != ("multisig" if m["environment"] == "sepolia" else "eoa"):
        err("E_GOVERNANCE_KIND")
    elif gov["kind"] == "multisig":
        ms = gov.get("multisig")
        owners = [o.lower() for o in ms["owners"]] if ms else []
        if not ms or ms["threshold"] != 2 or len(owners) != 3 or len(set(owners)) != 3 or set(owners) & (set(holders) | deployers):
            err("E_MULTISIG_CONFIG")
    states = {c: contracts[c]["governanceState"] for c in CONTRACTS}
    initial_delays = [provenance[c]["constructorArgs"]["initialAdminDelay"] for c in CONTRACTS]
    delays = initial_delays + [states[c]["defaultAdminDelaySeconds"] for c in CONTRACTS]
    if 0 in delays:
        err("E_ADMIN_DELAY_ZERO")
    for c in CONTRACTS:
        if states[c]["defaultAdmin"].lower() != gov_addr:
            err("E_ADMIN_MISMATCH")
        recorded = [x["resultingState"] for x in m["governanceChanges"] if x["contract"] == c]
        if lowered(states[c]) != lowered(recorded[-1] if recorded else initial_state(contracts[c])):
            err("E_GOVERNANCE_UNRECORDED")
        pending, pending_delay = states[c]["pendingDefaultAdmin"], states[c]["pendingDefaultAdminDelay"]
        delays += [pending["acceptSchedule"]] if pending else []
        delays += [pending_delay["newDelaySeconds"], pending_delay["effectSchedule"]] if pending_delay else []

    config = m["config"]
    ttl = config["escrow"]["maxQuoteTtlSeconds"]
    if ttl == 0 or config["faucet"]["backendCooldownSeconds"] == 0:
        err("E_ZERO_PARAMETER")
    if max(delays) >= 2**48 or ttl >= 2**64 or config["token"]["decimals"] > 255:
        err("E_UINT_RANGE")
    claim, daily, cap = (int(config["faucet"]["claimAmountBaseUnits"]), int(config["faucet"]["dailyCapBaseUnits"]),
                         int(config["token"]["supplyCapBaseUnits"]))
    if not claim <= daily <= cap:  # exact integers; no contract enforces this order, so this check must not be skipped
        err("E_AMOUNT_COHERENCE")
    if config["escrow"]["token"].lower() != addresses["ComputeToken"]:
        err("E_TOKEN_BINDING")
    if config["escrow"]["registry"].lower() != addresses["GPURegistry"]:
        err("E_REGISTRY_BINDING")

    dep = m["deploymentId"]
    reused = contracts["ComputeToken"]["reused"]
    ids = {c: provenance[c]["constructorArgs"]["deploymentId_"] for c in CONTRACTS}
    if (m["previousDeploymentId"] == dep
            or any(ids[c] != dep for c in CONTRACTS[1:])
            or (ids["ComputeToken"] == dep) == reused
            or (reused and m["previousDeploymentId"] is None)):
        err("E_DEPLOYMENT_ID")
    commitment = m["commitment"]
    if commitment["anchorContract"].lower() != addresses["ResultAnchor"] or commitment["deploymentId"] != dep:
        err("E_ANCHOR_BINDING")
    if commitment["domain"] != COMMITMENT_DOMAIN:
        err("E_COMMITMENT_DOMAIN")
    if m["eip712"]["domainSeparator"] != domain_separator(m["chainId"], addresses["JobEscrow"]):
        err("E_EIP712_DOMAIN_SEPARATOR")
    if m["eip712"]["quoteTypeHash"] != QUOTE_TYPE_HASH:
        err("E_QUOTE_TYPE_HASH")

    if any(provenance[c]["build"]["abiSha256"] != SIGNATURES["contracts"][c]["abiSha256"] for c in CONTRACTS):
        err("E_ABI_HASH")
    pinned = PIN["compiler"]
    settings = pinned["settings"]
    for c in CONTRACTS:
        if c == "ComputeToken" and reused:
            continue  # its build is the original one, checked against the earlier manifest
        compiler = provenance[c]["build"]["compiler"]
        oz = [d for d in provenance[c]["build"]["dependencies"] if d["name"] == "openzeppelin-contracts"]
        if (compiler["version"] != pinned["longVersion"] or compiler["evmVersion"] != settings["evmVersion"]
                or compiler["optimizer"] != settings["optimizer"] or compiler["viaIR"] != settings["viaIR"]
                or compiler["metadataBytecodeHash"] != settings["metadata"]["bytecodeHash"]
                or len(oz) != 1 or oz[0]["version"] != PIN["openzeppelin"]["version"] or oz[0]["commit"] != PIN["openzeppelin"]["gitCommit"]):
            err("E_BUILD_PIN")
    errors.update(check_reused_token(m, earlier))

    signers = {r["holder"].lower() for r in m["roles"] if r["role"] == QUOTE_SIGNER}
    outgoing = {o["address"].lower() for o in m["quoteSigners"]["outgoing"]}
    retired = {o["address"].lower() for o in m["quoteSigners"]["retired"]}
    if (signers | outgoing) & retired:
        err("E_RETIRED_SIGNER")
    if signers & outgoing or outgoing & ((set(holders) - signers) | deployers | {gov_addr}):
        err("E_ROLE_HOLDER_REUSED")
    return sorted(errors)


def expected_getters(m):
    c, config = m["contracts"], m["config"]
    own = lambda name: {"deploymentId": c[name]["provenance"]["constructorArgs"]["deploymentId_"]}
    return {
        "ComputeToken": {**own("ComputeToken"), "name": config["token"]["name"], "symbol": config["token"]["symbol"],
                         "decimals": config["token"]["decimals"], "cap": config["token"]["supplyCapBaseUnits"],
                         "claimAmount": config["faucet"]["claimAmountBaseUnits"], "dailyCap": config["faucet"]["dailyCapBaseUnits"]},
        "GPURegistry": own("GPURegistry"),
        "JobEscrow": {**own("JobEscrow"), "token": config["escrow"]["token"].lower(), "registry": config["escrow"]["registry"].lower(),
                      "maxQuoteTtl": config["escrow"]["maxQuoteTtlSeconds"], "quoteTypeHash": m["eip712"]["quoteTypeHash"],
                      "domainSeparator": m["eip712"]["domainSeparator"]},
        "ResultAnchor": {**own("ResultAnchor"), "supportedSchemeVersion": m["commitment"]["schemeVersion"]},
    }


def check_observation(m, seen):
    """Compares a manifest that passed `check_manifest` with values read from a chain (here: supplied as JSON)."""
    errors = set()
    if seen["chainId"] != m["chainId"]:
        errors.add("E_OBSERVED_CHAIN_ID")
    if any(seen["codeHashes"].get(c) != m["contracts"][c]["provenance"]["build"]["runtimeBytecodeKeccak256"] for c in CONTRACTS):
        errors.add("E_OBSERVED_CODE_HASH")
    lower = lambda v: v.lower() if isinstance(v, str) and re.fullmatch(r"0x[0-9a-fA-F]{40}", v) else v
    for contract, getters in expected_getters(m).items():
        if any(lower(seen["getters"].get(contract, {}).get(k)) != v for k, v in getters.items()):
            errors.add("E_OBSERVED_GETTER")
    if any(lowered(seen["governanceState"].get(c)) != lowered(m["contracts"][c]["governanceState"]) for c in CONTRACTS):
        errors.add("E_OBSERVED_GOVERNANCE")
    expected = role_holders(m)
    deployers = {m["contracts"][c]["provenance"]["deployer"]["address"].lower() for c in CONTRACTS}
    actual = {(c, role): {a.lower() for a in members} for c, roles in seen["roleMembers"].items() for role, members in roles.items() if members}
    if any(deployers & members for members in actual.values()):
        errors.add("E_DEPLOYER_HOLDS_ROLE")
    elif actual != expected:
        errors.add("E_OBSERVED_ROLE_MEMBERSHIP")
    return sorted(errors)


def apply_patch(doc, ops):
    doc = copy.deepcopy(doc)
    for op in ops:
        *parents, last = op["path"].lstrip("/").split("/")
        node = doc
        for part in parents:
            node = node[int(part)] if isinstance(node, list) else node[part]
        key = int(last) if isinstance(node, list) and last != "-" else last
        if op["op"] == "remove":
            del node[key]
        elif op["op"] == "add" and isinstance(node, list):
            node.append(op["value"]) if key == "-" else node.insert(key, op["value"])
        else:
            assert op["op"] in ("add", "replace")
            node[key] = op["value"]
    return doc


def run_vectors():
    v = load(VECTORS / "manifest_negative.json")
    bases = {"anvil": load(VECTORS / v["meta"]["anvilFixture"])}
    bases["sepoliaShape"] = apply_patch(bases["anvil"], v["sepoliaShapePatch"])
    bases["reusedToken"] = apply_patch(bases["anvil"], v["reusedTokenPatch"])
    bases["anvilVerification"] = load(VECTORS / v["meta"]["anvilVerificationSample"])
    earlier = [bases["anvil"]]
    matched = mismatched = 0
    for case in v["cases"]:
        manifest = apply_patch(bases[case["base"]], case.get("patch", []))
        if "file" in case:
            manifest = load(VECTORS / case["file"])
        got = check_manifest(manifest, case["mode"], earlier)
        if "observationPatch" in case:
            assert not got, (case["id"], got)
            seen = v["anvilVerificationObservation" if case["base"] == "anvilVerification" else "observation"]
            got = check_observation(manifest, apply_patch(seen, case["observationPatch"]))
        if got == case["expect"]:
            matched += 1
        else:
            mismatched += 1
            print("MISMATCH", case["id"], "expected", case["expect"], "got", got)
    negative = sum(1 for c in v["cases"] if c["expect"])
    print(f"manifest cases={len(v['cases'])} (negative={negative}, positive={len(v['cases']) - negative}) matched={matched} mismatched={mismatched}")
    return 1 if mismatched else 0


if __name__ == "__main__":
    if len(sys.argv) == 1:
        sys.exit(run_vectors())
    found = check_manifest(load(pathlib.Path(sys.argv[1])), sys.argv[2], [load(pathlib.Path(p)) for p in sys.argv[3:]])
    note = {"fixture": "; not a readiness check", "anvil-verification": "; Anvil verification only, never release-ready", "release": ""}
    print(f"offline rules passed (chain checks not run{note[sys.argv[2]]})" if not found else " ".join(found))
    sys.exit(1 if found else 0)
