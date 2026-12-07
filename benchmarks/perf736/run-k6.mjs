import { mkdir, readFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { buildCampaignPlan, K6_IMAGE, validateCandidateManifest, requireCleanSource } from "./campaign-plan.mjs";
import { validateAccountsManifest } from "./profile.mjs";

function arg(name) {
  const prefix = `--${name}=`;
  return process.argv.slice(2).find((value) => value.startsWith(prefix))?.slice(prefix.length);
}

const dataset = arg("dataset");
const repetition = Number.parseInt(arg("repetition") || "", 10);
const accountsPath = arg("accounts");
const candidatePath = arg("candidate");
const telemetryPath = arg("telemetry-contract");
const evidenceDir = arg("evidence-dir");
const epoch = process.env.PERF736_FIXTURE_EPOCH_UTC;
const baseUrl = process.env.PERF736_BASE_URL;
const hostManifestPath = process.env.PERF736_HOST_MANIFEST;

if (!dataset || !["SCA-1X", "SCA-5X"].includes(dataset) || !Number.isInteger(repetition) || repetition < 1 || repetition > 3 || !accountsPath || !candidatePath || !telemetryPath || !evidenceDir || !epoch || !baseUrl || !hostManifestPath) {
  process.stderr.write("refused: supply dataset/repetition/accounts/candidate/telemetry-contract/evidence-dir and explicit PERF736_BASE_URL, PERF736_FIXTURE_EPOCH_UTC, PERF736_HOST_MANIFEST\n");
  process.exit(2);
}

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
const gitHead = spawnSync("git", ["rev-parse", "HEAD"], { cwd: repoRoot, encoding: "utf8" });
if (gitHead.status !== 0) throw new Error("could not identify source revision");
const sourceRevision = gitHead.stdout.trim();
const gitStatus = spawnSync("git", ["status", "--porcelain=v1", "--untracked-files=all"], { cwd: repoRoot, encoding: "utf8" });
if (gitStatus.status !== 0) throw new Error("could not verify source worktree cleanliness");
requireCleanSource(gitStatus.stdout);
const [accounts, candidate, telemetry, hostManifest] = await Promise.all([
  readFile(accountsPath, "utf8").then(JSON.parse),
  readFile(candidatePath, "utf8").then(JSON.parse),
  readFile(telemetryPath, "utf8").then(JSON.parse),
  readFile(hostManifestPath, "utf8").then(JSON.parse),
]);
validateAccountsManifest(accounts, dataset);
if (accounts.source_revision !== sourceRevision || accounts.fixture_epoch_utc !== epoch) throw new TypeError("account fixture source/epoch must match this run");
validateCandidateManifest(candidate, sourceRevision);
if (telemetry.schema !== "perf736.telemetry-contract.v1" || telemetry.source_revision !== sourceRevision) throw new TypeError("telemetry contract revision mismatch");
if (hostManifest.schema !== "perf736.host-manifest.v1" || hostManifest.source_revision !== sourceRevision) throw new TypeError("host manifest revision mismatch");
if (hostManifest.load_host?.vcpus !== 4 || hostManifest.load_host?.memory_gib !== 8 || hostManifest.sut_host?.vcpus !== 8 || hostManifest.sut_host?.memory_gib !== 16 || hostManifest.load_host?.identity === hostManifest.sut_host?.identity) {
  throw new TypeError("load host and SUT must satisfy the approved separate-host ADR-007 profile");
}
if (!hostManifest.sut_host?.ssd || !hostManifest.container_images || !hostManifest.configuration_sha256) throw new TypeError("host/image/configuration provenance is incomplete");
if (hostManifest.container_images.k6 !== K6_IMAGE) throw new TypeError("host manifest must pin the exact k6 container image used by this runner");

const campaign = buildCampaignPlan({ sourceRevision, fixtureEpochUtc: epoch, runtimeManifestRevision: candidate.source_revision });
const run = campaign.runs.find((item) => item.dataset === dataset && item.repetition === repetition);
const evidencePath = `${evidenceDir}/${dataset}-run-${repetition}`;
await mkdir(evidencePath, { recursive: true });
const scriptDir = fileURLToPath(new URL(".", import.meta.url));
const imageInspect = spawnSync("docker", ["image", "inspect", K6_IMAGE], { stdio: "ignore" });
if (imageInspect.status !== 0) {
  const pull = spawnSync("docker", ["pull", K6_IMAGE], { stdio: "inherit" });
  if (pull.status !== 0) process.exit(pull.status || 1);
}
const containerArgs = [
  "run", "--rm", "--cpus=4", "--memory=8g",
  "--mount", `type=bind,source=${scriptDir},target=/bench,readonly`,
  "--mount", `type=bind,source=${accountsPath},target=/run/secrets/perf736-accounts.json,readonly`,
  "--mount", `type=bind,source=${evidencePath},target=/evidence`,
  "-e", `PERF736_DATASET=${dataset}`,
  "-e", `PERF736_REPETITION=${repetition}`,
  "-e", `PERF736_SOURCE_REVISION=${sourceRevision}`,
  "-e", `PERF736_FIXTURE_EPOCH_UTC=${epoch}`,
  "-e", `PERF736_ACCOUNTS_JSON=/run/secrets/perf736-accounts.json`,
  "-e", `PERF736_BASE_URL=${baseUrl}`,
  "-e", `PERF736_FIXTURE_SHA256=${accounts.fixture_sha256}`,
  K6_IMAGE, "run",
  "--out", "json=/evidence/k6-raw.json",
  "--summary-export=/evidence/k6-summary.json",
  "/bench/perf736.js",
];
process.stdout.write(`${JSON.stringify({ schema: "perf736.run-provenance.v1", run, source_revision: sourceRevision, tool_image: K6_IMAGE, fixture_sha256: accounts.fixture_sha256, fixture_epoch_utc: epoch, runtime_candidate_profile: candidate.profile, expected_plateau: "600s", raw_metrics: "k6-raw.json", summary: "k6-summary.json", evidence_path: evidencePath })}\n`);
const result = spawnSync("docker", containerArgs, { stdio: "inherit", cwd: repoRoot, env: process.env });
process.exit(result.status ?? 1);
