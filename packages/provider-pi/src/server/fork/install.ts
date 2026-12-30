// oxlint-disable effecttsgo/node-builtin-import -- Keep the native download, streamed SHA-256, disk capacity and archive process on the same cancellable Node boundary.
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";
import * as NodeStreamPromises from "node:stream/promises";
import * as NodeUtil from "node:util";
import { recoverRuntimes, inUse } from "./ownership.ts";
import { archives, models, profile, type Asset, type LocalModel } from "./catalog.ts";

import type {
  LocalModelMode as Mode,
  LocalModelWish,
  LocalModelReport,
} from "@t3tools/contracts/rpc";
const run = NodeUtil.promisify(NodeChildProcess.execFile);
const GiB = 1024 ** 3;
type Progress = (message: string) => void;

export interface Machine {
  platform: NodeJS.Platform;
  arch: string;
  env: NodeJS.ProcessEnv;
  totalMemory: () => number;
  availableMemory: () => number;
  cards?: (signal: AbortSignal) => Promise<Card[]>;
}

interface Card {
  uuid: string;
  name: string;
  vram: number;
  freeVram: number;
}
interface Hardware {
  ram: number;
  freeRam: number;
  cards: Card[];
  disk: number;
  runtimeBytes: number;
  unpackBytes?: number;
  remaining: Map<string, number>;
}

function usableCards(cards: Card[]) {
  return cards.filter((card) => Number.isFinite(card.vram) && card.vram > 0);
}

function cardCapacity(model: LocalModel) {
  return Math.max(model.vramMiB, model.freeVramMiB);
}

function bestCard(cards: Card[], model: LocalModel) {
  return usableCards(cards)
    .filter((card) => card.vram >= cardCapacity(model) && Number.isFinite(card.freeVram))
    .sort((a, b) => b.freeVram - a.freeVram)[0];
}

export function selectCard(cards: Card[], model: LocalModel) {
  const best = bestCard(cards, model);
  return best && best.freeVram >= model.freeVramMiB ? best : undefined;
}

function assess(hardware: Hardware, model: LocalModel) {
  const { ram, freeRam, cards, disk, runtimeBytes, remaining } = hardware;
  const bytes =
    runtimeBytes +
    (remaining.get(model.id) ?? model.files.reduce((sum, file) => sum + file.size, 0));
  const required = bytes + (hardware.unpackBytes ?? 2 * GiB);
  const diskGB = Math.ceil(required / 1e9);
  const capacity = cardCapacity(model);
  const largest = Math.max(0, ...usableCards(cards).map((card) => card.vram));
  const best = bestCard(cards, model);
  const missing = [];
  if (!largest) missing.push("Cannot check NVIDIA graphics memory.");
  else if (largest < capacity) {
    const why =
      largest < model.vramMiB
        ? "Too big for this computer."
        : "Try turning on “Use all of this computer” when other programs are closed.";
    missing.push(
      `${why} This setting needs ${capacity} MB graphics memory on one card, ${largest} MB installed on the largest.`,
    );
  }
  if (ram < model.ramGiB * GiB)
    missing.push(`Needs ${model.ramGiB} GB of usable RAM, ${Math.floor(ram / GiB)} GB installed.`);
  if (disk < required)
    missing.push(`Needs ${diskGB} GB free disk space, ${Math.floor(disk / 1e9)} GB free now.`);
  const canInstall = missing.length === 0;
  if (canInstall) {
    if (!best) missing.push("Cannot check free graphics memory.");
    else if (best.freeVram < model.freeVramMiB)
      missing.push(
        `Needs ${model.freeVramMiB} MB free graphics memory, ${best.freeVram} MB free now.`,
      );
    if (freeRam < model.freeRamGiB * GiB)
      missing.push(
        `Needs ${model.freeRamGiB} GB free RAM, ${Math.floor(freeRam / GiB)} GB free now.`,
      );
    if (best && missing.length) missing.push("Close other programs and check again.");
  }
  return {
    canInstall,
    fits: missing.length === 0,
    missing,
    diskGB,
    downloadGB: Math.ceil(bytes / 1e8) / 10,
  };
}

export function suggest(
  hardware: Hardware,
  mode: Mode,
  wish: LocalModelWish = "Coding",
  candidates: LocalModel[] = models,
): LocalModelReport {
  const { ram, freeRam, cards, disk } = hardware;
  const gpu =
    usableCards(cards)
      .map(
        (card) =>
          `${card.name} (${card.vram} MB, ${Number.isFinite(card.freeVram) ? card.freeVram + " MB free" : "free memory unknown"})`,
      )
      .join(", ") || "No supported NVIDIA card detected. Check the driver and try again.";
  const summary = `${gpu} · ${Math.round(ram / GiB)} GB RAM (${Math.floor(freeRam / GiB)} GB free) · ${Math.floor(disk / 1e9)} GB disk free`;
  let suggested = false;
  const choices = candidates.map((candidate) => {
    const model = profile(candidate, mode);
    const { fits, missing, diskGB, downloadGB } = assess(hardware, model);
    const pick = fits && !suggested && model.abilities.includes(wish);
    suggested ||= pick;
    const limits = `${model.freeRamGiB} GB free RAM, ${model.freeVramMiB} MB free graphics memory and ${diskGB} GB free disk space.`;
    const reason = [
      model.note,
      fits
        ? mode === "room"
          ? "Estimated to fit with room for other programs."
          : "Estimated to fit now."
        : "Estimated requirements.",
      fits ? limits : missing.join(" "),
    ]
      .filter(Boolean)
      .join(" ");
    return {
      id: model.id,
      name: model.name,
      abilities: model.abilities,
      reason,
      downloadGB,
      fits,
      suggested: pick,
    };
  });
  // Keep the suggestion in view even on a small screen.
  choices.sort(
    (a, b) => Number(b.suggested) - Number(a.suggested) || Number(b.fits) - Number(a.fits),
  );
  return { summary, choices };
}

async function graphicsCards(signal: AbortSignal) {
  const { stdout } = await run(
    "nvidia-smi",
    ["--query-gpu=uuid,name,memory.total,memory.free", "--format=csv,noheader,nounits"],
    { windowsHide: true, signal, timeout: 10000 },
  ).catch(() => ({ stdout: "" }));
  return stdout
    .trim()
    .split(/\r?\n/)
    .map((line) => {
      const [uuid = "", name = "", memory, free] = line.split(",");
      return {
        uuid: uuid.trim(),
        name: name.trim(),
        vram: Number(memory),
        freeVram: Number(free),
      };
    })
    .filter((row) => row.uuid && Number.isFinite(row.vram));
}

export async function launchEnv(
  machine: Machine,
  bin: string,
  model: LocalModel,
  signal: AbortSignal,
) {
  const gpu = selectCard(await (machine.cards ?? graphicsCards)(signal), model);
  if (
    !gpu ||
    machine.availableMemory() < model.freeRamGiB * GiB ||
    machine.totalMemory() < model.ramGiB * GiB
  )
    throw new Error(
      "Not enough free memory. Close a game or another large program, or pick a smaller model in Settings → Providers.",
    );
  return serverEnv(machine, bin, gpu.uuid);
}

async function length(path: string) {
  try {
    return (await NodeFSP.stat(path)).size;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return 0;
    throw error;
  }
}

async function hashFile(path: string, signal: AbortSignal) {
  const hash = NodeCrypto.createHash("sha256");
  for await (const chunk of NodeFS.createReadStream(path, { signal, highWaterMark: 1024 ** 2 }))
    hash.update(chunk);
  return hash.digest("hex");
}

export async function download(
  asset: Asset,
  folder: string,
  signal: AbortSignal,
  progress: Progress,
) {
  const name = NodePath.basename(asset.url);
  const target = NodePath.join(folder, name);
  const partial = target + ".part";
  const receipt = target + ".verified";
  const stamp = async (path: string) => {
    const stat = await NodeFSP.stat(path);
    return [asset.sha256, stat.size, stat.mtimeMs, stat.ctimeMs].join(":");
  };
  const save = async () => {
    await NodeFSP.writeFile(receipt + ".pending", await stamp(target), { mode: 0o600 });
    await NodeFSP.rename(receipt + ".pending", receipt);
  };
  const valid = async (path: string) => {
    if ((await length(path)) !== asset.size) return false;
    const before = await stamp(path);
    if (path === target && (await NodeFSP.readFile(receipt, "utf8").catch(() => "")) === before)
      return true;
    progress(`Checking ${name}…`);
    if ((await hashFile(path, signal)) !== asset.sha256 || before !== (await stamp(path)))
      return false;
    if (path === target) await save();
    return true;
  };
  if (await valid(target)) return target;
  await NodeFSP.rm(receipt, { force: true });
  await NodeFSP.rm(target, { force: true });
  if (!(await valid(partial))) {
    let offset = await length(partial);
    if (offset >= asset.size) offset = 0;
    progress(`Downloading ${name}…`);
    // oxlint-disable-next-line effecttsgo/global-fetch -- Pipe the unbuffered response into the resumable file stream with a shared abort signal.
    const response = await fetch(asset.url, {
      signal,
      headers: { "Accept-Encoding": "identity", ...(offset ? { Range: `bytes=${offset}-` } : {}) },
    });
    if (response.status === 200) offset = 0;
    else if (
      response.status !== 206 ||
      response.headers.get("content-range") !== `bytes ${offset}-${asset.size - 1}/${asset.size}`
    ) {
      await response.body?.cancel();
      throw new Error(
        `Could not download ${name} (HTTP ${response.status}). Check your connection and resume.`,
      );
    }
    const body = response.body;
    if (!body) throw new Error(`Empty download for ${name}.`);
    let percent = -1;
    async function* chunks(data: ReadableStream<Uint8Array>) {
      for await (const chunk of data) {
        offset += chunk.byteLength;
        if (offset > asset.size) throw new Error(`Unexpected download size for ${name}.`);
        const next = Math.floor((offset / asset.size) * 100);
        if (next !== percent) progress(`${name} · ${next}% of ${(asset.size / 1e9).toFixed(2)} GB`);
        percent = next;
        yield chunk;
      }
    }
    await NodeStreamPromises.pipeline(
      chunks(body),
      NodeFS.createWriteStream(partial, { flags: offset ? "a" : "w", mode: 0o600 }),
      { signal },
    );
    if (offset !== asset.size)
      throw new Error(`Incomplete download for ${name}. Resume to continue.`);
    if (!(await valid(partial))) {
      await NodeFSP.rm(partial, { force: true });
      throw new Error(`Checksum failed for ${name}. Resume to download a fresh copy.`);
    }
  }
  await NodeFSP.rename(partial, target);
  await save();
  return target;
}

type Archive = Asset & { destination: "pi" | "server" | "tools" };
interface Catalog {
  models: LocalModel[];
  archives: Record<"linux" | "win32", ReadonlyArray<Archive>>;
}
const defaultCatalog = { models, archives };

function programs(machine: Machine, catalog: Catalog) {
  if (machine.arch !== "x64" || (machine.platform !== "linux" && machine.platform !== "win32")) {
    throw new Error("Local models need 64-bit Windows or Linux on an Intel or AMD processor.");
  }
  return catalog.archives[machine.platform];
}

function runtimePath(root: string, assets: ReadonlyArray<Archive>) {
  const pins = NodeCrypto.createHash("sha256");
  for (const item of assets) pins.update(item.destination + ":" + item.sha256);
  return NodePath.join(root, "runtime-" + pins.digest("hex"));
}

async function manifest(runtime: string) {
  const digest = NodeCrypto.createHash("sha256");
  for (const dir of ["pi", "server", "tools"]) {
    const base = NodePath.join(runtime, dir);
    for (const entry of (await NodeFSP.readdir(base, { recursive: true })).sort()) {
      const file = await NodeFSP.lstat(NodePath.join(base, entry));
      if (!file.isDirectory())
        digest.update([dir, entry, file.size, file.mtimeMs, file.ctimeMs].join(":") + "\n");
    }
  }
  return digest.digest("hex");
}

async function complete(runtime: string) {
  try {
    const expected = await NodeFSP.readFile(NodePath.join(runtime, ".complete"), "utf8");
    return expected === (await manifest(runtime));
  } catch {
    return false;
  }
}

async function reportHardware(
  machine: Machine,
  root: string,
  signal: AbortSignal,
  catalog: Catalog,
  unpacked: boolean,
) {
  const cards = await (machine.cards ?? graphicsCards)(signal);
  const disk = await NodeFSP.statfs(NodePath.dirname(root));
  let runtimeBytes = 0;
  const missing = async (asset: Asset) => {
    const path = NodePath.join(root, NodePath.basename(asset.url));
    return (
      asset.size - Math.min(asset.size, Math.max(await length(path), await length(path + ".part")))
    );
  };
  for (const asset of programs(machine, catalog)) runtimeBytes += await missing(asset);
  const required = new Map<string, number>();
  for (const model of catalog.models) {
    let remaining = 0;
    for (const asset of model.files) remaining += await missing(asset);
    required.set(model.id, remaining);
  }
  signal.throwIfAborted();
  return {
    cards,
    ram: machine.totalMemory(),
    freeRam: machine.availableMemory(),
    disk: disk.bavail * disk.bsize,
    runtimeBytes,
    unpackBytes: unpacked ? 0 : 2 * GiB,
    remaining: required,
  };
}

export async function inspect(
  machine: Machine,
  mode: Mode,
  root: string,
  signal: AbortSignal,
  wish?: LocalModelWish,
  catalog: Catalog = defaultCatalog,
) {
  const runtime = runtimePath(root, programs(machine, catalog));
  const hardware = await reportHardware(machine, root, signal, catalog, await complete(runtime));
  return suggest(hardware, mode, wish, catalog.models);
}

export function tarProgram(machine: Machine) {
  return machine.platform === "win32"
    ? NodePath.win32.join(
        machine.env.SystemRoot ?? machine.env.SYSTEMROOT ?? "C:\\Windows",
        "System32",
        "tar.exe",
      )
    : "tar";
}

function paths(runtime: string, win: boolean) {
  const bin = NodePath.join(runtime, "server");
  const piPath = NodePath.join(runtime, "pi", win ? "pi.exe" : "pi");
  const serverPath = NodePath.join(bin, win ? "llama-server.exe" : "llama-server");
  return { runtime, bin, piPath, serverPath };
}

async function unpack(
  machine: Machine,
  root: string,
  runtime: string,
  assets: ReadonlyArray<Archive>,
  signal: AbortSignal,
  report: Progress,
) {
  const win = machine.platform === "win32";
  const staging = await NodeFSP.mkdtemp(NodePath.join(root, `runtime-building-${process.pid}-`));
  try {
    for (const archive of assets) {
      const file = NodePath.join(root, NodePath.basename(archive.url));
      const target = NodePath.join(staging, archive.destination);
      await NodeFSP.mkdir(target, { recursive: true });
      report(`Unpacking ${NodePath.basename(file)}…`);
      await run(
        tarProgram(machine),
        [
          "-xf",
          file,
          "-C",
          target,
          ...(win && archive.destination !== "tools" ? [] : ["--strip-components=1"]),
        ],
        { windowsHide: true, signal },
      );
    }
    const { piPath, serverPath, bin } = paths(staging, win);
    for (const program of [
      piPath,
      serverPath,
      ...["rg", "fd"].map((name) => NodePath.join(staging, "tools", win ? name + ".exe" : name)),
    ]) {
      await run(program, ["--version"], {
        windowsHide: true,
        signal,
        timeout: 30000,
        env: {
          ...machine.env,
          PI_CODING_AGENT_DIR: NodePath.join(root, "agent"),
          LD_LIBRARY_PATH: bin,
        },
      }).catch(() => {
        throw new Error(
          `${NodePath.basename(program)} could not start. Check ${win ? "the Microsoft Visual C++ x64 runtime" : "system libraries"} and the NVIDIA driver.`,
        );
      });
    }
    await NodeFSP.writeFile(NodePath.join(staging, ".complete"), await manifest(staging));
    signal.throwIfAborted();
    if (await NodeFSP.lstat(runtime).catch(() => undefined)) {
      if (await inUse(machine, runtime))
        throw new Error("Close local model threads before repairing the runtime.");
      await NodeFSP.rm(runtime, { recursive: true, force: true });
    }
    await NodeFSP.rename(staging, runtime);
  } finally {
    await NodeFSP.rm(staging, { recursive: true, force: true });
  }
}

const installations = new Map<string, Promise<void>>();

// A replacement provider can start while the previous setup is still unwinding.
export async function install(
  machine: Machine,
  choice: { mode: Mode; model: string },
  root: string,
  signal: AbortSignal,
  progress: Progress,
  catalog: Catalog = defaultCatalog,
) {
  const previous = installations.get(root);
  const next = Promise.withResolvers<void>();
  installations.set(root, next.promise);
  try {
    await previous;
    signal.throwIfAborted();
    return await installFiles(
      machine,
      choice,
      await NodeFSP.realpath(root),
      signal,
      progress,
      catalog,
    );
  } finally {
    next.resolve();
    if (installations.get(root) === next.promise) installations.delete(root);
  }
}

async function installFiles(
  machine: Machine,
  choice: { mode: Mode; model: string },
  root: string,
  signal: AbortSignal,
  progress: Progress,
  catalog: Catalog,
) {
  const candidate = catalog.models.find((item) => item.id === choice.model);
  if (!candidate)
    throw new Error(
      "This model is no longer available. Go back to setup and choose another model.",
    );
  const model = profile(candidate, choice.mode);
  const assets = programs(machine, catalog);
  const runtime = runtimePath(root, assets);
  await recoverRuntimes(machine, root, runtime);
  const unpacked = await complete(runtime);
  // A saved provider can restart while another program is busy. Only a
  // new selection and a cold launch require free memory right now.
  const hardware = await reportHardware(machine, root, signal, catalog, unpacked);
  const { canInstall, missing } = assess(hardware, model);
  if (!canInstall) throw new Error(missing.join(" "));
  const report: Progress = (message) => progress(`${model.name} · ${message}`);
  for (const archive of assets) await download(archive, root, signal, report);
  if (!unpacked) await unpack(machine, root, runtime, assets, signal, report);
  const owner = NodePath.join(runtime, `owner-${process.pid}`);
  await NodeFSP.writeFile(owner, "", { flag: "wx" }).catch((error: NodeJS.ErrnoException) => {
    if (error.code !== "EEXIST") throw error;
  });
  for (const file of model.files) await download(file, root, signal, report);
  return {
    ...paths(runtime, machine.platform === "win32"),
    model,
    weights: NodePath.join(root, NodePath.basename(model.files[0]!.url)),
  };
}

function serverEnv(machine: Machine, bin: string, device: string) {
  return { ...machine.env, CUDA_VISIBLE_DEVICES: device, LD_LIBRARY_PATH: bin };
}
