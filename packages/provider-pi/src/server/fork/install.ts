// oxlint-disable effecttsgo/node-builtin-import -- Keep the native download, streamed SHA-256, disk capacity and archive process on the same cancellable Node boundary.
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";
import * as NodeStreamPromises from "node:stream/promises";
import * as NodeUtil from "node:util";
import { archives, models, type Asset, type LocalModel } from "./catalog.ts";

import type { LocalModelMode as Mode, LocalModelReport } from "@t3tools/contracts";
const run = NodeUtil.promisify(NodeChildProcess.execFile);
const GiB = 1024 ** 3;
type Progress = (message: string) => void;

export interface Machine {
  platform: NodeJS.Platform;
  arch: string;
  env: NodeJS.ProcessEnv;
  totalMemory: () => number;
  availableMemory: () => number;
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
  remaining: Map<string, number>;
}

export function suggest(
  hardware: Hardware,
  mode: Mode,
  candidates: LocalModel[] = models,
): LocalModelReport {
  const { ram, freeRam, cards, disk, runtimeBytes, remaining } = hardware;
  const gpu =
    cards.map((card) => `${card.name} (${card.vram} MB, ${card.freeVram} MB free)`).join(", ") ||
    "Graphics memory unknown";
  const summary = `${gpu} · ${Math.round(ram / GiB)} GB RAM (${Math.floor(freeRam / GiB)} GB free) · ${Math.floor(disk / 1e9)} GB disk free`;
  let suggested = false;
  const choices = candidates
    .filter((model) => model.mode === mode || model.mode === "both")
    .map((model) => {
      const bytes =
        runtimeBytes +
        (remaining.get(model.id) ?? model.files.reduce((sum, file) => sum + file.size, 0));
      const downloadGB = Math.ceil(bytes / 1e8) / 10;
      const requiredGB = Math.ceil((bytes + 2 * GiB) / 1e9);
      const missing = [];
      if (!cards.some((card) => card.vram >= model.vramMiB))
        missing.push(`${Math.round(model.vramMiB / 1024)} GB NVIDIA graphics memory`);
      if (ram < model.ramGiB * GiB) missing.push(`${model.ramGiB + 1} GB RAM`);
      if (disk < bytes + 2 * GiB) missing.push(`${requiredGB} GB free disk`);
      const fits =
        !missing.length && freeRam >= model.freeRamGiB * GiB && !!selectCard(cards, model);
      const fitMessage = missing.length
        ? `Needs ${missing.join(", ")}.`
        : !fits
          ? `Close a game or another large program. Needs ${model.freeRamGiB} GB free RAM and ${model.freeVramMiB} MB free graphics memory.`
          : mode === "room"
            ? "Estimated to fit with room for other programs."
            : "Estimated to fit with the current free memory.";
      const limits = `${model.freeRamGiB} GB free RAM, ${model.freeVramMiB} MB free graphics memory and ${requiredGB} GB free disk.`;
      const reason = [model.note, fitMessage, fits ? limits : ""].filter(Boolean).join(" ");
      const pick = fits && !suggested;
      suggested ||= pick;
      return { id: model.id, name: model.name, reason, downloadGB, fits, suggested: pick };
    });
  return { summary, choices };
}

export function selectCard(cards: Card[], model: LocalModel) {
  return cards
    .filter((card) => card.vram >= model.vramMiB && card.freeVram >= model.freeVramMiB)
    .sort((a, b) => b.freeVram - a.freeVram)[0];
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
      return { uuid: uuid.trim(), name: name.trim(), vram: Number(memory), freeVram: Number(free) };
    })
    .filter((row) => row.uuid && Number.isFinite(row.vram) && Number.isFinite(row.freeVram));
}

export async function launchEnv(
  machine: Machine,
  bin: string,
  model: LocalModel,
  signal: AbortSignal,
) {
  const gpu = selectCard(await graphicsCards(signal), model);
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
  const valid = async (path: string) => {
    if ((await length(path)) !== asset.size) return false;
    progress(`Checking ${name}…`);
    return (await hashFile(path, signal)) === asset.sha256;
  };
  if (await valid(target)) return target;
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
  return target;
}

export async function inspect(machine: Machine, mode: Mode, root: string, signal: AbortSignal) {
  if (machine.arch !== "x64" || (machine.platform !== "linux" && machine.platform !== "win32")) {
    throw new Error("Local models need 64-bit Windows or Linux on an Intel or AMD processor.");
  }
  const platform = machine.platform;
  const cards = await graphicsCards(signal);
  const disk = await NodeFSP.statfs(NodePath.dirname(root));
  let runtimeBytes = 0;
  const missing = async (asset: Asset) => {
    const path = NodePath.join(root, NodePath.basename(asset.url));
    return (
      asset.size - Math.min(asset.size, Math.max(await length(path), await length(path + ".part")))
    );
  };
  for (const asset of archives[platform]) runtimeBytes += await missing(asset);
  const required = new Map<string, number>();
  for (const model of models) {
    let remaining = 0;
    for (const asset of model.files) remaining += await missing(asset);
    required.set(model.id, remaining);
  }
  return suggest(
    {
      cards,
      ram: machine.totalMemory(),
      freeRam: machine.availableMemory(),
      disk: disk.bavail * disk.bsize,
      runtimeBytes,
      remaining: required,
    },
    mode,
  );
}

export async function install(
  machine: Machine,
  choice: { mode: Mode; model: string },
  root: string,
  runtime: string,
  signal: AbortSignal,
  progress: Progress,
) {
  const reportNow = await inspect(machine, choice.mode, root, signal);
  const selected = reportNow.choices.find((item) => item.id === choice.model);
  const model = models.find((item) => item.id === choice.model);
  if (!selected?.fits || !model)
    throw new Error(selected?.reason ?? "Select an available model in Settings → Providers.");
  const platform = machine.platform === "win32" ? "win32" : "linux";

  const report: Progress = (message) => progress(`${model.name} · ${message}`);
  const win = platform === "win32";
  const piDir = NodePath.join(runtime, "pi");
  const bin = NodePath.join(runtime, "server");
  await NodeFSP.mkdir(piDir, { recursive: true });
  await NodeFSP.mkdir(bin, { recursive: true });
  const agentDir = NodePath.join(root, "agent");
  const tools = NodePath.join(agentDir, "bin");
  await NodeFSP.mkdir(tools, { recursive: true });
  const destinations = { pi: piDir, server: bin, tools };
  for (const archive of archives[platform]) {
    const file = await download(archive, root, signal, report);
    report(`Unpacking ${NodePath.basename(file)}…`);
    await run(
      "tar",
      [
        "-xf",
        file,
        "-C",
        destinations[archive.destination],
        ...(win && archive.destination !== "tools" ? [] : ["--strip-components=1"]),
      ],
      { windowsHide: true, signal },
    );
  }
  const piPath = NodePath.join(piDir, win ? "pi.exe" : "pi");
  const serverPath = NodePath.join(bin, win ? "llama-server.exe" : "llama-server");
  for (const program of [
    piPath,
    ...["rg", "fd"].map((name) => NodePath.join(tools, win ? name + ".exe" : name)),
  ]) {
    await run(program, ["--version"], {
      windowsHide: true,
      signal,
      timeout: 30000,
      env: { ...machine.env, PI_CODING_AGENT_DIR: agentDir },
    });
  }
  const env = await launchEnv(machine, bin, model, signal);
  const devices = await run(serverPath, ["--list-devices"], {
    windowsHide: true,
    signal,
    timeout: 30000,
    env,
  }).catch(() => {
    throw new Error(
      win
        ? "llama.cpp could not start. Check the NVIDIA driver and Microsoft Visual C++ x64 runtime."
        : "llama.cpp could not start. Check the NVIDIA driver and system libraries.",
    );
  });
  if (!/CUDA0:/.test(devices.stdout + devices.stderr))
    throw new Error("llama.cpp could not use this graphics card. Check your NVIDIA driver.");
  for (const file of model.files) await download(file, root, signal, report);
  return {
    model,
    piPath,
    serverPath,
    bin,
    weights: NodePath.join(root, NodePath.basename(model.files[0]!.url)),
  };
}

function serverEnv(machine: Machine, bin: string, device: string) {
  return { ...machine.env, CUDA_VISIBLE_DEVICES: device, LD_LIBRARY_PATH: bin };
}
