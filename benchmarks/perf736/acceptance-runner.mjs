import { existsSync, readFileSync, rmSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { ACCEPTANCE_SUITES, planAcceptance, summarizeJUnitXml } from "./acceptance.mjs";

const rootPath = fileURLToPath(new URL("../../", import.meta.url));
const args = process.argv.slice(2);
const run = args.includes("--run");
const selection = args.filter((arg) => !arg.startsWith("--")).flatMap((arg) => arg.split(","));
const ids = selection.length ? selection : Object.keys(ACCEPTANCE_SUITES);
const plan = planAcceptance(ids, (path) => existsSync(`${rootPath}/${path}`), process.env);

if (!run) {
  process.stdout.write(`${JSON.stringify({ schema: "phase2-acceptance-plan.v1", suites: plan }, null, 2)}\n`);
  process.exit(0);
}

const blocked = plan.filter((entry) => entry.status === "BLOCKED");
if (blocked.length) {
  process.stderr.write(`${JSON.stringify({ error: "refusing incomplete acceptance selection", blocked }, null, 2)}\n`);
  process.exit(2);
}

const grouped = new Map();
for (const entry of plan) {
  for (const path of entry.paths) {
    const project = path.startsWith("simulator/") ? "simulator" : "backend";
    if (!grouped.has(project)) grouped.set(project, new Set());
    grouped.get(project).add(path.startsWith(`${project}/`) ? path.slice(project.length + 1) : path);
  }
}
let failed = false;
const results = [];
for (const [project, paths] of grouped) {
  const reportDir = mkdtempSync(join(tmpdir(), "phase2-acceptance-"));
  const reportPath = join(reportDir, "junit.xml");
  const result = spawnSync("uv", ["run", "--project", project, "--locked", "--group", "dev", "pytest", "-q", `--junitxml=${reportPath}`, ...paths], {
    cwd: rootPath,
    stdio: "inherit",
    shell: process.platform === "win32",
  });
  let summary = null;
  try {
    summary = summarizeJUnitXml(readFileSync(reportPath, "utf8"));
  } catch {
    summary = { tests: 0, failures: 0, errors: 1, skipped: 0, component_status: "BLOCKED", phase2_acceptance: "BLOCKED" };
  } finally {
    rmSync(reportDir, { recursive: true, force: true });
  }
  const runnerStatus = result.error || result.status === 5 ? "BLOCKED" : result.status === 0 ? summary.component_status : "FAIL";
  results.push({ project, ...summary, component_status: runnerStatus });
  if (runnerStatus !== "PASS") failed = true;
}
process.stdout.write(`${JSON.stringify({ schema: "phase2-acceptance-run.v1", results, phase2_acceptance: "BLOCKED" })}\n`);
process.exit(failed ? 1 : 0);
