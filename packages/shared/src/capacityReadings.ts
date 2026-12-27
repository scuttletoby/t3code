// oxlint-disable effecttsgo/node-builtin-import -- a plain async reader with an injected host; DS3 wraps it in Effect.
/**
 * Fork: dynamic slots' readings: the machine's live state as the capacity rule's input, read through
 * an injectable host (fixtures: `capacity/capacity-readings.json`). No timer, cache or write. A failed
 * or half reading is `null` / `"unreadable"`: never free room. OS gaps: README.md in `capacity/`.
 */
import * as NodeChildProcess from "node:child_process";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";

import type { CapacityLevel, CapacityPsi, SwapActivity } from "./capacityPressure.ts";
import type { CapacityFacts, CapacityPiece, CapacityReservation } from "./capacityRule.ts";

/**
 * A file's text, or why there is none. `missing`: it does not exist. `unsupported`: it exists but the
 * kernel has the feature turned off (EOPNOTSUPP); "none" only for the machine PSI, a failed read
 * everywhere else. `unreadable`: any other failure (EACCES, EIO, ...): never "none".
 */
export type CapacityFileRead =
  | { readonly text: string }
  | { readonly error: "missing" | "unsupported" | "unreadable" };

export interface CapacityHost {
  /** As `HostProcess.Platform` (`linux`, `darwin`, `win32`, ...). */
  readonly platform: string;
  readonly readFile: (path: string) => Promise<CapacityFileRead>;
  /**
   * The names of the folders in a folder; `null` when it cannot be listed. Absent: the host cannot
   * list (`readBesideOoms` then tells no kill apart, the stricter answer).
   */
  readonly readDir?: (path: string) => Promise<ReadonlyArray<string> | null>;
  /** Standard output, or `null` when the command failed, timed out or does not exist. */
  readonly run: (file: string, args: ReadonlyArray<string>) => Promise<string | null>;
  readonly totalMemBytes: () => number;
  readonly freeMemBytes: () => number;
  readonly cpuCount: () => number;
}

/**
 * The cgroup version that holds the memory controller; `null` off Linux or without cgroups;
 * `"unreadable"` when the files that tell them apart could not be read (so a container cap is unknown).
 */
export type CapacityCgroup = "v2" | "v1" | "unreadable" | null;

/** A reading this OS cannot give, and what stands in for it. */
export interface CapacityGap {
  readonly reading: "available" | "swap" | "psi" | "osLevel" | "demand";
  readonly instead: string;
}

/** One read of the machine. Total and available come from the same read (a consistent pair). */
export interface MachineReadings {
  readonly swapActivity?: SwapActivity | null;
  readonly totalMb: number | null;
  readonly availableMb: number | null;
  readonly cpuCores: number | null;
  readonly swap: { readonly totalMb: number; readonly freeMb: number } | null | "unreadable";
  readonly psi: CapacityPsi | null | "unreadable";
  readonly osLevel: CapacityLevel | null | "unreadable";
  readonly cgroup: CapacityCgroup;
  readonly gaps: ReadonlyArray<CapacityGap>;
}

/** One piece's memory now. `gone`: its cgroup ended (between listing and reading): drop it. */
export type PieceDemand =
  | { readonly gone: true }
  | {
      readonly gone: false;
      /** anon + shmem + swap (page cache is not demand); `null` owes the piece's full cost. */
      readonly demandMb: number | null;
      /** `memory.current` and `memory.peak` (with page cache), for cost learning later. */
      readonly currentMb: number | null;
      readonly peakMb: number | null;
    };

const MiB = 1048576;
const CGROUP = "/sys/fs/cgroup";

/** Digits only and a safe integer, else `null`. */
function whole(text: string | undefined): number | null {
  if (text === undefined || !/^\d+$/.test(text)) return null;
  const value = Number(text);
  return Number.isSafeInteger(value) ? value : null;
}

const mbOf = (bytes: number | null): number | null =>
  bytes === null ? null : Math.floor(bytes / MiB);

async function readText(host: CapacityHost, path: string): Promise<CapacityFileRead> {
  try {
    return await host.readFile(path);
  } catch {
    return { error: "unreadable" };
  }
}

async function textOf(host: CapacityHost, path: string): Promise<string | null> {
  const read = await readText(host, path);
  return "text" in read ? read.text : null;
}

/** `Key:   123 kB` from `/proc/meminfo`, in bytes; `null` when absent, cut short or in another unit. */
function meminfoBytes(text: string, key: string): number | null {
  const kb = whole(new RegExp(`^${key}:[ \\t]+(\\d+) kB$`, "m").exec(text)?.[1]);
  return kb === null ? null : kb * 1024;
}

/** `key 123` (bytes) from a cgroup `memory.stat`. */
const statBytes = (text: string, key: string): number | null =>
  whole(new RegExp(`^${key} (\\d+)$`, "m").exec(text)?.[1]);

/** A file holding one number (`memory.current`). */
const oneNumber = (text: string | null): number | null =>
  text === null ? null : whole(/^(\d+)\n?$/.exec(text)?.[1]);

/** `memory.stat` names of the memory a cgroup can give back, cgroup v2 and v1 (v1 has no slab line). */
const HELD_KEYS = {
  v2: [
    "inactive_file",
    "active_file",
    "file_mapped",
    "file_dirty",
    "file_writeback",
    "slab_reclaimable",
  ],
  v1: [
    "total_inactive_file",
    "total_active_file",
    "total_mapped_file",
    "total_dirty",
    "total_writeback",
    null,
  ],
} as const;

/**
 * Bytes of a cgroup's use it cannot give back (`null`: unknown, busy). Free, as the kernel's MemAvailable counts
 * the machine: all of the clean file cache (inactive_file and active_file less mapped, dirty and writeback)
 * and all of slab_reclaimable (MemAvailable holds back only min(half, the low watermark), tens of MB, which the
 * rule's margin covers). A missing line counts as held. Mirrors `capacity_readings.cgroup_held`.
 */
function cgroupHeldBytes(current: string | null, stat: string | null, v1 = false): number | null {
  const now = oneNumber(current);
  if (now === null || stat === null) return null;
  const [inactiveKey, activeKey, mappedKey, dirtyKey, writebackKey, slabKey] =
    HELD_KEYS[v1 ? "v1" : "v2"];
  const inactive = statBytes(stat, inactiveKey);
  if (inactive === null) return null;
  let free = inactive;
  const active = statBytes(stat, activeKey);
  const mapped = statBytes(stat, mappedKey);
  const dirty = statBytes(stat, dirtyKey);
  const writeback = statBytes(stat, writebackKey);
  if (active !== null && mapped !== null && dirty !== null && writeback !== null) {
    free = Math.max(0, inactive + active - mapped - dirty - writeback);
  }
  const slab = slabKey === null ? null : statBytes(stat, slabKey);
  if (slab !== null) free += slab;
  return Math.max(0, now - free);
}

const psiLine = (kind: string) =>
  new RegExp(`^${kind} avg10=(\\d+\\.\\d+) avg60=\\d+\\.\\d+ avg300=\\d+\\.\\d+ total=\\d+$`, "m");

/**
 * A PSI file: `null` when it does not exist or the kernel has PSI turned off, `"unreadable"` when it
 * fails, is broken or is cut short. A box's PSI (`readBoxPsi`) turns `null` into `"unreadable"`
 * itself: there the machine has PSI, so a box without it is not "calm".
 */
function psiOf(read: CapacityFileRead): CapacityPsi | null | "unreadable" {
  if ("error" in read) {
    return read.error === "missing" || read.error === "unsupported" ? null : "unreadable";
  }
  const some = psiLine("some").exec(read.text)?.[1];
  const full = psiLine("full").exec(read.text)?.[1];
  if (some === undefined || full === undefined) return "unreadable";
  const someAvg10Pct = Number(some);
  const fullAvg10Pct = Number(full);
  return someAvg10Pct <= 100 && fullAvg10Pct <= 100 ? { someAvg10Pct, fullAvg10Pct } : "unreadable";
}

/** A safe cgroup path (`/a.slice/b.scope`): below the root, never leaving the cgroup tree. */
function cgroupPath(path: string): string | null {
  if (!path.startsWith("/") || path.includes("\0")) return null;
  const parts = path.split("/").filter((part) => part !== "");
  return parts.length === 0 || parts.some((part) => part === "." || part === "..")
    ? null
    : parts.map((p) => `/${p}`).join("");
}

/** Only a file that does not exist rules a version out; a failed read leaves it unknown. */
async function cgroupVersion(host: CapacityHost): Promise<CapacityCgroup> {
  const [v2, v1] = await Promise.all([
    readText(host, `${CGROUP}/cgroup.controllers`),
    readText(host, `${CGROUP}/memory/memory.stat`),
  ]);
  if ("text" in v2) return "v2";
  if (v2.error !== "missing") return "unreadable";
  if ("text" in v1) return "v1";
  return v1.error === "missing" ? null : "unreadable";
}

/**
 * The cgroup root's memory limit (a container's, read wherever this process sits in it; a real host's
 * root has none, so a unit's own limit is never taken): `null` none, `"unreadable"` unknown.
 * `usedBytes` without the reclaimable page cache; `null` when it cannot be read.
 */
async function containerMemory(
  host: CapacityHost,
  cgroup: CapacityCgroup,
  totalBytes: number | null,
): Promise<
  { readonly limitBytes: number; readonly usedBytes: number | null } | null | "unreadable"
> {
  if (cgroup === "unreadable") return "unreadable";
  if (cgroup === "v2") {
    const max = await readText(host, `${CGROUP}/memory.max`);
    if ("error" in max) return max.error === "missing" ? null : "unreadable";
    if (/^max\n?$/.test(max.text)) return null;
    const limitBytes = oneNumber(max.text);
    if (limitBytes === null) return "unreadable";
    const [current, stat] = await Promise.all([
      textOf(host, `${CGROUP}/memory.current`),
      textOf(host, `${CGROUP}/memory.stat`),
    ]);
    return { limitBytes, usedBytes: cgroupHeldBytes(current, stat) };
  }
  if (cgroup === "v1") {
    const limit = await readText(host, `${CGROUP}/memory/memory.limit_in_bytes`);
    if ("error" in limit) return limit.error === "missing" ? null : "unreadable";
    // "No limit" is a huge number (above 2^53 or above the machine).
    if (/^\d{16,}\n?$/.test(limit.text)) return null;
    const limitBytes = oneNumber(limit.text);
    if (limitBytes === null) return "unreadable";
    if (totalBytes !== null && limitBytes >= totalBytes) return null;
    const [current, stat] = await Promise.all([
      textOf(host, `${CGROUP}/memory/memory.usage_in_bytes`),
      textOf(host, `${CGROUP}/memory/memory.stat`),
    ]);
    return { limitBytes, usedBytes: cgroupHeldBytes(current, stat, true) };
  }
  return null;
}

/**
 * CPU limit of a cgroup v2 namespace root (`cpu.max`, read whenever it exists, as `memory.max`);
 * `null` none, `"unreadable"` broken or the cgroup version unknown.
 */
async function containerCpus(host: CapacityHost, cgroup: CapacityCgroup) {
  if (cgroup === "unreadable") return "unreadable";
  if (cgroup !== "v2") return null;
  const max = await readText(host, `${CGROUP}/cpu.max`);
  if ("error" in max) return max.error === "missing" ? null : "unreadable";
  if (/^max \d+\n?$/.test(max.text)) return null;
  const [, quota, period] = /^(\d+) (\d+)\n?$/.exec(max.text) ?? [];
  const q = whole(quota);
  const p = whole(period);
  return q === null || p === null || p === 0 || q === 0 ? "unreadable" : q / p;
}

const nodeNumber = (read: () => number): number | null => {
  try {
    const value = read();
    return Number.isSafeInteger(value) && value > 0 ? value : null;
  } catch {
    return null;
  }
};

const cpuCoresOf = (host: CapacityHost): number | null => nodeNumber(host.cpuCount);

const NO_DEMAND: CapacityGap = {
  reading: "demand",
  instead: "no per-piece memory without cgroups: every piece owes its full cost",
};

function swapActivity(
  vm: string | null,
  bootId: string | null,
  psi: CapacityFileRead,
): SwapActivity | null {
  const boot = bootId?.trim();
  if (!boot || !vm || !("text" in psi)) return null;
  const inPages = statBytes(vm, "pswpin");
  const outPages = statBytes(vm, "pswpout");
  const directPages = statBytes(vm, "pgscan_direct");
  const fullUs = whole(/^full .* total=(\d+)$/m.exec(psi.text)?.[1]);
  return inPages === null || outPages === null || directPages === null || fullUs === null
    ? null
    : { boot, inPages, outPages, directPages, fullUs };
}

async function readLinux(host: CapacityHost): Promise<MachineReadings> {
  const [meminfoText, cgroup, psiRead, vm, boot] = await Promise.all([
    textOf(host, "/proc/meminfo"),
    cgroupVersion(host),
    readText(host, "/proc/pressure/memory"),
    textOf(host, "/proc/vmstat"),
    textOf(host, "/proc/sys/kernel/random/boot_id"),
  ]);
  const meminfo = meminfoText ?? "";
  let totalBytes = meminfoBytes(meminfo, "MemTotal");
  let availableBytes = meminfoBytes(meminfo, "MemAvailable");
  const [container, cpus] = await Promise.all([
    containerMemory(host, cgroup, totalBytes),
    containerCpus(host, cgroup),
  ]);
  if (container === "unreadable") availableBytes = null;
  else if (container !== null) {
    if (totalBytes !== null) totalBytes = Math.min(totalBytes, container.limitBytes);
    availableBytes =
      container.usedBytes === null || availableBytes === null
        ? null
        : Math.min(availableBytes, Math.max(0, container.limitBytes - container.usedBytes));
  }
  const totalMb = mbOf(totalBytes);
  const availableMb = mbOf(availableBytes);

  const swapTotal = mbOf(meminfoBytes(meminfo, "SwapTotal"));
  const swapFree = mbOf(meminfoBytes(meminfo, "SwapFree"));
  const swap: MachineReadings["swap"] =
    swapTotal === null || swapFree === null || swapFree > swapTotal
      ? "unreadable"
      : swapTotal === 0
        ? null
        : { totalMb: swapTotal, freeMb: swapFree };

  // psi=0 or CONFIG_PSI_DEFAULT_DISABLED: the file is there but EOPNOTSUPP; the machine has no PSI.
  const psi = psiOf(psiRead);
  const hostCpus = cpuCoresOf(host);
  const cpuCores =
    cpus === "unreadable" || hostCpus === null
      ? null
      : cpus === null
        ? hostCpus
        : Math.min(hostCpus, cpus);

  const gaps: Array<CapacityGap> = [];
  if (psi === null) {
    gaps.push({
      reading: "psi",
      instead: "kernel without PSI (or PSI turned off): available memory against the margin only",
    });
  }
  if (cgroup === null) gaps.push(NO_DEMAND);
  return {
    totalMb,
    availableMb:
      availableMb !== null && totalMb !== null && availableMb > totalMb ? null : availableMb,
    cpuCores,
    swap,
    psi,
    swapActivity:
      psi && psi !== "unreadable" && swap && swap !== "unreadable"
        ? swapActivity(vm, boot, psiRead)
        : null,
    osLevel: null,
    cgroup,
    gaps,
  };
}

/** `vm_stat`: free + inactive + speculative pages (what can be used without swapping). */
function darwinAvailableBytes(output: string): number | null {
  const pageSize = whole(/page size of (\d+) bytes/.exec(output)?.[1]);
  const pages = (name: string) =>
    whole(new RegExp(`^Pages ${name}:\\s+(\\d+)\\.$`, "m").exec(output)?.[1]);
  const free = pages("free");
  const inactive = pages("inactive");
  const speculative = pages("speculative");
  if (
    pageSize === null ||
    pageSize === 0 ||
    free === null ||
    inactive === null ||
    speculative === null
  )
    return null;
  const bytes = (free + inactive + speculative) * pageSize;
  return Number.isSafeInteger(bytes) ? bytes : null;
}

const DARWIN_LEVELS: Readonly<Record<string, CapacityLevel>> = {
  "1": "ok",
  "2": "elevated",
  "4": "severe",
};

async function readDarwin(host: CapacityHost): Promise<MachineReadings> {
  const gaps: Array<CapacityGap> = [
    { reading: "psi", instead: "no PSI: the OS memory pressure level" },
    {
      reading: "swap",
      instead: "swap files grow on demand (no fixed size): counted as no swap (wider margin)",
    },
    NO_DEMAND,
  ];
  const totalBytes = nodeNumber(host.totalMemBytes);
  const [vmStat, levelOutput] = await Promise.all([
    run(host, "/usr/bin/vm_stat", []),
    run(host, "/usr/sbin/sysctl", ["-n", "kern.memorystatus_vm_pressure_level"]),
  ]);
  let availableBytes = vmStat === null ? null : darwinAvailableBytes(vmStat);
  if (availableBytes === null) {
    // Free pages alone: always less than really available, never more.
    availableBytes = nodeNumber(host.freeMemBytes);
    gaps.push({ reading: "available", instead: "vm_stat failed: free pages only (an under-read)" });
  }
  const level = levelOutput?.trim();
  const totalMb = mbOf(totalBytes);
  const availableMb = mbOf(availableBytes);
  return {
    totalMb,
    availableMb:
      availableMb !== null && totalMb !== null && availableMb > totalMb ? null : availableMb,
    cpuCores: cpuCoresOf(host),
    swap: null,
    psi: null,
    osLevel:
      level !== undefined && Object.hasOwn(DARWIN_LEVELS, level)
        ? DARWIN_LEVELS[level]!
        : "unreadable",
    cgroup: null,
    gaps,
  };
}

/** Windows and the rest: what Node gives (on Windows `freemem` is available memory with standby). */
function readNodeOnly(host: CapacityHost): MachineReadings {
  const totalMb = mbOf(nodeNumber(host.totalMemBytes));
  const availableMb = mbOf(nodeNumber(host.freeMemBytes));
  return {
    totalMb,
    availableMb:
      availableMb !== null && totalMb !== null && availableMb > totalMb ? null : availableMb,
    cpuCores: cpuCoresOf(host),
    swap: null,
    psi: null,
    osLevel: null,
    cgroup: null,
    gaps: [
      {
        reading: "swap",
        instead: "Node does not give the page file: counted as no swap (wider margin)",
      },
      { reading: "psi", instead: "no PSI: available memory against the margin only" },
      {
        reading: "osLevel",
        instead: "no OS pressure level from Node: available memory against the margin only",
      },
      NO_DEMAND,
    ],
  };
}

async function run(
  host: CapacityHost,
  file: string,
  args: ReadonlyArray<string>,
): Promise<string | null> {
  try {
    return await host.run(file, args);
  } catch {
    return null;
  }
}

/** Reads the machine once: total (live, never kept), available, cores, swap, PSI, OS level. */
export function readMachine(host: CapacityHost): Promise<MachineReadings> {
  if (host.platform === "linux") return readLinux(host);
  if (host.platform === "darwin") return readDarwin(host);
  return Promise.resolve(readNodeOnly(host));
}

/**
 * The memory PSI of a box (the cgroup a piece goes into, `/a.slice`). `null` where the machine has
 * no PSI or no cgroup v2; `"unreadable"` when the box's file is missing, turned off, broken or cut
 * short, or the cgroup version is unknown.
 */
export async function readBoxPsi(
  host: CapacityHost,
  machine: Pick<MachineReadings, "cgroup" | "psi">,
  box: string,
): Promise<CapacityPsi | null | "unreadable"> {
  if (machine.psi === null) return null;
  if (machine.cgroup === "unreadable") return "unreadable";
  if (machine.cgroup !== "v2") return null;
  const path = cgroupPath(box);
  if (path === null) return "unreadable";
  const psi = psiOf(await readText(host, `${CGROUP}${path}/memory.pressure`));
  return psi === null ? "unreadable" : psi;
}

/**
 * The machine held to the `memory.high` / `memory.max` of a box (`/a.slice/b.slice`) and of every
 * cgroup above it (cgroup v2; a capped user account): total to the smallest limit, available to the
 * least room left under one (its use less reclaimable page cache). `max` or a missing file limits
 * nothing; a limit that, or whose use, cannot be read makes available unknown.
 */
export async function withBoxLimits(
  host: CapacityHost,
  machine: MachineReadings,
  box: string,
): Promise<MachineReadings> {
  if (machine.cgroup !== "v2") return machine;
  const parts = cgroupPath(box)?.split("/").filter(Boolean);
  if (parts === undefined) return { ...machine, availableMb: null };
  let { totalMb, availableMb } = machine;
  // Every level's limits at once; then the use of each level that has one, at once.
  const levels = await Promise.all(
    parts.map(async (_, index) => {
      const base = `${CGROUP}/${parts.slice(0, index + 1).join("/")}`;
      let limit: number | null = null;
      let broken = false;
      const reads = await Promise.all(
        ["memory.high", "memory.max"].map((file) => readText(host, `${base}/${file}`)),
      );
      for (const read of reads) {
        if ("error" in read) broken ||= read.error !== "missing";
        else if (!/^max\n?$/.test(read.text)) {
          const value = oneNumber(read.text);
          if (value === null) broken = true;
          else limit = Math.min(limit ?? value, value);
        }
      }
      const held =
        limit === null
          ? null
          : cgroupHeldBytes(
              ...(await Promise.all([
                textOf(host, `${base}/memory.current`),
                textOf(host, `${base}/memory.stat`),
              ])),
            );
      return { limit, broken, held };
    }),
  );
  for (const { limit, broken, held } of levels) {
    if (broken) availableMb = null;
    if (limit === null) continue;
    const roomMb = held === null ? null : mbOf(Math.max(0, limit - held));
    totalMb = totalMb === null ? null : Math.min(totalMb, mbOf(limit) ?? totalMb);
    availableMb = availableMb === null || roomMb === null ? null : Math.min(availableMb, roomMb);
  }
  return { ...machine, totalMb, availableMb };
}

/**
 * The OOM kills of a box's processes (`memory.events` `oom_kill`, which counts them below the box
 * too and by any OOM killer, the kernel's or the box's own cap). `null` without cgroup v2, or when
 * the file is missing or broken.
 */
export async function readBoxOomKills(
  host: CapacityHost,
  cgroup: CapacityCgroup,
  box: string,
): Promise<number | null> {
  if (cgroup !== "v2") return null;
  const path = cgroupPath(box);
  if (path === null) return null;
  const read = await readText(host, `${CGROUP}${path}/memory.events`);
  const match = "text" in read ? /^oom_kill (\d+)$/m.exec(read.text) : null;
  return match === null ? null : Number(match[1]);
}

/** A cgroup's `memory.events`: OOM events at its own or a lower cap (`oom`) and OOM kills below it. */
export interface CgroupOoms {
  readonly oom: number;
  readonly kills: number;
}

/** Cgroups read beside a box at most (a host with more is read up to this many, the rest not told apart). */
const BESIDE_MAX = 512;
/**
 * Reads that do not wait on each other start together: on a busy server each read waits several
 * event-loop turns, so a hundred in a row took seconds. Cgroups go this many at once (beside a
 * box, or pieces), so a host with hundreds never holds hundreds of files open.
 */
export const CGROUPS_AT_ONCE = 64;

/** `read` of every item, `size` at a time, in order. */
export async function inGroups<A, B>(
  items: ReadonlyArray<A>,
  size: number,
  read: (item: A) => Promise<B>,
): Promise<Array<B>> {
  const out: Array<B> = [];
  for (let start = 0; start < items.length; start += size) {
    out.push(...(await Promise.all(items.slice(start, start + size).map(read))));
  }
  return out;
}

/**
 * The `memory.events` OOM counts of every cgroup beside the root-to-`box` path, each for its whole
 * subtree: a kill at a cap there is no pressure on the box. `null`: not cgroup v2, cannot list or a
 * bad box; an unlisted level or a missing or broken file is left out (its kills count).
 */
export async function readBesideOoms(
  host: CapacityHost,
  cgroup: CapacityCgroup,
  box: string,
): Promise<Record<string, CgroupOoms> | null> {
  if (cgroup !== "v2" || host.readDir === undefined) return null;
  const parts = cgroupPath(box)?.split("/").filter(Boolean);
  if (parts === undefined) return null;
  const readDir = host.readDir;
  const parents = parts.map((_, depth) =>
    parts
      .slice(0, depth)
      .map((part) => `/${part}`)
      .join(""),
  );
  // Every level listed at once, then the files read at once (in groups).
  const listed = await Promise.all(parents.map((parent) => readDir(`${CGROUP}${parent}`)));
  const paths: Array<string> = [];
  for (const [depth, names] of listed.entries()) {
    for (const name of names ?? []) {
      const path = cgroupPath(`${parents[depth]}/${name}`);
      if (name === parts[depth] || path === null || paths.length >= BESIDE_MAX) continue;
      paths.push(path);
    }
  }
  const texts = await inGroups(paths, CGROUPS_AT_ONCE, (path) =>
    textOf(host, `${CGROUP}${path}/memory.events`),
  );
  const counts: Record<string, CgroupOoms> = {};
  for (const [index, text] of texts.entries()) {
    const oom = text === null ? null : /^oom (\d+)$/m.exec(text);
    const kills = text === null ? null : /^oom_kill (\d+)$/m.exec(text);
    if (oom && kills) counts[paths[index]!] = { oom: Number(oom[1]), kills: Number(kills[1]) };
  }
  return counts;
}

/** One piece's memory from its cgroup (`/a.slice/b.scope`). A missing swap part counts 0 (owes more). */
export async function readPieceDemand(
  host: CapacityHost,
  cgroup: CapacityCgroup,
  scope: string,
): Promise<PieceDemand> {
  const unknown = { gone: false, demandMb: null, currentMb: null, peakMb: null } as const;
  const path = cgroupPath(scope);
  if (cgroup === null || cgroup === "unreadable" || path === null) return unknown;
  const v2 = cgroup === "v2";
  const base = v2 ? `${CGROUP}${path}` : `${CGROUP}/memory${path}`;
  const [stat, swapText, currentText, peakText] = await Promise.all([
    readText(host, `${base}/memory.stat`),
    v2 ? textOf(host, `${base}/memory.swap.current`) : null,
    textOf(host, `${base}/${v2 ? "memory.current" : "memory.usage_in_bytes"}`),
    textOf(host, `${base}/${v2 ? "memory.peak" : "memory.max_usage_in_bytes"}`),
  ]);
  if ("error" in stat) return stat.error === "missing" ? { gone: true } : unknown;
  const anon = statBytes(stat.text, v2 ? "anon" : "total_rss");
  const shmem = statBytes(stat.text, v2 ? "shmem" : "total_shmem");
  const swap = v2 ? oneNumber(swapText) : statBytes(stat.text, "total_swap");
  const current = oneNumber(currentText);
  const peak = oneNumber(peakText);
  return {
    gone: false,
    demandMb: anon === null || shmem === null ? null : mbOf(anon + shmem + (swap ?? 0)),
    currentMb: mbOf(current),
    peakMb: mbOf(peak),
  };
}

/** The rule's input: one machine read plus what the caller knows (its pieces, caps, box). */
export function capacityFactsOf(
  machine: MachineReadings,
  known: {
    readonly pieceCaps: boolean;
    readonly pieces: ReadonlyArray<CapacityPiece> | null;
    readonly boxPsi?: CapacityPsi | null | "unreadable";
    readonly reservations?: ReadonlyArray<CapacityReservation> | null;
  },
): CapacityFacts {
  const { totalMb, availableMb, cpuCores, swap, psi, osLevel } = machine;
  return {
    totalMb,
    availableMb,
    cpuCores,
    swap,
    psi,
    osLevel,
    ...(machine.swapActivity ? { swapActivity: machine.swapActivity } : {}),
    ...known,
  };
}

/**
 * How the real host sorts a failed file read (Node's `error.code`): only "does not exist" is
 * `missing`, only "turned off in the kernel" is `unsupported`; every other error is `unreadable`, so
 * an EACCES on `memory.max` never reads as "no limit".
 */
export function capacityFileError(code: unknown): "missing" | "unsupported" | "unreadable" {
  if (code === "ENOENT" || code === "ENOTDIR") return "missing";
  if (code === "ENOTSUP" || code === "EOPNOTSUPP") return "unsupported";
  return "unreadable";
}

/** The real host: files, commands (2 s limit) and Node's numbers; `platform` from HostProcess. */
export function nodeCapacityHost(platform: string): CapacityHost {
  return {
    platform,
    readFile: async (path) => {
      try {
        return { text: await NodeFSP.readFile(path, "utf8") };
      } catch (error) {
        return { error: capacityFileError((error as NodeJS.ErrnoException | undefined)?.code) };
      }
    },
    readDir: async (path) => {
      try {
        const entries = await NodeFSP.readdir(path, { withFileTypes: true });
        return entries.filter((entry) => entry.isDirectory()).map((entry) => entry.name);
      } catch {
        return null;
      }
    },
    run: (file, args) =>
      new Promise((resolve) => {
        NodeChildProcess.execFile(
          file,
          [...args],
          { timeout: 2000, maxBuffer: MiB, windowsHide: true },
          (error, stdout) => resolve(error ? null : stdout),
        );
      }),
    totalMemBytes: () => NodeOS.totalmem(),
    freeMemBytes: () => NodeOS.freemem(),
    cpuCount: () => NodeOS.availableParallelism(),
  };
}
