// Disposable real-Anvil smoke for the four C-ABI implementations currently in main.
// This verifies deployed bytecode, immutable configuration, role grants and snapshot/reorg behavior.
// It intentionally does not produce a verified four-contract manifest.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { execFileSync, spawn } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";
import { keccak_256 } from "@noble/hashes/sha3.js";

const root = new URL("../", import.meta.url);
const fixture = JSON.parse(readFileSync(new URL("../../backend/tests/fixtures/a02a/manifest_fixture_anvil.json", import.meta.url), "utf8"));
const anvilProfile = JSON.parse(readFileSync(new URL("../../backend/tests/fixtures/a02b/anvil_profile.json", import.meta.url), "utf8"));
const cabiBundle = JSON.parse(readFileSync(new URL("../../backend/src/gpu_marketplace/common/cabi_manifest/provenance.json", import.meta.url), "utf8"));
const freezeRecord = readFileSync(new URL("../../docs/architecture/phases/phase3-mvp/c-abi/FREEZE_RECORD.md", import.meta.url), "utf8");
const freezeRecordStatus = /^Status:.*$/m.exec(freezeRecord)?.[0] || "UNKNOWN";
const freezeRecordState = /^Status:\s*\*\*(.*?)\*\*/m.exec(freezeRecord)?.[1] || "UNKNOWN";
const freezeRecordIsFrozen = freezeRecordState === "FROZEN";
const authoritativeCabiStatus = freezeRecordIsFrozen
  ? "FROZEN"
  : freezeRecordState.includes("NOT FROZEN") ? "PROPOSED_NOT_FROZEN" : "UNKNOWN";
const CABI_PROFILE_PIN = {
  pullRequest: 198,
  revision: "26240d0b366cf02d55961deaed22a7b107434d14",
  tree: "fe0316fa721a437ed1b44d77ce4e5a48f7caafc6",
};
assert.equal(anvilProfile.cabi.pullRequest, CABI_PROFILE_PIN.pullRequest, "Anvil profile PR provenance");
assert.equal(anvilProfile.cabi.revision, CABI_PROFILE_PIN.revision, "Anvil profile artifact revision pin");
assert.equal(anvilProfile.cabi.tree, CABI_PROFILE_PIN.tree, "Anvil profile artifact tree pin");
assert.deepEqual(anvilProfile.missingImplementations, ["JobEscrow"], "A02B profile must continue to fail closed on missing JobEscrow");
assert.equal(anvilProfile.deploymentAllowed, false, "Anvil profile must not authorize deployment");
assert.equal(cabiBundle.source.pullRequest, CABI_PROFILE_PIN.pullRequest, "packaged ABI artifacts must retain PR provenance");
assert.equal(cabiBundle.source.revision, "fda5047c311d6fe30d6fd130f45959d771e5baa4", "packaged ABI source revision is provenance metadata, not the freeze decision");
assert.equal(cabiBundle.source.tree, "285488e7c712bbaac05e85cffe7288e479d5499e", "packaged ABI source tree is provenance metadata, not the freeze decision");

function verifyBlobTable(table, basePath, label) {
  assert.ok(table && typeof table === "object" && !Array.isArray(table), label + " blob table");
  for (const [path, expected] of Object.entries(table)) {
    const raw = readFileSync(new URL(basePath + path, import.meta.url));
    const normalized = Buffer.from(raw.toString("utf8").replace(/\r\n/g, "\n"), "utf8");
    const header = Buffer.from("blob " + normalized.length + "\0", "utf8");
    const actual = createHash("sha1").update(header).update(normalized).digest("hex");
    assert.equal(actual, expected, label + " frozen blob " + path);
  }
  return Object.keys(table).length;
}

const frozenReferenceFilesVerified = verifyBlobTable(
  cabiBundle.referenceBlobs,
  "../../docs/architecture/phases/phase3-mvp/c-abi/",
  "C-ABI reference",
);
const packagedArtifactFilesVerified = verifyBlobTable(
  cabiBundle.bundledBlobs,
  "../../backend/src/gpu_marketplace/common/cabi_manifest/",
  "packaged C-ABI",
);
const port = Number(process.env.A02A_ANVIL_PORT || "18545");
const rpcUrl = "http://127.0.0.1:" + port;
const mnemonic = "test test test test test test test test test test test junk";
const zero32 = "0x" + "00".repeat(32);
const testGas = "0x1c9c380"; // Disposable Anvil deployment/call cap only; not a production gas parameter.
let requestId = 0;

const keccak = (input) => "0x" + Buffer.from(keccak_256(input)).toString("hex");
const bytes32From = (text) => keccak(Buffer.from(text, "utf8"));
const lower = (value) => String(value).toLowerCase();
const url = (path) => new URL(path, root);
const readJson = (path) => JSON.parse(readFileSync(url(path), "utf8"));

async function rpc(method, params = []) {
  const response = await fetch(rpcUrl, {
    redirect: "error",
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: ++requestId, method, params }),
    signal: AbortSignal.timeout(3000),
  });
  assert.equal(response.status, 200, "Anvil JSON-RPC HTTP status");
  const payload = await response.json();
  assert.equal(payload.jsonrpc, "2.0");
  assert.equal(payload.id, requestId);
  if (payload.error) throw new Error(method + " failed: " + JSON.stringify(payload.error));
  return payload.result;
}

function findAbi(artifact, type, name) {
  const entry = artifact.abi.find((item) => item.type === type && (name === undefined || item.name === name));
  assert.ok(entry, "missing ABI " + type + (name ? " " + name : ""));
  return entry;
}

function signature(entry) {
  return entry.name + "(" + (entry.inputs || []).map((item) => item.type).join(",") + ")";
}

function selector(entry) {
  return "0x" + Buffer.from(keccak_256(Buffer.from(signature(entry), "utf8"))).subarray(0, 4).toString("hex");
}

function uintWord(value, bits = 256) {
  const number = BigInt(value);
  assert.ok(number >= 0n && number < (1n << BigInt(bits)), "integer does not fit uint" + bits);
  return number.toString(16).padStart(64, "0");
}

function staticWord(type, value) {
  if (type === "bytes32") {
    assert.match(value, /^0x[0-9a-fA-F]{64}$/);
    return value.slice(2).toLowerCase();
  }
  if (type === "bytes4") {
    assert.match(value, /^0x[0-9a-fA-F]{8}$/);
    return value.slice(2).toLowerCase().padEnd(64, "0");
  }
  if (type === "address") {
    assert.match(value, /^0x[0-9a-fA-F]{40}$/);
    return value.slice(2).toLowerCase().padStart(64, "0");
  }
  const integer = /^uint([0-9]*)$/.exec(type);
  if (integer) return uintWord(value, Number(integer[1] || "256"));
  throw new Error("unsupported test ABI type: " + type);
}

function encodeArgs(inputs, values) {
  assert.equal(inputs.length, values.length);
  const headSize = inputs.length * 32;
  const head = [];
  const tail = [];
  let tailBytes = 0;
  for (let index = 0; index < inputs.length; index++) {
    const input = inputs[index];
    const value = values[index];
    if (input.type === "string") {
      const bytes = Buffer.from(value, "utf8");
      const encoded = uintWord(bytes.length) + bytes.toString("hex").padEnd(Math.ceil(bytes.length / 32) * 64, "0");
      head.push(uintWord(headSize + tailBytes));
      tail.push(encoded);
      tailBytes += encoded.length / 2;
    } else {
      head.push(staticWord(input.type, value));
    }
  }
  return head.join("") + tail.join("");
}

function encodeCall(artifact, name, args) {
  const entry = findAbi(artifact, "function", name);
  return selector(entry) + encodeArgs(entry.inputs, args);
}

function decodeOutput(raw, output) {
  const data = Buffer.from(raw.slice(2), "hex");
  if (output.type === "string") {
    const offset = Number(BigInt("0x" + data.subarray(0, 32).toString("hex")));
    const length = Number(BigInt("0x" + data.subarray(offset, offset + 32).toString("hex")));
    return data.subarray(offset + 32, offset + 32 + length).toString("utf8");
  }
  const word = data.subarray(0, 32);
  if (output.type === "address") return "0x" + word.subarray(12).toString("hex");
  if (output.type === "bytes32") return "0x" + word.toString("hex");
  if (output.type === "bool") return BigInt("0x" + word.toString("hex")) === 1n;
  if (/^uint([0-9]*)$/.test(output.type)) return BigInt("0x" + word.toString("hex"));
  throw new Error("unsupported test ABI output type: " + output.type);
}

async function call(address, artifact, name, args = []) {
  const entry = findAbi(artifact, "function", name);
  const data = selector(entry) + encodeArgs(entry.inputs, args);
  const result = await rpc("eth_call", [{ to: address, data }, "latest"]);
  if (!entry.outputs || entry.outputs.length === 0) return undefined;
  if (entry.outputs.length === 1) return decodeOutput(result, entry.outputs[0]);
  return entry.outputs.map((output, index) => decodeOutput("0x" + result.slice(2 + index * 64, 2 + (index + 1) * 64), output));
}

async function waitReceipt(txHash, child) {
  for (let attempt = 0; attempt < 100; attempt++) {
    if (child.exitCode !== null) throw new Error("Anvil exited before transaction receipt: " + child.exitCode);
    const receipt = await rpc("eth_getTransactionReceipt", [txHash]);
    if (receipt) return receipt;
    await delay(50);
  }
  throw new Error("timed out waiting for Anvil receipt " + txHash);
}

async function send(from, to, data, child) {
  const txHash = await rpc("eth_sendTransaction", [{ from, to, data, gas: testGas }]);
  const receipt = await waitReceipt(txHash, child);
  assert.equal(receipt.status, "0x1", "Anvil transaction must succeed");
  return { txHash, receipt };
}

async function deploy(name, artifact, args, deployer, child) {
  const constructor = findAbi(artifact, "constructor");
  const bytecode = artifact.bytecode.object.replace(/^0x/, "");
  assert.match(bytecode, /^[0-9a-fA-F]+$/, name + " creation bytecode must be fully linked");
  const data = "0x" + bytecode + encodeArgs(constructor.inputs, args);
  const txHash = await rpc("eth_sendTransaction", [{ from: deployer, data, gas: testGas }]);
  const receipt = await waitReceipt(txHash, child);
  assert.equal(receipt.status, "0x1", name + " deployment receipt");
  assert.match(receipt.contractAddress, /^0x[0-9a-fA-F]{40}$/);
  const code = await rpc("eth_getCode", [receipt.contractAddress, "latest"]);
  assert.notEqual(code, "0x", name + " deployed code must be present");
  return { address: lower(receipt.contractAddress), txHash, receipt, code };
}

function removeImmutables(bytecodeHex, references) {
  const bytes = Buffer.from(bytecodeHex.replace(/^0x/, ""), "hex");
  for (const slots of Object.values(references || {})) {
    for (const slot of slots) bytes.fill(0, slot.start, slot.start + slot.length);
  }
  return bytes;
}

function assertRuntimeMatchesArtifact(name, artifact, runtimeHex) {
  const deployedObject = artifact.deployedBytecode.object;
  assert.equal(typeof deployedObject, "string", name + " deployed artifact object");
  const expected = deployedObject.replace(/^0x/, "");
  assert.match(expected, /^[0-9a-fA-F]+$/, name + " deployed artifact must be linked");
  const expectedCode = removeImmutables(expected, artifact.deployedBytecode.immutableReferences);
  const actualCode = removeImmutables(runtimeHex, artifact.deployedBytecode.immutableReferences);
  assert.deepEqual(actualCode, expectedCode, name + " runtime differs from exact compiled artifact outside Solidity immutables");
}

function artifactRecord(name, artifact, deployed, source) {
  return {
    address: deployed.address,
    deployTxHash: deployed.txHash,
    deployBlock: Number(BigInt(deployed.receipt.blockNumber)),
    deployBlockHash: lower(deployed.receipt.blockHash),
    artifactSha256: createHash("sha256").update(readFileSync(url("out/" + name + ".sol/" + name + ".json"))).digest("hex"),
    runtimeBytecodeKeccak256: keccak(Buffer.from(deployed.code.slice(2), "hex")),
    runtimeMatchesArtifactOutsideImmutables: true,
    sourceRevision: source.revision,
    sourceTree: source.tree,
  };
}

async function main() {
  const child = spawn("anvil", [
    "--host", "127.0.0.1",
    "--port", String(port),
    "--chain-id", "31337",
    "--hardfork", "cancun",
    "--accounts", "10",
    "--balance", "10000",
    "--mnemonic", mnemonic,
    "--silent",
  ], { stdio: ["ignore", "pipe", "pipe"] });
  let childOutput = "";
  child.stdout.on("data", (chunk) => { childOutput = (childOutput + chunk.toString()).slice(-4000); });
  child.stderr.on("data", (chunk) => { childOutput = (childOutput + chunk.toString()).slice(-4000); });

  try {
    let ready = false;
    for (let attempt = 0; attempt < 100; attempt++) {
      if (child.exitCode !== null) throw new Error("Anvil exited during startup: " + childOutput);
      try {
        if (await rpc("eth_chainId") === "0x7a69") { ready = true; break; }
      } catch {}
      await delay(50);
    }
    assert.ok(ready, "disposable Anvil must become ready on chain 31337: " + childOutput);
    await assert.rejects(rpc("a02a_invalidMethod"), /a02a_invalidMethod failed/);
    const accounts = await rpc("eth_accounts");
    assert.equal(accounts.length, 10);
    const deployer = lower(accounts[0]);
    const governance = lower(accounts[9]);
    const deploymentId = bytes32From("A02A disposable Anvil deployment " + process.env.GITHUB_SHA);
    const token = readJson("out/ComputeToken.sol/ComputeToken.json");
    const registry = readJson("out/GPURegistry.sol/GPURegistry.json");
    const anchor = readJson("out/ResultAnchor.sol/ResultAnchor.json");
    const escrow = readJson("out/JobEscrow.sol/JobEscrow.json");
    const artifacts = { JobEscrow: escrow, ComputeToken: token, GPURegistry: registry, ResultAnchor: anchor };
    const delaySeconds = fixture.contracts.ComputeToken.provenance.constructorArgs.initialAdminDelay;
    const tokenConfig = fixture.config.token;
    const faucetConfig = fixture.config.faucet;

    const deployed = {};
    deployed.ComputeToken = await deploy("ComputeToken", token, [
      tokenConfig.name, tokenConfig.symbol, tokenConfig.decimals,
      tokenConfig.supplyCapBaseUnits, faucetConfig.claimAmountBaseUnits,
      faucetConfig.dailyCapBaseUnits, deploymentId, delaySeconds, governance,
    ], deployer, child);
    deployed.GPURegistry = await deploy("GPURegistry", registry, [deploymentId, delaySeconds, governance], deployer, child);
    deployed.ResultAnchor = await deploy("ResultAnchor", anchor, [deploymentId, delaySeconds, governance], deployer, child);

    const ttl = fixture.config.escrow.maxQuoteTtlSeconds;
    deployed.JobEscrow = await deploy("JobEscrow", escrow, [
      deployed.ComputeToken.address, deployed.GPURegistry.address, deploymentId, ttl, delaySeconds, governance,
    ], deployer, child);
    const chainId = await rpc("eth_chainId");
    assert.equal(chainId, "0x7a69");
    const current = await rpc("eth_getBlockByNumber", ["latest", false]);
    const source = {
      revision: execFileSync("git", ["rev-parse", "HEAD"], { encoding: "utf8" }).trim(),
      tree: execFileSync("git", ["rev-parse", "HEAD^{tree}"], { encoding: "utf8" }).trim(),
      foundry: execFileSync("forge", ["--version"], { encoding: "utf8" }).trim().split("\n")[0],
    };

    for (const name of Object.keys(artifacts)) {
      assertRuntimeMatchesArtifact(name, artifacts[name], deployed[name].code);
    }

    const getters = {
      JobEscrow: {
        deploymentId: await call(deployed.JobEscrow.address, escrow, "deploymentId"),
        token: await call(deployed.JobEscrow.address, escrow, "token"),
        registry: await call(deployed.JobEscrow.address, escrow, "registry"),
        maxQuoteTtl: await call(deployed.JobEscrow.address, escrow, "maxQuoteTtl"),
      },
      ComputeToken: {
        deploymentId: await call(deployed.ComputeToken.address, token, "deploymentId"),
        name: await call(deployed.ComputeToken.address, token, "name"),
        symbol: await call(deployed.ComputeToken.address, token, "symbol"),
        decimals: await call(deployed.ComputeToken.address, token, "decimals"),
        cap: await call(deployed.ComputeToken.address, token, "cap"),
        claimAmount: await call(deployed.ComputeToken.address, token, "claimAmount"),
        dailyCap: await call(deployed.ComputeToken.address, token, "dailyCap"),
      },
      GPURegistry: { deploymentId: await call(deployed.GPURegistry.address, registry, "deploymentId") },
      ResultAnchor: {
        deploymentId: await call(deployed.ResultAnchor.address, anchor, "deploymentId"),
        supportedSchemeVersion: await call(deployed.ResultAnchor.address, anchor, "supportedSchemeVersion"),
      },
    };
    assert.equal(lower(getters.ComputeToken.deploymentId), lower(deploymentId));
    assert.equal(lower(getters.JobEscrow.deploymentId), lower(deploymentId));
    assert.equal(getters.JobEscrow.token, lower(deployed.ComputeToken.address));
    assert.equal(getters.JobEscrow.registry, lower(deployed.GPURegistry.address));
    assert.equal(getters.JobEscrow.maxQuoteTtl, BigInt(ttl));
    assert.equal(getters.ComputeToken.name, tokenConfig.name);
    assert.equal(getters.ComputeToken.symbol, tokenConfig.symbol);
    assert.equal(getters.ComputeToken.decimals, BigInt(tokenConfig.decimals));
    assert.equal(getters.ComputeToken.cap, BigInt(tokenConfig.supplyCapBaseUnits));
    assert.equal(getters.ComputeToken.claimAmount, BigInt(faucetConfig.claimAmountBaseUnits));
    assert.equal(getters.ComputeToken.dailyCap, BigInt(faucetConfig.dailyCapBaseUnits));
    assert.equal(lower(getters.GPURegistry.deploymentId), lower(deploymentId));
    assert.equal(lower(getters.ResultAnchor.deploymentId), lower(deploymentId));
    assert.equal(getters.ResultAnchor.supportedSchemeVersion, 1n);

    const roleHolders = {};
    const serviceRows = fixture.roles.filter((row) =>
      row.role !== "DEFAULT_ADMIN_ROLE" && Object.hasOwn(artifacts, row.contract)
    );
    const serviceAssignments = [];
    for (let index = 0; index < serviceRows.length; index++) {
      const row = serviceRows[index];
      const artifact = artifacts[row.contract];
      const address = deployed[row.contract].address;
      assert.ok(index + 1 < accounts.length, "each fixture service role needs a distinct disposable Anvil account");
      const holder = lower(accounts[index + 1]);
      const role = await call(address, artifact, row.role);
      const grant = await send(governance, address, encodeCall(artifact, "grantRole", [role, holder]), child);
      serviceAssignments.push({ row, artifact, address, holder, role });
      roleHolders[row.contract + ":" + row.role] = { address: holder, grantTxHash: grant.txHash, role };
    }
    // Verify the complete configured role matrix for every disposable Anvil identity.
    // Checking only one positive holder and one negative account could miss a role
    // accidentally shared with another lane holder.
    for (const { row, artifact, address, holder, role } of serviceAssignments) {
      for (const account of accounts) {
        const expected = lower(account) === holder;
        assert.equal(
          await call(address, artifact, "hasRole", [role, lower(account)]),
          expected,
          row.contract + ":" + row.role + " membership for " + lower(account),
        );
      }
    }
    const defaultAdmin = zero32;
    for (const name of Object.keys(artifacts)) {
      for (const account of accounts) {
        const expected = lower(account) === governance;
        assert.equal(
          await call(deployed[name].address, artifacts[name], "hasRole", [defaultAdmin, lower(account)]),
          expected,
          name + " DEFAULT_ADMIN_ROLE membership for " + lower(account),
        );
      }
    }

    const beforeReorgSnapshot = await rpc("evm_snapshot");
    const ref = bytes32From("A02A disposable provider ref");
    const actionId = bytes32From("A02A disposable provider action id");
    const wallet = lower(accounts[4]);
    const register = findAbi(registry, "function", "registerProvider");
    const callData = encodeCall(registry, "registerProvider", [ref, wallet, actionId]);
    const actionDomain = bytes32From("FOXISM:ACTION:V1");
    const expectedDigest = keccak(Buffer.concat([
      Buffer.from(actionDomain.slice(2), "hex"),
      Buffer.from(deploymentId.slice(2), "hex"),
      Buffer.from(staticWord("address", deployed.GPURegistry.address), "hex"),
      Buffer.from(staticWord("bytes4", selector(register)), "hex"),
      Buffer.from(staticWord("bytes32", ref), "hex"),
      Buffer.from(staticWord("address", wallet), "hex"),
    ]));
    const registration = await send(roleHolders["GPURegistry:REGISTRAR_ROLE"].address, deployed.GPURegistry.address, callData, child);
    assert.equal(lower(await call(deployed.GPURegistry.address, registry, "actionDigestOf", [actionId])), lower(expectedDigest));
    const event = findAbi(registry, "event", "ProviderRegistered");
    const eventTopic = keccak(Buffer.from(signature(event), "utf8"));
    const log = registration.receipt.logs.find((item) => lower(item.topics[0]) === lower(eventTopic));
    assert.ok(log, "registration event must be in the receipt");
    assert.equal(lower(log.topics[1]), lower(ref));
    assert.equal(lower(log.topics[2].slice(-40)), lower(wallet).slice(2));
    assert.equal(lower(log.topics[3]), lower(actionId));
    assert.equal(lower("0x" + log.data.slice(-64)), lower(expectedDigest));
    const registeredBlock = await rpc("eth_getBlockByHash", [registration.receipt.blockHash, false]);
    assert.ok(registeredBlock, "mined receipt block exists before revert");
    const reverted = await rpc("evm_revert", [beforeReorgSnapshot]);
    assert.equal(reverted, true, "snapshot reversion must succeed");
    assert.equal(await rpc("eth_getTransactionReceipt", [registration.txHash]), null, "reorged receipt must disappear");
    const canonicalAfterRevert = await rpc("eth_getBlockByNumber", [registration.receipt.blockNumber, false]);
    assert.ok(
      canonicalAfterRevert === null || lower(canonicalAfterRevert.hash) !== lower(registration.receipt.blockHash),
      "reorged block must no longer be canonical",
    );
    const orphanBlockLookup = await rpc("eth_getBlockByHash", [registration.receipt.blockHash, false]);
    assert.equal(lower(await call(deployed.GPURegistry.address, registry, "actionDigestOf", [actionId])), zero32, "reorged state must disappear");

    const reset = await rpc("anvil_reset", []);
    // Foundry exposes anvil_reset as Result<()>; JSON-RPC encodes unit as null.
    assert.equal(reset, null, "Anvil reset must return the unit result");
    for (const name of Object.keys(artifacts)) {
      assert.equal(await rpc("eth_getCode", [deployed[name].address, "latest"]), "0x", name + " must disappear after chain reset");
    }

    const manifestBlockers = [];
    if (!freezeRecordIsFrozen) manifestBlockers.push("C_ABI_NOT_FROZEN");
    if (anvilProfile.missingImplementations.includes("JobEscrow")) manifestBlockers.push("STALE_PROFILE_INVENTORY");
    const manifestValidation = manifestBlockers.length
      ? "BLOCKED_" + manifestBlockers.join("_AND_") + "; no verified four-contract manifest produced"
      : "NOT_ESTABLISHED_BY_THIS_RUNNER; no verified four-contract manifest produced";
    const profileMatchesAuthoritativeFreezePin = freezeRecordIsFrozen
      && anvilProfile.cabi.status === "FROZEN"
      && anvilProfile.cabi.revision === CABI_PROFILE_PIN.revision
      && anvilProfile.cabi.tree === CABI_PROFILE_PIN.tree;
    const effectiveDeploymentAllowed = anvilProfile.deploymentAllowed === true
      && freezeRecordIsFrozen
      && anvilProfile.missingImplementations.length === 0;

    const report = {
      result: "FOUR_CONTRACTS_VERIFIED_LOCALLY",
      source,
      chainId: Number(BigInt(chainId)),
      deploymentId,
      observedBlock: { number: Number(BigInt(current.number)), hash: lower(current.hash) },
      finality: "NOT_ESTABLISHED",
      manifestValidation,
      cAbiFreeze: {
        authoritativeStatus: authoritativeCabiStatus,
        profileDeclaredStatus: anvilProfile.cabi.status,
        profilePinRevision: anvilProfile.cabi.revision,
        profilePinTree: anvilProfile.cabi.tree,
        statusConsistentWithStaticRecord: profileMatchesAuthoritativeFreezePin,
        staticRecordStatus: freezeRecordStatus,
        packageSourceRevision: cabiBundle.source.revision,
        packageSourceStatusMetadata: cabiBundle.source.status,
        frozenReferenceFilesVerified,
        packagedArtifactFilesVerified,
      },
      aRpcProvenance: {
        anvilProfileStatus: anvilProfile.cabi.status,
        anvilProfileRevision: anvilProfile.cabi.revision,
        profileMatchesAuthoritativeFreezePin,
        artifactBlobTablesVerified: true,
        missingImplementations: anvilProfile.missingImplementations,
        deploymentAllowedByProfile: effectiveDeploymentAllowed,
      },
      contracts: Object.fromEntries(Object.keys(artifacts).map((name) => [
        name,
        {
          ...artifactRecord(name, artifacts[name], deployed[name], source),
          getters: Object.fromEntries(Object.entries(getters[name]).map(([key, value]) => [key, typeof value === "bigint" ? value.toString() : value])),
        },
      ])),
      roleHolders,
      resetAndReorg: {
        stateChangedBeforeSnapshotRevert: true,
        receiptRemoved: true,
        blockNoLongerCanonical: true,
        orphanBlockLookupAvailable: orphanBlockLookup !== null,
        actionDigestCleared: true,
        chainResetRemovedAllFourDeployments: true,
      },
      missingContract: null,
      deploymentAllowed: false,
    };
    // Regression guard: a profile pin cannot overrule the authoritative freeze record.
    assert.equal(
      report.cAbiFreeze.authoritativeStatus === "FROZEN",
      /^Status:\s*\*\*FROZEN\*\*/m.test(report.cAbiFreeze.staticRecordStatus),
      "reported C-ABI freeze state must come from FREEZE_RECORD",
    );
    if (report.cAbiFreeze.authoritativeStatus !== "FROZEN") {
      assert.equal(report.aRpcProvenance.profileMatchesAuthoritativeFreezePin, false);
      assert.equal(report.aRpcProvenance.deploymentAllowedByProfile, false);
      assert.match(report.manifestValidation, /C_ABI_NOT_FROZEN/);
    }

    const output = new URL("out/a02a-anvil-evidence.json", root);
    mkdirSync(new URL("out/", root), { recursive: true });
    writeFileSync(output, JSON.stringify(report, null, 2) + "\n", "utf8");
    console.log(JSON.stringify(report, null, 2));
  } finally {
    if (child.exitCode === null) {
      child.kill("SIGTERM");
      await Promise.race([new Promise((resolve) => child.once("exit", resolve)), delay(3000)]);
      if (child.exitCode === null) child.kill("SIGKILL");
    }
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});