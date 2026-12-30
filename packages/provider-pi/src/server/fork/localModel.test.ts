// oxlint-disable effecttsgo/node-builtin-import, effecttsgo/global-fetch -- Exercise real partial files and the native loopback HTTP boundary with tiny responses.
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodeHttp from "node:http";
import * as NodeNet from "node:net";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Context from "effect/Context";
import { expect, it } from "@effect/vitest";
import { resolvePiLaunchArgs, buildPiRpcLaunch } from "../mcpInjection.ts";
import { loadMcpBridge } from "../mcpBridge.testkit.ts";
import { managedProfile } from "./provider.ts";
import { models } from "./catalog.ts";
import { recoverRuntimes, trackChild } from "./ownership.ts";
import {
  download,
  inspect,
  suggest,
  selectCard,
  install,
  launchEnv,
  tarProgram,
  type Machine,
} from "./install.ts";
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
const testHost: Machine = {
  platform: "linux",
  arch: "x64",
  env: { PATH: "/usr/bin:/bin" },
  cards: async () => [card],
  totalMemory: () => machine.ram,
  availableMemory: () => machine.freeRam,
};
it.each([
  ["room for other programs", {}, "qwen4-room"],
  ["a large editor", { freeRam: 10 * GiB, cards: [{ ...card, freeVram: 4096 }] }, "qwen35-small"],
  [
    "a 6 GB card",
    { ram: 16 * GiB, freeRam: 10 * GiB, cards: [{ ...card, vram: 6144, freeVram: 5000 }] },
    "qwen35-small",
  ],
  [
    "an 8 GB card and less RAM",
    { ram: 16 * GiB, freeRam: 12 * GiB, cards: [{ ...card, vram: 8192, freeVram: 7500 }] },
    "qwen36-compact",
  ],
  [
    "a 12 GB card",
    { cards: [{ ...card, vram: 12288, freeVram: 11000 }] },
    "qwen38-compact",
    "Writing and questions",
  ],
  ["a 16 GB card", { cards: [{ ...card, vram: 16384, freeVram: 14000 }] }, "qwen4-full"],
  [
    "a 24 GB card",
    { ram: 64 * GiB, cards: [{ ...card, vram: 24576, freeVram: 22000 }] },
    "qwen38-large",
    "Writing and questions",
  ],
  ["a small writing task", { freeRam: 7 * GiB }, "qwen35-light", "Writing and questions"],
  ["only a writing model", { freeRam: 7 * GiB }, undefined],
  ["the same computer for writing", {}, "qwen35-small", "Writing and questions"],
  ["unknown free memory", { cards: [{ ...card, freeVram: NaN }] }, undefined],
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
] as const)("suggests only what fits with %s", (...[, change, expected, wish]) => {
  const report = suggest(
    { ...machine, ...change, cards: [...("cards" in change ? change.cards : machine.cards)] },
    "room",
    wish,
  );
  expect(report.choices).toHaveLength(models.length);
  if (expected)
    expect(report.choices[0]).toMatchObject({ id: expected, fits: true, suggested: true });
  expect(report.choices.filter((item) => item.suggested).map((item) => item.id)).toEqual(
    expected ? [expected] : [],
  );
});

it("checks the selected model again after a card replacement or a game starting", () => {
  const busy = suggest({ ...machine, cards: [{ ...card, freeVram: 3072 }] }, "room").choices;
  expect(busy.find((item) => item.id === "qwen4-room")).toMatchObject({
    fits: false,
    reason: expect.stringMatching(
      /6144 MB free graphics memory, 3072 MB free now.*Close other programs/,
    ),
  });
  expect(busy.find((item) => item.id === "qwen38-large")).toMatchObject({
    fits: false,
    reason: expect.stringMatching(/Too big.*24000 MB.*10240 MB/),
  });
  expect(
    suggest({ ...machine, freeRam: 10 * GiB }, "room").choices.find((item) => item.suggested)
      ?.reason,
  ).toContain("failed our coding trial");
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
  let free = machine.freeRam;
  const host = { ...testHost, availableMemory: () => free };
  const proxy = await gateway(
    async () => {
      starts++;
      await launchEnv(host, "bin", models[0]!, new AbortController().signal);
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
    free = 0;
    expect(await (await post(proxy.key)).text()).toContain("Close a game");
    free = machine.freeRam;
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
    const profile = managedProfile("/fixture/local/agent", platform, "/fixture/runtime/tools");
    const environment = Object.fromEntries(
      profile.environment.map(({ name, value }) => [name, value]),
    );
    expect(environment.PATH).toBe("/fixture/runtime/tools");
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

it("uses the system archive reader on Windows even with another tar on PATH", () => {
  expect(
    tarProgram({
      ...testHost,
      platform: "win32",
      env: { SystemRoot: "D:\\Windows", PATH: "C:\\Git\\bin" },
    }),
  ).toBe("D:\\Windows\\System32\\tar.exe");
});

it.runIf(Context.get(Context.empty(), HostProcess.Platform) === "linux")(
  "resumes a partial runtime, starts offline with busy memory, and rechecks only changed or unrecorded files",
  async () => {
    const root = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "local-install-"));
    const signal = new AbortController().signal;
    const progress: string[] = [];
    const weight = "good";
    const body = Buffer.from(weight);
    let downloads = 0;
    const server = await listen((_req, res) => {
      downloads++;
      res.end(body);
    });
    const file = async (name: string, data: Buffer) => {
      await NodeFSP.writeFile(NodePath.join(root, name), data);
      return {
        url: `http://127.0.0.1:${server.port}/${name}`,
        size: data.length,
        sha256: NodeCrypto.createHash("sha256").update(data).digest("hex"),
      };
    };
    try {
      const fixture = NodePath.join(root, "fixture");
      await NodeFSP.mkdir(fixture);
      for (const name of ["pi", "llama-server", "rg", "fd"])
        await NodeFSP.writeFile(NodePath.join(fixture, name), "#!/bin/sh\nexit 0\n", {
          mode: 0o700,
        });
      const tar = NodeChildProcess.execFileSync("tar", ["-cf", "-", "-C", root, "fixture"]);
      const linux = await Promise.all(
        (["pi", "server", "tools"] as const).map(async (destination) => ({
          destination,
          ...(await file(destination + ".tar", tar)),
        })),
      );
      const model = {
        ...models.find((item) => item.id === "qwen4-room")!,
        files: [await file("tiny.gguf", body)],
      };
      const catalog = { models: [model], archives: { linux, win32: [] } };
      const busy = {
        ...testHost,
        availableMemory: () => 0,
        cards: async () => [{ ...card, freeVram: 0 }],
      };
      const setup = () =>
        install(
          busy,
          { model: model.id, mode: "room" },
          root,
          signal,
          (message) => progress.push(message),
          catalog,
        );
      const oldChoice = { mode: "room", model: "qwen4-room" } as const;
      await expect(
        install(testHost, oldChoice, root, signal, () => {}, { ...catalog, models: [] }),
      ).rejects.toThrow("no longer available");
      const check = (host: Machine, token = signal) =>
        inspect(host, oldChoice.mode, root, token, undefined, catalog);
      const controller = new AbortController();
      await expect(
        check(
          {
            ...testHost,
            cards: async () => {
              controller.abort();
              return [card];
            },
          },
          controller.signal,
        ),
      ).rejects.toMatchObject({ name: "AbortError" });
      const before = await NodeFSP.readdir(root);
      expect((await check(busy)).choices[0]).toMatchObject({
        fits: false,
        suggested: false,
        downloadGB: 0,
      });
      expect((await check(testHost)).choices[0]).toMatchObject({
        fits: true,
        suggested: true,
        downloadGB: 0,
      });
      expect(await NodeFSP.readdir(root)).toEqual(before);
      expect(downloads).toBe(0);
      const debris = NodePath.join(root, "runtime-building-999999999-AbCdef");
      await NodeFSP.mkdir(debris);
      const first = await setup();
      expect(await NodeFSP.readdir(root)).not.toContain(NodePath.basename(debris));
      expect(progress.filter((value) => value.includes("Unpacking"))).toHaveLength(3);
      await NodeFSP.writeFile(first.weights, "oops");
      await NodeFSP.utimes(first.weights, 0, 0);
      await setup();
      expect(await NodeFSP.readFile(first.weights, "utf8")).toBe(weight);
      expect(downloads).toBe(1);
      server.close();
      progress.length = 0;
      const second = await setup();
      expect(second.runtime).toBe(first.runtime);
      expect(progress).toEqual([]);
      await expect(launchEnv(busy, second.bin, model, signal)).rejects.toThrow("Close a game");
      expect((await launchEnv(testHost, second.bin, model, signal)).CUDA_VISIBLE_DEVICES).toBe(
        card.uuid,
      );
      await NodeFSP.rm(first.weights + ".verified");
      await setup();
      expect(progress).toEqual([expect.stringContaining("Checking tiny.gguf")]);
      await NodeFSP.rm(first.piPath);
      await setup();
      await NodeFSP.access(first.piPath);
      expect(progress.filter((value) => value.includes("Unpacking"))).toHaveLength(3);
    } finally {
      server.close();
      await NodeFSP.rm(root, { force: true, recursive: true });
    }
  },
);

it.runIf(Context.get(Context.empty(), HostProcess.Platform) === "linux")(
  "keeps live runtimes and stops only the recorded server with the same path and start time after owner exit",
  async () => {
    const root = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "local-owner-"));
    const runtime = NodePath.join(root, "runtime-" + "a".repeat(64));
    const other = NodePath.join(root, "runtime-" + "b".repeat(64));
    const bin = NodePath.join(runtime, "server");
    await NodeFSP.mkdir(bin, { recursive: true });
    await NodeFSP.mkdir(other);
    const exe = NodePath.join(bin, "llama-server");
    await NodeFSP.copyFile("/bin/sleep", exe);
    const child = NodeChildProcess.spawn(exe, ["30"], { stdio: "ignore" });
    const exit = new Promise<void>((resolve) => child.once("close", () => resolve()));
    try {
      const pid = child.pid!;
      const name = `llama-${pid}.json`;
      const path = NodePath.join(runtime, name);
      await trackChild(testHost, runtime, pid);
      const saved = await NodeFSP.readFile(path, "utf8");
      const orphan = saved.replace(`"owner":${process.pid}`, '"owner":999999999');
      await recoverRuntimes(testHost, root, other);
      await NodeFSP.access(path);
      await NodeFSP.writeFile(NodePath.join(other, name), orphan);
      await NodeFSP.writeFile(path, orphan.replace('"started":"', '"started":"different'));
      await recoverRuntimes(testHost, root, other);
      expect(child.signalCode).toBeNull();
      await NodeFSP.access(exe);
      await NodeFSP.writeFile(path, orphan);
      await recoverRuntimes(testHost, root, other);
      await exit;
      expect(child.signalCode).toBe("SIGKILL");
      await recoverRuntimes(testHost, root, other);
      expect(await NodeFSP.readdir(root)).toEqual([NodePath.basename(other)]);
    } finally {
      child.kill();
      await exit;
      await NodeFSP.rm(root, { force: true, recursive: true });
    }
  },
);
