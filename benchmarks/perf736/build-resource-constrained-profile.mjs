import { mkdir, readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { isAbsolute, relative, resolve, sep } from "node:path";
import { buildResourceConstrainedProfile, validateResourceConstrainedProfile } from "./resource-constrained-profile.mjs";

function arg(name) {
  const prefix = `--${name}=`;
  return process.argv.slice(2).find((value) => value.startsWith(prefix))?.slice(prefix.length);
}

const sourceRevision = arg("source-revision");
const sourceTree = arg("source-tree");
const dataset = arg("dataset");
const fixtureSha256 = arg("fixture-sha256");
const fixtureEpochUtc = arg("fixture-epoch-utc");
const rampSeconds = Number(arg("ramp-seconds"));
const holdSeconds = Number(arg("hold-seconds"));
const hostObservationPath = arg("host-observation");
const output = arg("output");

if (!sourceRevision || !sourceTree || !dataset || !fixtureSha256 || !fixtureEpochUtc ||
    !Number.isSafeInteger(rampSeconds) || !Number.isSafeInteger(holdSeconds) || !hostObservationPath || !output) {
  process.stderr.write("usage: node build-resource-constrained-profile.mjs --source-revision=<full-sha> --source-tree=<full-tree-sha> --dataset=SCA-1X --fixture-sha256=<sha256> --fixture-epoch-utc=<utc> --ramp-seconds=<seconds> --hold-seconds=<seconds> --host-observation=<json> --output=<new-json-outside-repository>\n");
  process.exit(2);
}
const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
const outputPath = resolve(output);
const outputRelative = relative(repoRoot, outputPath);
if (!isAbsolute(output) || outputRelative === "" || (!outputRelative.startsWith(`..${sep}`) && outputRelative !== ".." && !isAbsolute(outputRelative))) {
  throw new TypeError("resource-constrained evidence must be written outside the source worktree");
}
const hostDocument = JSON.parse(await readFile(hostObservationPath, "utf8"));
const hostObservation = hostDocument.host_observation ?? hostDocument;
const profile = validateResourceConstrainedProfile(buildResourceConstrainedProfile({
  sourceRevision,
  sourceTree,
  dataset,
  fixtureSha256,
  fixtureEpochUtc,
  rampSeconds,
  holdSeconds,
  hostObservation,
}));
await mkdir(resolve(outputPath, ".."), { recursive: true });
await writeFile(outputPath, `${JSON.stringify(profile, null, 2)}\n`, { flag: "wx", mode: 0o600 });
process.stdout.write(`${JSON.stringify({ schema: profile.schema, classification: profile.classification, normative_acceptance: profile.normative_acceptance, targets_vus: profile.stage_policy.targets_vus, output: outputPath })}\n`);
