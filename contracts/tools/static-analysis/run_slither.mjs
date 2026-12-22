// CACC-SLITHER-V1 gate (C-ACC / C-PREFLIGHT, decision DEC-P3-CACC-STATIC-01).
// Runs the pinned Slither (see requirements.lock) over the Foundry project in contracts/, writes a sanitized JSON
// report and fails closed. Pure local: no network access after the tool environment is installed.
//
// Run:  node tools/static-analysis/run_slither.mjs [--slither <path>] [--report <out.json>] [--root <dir>]
//       SLITHER_BIN may name the executable instead of --slither. forge 1.10.1 must be on PATH.
//
// Exit status: 0 = gate passed; 1 = unresolved High/Medium finding; 2 = scanner/compile error, incomplete scope,
// missing or malformed report, detector skip, or any other failure to prove the scan. Only 0 is a PASS.
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const RULESET = "CACC-SLITHER-V1";
export const PINNED_SLITHER = "0.11.6";
// Detectors Slither 0.11.6 registers and runs for `detectors_to_run: all` but hides from --list-detectors-json
// (output_detectors_json skips the example detector `backdoor`; 102 run, 101 listed). Pinned exactly: a run is accepted
// only when ran == listed + this set. Evidence: docs/development/handoffs/phase3/TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md 6.1.
export const HIDDEN_DETECTORS = Object.freeze(["backdoor"]);
const IMPACTS = ["High", "Medium", "Low", "Informational", "Optimization"];
const BLOCKING = new Set(["High", "Medium"]);
const HERE = dirname(fileURLToPath(import.meta.url));

export class GateError extends Error {}

/** Parse JSON text; any failure is a GateError (a malformed report is never a pass). */
function parseJson(text, what) {
  try {
    return JSON.parse(text);
  } catch (error) {
    throw new GateError(`${what} is not valid JSON: ${error.message}`);
  }
}

function posix(path) {
  return path.replaceAll("\\", "/");
}

/** Validate the raw Slither JSON and return its detector results. */
export function readResults(raw) {
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) throw new GateError("report is not an object");
  if (raw.success !== true) throw new GateError(`scanner reported failure: ${String(raw.error)}`);
  if (raw.error !== null && raw.error !== undefined) throw new GateError(`scanner reported an error: ${raw.error}`);
  const detectors = raw.results?.detectors;
  if (!Array.isArray(detectors)) throw new GateError("report has no results.detectors array");
  detectors.forEach((finding, index) => {
    const bad = (why) => new GateError(`finding ${index}: ${why}`);
    if (finding === null || typeof finding !== "object") throw bad("not an object");
    if (typeof finding.check !== "string" || finding.check === "") throw bad("missing check");
    if (typeof finding.id !== "string" || finding.id === "") throw bad("missing id");
    if (!IMPACTS.includes(finding.impact)) throw bad(`unknown impact ${JSON.stringify(finding.impact)}`);
    if (typeof finding.confidence !== "string") throw bad("missing confidence");
    if (typeof finding.description !== "string") throw bad("missing description");
    if (!Array.isArray(finding.elements)) throw bad("missing elements");
  });
  return detectors;
}

/** First-party = at least one element under src/; vendor = every element under node_modules/. */
function classify(finding) {
  const files = finding.elements.map((e) => e.source_mapping?.filename_relative).filter((f) => typeof f === "string");
  if (files.some((f) => posix(f).startsWith("src/"))) return "first_party";
  if (files.length > 0 && files.every((f) => posix(f).startsWith("node_modules/"))) return "vendor";
  return "unclassified";
}

function sanitizeFinding(finding, root) {
  const scrub = (text) =>
    text.replaceAll(root, "<root>").replaceAll(posix(root), "<root>");
  const elements = finding.elements.map((e) => {
    const m = e.source_mapping ?? {};
    const lines = Array.isArray(m.lines) ? m.lines : [];
    return {
      type: e.type,
      name: e.name,
      file: m.filename_relative === undefined ? null : posix(m.filename_relative),
      first_line: lines.length ? Math.min(...lines) : null,
      last_line: lines.length ? Math.max(...lines) : null,
      is_dependency: m.is_dependency === true,
    };
  });
  return {
    id: finding.id,
    check: finding.check,
    impact: finding.impact,
    confidence: finding.confidence,
    scope: classify(finding),
    description: scrub(finding.description).trim(),
    elements,
  };
}

/** A disposition counts only when it names this finding and carries rationale, approver and approval reference. */
function approvedDisposition(finding, dispositions) {
  return dispositions.find(
    (d) =>
      d.id === finding.id &&
      d.check === finding.check &&
      ["rationale", "approved_by", "approval_ref"].every((k) => typeof d[k] === "string" && d[k].trim() !== ""),
  );
}

/** Pure gate evaluation over the raw report. Returns the sanitized findings and the verdict. */
export function evaluate(raw, { root = "", dispositions = [] } = {}) {
  const findings = readResults(raw).map((f) => sanitizeFinding(f, root));
  const counts = { all: {}, first_party: {}, vendor: {}, unclassified: {} };
  for (const impact of IMPACTS) for (const k of Object.keys(counts)) counts[k][impact] = 0;
  const unresolved = [];
  for (const finding of findings) {
    counts.all[finding.impact] += 1;
    counts[finding.scope][finding.impact] += 1;
    const disposition = BLOCKING.has(finding.impact) ? approvedDisposition(finding, dispositions) : undefined;
    if (disposition) finding.disposition = disposition;
    if (BLOCKING.has(finding.impact) && !disposition) unresolved.push(finding);
  }
  return { findings, counts, unresolved, passed: unresolved.length === 0 };
}

/** Compilation scope proof: build-info must name the pinned solc and every first-party source file. */
export function checkScope(root, pinnedSolc) {
  const dir = join(root, "out", "build-info");
  if (!existsSync(dir)) throw new GateError("no out/build-info: the project was not compiled");
  const sources = new Set();
  let solc = null;
  for (const name of readdirSync(dir).filter((n) => n.endsWith(".json"))) {
    const info = parseJson(readFileSync(join(dir, name), "utf8"), `build-info ${name}`);
    solc = info.solcVersion ?? solc;
    for (const path of Object.keys(info.input?.sources ?? {})) sources.add(posix(path));
  }
  if (solc !== pinnedSolc) throw new GateError(`compiled with solc ${solc}, pinned ${pinnedSolc}`);
  const expected = listSolidity(join(root, "src")).map((p) => `src/${p}`);
  if (expected.length === 0) throw new GateError("no first-party Solidity under src/");
  const missing = expected.filter((p) => !sources.has(p));
  if (missing.length) throw new GateError(`incomplete scope, not compiled: ${missing.join(", ")}`);
  return { solc, first_party: expected.sort(), compiled_sources: sources.size };
}

function listSolidity(dir, prefix = "") {
  const out = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) out.push(...listSolidity(full, `${prefix}${entry}/`));
    else if (entry.endsWith(".sol")) out.push(`${prefix}${entry}`);
  }
  return out;
}

function pinnedSolcOf(root) {
  const match = /^solc\s*=\s*"([^"]+)"/m.exec(readFileSync(join(root, "foundry.toml"), "utf8"));
  if (!match) throw new GateError("foundry.toml has no solc pin");
  return match[1];
}

function runTool(bin, args, cwd) {
  const viaNode = bin.endsWith(".mjs") || bin.endsWith(".js");
  const result = spawnSync(viaNode ? process.execPath : bin, viaNode ? [bin, ...args] : args, {
    cwd,
    encoding: "utf8",
    maxBuffer: 256 * 1024 * 1024,
  });
  if (result.error) throw new GateError(`cannot run ${bin}: ${result.error.message}`);
  return result;
}

function sha256(path) {
  return createHash("sha256").update(readFileSync(path)).digest("hex");
}

/** Run the scanner and gate it. Returns { status, report }. Throws GateError for every ERROR condition. */
export function runGate({ root, slither, config, dispositionsPath, hiddenDetectors = HIDDEN_DETECTORS }) {
  if (
    !Array.isArray(hiddenDetectors) ||
    hiddenDetectors.length === 0 ||
    hiddenDetectors.some((name) => typeof name !== "string" || name === "") ||
    new Set(hiddenDetectors).size !== hiddenDetectors.length
  ) {
    throw new GateError("hidden detector set is missing or malformed: the pinned set (backdoor) must be configured");
  }
  const version = runTool(slither, ["--version"], root);
  const versionText = version.stdout.trim();
  if (version.status !== 0 || versionText !== PINNED_SLITHER) {
    throw new GateError(`slither version ${JSON.stringify(versionText)}, pinned ${PINNED_SLITHER}`);
  }
  const listed = runTool(slither, ["--list-detectors-json"], root);
  if (listed.status !== 0) throw new GateError("cannot list detectors");
  const inventory = parseJson(listed.stdout, "detector inventory");
  if (!Array.isArray(inventory) || inventory.length === 0) throw new GateError("empty detector inventory");
  const listedNames = new Set(inventory.map((d) => d?.check));
  if (listedNames.size !== inventory.length || [...listedNames].some((n) => typeof n !== "string" || n === "")) {
    throw new GateError("detector inventory has a missing or duplicate check name");
  }
  const overlap = hiddenDetectors.filter((name) => listedNames.has(name));
  if (overlap.length) throw new GateError(`hidden detector(s) already in the shipped listing: ${overlap.join(", ")}`);

  const work = mkdtempSync(join(tmpdir(), "cacc-slither-"));
  try {
    const rawPath = join(work, "raw.json");
    const run = runTool(slither, [".", "--config-file", config, "--fail-none", "--json", rawPath], root);
    const analyzed = /analyzed \((\d+) contracts? with (\d+) detectors?\), (\d+) result/.exec(`${run.stdout}\n${run.stderr}`);
    if (run.status !== 0) {
      const tail = `${run.stderr}`.trim().split("\n").slice(-5).join(" | ");
      throw new GateError(`scanner exited with status ${run.status}: ${tail}`);
    }
    if (!existsSync(rawPath)) throw new GateError("scanner produced no JSON report");
    const raw = parseJson(readFileSync(rawPath, "utf8"), "scanner report");
    if (!analyzed) throw new GateError("scanner output has no 'analyzed (...)' summary line");
    const ranDetectors = Number(analyzed[2]);
    // Fail closed in both directions. The pinned tool exposes only the COUNT of detectors that ran (the raw JSON holds
    // findings, not detector names), so equality is checked on counts; names are checked below on every finding.
    const expectedRan = inventory.length + hiddenDetectors.length;
    if (ranDetectors !== expectedRan) {
      throw new GateError(
        `detector count mismatch: ${ranDetectors} ran, expected ${expectedRan} (${inventory.length} shipped + ${hiddenDetectors.length} pinned hidden: ${hiddenDetectors.join(", ")}); ${ranDetectors < expectedRan ? "detector skip" : "unexplained extra detector"}`,
      );
    }
    const knownChecks = new Set([...listedNames, ...hiddenDetectors]);
    const unknown = [...new Set(readResults(raw).map((f) => f.check).filter((c) => !knownChecks.has(c)))];
    if (unknown.length) throw new GateError(`unknown detector in results (neither shipped nor pinned hidden): ${unknown.join(", ")}`);
    const scope = checkScope(root, pinnedSolcOf(root));
    const dispositions = parseJson(readFileSync(dispositionsPath, "utf8"), "dispositions").dispositions;
    if (!Array.isArray(dispositions)) throw new GateError("dispositions.dispositions is not an array");
    const verdict = evaluate(raw, { root, dispositions });
    const report = {
      ruleset: RULESET,
      scanner: { name: "slither-analyzer", version: versionText },
      config_sha256: sha256(config),
      config_file: /^(\.\.|[A-Za-z]:)/.test(relative(root, config)) ? posix(basename(config)) : posix(relative(root, config)),
      detectors: {
        shipped: inventory.length,
        ran: ranDetectors,
        inventory: inventory.map((d) => ({ check: d.check, impact: d.impact, confidence: d.confidence })),
      },
      scope: { ...scope, contracts_analyzed: Number(analyzed[1]) },
      counts: verdict.counts,
      gate: { passed: verdict.passed, unresolved_high_medium: verdict.unresolved.map((f) => f.id) },
      findings: verdict.findings,
    };
    const text = JSON.stringify(report, null, 2);
    const strings = [];
    JSON.parse(text, (_key, value) => (typeof value === "string" ? strings.push(value) : value));
    const leak = /.{0,30}(\b[A-Za-z]:[\\/]|\/(home|Users)\/).{0,30}/.exec(strings.join("\n"));
    if (leak) throw new GateError(`report still contains a local path near: ${leak[0]}`);
    return { status: verdict.passed ? 0 : 1, report, text };
  } finally {
    rmSync(work, { recursive: true, force: true });
  }
}

function printSummary({ report }) {
  console.log(`${RULESET}  slither ${report.scanner.version}  solc ${report.scope.solc}`);
  console.log(`detectors: ${report.detectors.ran} ran, ${report.detectors.shipped} shipped`);
  for (const d of report.detectors.inventory) console.log(`  detector ${d.check} (${d.impact}/${d.confidence})`);
  console.log(`first-party files: ${report.scope.first_party.join(", ")}`);
  for (const scope of ["first_party", "vendor", "unclassified"]) {
    const c = report.counts[scope];
    console.log(`${scope}: ${IMPACTS.map((i) => `${i}=${c[i]}`).join(" ")}`);
  }
  for (const id of report.gate.unresolved_high_medium) {
    const f = report.findings.find((x) => x.id === id);
    const where = f.elements.map((e) => `${e.file}:${e.first_line}`).slice(0, 3).join(" ");
    console.log(`UNRESOLVED ${f.impact}/${f.confidence} ${f.check} [${f.scope}] ${where}`);
  }
}

function main(argv) {
  const opt = (name) => {
    const index = argv.indexOf(name);
    return index === -1 ? undefined : argv[index + 1];
  };
  const root = resolve(opt("--root") ?? join(HERE, "..", ".."));
  const slither = opt("--slither") ?? process.env.SLITHER_BIN ?? "slither";
  const config = resolve(opt("--config") ?? join(HERE, "slither.config.json"));
  const dispositionsPath = resolve(opt("--dispositions") ?? join(HERE, "dispositions.json"));
  const reportPath = opt("--report");
  try {
    const result = runGate({ root, slither, config, dispositionsPath });
    if (reportPath) writeFileSync(reportPath, `${result.text}\n`);
    printSummary(result);
    console.log(result.status === 0 ? "RESULT: PASS" : "RESULT: FAIL (unresolved High/Medium)");
    return result.status;
  } catch (error) {
    if (!(error instanceof GateError)) throw error;
    console.error(`RESULT: ERROR ${error.message}`);
    return 2;
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.exitCode = main(process.argv.slice(2));
}
