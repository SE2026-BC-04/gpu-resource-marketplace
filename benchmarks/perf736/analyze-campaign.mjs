import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { analyzeCampaign } from "./campaign-analysis.mjs";

function arg(name) {
  const prefix = `--${name}=`;
  return process.argv.slice(2).find((value) => value.startsWith(prefix))?.slice(prefix.length);
}

const inputPath = arg("input");
const planPath = arg("plan");
const outputPath = arg("output");
const runDirs = process.argv.slice(2).filter((value) => value.startsWith("--run-dir=")).map((value) => value.slice("--run-dir=".length));
if ((!inputPath && (!planPath || runDirs.length !== 6)) || (inputPath && (planPath || runDirs.length)) || !outputPath) {
  process.stderr.write("usage: node analyze-campaign.mjs (--input=<campaign-evidence.json> | --plan=<campaign-plan.json> --run-dir=<run-1-dir> ... --run-dir=<run-6-dir>) --output=<new-campaign-report.json>\n");
  process.exit(2);
}

let evidence;
if (inputPath) {
  evidence = JSON.parse(await readFile(inputPath, "utf8"));
} else {
  const [planText, ...runFiles] = await Promise.all([
    readFile(planPath, "utf8"),
    ...runDirs.flatMap((dir) => [readFile(join(dir, "run-provenance.json"), "utf8"), readFile(join(dir, "run-analysis.json"), "utf8"), readFile(join(dir, "oracle-report.json"), "utf8")]),
  ]);
  evidence = {
    plan: JSON.parse(planText),
    runs: Array.from({ length: 6 }, (_, index) => ({
      ...JSON.parse(runFiles[index * 3]),
      analysis: JSON.parse(runFiles[index * 3 + 1]),
      oracle_report: JSON.parse(runFiles[index * 3 + 2]),
    })),
  };
}
const report = analyzeCampaign(evidence);
await writeFile(outputPath, `${JSON.stringify(report, null, 2)}\n`, { flag: "wx", mode: 0o600 });
process.stdout.write(`${JSON.stringify({ schema: report.schema, campaign_verdict: report.campaign_verdict, runs: report.run_decisions.length, scaling_pairs: report.scaling_pairs.map(({ repetition, comparison_status, hypotheses }) => ({ repetition, comparison_status, hypotheses })), output: outputPath })}\n`);
if (report.campaign_verdict === "FAIL") process.exitCode = 1;
else if (report.campaign_verdict === "BLOCKED") process.exitCode = 2;
