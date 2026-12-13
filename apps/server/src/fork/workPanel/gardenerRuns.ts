// oxlint-disable effecttsgo/node-builtin-import -- reads the gardener's own files outside the server's state, as fork-kit/gardener writes them.
/**
 * Fork (fleet activity, fork issue 1548): each gardener project's last run, read only from the
 * machine file's `gardener` section and each `<stateDir>/<name>/state.json` (fork-kit/gardener).
 * No section: no gardeners. One unreadable state file gives that project alone a failed row.
 */
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import type { ForkGardenerRun } from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";

/** The most projects one answer lists. */
const MAX_GARDENER_RUNS = 50;
/** A daily run older than this missed at least one day: the row says failed. */
export const GARDENER_LATE_MS = 48 * 60 * 60 * 1000;
/** The state file version this reader knows (fork-kit/gardener cli.py `STATE_VERSION`). */
const STATE_VERSION = 1;

const NAME = /^[a-z0-9._-]+$/u;
const REPO = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/u;

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const idText = (value: unknown): string | null =>
  typeof value === "string" && value.length > 0 && value.trim() === value ? value : null;

const count = (value: unknown): number =>
  typeof value === "number" && Number.isInteger(value) && value > 0 ? value : 0;

/** The machine file's path, as fork-kit/common/machine_file.py fixes it per platform (Node takes `/` on Windows). */
const machineFilePath = (platform: NodeJS.Platform): string | null =>
  platform === "linux"
    ? "/etc/fork-kit/machine.json"
    : platform === "darwin"
      ? "/Library/Application Support/fork-kit/machine.json"
      : platform === "win32"
        ? "C:/ProgramData/fork-kit/machine.json"
        : null;

/** A project of the `gardener` section as this reader needs it. */
export interface GardenerProject {
  readonly name: string;
  readonly threadId: string | null;
  readonly reportRepo: string | null;
}

/**
 * The section's state folder and projects. A project without a usable `name` is left out; a bad
 * `thread` or `reportRepo` reads as none. `null`: no section here.
 */
function gardenerSection(
  machineFile: unknown,
  home: string,
): { readonly stateDir: string; readonly projects: ReadonlyArray<GardenerProject> } | null {
  const section = isRecord(machineFile) ? machineFile.gardener : undefined;
  if (!isRecord(section) || !Array.isArray(section.projects)) return null;
  const dir = idText(section.stateDir) ?? "~/.local/state/gardener";
  const projects = section.projects.flatMap((project): Array<GardenerProject> => {
    if (!isRecord(project)) return [];
    const name = idText(project.name);
    if (name === null || !NAME.test(name)) return [];
    const repo = idText(project.reportRepo);
    return [
      {
        name,
        threadId: idText(project.thread),
        reportRepo: repo !== null && REPO.test(repo) ? repo : null,
      },
    ];
  });
  return { stateDir: dir.replace(/^~(?=$|\/)/u, home), projects };
}

/** A count the gardener saved: an integer, 0 or more; `null`: anything else. */
const savedCount = (value: unknown): number | null =>
  typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : null;

/**
 * Why the report issue counts as not written (`null`: written, being written, or none due), per
 * cli.py `send_report`: written = not pending, 0 tries; given up = not pending with tries left as
 * they were (old `issue` kept); the run's own write starts at pending with 0 tries.
 */
function reportProblem(project: GardenerProject, state: Readonly<Record<string, unknown>>) {
  const due = project.reportRepo !== null || idText(state.reportRepo) !== null;
  if (!due) return null;
  const pending = state.reportPending;
  const tries = savedCount(state.reportTries);
  if (typeof pending !== "boolean" || tries === null) {
    return "its state file does not say whether its report issue was written.";
  }
  if (tries === 0) return null;
  return pending
    ? "its report issue was not written yet; the gardener tries again on its next ticks."
    : `its report issue could not be written (${tries} tries); the next day's run tries again.`;
}

/**
 * One project's row from its state file (`undefined`: no file, `null`: unreadable). The issue link
 * is given only while the state's `reportRepo` is the config's, as the gardener itself writes there,
 * and only once this run's report is written: until then `issue` is an older day's.
 */
function gardenerRun(project: GardenerProject, state: unknown, now: number): ForkGardenerRun {
  const base = {
    name: project.name,
    threadId: project.threadId as ForkGardenerRun["threadId"],
    findings: 0,
    reportUrl: null,
  };
  if (state === undefined) {
    return { ...base, lastRunAt: null, result: null, why: null };
  }
  if (!isRecord(state) || state.version !== STATE_VERSION) {
    return {
      ...base,
      lastRunAt: null,
      result: "failed",
      why: "its state file cannot be read here (broken, or of another gardener version).",
    };
  }
  const at = typeof state.lastRun === "string" ? Date.parse(state.lastRun) : Number.NaN;
  const lastRunAt = Number.isFinite(at) && at >= 0 ? at : null;
  const report = reportProblem(project, state);
  const written = report === null && state.reportPending !== true;
  const issue = count(state.issue);
  const reportUrl =
    written && project.reportRepo !== null && state.reportRepo === project.reportRepo && issue > 0
      ? `https://github.com/${project.reportRepo}/issues/${issue}`
      : null;
  const findings = count(state.findings);
  const why =
    lastRunAt === null
      ? null
      : now - lastRunAt > GARDENER_LATE_MS
        ? "no run for over two days: its daily run failed or did not start."
        : report;
  return {
    ...base,
    findings,
    reportUrl,
    lastRunAt,
    result: lastRunAt === null ? null : why !== null ? "failed" : findings > 0 ? "findings" : "ok",
    why,
  };
}

const readJson = async (path: string): Promise<unknown> => {
  let text: string;
  try {
    text = await NodeFSP.readFile(path, "utf8");
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "ENOENT" ? undefined : null;
  }
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return null;
  }
};

/**
 * Reads the gardeners now; `undefined` when this machine has no gardener section. `path` defaults to
 * this OS's machine file.
 */
export const readGardenerRuns = (
  path?: string | null,
  home: string = NodeOS.homedir(),
): Effect.Effect<ReadonlyArray<ForkGardenerRun> | undefined> =>
  Effect.flatMap(Effect.all([Clock.currentTimeMillis, HostProcess.Platform]), ([now, platform]) =>
    Effect.promise(async () => {
      const file = path === undefined ? machineFilePath(platform) : path;
      if (file === null) return undefined;
      const machineFile = await readJson(file);
      const section = gardenerSection(machineFile, home);
      if (section === null || section.projects.length === 0) return undefined;
      // oxlint-disable-next-line effecttsgo/promise-all-in-effect -- bounded by MAX_GARDENER_RUNS small local file reads.
      return Promise.all(
        section.projects
          .slice(0, MAX_GARDENER_RUNS)
          .map(async (project) =>
            gardenerRun(
              project,
              await readJson(NodePath.join(section.stateDir, project.name, "state.json")),
              now,
            ),
          ),
      );
    }),
  );
