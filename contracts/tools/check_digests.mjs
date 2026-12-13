// Independent checker of the action digest vectors (C-ABI SIGNING.md section 8). It recomputes every positive and
// negative case of action_digest.json from the raw fields: domain string, deploymentId, target, selector and typed
// arguments. It shares no code with the contracts or the Solidity tests: keccak-256 comes from @noble/hashes and the
// ABI encoding of the static types is written here. It also recomputes test/fixtures/mutations.json.
// Run: node tools/check_digests.mjs [action_digest.json [mutations.json]]
import { readFileSync } from "node:fs";
import { keccak_256 } from "@noble/hashes/sha3.js";

const root = new URL("../", import.meta.url);
const load = (argument, path) => JSON.parse(readFileSync(argument ?? new URL(path, root), "utf8"));
const vectors = load(process.argv[2], "test/fixtures/c-abi/action_digest.json");
const mutations = load(process.argv[3], "test/fixtures/mutations.json");

const keccak = (bytes) => "0x" + Buffer.from(keccak_256(bytes)).toString("hex");
const DOMAIN = keccak(Buffer.from("FOXISM:ACTION:V1", "utf8"));
const selectorOf = (signature) => keccak(Buffer.from(signature, "utf8")).slice(0, 10);

/** One 32-byte word of `abi.encode` for a static type, as hex without prefix. Refuses a value that does not fit. */
function word(type, value) {
  const hex = (bytes) => {
    if (typeof value !== "string" || !new RegExp(`^0x[0-9a-fA-F]{${2 * bytes}}$`).test(value)) {
      throw new Error(`not a ${type}: ${value}`);
    }
    return value.slice(2).toLowerCase();
  };
  if (type === "bytes32") return hex(32);
  if (type === "bytes4") return hex(4).padEnd(64, "0");
  if (type === "address") return hex(20).padStart(64, "0");
  const bits = /^uint(8|16|64)$/.exec(type)?.[1];
  if (!bits) throw new Error(`unsupported type: ${type}`);
  if (typeof value === "number" && !Number.isSafeInteger(value)) throw new Error(`unsafe number: ${value}`);
  const number = BigInt(value);
  if (number < 0n || number >> BigInt(bits) !== 0n) throw new Error(`not a ${type}: ${value}`);
  return number.toString(16).padStart(64, "0");
}

function compute(input) {
  const preimage = "0x" + [
    word("bytes32", DOMAIN),
    word("bytes32", input.deploymentId),
    word("address", input.target),
    word("bytes4", input.selector),
    ...input.arguments.map((a) => word(a.type, a.value)),
  ].join("");
  return { preimage, digest: keccak(Buffer.from(preimage.slice(2), "hex")) };
}

/** The inputs of a case, one entry per field that a negative case may change. */
const inputs = (c) => ({
  deploymentId: c.deploymentId.toLowerCase(),
  target: c.target.toLowerCase(),
  selector: c.selector.toLowerCase(),
  ...Object.fromEntries(c.arguments.map((a) => [`argument ${a.name}`, `${a.type} ${String(a.value).toLowerCase()}`])),
});
const changedInputs = (a, b) => {
  const [x, y] = [inputs(a), inputs(b)];
  return Object.keys({ ...x, ...y }).filter((k) => x[k] !== y[k]);
};

const mismatches = [];
const expect = (id, what, actual, wanted) => {
  if (actual !== wanted) mismatches.push(`${id} ${what}: computed ${actual}, fixture ${wanted}`);
};

expect("meta", "actionDomain", DOMAIN, vectors.meta.actionDomain);
expect("meta", "positive count", vectors.cases.length, vectors.meta.caseCount.positive);
expect("meta", "negative count", vectors.negativeCases.length, vectors.meta.caseCount.negative);

const positives = new Map(vectors.cases.map((c) => [c.id, c]));
const all = [...vectors.cases, ...vectors.negativeCases];
expect("meta", "distinct ids", new Set(all.map((c) => c.id)).size, all.length);

for (const c of all) {
  const canonical = selectorOf(c.function);
  expect(c.id, "functionSelector", canonical, c.functionSelector);
  // A "selector" negative case carries a selector that is not the one of its function; it is used as recorded.
  if (c.changed === "selector") expect(c.id, "selector differs from the function's", c.selector !== canonical, true);
  else expect(c.id, "selector", canonical, c.selector);

  // The arguments are the parameters of the signature without the action ID, which is `claimId` (first) or the last.
  const types = c.function.slice(c.function.indexOf("(") + 1, -1).split(",");
  const hashed = c.actionIdParameter === "claimId" ? types.slice(1) : types.slice(0, -1);
  expect(c.id, "argument types", c.arguments.map((a) => a.type).join(), hashed.join());

  const { preimage, digest } = compute(c);
  expect(c.id, "preimage", preimage, c.preimage);
  expect(c.id, "actionDigest", digest, c.actionDigest);
}

for (const c of vectors.negativeCases) {
  const base = positives.get(c.baseCase);
  if (!base) {
    mismatches.push(`${c.id} baseCase ${c.baseCase} does not exist`);
    continue;
  }
  expect(c.id, "inputs changed from the base", changedInputs(base, c).join(), c.changed);
  expect(c.id, "digest differs from the base", compute(c).digest !== compute(base).digest, true);
}

// Mutations that C-ABI has no callable vector for. `controlActionDigest` is the digest of the same call with only the
// `changed` argument set back to its base value, so the digest depends on that argument and not only on the others.
for (const m of mutations.cases) {
  const base = positives.get(m.baseCase);
  if (!base) {
    mismatches.push(`${m.id} baseCase ${m.baseCase} does not exist`);
    continue;
  }
  const control = {
    ...m,
    arguments: m.arguments.map((a, i) => (`argument ${a.name}` === m.changed ? base.arguments[i] : a)),
  };
  expect(m.id, "selector", selectorOf(base.function), m.selector);
  expect(m.id, "control differs in the changed argument only", changedInputs(control, m).join(), m.changed);
  expect(m.id, "actionDigest", compute(m).digest, m.actionDigest);
  expect(m.id, "controlActionDigest", compute(control).digest, m.controlActionDigest);
  expect(m.id, "digest differs from the base", compute(m).digest !== compute(base).digest, true);
  expect(m.id, "digest differs from the control", compute(m).digest !== compute(control).digest, true);
}

for (const line of mismatches) console.log(`FAIL ${line}`);
console.log(
  `${mismatches.length ? "FAIL" : "ok"} action digests: ${vectors.cases.length} positive, ` +
    `${vectors.negativeCases.length} negative, ${mutations.cases.length} mutation, ${mismatches.length} mismatches`,
);
process.exit(mismatches.length || !mutations.cases.length ? 1 : 0);
