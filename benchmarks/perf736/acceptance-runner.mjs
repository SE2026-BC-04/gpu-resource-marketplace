import { existsSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { ACCEPTANCE_SUITES, planAcceptance } from "./acceptance.mjs";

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
for (const [project, paths] of grouped) {
  const result = spawnSync("uv", ["run", "--project", project, "--locked", "--group", "dev", "pytest", "-q", ...paths], {
    cwd: rootPath,
    stdio: "inherit",
    shell: process.platform === "win32",
  });
  if (result.error || result.status !== 0) failed = true;
}
process.exit(failed ? 1 : 0);
