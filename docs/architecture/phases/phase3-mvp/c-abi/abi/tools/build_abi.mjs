// Documentation tool: compiles ../declarations/*.sol with the pinned solc and OpenZeppelin and writes the ABI artifact.
// Not part of the application and not run by CI. It builds no bytecode and deploys nothing. Usage: ../README.md.
//   node build_abi.mjs <abi dir> write     writes <Contract>.abi.json and signatures.json
//   node build_abi.mjs <abi dir> check     compiles again and compares byte for byte (default)
import { readFileSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { createRequire } from "node:module";
import { Interface } from "ethers";
import { keccak_256 } from "@noble/hashes/sha3.js";

const require = createRequire(import.meta.url);
const solc = require("solc");
const [dir, mode = "check"] = process.argv.slice(2);
const NAMES = ["ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor"];
const lf = (s) => s.replace(/\r\n/g, "\n");
const read = (p) => lf(readFileSync(`${dir}/${p}`, "utf8"));
const pin = JSON.parse(read("pin.json"));

const solcVersion = solc.version().replace(/\.Emscripten.*$/, "");
const ozVersion = require("@openzeppelin/contracts/package.json").version;
if (solcVersion !== pin.compiler.longVersion) throw new Error(`solc ${solcVersion}, pin says ${pin.compiler.longVersion}`);
if (ozVersion !== pin.openzeppelin.version) throw new Error(`openzeppelin ${ozVersion}, pin says ${pin.openzeppelin.version}`);

const sources = Object.fromEntries(NAMES.map((n) => [`${n}.sol`, { content: read(`declarations/${n}.sol`) }]));
const input = { language: "Solidity", sources, settings: { ...pin.compiler.settings, outputSelection: { "*": { "": ["ast"], "*": ["abi"] } } } };
const findImport = (path) => {
  try { return { contents: readFileSync(require.resolve(path), "utf8") }; } catch { return { error: `not found: ${path}` }; }
};
const out = JSON.parse(solc.compile(JSON.stringify(input), { import: findImport }));
const fatal = (out.errors ?? []).filter((e) => e.severity === "error");
if (fatal.length) throw new Error(fatal.map((e) => e.formattedMessage).join("\n"));

// every contract, interface and library definition, to find where each ABI item is declared
const defs = new Map();
for (const s of Object.values(out.sources)) for (const n of s.ast.nodes) if (n.nodeType === "ContractDefinition") defs.set(n.id, n);
const selectorOf = (n) => n.functionSelector ?? n.eventSelector ?? n.errorSelector;
function originOf(contract, selector) {
  for (const id of contract.linearizedBaseContracts) {
    const base = defs.get(id);
    if (base.nodes.some((n) => selectorOf(n) === selector)) return base.id === contract.id ? "declared" : base.name;
  }
  const lib = [...defs.values()].find((d) => d.contractKind === "library" && d.nodes.some((n) => selectorOf(n) === selector));
  if (!lib) throw new Error(`no declaration for ${selector}`);
  return `library ${lib.name}`;
}

// canonical form: no `internalType`, object keys sorted, no whitespace, entries ordered by type and signature
const canon = (v) => Array.isArray(v) ? `[${v.map(canon).join(",")}]`
  : v && typeof v === "object" ? `{${Object.keys(v).sort().filter((k) => k !== "internalType").map((k) => `${JSON.stringify(k)}:${canon(v[k])}`).join(",")}}`
  : JSON.stringify(v);
const hex = (b) => "0x" + Buffer.from(b).toString("hex");
const keccakHex = (s) => hex(keccak_256(new TextEncoder().encode(s)));
const shape = (p) => p.type.startsWith("tuple")
  ? `(${p.components.map(shape).join(", ")})${p.type.slice(5)}${p.name ? " " + p.name : ""}`
  : `${p.type}${p.indexed ? " indexed" : ""}${p.name ? " " + p.name : ""}`;
const byText = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

const files = {};
const contracts = {};
const roleIds = { DEFAULT_ADMIN_ROLE: "0x" + "00".repeat(32) };
let compared = 0;
for (const name of NAMES) {
  const abi = out.contracts[`${name}.sol`][name].abi;
  const node = [...defs.values()].find((d) => d.name === name);
  const iface = new Interface(abi);
  const items = abi.map((e) => {
    const signature = `${e.name}(${e.inputs.map(typeOf).join(",")})`;
    return { e, signature, key: `${e.type} ${signature}` };
  }).sort((a, b) => byText(a.key, b.key));
  const text = canon(items.map((i) => i.e));
  files[`${name}.abi.json`] = text;

  // solc leaves the constructor of an abstract contract out of the ABI, so its parameters come from the compiler AST
  const ctor = node.nodes.find((n) => n.kind === "constructor");
  const c = { abiFile: `${name}.abi.json`, abiSha256: "0x" + createHash("sha256").update(text).digest("hex"),
    constructor: ctor.parameters.parameters.map((p) => `${p.typeDescriptions.typeString} ${p.name}`), functions: [], events: [], errors: [] };
  for (const { e, signature } of items) {
    const full = keccakHex(signature);
    const selector = e.type === "event" ? full : full.slice(0, 10);
    const origin = originOf(node, selector.slice(2)); // also proves solc computed the same selector or topic
    // second implementation: ethers
    const other = e.type === "function" ? iface.getFunction(signature).selector
      : e.type === "event" ? iface.getEvent(signature).topicHash : iface.getError(signature)?.selector;
    if (other !== selector) throw new Error(`selector mismatch for ${signature}: ${other} != ${selector}`);
    compared++;
    if (e.type === "function") {
      c.functions.push({ signature, selector, stateMutability: e.stateMutability, inputs: e.inputs.map(shape), returns: e.outputs.map(shape), origin });
      if (origin === "declared" && e.name.endsWith("_ROLE")) roleIds[e.name] = keccakHex(e.name);
    } else if (e.type === "event") {
      c.events.push({ signature, topic0: selector, params: e.inputs.map(shape), anonymous: e.anonymous, origin });
    } else {
      c.errors.push({ signature, selector, params: e.inputs.map(shape), origin });
    }
  }
  contracts[name] = c;
}
function typeOf(p) {
  return p.type.startsWith("tuple") ? `(${p.components.map(typeOf).join(",")})${p.type.slice(5)}` : p.type;
}

files["signatures.json"] = JSON.stringify({
  status: "PROPOSED, not frozen",
  label: "Compiler output (solc) from hand-written declaration-only sources in declarations/. Not the ABI of any implementation.",
  compiler: { version: solcVersion, settings: pin.compiler.settings },
  openzeppelin: { version: ozVersion },
  abiSha256Rule: "SHA-256 of the bytes of <Contract>.abi.json, which is the canonical serialization described in README.md",
  roleIds,
  enums: { EscrowState: { NONE: 0, FUNDED: 1, BOUND: 2, PAID: 3, REFUNDED: 4 }, settleDecision: { PAY: 1, REFUND: 2 } },
  contracts,
}, null, 2) + "\n";

let different = 0;
for (const [file, text] of Object.entries(files)) {
  if (mode === "write") writeFileSync(`${dir}/${file}`, text);
  else if (read(file) !== text) { different++; console.log("DIFFERENT", file); }
}
for (const [n, c] of Object.entries(contracts)) console.log(n, `functions=${c.functions.length} events=${c.events.length} errors=${c.errors.length}`, c.abiSha256);
console.log(`solc=${solcVersion} openzeppelin=${ozVersion} selectorsAndTopicsCompared=${compared} ${mode === "write" ? "written" : `filesDifferent=${different}`}`);
process.exit(different ? 1 : 0);
