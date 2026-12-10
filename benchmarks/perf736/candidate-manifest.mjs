import { createHash } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import { isAbsolute, relative, resolve, sep } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { validateCandidateManifest } from "./campaign-plan.mjs";

export function pinBenchmarkCandidate(template, { sourceRevision, sourceTree }) {
  if (!/^[0-9a-f]{40}$/.test(sourceRevision || "") || !/^[0-9a-f]{40}$/.test(sourceTree || "")) {
    throw new TypeError("candidate must pin the exact source commit and tree");
  }
  validateCandidateManifest(template, template.source_revision);
  const pinned = { ...template, source_revision: sourceRevision, source_tree: sourceTree };
  validateCandidateManifest(pinned, sourceRevision);
  return Object.freeze(pinned);
}

export function requireCleanCandidateSource({ cwd, sourceRevision, sourceTree }) {
  const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd, encoding: "utf8" });
  const tree = spawnSync("git", ["rev-parse", "HEAD^{tree}"], { cwd, encoding: "utf8" });
  const status = spawnSync("git", ["status", "--porcelain=v1", "--untracked-files=all"], { cwd, encoding: "utf8" });
  if (head.status !== 0 || tree.status !== 0 || status.status !== 0 || status.stdout !== "") {
    throw new TypeError("candidate pinning requires a clean exact source checkout");
  }
  if (head.stdout.trim() !== sourceRevision || tree.stdout.trim() !== sourceTree) {
    throw new TypeError("candidate revision/tree does not match the checked-out source");
  }
}

export function outputOutsideRepository(outputPath, repoRoot) {
  if (!isAbsolute(outputPath)) throw new TypeError("candidate output must be an absolute path");
  const resolved = resolve(outputPath);
  const relativePath = relative(repoRoot, resolved);
  if (relativePath === "" || (!relativePath.startsWith(`..${sep}`) && relativePath !== ".." && !isAbsolute(relativePath))) {
    throw new TypeError("candidate manifest must be written outside the source repository");
  }
  return resolved;
}

export async function pinCandidateFile({ templatePath, outputPath, cwd = process.cwd(), sourceRevision, sourceTree }) {
  const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
  const output = outputOutsideRepository(outputPath, repoRoot);
  requireCleanCandidateSource({ cwd, sourceRevision, sourceTree });
  const templateText = await readFile(templatePath, "utf8");
  const template = JSON.parse(templateText);
  const manifest = pinBenchmarkCandidate(template, { sourceRevision, sourceTree });
  const serialized = `${JSON.stringify(manifest, null, 2)}\n`;
  await writeFile(output, serialized, { flag: "wx", mode: 0o600 });
  return { manifest, sha256: createHash("sha256").update(serialized).digest("hex"), output };
}

function arg(name) {
  const prefix = `--${name}=`;
  return process.argv.slice(2).find((value) => value.startsWith(prefix))?.slice(prefix.length);
}

if (process.argv[1] && fileURLToPath(import.meta.url) === resolve(process.argv[1])) {
  const templatePath = arg("template");
  const outputPath = arg("output");
  const sourceRevision = arg("source-revision");
  const sourceTree = arg("source-tree");
  const cwd = process.cwd();
  if (!templatePath || !outputPath || !sourceRevision || !sourceTree) {
    process.stderr.write("usage: node candidate-manifest.mjs --template=<approved-example.json> --source-revision=<full-sha> --source-tree=<tree-sha> --output=<new-absolute-path-outside-repository>\n");
    process.exit(2);
  }
  try {
    const result = await pinCandidateFile({ templatePath, outputPath, cwd, sourceRevision, sourceTree });
    process.stdout.write(`${JSON.stringify({ status: "BENCHMARK_CANDIDATE_PINNED", source_revision: sourceRevision, source_tree: sourceTree, parameter_count: Object.keys(result.manifest.parameters).length, sha256: result.sha256, output: result.output })}\n`);
  } catch {
    process.stderr.write("ERROR: candidate pin refused; source, parameters, or output path did not satisfy the explicit contract\n");
    process.exit(1);
  }
}
