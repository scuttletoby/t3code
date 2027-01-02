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
  prepareLaunch,
  tarProgram,
  type Machine,
} from "./install.ts";
import { gateway, llamaArgs } from "./runtime.ts";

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
  ["a large editor", { freeRam: 10 * GiB, cards: [{ ...card, freeVram: 4608 }] }, "qwen35-small"],
  [
    "a large editor under the 9B peak",
    { freeRam: 10 * GiB, cards: [{ ...card, freeVram: 4096 }] },
    undefined,
  ],
  [
    "a large editor for writing at 4 GB free",
    { freeRam: 10 * GiB, cards: [{ ...card, freeVram: 4096 }] },
    "qwen35-light",
    "Writing and questions",
  ],
  [
    "a 6 GB card",
    { ram: 16 * GiB, freeRam: 10 * GiB, cards: [{ ...card, vram: 6144, freeVram: 5000 }] },
    "qwen35-small",
  ],
  [
    "an 8 GB card and 16 GB RAM",
    { ram: 16 * GiB, freeRam: 12 * GiB, cards: [{ ...card, vram: 8192, freeVram: 7500 }] },
    "qwen35-small",
  ],
  [
    "an 8 GB card and 32 GB RAM with 6 GB free",
    { ram: 32 * GiB, freeRam: 16 * GiB, cards: [{ ...card, vram: 8192, freeVram: 6000 }] },
    "qwen36-compact",
  ],
  [
    "a 12 GB card and 16 GB RAM",
    { ram: 16 * GiB, freeRam: 11.5 * GiB, cards: [{ ...card, vram: 12288, freeVram: 11000 }] },
    "qwen36-compact",
  ],
  [
    "a 12 GB card",
    { cards: [{ ...card, vram: 12288, freeVram: 11000 }] },
    "qwen38-compact",
    "Writing and questions",
  ],
  [
    "a 16 GB card where a model nobody loaded fits too",
    { cards: [{ ...card, vram: 16384, freeVram: 14000 }] },
    "qwen4-room",
  ],
  [
    "a 24 GB card",
    { ram: 64 * GiB, cards: [{ ...card, vram: 24576, freeVram: 22000 }] },
    "qwen38-large",
    "Writing and questions",
  ],
  ["less RAM and a free card", { freeRam: 7 * GiB }, "qwen35-small"],
  [
    "a small writing task",
    { freeRam: 7 * GiB, cards: [{ ...card, freeVram: 5000 }] },
    "qwen35-light",
    "Writing and questions",
  ],
  ["only a writing model", { freeRam: 7 * GiB, cards: [{ ...card, freeVram: 5000 }] }, undefined],
  ["the same computer for writing", {}, "qwen35-small", "Writing and questions"],
  ["unknown free graphics memory", { cards: [{ ...card, freeVram: NaN }] }, undefined],
  ["unknown free RAM", { freeRam: NaN }, undefined],
  ["zero free RAM", { freeRam: 0 }, undefined],
  ["zero free graphics memory", { cards: [{ ...card, freeVram: 0 }] }, undefined],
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
  ["busy graphics card", { cards: [{ ...card, freeVram: 4500 }] }, "qwen35-small"],
  ["no free memory", { freeRam: GiB }, undefined],
] as const)("suggests only what fits with %s", (...[, change, expected, wish]) => {
  const report = suggest(
    { ...machine, ...change, cards: [...("cards" in change ? change.cards : machine.cards)] },
    "room",
    wish,
  );
  expect(report.choices).toHaveLength(models.length);
  expect(report.summary).not.toMatch(/\b(?:MB|MiB)\b/);
  for (const choice of report.choices) {
    expect(choice.reason).not.toMatch(/\b(?:MB|MiB)\b/);
    expect(choice.reason).not.toContain("NaN");
  }
  if (expected)
    expect(report.choices[0]).toMatchObject({ id: expected, fits: true, suggested: true });
  expect(report.choices.filter((item) => item.suggested).map((item) => item.id)).toEqual(
    expected ? [expected] : [],
  );
});

it("checks the selected model again after a card replacement or a game starting", () => {
  const find = (change: Partial<typeof machine>, id: string, mode: "room" | "full" = "room") =>
    suggest({ ...machine, ...change }, mode).choices.find((item) => item.id === id);
  expect(find({ cards: [{ ...card, freeVram: 3072 }] }, "qwen4-room")).toMatchObject({
    fits: false,
    reason: expect.stringMatching(
      /calculated, not yet tried.*6\.4 GB free graphics memory, 3 GB free now.*Close other programs/,
    ),
  });
  expect(find({}, "qwen38-large")?.reason).toMatch(/estimated.*Too big.*23\.4 GB.*10 GB/);
  expect(find({ freeRam: 10 * GiB }, "qwen35-small")?.reason).toMatch(
    /failed our coding trial.*measured.*Fits now with room/,
  );
  const big = { cards: [{ ...card, vram: 16384, freeVram: 14000 }] };
  expect(find(big, "qwen4-full")?.reason).toContain("estimated, not yet tried");
  expect(find(big, "qwen4-room")?.reason).toContain("measured in our trial");
  const small = {
    ram: 16 * GiB,
    freeRam: 12.5 * GiB,
    cards: [{ ...card, vram: 8192, freeVram: 7900 }],
  };
  expect(find(small, "qwen36-compact")).toMatchObject({
    fits: false,
    reason: expect.stringContaining("Try turning on “Use all of this computer”"),
  });
  expect(find(small, "qwen36-compact", "full")).toMatchObject({ fits: true });
  const setting = models.find((item) => item.id === "qwen4-full")!.settings.full[0]!;
  expect(selectCard([{ ...card, vram: 4096, freeVram: 4096 }], setting)).toBeUndefined();
  expect(selectCard([{ ...card, freeVram: 500 }], setting)).toBeUndefined();
  expect(selectCard([card], setting)?.uuid).toBe("gpu1");
});

const fixed = "--fit off --n-gpu-layers all --sleep-idle-seconds 600";
const unmapped = "--load-mode none";
it.each([
  ["qwen35-small", "room", 4608, "linux", `${fixed} ${unmapped} --n-cpu-ffn 99`],
  ["qwen35-small", "room", 8704, "linux", fixed],
  ["qwen36-compact", "room", 13000, "win32", `${fixed} ${unmapped} --n-cpu-moe 10`],
  ["qwen36-compact", "room", 11000, "win32", `${fixed} ${unmapped} --n-cpu-moe 17`],
  ["qwen36-compact", "full", 7800, "linux", `${fixed} ${unmapped} --n-cpu-moe 24`],
  ["qwen4-room", "room", 7000, "win32", `${fixed} ${unmapped} --n-cpu-moe 36`],
  // 2 GB stays free. On Windows --fit does not see the 6384 MB other programs hold.
  ["qwen4-full", "room", 10000, "win32", `--fit-target 8432 --sleep-idle-seconds 600 ${unmapped}`],
  ["qwen4-full", "room", 10000, "linux", `--fit-target 2048 --sleep-idle-seconds 600 ${unmapped}`],
] as const)(
  "starts %s (%s) with %i MB free on %s the way it was checked",
  async (id, mode, freeVram, platform, expected) => {
    const model = models.find((item) => item.id === id)!;
    const host = {
      ...testHost,
      platform,
      cards: async () => [{ ...card, vram: 16384, freeVram }],
    };
    const signal = new AbortController().signal;
    const launch = await prepareLaunch(host, "bin", model, mode, signal);
    const args = llamaArgs({
      platform,
      card: launch.card,
      setting: launch.setting,
      context: model.context,
      weights: "m.gguf",
      port: 8080,
      alias: "a",
    }).join(" ");
    expect(args).toContain(
      "--ctx-size 65536 --parallel 1 --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0 --cache-ram 512 --ctx-checkpoints 8",
    );
    expect(args.endsWith(expected)).toBe(true);
  },
);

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
  let stallStart = false;
  const host = { ...testHost, availableMemory: () => free };
  const proxy = await gateway(
    async (signal) => {
      starts++;
      if (stallStart) {
        stallStart = false;
        await new Promise<void>((_, reject) => {
          signal.addEventListener("abort", () => reject(new Error("Stopped while starting.")), {
            once: true,
          });
        });
      }
      await prepareLaunch(host, "bin", models[0]!, "full", new AbortController().signal);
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
    // A start that stops half-way cleans up and lets the next request start cleanly.
    stallStart = true;
    const interrupted = post(proxy.key);
    await expect.poll(() => starts).toBe(1);
    await proxy.stop();
    expect((await interrupted).status).toBe(400);
    const replies = await Promise.all([post(proxy.key), post(proxy.key)]);
    expect(await replies[0].text()).toMatch(/^Bearer /);
    expect(await replies[1].text()).toMatch(/^Bearer /);
    expect(starts).toBe(2);
    await proxy.stop();
    expect(stops).toBe(1);
    free = 0;
    const zeroBody = await (await post(proxy.key)).text();
    expect(zeroBody).toContain("0 GB free now");
    expect(zeroBody).toContain("Close a game");
    free = Number.NaN;
    expect(await (await post(proxy.key)).text()).toContain("Cannot check free RAM");
    free = machine.freeRam;
    expect((await post(proxy.key)).status).toBe(200);
    await expect.poll(() => stops).toBe(2);
    expect(starts).toBe(5);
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
      const start = (host: Machine, candidate = model) =>
        prepareLaunch(host, second.bin, candidate, oldChoice.mode, signal);
      await expect(start(busy)).rejects.toThrow(
        /Needs 6\.4 GB free graphics memory, 0 GB free now.*Close a game/,
      );
      await expect(start({ ...testHost, availableMemory: () => 12 * GiB })).rejects.toThrow(
        "Needs 15.5 GB free RAM, 12 GB free now",
      );
      // A driver that does not answer is not a computer that is too small.
      await expect(start({ ...testHost, cards: async () => [] })).rejects.toThrow(
        /^The model did not start\. Cannot check NVIDIA graphics memory\. Send the message again/,
      );
      expect((await start(testHost)).env.CUDA_VISIBLE_DEVICES).toBe(card.uuid);
      // A choice saved under older limits that no longer fits says so and keeps its files.
      const tighter = [{ ...model.settings.room[0]!, ramGiB: 64 }];
      const outgrown = { ...model, settings: { room: tighter, full: tighter } };
      const says =
        /Too big for this computer\. Needs 13\.7 GB.*64 GB of usable RAM, 32 GB installed\. Your downloaded files are kept/;
      const files = await NodeFSP.readdir(root);
      await expect(
        install(testHost, oldChoice, root, signal, () => {}, { ...catalog, models: [outgrown] }),
      ).rejects.toThrow(says);
      await expect(start(testHost, outgrown)).rejects.toThrow(says);
      expect(await NodeFSP.readdir(root)).toEqual(files);
      expect(await NodeFSP.readFile(first.weights, "utf8")).toBe(weight);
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
