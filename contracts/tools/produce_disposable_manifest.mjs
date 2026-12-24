// Producer of a SYNTHETIC DISPOSABLE Anvil deployment manifest (TV3 D2, DEC-P3-TV3-CACC-MANIFEST-02 section 4).
//
// This is NOT a real, release or production manifest. It deploys the four pinned C-ABI contracts to a disposable
// local Anvil that the operator started, and records only what was observed on that chain. The output is the frozen
// C-ABI manifest shape (manifestClass "anvil-verification", chain 31337); the schema and the semantic rules stay the
// authority of backend/src/gpu_marketplace/common/a_rpc_manifest.py. Validation is done by
// backend/src/gpu_marketplace/common/a_rpc_disposable_manifest.py, which re-reads the chain.
//
// No key material is read, written or embedded: Anvil's unlocked accounts send the transactions through
// eth_sendTransaction. Addresses come from eth_accounts, never from this file.
//
// Usage (start Anvil yourself, on a free port, and stop it when done):
//   anvil --host 127.0.0.1 --port 18545 --chain-id 31337 --hardfork cancun --accounts 10 --balance 10000 \
//         --mnemonic "test test test test test test test test test test test junk"
//   node tools/produce_disposable_manifest.mjs --rpc-url http://127.0.0.1:18545 --out-dir <empty-or-existing-dir>
import { createHash, randomBytes } from "node:crypto";
import { execFileSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync, appendFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";
import { pathToFileURL } from "node:url";
import { resolve } from "node:path";
import { keccak_256 } from "@noble/hashes/sha3.js";

export const PRODUCER_VERSION = "disposable-manifest-producer-1";
export const DEPLOYMENT_ID_DOMAIN = "FOXISM:DISPOSABLE-DEPLOYMENT:V1";
export const CLASSIFICATION = "SYNTHETIC_DISPOSABLE_NOT_REAL_NOT_PRODUCTION";

const CONTRACTS_ROOT = new URL("../", import.meta.url);
const REPO_ROOT = new URL("../../", import.meta.url);
const TEST_GAS = "0x1c9c380"; // disposable Anvil cap only; not a production gas parameter
const NAMES = ["ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor"];
const ZERO32 = "0x" + "00".repeat(32);

// Role matrix of C-ABI MANIFEST_SEMANTICS.md section 3.1. Lane names are the nonce lanes of the sending roles.
const SERVICE_ROLES = [
  { role: "FAUCET_MINTER_ROLE", contract: "ComputeToken", lane: "faucet-lane" },
  { role: "REGISTRAR_ROLE", contract: "GPURegistry", lane: "registry-lane" },
  { role: "QUOTE_SIGNER_ROLE", contract: "JobEscrow" },
  { role: "BINDER_ROLE", contract: "JobEscrow", lane: "binder-lane" },
  { role: "SETTLEMENT_ROLE", contract: "JobEscrow", lane: "settlement-lane" },
  { role: "PAUSER_ROLE", contract: "JobEscrow", lane: "pauser-lane" },
  { role: "ANCHOR_PUBLISHER_ROLE", contract: "ResultAnchor", lane: "anchor-lane" },
];

const keccak = (bytes) => "0x" + Buffer.from(keccak_256(bytes)).toString("hex");
const lower = (value) => String(value).toLowerCase();
const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");
const readJson = (base, path) => JSON.parse(readFileSync(new URL(path, base), "utf8"));
const fail = (message) => { throw new Error(message); };
const ensure = (condition, message) => { if (!condition) fail(message); };

// ---- JSON-RPC (unsigned, loopback only) -----------------------------------------------------------------------
function makeRpc(rpcUrl) {
  const parsed = new URL(rpcUrl);
  ensure(parsed.protocol === "http:" && ["127.0.0.1", "localhost", "[::1]"].includes(parsed.hostname),
    "producer attaches to a loopback HTTP Anvil only (no public chain, no remote endpoint)");
  ensure(!parsed.username && !parsed.password, "RPC URL must not carry credentials");
  let id = 0;
  return async (method, params = []) => {
    const response = await fetch(rpcUrl, {
      redirect: "error",
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ jsonrpc: "2.0", id: ++id, method, params }),
      signal: AbortSignal.timeout(5000),
    });
    ensure(response.status === 200, "RPC HTTP status " + response.status);
    const payload = await response.json();
    ensure(payload.jsonrpc === "2.0" && payload.id === id, "RPC envelope mismatch");
    if (payload.error) fail(method + " failed: " + JSON.stringify(payload.error));
    return payload.result;
  };
}

// ---- minimal ABI helpers (static types and string only; enough for the four pinned constructors/getters) ------
const typeOf = (p) => (p.type.startsWith("tuple") ? `(${p.components.map(typeOf).join(",")})${p.type.slice(5)}` : p.type);
const signatureOf = (entry) => `${entry.name}(${(entry.inputs || []).map(typeOf).join(",")})`;
const selectorOf = (entry) => "0x" + Buffer.from(keccak_256(Buffer.from(signatureOf(entry), "utf8"))).subarray(0, 4).toString("hex");

function uintWord(value, bits = 256) {
  const number = BigInt(value);
  ensure(number >= 0n && number < (1n << BigInt(bits)), "integer does not fit uint" + bits);
  return number.toString(16).padStart(64, "0");
}

function staticWord(type, value) {
  if (type === "bytes32") { ensure(/^0x[0-9a-fA-F]{64}$/.test(value), "bad bytes32"); return value.slice(2).toLowerCase(); }
  if (type === "address") { ensure(/^0x[0-9a-fA-F]{40}$/.test(value), "bad address"); return value.slice(2).toLowerCase().padStart(64, "0"); }
  const integer = /^uint([0-9]*)$/.exec(type);
  if (integer) return uintWord(value, Number(integer[1] || "256"));
  fail("unsupported ABI type " + type);
}

function encodeArgs(inputs, values) {
  ensure(inputs.length === values.length, "argument count mismatch");
  const head = [];
  const tail = [];
  let tailBytes = 0;
  inputs.forEach((input, index) => {
    if (input.type === "string") {
      const bytes = Buffer.from(values[index], "utf8");
      const encoded = uintWord(bytes.length) + bytes.toString("hex").padEnd(Math.ceil(bytes.length / 32) * 64, "0");
      head.push(uintWord(inputs.length * 32 + tailBytes));
      tail.push(encoded);
      tailBytes += encoded.length / 2;
    } else {
      head.push(staticWord(input.type, values[index]));
    }
  });
  return head.join("") + tail.join("");
}

function decodeWord(type, word) {
  if (type === "address") return "0x" + word.slice(24);
  if (type === "bytes32") return "0x" + word;
  if (type === "bool") return BigInt("0x" + word) === 1n;
  if (/^uint[0-9]*$/.test(type)) return BigInt("0x" + word);
  fail("unsupported ABI output type " + type);
}

function decodeOutputs(raw, outputs) {
  const hex = raw.slice(2);
  if (outputs.length === 1 && outputs[0].type === "string") {
    const offset = Number(BigInt("0x" + hex.slice(0, 64))) * 2;
    const length = Number(BigInt("0x" + hex.slice(offset, offset + 64)));
    return Buffer.from(hex.slice(offset + 64, offset + 64 + length * 2), "hex").toString("utf8");
  }
  const values = outputs.map((o, i) => decodeWord(o.type, hex.slice(i * 64, (i + 1) * 64)));
  return values.length === 1 ? values[0] : values;
}

// ---- artifact handling -----------------------------------------------------------------------------------------
const canon = (v) => Array.isArray(v) ? `[${v.map(canon).join(",")}]`
  : v && typeof v === "object"
    ? `{${Object.keys(v).sort().filter((k) => k !== "internalType").map((k) => `${JSON.stringify(k)}:${canon(v[k])}`).join(",")}}`
    : JSON.stringify(v);

function callableAbiSha256(abi) {
  const entries = abi.filter((e) => e.type !== "constructor");
  ensure(entries.every((e) => ["function", "event", "error"].includes(e.type)), "ABI carries a forbidden entry");
  const key = (e) => `${e.type} ${e.name}(${e.inputs.map(typeOf).join(",")})`;
  entries.sort((a, b) => (key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0));
  return "0x" + sha256(Buffer.from(canon(entries), "utf8"));
}

function zeroImmutables(hex, references) {
  const bytes = Buffer.from(hex.replace(/^0x/, ""), "hex");
  for (const slots of Object.values(references || {})) for (const s of slots) bytes.fill(0, s.start, s.start + s.length);
  return bytes;
}

function loadPinnedArtifacts() {
  const pin = readJson(CONTRACTS_ROOT, "test/fixtures/c-abi/pin.json");
  const signatures = readJson(CONTRACTS_ROOT, "test/fixtures/c-abi/signatures.json");
  const lock = readJson(CONTRACTS_ROOT, "package-lock.json").packages["node_modules/@openzeppelin/contracts"];
  const installed = readJson(CONTRACTS_ROOT, "node_modules/@openzeppelin/contracts/package.json").version;
  ensure(lock.version === pin.openzeppelin.version && lock.integrity === pin.openzeppelin.npmIntegrity
    && installed === pin.openzeppelin.version, "OpenZeppelin is not the pinned release");
  const artifacts = {};
  for (const name of NAMES) {
    const path = `out/${name}.sol/${name}.json`;
    ensure(existsSync(new URL(path, CONTRACTS_ROOT)), `missing forge artifact ${path}; run forge build first`);
    const raw = readFileSync(new URL(path, CONTRACTS_ROOT));
    const artifact = JSON.parse(raw.toString("utf8"));
    const abiSha256 = callableAbiSha256(artifact.abi);
    ensure(abiSha256 === signatures.contracts[name].abiSha256, `${name} compiled ABI differs from the pinned C-ABI`);
    const { compiler, settings } = artifact.metadata;
    ensure(compiler.version === pin.compiler.longVersion, `${name} compiler differs from the pin`);
    ensure(settings.evmVersion === pin.compiler.settings.evmVersion
      && settings.optimizer.enabled === pin.compiler.settings.optimizer.enabled
      && settings.optimizer.runs === pin.compiler.settings.optimizer.runs
      && Boolean(settings.viaIR) === pin.compiler.settings.viaIR
      && settings.metadata.bytecodeHash === pin.compiler.settings.metadata.bytecodeHash, `${name} settings differ from the pin`);
    const creation = artifact.bytecode.object.replace(/^0x/, "");
    ensure(/^[0-9a-fA-F]+$/.test(creation), `${name} creation bytecode must be fully linked`);
    artifacts[name] = {
      artifact,
      abiSha256,
      artifactSha256: sha256(raw),
      compiledRuntimeKeccak256: keccak(zeroImmutables(artifact.deployedBytecode.object, artifact.deployedBytecode.immutableReferences)),
      compiler: {
        name: "solc",
        version: compiler.version,
        evmVersion: settings.evmVersion,
        optimizer: { enabled: settings.optimizer.enabled, runs: settings.optimizer.runs },
        viaIR: Boolean(settings.viaIR),
        metadataBytecodeHash: settings.metadata.bytecodeHash,
      },
    };
  }
  return { pin, artifacts };
}

// ---- deployment id ---------------------------------------------------------------------------------------------
// deploymentId = keccak256( domain || chainId || genesisHash || headHash || headNumber || nonce16 || unixMs )
//   genesisHash   changes whenever Anvil is restarted or reset (the genesis block carries its start timestamp);
//   headHash      pins the chain state the id was derived on;
//   nonce16       128 bits from the OS CSPRNG, fresh for every run, so two runs on the same state still differ;
//   unixMs        the observed wall clock of the run.
// It cannot repeat except by a 2^-128 CSPRNG collision, and the producer additionally refuses an id already in the
// ledger. Addresses are deliberately NOT inputs: a restarted Anvil gives the same deployer nonce and thus the same
// contract addresses, which is exactly why they cannot identify a deployment.
export function deriveDeploymentId({ chainId, genesisHash, headHash, headNumber, nonceHex, unixMs }) {
  const parts = [
    Buffer.from(DEPLOYMENT_ID_DOMAIN, "utf8"),
    Buffer.from(uintWord(chainId), "hex"),
    Buffer.from(genesisHash.slice(2), "hex"),
    Buffer.from(headHash.slice(2), "hex"),
    Buffer.from(uintWord(headNumber), "hex"),
    Buffer.from(nonceHex.replace(/^0x/, ""), "hex"),
    Buffer.from(uintWord(unixMs, 64), "hex").subarray(24), // uint64, 8 bytes
  ];
  return keccak(Buffer.concat(parts));
}

function domainSeparator(name, version, chainId, address) {
  const typeHash = keccak_256(Buffer.from("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)", "utf8"));
  return keccak(Buffer.concat([
    Buffer.from(typeHash),
    Buffer.from(keccak_256(Buffer.from(name, "utf8"))),
    Buffer.from(keccak_256(Buffer.from(version, "utf8"))),
    Buffer.from(uintWord(chainId), "hex"),
    Buffer.from(uintWord(0n), "hex").subarray(0, 12),
    Buffer.from(address.slice(2), "hex"),
  ]));
}

// ---- main producer ---------------------------------------------------------------------------------------------
export async function produceDisposableManifest({ rpcUrl, outDir, now = () => new Date() }) {
  ensure(typeof outDir === "string" && outDir.length > 0, "--out-dir is required");
  const rpc = makeRpc(rpcUrl);
  const fixture = readJson(REPO_ROOT, "backend/tests/fixtures/a02a/manifest_fixture_anvil.json");
  const { pin, artifacts } = loadPinnedArtifacts();

  const sourceStatus = execFileSync("git", ["status", "--porcelain", "--", "contracts/src", "contracts/foundry.toml",
    "contracts/package-lock.json", "contracts/test/fixtures/c-abi"], { cwd: REPO_ROOT, encoding: "utf8" }).trim();
  ensure(sourceStatus === "", "contract sources are not committed; sourceCommit would not describe the deployed build");
  const sourceCommit = execFileSync("git", ["rev-parse", "HEAD"], { cwd: REPO_ROOT, encoding: "utf8" }).trim();
  ensure(/^[0-9a-f]{40}$/.test(sourceCommit), "source commit is not a 40-hex revision");
  let forgeVersion = null;
  try { forgeVersion = execFileSync("forge", ["--version"], { encoding: "utf8" }).split("\n").slice(0, 2).join(" ").trim(); } catch { /* recorded as null */ }

  // Chain observation: the real chain id, never assumed.
  const chainId = Number(BigInt(await rpc("eth_chainId")));
  ensure(chainId === 31337, `refusing chain id ${chainId}: a disposable manifest is for local Anvil 31337 only`);
  const clientVersion = await rpc("web3_clientVersion");
  ensure(/anvil/i.test(clientVersion), "endpoint is not an Anvil node");
  const genesis = await rpc("eth_getBlockByNumber", ["0x0", false]);
  const head = await rpc("eth_getBlockByNumber", ["latest", false]);
  const accounts = (await rpc("eth_accounts")).map(lower);
  ensure(accounts.length >= 10 && new Set(accounts).size === accounts.length, "need 10 distinct unlocked disposable accounts");
  const [deployer, governance] = [accounts[0], accounts[9]];
  const holders = SERVICE_ROLES.map((_, i) => accounts[i + 1]);

  // Ledger: a deploymentId can be used once.
  mkdirSync(outDir, { recursive: true });
  const ledgerPath = resolve(outDir, "deployment-ledger.jsonl");
  const ledger = existsSync(ledgerPath) ? readFileSync(ledgerPath, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l)) : [];
  const nonceHex = "0x" + randomBytes(16).toString("hex");
  const startedMs = BigInt(Date.now());
  const deploymentId = deriveDeploymentId({
    chainId, genesisHash: genesis.hash, headHash: head.hash, headNumber: BigInt(head.number), nonceHex, unixMs: startedMs,
  });
  ensure(deploymentId !== ZERO32, "deploymentId must be nonzero");
  ensure(!ledger.some((entry) => entry.deploymentId === deploymentId), "deploymentId already recorded in the ledger");

  async function waitReceipt(txHash) {
    for (let attempt = 0; attempt < 200; attempt++) {
      const receipt = await rpc("eth_getTransactionReceipt", [txHash]);
      if (receipt) return receipt;
      await delay(25);
    }
    return fail("timed out waiting for receipt " + txHash);
  }

  async function call(address, name, art, args = []) {
    const entry = art.artifact.abi.find((e) => e.type === "function" && e.name === name);
    ensure(entry, "missing ABI function " + name);
    const result = await rpc("eth_call", [{ to: address, data: selectorOf(entry) + encodeArgs(entry.inputs, args) }, "latest"]);
    return decodeOutputs(result, entry.outputs);
  }

  async function send(from, to, data) {
    const txHash = await rpc("eth_sendTransaction", [{ from, to, data, gas: TEST_GAS }]);
    const receipt = await waitReceipt(txHash);
    ensure(receipt.status === "0x1", "transaction reverted: " + txHash);
    return { txHash, receipt };
  }

  const delaySeconds = fixture.contracts.ComputeToken.provenance.constructorArgs.initialAdminDelay;
  const { token: tokenCfg, faucet: faucetCfg, escrow: escrowCfg } = fixture.config;
  const common = { deploymentId_: deploymentId, initialAdminDelay: delaySeconds, initialGovernance: governance };
  const deployed = {};

  async function deploy(name, values) {
    const art = artifacts[name];
    const ctor = art.artifact.abi.find((e) => e.type === "constructor");
    const args = ctor.inputs.map((input) => {
      ensure(Object.hasOwn(values, input.name), `no value for ${name} constructor input ${input.name}`);
      return values[input.name];
    });
    const data = "0x" + art.artifact.bytecode.object.replace(/^0x/, "") + encodeArgs(ctor.inputs, args);
    const txHash = await rpc("eth_sendTransaction", [{ from: deployer, data, gas: TEST_GAS }]);
    const receipt = await waitReceipt(txHash);
    ensure(receipt.status === "0x1" && /^0x[0-9a-fA-F]{40}$/.test(receipt.contractAddress || ""), `${name} deployment failed`);
    const address = lower(receipt.contractAddress);
    const code = await rpc("eth_getCode", [address, "latest"]);
    ensure(code !== "0x", `${name} has no code after deployment`);
    const expected = zeroImmutables(art.artifact.deployedBytecode.object, art.artifact.deployedBytecode.immutableReferences);
    const actual = zeroImmutables(code, art.artifact.deployedBytecode.immutableReferences);
    ensure(Buffer.compare(expected, actual) === 0, `${name} on-chain runtime differs from the compiled artifact`);
    deployed[name] = {
      address, txHash, receipt, code,
      args: Object.fromEntries(ctor.inputs.map((input, i) => [input.name, args[i]])),
    };
  }

  await deploy("ComputeToken", {
    name_: tokenCfg.name, symbol_: tokenCfg.symbol, decimals_: tokenCfg.decimals, cap_: tokenCfg.supplyCapBaseUnits,
    claimAmount_: faucetCfg.claimAmountBaseUnits, dailyCap_: faucetCfg.dailyCapBaseUnits, ...common,
  });
  await deploy("GPURegistry", { ...common });
  await deploy("ResultAnchor", { ...common });
  await deploy("JobEscrow", {
    token_: deployed.ComputeToken.address, registry_: deployed.GPURegistry.address, maxQuoteTtl_: escrowCfg.maxQuoteTtlSeconds, ...common,
  });

  // Role grants by the governance account (the deployer never holds a role).
  const grants = [];
  for (let i = 0; i < SERVICE_ROLES.length; i++) {
    const { role, contract } = SERVICE_ROLES[i];
    const art = artifacts[contract];
    const roleId = await call(deployed[contract].address, role, art);
    const grantEntry = art.artifact.abi.find((e) => e.type === "function" && e.name === "grantRole");
    const grant = await send(governance, deployed[contract].address,
      selectorOf(grantEntry) + encodeArgs(grantEntry.inputs, [roleId, holders[i]]));
    grants.push({ contract, role, holder: holders[i], txHash: grant.txHash, blockNumber: Number(BigInt(grant.receipt.blockNumber)) });
  }

  // Read everything back from the chain; the manifest is built from these observations only.
  const readbackBlock = await rpc("eth_getBlockByNumber", ["latest", false]);
  const governanceState = {};
  const roleReadback = {};
  for (const name of NAMES) {
    const art = artifacts[name];
    const addr = deployed[name].address;
    const [pendingNew, pendingSchedule] = await call(addr, "pendingDefaultAdmin", art);
    const [delayNew, delaySchedule] = await call(addr, "pendingDefaultAdminDelay", art);
    governanceState[name] = {
      defaultAdmin: lower(await call(addr, "defaultAdmin", art)),
      pendingDefaultAdmin: pendingSchedule === 0n ? null : { newAdmin: lower(pendingNew), acceptSchedule: Number(pendingSchedule) },
      defaultAdminDelaySeconds: Number(await call(addr, "defaultAdminDelay", art)),
      pendingDefaultAdminDelay: delaySchedule === 0n ? null : { newDelaySeconds: Number(delayNew), effectSchedule: Number(delaySchedule) },
    };
    ensure(await call(addr, "deploymentId", art) === deploymentId, `${name} deploymentId getter differs`);
    // AccessControl cannot list members: hasRole is read for every disposable account.
    const roles = [{ role: "DEFAULT_ADMIN_ROLE", id: ZERO32 }];
    for (const row of SERVICE_ROLES.filter((r) => r.contract === name)) roles.push({ role: row.role, id: await call(addr, row.role, art) });
    roleReadback[name] = {};
    for (const { role, id } of roles) {
      roleReadback[name][role] = [];
      for (const account of accounts) if (await call(addr, "hasRole", art, [id, account])) roleReadback[name][role].push(account);
    }
  }
  const token = deployed.ComputeToken;
  const escrow = deployed.JobEscrow;
  const getters = {
    name: await call(token.address, "name", artifacts.ComputeToken),
    symbol: await call(token.address, "symbol", artifacts.ComputeToken),
    decimals: Number(await call(token.address, "decimals", artifacts.ComputeToken)),
    cap: (await call(token.address, "cap", artifacts.ComputeToken)).toString(),
    claimAmount: (await call(token.address, "claimAmount", artifacts.ComputeToken)).toString(),
    dailyCap: (await call(token.address, "dailyCap", artifacts.ComputeToken)).toString(),
    escrowToken: lower(await call(escrow.address, "token", artifacts.JobEscrow)),
    escrowRegistry: lower(await call(escrow.address, "registry", artifacts.JobEscrow)),
    maxQuoteTtl: Number(await call(escrow.address, "maxQuoteTtl", artifacts.JobEscrow)),
    quoteTypeHash: await call(escrow.address, "quoteTypeHash", artifacts.JobEscrow),
    schemeVersion: Number(await call(deployed.ResultAnchor.address, "supportedSchemeVersion", artifacts.ResultAnchor)),
  };
  // Observed values must equal what was deployed.
  ensure(getters.name === tokenCfg.name && getters.symbol === tokenCfg.symbol && getters.decimals === tokenCfg.decimals
    && getters.cap === tokenCfg.supplyCapBaseUnits && getters.claimAmount === faucetCfg.claimAmountBaseUnits
    && getters.dailyCap === faucetCfg.dailyCapBaseUnits && getters.escrowToken === token.address
    && getters.escrowRegistry === deployed.GPURegistry.address && getters.maxQuoteTtl === escrowCfg.maxQuoteTtlSeconds,
    "token/escrow getters differ from the deployed constructor inputs");
  for (const name of NAMES) {
    ensure(governanceState[name].defaultAdmin === governance && governanceState[name].pendingDefaultAdmin === null
      && governanceState[name].pendingDefaultAdminDelay === null && governanceState[name].defaultAdminDelaySeconds === delaySeconds,
    `${name} governance state is not the initial one`);
    ensure(JSON.stringify(roleReadback[name].DEFAULT_ADMIN_ROLE) === JSON.stringify([governance]), `${name} admin membership drifted`);
    ensure(!roleReadback[name].DEFAULT_ADMIN_ROLE.includes(deployer), `${name}: deployer holds a role`);
  }
  SERVICE_ROLES.forEach((row, i) => ensure(
    JSON.stringify(roleReadback[row.contract][row.role]) === JSON.stringify([holders[i]]), `${row.contract}.${row.role} readback differs`));
  const separator = domainSeparator("Foxism Job Escrow", "1", chainId, escrow.address);

  const contracts = {};
  for (const name of NAMES) {
    const art = artifacts[name];
    const d = deployed[name];
    const constructorArgs = {
      deploymentId_: d.args.deploymentId_,
      initialAdminDelay: Number(d.args.initialAdminDelay),
      initialGovernance: lower(d.args.initialGovernance),
    };
    contracts[name] = {
      address: d.address,
      version: "disposable-anvil-1",
      ...(name === "ComputeToken" ? { reused: false } : {}),
      provenance: {
        sourceCommit,
        build: {
          compiler: art.compiler,
          dependencies: [{ name: "openzeppelin-contracts", version: pin.openzeppelin.version, commit: pin.openzeppelin.gitCommit }],
          abiSha256: art.abiSha256,
          runtimeBytecodeKeccak256: keccak(Buffer.from(d.code.slice(2), "hex")),
        },
        deployer: { address: deployer, rolesRenounced: true },
        constructorArgs,
        deployTxHash: d.txHash,
        deployBlock: Number(BigInt(d.receipt.blockNumber)),
      },
      governanceState: governanceState[name],
    };
  }
  const roles = NAMES.map((name) => ({ role: "DEFAULT_ADMIN_ROLE", contract: name, holder: governance, holderKind: "eoa" }));
  SERVICE_ROLES.forEach((row, i) => roles.push({
    role: row.role, contract: row.contract, holder: holders[i], holderKind: "eoa", ...(row.lane ? { lane: row.lane } : {}),
  }));

  const createdAt = now().toISOString().replace(/\.\d+Z$/, "Z");
  const manifest = {
    manifestVersion: 1,
    revision: 1,
    manifestClass: "anvil-verification",
    deploymentId,
    previousDeploymentId: null,
    environment: "anvil",
    chainId,
    createdAt,
    governance: { kind: "eoa", address: governance },
    contracts,
    config: {
      token: { name: getters.name, symbol: getters.symbol, decimals: getters.decimals, supplyCapBaseUnits: getters.cap },
      faucet: {
        claimAmountBaseUnits: getters.claimAmount, dailyCapBaseUnits: getters.dailyCap,
        backendCooldownSeconds: faucetCfg.backendCooldownSeconds,
      },
      escrow: { token: getters.escrowToken, registry: getters.escrowRegistry, maxQuoteTtlSeconds: getters.maxQuoteTtl },
    },
    eip712: { name: "Foxism Job Escrow", version: "1", domainSeparator: separator, quoteTypeHash: getters.quoteTypeHash },
    commitment: {
      domain: fixture.commitment.domain, schemeVersion: getters.schemeVersion,
      anchorContract: deployed.ResultAnchor.address, deploymentId,
    },
    roles,
    quoteSigners: { outgoing: [], retired: [] },
    governanceChanges: [],
  };

  // Immutable, versioned files: written once ("wx"), then made read-only.
  const stem = `disposable-anvil-manifest.${deploymentId.slice(2, 18)}.r1`;
  const manifestPath = resolve(outDir, `${stem}.json`);
  const evidencePath = resolve(outDir, `${stem}.evidence.json`);
  const manifestBytes = Buffer.from(JSON.stringify(manifest, null, 2) + "\n", "utf8");
  const manifestFileSha256 = sha256(manifestBytes);
  const evidence = {
    evidenceVersion: 1,
    classification: CLASSIFICATION,
    notice: "Synthetic disposable Anvil deployment. Not a real, release or production manifest; never promote it.",
    producer: PRODUCER_VERSION,
    manifestFile: `${stem}.json`,
    manifestFileSha256,
    deploymentId,
    deploymentIdDerivation: {
      domain: DEPLOYMENT_ID_DOMAIN,
      chainId,
      genesisHash: lower(genesis.hash),
      headHash: lower(head.hash),
      headNumber: Number(BigInt(head.number)),
      nonce: nonceHex,
      unixMs: Number(startedMs),
    },
    chain: { clientVersion, genesisHash: lower(genesis.hash), genesisTimestamp: Number(BigInt(genesis.timestamp)) },
    toolchain: { forge: forgeVersion, pinnedCompiler: pin.compiler.longVersion, openzeppelin: pin.openzeppelin.version },
    accounts: { deployer, governance, serviceHolders: Object.fromEntries(SERVICE_ROLES.map((r, i) => [`${r.contract}:${r.role}`, holders[i]])) },
    contracts: Object.fromEntries(NAMES.map((name) => [name, {
      address: deployed[name].address,
      artifactSha256: artifacts[name].artifactSha256,
      compiledRuntimeKeccak256OutsideImmutables: artifacts[name].compiledRuntimeKeccak256,
      onChainRuntimeKeccak256: contracts[name].provenance.build.runtimeBytecodeKeccak256,
      deployTxHash: deployed[name].txHash,
      deployBlock: Number(BigInt(deployed[name].receipt.blockNumber)),
      deployBlockHash: lower(deployed[name].receipt.blockHash),
    }])),
    roleGrants: grants,
    readback: { blockNumber: Number(BigInt(readbackBlock.number)), blockHash: lower(readbackBlock.hash), roleMembers: roleReadback, governanceState },
  };
  const evidenceBytes = Buffer.from(JSON.stringify(evidence, null, 2) + "\n", "utf8");
  writeFileSync(manifestPath, manifestBytes, { flag: "wx", mode: 0o444 });
  writeFileSync(evidencePath, evidenceBytes, { flag: "wx", mode: 0o444 });
  for (const path of [manifestPath, evidencePath]) chmodSync(path, 0o444);
  appendFileSync(ledgerPath, JSON.stringify({
    deploymentId, manifestFile: `${stem}.json`, manifestFileSha256, evidenceFile: `${stem}.evidence.json`,
    evidenceFileSha256: sha256(evidenceBytes), genesisHash: lower(genesis.hash),
  }) + "\n");
  return { manifestPath, evidencePath, ledgerPath, deploymentId, manifestFileSha256 };
}

function parseArgs(argv) {
  const options = {};
  for (let i = 0; i < argv.length; i += 2) {
    const flag = argv[i];
    ensure(["--rpc-url", "--out-dir"].includes(flag) && argv[i + 1], `unknown or incomplete option ${flag}`);
    options[flag === "--rpc-url" ? "rpcUrl" : "outDir"] = argv[i + 1];
  }
  ensure(options.rpcUrl && options.outDir, "usage: produce_disposable_manifest.mjs --rpc-url <loopback Anvil URL> --out-dir <dir>");
  return options;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  produceDisposableManifest(parseArgs(process.argv.slice(2)))
    .then((result) => { console.log(JSON.stringify(result, null, 2)); })
    .catch((error) => { console.error("PRODUCER_FAILED: " + error.message); process.exit(1); });
}
