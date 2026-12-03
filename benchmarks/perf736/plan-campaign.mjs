import { readFile, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { buildCampaignPlan, validateCandidateManifest } from "./campaign-plan.mjs";

function arg(name) {
  const prefix = `--${name}=`;
  return process.argv.slice(2).find((value) => value.startsWith(prefix))?.slice(prefix.length);
}

const candidatePath = arg("candidate");
const fixtureEpochUtc = arg("fixture-epoch-utc");
const outputPath = arg("output");
if (!candidatePath || !fixtureEpochUtc || !outputPath) {
  process.stderr.write("usage: node plan-campaign.mjs --candidate=<BENCHMARK_CANDIDATE.json> --fixture-epoch-utc=<ISO-Z> --output=<campaign.json>\n");
  process.exit(2);
}
const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: repoRoot, encoding: "utf8" });
if (head.status !== 0) throw new Error("could not identify source revision");
const sourceRevision = head.stdout.trim();
const candidate = JSON.parse(await readFile(candidatePath, "utf8"));
validateCandidateManifest(candidate, sourceRevision);
const plan = buildCampaignPlan({ sourceRevision, fixtureEpochUtc, runtimeManifestRevision: candidate.source_revision });
await writeFile(outputPath, `${JSON.stringify(plan, null, 2)}\n`, { flag: "wx", mode: 0o600 });
process.stdout.write(`${JSON.stringify({ schema: plan.schema, source_revision: sourceRevision, runs: plan.runs, output: outputPath })}\n`);
