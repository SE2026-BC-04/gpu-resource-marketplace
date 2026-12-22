// Positive control and negative gate checks for run_slither.mjs. No Solidity scanner is needed: synthetic reports
// and a fake scanner stand in for it. Run: node --test tools/static-analysis/run_slither.test.mjs
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { evaluate, GateError, readResults, runGate } from "./run_slither.mjs";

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

const fakeScanner = ({ detectors = [], summary = "analyzed (1 contracts with 3 detectors), 0 result(s) found", exit = 0, write = true, body }) => `
import { writeFileSync } from "node:fs";
const args = process.argv.slice(2);
if (args[0] === "--version") { console.log("0.11.6"); process.exit(0); }
if (args[0] === "--list-detectors-json") { console.log(JSON.stringify([{check:"reentrancy-eth",impact:"High",confidence:"High"},{check:"timestamp",impact:"Low",confidence:"High"}])); process.exit(0); }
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

// ---------------------------------------------------------------------------------------------------------------
// C05C additions (reconciliation of DEC-P3-TV3-CACC-MANIFEST-02 section 3): more negative and control cases.
// Only added; the tests above are unchanged.
// ---------------------------------------------------------------------------------------------------------------
import { readFileSync } from "node:fs";

const LISTING = JSON.stringify([
  { check: "reentrancy-eth", impact: "High", confidence: "High" },
  { check: "timestamp", impact: "Low", confidence: "High" },
]);

/** Fake scanner with a configurable version, detector listing and exit codes. */
const fakeScannerV2 = ({
  version = "0.11.6",
  versionExit = 0,
  listing = LISTING,
  listExit = 0,
  detectors = [],
  summary = "analyzed (1 contracts with 3 detectors), 0 result(s) found",
  body,
}) => `
import { writeFileSync } from "node:fs";
const args = process.argv.slice(2);
if (args[0] === "--version") { console.log(${JSON.stringify(version)}); process.exit(${versionExit}); }
if (args[0] === "--list-detectors-json") { console.log(${JSON.stringify(listing)}); process.exit(${listExit}); }
const out = args[args.indexOf("--json") + 1];
writeFileSync(out, ${body ?? `JSON.stringify({success:true,error:null,results:{detectors:${JSON.stringify(detectors)}}})`});
console.error(${JSON.stringify(summary)});
process.exit(0);
`;

/** Run the wrapper over a throwaway project; `mutate(root)` may damage the project before the run. */
function wrapperWith({ scanner, mutate, dispositions = '{"dispositions":[]}', slitherOverride }) {
  const { root, bin } = fixture({ scanner });
  try {
    writeFileSync(join(root, "dispositions.json"), dispositions);
    if (mutate) mutate(root);
    const result = spawnSync(
      process.execPath,
      [
        WRAPPER,
        "--root",
        root,
        "--slither",
        slitherOverride ?? bin,
        "--config",
        CONFIG,
        "--dispositions",
        join(root, "dispositions.json"),
      ],
      { encoding: "utf8" },
    );
    return { status: result.status, out: result.stdout + result.stderr };
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

test("end to end: a scanner version other than the pin is an error", () => {
  const result = wrapperWith({ scanner: fakeScannerV2({ version: "0.11.5" }) });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /slither version "0\.11\.5", pinned 0\.11\.6/);
});

test("end to end: a failing --version call is an error", () => {
  const result = wrapperWith({ scanner: fakeScannerV2({ versionExit: 3 }) });
  assert.equal(result.status, 2, result.out);
});

test("end to end: an unrunnable scanner binary is an error, not a pass", () => {
  const result = wrapperWith({ scanner: fakeScannerV2({}), slitherOverride: join(HERE, "no-such-slither.exe") });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /cannot run|slither version/);
});

test("end to end: a failing detector listing is an error", () => {
  const result = wrapperWith({ scanner: fakeScannerV2({ listExit: 1 }) });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /cannot list detectors/);
});

test("end to end: an empty or non-JSON detector inventory is an error", () => {
  const empty = wrapperWith({ scanner: fakeScannerV2({ listing: "[]" }) });
  assert.equal(empty.status, 2, empty.out);
  assert.match(empty.out, /empty detector inventory/);
  const garbage = wrapperWith({ scanner: fakeScannerV2({ listing: "not json" }) });
  assert.equal(garbage.status, 2, garbage.out);
  assert.match(garbage.out, /detector inventory is not valid JSON/);
});

test("end to end: a scan with no 'analyzed (...)' summary line is an error", () => {
  const result = wrapperWith({ scanner: fakeScannerV2({ summary: "done" }) });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /no 'analyzed/);
});

test("control: one more detector ran than the listing shipped (Slither's unlisted example detector) is accepted", () => {
  // Slither 0.11.6 registers 102 detectors but hides the example `backdoor` from --list-detectors-json (101).
  // The wrapper requires ran >= shipped, so the extra detector is not a skip. The inverse is tested above.
  const result = wrapperWith({
    scanner: fakeScannerV2({ summary: "analyzed (1 contracts with 3 detectors), 0 result(s) found" }),
  });
  assert.equal(result.status, 0, result.out);
  assert.match(result.out, /detectors: 3 ran, 2 shipped/);
});

test("end to end: a scanner that reports success:false is an error", () => {
  const result = wrapperWith({
    scanner: fakeScannerV2({ body: JSON.stringify(JSON.stringify({ success: false, error: "boom", results: {} })) }),
  });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /scanner reported failure/);
});

test("end to end: a report carrying a scanner error is an error even when success is true", () => {
  const result = wrapperWith({
    scanner: fakeScannerV2({
      body: JSON.stringify(JSON.stringify({ success: true, error: "partial", results: { detectors: [] } })),
    }),
  });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /scanner reported an error/);
});

test("end to end: a project that was not compiled (no out/build-info) is an error", () => {
  const result = wrapperWith({
    scanner: fakeScannerV2({}),
    mutate: (root) => rmSync(join(root, "out"), { recursive: true, force: true }),
  });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /no out\/build-info/);
});

test("end to end: no first-party Solidity under src is an error", () => {
  const result = wrapperWith({
    scanner: fakeScannerV2({}),
    mutate: (root) => rmSync(join(root, "src", "A.sol"), { force: true }),
  });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /no first-party Solidity/);
});

test("end to end: a foundry.toml without a solc pin is an error", () => {
  const result = wrapperWith({
    scanner: fakeScannerV2({}),
    mutate: (root) => writeFileSync(join(root, "foundry.toml"), "[profile.default]\n"),
  });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /no solc pin/);
});

test("end to end: unreadable or malformed dispositions are an error", () => {
  const badJson = wrapperWith({ scanner: fakeScannerV2({}), dispositions: "{" });
  assert.equal(badJson.status, 2, badJson.out);
  assert.match(badJson.out, /dispositions is not valid JSON/);
  const notArray = wrapperWith({ scanner: fakeScannerV2({}), dispositions: '{"dispositions":{}}' });
  assert.equal(notArray.status, 2, notArray.out);
  assert.match(notArray.out, /not an array/);
});

test("end to end: an absolute local path in a finding is scrubbed, never written to the report", () => {
  // The fake root is under the OS temp dir; a description that names it must come out as <root>.
  const { root, bin } = fixture({ scanner: "" });
  try {
    const leaky = finding("l1", "timestamp", "Low", "src/A.sol", {
      description: `uses ${root} and ${root.replaceAll("\\", "/")}`,
    });
    writeFileSync(bin, fakeScannerV2({ detectors: [leaky] }));
    const reportPath = join(root, "out.json");
    const result = spawnSync(
      process.execPath,
      [
        WRAPPER,
        "--root",
        root,
        "--slither",
        bin,
        "--config",
        CONFIG,
        "--dispositions",
        join(root, "dispositions.json"),
        "--report",
        reportPath,
      ],
      { encoding: "utf8" },
    );
    assert.equal(result.status, 0, result.stdout + result.stderr);
    const written = readFileSync(reportPath, "utf8");
    assert.ok(!written.includes(root), "report still names the local root");
    assert.match(written, /<root>/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a finding outside src/ and node_modules/ is unclassified and a High one still fails", () => {
  const verdict = evaluate(report(finding("u1", "reentrancy-eth", "High", "lib/other/Thing.sol")));
  assert.equal(verdict.passed, false);
  assert.equal(verdict.counts.unclassified.High, 1);
  assert.equal(verdict.counts.first_party.High + verdict.counts.vendor.High, 0);
});

test("a finding touching both src/ and node_modules/ is first-party", () => {
  const mixed = finding("m1", "unused-return", "Medium", "src/JobEscrow.sol");
  mixed.elements.push({
    type: "node",
    name: "n",
    source_mapping: { filename_relative: "node_modules/@openzeppelin/contracts/x.sol", lines: [3] },
  });
  const verdict = evaluate(report(mixed));
  assert.equal(verdict.counts.first_party.Medium, 1);
  assert.equal(verdict.counts.vendor.Medium, 0);
});

test("dispositions: wrong detector, blank fields or a Low finding id never resolve a High/Medium finding", () => {
  const med = finding("n1", "divide-before-multiply", "Medium", "node_modules/@openzeppelin/contracts/Math.sol");
  const ok = { id: "n1", check: "divide-before-multiply", rationale: "r", approved_by: "a", approval_ref: "b" };
  assert.equal(evaluate(report(med), { dispositions: [{ ...ok, check: "incorrect-exp" }] }).passed, false);
  for (const key of ["rationale", "approved_by", "approval_ref"]) {
    assert.equal(evaluate(report(med), { dispositions: [{ ...ok, [key]: "   " }] }).passed, false, key);
    assert.equal(evaluate(report(med), { dispositions: [{ ...ok, [key]: undefined }] }).passed, false, key);
    assert.equal(evaluate(report(med), { dispositions: [{ ...ok, [key]: 7 }] }).passed, false, key);
  }
  assert.equal(evaluate(report(med), { dispositions: [ok] }).passed, true);
});

test("a disposition is per finding id: resolving one of two identical-rationale findings leaves the other blocking", () => {
  const a = finding("p1", "divide-before-multiply", "Medium", "node_modules/@openzeppelin/contracts/Math.sol");
  const b = finding("p2", "divide-before-multiply", "Medium", "node_modules/@openzeppelin/contracts/Math.sol");
  const only = [{ id: "p1", check: "divide-before-multiply", rationale: "r", approved_by: "a", approval_ref: "b" }];
  const verdict = evaluate(report(a, b), { dispositions: only });
  assert.equal(verdict.passed, false);
  assert.deepEqual(
    verdict.unresolved.map((f) => f.id),
    ["p2"],
  );
});

test("a resolved High/Medium finding stays in the sanitized report with its disposition", () => {
  const high = finding("q1", "incorrect-exp", "High", "node_modules/@openzeppelin/contracts/Math.sol");
  const verdict = evaluate(report(high), {
    dispositions: [{ id: "q1", check: "incorrect-exp", rationale: "r", approved_by: "a", approval_ref: "b" }],
  });
  assert.equal(verdict.findings.length, 1);
  assert.equal(verdict.findings[0].disposition.approval_ref, "b");
  assert.equal(verdict.counts.vendor.High, 1);
});

test("shipped config: all detectors, no exclusion, no path filter, no severity exclusion, no baseline", () => {
  const config = JSON.parse(readFileSync(CONFIG, "utf8"));
  assert.equal(config.detectors_to_run, "all");
  for (const key of ["detectors_to_exclude", "detectors_to_include", "filter_paths", "include_paths"]) {
    assert.equal(config[key], "", key);
  }
  for (const key of [
    "exclude_informational",
    "exclude_optimization",
    "exclude_low",
    "exclude_medium",
    "exclude_high",
    "exclude_dependencies",
    "fail_pedantic",
    "ignore_compile",
  ]) {
    assert.equal(config[key], false, key);
  }
  assert.equal(config.compile_force_framework, "foundry");
  assert.ok(!("triage_mode" in config) && !("baseline" in config), "no triage/baseline key");
});

// DEC-P3-CACC-DISPOSITION-03 D1 (TV1, PR 338 comment 7905572099): exactly eleven approved finding identities.
const APPROVED_IDS = [
  "96bc681857a2ede56839ee55549a044b700072252180e981b0ecf62cf079293f",
  "cb31e5c02549cc32f4545b03e02378382fdd3b60ba8def41bb31d0a2892de618",
  "321d1fef2c65c414ce9e32cb9ca06c928081468c8933fabce1bcc04e4c7b370d",
  "46101a439a6ca4b477925b21e196352ac107c065eb02d78b99627af63f68cecd",
  "6531447186da49c2c9cc56c9a15cd0be691dd1fb1816f73202712f99b6a61167",
  "684a24495ce698fd6c27846d3fda6a1e1ad15b20dce1039f86c14d55326366df",
  "7a163fd49492e563becb7693a0f13bfb295c6b635f15c5c7084bbda666027c60",
  "b635b99497ad5edd9e835a8fc9e828a18047ffdcb71b57ffda992cca0ae9fea8",
  "d92beaa20741db07d76a2539a33a5a8e9e783c16af88df8f03acb484a2ca30b7",
  "df415df764da49062ba6548e91cfb4dbda97c89506870402a02f7c6ccac9e9c2",
  "3e21bbc49957da86de9174ff7938f28694f051eb8f5f0769d249e7712176df74",
];
const shippedDispositions = () => JSON.parse(readFileSync(join(HERE, "dispositions.json"), "utf8"));

test("shipped dispositions: exactly the eleven approved full finding ids, each with a complete record", () => {
  const shipped = shippedDispositions();
  assert.equal(shipped.ruleset, "CACC-SLITHER-V1");
  const rows = shipped.dispositions;
  assert.deepEqual(rows.map((r) => r.id).sort(), [...APPROVED_IDS].sort());
  for (const r of rows) {
    assert.match(r.id, /^[0-9a-f]{64}$/);
    assert.equal(r.decision, "FALSE_POSITIVE");
    for (const k of ["check", "rationale", "independent_evidence", "independent_reviewer", "approved_by", "approval_ref"]) {
      assert.equal(typeof r[k], "string", `${r.id} ${k}`);
      assert.notEqual(r[k].trim(), "", `${r.id} ${k}`);
    }
    assert.match(r.approval_ref, /issuecomment-7905572099$/);
    assert.ok(Array.isArray(r.locations) && r.locations.length > 0, r.id);
    assert.ok(r.impact === "High" || r.impact === "Medium", r.id);
  }
});

test("shipped dispositions: no blanket entry, one row per reviewed finding and detector", () => {
  const rows = shippedDispositions().dispositions;
  const by = (check) => rows.filter((r) => r.check === check).length;
  assert.equal(by("incorrect-exp"), 1);
  assert.equal(by("unused-return"), 1);
  assert.equal(by("divide-before-multiply"), 9);
  assert.equal(rows.length, 11);
});

test("shipped dispositions: an approved id under another detector, or a new id, stays unresolved", () => {
  const rows = shippedDispositions().dispositions;
  const drifted = finding(rows[0].id, "reentrancy-eth", "High", "src/X.sol");
  const brandNew = finding("f".repeat(64), rows[0].check, "Medium", "src/X.sol");
  const verdict = evaluate(report(drifted, brandNew), { root: "", dispositions: rows });
  assert.equal(verdict.passed, false);
  assert.equal(verdict.unresolved.length, 2);
});

test("shipped dispositions: the committed offline scan holds exactly the approved High/Medium identities", () => {
  const rep = JSON.parse(readFileSync(join(HERE, "reports", "cacc-slither-v1.json"), "utf8"));
  const blocking = rep.findings.filter((f) => f.impact === "High" || f.impact === "Medium").map((f) => f.id);
  assert.deepEqual(blocking.sort(), [...APPROVED_IDS].sort());
});

test("tool lock: every package is pinned with sha256 hashes and only three carry a platform marker", () => {
  const lock = readFileSync(join(HERE, "requirements.lock"), "utf8").replaceAll("\r\n", "\n");
  const blocks = lock.split(/\n(?=\S)/).filter((b) => /^[A-Za-z0-9_.-]+==/.test(b));
  assert.equal(blocks.length, 48);
  const markers = {};
  for (const block of blocks) {
    const name = /^([A-Za-z0-9_.-]+)==/.exec(block)[1];
    assert.match(block, /^[A-Za-z0-9_.-]+==[^\s;]+(\s*;[^\\]*)? \\/, `${name} is not an exact == pin`);
    assert.ok((block.match(/--hash=sha256:[0-9a-f]{64}/g) ?? []).length > 0, `${name} has no sha256 hash`);
    const marker = /;\s*([^\\]+?)\s*\\/.exec(block.split("\n")[0]);
    if (marker) markers[name] = marker[1];
  }
  assert.deepEqual(markers, {
    cytoolz: "implementation_name == 'cpython'",
    pywin32: "sys_platform == 'win32'",
    toolz: "implementation_name == 'cpython' or implementation_name == 'pypy'",
  });
  assert.ok(!/^\s*(-e|git\+|https?:\/\/)/m.test(lock), "no editable, VCS or URL requirement");
  assert.ok(/^slither-analyzer==0\.11\.6 /m.test(lock), "slither-analyzer 0.11.6 is pinned");
});

// ---------------------------------------------------------------------------------------------------------------
// W40 additions (TV5 P2 on the wrapper): the ran detector count must reconcile with the shipped listing plus the
// pinned hidden set {backdoor}, in both directions. The fake listing ships 2, so a faithful run reports 3 (2 + hidden).
// The two fake scanners above now default to "3 detectors" for that reason; no assertion was weakened.
// ---------------------------------------------------------------------------------------------------------------
const ranSummary = (n) => `analyzed (1 contracts with ${n} detectors), 0 result(s) found`;

test("W40: ran == shipped + hidden {backdoor} (3 = 2 + 1) passes", () => {
  const result = wrapperWith({ scanner: fakeScannerV2({ summary: ranSummary(3) }) });
  assert.equal(result.status, 0, result.out);
  assert.match(result.out, /detectors: 3 ran, 2 shipped/);
});

test("W40: ran 101-style (one fewer than shipped + hidden, a skipped detector) fails", () => {
  const result = wrapperWith({ scanner: fakeScannerV2({ summary: ranSummary(2) }) });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /detector count mismatch/);
});

test("W40: ran 103-style (one unexplained extra detector) fails", () => {
  const result = wrapperWith({ scanner: fakeScannerV2({ summary: ranSummary(4) }) });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /detector count mismatch/);
});

test("W40: right count but an unknown detector name in the results fails", () => {
  // Names of the detectors that ran are not exposed by the pinned tool; a finding from a check that is neither listed
  // nor the pinned hidden detector proves a swapped/unknown detector even when the count matches.
  const alien = finding("w1", "not-a-shipped-detector", "Low", "src/A.sol");
  const result = wrapperWith({ scanner: fakeScannerV2({ summary: ranSummary(3), detectors: [alien] }) });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /unknown detector/);
});

test("W40: a finding from the pinned hidden detector or a listed one is still accepted", () => {
  const ok = [finding("w2", "timestamp", "Low", "src/A.sol"), finding("w3", "backdoor", "Low", "src/A.sol")];
  const result = wrapperWith({ scanner: fakeScannerV2({ summary: ranSummary(3), detectors: ok }) });
  assert.equal(result.status, 0, result.out);
});

test("W40: a hidden set that is missing or empty in the wrapper config is a GateError", () => {
  const { root, bin } = fixture({ scanner: fakeScannerV2({ summary: ranSummary(3) }) });
  try {
    const base = { root, slither: bin, config: CONFIG, dispositionsPath: join(root, "dispositions.json") };
    for (const hiddenDetectors of [[], null, "backdoor", [""], ["backdoor", 3]]) {
      assert.throws(() => runGate({ ...base, hiddenDetectors }), GateError, JSON.stringify(hiddenDetectors));
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("W40: a listing that itself contains a pinned hidden detector is a GateError (inventory and hidden must be disjoint)", () => {
  const listing = JSON.stringify([
    { check: "reentrancy-eth", impact: "High", confidence: "High" },
    { check: "backdoor", impact: "High", confidence: "High" },
  ]);
  const result = wrapperWith({ scanner: fakeScannerV2({ listing, summary: ranSummary(3) }) });
  assert.equal(result.status, 2, result.out);
  assert.match(result.out, /hidden/);
});
