// oxlint-disable effecttsgo/node-builtin-import -- the thin real file-system adapter at the end opens handles with node:fs.
// Fork only (host tools, design docs/fork/host-tools.md §9): the reader, stage 1.4. The core of `host_read`,
// `host_stat` and `host_list` (no tool wiring yet). It follows the path layer's contract (hostPath.ts): resolve, decide
// (every name the walk entered, on success and on refusal: a folder left with `..`, a link by its own name, so nothing
// inside a secret or ask area tells what exists there), open `real` as a bare handle that reads nothing (Linux O_PATH:
// no device, pipe or cloud file is opened, a link at the last part is the link itself), then read the handle's own final path and run it through `resolveHostPath` again, refusing any change
// (a link swapped in between the two calls), and check the handle itself: a file for a read (link count 1, no hard
// links), a folder for a listing. Only then is it read, through that handle. A file system that cannot say what it
// opened is refused before any open (`unsupported`). Every file system call is injected, so it runs on any CI.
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
  /** What the handle is ("link": a link swapped in at the last part, opened as itself). */
  readonly kind: EntryKind;
  /** Hard link count. */
  readonly links: number;
  readonly size: number;
  readonly modifiedMs: number;
  /** The inode's change time (ctime): set by the system on every write, never by a writer. */
  readonly changedMs: number;
}

export interface HostListEntry {
  readonly name: string;
  readonly kind: EntryKind;
}

/** One opened file or folder; `read` and `list` are called only after `stat` said it is a file or a folder. */
export interface HostReadHandle {
  /** The OS's own final path of this handle (Linux /proc/self/fd), or undefined when this computer cannot say. */
  readonly finalPath: () => Promise<string | undefined>;
  readonly stat: () => Promise<HostHandleStat>;
  /** Up to `length` bytes from `position` (fewer at the end of the file), read from this very file. */
  readonly read: (position: number, length: number) => Promise<Uint8Array>;
  /**
   * This very folder's entries, links not followed, in any order, read as a stream (never the whole folder at once).
   * Each name is unique: one that is not UTF-8 is given as `hostName` makes it, never decoded with U+FFFD.
   */
  readonly list: () => AsyncIterable<HostListEntry>;
  readonly close: () => Promise<void>;
}

export interface HostReadFs extends HostPathFs {
  /** Whether `finalPath` can say what a handle is. When false, every request is refused before anything is opened. */
  readonly confirmsHandles: boolean;
  /**
   * Opens `real` as a bare handle that reads nothing and has no side effect of an open (a device, a pipe or a cloud
   * file is not opened): a link at its last part is the link itself (or the open fails with ELOOP).
   */
  readonly open: (real: string) => Promise<HostReadHandle>;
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
  /** `after`: the `next` of the page before; this page starts at the first name after it. */
  | { readonly op: "list"; readonly path: string; readonly after?: string };

export type HostReadRefusalKind =
  /** The path layer refused the path, or the request is malformed. */
  | "path"
  | "missing"
  /** The account may not open or read it (EACCES, EPERM). */
  | "denied"
  /** The open or read failed otherwise (EIO and the rest); the code is in the reason. */
  | "io"
  /** The opened handle is not the path that was decided (a link swapped in), or the file changed while it was read. */
  | "changed"
  /** This computer cannot confirm which file a handle is, so host tools never open anything here (macOS, Windows). */
  | "unsupported"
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
      /** The file's size and modified time when this page was read: a change between pages shows in them. */
      readonly size: number;
      readonly modifiedMs: number;
      readonly offset: number;
      /** A page that is not the file's last ends before a UTF-8 character the 1 MB cut would split (at most 3 bytes). */
      readonly bytes: Uint8Array;
      /** `bytes` as text, when they are whole UTF-8 (a byte order mark kept as U+FEFF); absent for any other bytes. */
      readonly text?: string;
      /**
       * More of the file is left after these bytes (read again from `nextOffset`). A read that gives fewer bytes than
       * the size said is the end (a /proc or /sys file whose size is not what it holds), so paging always ends.
       */
      readonly truncated: boolean;
      /** `offset + bytes.length`: where the next page starts. */
      readonly nextOffset: number;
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
      /**
       * The first `HOST_LIST_MAX_ENTRIES` names after the request's `after`, sorted by name (UTF-16 code units). The
       * folder is streamed keeping at most two pages (n log(page) compares in any order); each page reads it anew, so
       * a name added or removed between pages shows or goes in the page it sorts into. A name that is not UTF-8 shows
       * its other bytes as lone surrogates (`hostName`), so it never merges with another.
       */
      readonly entries: ReadonlyArray<HostListed>;
      /** How many entries the folder has (all of them, not only those after `after`). */
      readonly total: number;
      /** More names sort after this page: list again with `after: next` (the page's last name). */
      readonly next?: string;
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

/**
 * An open or read that threw. A `changed` refusal names the typed path only: what the path is now was never decided
 * (a part swapped for a link into a secret place).
 */
function failed(
  error: unknown,
  { real, typed }: { readonly real: string; readonly typed: string },
  what: "opened" | "read",
): HostReadRefusal {
  const code = codeOf(error);
  // The path layer checked every folder above and the last part: one of them changed since.
  if (code === "ELOOP" || code === "ENOTDIR") {
    return refusal(
      "changed",
      `${typed} changed after it was checked (a part became a link or a file); refused. Ask again to check it anew.`,
    );
  }
  if (code === "ENOENT") return refusal("missing", `Nothing is at ${real}.`);
  if (code === "EACCES" || code === "EPERM") {
    return refusal("denied", `This account may not open ${real} (${code}).`);
  }
  return refusal("io", `${real} could not be ${what}${code === undefined ? "" : ` (${code})`}.`);
}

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
  const after = request.op === "list" ? request.after : undefined;
  if (after !== undefined && (typeof after !== "string" || after === "" || after.includes("/"))) {
    return refusal("path", "`after` must be one name from a listing (the `next` it gave).");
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
  if (options.fs.confirmsHandles !== true) {
    return refusal(
      "unsupported",
      "Host tools cannot yet confirm which file they open on this computer, so they open nothing here.",
    );
  }
  const decideOp = op === "list" ? "list" : "read";
  const resolved = await resolveHostPath(request.path, resolveOptions);
  // Every name the walk entered is decided in walk order before any answer; the first refusal wins, so what exists
  // inside a refused name never shows. An ask on a folder of the final path passes when the final path is allowed
  // (a reach or grant root inside an ask area). A stat is decided as a read.
  if (!resolved.ok) {
    for (const keys of resolved.decideFirst) {
      const refused = checkDecision(decideOp, keys, options);
      if (refused !== null) return refused;
    }
    return refusal("path", `Host tools refuse this path: ${resolved.reason}.`);
  }
  const finalRefused = checkDecision(decideOp, resolved, options);
  for (const keys of resolved.entered) {
    const refused = checkDecision(decideOp, keys, options);
    if (refused === null) continue;
    if (refused.kind === "ask" && keys.onFinalPath && finalRefused === null) continue;
    return refused;
  }
  if (finalRefused !== null) return finalRefused;
  if (resolved.missing > 0) return refusal("missing", `Nothing is at ${resolved.real}.`);

  const shown = { real: resolved.real, typed: request.path };
  let handle: HostReadHandle;
  try {
    handle = await options.fs.open(resolved.real);
  } catch (error) {
    return failed(error, shown, "opened");
  }
  try {
    return await readOpened(
      handle,
      { op, offset, after },
      resolved,
      shown.typed,
      resolveOptions,
      options,
    );
  } catch (error) {
    return failed(error, shown, "read");
  } finally {
    await handle.close().catch(() => undefined);
  }
}

async function readOpened(
  handle: HostReadHandle,
  {
    op,
    offset,
    after,
  }: {
    readonly op: "read" | "stat" | "list";
    readonly offset: number;
    readonly after: string | undefined;
  },
  resolved: HostPathKeys & { readonly real: string },
  typed: string,
  resolveOptions: Parameters<typeof resolveHostPath>[1],
  options: HostReaderOptions,
): Promise<HostReadResult> {
  const stat = await handle.stat();
  if (stat.kind !== "file" && stat.kind !== "dir") {
    return refusal(
      "changed",
      `${typed} became ${stat.kind === "link" ? "a link" : "a device, pipe or socket"} after it was checked; refused. Ask again to check it anew.`,
    );
  }
  // The contract's second way: what was opened must be what was decided. Same keys under the same policy is the same
  // decision (`decide` is pure), so it is not decided again.
  const final = await handle.finalPath();
  if (final === undefined) {
    return refusal(
      "unsupported",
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
      `What was opened for ${typed} is another place; a link was swapped in after the check. Refused. Ask again to check it anew.`,
    );
  }

  if (op === "list") {
    if (stat.kind !== "dir") return refusal("not-dir", `${resolved.real} is not a folder.`);
    const { page, total, more } = await pageOf(handle.list(), after);
    const platform = options.context.platform;
    const entries = page.map((entry): HostListed => {
      const keys = childKeys(again, entry.name, platform, options.caseSensitiveVolume);
      return isSecretPath(keys, options.policy, options.context)
        ? { name: entry.name, secret: true }
        : { name: entry.name, kind: entry.kind };
    });
    const last = page.at(-1);
    return {
      ok: true,
      op,
      real: again.real,
      entries,
      total,
      ...(more && last !== undefined ? { next: last.name } : {}),
    };
  }
  if (op === "read" && stat.kind === "dir") {
    return refusal("not-file", `${resolved.real} is a folder; list it instead.`);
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
  const read = length === 0 ? new Uint8Array(0) : await handle.read(offset, length);
  // Fewer bytes than asked, with the size unchanged after: the file holds less than its size says (/proc, /sys).
  const end = offset + read.length >= stat.size || read.length < length;
  if (length > 0) {
    // A write during the read can mix two versions in one page.
    const after = await handle.stat();
    if (
      after.size !== stat.size ||
      after.modifiedMs !== stat.modifiedMs ||
      after.changedMs !== stat.changedMs
    ) {
      return refusal(
        "changed",
        `${typed} changed while it was read; read it again (from offset 0 if earlier pages matter).`,
      );
    }
  }
  // Only a page with more after it is cut back; the file's own last bytes are given as they are.
  const bytes = end ? read : read.subarray(0, utf8CutEnd(read));
  const text = utf8Text(bytes);
  return {
    ok: true,
    op,
    real: again.real,
    size: stat.size,
    modifiedMs: stat.modifiedMs,
    offset,
    bytes,
    ...(text === undefined ? {} : { text }),
    truncated: !end,
    nextOffset: offset + bytes.length,
  };
}

const byName = (a: HostListEntry, b: HostListEntry) =>
  a.name < b.name ? -1 : a.name > b.name ? 1 : 0;

/**
 * The first `HOST_LIST_MAX_ENTRIES` entries named after `after`, from a stream in any order. It keeps at most two pages:
 * when the buffer holds two pages it is sorted and cut back to one (plus one, to know whether more follow), and a name
 * past the cut is dropped at once. So a stream in falling order (tmpfs gives new names first) costs n log(page), not
 * n × page.
 */
async function pageOf(
  stream: AsyncIterable<HostListEntry>,
  after: string | undefined,
): Promise<{ page: ReadonlyArray<HostListEntry>; total: number; more: boolean }> {
  const keep = HOST_LIST_MAX_ENTRIES + 1;
  const kept: HostListEntry[] = [];
  let bound: string | undefined;
  let total = 0;
  for await (const entry of stream) {
    total++;
    if (after !== undefined && entry.name <= after) continue;
    if (bound !== undefined && entry.name >= bound) continue;
    kept.push(entry);
    if (kept.length >= keep * 2) {
      kept.sort(byName);
      kept.length = keep;
      bound = kept[keep - 1]!.name;
    }
  }
  kept.sort(byName);
  return {
    page: kept.slice(0, HOST_LIST_MAX_ENTRIES),
    total,
    more: kept.length > HOST_LIST_MAX_ENTRIES,
  };
}

/**
 * A file name's raw bytes as text that names no other: whole UTF-8 characters as they are, and every other byte (0x80
 * and up) as the lone surrogate U+DC00 + byte (Python's surrogateescape). UTF-8 never decodes to a lone surrogate, so
 * two different names never give the same text (Node's own decoding gives U+FFFD for both `b\xff` and `b\xfe`).
 */
export function hostName(bytes: Uint8Array): string {
  const whole = utf8Text(bytes);
  if (whole !== undefined) return whole;
  let text = "";
  let at = 0;
  while (at < bytes.length) {
    const first = bytes[at]!;
    const width =
      first < 0x80
        ? 1
        : first >= 0xc2 && first < 0xe0
          ? 2
          : first >= 0xe0 && first < 0xf0
            ? 3
            : first >= 0xf0 && first <= 0xf4
              ? 4
              : 0;
    const char =
      width > 0 && at + width <= bytes.length
        ? utf8Text(bytes.subarray(at, at + width))
        : undefined;
    if (char === undefined) {
      text += String.fromCharCode(0xdc00 + first);
      at++;
    } else {
      text += char;
      at += width;
    }
  }
  return text;
}

/**
 * Where a page cut from a longer file ends so that no UTF-8 character is split: before a lead byte whose character
 * the cut leaves incomplete. Anything else (bytes that are not UTF-8 there) ends where it was cut.
 */
function utf8CutEnd(bytes: Uint8Array): number {
  let lead = bytes.length - 1;
  let continuation = 0;
  while (lead >= 0 && continuation < 3 && (bytes[lead]! & 0xc0) === 0x80) {
    lead--;
    continuation++;
  }
  if (lead < 0) return bytes.length;
  const first = bytes[lead]!;
  const width =
    first >= 0xf0 && first <= 0xf4
      ? 4
      : first >= 0xe0 && first < 0xf0
        ? 3
        : first >= 0xc2 && first < 0xe0
          ? 2
          : 1;
  return width > 1 && bytes.length - lead < width ? lead : bytes.length;
}

const utf8Text = (bytes: Uint8Array): string | undefined => {
  try {
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
  } catch {
    return undefined;
  }
};

const kindOf = (entry: {
  isFile(): boolean;
  isDirectory(): boolean;
  isSymbolicLink(): boolean;
}): EntryKind =>
  entry.isSymbolicLink() ? "link" : entry.isDirectory() ? "dir" : entry.isFile() ? "file" : "other";

// Linux O_PATH (asm-generic value): a bare handle that opens nothing. The few architectures with another value (alpha,
// parisc, sparc) are not ones Node ships for; anything not listed below is refused as unsupported.
const O_PATH = 0o10000000;
const O_PATH_ARCHES = new Set([
  "x64",
  "arm64",
  "arm",
  "ia32",
  "ppc64",
  "s390x",
  "riscv64",
  "loong64",
]);

/**
 * The real file system of this computer for the reader. Only Linux can say what a handle is (/proc/self/fd) and open
 * one that reads nothing (O_PATH), so on macOS and Windows every request is refused before any open until their own
 * ways (F_GETPATH, GetFinalPathNameByHandleW, and an open without side effects) are added.
 */
export function makeNodeHostReadFs(
  base: HostPathFs,
  platform: NodeJS.Platform,
  arch: NodeJS.Architecture,
  /** Where this process's open handles are named (tests point it at a folder that is not there). */
  procFds = "/proc/self/fd",
): HostReadFs {
  const flags = NodeFSP.constants;
  const confirmsHandles = platform === "linux" && O_PATH_ARCHES.has(arch);
  return {
    ...base,
    confirmsHandles,
    open: async (real) => {
      if (!confirmsHandles) throw Object.assign(new Error("no bare handles"), { code: "ENOSYS" });
      // O_PATH | O_NOFOLLOW: a link at the last part is opened as the link itself, nothing is read or opened for real.
      const file = await NodeFSP.open(real, O_PATH | flags.O_NOFOLLOW);
      // The handle's own magic link: reopening it reaches this very file, whatever its path is now.
      const proc = `${procFds}/${file.fd}`;
      return {
        // Without /proc (some containers and chroots) the handle cannot say what it is: unsupported, not missing.
        finalPath: () => NodeFSP.readlink(proc).catch(() => undefined),
        stat: async () => {
          const stat = await file.stat();
          return {
            kind: kindOf(stat),
            links: stat.nlink,
            size: stat.size,
            modifiedMs: stat.mtimeMs,
            changedMs: stat.ctimeMs,
          };
        },
        read: async (position, length) => {
          const reader = await NodeFSP.open(
            proc,
            flags.O_RDONLY | flags.O_NOCTTY | flags.O_NONBLOCK,
          );
          try {
            const buffer = new Uint8Array(length);
            const { bytesRead } = await reader.read(buffer, 0, length, position);
            return buffer.subarray(0, bytesRead);
          } finally {
            await reader.close();
          }
        },
        // A folder stream through the handle's magic link: entries come a few at a time, never the whole folder.
        list: async function* () {
          // Raw names: Node's own decoding turns every byte that is not UTF-8 into U+FFFD, merging names.
          const dir = await NodeFSP.opendir(proc, { encoding: "buffer" as BufferEncoding });
          for await (const entry of dir) {
            yield { name: hostName(entry.name as unknown as Uint8Array), kind: kindOf(entry) };
          }
        },
        close: () => file.close(),
      };
    },
  };
}
