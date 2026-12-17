import { spawn as nodeSpawn } from "node:child_process";

const LOOPBACK_READY = /(?:^|\r?\n)Listening on 127\.0\.0\.1:(\d+)(?=[,\r\n]|$)/;

function waitForExit(child, state, milliseconds) {
  if (state.exited || child.exitCode !== null) return Promise.resolve();
  return new Promise((resolve) => {
    let timer;
    const finish = () => {
      if (timer) clearTimeout(timer);
      child.removeListener("exit", finish);
      resolve();
    };
    child.once("exit", finish);
    timer = setTimeout(finish, milliseconds);
  });
}

async function stopOwnedChild(child, state) {
  if (!state.exited && child.exitCode === null) {
    try { child.kill("SIGTERM"); } catch {}
    await waitForExit(child, state, 3000);
  }
  if (!state.exited && child.exitCode === null) {
    try { child.kill("SIGKILL"); } catch {}
    await waitForExit(child, state, 1000);
  }
  if (!state.exited && child.exitCode === null) {
    throw new Error("owned Anvil process did not stop within the bounded shutdown window");
  }
}

async function startOwnedAnvil({ spawnImpl = nodeSpawn, port = 0, startupTimeoutMs = 10000 } = {}) {
  if (!Number.isSafeInteger(port) || port < 0 || port > 65535) {
    throw new TypeError("Anvil port must be an explicit valid TCP port");
  }
  if (!Number.isSafeInteger(startupTimeoutMs) || startupTimeoutMs < 1) {
    throw new TypeError("Anvil startup timeout must be a positive integer");
  }

  const child = spawnImpl("anvil", [
    "--host", "127.0.0.1",
    "--port", String(port),
    "--chain-id", "31337",
    "--hardfork", "cancun",
    "--accounts", "10",
    "--balance", "10000",
    "--mnemonic", "test test test test test test test test test test test junk",
  ], { stdio: ["ignore", "pipe", "pipe"] });
  const state = { exited: false, exitCode: null, failure: null };
  let stdout = "";
  let diagnostic = "";
  child.on("exit", (code, signal) => {
    state.exited = true;
    state.exitCode = code;
    if (!state.failure) state.failure = `exit code=${code} signal=${signal}`;
  });
  child.on("error", (error) => {
    state.failure = `process error: ${error?.message || "unknown"}`;
    // A spawn error means there is no child endpoint to retain or stop.
    state.exited = true;
    state.exitCode = -1;
  });
  child.stdout.on("data", (chunk) => {
    stdout = (stdout + chunk.toString()).slice(-4000);
  });
  child.stderr.on("data", (chunk) => {
    diagnostic = (diagnostic + chunk.toString()).slice(-4000);
  });

  let actualPort;
  try {
    actualPort = await new Promise((resolve, reject) => {
      let settled = false;
      let inspectStdout;
      const finish = (error, value) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        child.removeListener("error", onError);
        child.removeListener("exit", onExitBeforeReady);
        if (inspectStdout) child.stdout.removeListener("data", inspectStdout);
        error ? reject(error) : resolve(value);
      };
      inspectStdout = () => {
        const match = LOOPBACK_READY.exec(stdout);
        if (!match) return;
        const readyPort = Number(match[1]);
        if (!Number.isSafeInteger(readyPort) || readyPort < 1 || readyPort > 65535) {
          finish(new Error("Anvil reported an invalid owned loopback port"));
          return;
        }
        if (port !== 0 && readyPort !== port) {
          finish(new Error("Anvil readiness port differs from the requested endpoint"));
          return;
        }
        finish(null, readyPort);
      };
      const onError = (error) => finish(new Error(
        `spawned Anvil failed before owned RPC readiness: ${error?.message || "process error"}; ${diagnostic}`
      ));
      const onExitBeforeReady = (code, signal) => finish(new Error(
        `spawned Anvil exited before owned RPC readiness (code=${code}, signal=${signal}); ${diagnostic}`
      ));
      const timer = setTimeout(() => finish(new Error(
        `spawned Anvil did not publish owned loopback readiness within ${startupTimeoutMs}ms; ${diagnostic}`
      )), startupTimeoutMs);
      child.on("error", onError);
      child.once("exit", onExitBeforeReady);
      child.stdout.on("data", inspectStdout);
      inspectStdout();
    });
  } catch (error) {
    await stopOwnedChild(child, state);
    throw error;
  }

  const assertAlive = () => {
    if (state.failure || state.exited || child.exitCode !== null) {
      throw new Error(`owned Anvil process is no longer authoritative: ${state.failure || "process exited"}`);
    }
  };
  return {
    child,
    port: actualPort,
    rpcUrl: `http://127.0.0.1:${actualPort}`,
    assertAlive,
    stop: () => stopOwnedChild(child, state),
  };
}

export async function withOwnedAnvil(options, useOwnedEndpoint) {
  if (typeof useOwnedEndpoint !== "function") {
    throw new TypeError("owned Anvil callback is required");
  }
  const owned = await startOwnedAnvil(options);
  try {
    owned.assertAlive();
    return await useOwnedEndpoint(owned);
  } finally {
    await owned.stop();
  }
}
