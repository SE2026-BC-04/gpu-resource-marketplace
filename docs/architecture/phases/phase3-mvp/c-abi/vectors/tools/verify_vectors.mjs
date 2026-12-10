// Documentation tool: independent check of ../*.json with ethers + @noble (the generator uses pycryptodome + eth-keys).
// Not part of the application and not run by CI. Usage and pinned versions: ../README.md.
// node verify_vectors.mjs <vectors dir> [write]   (`write` records checkedWith)
import { readFileSync, writeFileSync } from "node:fs";
import { TypedDataEncoder, SigningKey, hashMessage, getAddress, AbiCoder, solidityPacked, recoverAddress } from "ethers";
import { keccak_256, sha3_256 } from "@noble/hashes/sha3.js";
import { sha256 } from "@noble/hashes/sha2.js";
import { secp256k1 } from "@noble/curves/secp256k1";
import { ed25519 } from "@noble/curves/ed25519";

const [dir, mode] = process.argv.slice(2);
const N = secp256k1.CURVE.n;
const ver = (p) => JSON.parse(readFileSync(new URL(`./node_modules/${p}/package.json`, import.meta.url), "utf8")).version;
const CHECKED = { node: process.version, ethers: ver("ethers"), "@noble/hashes": ver("@noble/hashes"), "@noble/curves": ver("@noble/curves") };
const hx = (h) => Uint8Array.from(Buffer.from(h.slice(2), "hex"));
const xh = (b) => "0x" + Buffer.from(b).toString("hex");
const cat = (...a) => Uint8Array.from(Buffer.concat(a.map((x) => Buffer.from(x))));
const u = (n, w = 32) => hx("0x" + BigInt(n).toString(16).padStart(w * 2, "0"));
const utf = (s) => new TextEncoder().encode(s);
const kk = (b) => keccak_256(b);
let bad = 0, total = 0;
const eq = (what, got, want) => { total++; if (got !== want) { bad++; console.log("MISMATCH", what, "\n  got ", got, "\n  want", want); } };

const addrOf = (pub65) => getAddress("0x" + Buffer.from(kk(pub65.slice(1)).slice(-20)).toString("hex"));
function nobleRecover(digest, sig) {
  try {
    const s = new secp256k1.Signature(BigInt(xh(sig.slice(0, 32))), BigInt(xh(sig.slice(32, 64))), sig[64] - 27);
    return addrOf(s.recoverPublicKey(digest).toRawBytes(false));
  } catch { return null; }
}
function formOk(sig) {
  if (sig.length !== 65) return "SIGNATURE_LENGTH";
  if (sig[64] !== 27 && sig[64] !== 28) return "SIGNATURE_V";
  if (BigInt(xh(sig.slice(32, 64))) > N / 2n) return "SIGNATURE_HIGH_S";
  return null;
}
const highS = (sig) => cat(sig.slice(0, 32), u(N - BigInt(xh(sig.slice(32, 64)))), [55 - sig[64]]);
const compact = (sig) => cat(sig.slice(0, 32), u(BigInt(xh(sig.slice(32, 64))) | (BigInt(sig[64] - 27) << 255n)));
const signWith = (pk, digestHex) => hx(new SigningKey(pk).sign(digestHex).serialized);
const load = (f) => JSON.parse(readFileSync(`${dir}/${f}`, "utf8"));
const save = (f, o) => writeFileSync(`${dir}/${f}`, JSON.stringify(o, null, 2) + "\n");

// ------------------------------------------------------------------ quote
{
  const q = load("quote.json");
  const types = { Quote: q.types.Quote };
  const DT = kk(utf("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"));
  const QT = kk(utf(q.types.Quote ? "Quote(" + q.types.Quote.map((f) => `${f.type} ${f.name}`).join(",") + ")" : ""));
  eq("domainTypeHash", xh(DT), q.meta.domainTypeHash); eq("quoteTypeHash", xh(QT), q.meta.quoteTypeHash);
  const pk = q.meta.testKeys, base = {};
  for (const c of q.cases) {
    const d = c.domain, v = { ...c.quote, amount: BigInt(c.quote.amount) };
    const ds = kk(cat(DT, kk(utf(d.name)), kk(utf(d.version)), u(d.chainId), cat(new Uint8Array(12), hx(d.verifyingContract))));
    const sh = kk(cat(QT, hx(c.quote.escrowId), cat(new Uint8Array(12), hx(c.quote.payer)), cat(new Uint8Array(12), hx(c.quote.payee)), u(c.quote.amount), u(c.quote.expiresAt), hx(c.quote.providerRef), u(c.quote.providerVersion), hx(c.quote.deploymentId)));
    const dg = kk(cat([0x19, 0x01], ds, sh));
    eq(`${c.id} domainSeparator(manual)`, xh(ds), c.domainSeparator); eq(`${c.id} structHash(manual)`, xh(sh), c.structHash); eq(`${c.id} digest(manual)`, xh(dg), c.digest);
    eq(`${c.id} domainSeparator(ethers)`, TypedDataEncoder.hashDomain(d), c.domainSeparator);
    eq(`${c.id} structHash(ethers)`, TypedDataEncoder.hashStruct("Quote", types, v), c.structHash);
    eq(`${c.id} digest(ethers)`, TypedDataEncoder.hash(d, types, v), c.digest);
    // signature bytes: derive again
    const dr = c.signatureDerivation; let sig;
    if (dr === "sign(digest, quoteSigner)") { sig = signWith(pk.quoteSigner.privateKey, c.digest); base.sig = sig; base.digest = c.digest; }
    else if (dr === "sign(digest, other)") sig = signWith(pk.other.privateKey, c.digest);
    else if (dr === "same as Q-001") sig = base.sig;
    else if (dr.startsWith("high-s")) sig = highS(base.sig);
    else if (dr.startsWith("Q-001 with v set to")) sig = cat(base.sig.slice(0, 64), [Number(dr.split(" ").pop())]);
    else if (dr.startsWith("EIP-2098")) sig = compact(base.sig);
    else if (dr === "Q-001 without v") sig = base.sig.slice(0, 64);
    else if (dr === "Q-001 plus a zero byte") sig = cat(base.sig, [0]);
    else { eq(`${c.id} derivation known`, dr, "known"); continue; }
    eq(`${c.id} signature bytes`, xh(sig), c.signature);
    const form = formOk(sig);
    const rec = sig.length === 65 && (sig[64] === 27 || sig[64] === 28) ? nobleRecover(hx(c.digest), sig) : null;
    eq(`${c.id} recovered`, rec, c.recoveredAddress);
    if (form === null) eq(`${c.id} recovered(ethers)`, recoverAddress(c.digest, xh(sig)), c.recoveredAddress);
    const ok = form === null && rec === pk.quoteSigner.address;
    eq(`${c.id} expect`, ok ? "accept" : `reject:${form || "RECOVERED_NOT_QUOTE_SIGNER"}`, c.expect.signatureLayer === "accept" ? "accept" : `reject:${c.expect.reason}`);
    eq(`${c.id} proposedError`, ok ? null : "InvalidQuoteSignature", c.expect.proposedError);
  }
  const ttl = (x) => x.maxQuoteTtl;
  for (const s of q.stateful) {
    const t = s.blockTimestamp, e = s.expiresAt, L = ttl(s);
    const fund = !(t < e) ? ["reject", "QuoteExpired"] : !(e - t <= L) ? ["reject", "QuoteTtlTooLong"] : ["accept", null];
    const bind = t < e ? ["accept", null] : ["reject", "QuoteExpired"];
    const rec = t >= e ? ["accept", null] : ["reject", "NotYetExpired"];
    eq(`${s.id} fund`, JSON.stringify(fund), JSON.stringify([s.fund.result, s.fund.proposedError]));
    eq(`${s.id} bind`, JSON.stringify(bind), JSON.stringify([s.bind.result, s.bind.proposedError]));
    eq(`${s.id} reclaim`, JSON.stringify(rec), JSON.stringify([s.reclaimExpired.result, s.reclaimExpired.proposedError]));
  }
  // the base signature also verifies through ethers typed-data recovery
  eq("Q-001 ethers verifyTypedData", (await import("ethers")).verifyTypedData(q.cases[0].domain, types, { ...q.cases[0].quote, amount: BigInt(q.cases[0].quote.amount) }, q.cases[0].signature), pk.quoteSigner.address);
  if (mode === "write") { q.meta.checkedWith = CHECKED; save("quote.json", q); }
  else eq("quote checkedWith", JSON.stringify(q.meta.checkedWith), JSON.stringify(CHECKED));
}

// ------------------------------------------------------------------ siwe
{
  const s = load("siwe.json"), pk = s.meta.testKeys, byId = {};
  const text = (f) => `${f.domain} wants you to sign in with your Ethereum account:\n${f.address}\n\n${f.statement}\n\nURI: ${f.uri}\nVersion: 1\nChain ID: ${f.chainId}\nNonce: ${f.nonce}\nIssued At: ${f.issuedAt}\nExpiration Time: ${f.expirationTime}\nRequest ID: ${f.requestId}`;
  const e191 = (t) => { const b = utf(t); return kk(cat(utf("\x19Ethereum Signed Message:\n" + b.length), b)); };
  for (const c of s.cases) {
    const f = c.storedChallenge.fields;
    eq(`${c.id} stored text`, text(f), c.storedChallenge.text);
    eq(`${c.id} address is EIP-55`, getAddress(f.address), f.address);
    eq(`${c.id} nonce >= 128 bit`, /^[0-9a-zA-Z]{32,}$/.test(f.nonce), true);
    const dg = e191(c.submittedText);
    eq(`${c.id} digest(manual)`, xh(dg), c.digest); eq(`${c.id} digest(ethers)`, hashMessage(c.submittedText), c.digest);
    eq(`${c.id} signedDigest(manual)`, xh(e191(c.signedText)), c.signedDigest); eq(`${c.id} signedDigest(ethers)`, hashMessage(c.signedText), c.signedDigest);
    const dr = c.signatureDerivation; let sig;
    if (dr.startsWith("sign(")) sig = signWith(dr.includes(", other)") ? pk.other.privateKey : pk.wallet.privateKey, c.signedDigest);
    else if (dr === "REBIND signature of S-002") sig = byId["S-002"];
    else if (dr === "same as S-001") sig = byId["S-001"];
    else if (dr.startsWith("high-s")) sig = highS(byId["S-001"]);
    else if (dr === "S-001 with v = 0") sig = cat(byId["S-001"].slice(0, 64), [0]);
    else if (dr.startsWith("compact")) sig = compact(byId["S-001"]);
    else { eq(`${c.id} derivation known`, dr, "known"); continue; }
    byId[c.id] = sig;
    eq(`${c.id} signature bytes`, xh(sig), c.signature);
    const form = formOk(sig), rec = sig.length === 65 && (sig[64] === 27 || sig[64] === 28) ? nobleRecover(dg, sig) : null;
    eq(`${c.id} recovered`, rec, c.recoveredAddress);
    const reason = c.submittedText !== c.storedChallenge.text ? "MESSAGE_MISMATCH" : form ? form : rec !== f.address ? "SIGNER_MISMATCH" : null;
    eq(`${c.id} expect`, reason ? `reject:${reason}` : "accept", c.expect.stateless === "accept" ? "accept" : `reject:${c.expect.reason}`);
  }
  eq("S-001 ethers verifyMessage", (await import("ethers")).verifyMessage(s.cases[0].signedText, s.cases[0].signature), pk.wallet.address);
  for (const t of s.stateful) {
    if (t.sequence) { eq(`${t.id} sequence`, JSON.stringify(t.sequence.map((x) => x.result)), JSON.stringify(["accept", "reject"])); continue; }
    if (t.currentBindingVersion !== undefined) { eq(`${t.id} binding version`, t.expectedBindingVersion === t.currentBindingVersion ? "accept" : "reject", t.result); continue; }
    eq(`${t.id} expiry`, t.now < t.expirationTimeUnix ? "accept" : "reject", t.result);
    eq(`${t.id} expiry unix`, Date.parse("2030-01-01T00:05:00.000Z") / 1000, t.expirationTimeUnix);
  }
  if (mode === "write") { s.meta.checkedWith = CHECKED; save("siwe.json", s); }
  else eq("siwe checkedWith", JSON.stringify(s.meta.checkedWith), JSON.stringify(CHECKED));
}

// ------------------------------------------------------------------ anchor
{
  const a = load("anchor.json"), seed = hx(a.meta.ed25519.seedHex);
  eq("ed25519 public key", xh(ed25519.getPublicKey(seed)), a.meta.ed25519.publicKeyHex);
  const canon = (o) => "{" + Object.keys(o).sort().map((k) => JSON.stringify(k) + ":" + JSON.stringify(o[k])).join(",") + "}";
  const PREFIX = utf("GPU-MARKETPLACE:SIGNED-RESULT:V1\n"), coder = AbiCoder.defaultAbiCoder();
  const baseCase = a.cases[0]; const baseM = cat(PREFIX, utf(canon(baseCase.payload))); const baseSig = ed25519.sign(baseM, seed);
  for (const c of a.cases) {
    const x = c.context, jcs = canon(c.payload);
    eq(`${c.id} JCS`, jcs, c.payloadJcs);
    const jb = utf(jcs), v = c.variant;
    const m = v === "noLFInM" ? cat(PREFIX.slice(0, -1), jb) : cat(PREFIX, jb);
    eq(`${c.id} M`, xh(m), c.mHex);
    const adr = c.signatureSource === "adr004" ? a.meta.adr004Sample : null;
    const pub = adr ? adr.publicKeyHex : a.meta.ed25519.publicKeyHex;
    let sig = adr ? Uint8Array.from(Buffer.from(adr.signatureBase64url, "base64url")) : ed25519.sign(cat(PREFIX, jb), seed);
    if (adr) {
      const env = JSON.parse(c.envelope);
      eq(`${c.id} envelope payload`, canon(env.payload), c.payloadJcs);
      eq(`${c.id} envelope signature`, env.signature, adr.signatureBase64url);
      eq(`${c.id} sha256(M) as in ADR-004`, xh(sha256(m)), adr.signedBytesSha256);
    }
    if (c.changed === "payload.result_digest") sig = baseSig;
    if (c.changed === "signature64") sig = Uint8Array.from([...baseSig.slice(0, 63), baseSig[63] ^ 1]);
    eq(`${c.id} signature64`, xh(sig), c.signature64);
    eq(`${c.id} ed25519 verifies`, ed25519.verify(sig, cat(PREFIX, jb), hx(pub)), !(c.changed === "payload.result_digest" || c.changed === "signature64"));
    const sigField = v === "b64urlSignature" ? utf(Buffer.from(sig).toString("base64url")) : sig;
    const evIn = cat(utf("FOXISM:EVIDENCE:V1"), v === "noLFInEvidence" ? [] : [0x0a], v === "noLengthPrefix" ? [] : u(m.length, 4), m, sigField);
    let ev = sha256(evIn); if (x.evidenceDigestOverride) ev = hx(x.evidenceDigestOverride);
    const dh = v === "sha3Domain" ? sha3_256 : keccak_256, ch = v === "sha3Commitment" ? sha3_256 : keccak_256;
    const dom = dh(utf(x.commitmentDomainString));
    eq(`${c.id} commitmentDomain`, xh(dom), c.commitmentDomain);
    eq(`${c.id} evidenceDigest`, xh(ev), c.evidenceDigest);
    const enc = v === "encodePacked"
      ? solidityPacked(["bytes32", "uint16", "uint256", "address", "bytes32", "bytes32", "bytes32", "bytes32"], [xh(dom), x.schemeVersion, x.chainId, x.anchorContract, x.deploymentId, x.anchorId, x.salt, xh(ev)])
      : coder.encode(["bytes32", "uint16", "uint256", "address", "bytes32", "bytes32", "bytes32", "bytes32"], [xh(dom), x.schemeVersion, x.chainId, x.anchorContract, x.deploymentId, x.anchorId, x.salt, xh(ev)]);
    eq(`${c.id} commitment`, xh(ch(hx(enc))), c.commitment);
    eq(`${c.id} differsFromValid`, c.commitment !== baseCase.commitment, c.differsFromValid);
  }
  const byId = Object.fromEntries(a.cases.map((c) => [c.id, c]));
  eq("A-020 same commitment as A-019", byId["A-020"].commitment, byId["A-019"].commitment);
  eq("A-001 commitmentDomain constant", baseCase.commitmentDomain, "0x0a9baef3d3f005b25319ac120ed9de248c53a3ce907699ae8b113e4042efe563");
  if (mode === "write") { a.meta.checkedWith = CHECKED; save("anchor.json", a); }
  else eq("anchor checkedWith", JSON.stringify(a.meta.checkedWith), JSON.stringify(CHECKED));
}
// ------------------------------------------------------------------ action digest
{
  const a = load("action_digest.json"), coder = AbiCoder.defaultAbiCoder();
  const abi = JSON.parse(readFileSync(`${dir}/../abi/signatures.json`, "utf8"));
  const domain = kk(utf(a.meta.actionDomainString));
  eq("actionDomain", xh(domain), a.meta.actionDomain);
  const byId = {};
  for (const c of [...a.cases, ...a.negativeCases]) {
    byId[c.id] = c;
    const sel = xh(kk(utf(c.function)).slice(0, 4));
    eq(`${c.id} functionSelector(noble)`, sel, c.functionSelector);
    const entry = abi.contracts[c.contract].functions.find((f) => f.signature === c.function);
    eq(`${c.id} functionSelector(ABI artifact)`, entry?.selector, c.functionSelector);
    // arguments of the digest = the function inputs without the action ID, in order
    eq(`${c.id} arguments follow the ABI`, c.arguments.map((x) => `${x.type} ${x.name}`).join(","),
      (entry?.inputs ?? []).filter((i) => !i.endsWith(` ${c.actionIdParameter}`)).join(","));
    if (c.changed !== "selector") eq(`${c.id} selector in preimage`, c.selector, c.functionSelector);
    const enc = coder.encode(["bytes32", "bytes32", "address", "bytes4", ...c.arguments.map((x) => x.type)],
      [xh(domain), c.deploymentId, c.target, c.selector, ...c.arguments.map((x) => x.value)]);
    eq(`${c.id} preimage(ethers abi.encode)`, enc, c.preimage);
    eq(`${c.id} actionDigest(noble)`, xh(kk(hx(enc))), c.actionDigest);
    if (c.baseCase) {
      const b = byId[c.baseCase];
      const parts = (x) => [x.function, x.deploymentId, x.target, x.selector, ...x.arguments.map((y) => String(y.value))];
      eq(`${c.id} changes one input`, parts(c).filter((v, i) => v !== parts(b)[i]).length, 1);
      eq(`${c.id} differsFromBase`, c.actionDigest !== b.actionDigest, c.differsFromBase);
      eq(`${c.id} must differ`, c.differsFromBase, true);
    }
  }
  // a positive mintClaim must be mintable: its expiry lies inside epoch claimEpoch, after the first second of it
  const mints = a.cases.filter((c) => c.function.startsWith("mintClaim("));
  eq("positive mintClaim cases exist", mints.length > 0, true);
  for (const c of mints) {
    const arg = (n) => BigInt(c.arguments.find((x) => x.name === n).value);
    const start = arg("claimEpoch") * 86400n, expiresAt = arg("expiresAt");
    eq(`${c.id} expiresAt inside epoch claimEpoch`, expiresAt > start && expiresAt < start + 86400n, true);
  }
  eq("one positive case per function", new Set(a.cases.map((c) => c.function)).size, 8);
  eq("positive digests distinct", new Set(a.cases.map((c) => c.actionDigest)).size, a.cases.length);
  if (mode === "write") { a.meta.checkedWith = CHECKED; save("action_digest.json", a); }
  else eq("action_digest checkedWith", JSON.stringify(a.meta.checkedWith), JSON.stringify(CHECKED));
}
console.log(`checks=${total} mismatches=${bad}`, JSON.stringify(CHECKED));
process.exit(bad ? 1 : 0);
