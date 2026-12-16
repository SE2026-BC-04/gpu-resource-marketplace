import { readFile, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { buildAccountsManifest } from "./accounts.mjs";
import { sha256Text } from "./fixture-provenance.mjs";

function arg(name) {
  const prefix = `--${name}=`;
  return process.argv.slice(2).find((value) => value.startsWith(prefix))?.slice(prefix.length);
}

const planPath = arg("plan");
const actorsPath = arg("actors");
const fixtureSha = arg("fixture-sha256");
const attestationPath = arg("attestation");
const outputPath = arg("output");
if (!planPath || !actorsPath || !attestationPath || !outputPath || !/^[0-9a-f]{64}$/.test(fixtureSha || "")) {
  process.stderr.write("usage: node bind-accounts.mjs --plan=<fixture-plan.json> --actors=<private-native-actor-token-file.json> --fixture-sha256=<normalized-db-snapshot-sha> --attestation=<private-clean-api-launch-attestation.json> --output=<private-output.json>\n");
  process.exit(2);
}

const [plan, actors, attestationText] = await Promise.all([
  readFile(planPath, "utf8").then(JSON.parse),
  readFile(actorsPath, "utf8").then(JSON.parse),
  readFile(attestationPath, "utf8"),
]);
const attestation = JSON.parse(attestationText);
const attestationSha256 = sha256Text(attestationText);
const result = buildAccountsManifest(plan, actors, fixtureSha, {
  attestation,
  attestationSha256,
  dirtyMarkerExists: existsSync(attestation.dirty_marker),
});
await writeFile(outputPath, `${JSON.stringify(result)}\n`, { flag: "wx", mode: 0o600 });
process.stdout.write(`${JSON.stringify({ schema: result.schema, dataset: result.dataset, account_counts: Object.fromEntries(Object.entries(result.accounts).map(([role, rows]) => [role, rows.length])), fixture_sha256: fixtureSha, fixture_attestation_id: attestation.attestation_id, output: outputPath })}\n`);
