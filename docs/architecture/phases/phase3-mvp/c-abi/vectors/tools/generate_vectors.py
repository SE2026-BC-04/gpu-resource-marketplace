"""Documentation tool: regenerates ../quote.json, ../siwe.json, ../anchor.json and ../action_digest.json. See ../README.md.

Not part of the application: nothing imports it, no test or CI job runs it, and it uses public test keys only.
Generator library set: pycryptodome + eth-keys (eth-account as a third check of the EIP-712 digest).
"""
import base64, hashlib, importlib.metadata as md, json, pathlib, sys
from Crypto.Hash import keccak, SHA256, SHA3_256
from Crypto.Signature import eddsa
from eth_keys import keys
from eth_utils import to_checksum_address
from eth_account.messages import encode_typed_data, encode_defunct
import rfc8785
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

HERE = pathlib.Path(__file__).resolve()
REPO = HERE.parents[7]
OUT = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parents[1]
sys.path.insert(0, str(REPO / "backend" / "src"))
from gpu_marketplace.result_verification.wire_v1 import extract_signed_parts_v1
from gpu_marketplace.result_verification.verifier_v1 import SIGNED_RESULT_V1_PREFIX

N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
K = lambda b: keccak.new(digest_bits=256, data=b).digest()
H = lambda b: "0x" + b.hex()
U = lambda n, w=32: n.to_bytes(w, "big")
A = lambda a: bytes(12) + bytes.fromhex(a[2:])
B = lambda h: bytes.fromhex(h[2:])

# public Anvil/Hardhat test keys #0 #1 #2: never reuse
PK = {"quoteSigner": "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80",
      "wallet": "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d",
      "other": "0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a"}
KEY = {k: keys.PrivateKey(B(v)) for k, v in PK.items()}
ADDR = {k: to_checksum_address(v.public_key.to_address()) for k, v in KEY.items()}
assert ADDR["quoteSigner"] == "0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266" and ADDR["wallet"] == "0x70997970C51812dc3A010C7d01b50e0d17dc79C8"

def sign(digest, who):
    s = KEY[who].sign_msg_hash(digest)
    return U(s.r) + U(s.s) + bytes([27 + s.v])

def recover(digest, sig):
    r, s, v = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:64], "big"), sig[64]
    try:
        sg = keys.Signature(vrs=(v - 27, r, s)); return to_checksum_address(sg.recover_public_key_from_msg_hash(digest).to_address())
    except Exception:
        return None

def high_s(sig):
    r, s, v = sig[:32], int.from_bytes(sig[32:64], "big"), sig[64]
    return r + U(N - s) + bytes([55 - v])  # 27<->28

def form_ok(sig):
    if len(sig) != 65: return "SIGNATURE_LENGTH"
    if sig[64] not in (27, 28): return "SIGNATURE_V"
    if int.from_bytes(sig[32:64], "big") > N // 2: return "SIGNATURE_HIGH_S"
    return None

LIBS = {"python": sys.version.split()[0], "pycryptodome": md.version("pycryptodome"), "eth-keys": md.version("eth-keys"),
        "eth-account": md.version("eth-account"), "eth-utils": md.version("eth-utils"), "rfc8785": md.version("rfc8785"), "cryptography": md.version("cryptography")}
TESTKEYS = {"note": "PUBLIC well-known Anvil/Hardhat test keys #0, #1, #2. Test only. Never use them anywhere else.",
            **{k: {"privateKey": PK[k], "address": ADDR[k]} for k in PK}}
STATUS = "PROPOSED, not frozen"

# ---------------------------------------------------------------- quote.json
DT = K(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")
QT = K(b"Quote(bytes32 escrowId,address payer,address payee,uint256 amount,uint64 expiresAt,bytes32 providerRef,uint64 providerVersion,bytes32 deploymentId)")
assert H(DT) == "0x8b73c3c69bb8fe3d512ecc4cf759cc79239f7b179b0ffacaa9a75d522b39400f"
assert H(QT) == "0x241b0d7102c2c91a1a4371d419320863f254fe4a3ad9745598bf98c0be7a52c8"
DOM = {"name": "Foxism Job Escrow", "version": "1", "chainId": 999999999, "verifyingContract": "0x" + "33" * 20}
QUOTE = {"escrowId": "0x" + "11" * 32, "payer": ADDR["wallet"], "payee": ADDR["other"], "amount": "1500000000000000000",
         "expiresAt": 1893456000, "providerRef": "0x" + "22" * 32, "providerVersion": 3, "deploymentId": "0x" + "dd" * 32}
TYPES = {"EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"}, {"name": "chainId", "type": "uint256"}, {"name": "verifyingContract", "type": "address"}],
         "Quote": [{"name": "escrowId", "type": "bytes32"}, {"name": "payer", "type": "address"}, {"name": "payee", "type": "address"}, {"name": "amount", "type": "uint256"},
                   {"name": "expiresAt", "type": "uint64"}, {"name": "providerRef", "type": "bytes32"}, {"name": "providerVersion", "type": "uint64"}, {"name": "deploymentId", "type": "bytes32"}]}

def domain_sep(d): return K(DT + K(d["name"].encode()) + K(d["version"].encode()) + U(d["chainId"]) + A(d["verifyingContract"]))
def struct_hash(q): return K(QT + B(q["escrowId"]) + A(q["payer"]) + A(q["payee"]) + U(int(q["amount"])) + U(q["expiresAt"]) + B(q["providerRef"]) + U(q["providerVersion"]) + B(q["deploymentId"]))
def digest_of(d, q): return K(b"\x19\x01" + domain_sep(d) + struct_hash(q))

def third_check(d, q):  # eth-account's own encoder
    m = encode_typed_data(domain_data=d, message_types={"Quote": TYPES["Quote"]},
                          message_data={**q, "amount": int(q["amount"])})
    return K(b"\x19\x01" + m.header + m.body)

BASE_DIGEST = digest_of(DOM, QUOTE); assert third_check(DOM, QUOTE) == BASE_DIGEST
BASE_SIG = sign(BASE_DIGEST, "quoteSigner")

def qcase(cid, desc, d, q, sig, derivation, expect_reason=None, signed_with="quoteSigner", form=None):
    dg = digest_of(d, q); assert third_check(d, q) == dg
    form = form_ok(sig)
    rec = recover(dg, sig) if sig[64:] in (b"\x1b", b"\x1c") and len(sig) == 65 else None
    ok = form is None and rec == ADDR["quoteSigner"]
    return {"id": cid, "description": desc, "domain": d, "quote": q, "domainSeparator": H(domain_sep(d)), "structHash": H(struct_hash(q)),
            "digest": H(dg), "signature": H(sig), "signatureDerivation": derivation, "recoveredAddress": rec,
            "expect": {"signatureLayer": "accept" if ok else "reject", "reason": None if ok else (form or "RECOVERED_NOT_QUOTE_SIGNER"),
                       "proposedError": None if ok else "InvalidQuoteSignature"}}

cases = [qcase("Q-001", "valid quote, signed by the quote signer test key", DOM, QUOTE, BASE_SIG, "sign(digest, quoteSigner)")]
alt = {"escrowId": "0x" + "12" * 32, "payer": ADDR["other"], "payee": ADDR["quoteSigner"], "amount": "1500000000000000001",
       "expiresAt": 1893456001, "providerRef": "0x" + "23" * 32, "providerVersion": 4, "deploymentId": "0x" + "de" * 32}
for i, f in enumerate(QUOTE, 2):
    cases.append(qcase(f"Q-{i:03d}", f"field `{f}` altered after signing", DOM, {**QUOTE, f: alt[f]}, BASE_SIG, "same as Q-001"))
for i, (desc, dd) in enumerate([("domain name changed (case)", {"name": "foxism job escrow"}), ("domain version changed", {"version": "2"}),
                                ("chain ID changed", {"chainId": 999999998}), ("verifying contract changed", {"verifyingContract": "0x" + "99" * 20})], 10):
    cases.append(qcase(f"Q-{i:03d}", desc, {**DOM, **dd}, QUOTE, BASE_SIG, "same as Q-001"))
cases.append(qcase("Q-014", "signed by another key (not the quote signer)", DOM, QUOTE, sign(BASE_DIGEST, "other"), "sign(digest, other)"))
cases.append(qcase("Q-015", "high s (s' = n - s, v flipped): recovers the same signer but is not canonical", DOM, QUOTE, high_s(BASE_SIG), "high-s form of Q-001"))
for i, v in enumerate([0, 1, 26, 29], 16):
    cases.append(qcase(f"Q-{i:03d}", f"v = {v} instead of 27 or 28", DOM, QUOTE, BASE_SIG[:64] + bytes([v]), f"Q-001 with v set to {v}"))
compact = BASE_SIG[:32] + U(int.from_bytes(BASE_SIG[32:64], "big") | ((BASE_SIG[64] - 27) << 255))
cases.append(qcase("Q-020", "64-byte EIP-2098 compact signature (r || yParityAndS)", DOM, QUOTE, compact, "EIP-2098 compact form of Q-001"))
cases.append(qcase("Q-021", "signature truncated to 64 raw bytes (r || s)", DOM, QUOTE, BASE_SIG[:64], "Q-001 without v"))
cases.append(qcase("Q-022", "signature with one extra byte (66 bytes)", DOM, QUOTE, BASE_SIG + b"\x00", "Q-001 plus a zero byte"))

TTL = 3600  # placeholder, not a candidate value
def fund_check(ts, exp, ttl):
    if not ts < exp: return "reject", "QuoteExpired"  # first, so the subtraction below cannot underflow
    if not exp - ts <= ttl: return "reject", "QuoteTtlTooLong"
    return "accept", None
def bind_check(ts, exp): return ("accept", None) if ts < exp else ("reject", "QuoteExpired")
def reclaim_check(ts, exp): return ("accept", None) if ts >= exp else ("reject", "NotYetExpired")
E = QUOTE["expiresAt"]
stateful = []
for sid, desc, ts, exp in [("T-001", "block.timestamp = expiresAt - 1", E - 1, E), ("T-002", "block.timestamp = expiresAt", E, E),
                           ("T-003", "block.timestamp = expiresAt + 1", E + 1, E),
                           ("T-004", "expiresAt - block.timestamp = MAX_QUOTE_TTL (at the limit)", E - TTL, E),
                           ("T-005", "expiresAt - block.timestamp = MAX_QUOTE_TTL + 1 (one second beyond)", E - TTL - 1, E)]:
    f, b, r = fund_check(ts, exp, TTL), bind_check(ts, exp), reclaim_check(ts, exp)
    stateful.append({"id": sid, "description": desc, "blockTimestamp": ts, "expiresAt": exp, "maxQuoteTtl": TTL,
                     "fund": {"result": f[0], "proposedError": f[1]}, "bind": {"result": b[0], "proposedError": b[1]},
                     "reclaimExpired": {"result": r[0], "proposedError": r[1]}})
quote = {"meta": {"status": STATUS, "source": "SIGNING.md section 1 (EIP-712 Quote), section 1.2 (signature rules), section 5 (clocks); CONTRACTS.md section 5 (fund, bind, reclaimExpired), INV-13",
                  "boundTo": "The Quote type hash below, which covers exactly the 8 fields of SIGNING.md section 1.1 (kept by DEC-P3-CABI-01: escrowId is the only on-chain intent identifier). If the Quote changes, regenerate this file.",
                  "domainTypeHash": H(DT), "quoteTypeHash": H(QT),
                  "generatedWith": LIBS, "digestAlsoChecked": "eth-account encode_typed_data (same digest for every case)",
                  "checkedWith": "see checkedWith (written by the checker)", "testKeys": TESTKEYS,
                  "placeholders": {"chainId": 999999999, "verifyingContract": "0x3333...3333 (the JobEscrow placeholder of ROLES_DEPLOYMENT.md section 8)", "deploymentId": "0xdddd...dddd", "maxQuoteTtlSeconds": f"{TTL}, a placeholder; the real value is PENDING_PARAMS"},
                  "signatureLayerMeaning": "accept = canonical 65-byte signature, v 27 or 28, low s, and the recovered address is the quote signer test key. The on-chain role check is stateful and not shown by a vector.",
                  "statefulNote": "Entries under `stateful` are pure arithmetic on block.timestamp, expiresAt and MAX_QUOTE_TTL: fund requires block.timestamp < expiresAt and then expiresAt - block.timestamp <= MAX_QUOTE_TTL. They do not prove the contract state, the registry check, pause, the one-time escrowId or finality; those need stateful tests.",
                  "caseCount": {"signature": len(cases), "stateful": len(stateful)}},
         "types": TYPES, "cases": cases, "stateful": stateful}
(OUT / "quote.json").write_text(json.dumps(quote, indent=2) + "\n", encoding="utf-8", newline="\n")

# ---------------------------------------------------------------- siwe.json
WALLET = ADDR["wallet"]
def siwe_text(f):
    return (f"{f['domain']} wants you to sign in with your Ethereum account:\n{f['address']}\n\n{f['statement']}\n\n"
            f"URI: {f['uri']}\nVersion: 1\nChain ID: {f['chainId']}\nNonce: {f['nonce']}\nIssued At: {f['issuedAt']}\n"
            f"Expiration Time: {f['expirationTime']}\nRequest ID: {f['requestId']}")
def erc191(text): b = text.encode(); return K(b"\x19Ethereum Signed Message:\n" + str(len(b)).encode() + b)
def f_for(purpose, nonce, rid):
    return {"domain": "app.example.test", "address": WALLET, "statement": f"Link this wallet to your Foxism account. Purpose: {purpose}. This signature does not approve any payment.",
            "uri": "https://app.example.test/wallet", "chainId": 999999999, "nonce": nonce, "issuedAt": "2030-01-01T00:00:00.000Z",
            "expirationTime": "2030-01-01T00:05:00.000Z", "requestId": rid}
FB = f_for("BIND", "0123456789abcdef0123456789abcdef", "challenge-0001")
FR = f_for("REBIND", "fedcba9876543210fedcba9876543210", "challenge-0002")
def scase(cid, desc, stored_fields, submitted_text, signed_text, sig, derivation, expect_reason=None):
    stored = siwe_text(stored_fields); dg = erc191(submitted_text); dg_signed = erc191(signed_text)
    form = form_ok(sig); rec = recover(dg, sig) if len(sig) == 65 and sig[64] in (27, 28) else None
    if submitted_text != stored: reason = "MESSAGE_MISMATCH"
    elif form: reason = form
    elif rec != stored_fields["address"]: reason = "SIGNER_MISMATCH"
    else: reason = None
    return {"id": cid, "description": desc, "storedChallenge": {"purpose": "REBIND" if "REBIND" in stored_fields["statement"] else "BIND", "fields": stored_fields, "text": stored},
            "submittedText": submitted_text, "signedText": signed_text, "digest": H(dg), "signedDigest": H(dg_signed), "signature": H(sig), "signatureDerivation": derivation,
            "recoveredAddress": rec, "expect": {"stateless": "accept" if reason is None else "reject", "reason": reason}}
tb, tr = siwe_text(FB), siwe_text(FR)
sb, sr = sign(erc191(tb), "wallet"), sign(erc191(tr), "wallet")
sc = []
sc.append(scase("S-001", "valid BIND", FB, tb, tb, sb, "sign(erc191(text), wallet)"))
sc.append(scase("S-002", "valid REBIND", FR, tr, tr, sr, "sign(erc191(text), wallet)"))
sc.append(scase("S-003", "purpose swapped: the wallet signed the REBIND text, the stored challenge is BIND", FB, tr, tr, sr, "REBIND signature of S-002"))
for i, (desc, ch) in enumerate([("wrong domain in the signed message", {"domain": "evil.example.test"}), ("wrong URI in the signed message", {"uri": "https://app.example.test/other"}),
                                ("wrong chain ID in the signed message", {"chainId": 999999998}), ("wrong address in the signed message", {"address": ADDR["other"]})], 4):
    tt = siwe_text({**FB, **ch}); sc.append(scase(f"S-{i:03d}", desc, FB, tt, tt, sign(erc191(tt), "wallet"), "sign(erc191(altered text), wallet)"))
tampered = tb.replace("approve any payment", "approve any payment now")
sc.append(scase("S-008", "text altered after signing: submitted text is the stored text, the signature covers an altered text", FB, tb, tampered, sign(erc191(tampered), "wallet"), "sign(erc191(altered text), wallet)"))
sc.append(scase("S-009", "text altered after signing: submitted text differs from the stored text", FB, tampered, tb, sb, "same as S-001"))
sc.append(scase("S-010", "signed by another key", FB, tb, tb, sign(erc191(tb), "other"), "sign(erc191(text), other)"))
sc.append(scase("S-011", "high s", FB, tb, tb, high_s(sb), "high-s form of S-001"))
sc.append(scase("S-012", "v = 0", FB, tb, tb, sb[:64] + b"\x00", "S-001 with v = 0"))
sc.append(scase("S-013", "64-byte EIP-2098 compact signature", FB, tb, tb, sb[:32] + U(int.from_bytes(sb[32:64], "big") | ((sb[64] - 27) << 255)), "compact form of S-001"))
exp_epoch = 1893456300
sst = []
for sid, desc, now in [("T-001", "database clock = Expiration Time - 1 second", exp_epoch - 1), ("T-002", "database clock = Expiration Time", exp_epoch), ("T-003", "database clock = Expiration Time + 1 second", exp_epoch + 1)]:
    sst.append({"id": sid, "description": desc, "caseRef": "S-001", "expirationTimeUnix": exp_epoch, "now": now, "result": "accept" if now < exp_epoch else "reject", "reason": None if now < exp_epoch else "CHALLENGE_EXPIRED"})
sst.append({"id": "T-004", "description": "same valid proof submitted twice: the first consumes the challenge, the second is refused", "caseRef": "S-001",
            "sequence": [{"submission": 1, "result": "accept", "reason": None}, {"submission": 2, "result": "reject", "reason": "NONCE_ALREADY_USED"}]})
sst.append({"id": "T-005", "description": "valid REBIND proof, but the binding changed after the challenge was issued: expected version 1, current version 2", "caseRef": "S-002",
            "expectedBindingVersion": 1, "currentBindingVersion": 2, "result": "reject", "reason": "BINDING_VERSION_STALE"})
sst.append({"id": "T-006", "description": "two valid REBIND proofs for two different challenges, both expecting version 1, submitted concurrently: one commits, the other is stale", "caseRef": "S-002",
            "expectedBindingVersion": 1, "sequence": [{"submission": 1, "result": "accept", "reason": None}, {"submission": 2, "result": "reject", "reason": "BINDING_VERSION_STALE"}]})
siwe = {"meta": {"status": STATUS, "source": "SIGNING.md section 2 (SIWE and ERC-191), section 2.2 (verification), section 2.3 (rebind and binding version), section 1.2 (signature form)",
                 "boundTo": "The message layout of ERC-4361 as listed in SIGNING.md section 2.1. The statement wording below is an example, not the proposed server text. Domain and URI are example.test placeholders.",
                 "expiryBoundary": "PROPOSED: valid while the database clock is before Expiration Time, refused at or after it (same direction as block.timestamp < expiresAt). See SIGNING.md section 2.2.",
                 "generatedWith": LIBS, "checkedWith": "see checkedWith (written by the checker)", "testKeys": TESTKEYS,
                 "reasonLabels": "Reason strings are labels local to this file, not proposed API errors.",
                 "statefulNote": "`stateful` entries (expiry boundary, nonce reuse, binding version) restate the rule and use no signature of their own. A vector cannot prove them: they need a test with a clock and a challenge table.",
                 "caseCount": {"signature": len(sc), "stateful": len(sst)}}, "cases": sc, "stateful": sst}
(OUT / "siwe.json").write_text(json.dumps(siwe, indent=2) + "\n", encoding="utf-8", newline="\n")

# ---------------------------------------------------------------- anchor.json
UU = lambda c: f"{c*8}-{c*4}-4{c*3}-8{c*3}-{c*12}"
PAYLOAD = {"schema_version": "1", "result_id": UU("1"), "job_id": UU("2"), "attempt_id": UU("3"), "worker_id": UU("4"), "listing_id": UU("5"),
           "outcome": "SUCCESS", "failure_reason": None, "result_digest": "sha256:" + "ab" * 32, "finished_at": "2030-01-01T00:00:00.000000Z", "key_id": UU("6")}
SEED = bytes([7]) * 32
EDKEY = eddsa.import_private_key(SEED)
PUB = EDKEY.public_key().export_key(format="raw")
def ed_sign(m): return eddsa.new(EDKEY, "rfc8032").sign(m)
PREFIX = SIGNED_RESULT_V1_PREFIX
CTX = {"chainId": 999999999, "anchorContract": "0x" + "44" * 20, "deploymentId": "0x" + "dd" * 32, "anchorId": "0x" + "a1" * 32, "salt": "0x" + "5a" * 32, "schemeVersion": 1,
       "commitmentDomainString": "FOXISM:RESULT-ANCHOR:V1"}
def build(payload, ctx, variant="v1", sig_override=None):
    jcs = bytes(rfc8785.dumps(payload))
    m = (PREFIX[:-1] + jcs) if variant == "noLFInM" else PREFIX + jcs
    sig = ed_sign(PREFIX + jcs) if sig_override is None else sig_override
    sigfield = sig if variant != "b64urlSignature" else base64.urlsafe_b64encode(sig).rstrip(b"=")
    ev_prefix = b"FOXISM:EVIDENCE:V1" + (b"" if variant == "noLFInEvidence" else b"\x0a")
    ev_in = ev_prefix + (b"" if variant == "noLengthPrefix" else U(len(m), 4)) + m + sigfield
    ev = SHA256.new(ev_in).digest()
    dom_hash = (lambda b: SHA3_256.new(b).digest()) if variant == "sha3Domain" else K
    com_hash = (lambda b: SHA3_256.new(b).digest()) if variant == "sha3Commitment" else K
    dom = dom_hash(ctx["commitmentDomainString"].encode())
    if ctx.get("evidenceDigestOverride"): ev = B(ctx["evidenceDigestOverride"])
    if variant == "encodePacked":
        enc = dom + U(ctx["schemeVersion"], 2) + U(ctx["chainId"]) + B(ctx["anchorContract"]) + B(ctx["deploymentId"]) + B(ctx["anchorId"]) + B(ctx["salt"]) + ev
    else:
        enc = dom + U(ctx["schemeVersion"]) + U(ctx["chainId"]) + A(ctx["anchorContract"]) + B(ctx["deploymentId"]) + B(ctx["anchorId"]) + B(ctx["salt"]) + ev
    return {"jcs": jcs, "m": m, "sig": sig, "evidenceInput": ev_in, "evidenceDigest": ev, "commitmentDomain": dom, "encoded": enc, "commitment": com_hash(enc)}
base = build(PAYLOAD, CTX)
# the repo helper must agree with the bytes used here
envelope = json.dumps({"payload": PAYLOAD, "signature": base64.urlsafe_b64encode(base["sig"]).rstrip(b"=").decode(), "signature_encoding": "base64url-no-padding"}).encode()
helper_jcs, helper_sig = extract_signed_parts_v1(envelope, max_bytes=16384, max_depth=4)
assert helper_jcs == base["jcs"] and helper_sig == base["sig"] and PREFIX + helper_jcs == base["m"]
eddsa.new(EDKEY.public_key(), "rfc8032").verify(base["m"], base["sig"])
assert H(base["commitmentDomain"]) == "0x0a9baef3d3f005b25319ac120ed9de248c53a3ce907699ae8b113e4042efe563"

def acase(cid, desc, variant, payload, ctx, changed, sig_override=None):
    r = build(payload, ctx, variant, sig_override)
    return {"id": cid, "description": desc, "variant": variant, "changed": changed, "payload": payload, "payloadJcs": r["jcs"].decode(),
            "signature64": H(r["sig"]), "context": ctx, "mHex": H(r["m"]), "evidenceDigest": H(r["evidenceDigest"]),
            "commitmentDomain": H(r["commitmentDomain"]), "commitment": H(r["commitment"]),
            "differsFromValid": r["commitment"] != base["commitment"]}
ac = [acase("A-001", "valid: M, evidenceDigest and commitment", "v1", PAYLOAD, CTX, None)]
flip = lambda s: s[:-1] + ("0" if s[-1] != "0" else "1")
ac.append(acase("A-002", "payload field changed (result_digest), same signature", "v1", {**PAYLOAD, "result_digest": "sha256:" + "ab" * 31 + "ac"}, CTX, "payload.result_digest", base["sig"]))
ac.append(acase("A-003", "signature changed by one bit", "v1", PAYLOAD, CTX, "signature64", base["sig"][:-1] + bytes([base["sig"][-1] ^ 1])))
for i, (f, v) in enumerate([("schemeVersion", 2), ("chainId", 999999998), ("anchorContract", "0x" + "99" * 20), ("deploymentId", "0x" + "de" * 32), ("anchorId", "0x" + "a2" * 32),
                            ("salt", "0x" + "5b" * 32), ("commitmentDomainString", "FOXISM:RESULT-ANCHOR:V2")], 4):
    ac.append(acase(f"A-{i:03d}", f"commitment input `{f}` altered" + (" (another salt)" if f == "salt" else ""), "v1", PAYLOAD, {**CTX, f: v}, f))
ac.append(acase("A-011", "evidenceDigest input altered directly (one bit)", "v1", PAYLOAD, {**CTX, "evidenceDigestOverride": H(bytes([base["evidenceDigest"][0] ^ 1]) + base["evidenceDigest"][1:])}, "evidenceDigest"))
ac.append(acase("A-012", "line feed missing after the evidence domain string", "noLFInEvidence", PAYLOAD, CTX, "construction"))
ac.append(acase("A-013", "line feed missing after the signed-result prefix inside M", "noLFInM", PAYLOAD, CTX, "construction"))
ac.append(acase("A-014", "uint32 length prefix of M missing", "noLengthPrefix", PAYLOAD, CTX, "construction"))
ac.append(acase("A-015", "base64url text (86 ASCII bytes) used instead of the 64 raw signature bytes", "b64urlSignature", PAYLOAD, CTX, "construction"))
ac.append(acase("A-016", "NIST SHA3-256 used instead of Keccak-256 for the commitment", "sha3Commitment", PAYLOAD, CTX, "construction"))
ac.append(acase("A-017", "NIST SHA3-256 used instead of Keccak-256 for commitmentDomain", "sha3Domain", PAYLOAD, CTX, "construction"))
ac.append(acase("A-018", "abi.encodePacked used instead of abi.encode", "encodePacked", PAYLOAD, CTX, "construction"))
# The accepted public sample of ADR-004 section 3.4 (also used by backend/tests/test_signed_v1_wire.py).
# Its signature was produced by the ADR author; no private key exists here.
ADR = {"source": "docs/architecture/decisions/ADR-004-signed-result.md section 3.4",
       "publicKeyHex": "0xd75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
       "signatureBase64url": "903mx-bzZtTjVuZR_r6BfuZt-ghu4IG_Tknq1_wkFTv4SFE91BJ_1uDXwt-AGU71cki9s-xzwU8QdRQOWQT2AQ",
       "signedBytesSha256": "0x152b4b0f1dd8c4a1ed96524247dc682892a0cfa661fbc396d32af5bfdcd16728"}
ADR_TEXT = (REPO / ADR["source"].split(" ")[0]).read_text(encoding="utf-8")
assert all(v.removeprefix("0x") in ADR_TEXT for v in (ADR["publicKeyHex"], ADR["signatureBase64url"], ADR["signedBytesSha256"]))
ADR_PAYLOAD = {"schema_version": "1", "result_id": "11111111-1111-4111-8111-111111111111", "job_id": "22222222-2222-4222-8222-222222222222",
               "attempt_id": "33333333-3333-4333-8333-333333333333", "worker_id": "44444444-4444-4444-8444-444444444444",
               "listing_id": "55555555-5555-4555-8555-555555555555", "outcome": "SUCCESS", "failure_reason": None,
               "result_digest": "sha256:09f2515ffa28dcb5b292d813bab12b968bcad73292ef2a98d63ca3ed77e2af38",
               "finished_at": "2026-10-18T08:00:00.000000Z", "key_id": "66666666-6666-4666-8666-666666666666"}
compact_envelope = json.dumps({"payload": ADR_PAYLOAD, "signature": ADR["signatureBase64url"], "signature_encoding": "base64url-no-padding"}, separators=(",", ":"))
shuffled_envelope = json.dumps({"signature_encoding": "base64url-no-padding", "signature": ADR["signatureBase64url"], "payload": dict(reversed(list(ADR_PAYLOAD.items())))}, indent=1)
for cid, desc, envelope_text in [("A-019", "accepted ADR-004 sample: parts taken from the envelope with the repository helper", compact_envelope),
                                 ("A-020", "the same sample with members reordered and whitespace added: same signed bytes, same commitment as A-019", shuffled_envelope)]:
    jcs, sig = extract_signed_parts_v1(envelope_text.encode(), max_bytes=16384, max_depth=4)
    assert "0x" + hashlib.sha256(PREFIX + jcs).hexdigest() == ADR["signedBytesSha256"] and len(PREFIX + jcs) == 533
    Ed25519PublicKey.from_public_bytes(B(ADR["publicKeyHex"])).verify(sig, PREFIX + jcs)
    case = acase(cid, desc, "v1", ADR_PAYLOAD, CTX, "sample", sig)
    assert case["payloadJcs"].encode() == jcs
    ac.append({**case, "signatureSource": "adr004", "envelope": envelope_text})
assert ac[-1]["commitment"] == ac[-2]["commitment"]
assert all(c["differsFromValid"] for c in ac[1:]), [c["id"] for c in ac[1:] if not c["differsFromValid"]]
anchor = {"meta": {"status": STATUS, "source": "SIGNING.md section 3 (result commitment, version 1); wire helper `extract_signed_parts_v1` in backend/src/gpu_marketplace/result_verification/wire_v1.py and prefix SIGNED_RESULT_V1_PREFIX in verifier_v1.py",
                   "boundTo": "Commitment V1 as written in SIGNING.md section 3. The two domain strings are proposed by the reference and not frozen. If the construction changes, regenerate this file.",
                   "constructionVariants": {"v1": "the proposed construction", "noLFInEvidence": "no 0x0A after FOXISM:EVIDENCE:V1", "noLFInM": "no 0x0A after the signed-result prefix", "noLengthPrefix": "no uint32_be(len(M))",
                                            "b64urlSignature": "base64url text of the signature instead of 64 raw bytes", "sha3Commitment": "NIST SHA3-256 for the outer hash", "sha3Domain": "NIST SHA3-256 for commitmentDomain", "encodePacked": "abi.encodePacked layout instead of abi.encode"},
                   "generatedWith": LIBS, "helperAgrees": "the repo helper extract_signed_parts_v1 returns the same JCS payload bytes and signature bytes as used here (asserted at generation)",
                   "ed25519": {"note": "TEST seed, Ed25519 over M, deterministic. Test only; never reuse.", "seedHex": H(SEED), "publicKeyHex": H(PUB)},
                   "checkedWith": "see checkedWith (written by the checker)", "adr004Sample": ADR,
                   "placeholders": "chainId 999999999, anchor contract 0x4444...4444, deploymentId 0xdddd...dddd, UUIDs and digests are repeated-digit placeholders (A-019 and A-020 use the ADR-004 sample payload)",
                   "statefulNote": "A vector shows that a changed input changes the result. It does not prove that the contract stores or rejects anything (AnchorConflict, publisher role); those are stateful tests.",
                   "caseCount": {"cases": len(ac)}}, "cases": ac}
(OUT / "anchor.json").write_text(json.dumps(anchor, indent=2) + "\n", encoding="utf-8", newline="\n")
print("generated", len(cases), len(stateful), len(sc), len(sst), len(ac), LIBS)

# ---------------------------------------------------------------- action_digest.json
ACTION_DOMAIN = K(b"FOXISM:ACTION:V1")
DEPLOYMENT, OTHER_DEPLOYMENT = "0x" + "dd" * 32, "0x" + "de" * 32
TARGET = {"ComputeToken": "0x" + "11" * 20, "GPURegistry": "0x" + "22" * 20, "JobEscrow": "0x" + "33" * 20, "ResultAnchor": "0x" + "44" * 20}
OTHER_TARGET = "0x" + "5a" * 20
REF, ESCROW, ANCHOR = ("ref", "bytes32", "0x" + "22" * 32), ("escrowId", "bytes32", "0x" + "11" * 32), ("anchorId", "bytes32", "0x" + "ab" * 32)
WALLET = ("wallet", "address", ADDR["other"])
VERSION = ("expectedVersion", "uint64", 3)
# mintClaim needs claimEpoch == block.timestamp / 86400 and block.timestamp < expiresAt (CONTRACTS.md section 3), so the
# sample expiry is the middle of its epoch: at the epoch start no block of that epoch could mint it.
CLAIM_EPOCH = 21915
CLAIM_EXPIRES_AT = CLAIM_EPOCH * 86400 + 43200
# (contract, canonical signature, name of the action ID parameter, arguments in the digest: CONTRACTS.md section 10.1)
ACTIONS = [
    ("ComputeToken", "mintClaim(bytes32,address,uint64,uint64)", "claimId",
     [("recipient", "address", ADDR["wallet"]), ("claimEpoch", "uint64", CLAIM_EPOCH), ("expiresAt", "uint64", CLAIM_EXPIRES_AT)]),
    ("GPURegistry", "registerProvider(bytes32,address,bytes32)", "actionId", [REF, WALLET]),
    ("GPURegistry", "updateProvider(bytes32,address,uint64,bytes32)", "actionId", [REF, WALLET, VERSION]),
    ("GPURegistry", "deactivateProvider(bytes32,uint64,bytes32)", "actionId", [REF, VERSION]),
    ("GPURegistry", "reactivateProvider(bytes32,address,uint64,bytes32)", "actionId", [REF, WALLET, VERSION]),
    ("JobEscrow", "bind(bytes32,bytes32)", "actionId", [ESCROW]),
    ("JobEscrow", "settle(bytes32,uint8,bytes32)", "actionId", [ESCROW, ("decision", "uint8", 1)]),
    ("ResultAnchor", "publish(bytes32,bytes32,uint16,bytes32)", "actionId",
     [ANCHOR, ("commitment", "bytes32", "0x" + "cd" * 32), ("schemeVersion", "uint16", 1)]),
]
CHANGED = {"recipient": ADDR["other"], "claimEpoch": CLAIM_EPOCH + 1, "expiresAt": CLAIM_EXPIRES_AT + 1, "ref": "0x" + "23" * 32, "wallet": ADDR["wallet"],
           "expectedVersion": 4, "escrowId": "0x" + "12" * 32, "decision": 2, "anchorId": "0x" + "ac" * 32,
           "commitment": "0x" + "ce" * 32, "schemeVersion": 2}
# the selector of another function; update and reactivate take the same types, so only the selector separates them
OTHER_SELECTOR = [1, 2, 4, 1, 2, 6, 5, 6]

def selector_of(signature): return H(K(signature.encode())[:4])

def word(kind, value):
    if kind == "bytes32": return B(value)
    if kind == "address": return A(value)
    assert 0 <= value < 2 ** int(kind[4:])
    return U(value)

def action_case(cid, spec, deployment, target, selector, args, changed=None, base=None):
    contract, signature, id_name, _ = spec
    pre = ACTION_DOMAIN + B(deployment) + A(target) + B(selector) + bytes(28) + b"".join(word(k, v) for _, k, v in args)
    case = {"id": cid, "contract": contract, "function": signature, "functionSelector": selector_of(signature),
            "actionIdParameter": id_name, "deploymentId": deployment, "target": target, "selector": selector,
            "arguments": [{"name": n, "type": k, "value": v} for n, k, v in args], "preimage": H(pre), "actionDigest": H(K(pre))}
    if base:
        case.update({"changed": changed, "baseCase": base["id"], "differsFromBase": H(K(pre)) != base["actionDigest"]})
        assert case["differsFromBase"], cid
    return case

positive, negative = [], []
for i, spec in enumerate(ACTIONS):
    contract, signature, _, args = spec
    sel = selector_of(signature)
    base = action_case(f"AD-{i + 1:03d}", spec, DEPLOYMENT, TARGET[contract], sel, args)
    positive.append(base)
    variants = [(f"argument {n}", DEPLOYMENT, TARGET[contract], sel, args[:j] + [(n, k, CHANGED[n])] + args[j + 1:]) for j, (n, k, _) in enumerate(args)]
    variants += [("deploymentId", OTHER_DEPLOYMENT, TARGET[contract], sel, args),
                 ("target", DEPLOYMENT, OTHER_TARGET, sel, args),
                 ("selector", DEPLOYMENT, TARGET[contract], selector_of(ACTIONS[OTHER_SELECTOR[i]][1]), args)]
    for what, dep, target, selector, a in variants:
        negative.append(action_case(f"AD-N{len(negative) + 1:03d}", spec, dep, target, selector, a, what, base))
# not all negatives are distinct from every positive: updateProvider with the reactivateProvider selector IS that call's digest
assert len({c["actionDigest"] for c in positive}) == len(positive)
action = {"meta": {"status": STATUS, "source": "SIGNING.md section 8 (action digest); CONTRACTS.md section 10.1",
                   "actionDomainString": "FOXISM:ACTION:V1", "actionDomain": H(ACTION_DOMAIN),
                   "encoding": "keccak256(abi.encode(bytes32 ACTION_DOMAIN, bytes32 deploymentId, address target, bytes4 selector, ...arguments))",
                   "actionIdNote": "The action ID is the storage key and is not hashed. For mintClaim the action ID is claimId; there is no second actionId.",
                   "negativeNote": "Each negative case changes one input of its base case and must give another digest.",
                   "mintClaimExpiryNote": f"AD-001 uses claimEpoch {CLAIM_EPOCH} (chain seconds {CLAIM_EPOCH * 86400} up to {(CLAIM_EPOCH + 1) * 86400}, exclusive) and expiresAt {CLAIM_EXPIRES_AT}, the middle of that epoch. mintClaim needs block.timestamp inside the epoch and before expiresAt, so a test mints at a block timestamp from {CLAIM_EPOCH * 86400} to {CLAIM_EXPIRES_AT - 1}. An expiresAt at the epoch start could never be minted. Negative cases change one input only and are digest comparisons, not mintable calls.",
                   "placeholders": "targets, deploymentId, IDs and numbers are samples; the two wallets are public test addresses",
                   "generatedWith": {"python": LIBS["python"], "pycryptodome": LIBS["pycryptodome"]},
                   "checkedWith": "see checkedWith (written by the checker)",
                   "caseCount": {"positive": len(positive), "negative": len(negative)}},
          "cases": positive, "negativeCases": negative}
(OUT / "action_digest.json").write_text(json.dumps(action, indent=2) + "\n", encoding="utf-8", newline="\n")
print("action digest", len(positive), len(negative))
