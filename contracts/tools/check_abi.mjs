// Checks the compiled ABI of each implemented contract against the C-ABI artifact (R198-06):
// functions, events and errors only; constructor checked separately; receive, fallback and anything else refused.
// Node built-ins only. Run after `forge build`.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

const NAMES = ["ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor"];
const root = new URL("../", import.meta.url);
const read = (path) => readFileSync(new URL(path, root), "utf8");
const fixture = (file) => read(`test/fixtures/c-abi/${file}`);
const signatures = JSON.parse(fixture("signatures.json"));
const pin = JSON.parse(fixture("pin.json"));

// canonical form: no `internalType`, object keys sorted, no whitespace, entries ordered by type and signature
const canon = (v) => Array.isArray(v) ? `[${v.map(canon).join(",")}]`
  : v && typeof v === "object"
    ? `{${Object.keys(v).sort().filter((k) => k !== "internalType").map((k) => `${JSON.stringify(k)}:${canon(v[k])}`).join(",")}}`
    : JSON.stringify(v);
const typeOf = (p) => p.type.startsWith("tuple") ? `(${p.components.map(typeOf).join(",")})${p.type.slice(5)}` : p.type;

function callableAbiText(abi) {
  const forbidden = abi.filter((e) => !["function", "event", "error", "constructor"].includes(e.type));
  if (forbidden.length) throw new Error(`E_ABI_ENTRY: ${forbidden.map((e) => e.type).join(", ")}`);
  const key = (e) => `${e.type} ${e.name}(${e.inputs.map(typeOf).join(",")})`;
  const entries = abi.filter((e) => e.type !== "constructor")
    .sort((a, b) => (key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0));
  return canon(entries);
}

let failed = 0;
for (const name of NAMES) {
  const artifact = JSON.parse(read(`out/${name}.sol/${name}.json`));
  const expected = signatures.contracts[name];
  const text = callableAbiText(artifact.abi);
  const hash = "0x" + createHash("sha256").update(text).digest("hex");
  const constructor = (artifact.abi.find((e) => e.type === "constructor")?.inputs ?? [])
    .map((p) => `${typeOf(p)} ${p.name}`);
  const { compiler, settings } = artifact.metadata;
  const checks = {
    abiSha256: hash === expected.abiSha256,
    abiBytes: text === fixture(`${name}.abi.json`),
    constructor: JSON.stringify(constructor) === JSON.stringify(expected.constructor),
    compiler: compiler.version.startsWith(pin.compiler.longVersion),
    settings: settings.evmVersion === pin.compiler.settings.evmVersion
      && settings.optimizer.enabled === pin.compiler.settings.optimizer.enabled
      && settings.optimizer.runs === pin.compiler.settings.optimizer.runs
      && Boolean(settings.viaIR) === pin.compiler.settings.viaIR
      && settings.metadata.bytecodeHash === pin.compiler.settings.metadata.bytecodeHash,
  };
  const bad = Object.keys(checks).filter((k) => !checks[k]);
  failed += bad.length;
  console.log(`${bad.length ? "FAIL" : "ok"} ${name} abiSha256=${hash} expected=${expected.abiSha256} failed=[${bad}]`);
}

const lock = JSON.parse(read("package-lock.json")).packages["node_modules/@openzeppelin/contracts"];
const installed = JSON.parse(read("node_modules/@openzeppelin/contracts/package.json")).version;
const library = lock.version === pin.openzeppelin.version && lock.integrity === pin.openzeppelin.npmIntegrity
  && installed === pin.openzeppelin.version;
if (!library) failed++;
console.log(`${library ? "ok" : "FAIL"} openzeppelin ${installed}`);
process.exit(failed ? 1 : 0);
