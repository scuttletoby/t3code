// oxlint-disable effecttsgo/node-builtin-import -- the activity log is a file on the computer, written with node:fs.
// Fork only (host tools, issue 885, design docs/fork/host-tools.md §4.3 rule 7 and §15 "log line"): the computer's
// activity log for host tool calls. One JSON line before a call and one after it (who, tool, path, the answer; never
// file contents). Each line carries the hash of the line before (`prev`), also across a rotated file, so a cut or edit
// shows; the guard's countersign of the head comes with Stage 3. A write that fails throws: the caller refuses the call
// ("no log, no action").
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";

/** The log, beside the computer's read policy in its state folder; rotated files get `.1` (newest) to `.<keep>`. */
export const HOST_ACTIVITY_LOG_FILE = NodePath.join("host-tools", "activity.jsonl");

export interface HostActivityLogOptions {
  /** A file that would grow past this is rotated first. */
  readonly maxBytes?: number;
  /** Rotated files kept; the oldest beyond this is removed. */
  readonly keep?: number;
}

const MAX_BYTES = 8 * 1024 * 1024;
const KEEP = 4;
/** Far above one line (paths are capped at 1 KB), so the tail always holds the whole last line. */
const TAIL_BYTES = 64 * 1024;

/** `prev` of the line after `line` (its text without the line end). */
export const activityLineHash = (line: string): string =>
  NodeCrypto.createHash("sha256").update(line, "utf8").digest("hex");

type Tail = { readonly size: number; readonly last: string | undefined; readonly half: boolean };

const missing = (error: unknown) => (error as { code?: unknown } | null)?.code === "ENOENT";

/** The file's size and last line; `half` when it does not end in a line end (a write stopped half-way). */
async function readTail(file: string): Promise<Tail | undefined> {
  let handle: NodeFSP.FileHandle;
  try {
    handle = await NodeFSP.open(file, "r");
  } catch (error) {
    if (missing(error)) return undefined;
    throw error;
  }
  try {
    const { size } = await handle.stat();
    const length = Math.min(size, TAIL_BYTES);
    const buffer = Buffer.alloc(length);
    await handle.read(buffer, 0, length, size - length);
    const text = buffer.toString("utf8");
    const half = text !== "" && !text.endsWith("\n");
    const body = half ? text : text.slice(0, -1);
    const last = body === "" ? undefined : body.slice(body.lastIndexOf("\n") + 1);
    return { size, last, half };
  } finally {
    await handle.close();
  }
}

/** Moves `file` to `.1`, `.1` to `.2` and so on; the one past `keep` is removed. */
async function rotate(file: string, keep: number): Promise<void> {
  await NodeFSP.rm(`${file}.${keep}`, { force: true });
  for (let n = keep - 1; n >= 1; n--) {
    await NodeFSP.rename(`${file}.${n}`, `${file}.${n + 1}`).catch((error: unknown) => {
      if (!missing(error)) throw error;
    });
  }
  await NodeFSP.rename(file, `${file}.1`);
}

async function append(
  file: string,
  entry: Readonly<Record<string, unknown>>,
  options: HostActivityLogOptions,
): Promise<void> {
  const maxBytes = options.maxBytes ?? MAX_BYTES;
  const keep = Math.max(1, options.keep ?? KEEP);
  await NodeFSP.mkdir(NodePath.dirname(file), { recursive: true, mode: 0o700 });
  const current = await readTail(file);
  // No line here (first call, or a stop between a rotation and the next line): the chain goes on from `.1`.
  const from = current?.last !== undefined ? current : await readTail(`${file}.1`);
  const prev = from?.last === undefined ? null : activityLineHash(from.last);
  // A half line in the current file is ended first, so it stays one line of its own; the hash covers it as it is.
  const halfHere = current?.half === true;
  const line = JSON.stringify({ ...entry, ...(halfHere ? { afterHalfLine: true } : {}), prev });
  const text = `${halfHere ? "\n" : ""}${line}\n`;
  if (
    current !== undefined &&
    current.size > 0 &&
    current.size + Buffer.byteLength(text) > maxBytes
  ) {
    await rotate(file, keep);
    await NodeFSP.appendFile(file, `${line}\n`, { mode: 0o600 });
    return;
  }
  await NodeFSP.appendFile(file, text, { mode: 0o600 });
}

/** One write after another per file, so each line's `prev` is the line written before it. */
const queues = new Map<string, Promise<unknown>>();

/** Appends one line to the activity log at `file`; rejects when it cannot be written (the call is then refused). */
export function appendHostActivity(
  file: string,
  entry: Readonly<Record<string, unknown>>,
  options: HostActivityLogOptions = {},
): Promise<void> {
  const before = queues.get(file) ?? Promise.resolve();
  const written = before.catch(() => undefined).then(() => append(file, entry, options));
  const settled = written.catch(() => undefined);
  queues.set(file, settled);
  void settled.then(() => {
    if (queues.get(file) === settled) queues.delete(file);
  });
  return written;
}
