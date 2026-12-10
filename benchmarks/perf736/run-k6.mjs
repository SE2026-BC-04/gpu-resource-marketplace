import { mkdir, readFile, writeFile } from "node:fs/promises";
import { createHash, randomUUID } from "node:crypto";
import { spawnSync } from "node:child_process";
import { isAbsolute, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { buildCampaignPlan, K6_IMAGE, validateCandidateManifest, requireCleanSource } from "./campaign-plan.mjs";
import { classifyK6Result } from "./k6-result.mjs";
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
const resolvedEvidenceDir = resolve(evidenceDir);
const evidenceRelativeToRepo = relative(repoRoot, resolvedEvidenceDir);
if (!isAbsolute(evidenceDir) || evidenceRelativeToRepo === "" || (!evidenceRelativeToRepo.startsWith(`..${sep}`) && evidenceRelativeToRepo !== ".." && !isAbsolute(evidenceRelativeToRepo))) {
  throw new TypeError("campaign evidence must be written to a new absolute directory outside the source worktree");
}
const gitHead = spawnSync("git", ["rev-parse", "HEAD"], { cwd: repoRoot, encoding: "utf8" });
if (gitHead.status !== 0) throw new Error("could not identify source revision");
const sourceRevision = gitHead.stdout.trim();
const gitStatus = spawnSync("git", ["status", "--porcelain=v1", "--untracked-files=all"], { cwd: repoRoot, encoding: "utf8" });
if (gitStatus.status !== 0) throw new Error("could not verify source worktree cleanliness");
requireCleanSource(gitStatus.stdout);
const [accountsText, candidateText, telemetryText, hostManifestText] = await Promise.all([
  readFile(accountsPath, "utf8"),
  readFile(candidatePath, "utf8"),
  readFile(telemetryPath, "utf8"),
  readFile(hostManifestPath, "utf8"),
]);
const [accountManifest, candidateManifest, telemetryContract, actualHostManifest] = [accountsText, candidateText, telemetryText, hostManifestText].map(JSON.parse);
validateAccountsManifest(accountManifest, dataset);
if (accountManifest.source_revision !== sourceRevision || accountManifest.fixture_epoch_utc !== epoch) throw new TypeError("account fixture source/epoch must match this run");
validateCandidateManifest(candidateManifest, sourceRevision);
if (telemetryContract.schema !== "perf736.telemetry-contract.v1" || telemetryContract.source_revision !== sourceRevision) throw new TypeError("telemetry contract revision mismatch");
if (actualHostManifest.schema !== "perf736.host-manifest.v1" || actualHostManifest.source_revision !== sourceRevision) throw new TypeError("host manifest revision mismatch");
if (actualHostManifest.load_host?.vcpus !== 4 || actualHostManifest.load_host?.memory_gib !== 8 || actualHostManifest.sut_host?.vcpus !== 8 || actualHostManifest.sut_host?.memory_gib !== 16 || actualHostManifest.load_host?.identity === actualHostManifest.sut_host?.identity) {
  throw new TypeError("load host and SUT must satisfy the approved separate-host ADR-007 profile");
}
if (!actualHostManifest.sut_host?.ssd || !actualHostManifest.container_images || !/^[0-9a-f]{64}$/.test(actualHostManifest.configuration_sha256 || "")) throw new TypeError("host/image/configuration provenance is incomplete");
if (actualHostManifest.container_images.k6 !== K6_IMAGE) throw new TypeError("host manifest must pin the exact k6 container image used by this runner");

const campaign = buildCampaignPlan({ sourceRevision, fixtureEpochUtc: epoch, runtimeManifestRevision: candidateManifest.source_revision });
const run = campaign.runs.find((item) => item.dataset === dataset && item.repetition === repetition);
const evidencePath = `${resolvedEvidenceDir}/${dataset}-run-${repetition}`;
await mkdir(evidencePath, { recursive: true });
const sourceTree = spawnSync("git", ["rev-parse", "HEAD^{tree}"], { cwd: repoRoot, encoding: "utf8" });
if (sourceTree.status !== 0 || !/^[0-9a-f]{40}\s*$/.test(sourceTree.stdout)) throw new Error("could not identify source tree");
const digest = (value) => createHash("sha256").update(value).digest("hex");
const runProvenance = {
  schema: "perf736.run-provenance.v1",
  run_id: randomUUID(),
  execution_status: "RUNNING",
  dataset,
  repetition,
  profile: campaign.profile,
  source_revision: sourceRevision,
  source_tree: sourceTree.stdout.trim(),
  fixture_epoch_utc: campaign.fixture_epoch_utc,
  fixture_snapshot_sha256: accountManifest.fixture_sha256,
  candidate_manifest_sha256: digest(candidateText),
  host_manifest_sha256: digest(hostManifestText),
  telemetry_contract_sha256: digest(telemetryText),
  sut_config_sha256: actualHostManifest.configuration_sha256,
  k6_image: K6_IMAGE,
};
const provenancePath = `${evidencePath}/run-provenance.json`;
await writeFile(provenancePath, `${JSON.stringify(runProvenance, null, 2)}\n`, { flag: "wx", mode: 0o600 });
const scriptDir = fileURLToPath(new URL(".", import.meta.url));
const imageInspect = spawnSync("docker", ["image", "inspect", K6_IMAGE], { stdio: "ignore" });
if (imageInspect.status !== 0) {
  const pull = spawnSync("docker", ["pull", K6_IMAGE], { stdio: "inherit" });
  if (pull.status !== 0) {
    runProvenance.execution_status = "FAILED";
    runProvenance.runner_exit_code = pull.status ?? 1;
    await writeFile(provenancePath, `${JSON.stringify(runProvenance, null, 2)}\n`, { mode: 0o600 });
  process.exit(pull.status ?? 1);
  }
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
  "-e", `PERF736_FIXTURE_SHA256=${accountManifest.fixture_sha256}`,
  K6_IMAGE, "run",
  "--out", "json=/evidence/k6-raw.json",
  "--summary-export=/evidence/k6-summary.json",
  "/bench/perf736.js",
];
const result = spawnSync("docker", containerArgs, { stdio: "inherit", cwd: repoRoot, env: process.env });
Object.assign(runProvenance, classifyK6Result(result.status ?? 1));
await writeFile(provenancePath, `${JSON.stringify(runProvenance, null, 2)}\n`, { mode: 0o600 });
process.stdout.write(`${JSON.stringify({ ...runProvenance, expected_plateau: "600s", raw_metrics: "k6-raw.json", summary: "k6-summary.json", evidence_path: evidencePath })}\n`);
process.exit(result.status ?? 1);
