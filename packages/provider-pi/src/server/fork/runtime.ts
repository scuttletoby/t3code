// oxlint-disable effecttsgo/node-builtin-import -- Node owns both sides of the streaming HTTP relay and the exact child handle it stops.
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeHttp from "node:http";
import * as NodeNet from "node:net";
import * as NodeTimersPromises from "node:timers/promises";
import * as NodeStreamPromises from "node:stream/promises";
import { trackChild } from "./ownership.ts";
import { launchEnv, type Machine, type install } from "./install.ts";

const host = "127.0.0.1";
const route = "/v1/chat/completions";

async function listen(server: NodeNet.Server) {
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, host, resolve);
  });
  return (server.address() as NodeNet.AddressInfo).port;
}

async function newPort() {
  const reservation = NodeNet.createServer();
  const port = await listen(reservation);
  await new Promise<void>((resolve) => reservation.close(() => resolve()));
  return port;
}

type Installation = Awaited<ReturnType<typeof install>>;
export async function startLlama(machine: Machine, files: Installation, signal: AbortSignal) {
  const { model, weights, serverPath, bin } = files;
  const env = await launchEnv(machine, bin, model, signal);
  const key = NodeCrypto.randomUUID();
  const alias = NodeCrypto.randomUUID();
  const port = await newPort();
  signal.throwIfAborted();
  const child = NodeChildProcess.spawn(
    serverPath,
    [
      "--host",
      host,
      "--port",
      String(port),
      "--alias",
      alias,
      "--model",
      weights,
      "--ctx-size",
      String(model.context),
      "--parallel",
      "1",
      "--flash-attn",
      "on",
      "--cache-type-k",
      "q8_0",
      "--cache-type-v",
      "q8_0",
      "--ctx-checkpoints",
      "32",
      "--jinja",
      "--no-webui",
      "--device",
      "CUDA0",
      "--fit",
      "on",
      "--fit-target",
      String(model.marginMiB),
      "--sleep-idle-seconds",
      "600",
      ...model.args,
    ],
    { cwd: bin, env: { ...env, LLAMA_API_KEY: key }, windowsHide: true, stdio: "ignore" },
  );
  let exited = false;
  const done = new Promise<void>((resolve) => {
    child.once("error", () => {
      exited = true;
    });
    child.once("close", () => {
      exited = true;
      resolve();
    });
  });
  const stop = () => {
    if (!exited) child.kill("SIGKILL");
    return done;
  };
  signal.addEventListener("abort", stop, { once: true });
  void done.then(() => signal.removeEventListener("abort", stop));
  try {
    if (!child.pid) throw new Error("Could not start the local model server.");
    const forget = await trackChild(machine, files.runtime, child.pid);
    void done.then(forget).catch(() => undefined);
    // A competing listener may take the port between reservation and spawn.
    // Require our random alias before sending any conversation to the socket.
    const timeout = AbortSignal.any([signal, AbortSignal.timeout(180000)]);
    while (!exited) {
      await NodeTimersPromises.setTimeout(300, undefined, { signal: timeout });
      // oxlint-disable-next-line effecttsgo/global-fetch -- The native startup probe shares the child process abort signal.
      const result = await fetch(`http://${host}:${port}/v1/models`, {
        signal: timeout,
        redirect: "error",
        headers: { authorization: `Bearer ${key}` },
      }).catch(() => undefined);
      if (!result) continue;
      if (result.status === 503) {
        await result.body?.cancel();
        continue;
      }
      const body = await result.text();
      if (!result.ok || !body.includes(alias) || exited) break;
      return { port, key, stop, done };
    }
    throw new Error(
      "llama.cpp could not load the model. Close other large programs and try again.",
    );
  } catch (error) {
    await stop();
    throw error;
  }
}

// Pi keeps its base URL for a whole conversation. A small loopback listener
// keeps it stable while the GPU process comes and goes between requests.
export async function gateway(
  start: (signal: AbortSignal) => ReturnType<typeof startLlama>,
  status: (message: string) => void,
  idleMs = 300000,
) {
  const key = NodeCrypto.randomUUID();
  let lifetime = new AbortController();
  let closed = false;
  let active: ReturnType<typeof startLlama> | undefined;
  let idle: ReturnType<typeof setTimeout> | undefined;
  let count = 0;
  const stop = async () => {
    clearTimeout(idle);
    lifetime.abort();
    lifetime = new AbortController();
    const previous = active;
    active = undefined;
    if (previous)
      await previous.then(
        (server) => server.stop(),
        () => undefined,
      );
    status("Stopped. The next message starts the model.");
  };
  const server = NodeHttp.createServer(async (req, res) => {
    if (
      closed ||
      req.method !== "POST" ||
      req.url !== route ||
      req.headers.authorization !== `Bearer ${key}`
    ) {
      res.writeHead(403).end();
      return;
    }
    clearTimeout(idle);
    count++;
    const abort = new AbortController();
    res.once("close", () => abort.abort());
    try {
      if (!active) {
        status("Starting the model…");
        const starting = start(lifetime.signal);
        active = starting;
        const reset = () => {
          if (active === starting) {
            active = undefined;
            status("Stopped. The next message starts the model.");
          }
        };
        void starting.then((server) => server.done.then(reset), reset);
      }
      const backend = await active;
      abort.signal.throwIfAborted();
      status("Running. Stops after 5 minutes without a request.");
      const response = await new Promise<NodeHttp.IncomingMessage>((resolve, reject) => {
        const request = NodeHttp.request(
          {
            host,
            port: backend.port,
            path: route,
            method: "POST",
            signal: abort.signal,
            headers: {
              authorization: `Bearer ${backend.key}`,
              "content-type": "application/json",
            },
          },
          resolve,
        );
        request.once("error", reject);
        req.pipe(request);
      });
      res.writeHead(response.statusCode ?? 502, {
        "Content-Type": response.headers["content-type"] ?? "text/event-stream",
      });
      await NodeStreamPromises.pipeline(response, res);
    } catch (error) {
      if (!res.destroyed && !res.headersSent) {
        const message = error instanceof Error ? error.message : "The model stopped.";
        status(message);
        res
          .writeHead(400, { "Content-Type": "application/json" })
          .end(JSON.stringify({ error: { message } }));
      }
    } finally {
      count--;
      if (!count && !closed && active)
        // oxlint-disable-next-line effecttsgo/global-timers -- Reset the native timer on each authenticated HTTP request.
        idle = setTimeout(() => {
          void stop();
        }, idleMs);
    }
  });
  const port = await listen(server);
  return {
    key,
    stop,
    baseUrl: `http://${host}:${port}/v1`,
    close: async () => {
      closed = true;
      server.close();
      server.closeAllConnections();
      await stop();
    },
  };
}
