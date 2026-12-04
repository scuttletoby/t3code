// @effect-diagnostics nodeBuiltinImport:off - reads the slot filler's own files outside the server's state, as fork-kit/slot-filler writes them.
/**
 * Fork (work panel, fork issue 1533): this machine's slot filler queue and why each item waits,
 * read only from the filler's config, queue folders and `stateDir/notes.json` (fork-kit/slot-filler
 * README). No config: no queue. One unreadable item is left out, never the whole queue.
 */
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import type { ForkSlotQueue, ForkSlotQueueItem } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

/** The most items one answer lists; the rest are counted in `more`. */
export const MAX_SLOT_QUEUE_ITEMS = 100;
const MAX_WHY = 300;

/** One `.json` item file as read: its name and parsed body (`undefined`: unreadable). */
export interface SlotQueueFile {
  readonly name: string;
  readonly body: unknown;
}

const text = (value: unknown): string | null =>
  typeof value === "string" && value.trim() !== "" ? value.trim() : null;

/** `~` and `$VAR` / `${VAR}`, as the filler expands its paths. */
export const expandFillerPath = (
  value: string,
  env: Readonly<Record<string, string | undefined>>,
  home: string,
): string =>
  value
    .replace(/^~(?=$|\/)/, home)
    .replace(/\$\{(\w+)\}|\$(\w+)/g, (all, braced, bare) => env[braced ?? bare] ?? all);

/** "waiting <id>: why" reads as "why"; any other line (refused, kept, ...) stays whole. */
const whyOf = (line: unknown, id: string, source: ForkSlotQueueItem["source"]): string | null => {
  const raw = text(line);
  if (raw === null) return null;
  const prefixes = [`waiting ${id}: `, `waiting ${source}/${id}.json: `, `waiting backlog/${id}: `];
  const prefix = prefixes.find((p) => raw.startsWith(p));
  const why = prefix === undefined ? raw : raw.slice(prefix.length);
  return why.length > MAX_WHY ? `${why.slice(0, MAX_WHY - 1)}…` : why;
};

/**
 * The queue from the files: every queue item, and each backlog item the filler has a line for (a
 * backlog item with none is not due). A thread's own `parentThreadId` wins over the config's.
 */
export function slotQueueFromFiles(input: {
  readonly defaultParent: string | null;
  readonly notes: unknown;
  readonly notesAt: number | null;
  readonly queue: ReadonlyArray<SlotQueueFile>;
  readonly backlog: ReadonlyArray<SlotQueueFile>;
}): ForkSlotQueue {
  const notes =
    typeof input.notes === "object" && input.notes !== null && !Array.isArray(input.notes)
      ? (input.notes as Record<string, unknown>)
      : {};
  const items: Array<ForkSlotQueueItem> = [];
  const add = (file: SlotQueueFile, source: ForkSlotQueueItem["source"]) => {
    if (!file.name.endsWith(".json") || typeof file.body !== "object" || file.body === null) return;
    const id = file.name.slice(0, -".json".length).trim();
    if (id === "") return;
    const line = notes[`${source === "queue" ? "item" : "backlog"}/${file.name}`];
    if (source === "backlog" && text(line) === null) return;
    const own = text((file.body as Record<string, unknown>).parentThreadId);
    items.push({
      id,
      source,
      parentThreadId: (own ?? input.defaultParent) as ForkSlotQueueItem["parentThreadId"],
      why: whyOf(line, id, source),
    });
  };
  for (const file of input.queue) add(file, "queue");
  for (const file of input.backlog) add(file, "backlog");
  return {
    notesAt: input.notesAt,
    items: items.slice(0, MAX_SLOT_QUEUE_ITEMS),
    more: Math.max(0, items.length - MAX_SLOT_QUEUE_ITEMS),
  };
}

const readJson = async (path: string): Promise<unknown> => {
  try {
    return JSON.parse(await NodeFSP.readFile(path, "utf8"));
  } catch {
    return undefined;
  }
};

const readDir = async (dir: string): Promise<ReadonlyArray<SlotQueueFile>> => {
  let names: Array<string>;
  try {
    names = (await NodeFSP.readdir(dir, { withFileTypes: true }))
      .filter((entry) => entry.isFile() && entry.name.endsWith(".json"))
      .map((entry) => entry.name)
      .toSorted();
  } catch {
    return [];
  }
  return Promise.all(
    names.map(async (name) => ({ name, body: await readJson(NodePath.join(dir, name)) })),
  );
};

/** Reads the queue now; `undefined` when no filler config is here or it names no folders. */
export const readSlotQueue = (
  env: Readonly<Record<string, string | undefined>> = process.env,
  home: string = NodeOS.homedir(),
): Effect.Effect<ForkSlotQueue | undefined> =>
  Effect.promise(async () => {
    const configPath = expandFillerPath(
      text(env.SLOT_FILLER_CONFIG) ?? "~/.config/slot-filler/config.json",
      env,
      home,
    );
    const config = await readJson(configPath);
    if (typeof config !== "object" || config === null) return undefined;
    const field = (key: string) => {
      const value = text((config as Record<string, unknown>)[key]);
      return value === null ? null : expandFillerPath(value, env, home);
    };
    const queueDir = field("queueDir");
    const stateDir = field("stateDir");
    if (queueDir === null || stateDir === null) return undefined;
    const backlogDir =
      field("backlogDir") ??
      NodePath.join(NodePath.dirname(queueDir.replace(/\/+$/, "")), "backlog");
    const notesPath = NodePath.join(stateDir, "notes.json");
    const [queue, backlog, notes, notesAt] = await Promise.all([
      readDir(queueDir),
      readDir(backlogDir),
      readJson(notesPath),
      NodeFSP.stat(notesPath).then(
        (stat) => Math.trunc(stat.mtimeMs),
        () => null,
      ),
    ]);
    return slotQueueFromFiles({
      defaultParent: text((config as Record<string, unknown>).parentThreadId),
      notes,
      notesAt,
      queue,
      backlog,
    });
  });
