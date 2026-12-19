// Positive control and negative gate checks for run_slither.mjs. No Solidity scanner is needed: synthetic reports
// and a fake scanner stand in for it. Run: node --test tools/static-analysis/run_slither.test.mjs
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { evaluate, GateError, readResults } from "./run_slither.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const WRAPPER = join(HERE, "run_slither.mjs");
const CONFIG = join(HERE, "slither.config.json");

const finding = (id, check, impact, file, extra = {}) => ({
  id,
  check,
  impact,
  confidence: "Medium",
  description: `${check} in ${file}`,
  elements: [{ type: "function", name: "f", source_mapping: { filename_relative: file, lines: [10, 11] } }],
  ...extra,
});
const report = (...detectors) => ({ success: true, error: null, results: { detectors } });

test("positive control: a First-party High finding fails the gate", () => {
  const verdict = evaluate(report(finding("a1", "reentrancy-eth", "High", "src/JobEscrow.sol")));
  assert.equal(verdict.passed, false);
  assert.equal(verdict.counts.first_party.High, 1);
});

test("a Medium finding fails the gate whatever its confidence, vendor included", () => {
  const low = { ...finding("b1", "unused-return", "Medium", "src/ResultAnchor.sol"), confidence: "Low" };
  assert.equal(evaluate(report(low)).passed, false);
  const vendor = finding("b2", "divide-before-multiply", "Medium", "node_modules/@openzeppelin/contracts/x.sol");
  const verdict = evaluate(report(vendor));
  assert.equal(verdict.passed, false);
  assert.equal(verdict.counts.vendor.Medium, 1);
});

test("Low, Informational and Optimization findings alone do not fail but are counted", () => {
  const verdict = evaluate(
    report(
      finding("c1", "timestamp", "Low", "src/JobEscrow.sol"),
      finding("c2", "assembly", "Informational", "node_modules/@openzeppelin/contracts/y.sol"),
      finding("c3", "cache-array-length", "Optimization", "src/GPURegistry.sol"),
    ),
  );
  assert.equal(verdict.passed, true);
  assert.deepEqual([verdict.counts.all.Low, verdict.counts.all.Informational, verdict.counts.all.Optimization], [1, 1, 1]);
});

test("a disposition without approver and approval reference does not resolve a High finding", () => {
  const high = finding("d1", "incorrect-exp", "High", "node_modules/@openzeppelin/contracts/Math.sol");
  const partial = [{ id: "d1", check: "incorrect-exp", rationale: "bitwise xor is intended" }];
  assert.equal(evaluate(report(high), { dispositions: partial }).passed, false);
  const wrongId = [{ id: "zz", check: "incorrect-exp", rationale: "r", approved_by: "x", approval_ref: "y" }];
  assert.equal(evaluate(report(high), { dispositions: wrongId }).passed, false);
  const full = [{ id: "d1", check: "incorrect-exp", rationale: "r", approved_by: "x", approval_ref: "y" }];
  assert.equal(evaluate(report(high), { dispositions: full }).passed, true);
});

test("malformed reports are errors, never a pass", () => {
  assert.throws(() => readResults(null), GateError);
  assert.throws(() => readResults({ success: false, error: "boom", results: {} }), GateError);
  assert.throws(() => readResults({ success: true, error: null, results: {} }), GateError);
  assert.throws(() => readResults(report({ id: "e1", check: "x", impact: "Critical" })), GateError);
  assert.throws(() => readResults(report({ check: "x", impact: "High", confidence: "High" })), GateError);
});

/** A throwaway project plus a fake scanner (a node script) so the wrapper runs end to end. */
function fixture({ scanner, buildInfoSources = ["src/A.sol"], solc = "0.8.34" }) {
  const root = mkdtempSync(join(tmpdir(), "cacc-wrapper-test-"));
  mkdirSync(join(root, "src"));
  writeFileSync(join(root, "src", "A.sol"), "// stub\n");
  writeFileSync(join(root, "foundry.toml"), 'solc = "0.8.34"\n');
  mkdirSync(join(root, "out", "build-info"), { recursive: true });
  const sources = Object.fromEntries(buildInfoSources.map((s) => [s, {}]));
  writeFileSync(
    join(root, "out", "build-info", "x.json"),
    JSON.stringify({ solcVersion: solc, input: { sources } }),
  );
  writeFileSync(join(root, "dispositions.json"), '{"dispositions":[]}');
  const bin = join(root, "fake-slither.mjs");
  writeFileSync(bin, scanner);
  return { root, bin };
}

const fakeScanner = ({ detectors = [], summary = "analyzed (1 contracts with 2 detectors), 0 result(s) found", exit = 0, write = true, body }) => `
import { writeFileSync } from "node:fs";
const args = process.argv.slice(2);
if (args[0] === "--version") { console.log("0.11.6"); process.exit(0); }
if (args[0] === "--list-detectors-json") { console.log(JSON.stringify([{check:"a",impact:"High",confidence:"High"},{check:"b",impact:"Low",confidence:"High"}])); process.exit(0); }
const out = args[args.indexOf("--json") + 1];
${write ? `writeFileSync(out, ${body ?? `JSON.stringify({success:true,error:null,results:{detectors:${JSON.stringify(detectors)}}})`});` : ""}
console.error(${JSON.stringify(summary)});
process.exit(${exit});
`;

function wrapper(options) {
  const { root, bin } = fixture(options);
  try {
    const result = spawnSync(
      process.execPath,
      [WRAPPER, "--root", root, "--slither", bin, "--config", CONFIG, "--dispositions", join(root, "dispositions.json")],
      { encoding: "utf8" },
    );
    return { status: result.status, out: result.stdout + result.stderr };
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

test("end to end: a clean scan passes with status 0", () => {
  const result = wrapper({ scanner: fakeScanner({ detectors: [finding("f1", "timestamp", "Low", "src/A.sol")] }) });
  assert.equal(result.status, 0, result.out);
  assert.match(result.out, /RESULT: PASS/);
});

test("end to end: a High finding exits 1", () => {
  const result = wrapper({ scanner: fakeScanner({ detectors: [finding("f2", "reentrancy-eth", "High", "src/A.sol")] }) });
  assert.equal(result.status, 1, result.out);
  assert.match(result.out, /UNRESOLVED High/);
});

test("end to end: a compilation error exits nonzero", () => {
  const result = wrapper({ scanner: fakeScanner({ exit: 1, write: false, summary: "Error: Compiler run failed" }) });
  assert.equal(result.status, 2, result.out);
});

test("end to end: exit 0 without a report is an error", () => {
  const result = wrapper({ scanner: fakeScanner({ write: false }) });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /no JSON report/);
});

test("end to end: a malformed report is an error", () => {
  const result = wrapper({ scanner: fakeScanner({ body: JSON.stringify("{not json") }) });
  assert.equal(result.status, 2, result.out);
});

test("end to end: a skipped detector is an error", () => {
  const result = wrapper({ scanner: fakeScanner({ summary: "analyzed (1 contracts with 1 detectors), 0 result(s) found" }) });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /detector skip/);
});

test("end to end: a source file missing from the compilation is an error", () => {
  const result = wrapper({ scanner: fakeScanner({}), buildInfoSources: ["node_modules/x.sol"] });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /incomplete scope/);
});

test("end to end: a different solc version is an error", () => {
  const result = wrapper({ scanner: fakeScanner({}), solc: "0.8.30" });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /pinned 0\.8\.34/);
});
