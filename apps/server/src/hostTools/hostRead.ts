// @effect-diagnostics nodeBuiltinImport:off - the thin real file-system adapter at the end opens handles with node:fs.
// Fork only (host tools, design docs/fork/host-tools.md §9): the reader, stage 1.4. The core of `host_read`,
// `host_stat` and `host_list` (no tool wiring yet). It follows the path layer's contract (hostPath.ts): resolve, decide,
// open `real` without following a link at its last part, then read the opened handle's own final path and run it
// through `resolveHostPath` and `decide` again, refusing any change (a link swapped in between the two calls), and
// check the handle itself: a file for a read (link count 1, no hard links), a folder for a listing. A file system
// that cannot say what it opened is refused (fail closed). Every file system call is injected, so it runs on any CI.
import * as NodeFSP from "node:fs/promises";

import {
  type EntryKind,
  foldName,
  type HostPathFs,
  type HostPlatform,
  resolveHostPath,
  secretFold,
} from "./hostPath.ts";
import {
  decide,
  type HostAskArea,
  type HostPathKeys,
  type HostReadContext,
  type HostReadPolicy,
  isSecretPath,
} from "./hostPolicy.ts";

/** §9: 1 MB per read. */
export const HOST_READ_MAX_BYTES = 1024 * 1024;
/** §9: 2,000 entries per listing. */
export const HOST_LIST_MAX_ENTRIES = 2000;

export interface HostHandleStat {
  /** What the handle is ("link" never: a handle is opened on the target, and the open refuses a link). */
  readonly kind: EntryKind;
  /** Hard link count. */
  readonly links: number;
  readonly size: number;
  readonly modifiedMs: number;
}

export interface HostListEntry {
  readonly name: string;
  readonly kind: EntryKind;
}

/** One opened file or folder. */
export interface HostReadHandle {
  /** The OS's own final path of this handle (Linux /proc/self/fd), or undefined when this computer cannot say. */
  readonly finalPath: () => Promise<string | undefined>;
  readonly stat: () => Promise<HostHandleStat>;
  /** Up to `length` bytes from `position` (fewer at the end of the file). */
  readonly read: (position: number, length: number) => Promise<Uint8Array>;
  /** A folder's entries, links not followed. */
  readonly list: () => Promise<ReadonlyArray<HostListEntry>>;
  readonly close: () => Promise<void>;
}

export interface HostReadFs extends HostPathFs {
  /**
   * Opens `real` read only, never following a link at its last part (refused with code ELOOP), never waiting on a pipe.
   * `dir` asks for a folder (ENOTDIR otherwise), `any` takes a file or a folder.
   */
  readonly open: (real: string, as: "file" | "dir" | "any") => Promise<HostReadHandle>;
}

export interface HostReaderOptions {
  readonly fs: HostReadFs;
  readonly policy: HostReadPolicy;
  /** Its `platform` is the computer's; the same one resolves every path. */
  readonly context: HostReadContext;
  readonly base?: string;
  readonly caseSensitiveVolume?: boolean;
}

export type HostReadRequest =
  | { readonly op: "read"; readonly path: string; readonly offset?: number }
  | { readonly op: "stat"; readonly path: string }
  | { readonly op: "list"; readonly path: string };

export type HostReadRefusalKind =
  /** The path layer refused the path, or the request is malformed. */
  | "path"
  | "missing"
  /** The opened handle is not the path that was decided (a link swapped in), or this computer cannot say. */
  | "changed"
  | "not-file"
  | "not-dir"
  | "hard-link"
  | "secret"
  | "ask"
  | "policy";

export interface HostReadRefusal {
  readonly ok: false;
  readonly kind: HostReadRefusalKind;
  readonly reason: string;
  /** `secret`: the pattern that matched. */
  readonly pattern?: string;
  /** `ask`: the area that needs the owner's ask. */
  readonly area?: HostAskArea;
}

export type HostListed =
  | { readonly name: string; readonly kind: EntryKind }
  /** §9: a secret shows as its name and `secret` only. */
  | { readonly name: string; readonly secret: true };

export type HostReadResult =
  | {
      readonly ok: true;
      readonly op: "read";
      readonly real: string;
      readonly size: number;
      readonly offset: number;
      readonly bytes: Uint8Array;
      /** More of the file is left after these bytes (read again from `offset + bytes.length`). */
      readonly truncated: boolean;
    }
  | {
      readonly ok: true;
      readonly op: "stat";
      readonly real: string;
      readonly kind: EntryKind;
      readonly size: number;
      readonly modifiedMs: number;
    }
  | {
      readonly ok: true;
      readonly op: "list";
      readonly real: string;
      /** Sorted by name, at most `HOST_LIST_MAX_ENTRIES`. */
      readonly entries: ReadonlyArray<HostListed>;
      /** How many entries the folder has; more than `entries.length` when the listing was cut. */
      readonly total: number;
    }
  | HostReadRefusal;

const refusal = (
  kind: HostReadRefusalKind,
  reason: string,
  extra?: Pick<HostReadRefusal, "pattern" | "area">,
): HostReadRefusal => ({ ok: false, kind, reason, ...extra });

const codeOf = (error: unknown): string | undefined => {
  const code = (error as { code?: unknown } | null)?.code;
  return typeof code === "string" ? code : undefined;
};

/** The keys of one name inside an already checked folder, as `resolveHostPath` would make them. */
function childKeys(
  parent: HostPathKeys,
  name: string,
  platform: HostPlatform,
  caseSensitiveVolume: boolean | undefined,
): HostPathKeys {
  const join = (key: string, part: string) => (key.endsWith("/") ? key + part : `${key}/${part}`);
  return {
    compareKey: join(parent.compareKey, foldName(name, platform, caseSensitiveVolume)),
    secretKey: join(parent.secretKey, secretFold(name)),
  };
}

const checkDecision = (
  op: "read" | "list",
  path: HostPathKeys,
  options: HostReaderOptions,
): HostReadRefusal | null => {
  const decision = decide({ op, path }, options.policy, options.context);
  if (decision.ok) return null;
  if (decision.kind === "secret")
    return refusal("secret", decision.reason, { pattern: decision.pattern });
  if (decision.kind === "ask") return refusal("ask", decision.reason, { area: decision.area });
  return refusal("policy", decision.reason);
};

/**
 * One `host_read`, `host_stat` or `host_list`. Never caches: every call resolves, decides and opens again. Refusal
 * reasons are plain text for the agent.
 */
export async function hostRead(
  request: HostReadRequest,
  options: HostReaderOptions,
): Promise<HostReadResult> {
  const op: unknown = request?.op;
  if (op !== "read" && op !== "stat" && op !== "list") {
    return refusal(
      "path",
      `Host tools read, stat and list here, not ${JSON.stringify(op) ?? String(op)}.`,
    );
  }
  if (typeof request.path !== "string") return refusal("path", "The path is not text.");
  const offset = request.op === "read" ? (request.offset ?? 0) : 0;
  if (!Number.isSafeInteger(offset) || offset < 0) {
    return refusal("path", "The offset must be a whole number of bytes, 0 or more.");
  }
  const platform = options.context?.platform;
  if (platform !== "linux" && platform !== "darwin" && platform !== "win32") {
    return refusal("policy", "Host tools refuse every read: the computer's platform is unknown.");
  }
  const resolveOptions = {
    platform,
    fs: options.fs,
    ...(options.base === undefined ? {} : { base: options.base }),
    ...(options.caseSensitiveVolume === undefined
      ? {}
      : { caseSensitiveVolume: options.caseSensitiveVolume }),
  };
  const resolved = await resolveHostPath(request.path, resolveOptions);
  if (!resolved.ok) return refusal("path", `Host tools refuse this path: ${resolved.reason}.`);
  // A stat shows what a read would: it is decided as a read.
  const decideOp = op === "list" ? "list" : "read";
  const first = checkDecision(decideOp, resolved, options);
  if (first !== null) return first;
  if (resolved.missing > 0) return refusal("missing", `Nothing is at ${resolved.real}.`);

  let handle: HostReadHandle;
  try {
    handle = await options.fs.open(
      resolved.real,
      op === "list" ? "dir" : op === "read" ? "file" : "any",
    );
  } catch (error) {
    const code = codeOf(error);
    if (code === "ELOOP") {
      return refusal(
        "changed",
        `${resolved.real} became a link after it was checked; refused. Ask again to follow the new link.`,
      );
    }
    if (code === "ENOENT") return refusal("missing", `Nothing is at ${resolved.real}.`);
    if (code === "ENOTDIR") return refusal("not-dir", `${resolved.real} is not a folder.`);
    if (code === "EISDIR") {
      return refusal("not-file", `${resolved.real} is a folder; list it instead.`);
    }
    return refusal(
      "path",
      `${resolved.real} could not be opened${code === undefined ? "" : ` (${code})`}.`,
    );
  }
  try {
    return await readOpened(handle, op, offset, resolved, resolveOptions, options);
  } catch (error) {
    const code = codeOf(error);
    return refusal(
      "path",
      `${resolved.real} could not be read${code === undefined ? "" : ` (${code})`}.`,
    );
  } finally {
    await handle.close().catch(() => undefined);
  }
}

async function readOpened(
  handle: HostReadHandle,
  op: "read" | "stat" | "list",
  offset: number,
  resolved: HostPathKeys & { readonly real: string },
  resolveOptions: Parameters<typeof resolveHostPath>[1],
  options: HostReaderOptions,
): Promise<HostReadResult> {
  // The contract's second way: what was opened must be what was decided, checked again against the current policy.
  const final = await handle.finalPath();
  if (final === undefined) {
    return refusal(
      "changed",
      "This computer cannot confirm which file was opened, so host tools refuse to read it.",
    );
  }
  const again = await resolveHostPath(final, resolveOptions);
  if (
    !again.ok ||
    again.missing > 0 ||
    again.compareKey !== resolved.compareKey ||
    again.secretKey !== resolved.secretKey
  ) {
    return refusal(
      "changed",
      `What was opened for ${resolved.real} is another place (${final}); a link was swapped in after the check. Refused.`,
    );
  }
  const decideOp = op === "list" ? "list" : "read";
  const second = checkDecision(decideOp, again, options);
  if (second !== null) return second;

  const stat = await handle.stat();
  if (op === "list") {
    if (stat.kind !== "dir") return refusal("not-dir", `${resolved.real} is not a folder.`);
    const all = [...(await handle.list())].sort((a, b) =>
      a.name < b.name ? -1 : a.name > b.name ? 1 : 0,
    );
    const platform = options.context.platform;
    const entries = all.slice(0, HOST_LIST_MAX_ENTRIES).map((entry): HostListed => {
      const keys = childKeys(again, entry.name, platform, options.caseSensitiveVolume);
      return isSecretPath(keys, options.policy, options.context)
        ? { name: entry.name, secret: true }
        : { name: entry.name, kind: entry.kind };
    });
    return { ok: true, op, real: again.real, entries, total: all.length };
  }
  if (stat.kind !== "file" && !(op === "stat" && stat.kind === "dir")) {
    return refusal(
      stat.kind === "dir" ? "not-file" : "path",
      stat.kind === "dir"
        ? `${resolved.real} is a folder; list it instead.`
        : `${resolved.real} is a device, pipe or socket; refused.`,
    );
  }
  // A hard link is another name of a file that may sit in a secret place; it cannot be seen by path.
  if (stat.kind === "file" && stat.links > 1) {
    return refusal(
      "hard-link",
      `${resolved.real} has ${stat.links} names (hard links); host tools read only files with one name.`,
    );
  }
  if (op === "stat") {
    return {
      ok: true,
      op,
      real: again.real,
      kind: stat.kind,
      size: stat.size,
      modifiedMs: stat.modifiedMs,
    };
  }
  const length = Math.max(0, Math.min(HOST_READ_MAX_BYTES, stat.size - offset));
  const bytes = length === 0 ? new Uint8Array(0) : await handle.read(offset, length);
  return {
    ok: true,
    op,
    real: again.real,
    size: stat.size,
    offset,
    bytes,
    truncated: offset + bytes.length < stat.size,
  };
}

const kindOf = (entry: {
  isFile(): boolean;
  isDirectory(): boolean;
  isSymbolicLink(): boolean;
}): EntryKind =>
  entry.isSymbolicLink() ? "link" : entry.isDirectory() ? "dir" : entry.isFile() ? "file" : "other";

/**
 * The real file system of this computer for the reader. Only Linux can say what a handle is (/proc/self/fd), so on
 * macOS and Windows `finalPath` is undefined and every read is refused until their own ways (F_GETPATH,
 * GetFinalPathNameByHandleW) are added.
 */
export function makeNodeHostReadFs(base: HostPathFs, platform: NodeJS.Platform): HostReadFs {
  const flags = NodeFSP.constants;
  return {
    ...base,
    open: async (real, as) => {
      // O_NOFOLLOW: a link at the last part fails with ELOOP. O_NONBLOCK: a pipe swapped in does not hang the open.
      const mode =
        flags.O_RDONLY |
        (flags.O_NOFOLLOW ?? 0) |
        (flags.O_NONBLOCK ?? 0) |
        (flags.O_NOCTTY ?? 0) |
        (as === "dir" ? (flags.O_DIRECTORY ?? 0) : 0);
      const file = await NodeFSP.open(real, mode);
      const proc = `/proc/self/fd/${file.fd}`;
      return {
        finalPath: async () => (platform === "linux" ? NodeFSP.readlink(proc) : undefined),
        stat: async () => {
          const stat = await file.stat();
          return {
            kind: kindOf(stat),
            links: stat.nlink,
            size: stat.size,
            modifiedMs: stat.mtimeMs,
          };
        },
        read: async (position, length) => {
          const buffer = new Uint8Array(length);
          const { bytesRead } = await file.read(buffer, 0, length, position);
          return buffer.subarray(0, bytesRead);
        },
        list: async () => {
          // Reads the opened folder itself, never its path again (a swapped path cannot change what is listed).
          if (platform !== "linux")
            throw Object.assign(new Error("no fd listing"), { code: "ENOSYS" });
          const entries = await NodeFSP.readdir(proc, { withFileTypes: true });
          return entries.map((entry) => ({ name: entry.name, kind: kindOf(entry) }));
        },
        close: () => file.close(),
      };
    },
  };
}
