// oxlint-disable effecttsgo/node-builtin-import -- a shared folder is read with open flags
// (O_NOFOLLOW, O_NONBLOCK), lstat, link and fchmod, which the FileSystem service does not expose.
/**
 * Fork (issue 1824): the folder an agent guard and this server share (`T3CODE_GUARD_APPROVALS_DIR`)
 * and the server's own ledger of the decisions it wrote (outside that folder; only it is relayed).
 */
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";

import * as HostProcess from "@t3tools/shared/HostProcess";
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Path from "effect/Path";

import * as ServerConfig from "../../config.ts";
import { checkAsk, type OwnerAsk } from "../needsYou/ownerAsk.ts";

/** The shared folder in the server's state folder; the guard writes `requests/`, the server `decisions/`. */
const GUARD_APPROVALS_FOLDER = "guard-approvals";
/** The server's own record of each decision it wrote: no agent session is told where it is. */
export const GUARD_APPROVALS_LEDGER_FOLDER = "guard-approvals-ledger";
/** The env var provider sessions get it in, next to T3CODE_THREAD_ID, so guard hooks find it. */
export const GUARD_APPROVALS_ENV = "T3CODE_GUARD_APPROVALS_DIR";
/** A request with no decision is pending while younger than this: the guard's life of a request. */
export const PENDING_MS = 24 * 60 * 60 * 1000;
/** How long an approval lets the guard run the command (`until` in the decision). */
export const DECISION_VALID_MS = 24 * 60 * 60 * 1000;
/** Short life for a one-time guard override (issue 2382): both pending request and approved TTL. */
export const OVERRIDE_VALID_MS = 15 * 60 * 1000;
/** A request dated further ahead than this is skipped (the guard's clock skew). */
export const FUTURE_MS = 5 * 60 * 1000;
/** Files older than this (by mtime) are removed at the start. */
const PRUNE_MS = 7 * 24 * 60 * 60 * 1000;
/** A temp file older than this is a write a stop cut short. */
const TEMP_PRUNE_MS = 60 * 60 * 1000;
/** A file larger than this is skipped (a command is text, not a payload). */
export const FILE_MAX_BYTES = 256 * 1024;
/** The guard files no request for a longer command: the owner could not read all of it. */
const COMMAND_MAX = 20_000;
/** Longer canonical payload for an override request (tool_name + tool_input JSON). */
const OVERRIDE_COMMAND_MAX = 64_000;
const TITLE_MAX = 200;
const TOOL_NAME_MAX = 128;
const MEMORY_OVERRIDES_MAX = 2000;
/** Folder entries looked at per listing, and the newest files read of them, at most. */
const ENTRIES_MAX = 20_000;
const SCAN_MAX = 2000;
const SCRIPTS_MAX = 64;
/** The longest skip reason or file name shown. */
const ISSUE_MAX = 200;
const ID = /^[a-z0-9]{16}$/;
const NAME = /^([a-z0-9]{16})\.json$/;
/** `.<id>.tmp` (the guard's) and `.<id>.<uuid>.tmp` (this server's). */
const TEMP = /^\.[a-z0-9]{16}(?:\.[0-9a-f-]{36})?\.tmp$/;
const GUARD = /^[A-Za-z0-9._-]{1,64}$/;
const THREAD_ID = /^[^\s\u0000-\u001f\u007f]{1,256}$/;
const SHA256 = /^[0-9a-f]{64}$/;
const ABSOLUTE = /^(?:\/|[A-Za-z]:[\\/])/;
/** What Python's `str.split()` splits on: the guard's hash joins the words with one space. */
const PY_WHITESPACE =
  /[\t\n\v\f\r\u001c-\u001f \u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/;

export const isGuardApprovalId = (id: string) => ID.test(id);

const capped = (text: string) =>
  text.length > ISSUE_MAX ? `${text.slice(0, ISSUE_MAX - 1)}…` : text;

/** A time in a file: ms since the epoch, or ISO 8601 text; `null` when it is neither. */
function timeOf(value: unknown): number | null {
  const ms = typeof value === "string" ? Date.parse(value) : value;
  return typeof ms === "number" && Number.isFinite(ms) && ms > 0 ? ms : null;
}

export type GuardScript = readonly [path: string, sha256: string];

/** The guard's `approval_sha`: the command's words joined by one space, then each script's path and sha. */
export function approvalSha(command: string, scripts: ReadonlyArray<GuardScript>): string {
  const words = command.split(PY_WHITESPACE).filter((word) => word !== "");
  const text = words.join(" ") + scripts.map(([path, sha]) => `\0${path}\0${sha}`).join("");
  return NodeCrypto.createHash("sha256").update(text, "utf8").digest("hex");
}

/** Exact SHA-256 of the canonical JSON payload for a guard override request (issue 2382). */
export function overrideSha(payload: string): string {
  return NodeCrypto.createHash("sha256").update(payload, "utf8").digest("hex");
}

export type GuardRequestKind = "command" | "override";

/** The guard's file, as read: every field checked for shape, and its sha recomputed. */
export interface GuardRequest {
  readonly id: string;
  readonly guard: string;
  readonly kind: GuardRequestKind;
  /** Task title for `"override"` requests; `null` for `"command"` requests. */
  readonly title: string | null;
  /** Tool name for `"override"` requests; `null` for `"command"` requests. */
  readonly toolName: string | null;
  /** The guard's T3CODE_THREAD_ID; `null` when the session had none (not a T3 thread). */
  readonly threadId: string | null;
  readonly command: string;
  /** The script files the command runs, as the guard read them; part of the sha. */
  readonly scripts: ReadonlyArray<GuardScript>;
  readonly commandSha256: string;
  readonly cwd: string;
  readonly reason: string;
  /** When the agent asked; of a request an older guard kit filed, when the guard refused. */
  readonly createdAt: number;
  /**
   * What the agent said when it asked (issue 3377). `null`: an older kit filed the request by itself,
   * so it is no card until its thread stopped and waits (guardRequester.ts `stoppedToWait`).
   */
  readonly ask: OwnerAsk | null;
}

/**
 * The server's file in `decisions/`: what the guard reads to let the command run once. Times are ms
 * here and ISO 8601 (UTC, `Z`) in the file, as the guard reads them.
 */
export interface GuardDecision {
  readonly version: 1;
  readonly id: string;
  readonly decision: "approved" | "declined";
  readonly commandSha256: string;
  readonly cwd: string;
  readonly decidedAt: number;
  readonly until: number;
}

/** The server's record of a decision it wrote, with what its wake needs; the only thing relayed. */
export interface GuardLedgerEntry extends GuardDecision {
  readonly kind?: GuardRequestKind;
  readonly guard?: string;
  readonly title?: string | null;
  readonly toolName?: string | null;
  readonly command: string;
  readonly scripts: ReadonlyArray<GuardScript>;
  readonly threadId: string | null;
  /** The requester's top thread when it was decided: woken when the requester is gone by then. */
  readonly topThreadId: string | null;
  readonly wokenAt: number | null;
  readonly wokenThreadId: string | null;
}

/**
 * One UI-decided guard override, kept strictly in this server process's memory (never loaded from
 * disk, so no file an agent can write ever grants an override; issue 2382).
 */
export interface OverrideMemoryEntry {
  readonly id: string;
  readonly guard: string;
  readonly threadId: string;
  readonly title: string;
  readonly inputSha256: string;
  readonly decision: "approved" | "declined";
  readonly approvedAt: number;
  readonly expiresAt: number;
  usedAt: number | null;
  usedByToolUseId: string | null;
}

export type OverrideConsumeResult =
  | {
      readonly approved: true;
      readonly id: string;
      readonly guard: string;
      readonly title: string;
      readonly approvedAt: number;
      readonly expiresAt: number;
    }
  | {
      readonly approved: false;
      readonly reason: "none" | "declined" | "expired" | "used";
      readonly id?: string;
    };

export interface OverrideMemoryStore {
  readonly record: (entry: Omit<OverrideMemoryEntry, "usedAt" | "usedByToolUseId">) => void;
  readonly hasLive: (id: string, now: number) => boolean;
  readonly consume: (
    input: {
      readonly guard: string;
      readonly threadId: string;
      readonly inputSha256: string;
      readonly toolUseId?: string | undefined;
    },
    now: number,
  ) => OverrideConsumeResult;
}

/** Process-local memory store for one-time UI-approved guard overrides. Cleared on restart. */
export function makeOverrideMemoryStore(): OverrideMemoryStore {
  const entries = new Map<string, OverrideMemoryEntry>();

  const prune = (now: number) => {
    const cutoff = now - OVERRIDE_VALID_MS;
    for (const [id, entry] of entries) {
      if (entry.expiresAt <= cutoff) entries.delete(id);
    }
    while (entries.size > MEMORY_OVERRIDES_MAX) {
      const oldest = entries.keys().next().value;
      if (oldest === undefined) break;
      entries.delete(oldest);
    }
  };

  return {
    record: (entry) => {
      prune(entry.approvedAt);
      if (entries.has(entry.id)) return;
      entries.set(entry.id, { ...entry, usedAt: null, usedByToolUseId: null });
    },
    hasLive: (id, now) => {
      const entry = entries.get(id);
      return (
        entry !== undefined &&
        entry.decision === "approved" &&
        entry.usedAt === null &&
        entry.expiresAt > now
      );
    },
    consume: (input, now) => {
      const toolUseId =
        typeof input.toolUseId === "string" && input.toolUseId.trim() !== ""
          ? input.toolUseId.trim()
          : null;
      const matching: Array<OverrideMemoryEntry> = [];
      for (const entry of entries.values()) {
        if (
          entry.guard === input.guard &&
          entry.threadId === input.threadId &&
          entry.inputSha256 === input.inputSha256
        ) {
          matching.push(entry);
        }
      }
      // Prefer newest first: a fresh owner approval wins over an earlier consumed/expired one.
      matching.sort((a, b) => b.approvedAt - a.approvedAt);
      // 1. Live unused approval, or idempotent retry of the exact same toolUseId.
      for (const entry of matching) {
        if (entry.decision !== "approved" || entry.expiresAt <= now) continue;
        if (entry.usedAt === null) {
          entry.usedAt = now;
          entry.usedByToolUseId = toolUseId;
          prune(now);
          return {
            approved: true,
            id: entry.id,
            guard: entry.guard,
            title: entry.title,
            approvedAt: entry.approvedAt,
            expiresAt: entry.expiresAt,
          };
        }
        if (toolUseId !== null && entry.usedByToolUseId === toolUseId) {
          prune(now);
          return {
            approved: true,
            id: entry.id,
            guard: entry.guard,
            title: entry.title,
            approvedAt: entry.approvedAt,
            expiresAt: entry.expiresAt,
          };
        }
      }
      // 2. Live decline (owner explicitly declined this start).
      const declined = matching.find((e) => e.decision === "declined" && e.expiresAt > now);
      if (declined !== undefined) {
        prune(now);
        return { approved: false, reason: "declined", id: declined.id };
      }
      // 3. Already consumed by another tool call.
      const used = matching.find(
        (e) => e.decision === "approved" && e.usedAt !== null && e.expiresAt > now,
      );
      if (used !== undefined) {
        prune(now);
        return { approved: false, reason: "used", id: used.id };
      }
      // 4. Expired approval.
      const expired = matching.find((e) => e.decision === "approved" && e.expiresAt <= now);
      prune(now);
      if (expired !== undefined) {
        entries.delete(expired.id);
        return { approved: false, reason: "expired", id: expired.id };
      }
      return { approved: false, reason: "none" };
    },
  };
}

export interface GuardSkipped {
  readonly file: string;
  readonly issue: string;
}

type Decoded = { readonly ok: true; readonly request: GuardRequest } | GuardSkippedIssue;
type GuardSkippedIssue = { readonly ok: false; readonly issue: string };

const bad = (issue: string): GuardSkippedIssue => ({ ok: false, issue });

const parseObject = (text: string): Record<string, unknown> | null => {
  try {
    const parsed: unknown = JSON.parse(text);
    return typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
};

const decodeScripts = (value: unknown): ReadonlyArray<GuardScript> | null => {
  if (value === undefined) return [];
  if (!Array.isArray(value) || value.length > SCRIPTS_MAX) return null;
  const scripts: Array<GuardScript> = [];
  for (const each of value as Array<unknown>) {
    if (!Array.isArray(each) || each.length !== 2) return null;
    const [path, sha] = each as Array<unknown>;
    if (typeof path !== "string" || path.length > 4096 || !ABSOLUTE.test(path)) return null;
    if (path.includes("\u0000") || typeof sha !== "string" || !SHA256.test(sha)) return null;
    scripts.push([path, sha]);
  }
  return scripts;
};

/** The ask in a request file, by the one rule for cards; anything else is no ask. */
const decodeAsk = (value: unknown): OwnerAsk | null => {
  if (typeof value !== "object" || value === null) return null;
  const { blocks, why, until, tried } = value as Record<string, unknown>;
  const text = (field: unknown) => (typeof field === "string" ? field : undefined);
  const checked = checkAsk({
    blocks: blocks === "this_task" || blocks === "more" ? blocks : undefined,
    why: text(why),
    until: text(until),
    tried: text(tried),
    needsTried: true,
  });
  return checked.type === "ask" ? checked.ask : null;
};

/**
 * A request file's text as a request, or what is wrong with it. `file` is its name in `requests/`.
 * Only `typeof` and patterns touch the values: nothing in a file can throw or run long here.
 */
function decodeGuardRequest(file: string, text: string): Decoded {
  const r = parseObject(text);
  if (r === null) return bad("it is not a JSON object (a write cut short?)");
  if (r.version !== 1) return bad("its version is not 1, the one this T3 Code reads");
  if (typeof r.id !== "string" || !ID.test(r.id))
    return bad("its id is not 16 letters a-z or digits");
  if (file !== `${r.id}.json`) return bad("its name is not <its id>.json");
  if (typeof r.guard !== "string" || !GUARD.test(r.guard))
    return bad("its guard is not a plain name");
  const rawKind = r.kind;
  if (rawKind !== undefined && rawKind !== "command" && rawKind !== "override") {
    return bad("its kind is not command or override");
  }
  const kind: GuardRequestKind = rawKind ?? "command";
  if (r.threadId !== null && (typeof r.threadId !== "string" || !THREAD_ID.test(r.threadId))) {
    return bad("its threadId is not a thread id or null");
  }
  if (kind === "override" && r.threadId === null) {
    return bad("an override request must name its threadId");
  }
  const maxCommand = kind === "override" ? OVERRIDE_COMMAND_MAX : COMMAND_MAX;
  if (
    typeof r.command !== "string" ||
    r.command.trim() === "" ||
    r.command.length > maxCommand ||
    r.command.includes("\u0000")
  ) {
    return bad(`its command is empty, not text or longer than ${maxCommand} characters`);
  }
  const scripts = decodeScripts(r.scripts);
  if (scripts === null) return bad("its scripts are not a list of [absolute path, sha256]");
  if (kind === "override" && scripts.length > 0) {
    return bad("an override request takes no scripts");
  }
  if (typeof r.commandSha256 !== "string" || !SHA256.test(r.commandSha256)) {
    return bad("its commandSha256 is not 64 lowercase hex digits");
  }
  // What the owner reads is what the guard lets run: a file whose text differs is never shown.
  const expectedSha =
    kind === "override" ? overrideSha(r.command) : approvalSha(r.command, scripts);
  if (expectedSha !== r.commandSha256) {
    return bad(
      kind === "override"
        ? "its commandSha256 does not match its tool payload"
        : "its commandSha256 does not match its command and scripts",
    );
  }
  let title: string | null = null;
  let toolName: string | null = null;
  if (kind === "override") {
    // The file's own title and toolName are ignored: only the hashed payload is what an approval lets run.
    const shown = overrideShown(r.command);
    if (shown === null) {
      return bad(`its command is not a {tool, input} payload with a one-line tool name`);
    }
    ({ title, toolName } = shown);
  }
  if (
    typeof r.cwd !== "string" ||
    r.cwd.length > 4096 ||
    !ABSOLUTE.test(r.cwd) ||
    /[\u0000-\u001f]/.test(r.cwd)
  ) {
    return bad("its cwd is not an absolute folder path");
  }
  if (typeof r.reason !== "string" || r.reason.length > 4096) return bad("its reason is not text");
  const createdAt = timeOf(r.createdAt);
  if (createdAt === null) return bad("its createdAt is not a time (ms or ISO 8601)");
  return {
    ok: true,
    request: {
      id: r.id,
      guard: r.guard,
      kind,
      title,
      toolName,
      threadId: r.threadId,
      command: r.command,
      scripts,
      commandSha256: r.commandSha256,
      cwd: r.cwd,
      // One line of at most 300 characters, as the contract has it, whatever the file holds.
      reason: r.reason.replace(/\s+/g, " ").trim().slice(0, 300),
      createdAt,
      ask: decodeAsk(r.ask),
    },
  };
}

/** Keys of a start a usage or model guard refuses on, by the label the owner reads. */
const PICK_LABELS = new Map([
  ["providerInstanceId", "provider"],
  ["instanceId", "provider"],
  ["provider", "provider"],
  ["driverKind", "driver"],
  ["model", "model"],
  ["effort", "effort"],
  ["reasoningEffort", "effort"],
  ["ultracode", "ultracode"],
]);

/** Every provider, model and effort an override's tool input picks, wherever it nests (threads, target, options). */
function overridePicks(input: unknown): ReadonlyArray<string> {
  const found = new Set<string>();
  let budget = 2000;
  const add = (key: unknown, value: unknown) => {
    const label = typeof key === "string" ? PICK_LABELS.get(key) : undefined;
    if (label === undefined) return;
    if (typeof value !== "string" && typeof value !== "boolean" && typeof value !== "number")
      return;
    const text = oneLine(String(value));
    if (text !== "") found.add(`${label} ${text}`);
  };
  const walk = (value: unknown, depth: number): void => {
    if (--budget < 0 || depth > 8 || typeof value !== "object" || value === null) return;
    if (Array.isArray(value)) {
      for (const each of value) walk(each, depth + 1);
      return;
    }
    const record = value as Record<string, unknown>;
    add(record.id, record.value); // an options list: [{ id, value }]
    for (const [key, each] of Object.entries(record)) {
      add(key, each);
      // usage-guard also reads a `target` given as JSON text.
      walk(key === "target" && typeof each === "string" ? parseObject(each) : each, depth + 1);
    }
  };
  walk(input, 0);
  return [...found];
}

function oneLine(text: string): string {
  return text.replace(/[\u0000-\u001f\u007f\s]+/g, " ").trim();
}

/** The task's own title (the agent's words, but part of the payload), as guard_override.task_title finds it. */
function overrideTaskTitle(input: unknown): string {
  if (typeof input !== "object" || input === null || Array.isArray(input)) return "";
  const record = input as Record<string, unknown>;
  const first = (from: Record<string, unknown>, keys: ReadonlyArray<string>) => {
    for (const key of keys) {
      const value = from[key];
      if (typeof value === "string" && value.trim() !== "") {
        return oneLine(value.trim().split(/\r?\n/)[0]!);
      }
    }
    return "";
  };
  const own = first(record, ["title", "description", "task", "prompt", "name"]);
  if (own !== "" || !Array.isArray(record.threads)) return own;
  for (const thread of record.threads as Array<unknown>) {
    if (typeof thread !== "object" || thread === null) continue;
    const text = first(thread as Record<string, unknown>, ["title", "task", "prompt"]);
    if (text !== "") return text;
  }
  return "";
}

/**
 * What an override's line says, derived from its hashed payload alone: the tool, and the provider,
 * model and effort it picks ahead of its own title, so a request file cannot dress up what it allows.
 */
function overrideShown(command: string): { title: string; toolName: string } | null {
  const payload = parseObject(command);
  if (payload === null || typeof payload.tool !== "string") return null;
  const toolName = payload.tool.trim();
  if (toolName === "" || toolName.length > TOOL_NAME_MAX || /[\u0000-\u001f]/.test(toolName)) {
    return null;
  }
  const picks = overridePicks(payload.input).join(" · ");
  const task = overrideTaskTitle(payload.input);
  const title = [picks, task].filter((part) => part !== "").join(": ") || toolName;
  return {
    title: title.length > TITLE_MAX ? `${title.slice(0, TITLE_MAX - 1)}…` : title,
    toolName,
  };
}

/** The decision as its file holds it: times as ISO 8601 text in UTC. */
const encodeDecision = (d: GuardDecision) =>
  `${JSON.stringify({
    version: d.version,
    id: d.id,
    decision: d.decision,
    commandSha256: d.commandSha256,
    cwd: d.cwd,
    decidedAt: DateTime.formatIso(DateTime.makeUnsafe(d.decidedAt)),
    until: DateTime.formatIso(DateTime.makeUnsafe(d.until)),
  })}\n`;

/** The server's own ledger entry: written and read only by this server. */
const encodeLedger = (entry: GuardLedgerEntry) => `${JSON.stringify(entry)}\n`;

/** The decision file's fields this server compares with its ledger; `null` when it is not one. */
const decodeDecision = (text: string): GuardDecision | null => {
  const d = parseObject(text);
  if (d === null) return null;
  const decidedAt = timeOf(d.decidedAt);
  const until = timeOf(d.until);
  return d.version === 1 &&
    typeof d.id === "string" &&
    (d.decision === "approved" || d.decision === "declined") &&
    typeof d.commandSha256 === "string" &&
    typeof d.cwd === "string" &&
    decidedAt !== null &&
    until !== null
    ? {
        version: 1,
        id: d.id,
        decision: d.decision,
        commandSha256: d.commandSha256,
        cwd: d.cwd,
        decidedAt,
        until,
      }
    : null;
};

const decodeLedger = (id: string, text: string): GuardLedgerEntry | null => {
  const decision = decodeDecision(text);
  const e = parseObject(text);
  if (decision === null || e === null || decision.id !== id) return null;
  const scripts = decodeScripts(e.scripts);
  const nullableText = (value: unknown) =>
    value === null ? null : typeof value === "string" ? value : undefined;
  const threadId = nullableText(e.threadId);
  const topThreadId = nullableText(e.topThreadId);
  const wokenThreadId = nullableText(e.wokenThreadId);
  const wokenAt = e.wokenAt === null ? null : timeOf(e.wokenAt);
  if (
    typeof e.command !== "string" ||
    scripts === null ||
    threadId === undefined ||
    topThreadId === undefined ||
    wokenThreadId === undefined ||
    (e.wokenAt !== null && wokenAt === null)
  ) {
    return null;
  }
  return {
    ...decision,
    ...(e.kind === "command" || e.kind === "override" ? { kind: e.kind } : {}),
    ...(typeof e.guard === "string" ? { guard: e.guard } : {}),
    ...(e.title === null || typeof e.title === "string" ? { title: e.title } : {}),
    ...(e.toolName === null || typeof e.toolName === "string" ? { toolName: e.toolName } : {}),
    command: e.command,
    scripts,
    threadId,
    topThreadId,
    wokenAt,
    wokenThreadId,
  };
};

/** The decision file matches what the ledger recorded: written by this server for this request. */
export const sameDecision = (a: GuardDecision, b: GuardDecision) =>
  a.id === b.id &&
  a.decision === b.decision &&
  a.commandSha256 === b.commandSha256 &&
  a.cwd === b.cwd;

export type RequestsRead =
  | {
      readonly ok: true;
      /** The requests read (the newest 2000 files at most), whatever their age or decision. */
      readonly requests: ReadonlyArray<GuardRequest>;
      readonly skipped: ReadonlyArray<GuardSkipped>;
      /** Ids with a decision this server wrote (in its ledger). */
      readonly decided: ReadonlySet<string>;
      /** Ids with a decision file this server did not write: never relayed, named on the page. */
      readonly foreign: ReadonlySet<string>;
    }
  | { readonly ok: false; readonly issue: string };

export type RequestRead =
  | { readonly type: "none" }
  /** A folder is not fit to use: nothing is read. */
  | { readonly type: "unusable"; readonly issue: string }
  | { readonly type: "skipped"; readonly issue: string }
  | { readonly type: "read"; readonly request: GuardRequest };

/** A decision file: none, the decision, or a file that is there but is not one (decided all the same). */
export type DecisionRead =
  | { readonly type: "none" }
  | { readonly type: "read"; readonly decision: GuardDecision }
  | { readonly type: "unreadable"; readonly issue: string };

export type LedgerRead =
  | { readonly type: "none" }
  | { readonly type: "read"; readonly entry: GuardLedgerEntry }
  | { readonly type: "unreadable"; readonly issue: string };

export interface GuardApprovalsStore {
  /** The shared folder's absolute path; `null` when this server keeps none (a test of a part alone). */
  readonly dir: string | null;
  readonly read: Effect.Effect<RequestsRead>;
  readonly request: (id: string) => Effect.Effect<RequestRead>;
  readonly decision: (id: string) => Effect.Effect<DecisionRead>;
  /** Writes the decision file unless one exists ("already"); fails with the reason when it cannot. */
  readonly writeDecision: (decision: GuardDecision) => Effect.Effect<"written" | "already", string>;
  readonly ledger: (id: string) => Effect.Effect<LedgerRead>;
  /** Records a decision before its file is written; "already" when one is recorded. */
  readonly writeLedger: (entry: GuardLedgerEntry) => Effect.Effect<"written" | "already", string>;
  /** Best effort: a mark that is not written means one more wake at worst, never a lost one. */
  readonly markWoken: (id: string, threadId: string | null, at: number) => Effect.Effect<void>;
  /**
   * Makes a refused command a card (issue 3377): moves the file the guard left in `refused/` (or an
   * older kit in `requests/`) to `requests/` with the agent's ask and the time of it. Only for the
   * thread the guard refused. Stopped half-way, the next call finds the card (`already`).
   */
  readonly ask: (input: {
    readonly id: string;
    readonly threadId: string;
    readonly ask: OwnerAsk;
    readonly now: number;
  }) => Effect.Effect<"asked" | "already" | "unknown", string>;
  /** Removes a request's file (one that is gone is fine); its ledger entry and decision stay. */
  readonly removeRequest: (id: string) => Effect.Effect<void>;
  /** Ids in the ledger, for the start's sweep. */
  readonly ledgerIds: Effect.Effect<ReadonlyArray<string>>;
  /** Makes the folders (0700) and removes files of this contract older than 7 days. */
  readonly tidy: (now: number) => Effect.Effect<void>;
}

const NO_STORE: GuardApprovalsStore = {
  dir: null,
  read: Effect.succeed({
    ok: true,
    requests: [],
    skipped: [],
    decided: new Set(),
    foreign: new Set(),
  }),
  request: () => Effect.succeed({ type: "none" }),
  decision: () => Effect.succeed({ type: "none" }),
  writeDecision: () => Effect.fail("This server keeps no guard approvals."),
  ledger: () => Effect.succeed({ type: "none" }),
  writeLedger: () => Effect.fail("This server keeps no guard approvals."),
  markWoken: () => Effect.void,
  ask: () => Effect.fail("This server keeps no guard approvals."),
  removeRequest: () => Effect.void,
  ledgerIds: Effect.succeed([]),
  tidy: () => Effect.void,
};

const codeOf = (error: unknown) =>
  typeof error === "object" && error !== null && "code" in error && typeof error.code === "string"
    ? error.code
    : "error";

type FileRead =
  | { readonly type: "missing" }
  | { readonly type: "skip"; readonly issue: string }
  | { readonly type: "text"; readonly text: string };

/**
 * One file, never through a symlink, a FIFO or a device (non-blocking open, then fstat), and never
 * more than FILE_MAX_BYTES of it. Windows lacks the flags: there lstat looks first.
 */
function readGuarded(file: string): FileRead {
  let fd: number;
  try {
    if (NodeFS.constants.O_NOFOLLOW === undefined && NodeFS.lstatSync(file).isSymbolicLink()) {
      return { type: "skip", issue: "it is a symlink" };
    }
    fd = NodeFS.openSync(
      file,
      NodeFS.constants.O_RDONLY |
        (NodeFS.constants.O_NOFOLLOW ?? 0) |
        (NodeFS.constants.O_NONBLOCK ?? 0),
    );
  } catch (error) {
    const code = codeOf(error);
    if (code === "ENOENT") return { type: "missing" };
    return {
      type: "skip",
      issue: code === "ELOOP" ? "it is a symlink" : `it cannot be read (${code})`,
    };
  }
  try {
    const info = NodeFS.fstatSync(fd);
    if (!info.isFile()) return { type: "skip", issue: "it is not a plain file" };
    if (info.size > FILE_MAX_BYTES) {
      return { type: "skip", issue: `it is larger than ${FILE_MAX_BYTES} bytes` };
    }
    // One byte more than allowed: a file that grew since the fstat is still caught.
    const bytes = Buffer.alloc(FILE_MAX_BYTES + 1);
    let size = 0;
    while (size < bytes.length) {
      const read = NodeFS.readSync(fd, bytes, size, bytes.length - size, size);
      if (read <= 0) break;
      size += read;
    }
    if (size > FILE_MAX_BYTES) {
      return { type: "skip", issue: `it is larger than ${FILE_MAX_BYTES} bytes` };
    }
    return {
      type: "text",
      text: new TextDecoder("utf-8", { fatal: true }).decode(bytes.subarray(0, size)),
    };
  } catch (error) {
    return { type: "skip", issue: `it cannot be read (${codeOf(error)}, or not UTF-8)` };
  } finally {
    NodeFS.closeSync(fd);
  }
}

type Listed = { readonly name: string; readonly id: string; readonly mtimeMs: number };

type Listing =
  | {
      readonly ok: true;
      /** Plain files with a contract name, newest first. */
      readonly files: ReadonlyArray<Listed>;
      /** Other entries, named (never followed). */
      readonly skipped: ReadonlyArray<GuardSkipped>;
      /** Temp files (`.<id>...tmp`), for the tidy. */
      readonly temps: ReadonlyArray<Listed>;
      /** Entries past ENTRIES_MAX, not looked at. */
      readonly more: boolean;
    }
  | { readonly ok: false; readonly issue: string };

/** A folder's entries, ENTRIES_MAX at most; each one lstat'ed, none followed. */
function listFolder(folder: string): Listing {
  let dir: NodeFS.Dir;
  try {
    dir = NodeFS.opendirSync(folder);
  } catch (error) {
    const code = codeOf(error);
    if (code === "ENOENT") return { ok: true, files: [], skipped: [], temps: [], more: false };
    return { ok: false, issue: `the folder ${folder} cannot be read (${code})` };
  }
  const files: Array<Listed> = [];
  const temps: Array<Listed> = [];
  const skipped: Array<GuardSkipped> = [];
  let seen = 0;
  let more = false;
  try {
    for (let entry = dir.readSync(); entry !== null; entry = dir.readSync()) {
      if (seen++ >= ENTRIES_MAX) {
        more = true;
        break;
      }
      const name = entry.name;
      const isTemp = TEMP.test(name);
      const match = NAME.exec(name);
      if (!isTemp && match === null) {
        // A dot file is someone's write in flight; anything else is named.
        if (!name.startsWith("."))
          skipped.push({ file: capped(name), issue: "its name is not <id>.json" });
        continue;
      }
      let info: NodeFS.Stats;
      try {
        info = NodeFS.lstatSync(NodePath.join(folder, name));
      } catch {
        continue; // gone between the listing and the lstat
      }
      if (!info.isFile()) {
        if (!isTemp) skipped.push({ file: name, issue: "it is not a plain file" });
        continue;
      }
      const listed = { name, id: match?.[1] ?? "", mtimeMs: info.mtimeMs };
      (isTemp ? temps : files).push(listed);
    }
  } catch (error) {
    return { ok: false, issue: `the folder ${folder} cannot be read (${codeOf(error)})` };
  } finally {
    try {
      dir.closeSync();
    } catch {
      // closed already
    }
  }
  files.sort((a, b) => b.mtimeMs - a.mtimeMs || a.name.localeCompare(b.name));
  return { ok: true, files, skipped, temps, more };
}

/** Writes bytes to a new temp file (exclusive, no-follow, 0600, on disk). */
function writeTemp(folder: string, id: string, text: string): string {
  const temp = NodePath.join(folder, `.${id}.${SecureRandom.uuidV4Unsafe()}.tmp`);
  const fd = NodeFS.openSync(
    temp,
    NodeFS.constants.O_WRONLY |
      NodeFS.constants.O_CREAT |
      NodeFS.constants.O_EXCL |
      (NodeFS.constants.O_NOFOLLOW ?? 0),
    0o600,
  );
  try {
    NodeFS.fchmodSync(fd, 0o600);
    NodeFS.writeFileSync(fd, text);
    NodeFS.fsyncSync(fd);
  } finally {
    NodeFS.closeSync(fd);
  }
  return temp;
}

/** Links a new file in whole under its name: never over an earlier one (two taps: the second finds the first). */
function linkNew(folder: string, id: string, text: string): "written" | "already" {
  const temp = writeTemp(folder, id, text);
  try {
    NodeFS.linkSync(temp, NodePath.join(folder, `${id}.json`));
    return "written";
  } catch (error) {
    if (codeOf(error) === "EEXIST") return "already";
    throw error;
  } finally {
    try {
      NodeFS.unlinkSync(temp);
    } catch {
      // the tidy removes it
    }
  }
}

/**
 * The folder is there (made 0700 when missing), a real folder of this server's user that no one
 * else can write; else what is wrong, and it is not used.
 */
function folderIssue(
  folder: string,
  host: { readonly windows: boolean; readonly uid: number | undefined },
): string | null {
  try {
    NodeFS.mkdirSync(folder, { mode: 0o700 });
  } catch (error) {
    if (codeOf(error) !== "EEXIST") {
      return `the folder ${folder} cannot be made (${codeOf(error)})`;
    }
  }
  let info: NodeFS.Stats;
  try {
    info = NodeFS.lstatSync(folder);
  } catch (error) {
    return `the folder ${folder} cannot be read (${codeOf(error)})`;
  }
  if (info.isSymbolicLink()) return `${folder} is a symlink, not a folder: it is not used`;
  if (!info.isDirectory()) return `${folder} is not a folder: it is not used`;
  if (host.uid !== undefined && info.uid !== host.uid) {
    return `the folder ${folder} belongs to another user: it is not used`;
  }
  if (!host.windows && (info.mode & 0o022) !== 0) {
    return `other users can write in the folder ${folder}: it is not used (chmod 700 it)`;
  }
  return null;
}

/**
 * This server's folder as an absolute path, for `T3CODE_GUARD_APPROVALS_DIR` in each agent's env;
 * `null` without the server's config (then the env is not set and the guard approves nothing).
 */
export const guardApprovalsDir: Effect.Effect<string | null> = Effect.gen(function* () {
  const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
  const paths = yield* Effect.serviceOption(Path.Path);
  if (Option.isNone(config) || Option.isNone(paths)) return null;
  return paths.value.resolve(paths.value.join(config.value.stateDir, GUARD_APPROVALS_FOLDER));
});

/** A parked refusal as the request a person answers, in the guard's own file format. */
const askedText = (request: GuardRequest, ask: OwnerAsk, now: number) => {
  const { title, toolName, kind, ...fields } = request;
  return JSON.stringify({
    ...fields,
    version: 1,
    ...(kind === "override" ? { kind, title, toolName } : {}),
    createdAt: DateTime.formatIso(DateTime.makeUnsafe(now)),
    ask,
  });
};

/** The store of this server's state folder; without the server's config, none. */
export const makeGuardApprovalsStore: Effect.Effect<GuardApprovalsStore> = Effect.gen(function* () {
  const dir = yield* guardApprovalsDir;
  const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
  if (dir === null || Option.isNone(config)) return NO_STORE;
  const requestsDir = NodePath.join(dir, "requests");
  const decisionsDir = NodePath.join(dir, "decisions");
  /** What a guard refused and nobody asked the owner for: never listed, only `ask` reads it. */
  const refusedDir = NodePath.join(dir, "refused");
  const ledgerDir = NodePath.resolve(config.value.stateDir, GUARD_APPROVALS_LEDGER_FOLDER);
  const host = {
    windows: (yield* HostProcess.Platform) === "win32",
    uid: yield* HostProcess.UserId,
  };

  /** Every folder fit to use, or the first that is not. Checked on each use: a folder can change. */
  const foldersIssue = () => {
    try {
      NodeFS.mkdirSync(NodePath.dirname(dir), { recursive: true, mode: 0o700 });
    } catch {
      // folderIssue names it
    }
    for (const folder of [dir, requestsDir, decisionsDir, refusedDir, ledgerDir]) {
      const issue = folderIssue(folder, host);
      if (issue !== null) return issue;
    }
    return null;
  };

  const readRequest = (id: string, folder = requestsDir): RequestRead => {
    const file = readGuarded(NodePath.join(folder, `${id}.json`));
    if (file.type === "missing") return { type: "none" };
    if (file.type === "skip") return { type: "skipped", issue: file.issue };
    const decoded = decodeGuardRequest(`${id}.json`, file.text);
    return decoded.ok
      ? { type: "read", request: decoded.request }
      : { type: "skipped", issue: decoded.issue };
  };

  const read = Effect.sync((): RequestsRead => {
    const issue = foldersIssue();
    if (issue !== null) return { ok: false, issue };
    const listing = listFolder(requestsDir);
    if (!listing.ok) return listing;
    const ledgerListing = listFolder(ledgerDir);
    if (!ledgerListing.ok) return ledgerListing;
    const decisionListing = listFolder(decisionsDir);
    if (!decisionListing.ok) return decisionListing;
    const decided = new Set(ledgerListing.files.map((each) => each.id));
    const foreign = new Set(
      decisionListing.files.filter((each) => !decided.has(each.id)).map((each) => each.id),
    );
    const requests: Array<GuardRequest> = [];
    const skipped: Array<GuardSkipped> = [...listing.skipped];
    for (const each of listing.files.slice(0, SCAN_MAX)) {
      const one = readRequest(each.id);
      if (one.type === "read") requests.push(one.request);
      else if (one.type === "skipped") skipped.push({ file: each.name, issue: capped(one.issue) });
    }
    const unread = listing.files.length - Math.min(listing.files.length, SCAN_MAX);
    if (unread > 0 || listing.more) {
      skipped.push({
        file: "requests/",
        issue: `${unread}${listing.more ? "+" : ""} older files were not read (the newest ${SCAN_MAX} are)`,
      });
    }
    return { ok: true, requests, skipped, decided, foreign };
  });

  const request = (id: string) =>
    Effect.sync((): RequestRead => {
      const issue = foldersIssue();
      return issue !== null ? { type: "unusable", issue } : readRequest(id);
    });

  const decision = (id: string) =>
    Effect.sync((): DecisionRead => {
      const file = readGuarded(NodePath.join(decisionsDir, `${id}.json`));
      if (file.type === "missing") return { type: "none" };
      if (file.type === "skip") return { type: "unreadable", issue: file.issue };
      const decoded = decodeDecision(file.text);
      return decoded === null
        ? { type: "unreadable", issue: "it is not a decision" }
        : { type: "read", decision: decoded };
    });

  const ledger = (id: string) =>
    Effect.sync((): LedgerRead => {
      const file = readGuarded(NodePath.join(ledgerDir, `${id}.json`));
      if (file.type === "missing") return { type: "none" };
      if (file.type === "skip") return { type: "unreadable", issue: file.issue };
      const entry = decodeLedger(id, file.text);
      return entry === null
        ? { type: "unreadable", issue: "its ledger entry is not one" }
        : { type: "read", entry };
    });

  const writeIn = (folder: string, label: string) => (id: string, text: string) =>
    Effect.try({
      try: () => {
        const issue = foldersIssue();
        if (issue !== null) throw new Error(issue);
        return linkNew(folder, id, text);
      },
      catch: (error) =>
        `the ${label} could not be written in ${folder} (${error instanceof Error ? error.message : codeOf(error)})`,
    });

  const writeDecision = (value: GuardDecision) =>
    writeIn(decisionsDir, "decision")(value.id, encodeDecision(value));

  const writeLedger = (entry: GuardLedgerEntry) =>
    writeIn(ledgerDir, "ledger entry")(entry.id, encodeLedger(entry));

  const markWoken = Effect.fn("guardApprovals.markWoken")(
    function* (id: string, threadId: string | null, at: number) {
      const current = yield* ledger(id);
      if (current.type !== "read") return;
      const next = { ...current.entry, wokenAt: at, wokenThreadId: threadId };
      yield* Effect.try({
        try: () => {
          // Whole under its name or not at all; rename replaces a symlink, never writes through it.
          const temp = writeTemp(ledgerDir, id, encodeLedger(next));
          try {
            NodeFS.renameSync(temp, NodePath.join(ledgerDir, `${id}.json`));
          } catch (error) {
            NodeFS.rmSync(temp, { force: true });
            throw error;
          }
        },
        catch: codeOf,
      });
    },
    (effect, id) =>
      effect.pipe(
        Effect.catch((code) =>
          Effect.logWarning("guard approvals: the wake mark could not be written", { id, code }),
        ),
      ),
  );

  const ask: GuardApprovalsStore["ask"] = ({ id, threadId, ask: said, now }) =>
    Effect.try({
      try: () => {
        const issue = foldersIssue();
        if (issue !== null) throw new Error(issue);
        const parked = NodePath.join(refusedDir, `${id}.json`);
        for (const folder of [requestsDir, refusedDir]) {
          const found = readRequest(id, folder);
          if ("issue" in found) throw new Error(found.issue);
          if (found.type === "none" || found.request.threadId !== threadId) continue;
          if (found.request.ask !== null) {
            NodeFS.rmSync(parked, { force: true });
            return "already" as const;
          }
          const { request } = found;
          const temp = writeTemp(requestsDir, id, askedText(request, said, now));
          try {
            NodeFS.renameSync(temp, NodePath.join(requestsDir, `${id}.json`));
          } catch (error) {
            NodeFS.rmSync(temp, { force: true });
            throw error;
          }
          NodeFS.rmSync(parked, { force: true });
          return "asked" as const;
        }
        return "unknown" as const;
      },
      catch: (error) => (error instanceof Error ? error.message : codeOf(error)),
    });

  const removeRequest = (id: string) =>
    Effect.try({
      try: () => {
        // unlink never follows a symlink; the folders are checked as before any write.
        if (foldersIssue() === null) NodeFS.unlinkSync(NodePath.join(requestsDir, `${id}.json`));
      },
      catch: codeOf,
    }).pipe(
      Effect.catch((code) =>
        code === "ENOENT"
          ? Effect.void
          : Effect.logWarning("guard approvals: a request could not be removed", { id, code }),
      ),
    );

  const ledgerIds = Effect.sync(() => {
    const listing = listFolder(ledgerDir);
    return listing.ok ? listing.files.slice(0, SCAN_MAX).map((each) => each.id) : [];
  });

  /** Removes this contract's plain files older than 7 days and temp files older than an hour. */
  const prune = (folder: string, now: number) => {
    const listing = listFolder(folder);
    if (!listing.ok) return listing.issue;
    const old = [
      ...listing.files.filter((each) => each.mtimeMs < now - PRUNE_MS),
      ...listing.temps.filter((each) => each.mtimeMs < now - TEMP_PRUNE_MS),
    ];
    for (const each of old) {
      try {
        NodeFS.unlinkSync(NodePath.join(folder, each.name));
      } catch {
        // gone, or not ours to remove: left
      }
    }
    return null;
  };

  const tidy = (now: number) =>
    Effect.sync(() => {
      const issue = foldersIssue();
      if (issue !== null) return [issue];
      // `used/` is the guard's: never touched here.
      return [requestsDir, decisionsDir, refusedDir, ledgerDir].flatMap(
        (folder) => prune(folder, now) ?? [],
      );
    }).pipe(
      Effect.flatMap((issues) =>
        issues.length === 0
          ? Effect.void
          : Effect.logWarning("guard approvals: could not tidy", { issues }),
      ),
    );

  const store: GuardApprovalsStore = {
    dir,
    read,
    request,
    decision,
    writeDecision,
    ledger,
    writeLedger,
    markWoken,
    ask,
    removeRequest,
    ledgerIds,
    tidy,
  };
  return store;
});
