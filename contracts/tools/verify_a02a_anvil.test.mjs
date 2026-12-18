import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { createServer } from "node:http";
import { test } from "node:test";
import { withOwnedAnvil } from "./owned_anvil.mjs";

function fakeChild() {
  const child = new EventEmitter();
  child.stdout = new PassThrough();
  child.stderr = new PassThrough();
  child.exitCode = null;
  child.killed = false;
  child.signals = [];
  child.kill = (signal) => {
    child.killed = true;
    child.signals.push(signal);
    queueMicrotask(() => {
      if (child.exitCode === null) {
        child.exitCode = signal === "SIGKILL" ? 137 : 0;
        child.emit("exit", child.exitCode, signal);
      }
    });
    return true;
  };
  return child;
}

function startJsonRpcStub() {
  const seen = [];
  const server = createServer(async (request, response) => {
    let raw = "";
    for await (const chunk of request) raw += chunk;
    const payload = JSON.parse(raw);
    seen.push(payload.method);
    response.writeHead(200, { "content-type": "application/json" });
    response.end(JSON.stringify({
      jsonrpc: "2.0", id: payload.id,
      ...(payload.method === "eth_chainId"
        ? { result: "0x7a69" }
        : { result: null }),
    }));
  });
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => resolve({
      server, port: server.address().port, seen,
    }));
  });
}

async function stubRpc(port, method) {
  const response = await fetch(`http://127.0.0.1:${port}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params: [] }),
  });
  return response.json();
}

test("occupied loopback RPC reporting chain 31337 is never accepted or mutated", async (t) => {
  const stub = await startJsonRpcStub();
  t.after(() => new Promise((resolve) => stub.server.close(resolve)));
  assert.equal((await stubRpc(stub.port, "eth_chainId")).result, "0x7a69");

  const child = fakeChild();
  const spawnImpl = (_command, args) => {
    assert.equal(args[args.indexOf("--port") + 1], String(stub.port));
    setImmediate(() => {
      const error = Object.assign(new Error("bind EADDRINUSE"), { code: "EADDRINUSE" });
      child.emit("error", error);
      child.exitCode = 1;
      child.emit("exit", 1, null);
    });
    return child;
  };
  let scenarioStarted = false;
  await assert.rejects(
    withOwnedAnvil({ spawnImpl, port: stub.port, startupTimeoutMs: 500 }, async (owned) => {
      scenarioStarted = true;
      await stubRpc(Number(new URL(owned.rpcUrl).port), "anvil_reset");
    }),
    /failed before owned RPC readiness/,
  );
  assert.equal(scenarioStarted, false);
  assert.deepEqual(stub.seen, ["eth_chainId"]);
});

test("early child exit before readiness fails closed", async () => {
  const child = fakeChild();
  const spawnImpl = () => {
    setImmediate(() => {
      child.exitCode = 2;
      child.emit("exit", 2, null);
    });
    return child;
  };
  await assert.rejects(
    withOwnedAnvil({ spawnImpl, startupTimeoutMs: 500 }, async () => {
      assert.fail("endpoint callback must not run before child readiness");
    }),
    /exited before owned RPC readiness/,
  );
});

test("startup timeout is bounded and stops only the spawned child", async () => {
  const child = fakeChild();
  const before = Date.now();
  await assert.rejects(
    withOwnedAnvil({ spawnImpl: () => child, startupTimeoutMs: 25 }, async () => {
      assert.fail("endpoint callback must not run after ambiguous readiness");
    }),
    /did not publish owned loopback readiness/,
  );
  assert.ok(Date.now() - before < 1000);
  assert.equal(child.killed, true);
  assert.deepEqual(child.signals, ["SIGTERM"]);
});

test("successful child readiness yields its dynamic loopback port and cleanup kills only that child", async () => {
  const child = fakeChild();
  const spawnImpl = (_command, args) => {
    assert.equal(args[args.indexOf("--host") + 1], "127.0.0.1");
    assert.equal(args[args.indexOf("--port") + 1], "0");
    setImmediate(() => child.stdout.write("Listening on 127.0.0.1:43127\n"));
    return child;
  };
  const result = await withOwnedAnvil({ spawnImpl, startupTimeoutMs: 500 }, async (owned) => {
    assert.equal(owned.rpcUrl, "http://127.0.0.1:43127");
    assert.equal(owned.port, 43127);
    owned.assertAlive();
    return "owned";
  });
  assert.equal(result, "owned");
  assert.equal(child.killed, true);
  assert.deepEqual(child.signals, ["SIGTERM"]);
});
