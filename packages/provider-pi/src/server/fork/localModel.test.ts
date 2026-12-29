// oxlint-disable effecttsgo/node-builtin-import, effecttsgo/global-fetch -- Exercise real partial files and the native loopback HTTP boundary with tiny responses.
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodeHttp from "node:http";
import * as NodeNet from "node:net";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import { expect, it } from "@effect/vitest";
import { resolvePiLaunchArgs, buildPiRpcLaunch } from "../mcpInjection.ts";
import { loadMcpBridge } from "../mcpBridge.testkit.ts";
import { managedProfile } from "./provider.ts";
import { models } from "./catalog.ts";
import { download, suggest, selectCard } from "./install.ts";
import { gateway } from "./runtime.ts";

const GiB = 1024 ** 3;
const card = { name: "GPU", uuid: "gpu1", vram: 10240, freeVram: 8704 };
const machine = {
  ram: 32 * GiB,
  freeRam: 22 * GiB,
  cards: [card],
  disk: 40 * GiB,
  runtimeBytes: 1e9,
  remaining: new Map<string, number>(),
};
it.each([
  ["room beside an editor", {}, "qwen4-room"],
  ["no card", { cards: [] }, undefined],
  ["unknown graphics memory", { cards: [{ ...card, vram: NaN }] }, undefined],
  [
    "two cards",
    {
      cards: [
        { ...card, freeVram: 0 },
        { ...card, uuid: "gpu2" },
      ],
    },
    "qwen4-room",
  ],
  ["a smaller disk", { disk: 10 * GiB }, "qwen35-small"],
  ["a full disk", { disk: GiB }, undefined],
  ["busy graphics card", { cards: [{ ...card, freeVram: 4000 }] }, "qwen35-small"],
  ["no free memory", { freeRam: GiB }, undefined],
] as const)("suggests only what fits with %s", (_, change, expected) => {
  const report = suggest(
    { ...machine, ...change, cards: [...("cards" in change ? change.cards : machine.cards)] },
    "room",
  );
  expect(report.choices.filter((item) => item.suggested).map((item) => item.id)).toEqual(
    expected ? [expected] : [],
  );
});

it("checks the selected model again after a card replacement or a game starting", () => {
  const choice = suggest(machine, "full").choices.find((item) => item.suggested);
  expect(choice?.id).toBe("qwen4-full");
  const model = models.find((item) => item.id === choice?.id)!;
  expect(selectCard([{ ...card, vram: 4096, freeVram: 4096 }], model)).toBeUndefined();
  expect(selectCard([{ ...card, freeVram: 500 }], model)).toBeUndefined();
  expect(selectCard([card], model)?.uuid).toBe("gpu1");
});

async function listen(handler: NodeHttp.RequestListener) {
  const server = NodeHttp.createServer(handler);
  await new Promise<void>((resolve, reject) =>
    server.once("error", reject).listen(0, "127.0.0.1", resolve),
  );
  return {
    port: (server.address() as NodeNet.AddressInfo).port,
    close: () => {
      server.close();
      server.closeAllConnections();
    },
  };
}

it("resumes a closed download, reuses verified bytes offline, and replaces damaged or outdated files", async () => {
  const folder = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "local-download-"));
  const body = "new server";
  const ranges: Array<string | undefined> = [];
  const server = await listen((req, res) => {
    ranges.push(req.headers.range);
    if (req.headers.range === "bytes=3-")
      res.writeHead(206, { "Content-Range": "bytes 3-9/10" }).end(body.slice(3));
    else res.end(body);
  });
  const asset = {
    url: `http://127.0.0.1:${server.port}/server.zip`,
    sha256: NodeCrypto.createHash("sha256").update(body).digest("hex"),
    size: body.length,
  };
  const get = () => download(asset, folder, new AbortController().signal, () => {});
  try {
    await NodeFSP.writeFile(NodePath.join(folder, "server.zip.part"), "new");
    const file = await get();
    expect(await NodeFSP.readFile(file, "utf8")).toBe(body);
    expect(await get()).toBe(file);
    await NodeFSP.writeFile(file, "old server");
    await get();
    await NodeFSP.writeFile(file, "broken");
    await get();
    expect(ranges).toEqual(["bytes=3-", undefined, undefined]);
    server.close();
    expect(await get()).toBe(file);
  } finally {
    server.close();
    await NodeFSP.rm(folder, { recursive: true, force: true });
  }
});

it("never publishes an interrupted or corrupt file and restarts when a server ignores Range", async () => {
  const folder = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "local-partial-"));
  const file = NodePath.join(folder, "model.gguf");
  let body = "s";
  const server = await listen((_req, res) => res.end(body));
  const asset = {
    url: `http://127.0.0.1:${server.port}/model.gguf`,
    size: 4,
    sha256: NodeCrypto.createHash("sha256").update("safe").digest("hex"),
  };
  const get = () => download(asset, folder, new AbortController().signal, () => {});
  try {
    await expect(get()).rejects.toThrow("Incomplete");
    expect(await NodeFSP.readFile(file + ".part", "utf8")).toBe("s");
    body = "fake";
    await expect(get()).rejects.toThrow("Checksum");
    expect(await NodeFSP.readdir(folder)).toEqual([]);
    body = "safe";
    await get();
    expect(await NodeFSP.readFile(file, "utf8")).toBe(body);
  } finally {
    server.close();
    await NodeFSP.rm(folder, { recursive: true, force: true });
  }
});

it("uses a separate loopback port, starts once on demand, releases on stop or idle and checks memory again", async () => {
  const backend = await listen((req, res) => res.end(req.headers.authorization));
  let starts = 0,
    stops = 0;
  let enough = true;
  const proxy = await gateway(
    async () => {
      starts++;
      if (!enough) throw new Error("Close a game");
      const key = NodeCrypto.randomUUID();
      const exit = Promise.withResolvers<void>();
      return {
        port: backend.port,
        key,
        done: exit.promise,
        stop: async () => {
          stops++;
          exit.resolve();
        },
      };
    },
    () => {},
    100,
  );
  const post = async (token: string) =>
    fetch(proxy.baseUrl + "/chat/completions", {
      method: "POST",
      headers: { authorization: `Bearer ${token}` },
      body: "{}",
    });
  try {
    expect(new URL(proxy.baseUrl).port).not.toBe(String(backend.port));
    expect((await post("wrong")).status).toBe(403);
    expect(starts).toBe(0);
    const replies = await Promise.all([post(proxy.key), post(proxy.key)]);
    expect(await replies[0].text()).toMatch(/^Bearer /);
    expect(await replies[1].text()).toMatch(/^Bearer /);
    expect(starts).toBe(1);
    await proxy.stop();
    expect(stops).toBe(1);
    enough = false;
    expect(await (await post(proxy.key)).text()).toContain("Close a game");
    enough = true;
    expect((await post(proxy.key)).status).toBe(200);
    await expect.poll(() => stops).toBe(2);
    expect(starts).toBe(3);
  } finally {
    await proxy.close();
    backend.close();
  }
});

it.each(["linux", "win32"] as const)(
  "keeps the isolated %s profile's file, command and deferred T3 tools available",
  async (platform) => {
    const profile = managedProfile("/fixture/local/agent", platform);
    const environment = Object.fromEntries(
      profile.environment.map(({ name, value }) => [name, value]),
    );
    expect(environment.PI_CODING_AGENT_DIR).toBe("/fixture/local/agent");
    expect(profile.launchArgs).toContain(
      "--offline --no-approve --provider t3-local --model coder",
    );
    const resolved = resolvePiLaunchArgs(profile.launchArgs);
    if (!resolved.ok) throw new Error(resolved.message);
    const launch = buildPiRpcLaunch({
      launchArgs: resolved.args,
      environment,
      mcpSession: undefined,
      runtimeMode: "approval-required",
      extensionPath: "/fixture/pi-t3-extension.ts",
    });
    expect(launch.env.T3_PI_RUNTIME_MODE).toBe("approval-required");
    expect(launch.args).toContain("--extension");
    const allowed = launch.args[launch.args.indexOf("--tools") + 1]!.split(",");
    expect(allowed).toEqual([
      "read",
      "edit",
      "write",
      "grep",
      "find",
      "ls",
      platform === "linux" ? "bash" : "powershell",
      "tool_search",
      "mcp__t3-code__*",
    ]);
    const bridge = await loadMcpBridge({
      modern: true,
      environment: launch.env,
      toolSearchAvailable: true,
      activatesOnRegistration: true,
      allowsTool: (name) =>
        allowed.some((entry) =>
          entry.endsWith("*") ? name.startsWith(entry.slice(0, -1)) : entry === name,
        ),
    });
    await bridge.handlers.get("before_agent_start")!(
      { systemPrompt: "" },
      { model: { api: "openai-completions" }, ui: { notify: () => {} } },
    );
    expect(bridge.getActiveTools()).toContain("tool_search");
    expect(bridge.declaredTools()).toEqual([
      "mcp__t3-code__orchestrator_capabilities",
      "mcp__t3-code__delegate_task",
      "mcp__t3-code__task_status",
    ]);
    const deferred = "mcp__t3-code__preview_snapshot";
    expect(bridge.callableTools()).toContain(deferred);
    bridge.restoreActiveTools([...bridge.getActiveTools(), deferred]);
    expect((await bridge.callModelTool(deferred, {})).content[0]?.text).toBe("browser snapshot");
    expect(bridge.requests.at(-1)?.method).toBe("tools/call");
  },
);
