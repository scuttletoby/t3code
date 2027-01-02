// oxlint-disable effecttsgo/node-builtin-import -- Keep the native download, streamed SHA-256, disk capacity and archive process on the same cancellable Node boundary.
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";
import * as NodeStreamPromises from "node:stream/promises";
import * as NodeUtil from "node:util";
import { recoverRuntimes, inUse } from "./ownership.ts";
import {
  archives,
  models,
  type Asset,
  type Evidence,
  type LocalModel,
  type Setting,
} from "./catalog.ts";

import type { LocalModelMode as Mode, LocalModelWish, LocalModelReport } from "@t3tools/contracts";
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

export interface Card {
  uuid: string;
  name: string;
  vram: number;
  freeVram: number;
}
interface Hardware {
  ram: number;
  freeRam: number;
  cards: Card[];
  disk?: number;
  runtimeBytes: number;
  unpackBytes?: number;
  remaining: Map<string, number>;
}

function formatGB(value: number) {
  const rounded = Math.round(value * 10) / 10;
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
}

function floorGB(value: number) {
  const floored = Math.floor(value * 10) / 10;
  return Number.isInteger(floored) ? String(floored) : floored.toFixed(1);
}

function usableCards(cards: Card[]) {
  return cards.filter((card) => Number.isFinite(card.vram) && card.vram > 0);
}

function cardCapacity(setting: Setting) {
  return Math.max(setting.cardGiB ?? 0, setting.freeVramGiB);
}

function bestCard(cards: Card[], setting: Setting) {
  return usableCards(cards)
    .filter(
      (card) =>
        card.vram / 1024 >= cardCapacity(setting) &&
        Number.isFinite(card.freeVram) &&
        card.freeVram >= 0,
    )
    .sort((a, b) => b.freeVram - a.freeVram)[0];
}

export function selectCard(cards: Card[], setting: Setting) {
  const best = bestCard(cards, setting);
  return best && best.freeVram / 1024 >= setting.freeVramGiB ? best : undefined;
}

// Says how we know the numbers, never that this computer was measured.
function evidenceLabel(evidence: Evidence, fits: boolean, mode: Mode) {
  const source = {
    measured: "Memory use measured in our trial.",
    calculated: "Memory use calculated, not yet tried at this setting.",
    estimate: "Memory use estimated, not yet tried.",
  }[evidence];
  if (!fits) return source;
  return `${source} Fits now${mode === "room" ? " with room for other programs" : ""}.`;
}

function assess(hardware: Hardware, candidate: LocalModel, setting: Setting) {
  const { ram, freeRam, cards, disk, runtimeBytes, remaining } = hardware;
  const bytes =
    runtimeBytes +
    (remaining.get(candidate.id) ?? candidate.files.reduce((sum, file) => sum + file.size, 0));
  const required = bytes + (hardware.unpackBytes ?? 2 * GiB);
  const diskGB = Math.ceil(required / 1e9);
  const capacity = cardCapacity(setting);
  const largest = Math.max(0, ...usableCards(cards).map((card) => card.vram)) / 1024;
  const best = bestCard(cards, setting);
  const missing: string[] = [];
  let tooBig = false;
  if (!largest) missing.push("Cannot check NVIDIA graphics memory.");
  else if (largest < capacity) {
    tooBig = true;
    missing.push(
      `Needs ${formatGB(capacity)} GB graphics memory on one card, ${floorGB(largest)} GB installed on the largest.`,
    );
  }
  if (!Number.isFinite(ram) || ram <= 0) missing.push("Cannot check usable RAM.");
  else if (ram < setting.ramGiB * GiB) {
    tooBig = true;
    missing.push(
      `Needs ${formatGB(setting.ramGiB)} GB of usable RAM, ${floorGB(ram / GiB)} GB installed.`,
    );
  }
  if (disk !== undefined) {
    if (!Number.isFinite(disk) || disk < 0) missing.push("Cannot check free disk space.");
    else if (disk < required)
      missing.push(`Needs ${diskGB} GB free disk space, ${Math.floor(disk / 1e9)} GB free now.`);
  }
  const canInstall = missing.length === 0;
  if (canInstall) {
    if (!best) missing.push("Cannot check free graphics memory.");
    else if (best.freeVram / 1024 < setting.freeVramGiB)
      missing.push(
        `Needs ${formatGB(setting.freeVramGiB)} GB free graphics memory, ${floorGB(best.freeVram / 1024)} GB free now.`,
      );
    if (!Number.isFinite(freeRam) || freeRam < 0) missing.push("Cannot check free RAM.");
    else if (freeRam < setting.freeRamGiB * GiB)
      missing.push(
        `Needs ${formatGB(setting.freeRamGiB)} GB free RAM, ${floorGB(freeRam / GiB)} GB free now.`,
      );
  }
  return {
    setting,
    canInstall,
    tooBig,
    fits: missing.length === 0,
    canClosePrograms: canInstall && Boolean(best) && Number.isFinite(freeRam) && freeRam >= 0,
    missing,
    diskGB,
    downloadGB: Math.ceil(bytes / 1e8) / 10,
  };
}

function evaluate(hardware: Hardware, candidate: LocalModel, mode: Mode) {
  const check = (of: Mode) =>
    candidate.settings[of].map((setting) => assess(hardware, candidate, setting));
  const results = check(mode);
  const result =
    results.find((item) => item.fits) ??
    results.findLast((item) => item.canInstall) ??
    results.at(-1)!;
  if (!result.tooBig) return result;
  const why =
    mode === "room" && check("full").some((item) => !item.tooBig)
      ? "Try turning on “Use all of this computer” when other programs are closed."
      : "Too big for this computer.";
  return { ...result, missing: [why, ...result.missing] };
}

const keptFiles = "Your downloaded files are kept. Pick another model in Settings → Providers.";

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
          `${card.name} (${formatGB(card.vram / 1024)} GB, ${Number.isFinite(card.freeVram) && card.freeVram >= 0 ? floorGB(card.freeVram / 1024) + " GB free" : "free memory unknown"})`,
      )
      .join(", ") || "No supported NVIDIA card detected. Check the driver and try again.";
  const ramSummary =
    Number.isFinite(ram) && ram > 0
      ? `${formatGB(ram / GiB)} GB RAM (${Number.isFinite(freeRam) && freeRam >= 0 ? floorGB(freeRam / GiB) + " GB free" : "free memory unknown"})`
      : "RAM unknown";
  const diskSummary =
    disk !== undefined && Number.isFinite(disk) && disk >= 0
      ? `${Math.floor(disk / 1e9)} GB disk free`
      : "disk free unknown";
  const summary = `${gpu} · ${ramSummary} · ${diskSummary}`;
  let suggested = false;
  const choices = candidates.map((candidate) => {
    const { setting, fits, canClosePrograms, missing, diskGB, downloadGB } = evaluate(
      hardware,
      candidate,
      mode,
    );
    const pick = fits && !suggested && candidate.abilities.includes(wish);
    suggested ||= pick;
    const limits = `Needs ${formatGB(setting.freeRamGiB)} GB free RAM, ${formatGB(setting.freeVramGiB)} GB free graphics memory and ${diskGB} GB free disk space.`;
    const details = canClosePrograms
      ? [...missing, "Close other programs and check again."].join(" ")
      : missing.join(" ");
    const reason = [
      candidate.note,
      evidenceLabel(setting.evidence, fits, mode),
      fits ? limits : details,
    ]
      .filter(Boolean)
      .join(" ");
    return {
      id: candidate.id,
      name: candidate.name,
      abilities: candidate.abilities,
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

export async function prepareLaunch(
  machine: Machine,
  bin: string,
  candidate: LocalModel,
  mode: Mode,
  signal: AbortSignal,
) {
  const cards = await (machine.cards ?? graphicsCards)(signal);
  const hardware: Hardware = {
    ram: machine.totalMemory(),
    freeRam: machine.availableMemory(),
    cards,
    runtimeBytes: 0,
    unpackBytes: 0,
    remaining: new Map([[candidate.id, 0]]),
  };
  const { setting, tooBig, canClosePrograms, missing } = evaluate(hardware, candidate, mode);
  const gpu = missing.length ? undefined : selectCard(cards, setting);
  if (!gpu) {
    const next = tooBig
      ? keptFiles
      : canClosePrograms
        ? "Close a game or another large program, or pick a smaller model in Settings → Providers."
        : "Send the message again to check once more.";
    throw new Error(["The model did not start.", ...missing, next].join(" "));
  }
  return { env: serverEnv(machine, bin, gpu.uuid), card: gpu, setting };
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
  const assets = programs(machine, catalog);
  const runtime = runtimePath(root, assets);
  await recoverRuntimes(machine, root, runtime);
  const unpacked = await complete(runtime);
  // A saved provider can restart while another program is busy. Only a
  // new selection and a cold launch require free memory right now.
  const hardware = await reportHardware(machine, root, signal, catalog, unpacked);
  const { canInstall, tooBig, missing } = evaluate(hardware, candidate, choice.mode);
  if (!canInstall) throw new Error([...missing, ...(tooBig ? [keptFiles] : [])].join(" "));
  const report: Progress = (message) => progress(`${candidate.name} · ${message}`);
  for (const archive of assets) await download(archive, root, signal, report);
  if (!unpacked) await unpack(machine, root, runtime, assets, signal, report);
  const owner = NodePath.join(runtime, `owner-${process.pid}`);
  await NodeFSP.writeFile(owner, "", { flag: "wx" }).catch((error: NodeJS.ErrnoException) => {
    if (error.code !== "EEXIST") throw error;
  });
  for (const file of candidate.files) await download(file, root, signal, report);
  return {
    ...paths(runtime, machine.platform === "win32"),
    model: candidate,
    mode: choice.mode,
    weights: NodePath.join(root, NodePath.basename(candidate.files[0]!.url)),
  };
}

function serverEnv(machine: Machine, bin: string, device: string) {
  return { ...machine.env, CUDA_VISIBLE_DEVICES: device, LD_LIBRARY_PATH: bin };
}
