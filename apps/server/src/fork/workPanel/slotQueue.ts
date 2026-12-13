// oxlint-disable effecttsgo/node-builtin-import -- reads the slot filler's own files outside the server's state, as fork-kit/slot-filler writes them.
/**
 * Fork (work panel, fork issue 1533): this machine's slot filler queue and why each item waits, from
 * the filler's config, queue folders and `stateDir/notes.json`. No config: no queue. One unreadable
 * item is left out alone; reads stop at {@link SLOT_QUEUE_READ_LIMITS}, `note` says what was left.
 */
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import type { ForkSlotQueue, ForkSlotQueueItem } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

/** The most items one answer lists; the rest are counted in `more`. */
export const MAX_SLOT_QUEUE_ITEMS = 100;
const MAX_WHY = 300;

interface SlotQueueReadLimits {
  /** Item files read per folder (by name order); the rest are counted, not read. */
  readonly files: number;
  /** An item file over this is left out unread. */
  readonly itemBytes: number;
  /** A `notes.json` over this is not read: no reasons shown. */
  readonly notesBytes: number;
}

const SLOT_QUEUE_READ_LIMITS: SlotQueueReadLimits = {
  files: 500,
  itemBytes: 64 * 1024,
  notesBytes: 1024 * 1024,
};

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

/** `path`'s size following links, as the filler's `os.path.isfile`; `null`: not a file. */
const fileSize = (path: string): Promise<number | null> =>
  NodeFSP.stat(path).then(
    (stat) => (stat.isFile() ? stat.size : null),
    () => null,
  );

interface FolderRead {
  readonly files: ReadonlyArray<SlotQueueFile>;
  /** Past the file cap: not read. */
  readonly unread: number;
  /** Over the size cap: left out unread. */
  readonly tooBig: number;
}

const readDir = async (dir: string, limits: SlotQueueReadLimits): Promise<FolderRead> => {
  let names: Array<string>;
  try {
    names = (await NodeFSP.readdir(dir, { withFileTypes: true }))
      // A link is read as what it points to, as the filler does; a non-file is skipped below.
      .filter((entry) => (entry.isFile() || entry.isSymbolicLink()) && entry.name.endsWith(".json"))
      .map((entry) => entry.name)
      .toSorted();
  } catch {
    return { files: [], unread: 0, tooBig: 0 };
  }
  const read = await Promise.all(
    names.slice(0, limits.files).map(async (name) => {
      const path = NodePath.join(dir, name);
      const size = await fileSize(path);
      if (size === null) return null;
      if (size > limits.itemBytes) return "too-big" as const;
      return { name, body: await readJson(path) };
    }),
  );
  return {
    files: read.filter((file): file is SlotQueueFile => typeof file === "object" && file !== null),
    unread: Math.max(0, names.length - limits.files),
    tooBig: read.filter((file) => file === "too-big").length,
  };
};

const kib = (bytes: number) => `${Math.round(bytes / 1024)} KB`;
const itemFiles = (n: number) => `${n} item ${n === 1 ? "file" : "files"}`;

/** What the read caps left out, in one line; `undefined`: nothing. */
function slotQueueCapNote(input: {
  readonly limits: SlotQueueReadLimits;
  readonly queue: Pick<FolderRead, "unread" | "tooBig">;
  readonly backlog: Pick<FolderRead, "unread" | "tooBig">;
  readonly notesTooBig: boolean;
}): string | undefined {
  const { limits, queue, backlog } = input;
  const unread = queue.unread + backlog.unread;
  const tooBig = queue.tooBig + backlog.tooBig;
  const parts = [
    ...(unread > 0 ? [`${itemFiles(unread)} not read (over ${limits.files} in a folder).`] : []),
    ...(tooBig > 0 ? [`${itemFiles(tooBig)} over ${kib(limits.itemBytes)} left out.`] : []),
    ...(input.notesTooBig
      ? [`The filler's notes are over ${kib(limits.notesBytes)}: no reasons shown.`]
      : []),
  ];
  return parts.length === 0 ? undefined : parts.join(" ");
}

/** Reads the queue now; `undefined` when no filler config is here or it names no folders. */
export const readSlotQueue = (
  env: Readonly<Record<string, string | undefined>> = process.env,
  home: string = NodeOS.homedir(),
  limits: SlotQueueReadLimits = SLOT_QUEUE_READ_LIMITS,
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
    const [queue, backlog, notesStat] = await Promise.all([
      readDir(queueDir, limits),
      readDir(backlogDir, limits),
      NodeFSP.stat(notesPath).then(
        (stat) => ({ at: Math.trunc(stat.mtimeMs), size: stat.size }),
        () => null,
      ),
    ]);
    const notesTooBig = notesStat !== null && notesStat.size > limits.notesBytes;
    const note = slotQueueCapNote({ limits, queue, backlog, notesTooBig });
    return {
      ...slotQueueFromFiles({
        defaultParent: text((config as Record<string, unknown>).parentThreadId),
        notes: notesStat === null || notesTooBig ? undefined : await readJson(notesPath),
        notesAt: notesStat?.at ?? null,
        queue: queue.files,
        backlog: backlog.files,
      }),
      ...(note === undefined ? {} : { note }),
    };
  });
