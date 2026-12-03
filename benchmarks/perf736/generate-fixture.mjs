import { writeFile } from "node:fs/promises";
import { buildFixturePlan } from "./fixture-plan.mjs";

function argument(name) {
  const prefix = `--${name}=`;
  const entry = process.argv.slice(2).find((item) => item.startsWith(prefix));
  return entry?.slice(prefix.length);
}

const dataset = argument("dataset");
const sourceRevision = argument("source-revision");
const fixtureEpochUtc = argument("fixture-epoch-utc");
const output = argument("output");
if (!dataset || !sourceRevision || !fixtureEpochUtc || !output) {
  process.stderr.write("usage: node generate-fixture.mjs --dataset=SCA-1X|SCA-5X --source-revision=<sha> --fixture-epoch-utc=<ISO-Z> --output=<path>\n");
  process.exit(2);
}
const plan = buildFixturePlan(dataset, { sourceRevision, fixtureEpochUtc });
await writeFile(output, `${JSON.stringify(plan)}\n`, { flag: "wx", mode: 0o600 });
process.stdout.write(`${JSON.stringify({ dataset, counts: plan.counts, plan_sha256: plan.plan_sha256, output })}\n`);
