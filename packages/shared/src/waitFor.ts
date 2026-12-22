/**
 * Fork: pure parts of waits (`wait_for`): checking a request, the dedupe key, the judges, every
 * state change of a stored wait and the message texts. Nothing here reads a clock, a file or a
 * process; the wait service passes `now` and what it read.
 */
import { sha256 } from "@noble/hashes/sha2";
import type {
  PullRequestCheck,
  PullRequestCheckStatus,
  PullRequestState,
  ThreadId,
} from "@t3tools/contracts";
import type {
  WaitChecks,
  WaitForInput,
  WaitForSettings,
  WaitOutcome,
  WaitRecord,
  WaitResult,
  WaitSignal,
  WaitState,
  WaitTarget,
  WaitToolFailureCode,
} from "@t3tools/contracts/waitFor";
import * as DateTime from "effect/DateTime";
import * as Hex from "effect/encoding/Hex";

/** A chain of gone or stopped threads ends here, so a loop cannot go round for ever. */
export const MAX_HAND_OVERS = 5;
/** Waits for one receiver go in one message, at most this many. */
const MAX_JOINED = 10;
const UNIT_NAME_PATTERN = /^[A-Za-z0-9@_.:][A-Za-z0-9@_.:-]{0,199}$/u;
const DETAIL_MAX = 300;
/**
 * Stored sizes, counted in bytes as the store file holds them (JSON-escaped UTF-8: a control
 * character takes 6 bytes, a CJK one 3). With these, the biggest open record the caps allow takes
 * about 5.0 KB, so `MAX_OPEN_WAITS` of them fill about 5.0 MB (5,023,036 bytes measured) of the
 * store's 8 MiB (8,388,608 bytes).
 */
/** A wait's target (`spec`), e.g. a file path or a check's arguments. */
export const MAX_SPEC_BYTES = 2048;
/** The caller's note. */
export const MAX_NOTE_BYTES = 600;
/** A frozen result's detail and the last failed read (`lastError`) each. */
export const MAX_STORED_TEXT_BYTES = 600;

const MS_PER_SECOND = 1000;
const MS_PER_HOUR = 3_600_000;

export type WaitRefusal = {
  readonly ok: false;
  readonly code: Extract<WaitToolFailureCode, "invalid" | "unknown_check" | "not_supported">;
  readonly message: string;
};

export interface ValidateWaitSpecInput {
  readonly input: WaitForInput;
  /** The checks of the project the thread is in now. */
  readonly checks: WaitChecks;
  readonly platform: NodeJS.Platform;
  /** Provider instance ids a slot wait may name. */
  readonly accounts: ReadonlySet<string>;
  /**
   * False: a check's `argPattern` is not run here. The server runs an owner's pattern in a worker
   * with a time limit (a slow pattern could hold the event loop), and tests it there.
   */
  readonly testArgPattern?: boolean | undefined;
}

const refuse = (code: WaitRefusal["code"], message: string): WaitRefusal => ({
  ok: false,
  code,
  message,
});

/**
 * An absolute path on this machine. On every OS a path that starts with two separators is
 * refused: `\\host\share` and `//host/share` reach another host (on Windows a `stat` on one sends
 * the user's credentials there), and `\\?\` and `\\.\` name devices and pipes. On Windows only a
 * drive path with its separator (`C:\`) is absolute; `C:foo` is relative to that drive.
 */
function isLocalAbsolutePath(path: string, platform: NodeJS.Platform): boolean {
  if (/^[\\/]{2}/u.test(path)) return false;
  if (platform === "win32") {
    return /^[A-Za-z]:[\\/]/u.test(path) && !path.split(/[\\/]/u).some(isWindowsDeviceName);
  }
  return path.startsWith("/");
}

/**
 * On Windows `CON`, `NUL`, `COM1`, `LPT1`, `CONIN$` and the like name a device in every folder,
 * also with an extension, a colon (`NUL:`, `con:x`), or trailing dots and spaces
 * (`C:\x\nul.txt`), so `stat` would touch it. The name is the part before the first `.` or `:`.
 */
function isWindowsDeviceName(segment: string): boolean {
  const base = segment.split(/[.:]/u)[0]!.replace(/[ .]+$/u, "");
  return /^(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$|clock\$)$/iu.test(base);
}

const textEncoder = new TextEncoder();
/**
 * Text that goes into a message (a note, a path, a repository, a check argument) is refused with
 * any of these; `messageText` also turns them into spaces for records stored before this check.
 */
const HAS_LINE_BREAK_OR_CONTROL = /[\p{Cc}\p{Zl}\p{Zp}]/u;
const PR_NEEDS =
  'Kind "pr" needs "pr": {url}, or {number} (and "repository" when it is not this project\'s).';

/** Bytes `text` takes in the store file: JSON-escaped, in UTF-8, without the quotes. */
export function storedBytes(text: string): number {
  return textEncoder.encode(JSON.stringify(text)).byteLength - 2;
}

/** Cuts `text` so it takes at most `maxBytes` in the store file, ending in "…" when cut. */
export function clipStored(text: string, maxBytes = MAX_STORED_TEXT_BYTES): string {
  if (storedBytes(text) <= maxBytes) return text;
  const room = maxBytes - storedBytes("…");
  let used = 0;
  let kept = "";
  for (const character of text) {
    const size = storedBytes(character);
    if (used + size > room) break;
    used += size;
    kept += character;
  }
  return `${kept}…`;
}

/** A check's `argPattern` as it is tested: the whole argument must match, whatever anchors it has. */
function argPatternRegExp(argPattern: string): RegExp {
  return new RegExp(`^(?:${argPattern})$`, "u");
}

/**
 * Checks a `wait_for` call and fills in every default, so equal conditions give equal targets. The
 * target and the note must fit `MAX_SPEC_BYTES` and `MAX_NOTE_BYTES` as stored.
 */
export function validateWaitSpec(
  request: ValidateWaitSpecInput,
): { readonly ok: true; readonly target: WaitTarget } | WaitRefusal {
  const note = request.input.note;
  if (note !== undefined && storedBytes(note) > MAX_NOTE_BYTES) {
    return refuse("invalid", `The note is too long: at most ${MAX_NOTE_BYTES} bytes as stored.`);
  }
  if (note !== undefined && HAS_LINE_BREAK_OR_CONTROL.test(note)) {
    return refuse("invalid", "The note must be one line, without control characters.");
  }
  const checked = validateTarget(request);
  if (!checked.ok) return checked;
  const specBytes = textEncoder.encode(JSON.stringify(checked.target.spec)).byteLength;
  if (specBytes > MAX_SPEC_BYTES) {
    return refuse(
      "invalid",
      `The ${checked.target.kind} target is too long: ${specBytes} bytes as stored, at most ${MAX_SPEC_BYTES}.`,
    );
  }
  return checked;
}

function validateTarget({
  input,
  checks,
  platform,
  testArgPattern = true,
  accounts,
}: ValidateWaitSpecInput): { readonly ok: true; readonly target: WaitTarget } | WaitRefusal {
  const fields = {
    pr: input.pr,
    file: input.file,
    unit: input.unit,
    check: input.check,
    slot: input.slot,
    signal: input.signal,
  };
  const given = Object.entries(fields).filter(([, value]) => value !== undefined);
  const other = given.find(([kind]) => kind !== input.kind);
  if (other !== undefined) {
    return refuse(
      "invalid",
      `Give only "${input.kind}" for kind "${input.kind}", not "${other[0]}".`,
    );
  }
  switch (input.kind) {
    case "pr": {
      if (input.pr === undefined) {
        return refuse("invalid", PR_NEEDS);
      }
      // The server reads a URL into host, repository and number before this check.
      if (input.pr.url !== undefined) {
        return refuse("not_supported", "This server cannot read a pull request URL here.");
      }
      const { number, repository, until } = input.pr;
      if (number === undefined) {
        return refuse("invalid", PR_NEEDS);
      }
      if (repository !== undefined && HAS_LINE_BREAK_OR_CONTROL.test(repository)) {
        return refuse("invalid", "The repository must be one line, without control characters.");
      }
      return {
        ok: true,
        target: {
          kind: "pr",
          spec: {
            number,
            ...(repository === undefined ? {} : { repository }),
            until: until ?? "checks",
          },
        },
      };
    }
    case "file": {
      if (input.file === undefined) return refuse("invalid", 'Kind "file" needs "file": {path}.');
      const { path, until } = input.file;
      if (HAS_LINE_BREAK_OR_CONTROL.test(path)) {
        return refuse("invalid", "The file path must be one line, without control characters.");
      }
      if (!isLocalAbsolutePath(path, platform)) {
        return refuse(
          "invalid",
          "The file path must be an absolute path on this machine, not a network or device path.",
        );
      }
      return { ok: true, target: { kind: "file", spec: { path, until: until ?? "exists" } } };
    }
    case "unit": {
      if (input.unit === undefined) return refuse("invalid", 'Kind "unit" needs "unit": {name}.');
      if (platform !== "linux") {
        return refuse("not_supported", "Unit waits need systemd on Linux. Use a check command.");
      }
      const { name, scope, missing } = input.unit;
      if (!UNIT_NAME_PATTERN.test(name))
        return refuse("invalid", "That is not a systemd unit name.");
      return {
        ok: true,
        target: {
          kind: "unit",
          spec: { name, scope: scope ?? "system", ...(missing === "ended" ? { missing } : {}) },
        },
      };
    }
    case "check": {
      if (input.check === undefined)
        return refuse("invalid", 'Kind "check" needs "check": {name}.');
      const { name } = input.check;
      const args = input.check.args ?? [];
      const check = Object.hasOwn(checks, name) ? checks[name] : undefined;
      if (check === undefined) {
        const names = Object.keys(checks).sort();
        return refuse(
          "unknown_check",
          names.length === 0
            ? `No check "${name}": this project has no checks.`
            : `No check "${name}". Checks: ${names.join(", ")}.`,
        );
      }
      if (args.length > check.maxArgs) {
        return refuse("invalid", `Check "${name}" takes at most ${check.maxArgs} argument(s).`);
      }
      const pattern = testArgPattern ? argPatternRegExp(check.argPattern) : null;
      const bad = args.find(
        (arg) =>
          arg.startsWith("-") ||
          HAS_LINE_BREAK_OR_CONTROL.test(arg) ||
          (pattern !== null && !pattern.test(arg)),
      );
      if (bad !== undefined) {
        return refuse(
          "invalid",
          `Argument ${JSON.stringify(bad)} is not allowed for check "${name}".`,
        );
      }
      return { ok: true, target: { kind: "check", spec: { name, args } } };
    }
    case "slot": {
      const account = input.slot?.account;
      if (account !== undefined && !accounts.has(account)) {
        return refuse("invalid", `No provider instance "${account}".`);
      }
      return { ok: true, target: { kind: "slot", spec: account === undefined ? {} : { account } } };
    }
    case "signal": {
      if (input.signal === undefined) {
        return refuse("invalid", 'Kind "signal" needs "signal": {name}.');
      }
      return { ok: true, target: { kind: "signal", spec: { name: input.signal.name } } };
    }
  }
}

/** The deadline in epoch ms, or a refusal when the caller asks for more than the maximum. */
export function waitDeadline(
  now: number,
  timeoutMinutes: number | undefined,
  settings: Pick<WaitForSettings, "defaultTimeoutHours" | "maxTimeoutHours">,
): { readonly ok: true; readonly deadlineAt: number } | WaitRefusal {
  const maxMinutes = settings.maxTimeoutHours * 60;
  if (timeoutMinutes !== undefined && timeoutMinutes > maxMinutes) {
    return refuse("invalid", `timeoutMinutes is at most ${maxMinutes}.`);
  }
  const minutes = timeoutMinutes ?? Math.min(settings.defaultTimeoutHours * 60, maxMinutes);
  return { ok: true, deadlineAt: now + minutes * 60_000 };
}

function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value)
      .filter(([, entry]) => entry !== undefined)
      .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${entries.map(([key, entry]) => `${JSON.stringify(key)}:${canonicalJson(entry)}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

/** 16 hex characters: the same open condition from the same thread gives the same wait. */
export function waitKey(threadId: ThreadId, target: WaitTarget): string {
  const text = canonicalJson({ threadId, kind: target.kind, spec: target.spec });
  return Hex.encode(sha256(new TextEncoder().encode(text))).slice(0, 16);
}

export type Judgement =
  | { readonly type: "met"; readonly outcome: WaitOutcome; readonly detail: string }
  | { readonly type: "notYet"; readonly detail?: string }
  | {
      readonly type: "failed";
      readonly message: string;
      readonly permanent: boolean;
      /**
       * At registration, a permanent failure refuses the call with this code. Without it: a unit
       * wait's is `not_supported` (no systemd), any other's `invalid`.
       */
      readonly code?: "invalid";
    };

function firstLine(text: string): string {
  const line = text.split(/\r?\n/u).find((candidate) => candidate.trim() !== "") ?? "";
  return clip(line.trim());
}

/** Ends `text` with a full stop unless it already ends a sentence. */
function sentence(text: string): string {
  return /[.!?…]$/u.test(text) ? text : `${text}.`;
}

function clip(text: string, max = DETAIL_MAX): string {
  const characters = Array.from(text);
  return characters.length <= max ? text : `${characters.slice(0, max - 1).join("")}…`;
}

/** Exit 0 = met, 1 = not yet, anything else (or a kill) = error. */
export function judgeExit(input: {
  readonly exitCode: number | null;
  readonly stdout: string;
  readonly stderr: string;
  readonly timedOut?: boolean;
  readonly outputTruncated?: boolean;
}): Judgement {
  if (input.timedOut === true) {
    return { type: "failed", message: "Timed out.", permanent: false };
  }
  if (input.outputTruncated === true) {
    return { type: "failed", message: "Printed too much output.", permanent: false };
  }
  if (input.exitCode === 0) return { type: "met", outcome: "met", detail: firstLine(input.stdout) };
  if (input.exitCode === 1) return { type: "notYet" };
  const reason = firstLine(input.stderr);
  // 126 and 127 are how a launcher says a program could not start: on Linux a check runs under
  // `timeout`, which starts fine and then exits 127 for a missing program (as the handoff
  // command's wording, fork/handoff/handoffCommand.ts).
  const code =
    input.exitCode === null
      ? "killed"
      : input.exitCode === 126 || input.exitCode === 127
        ? `exit ${input.exitCode}, a program could not start`
        : `exit ${input.exitCode}`;
  return {
    type: "failed",
    message: reason === "" ? `${code}.` : `${code}: ${reason}`,
    permanent: false,
  };
}

/** What one check status means for a wait. No default: a new upstream status fails the build. */
function checkStatusClass(
  status: PullRequestCheckStatus,
): "pending" | "failed" | "needs_action" | "passed" {
  switch (status) {
    case "pending":
      return "pending";
    case "failure":
    case "cancelled":
      return "failed";
    case "action-required":
      return "needs_action";
    case "success":
    case "skipped":
    case "neutral":
      return "passed";
  }
}

/**
 * The newest head seen with every check finished (or with no checks at all, `noChecks`), and when
 * it was first seen so. `checks` is that read's list (`prChecksKey`): the head and the checks can
 * come from reads of different ages and checks name no commit, so a changed list starts again.
 */
export interface PrSeen {
  readonly headSha: string | null;
  readonly finishedAt: number;
  readonly noChecks?: true;
  readonly checks?: string;
}

/** The finished checks of one read, in a stable order: names, results and links (one per run). */
function prChecksKey(checks: ReadonlyArray<PullRequestCheck>): string {
  const each = checks.map((check) => JSON.stringify([check.name, check.status, check.url ?? null]));
  return JSON.stringify(each.sort());
}

export type PrJudgement = Judgement & { readonly seen: PrSeen | null };

function headText(headSha: string | null): string {
  return headSha === null ? "Head unknown." : `Head ${headSha.slice(0, 7)}.`;
}

function names(checks: ReadonlyArray<PullRequestCheck>): string {
  const listed = checks.slice(0, 5).map((check) => check.name);
  return `${listed.join(", ")}${checks.length > 5 ? ", …" : ""}`;
}

/**
 * Met only when one head reads the same finished checks (or none, after `noChecksGraceSeconds`)
 * at two reads at least `prSweepSeconds` apart: a fresh push lists few or no checks until its
 * workflows are queued, and one read can pair a new head with the old head's checks. A missing
 * `headSha` cannot tell heads apart.
 */
export function judgePrChecks(input: {
  readonly detail: { readonly state: PullRequestState; readonly headSha?: string | undefined };
  /** `null`: the host could not read them, which is not the same as no checks. */
  readonly checks: { readonly checks: ReadonlyArray<PullRequestCheck> } | null;
  readonly until: "checks" | "merged";
  readonly seen: PrSeen | null;
  readonly now: number;
  readonly settings: Pick<WaitForSettings, "prSweepSeconds" | "noChecksGraceSeconds">;
  /**
   * Fork (review rules): only the checks of these names count (a named one not listed yet is not
   * met), and only at this head (another head is met as `moved`). From the wait's spec.
   */
  readonly only?: { readonly checks?: ReadonlyArray<string>; readonly head?: string };
}): PrJudgement {
  const { detail, until, seen, now, settings } = input;
  const only = input.only;
  if (detail.state === "merged")
    return { type: "met", outcome: "merged", detail: "Merged.", seen: null };
  if (detail.state === "closed") {
    return { type: "met", outcome: "closed", detail: "Closed without a merge.", seen: null };
  }
  if (until === "merged") return { type: "notYet", detail: "Open.", seen: null };
  if (input.checks === null) {
    return { type: "failed", message: "The checks could not be read.", permanent: false, seen };
  }
  const headSha = detail.headSha ?? null;
  const head = headText(headSha);
  if (only?.head !== undefined) {
    if (headSha === null) return { type: "notYet", detail: head, seen: null };
    if (headSha.toLowerCase() !== only.head) {
      return {
        type: "met",
        outcome: "moved",
        detail: `The head moved from ${only.head.slice(0, 7)} to ${headSha.slice(0, 7)}; this wait was for ${only.head.slice(0, 7)}.`,
        seen: null,
      };
    }
  }
  if (input.checks.checks.some((check) => check.placeholder === true)) {
    return { type: "notYet", detail: `${head} Some checks could not be listed.`, seen: null };
  }
  const named = only?.checks;
  const checks =
    named === undefined
      ? input.checks.checks
      : input.checks.checks.filter((check) => named.includes(check.name));
  if (named !== undefined) {
    const missing = named.filter((name) => !checks.some((check) => check.name === name));
    if (missing.length > 0) {
      return {
        type: "notYet",
        detail: `${head} Not listed yet: ${missing.join(", ")}.`,
        seen: null,
      };
    }
  }
  if (checks.length === 0) {
    if (seen === null || seen.headSha !== headSha || seen.noChecks !== true) {
      return {
        type: "notYet",
        detail: `${head} No checks yet.`,
        seen: { headSha, finishedAt: now, noChecks: true },
      };
    }
    const settleMs =
      Math.max(settings.noChecksGraceSeconds, settings.prSweepSeconds) * MS_PER_SECOND;
    return now - seen.finishedAt >= settleMs
      ? { type: "met", outcome: "no_checks", detail: `${head} No checks.`, seen }
      : { type: "notYet", detail: `${head} No checks yet.`, seen };
  }
  const byClass = { pending: [], failed: [], needs_action: [], passed: [] } as Record<
    ReturnType<typeof checkStatusClass>,
    PullRequestCheck[]
  >;
  for (const check of checks) byClass[checkStatusClass(check.status)].push(check);
  if (byClass.pending.length > 0) {
    return {
      type: "notYet",
      detail: `${head} ${byClass.pending.length} of ${checks.length} checks still running.`,
      seen: null,
    };
  }
  const checksKey = prChecksKey(checks);
  if (
    seen === null ||
    seen.headSha !== headSha ||
    seen.noChecks === true ||
    seen.checks !== checksKey
  ) {
    return {
      type: "notYet",
      detail: `${head} All checks finished once.`,
      seen: { headSha, finishedAt: now, checks: checksKey },
    };
  }
  if (now - seen.finishedAt < settings.prSweepSeconds * MS_PER_SECOND) {
    return { type: "notYet", detail: `${head} All checks finished once.`, seen };
  }
  const total = checks.length;
  if (byClass.failed.length > 0) {
    return {
      type: "met",
      outcome: "failed",
      detail: `${head} ${byClass.failed.length} of ${total} failed: ${names(byClass.failed)}.`,
      seen,
    };
  }
  if (byClass.needs_action.length > 0) {
    return {
      type: "met",
      outcome: "needs_action",
      detail: `${head} ${byClass.needs_action.length} of ${total} need action: ${names(byClass.needs_action)}.`,
      seen,
    };
  }
  return { type: "met", outcome: "passed", detail: `${head} All ${total} checks passed.`, seen };
}

export type WaitEvent =
  /** A judge's answer for a `waiting` wait. */
  | { readonly type: "judged"; readonly judgement: Judgement }
  /** The sweep gave a `waiting` slot wait a free slot. */
  | { readonly type: "slotGranted"; readonly detail: string }
  /** The slot gate let the wait's thread start an agent: its reservation is used up. */
  | { readonly type: "slotUsed" }
  | { readonly type: "cancel" }
  /**
   * Written before the first send to the current receiver. `replaces` names an id the wait has
   * that was never sent (see `DeliveryGroup.replaces`).
   */
  | { readonly type: "sendStarted"; readonly messageId: string; readonly replaces?: string }
  /** The send was accepted or replayed, or the message was found in the thread. */
  | { readonly type: "delivered" }
  /** The command id was refused; the next try needs a new one. */
  | { readonly type: "rejected" }
  /**
   * The receiver is archived or deleted. `parentThreadId` is the parent its lineage names now
   * (subagent parents only; a fork has none), or null when unknown. An open wait goes to the
   * parent at once: a `waiting` one as a wake that says it had not ended, and is judged no more.
   */
  | { readonly type: "threadGone"; readonly parentThreadId: ThreadId | null }
  /**
   * The receiver's latest run was stopped by a person or its parent. `stoppedAt` is when that
   * run last started or ended, if known: a time after `stoppedSince` means it ran and was stopped
   * again since, and the hold starts again from then.
   */
  | {
      readonly type: "threadStopped";
      readonly parentThreadId: ThreadId | null;
      readonly stoppedAt?: number;
    }
  /** The receiver has run since it was stopped. */
  | { readonly type: "threadRunning" };

export interface WaitTransition {
  readonly record: WaitRecord;
  /** A line for the server log; `error` when a wake reached nobody. */
  readonly log?: { readonly level: "warn" | "error"; readonly message: string };
}

export type WaitStateSettings = Pick<
  WaitForSettings,
  "errorGraceSeconds" | "keepEndedHours" | "stoppedHandOverHours"
> & {
  /** `agentSlots.reserveSeconds`. */
  readonly reserveSeconds: number;
};

const ENDED_STATES: ReadonlySet<WaitState> = new Set([
  "delivered",
  "cancelled",
  "thread_gone",
  "thread_stopped",
  "dropped",
]);

/** Open waits count toward `maxPerThread` and are what a repeated call finds again. */
function isOpenWait(state: WaitState): boolean {
  return state === "waiting" || state === "delivering";
}

function isEndedWait(state: WaitState): boolean {
  return ENDED_STATES.has(state);
}

const iso = (ms: number) => DateTime.formatIso(DateTime.makeUnsafe(ms));

type RecordKey = Exclude<keyof WaitRecord, "kind" | "spec">;

/** Every record shape shares these fields, so changing them keeps the kind and its spec. */
function update(
  wait: WaitRecord,
  changes: Partial<Pick<WaitRecord, RecordKey>>,
  remove: ReadonlyArray<RecordKey> = [],
): WaitRecord {
  const next: Record<string, unknown> = { ...wait, ...changes };
  for (const key of remove) delete next[key];
  return next as WaitRecord;
}

function freeze(wait: WaitRecord, outcome: WaitOutcome, detail: string, now: number): WaitRecord {
  const result: WaitResult = { outcome, detail: clipStored(clip(detail)), at: iso(now) };
  return update(wait, { state: "delivering", result }, ["errorSince", "lastError"]);
}

function handOver(
  wait: WaitRecord,
  because: "gone" | "stopped",
  namedParent: ThreadId | null,
  now: number,
): WaitTransition {
  const parent = namedParent ?? wait.parentThreadId ?? null;
  const via = wait.via ?? [];
  const what = because === "gone" ? "is gone (archived or deleted)" : "stayed stopped";
  if (
    parent === null ||
    parent === wait.threadId ||
    via.includes(parent) ||
    via.length >= MAX_HAND_OVERS
  ) {
    return {
      record: update(
        wait,
        { state: because === "gone" ? "thread_gone" : "thread_stopped", endedAt: iso(now) },
        ["stoppedSince"],
      ),
      log: {
        level: "error",
        message: `Wait ${wait.id}: thread ${wait.threadId} ${what} and no parent can take its message.`,
      },
    };
  }
  return {
    // The receiver's own stop starts its own limit, and its own sends start from attempt 0. A
    // wait still `waiting` is sent now without a result ("not ended yet") and judged no more.
    record: update(
      wait,
      {
        state: "delivering",
        threadId: parent,
        via: [...via, wait.threadId],
        handedOverBecause: because,
        attempt: 0,
      },
      ["messageId", "stoppedSince", "parentThreadId", "errorSince", "lastError"],
    ),
    log: {
      level: "warn",
      message: `Wait ${wait.id}: thread ${wait.threadId} ${what}; its message goes to parent ${parent}.`,
    },
  };
}

/**
 * The next record after `event`, or null when nothing changes (and nothing is written). Every
 * change of a stored wait goes through here.
 */
export function nextWaitState(
  wait: WaitRecord,
  event: WaitEvent,
  now: number,
  settings: WaitStateSettings,
): WaitTransition | null {
  const deadline = Date.parse(wait.deadlineAt);
  switch (event.type) {
    case "judged": {
      if (wait.state !== "waiting") return null; // a cancel or another sweep came first
      const { judgement } = event;
      if (judgement.type === "met") {
        return { record: freeze(wait, judgement.outcome, judgement.detail, now) };
      }
      if (judgement.type === "failed") {
        if (judgement.permanent) {
          return { record: freeze(wait, "check_error", judgement.message, now) };
        }
        const errorSince = wait.errorSince === undefined ? now : Date.parse(wait.errorSince);
        if (now - errorSince >= settings.errorGraceSeconds * MS_PER_SECOND) {
          const minutes = Math.round((now - errorSince) / 60_000);
          return {
            record: freeze(
              wait,
              "check_error",
              `No good answer for ${minutes} min. Last: ${sentence(judgement.message)}`,
              now,
            ),
          };
        }
        // The deadline is tested after the judge, so a condition met while the server was down
        // is reported as met, not as a timeout.
        if (now >= deadline) {
          return { record: freeze(wait, "timeout", `Last: ${sentence(judgement.message)}`, now) };
        }
        const lastError = clipStored(judgement.message);
        return wait.errorSince !== undefined && wait.lastError === lastError
          ? null
          : { record: update(wait, { errorSince: iso(errorSince), lastError }) };
      }
      if (now >= deadline) {
        return {
          record: freeze(wait, "timeout", judgement.detail ?? "Not met by the deadline.", now),
        };
      }
      return wait.errorSince === undefined && wait.lastError === undefined
        ? null
        : { record: update(wait, {}, ["errorSince", "lastError"]) };
    }
    case "slotGranted":
      return wait.state === "waiting" && wait.kind === "slot"
        ? { record: freeze(wait, "free", event.detail, now) }
        : null;
    case "slotUsed":
      return wait.state === "delivered" && wait.reservedUntil !== undefined
        ? { record: update(wait, {}, ["reservedUntil"]) }
        : null;
    case "cancel":
      return wait.state === "waiting"
        ? { record: update(wait, { state: "cancelled", endedAt: iso(now) }) }
        : null;
    case "sendStarted":
      return wait.state === "delivering" &&
        (wait.messageId === undefined ||
          (event.replaces !== undefined && wait.messageId === event.replaces))
        ? { record: update(wait, { messageId: event.messageId }) }
        : null;
    case "delivered": {
      if (wait.state !== "delivering") return null;
      // Only a granted slot is held; a slot wait that timed out or was handed over holds none.
      const reservation =
        wait.kind === "slot" &&
        wait.result?.outcome === "free" &&
        wait.handedOverBecause === undefined &&
        settings.reserveSeconds > 0
          ? { reservedUntil: iso(now + settings.reserveSeconds * MS_PER_SECOND) }
          : {};
      return {
        record: update(wait, { state: "delivered", endedAt: iso(now), ...reservation }, [
          "stoppedSince",
        ]),
      };
    }
    case "rejected": {
      if (wait.state !== "delivering") return null;
      if (now >= deadline + settings.keepEndedHours * MS_PER_HOUR) {
        return {
          record: update(wait, { state: "dropped", endedAt: iso(now) }),
          log: {
            level: "error",
            message: `Wait ${wait.id}: thread ${wait.threadId} refused its message until long after the deadline.`,
          },
        };
      }
      return { record: update(wait, { attempt: wait.attempt + 1 }) };
    }
    case "threadGone":
      return isOpenWait(wait.state) ? handOver(wait, "gone", event.parentThreadId, now) : null;
    case "threadStopped": {
      if (wait.state !== "delivering") return null;
      if (wait.stoppedSince === undefined) {
        return { record: update(wait, { stoppedSince: iso(now) }) };
      }
      const since = Date.parse(wait.stoppedSince);
      const latest = event.stoppedAt === undefined ? null : Math.min(event.stoppedAt, now);
      // Stopped again after it ran: the hold counts from the latest stop.
      if (latest !== null && latest > since) {
        return { record: update(wait, { stoppedSince: iso(latest) }) };
      }
      return now - since >= settings.stoppedHandOverHours * MS_PER_HOUR
        ? handOver(wait, "stopped", event.parentThreadId, now)
        : null;
    }
    case "threadRunning":
      return wait.stoppedSince !== undefined && isOpenWait(wait.state)
        ? { record: update(wait, {}, ["stoppedSince"]) }
        : null;
  }
}

const isErrorWake = (transition: WaitTransition) =>
  transition.record.state === "delivering" && transition.record.result?.outcome === "check_error";

/**
 * Outage rules for one pass: at most `maxThreads` threads are woken with `check_error`, those
 * failing longest first (threads woken anyway do not count); the rest stay `waiting` with their
 * error noted. A woken thread also gets its waits that have failed for half the grace or more.
 */
export function limitErrorWakes(input: {
  /** Every stored wait, before `changes`. */
  readonly waits: ReadonlyArray<WaitRecord>;
  /** The pass's changes by wait id, from `nextWaitState`. */
  readonly changes: ReadonlyMap<string, WaitTransition>;
  /** The judgement behind each change, so a held wait keeps its error. */
  readonly judgements: ReadonlyMap<string, Judgement>;
  readonly now: number;
  readonly settings: WaitStateSettings;
  readonly maxThreads: number;
}): {
  readonly changes: ReadonlyMap<string, WaitTransition>;
  readonly heldThreads: number;
  readonly joined: number;
} {
  const { waits, judgements, now, settings } = input;
  const changes = new Map(input.changes);
  const byId = new Map(waits.map((wait) => [wait.id, wait]));
  const woken = new Set<ThreadId>();
  for (const wait of waits) {
    if (wait.state === "delivering" && wait.messageId === undefined) woken.add(wait.threadId);
  }
  for (const transition of changes.values()) {
    if (transition.record.state === "delivering" && !isErrorWake(transition)) {
      woken.add(transition.record.threadId);
    }
  }
  /** Threads with a `check_error` wake, and since when their oldest one has failed. */
  const failingSince = new Map<ThreadId, number>();
  for (const [id, transition] of changes) {
    if (!isErrorWake(transition)) continue;
    const errorSince = byId.get(id)?.errorSince;
    const since = errorSince === undefined ? now : Date.parse(errorSince);
    const threadId = transition.record.threadId;
    failingSince.set(threadId, Math.min(since, failingSince.get(threadId) ?? since));
  }
  const capped = [...failingSince]
    .filter(([threadId]) => !woken.has(threadId))
    .sort(([a, aSince], [b, bSince]) => aSince - bSince || (a < b ? -1 : a > b ? 1 : 0));
  const held = new Set(capped.slice(Math.max(0, input.maxThreads)).map(([threadId]) => threadId));
  for (const threadId of failingSince.keys()) if (!held.has(threadId)) woken.add(threadId);

  for (const [id, transition] of changes) {
    if (!isErrorWake(transition) || !held.has(transition.record.threadId)) continue;
    const wait = byId.get(id)!;
    const judgement = judgements.get(id);
    const lastError = clipStored(
      judgement?.type === "failed" ? judgement.message : (wait.lastError ?? "No good answer."),
    );
    const errorSince = wait.errorSince ?? iso(now);
    if (wait.errorSince === errorSince && wait.lastError === lastError) changes.delete(id);
    else changes.set(id, { record: update(wait, { errorSince, lastError }) });
  }

  let joined = 0;
  const joinAfterMs = (settings.errorGraceSeconds * MS_PER_SECOND) / 2;
  for (const wait of waits) {
    if (!woken.has(wait.threadId)) continue;
    const current = changes.get(wait.id)?.record ?? wait;
    if (current.state !== "waiting" || current.errorSince === undefined) continue;
    if (now - Date.parse(current.errorSince) < joinAfterMs) continue;
    const transition = nextWaitState(
      current,
      {
        type: "judged",
        judgement: {
          type: "failed",
          message: current.lastError ?? "No good answer.",
          permanent: false,
        },
      },
      now,
      { ...settings, errorGraceSeconds: 0 },
    );
    if (transition === null) continue;
    changes.set(wait.id, transition);
    joined += 1;
  }
  return { changes, heldThreads: held.size, joined };
}

/**
 * A stored held slot ends at most `reserveSeconds` after its delivery (`endedAt`) and after `nowMs`,
 * the time the store is read: a clock that was ahead or a hand-edited or damaged file never holds
 * a slot longer, and the record can be pruned after it. Ended or unreadable: no hold at all.
 */
export function boundHeldSlot(wait: WaitRecord, nowMs: number, reserveSeconds: number): WaitRecord {
  if (wait.reservedUntil === undefined) return wait;
  const endedMs = wait.endedAt === undefined ? Number.NaN : Date.parse(wait.endedAt);
  const limitMs =
    Math.min(nowMs, Number.isFinite(endedMs) ? endedMs : nowMs) + reserveSeconds * MS_PER_SECOND;
  const untilMs = Date.parse(wait.reservedUntil);
  if (untilMs <= limitMs) return wait;
  return limitMs > nowMs
    ? update(wait, { reservedUntil: iso(limitMs) })
    : update(wait, {}, ["reservedUntil"]);
}

/** Ended waits leave the file after `keepEndedHours`, a slot wait not before its reservation. */
export function shouldPruneWait(
  wait: WaitRecord,
  now: number,
  settings: Pick<WaitForSettings, "keepEndedHours">,
): boolean {
  if (!isEndedWait(wait.state) || wait.endedAt === undefined) return false;
  if (wait.reservedUntil !== undefined && Date.parse(wait.reservedUntil) > now) return false;
  return now - Date.parse(wait.endedAt) >= settings.keepEndedHours * MS_PER_HOUR;
}

/** The server holds at most this many open waits in all, whatever `maxPerThread` allows. */
export const MAX_OPEN_WAITS = 1000;
/** Ended waits kept in all; per thread at most `ENDED_PER_THREAD_FACTOR × maxPerThread`. */
export const MAX_ENDED_WAITS = 1000;
export const ENDED_PER_THREAD_FACTOR = 2;

/**
 * Drops the oldest ended waits beyond `perThread` per thread and `total` in all, so a loop of
 * register and cancel cannot grow the store. A slot wait whose reservation has not ended is kept
 * (and still counts). Open waits are never dropped. The order of the rest is kept.
 */
export function capEndedWaits(
  waits: ReadonlyArray<WaitRecord>,
  limits: { readonly perThread: number; readonly total: number },
  now: number,
): ReadonlyArray<WaitRecord> {
  // Not `toSorted`: Hermes lacks it.
  const ended = waits
    .filter((wait) => isEndedWait(wait.state))
    .sort((a, b) => endedAtMs(b) - endedAtMs(a));
  if (ended.length <= Math.min(limits.perThread, limits.total)) return waits;
  const drop = new Set<WaitRecord>();
  const perThread = new Map<string, number>();
  let kept = 0;
  for (const wait of ended) {
    const count = perThread.get(wait.threadId) ?? 0;
    const reserved = wait.reservedUntil !== undefined && Date.parse(wait.reservedUntil) > now;
    if (!reserved && (count >= limits.perThread || kept >= limits.total)) {
      drop.add(wait);
      continue;
    }
    perThread.set(wait.threadId, count + 1);
    kept += 1;
  }
  return drop.size === 0 ? waits : waits.filter((wait) => !drop.has(wait));
}

/** Newest first; a record without a parseable `endedAt` counts as oldest. */
function endedAtMs(wait: WaitRecord): number {
  const ms = wait.endedAt === undefined ? Number.NaN : Date.parse(wait.endedAt);
  return Number.isNaN(ms) ? Number.NEGATIVE_INFINITY : ms;
}

/** The pause before the next try after `attempt` refused sends. */
export function deliveryRetryDelayMs(attempt: number): number {
  return Math.min(5_000 * 2 ** Math.min(attempt, 10), 300_000);
}

export interface DeliveryGroup {
  readonly threadId: ThreadId;
  readonly messageId: string;
  /** Not yet written on the waits: the caller writes it (`sendStarted`) before it sends. */
  readonly fresh: boolean;
  /**
   * A fresh group of waits that carry this message id already, but did not fit in its message
   * (more than `MAX_JOINED` on one id, which only a store written by hand can hold). That message
   * was never sent, since it cannot be built, so `sendStarted` may replace the id.
   */
  readonly replaces?: string;
  readonly waits: ReadonlyArray<WaitRecord>;
}

/**
 * Groups `delivering` waits into messages: one per receiver, at most `MAX_JOINED` waits each. A
 * wait that was already sent keeps its message id, so a retry is the same message.
 */
export function deliveryGroups(waits: ReadonlyArray<WaitRecord>): ReadonlyArray<DeliveryGroup> {
  const delivering = waits
    .filter((wait) => wait.state === "delivering")
    .sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  const groups: DeliveryGroup[] = [];
  // By receiver and message id: a message goes to one thread only.
  const started = new Map<string, WaitRecord[]>();
  const fresh = new Map<ThreadId, WaitRecord[]>();
  for (const wait of delivering) {
    if (wait.messageId !== undefined) {
      const key = JSON.stringify([wait.threadId, wait.messageId]);
      started.set(key, [...(started.get(key) ?? []), wait]);
    } else {
      fresh.set(wait.threadId, [...(fresh.get(wait.threadId) ?? []), wait]);
    }
  }
  for (const members of started.values()) {
    const { threadId, messageId } = members[0]!;
    groups.push({
      threadId,
      messageId: messageId!,
      fresh: false,
      waits: members.slice(0, MAX_JOINED),
    });
    // More than fit in one message: the rest get messages of their own, with ids of their own.
    for (let index = MAX_JOINED; index < members.length; index += MAX_JOINED) {
      groups.push({
        threadId,
        messageId: `${messageId}:split:${index / MAX_JOINED}`,
        fresh: true,
        replaces: messageId!,
        waits: members.slice(index, index + MAX_JOINED),
      });
    }
  }
  for (const [threadId, members] of fresh) {
    for (let index = 0; index < members.length; index += MAX_JOINED) {
      const chunk = members.slice(index, index + MAX_JOINED);
      const first = chunk[0]!;
      // The hop count keeps a parent's message id apart from the one its child had.
      const hop = (first.via ?? []).length;
      const base =
        chunk.length === 1 ? `wait:${first.id}` : `wait:${first.id}:joined:${chunk.length}`;
      groups.push({
        threadId,
        messageId: hop === 0 ? base : `${base}:via:${hop}`,
        fresh: true,
        waits: chunk,
      });
    }
  }
  return groups;
}

/** A refused command id stays refused, so each attempt has its own. */
export function deliveryCommandId(group: DeliveryGroup): string {
  return `${group.messageId}:${Math.max(...group.waits.map((wait) => wait.attempt))}`;
}

/** The kind and target as people read them, such as `pr 123 checks`. */
export function waitTargetText(target: WaitTarget): string {
  switch (target.kind) {
    case "pr": {
      const { checks, head } = target.spec;
      const narrowed = `${checks === undefined ? "" : ` (${checks.join(", ")})`}${head === undefined ? "" : ` at ${head.slice(0, 7)}`}`;
      return `pr ${target.spec.repository === undefined ? "" : `${target.spec.repository}#`}${target.spec.number} ${target.spec.until}${narrowed}`;
    }
    case "file":
      return `file ${target.spec.path}`;
    case "unit":
      return `unit ${target.spec.name}${target.spec.scope === "user" ? " (user)" : ""}`;
    case "check":
      return ["check", target.spec.name, ...target.spec.args].join(" ");
    case "slot":
      return target.spec.account === undefined ? "slot" : `slot ${target.spec.account}`;
    case "signal":
      return `signal ${target.spec.name}`;
  }
}

/** The most of a wait's target, and of its note, that one message line shows. */
const TARGET_TEXT_MAX = 300;
const NOTE_TEXT_MAX = 200;
/** Line breaks, other control characters and invisible format characters (such as bidi marks). */
const NOT_ONE_LINE = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu;

/**
 * `text` as one line of at most `max` characters: every line break, control and format character
 * becomes a space. Text a thread or a store controls goes through here before it is put into a
 * message, so it can never start a line of its own (such as a forged `[wait …]` line).
 */
export function messageText(text: string, max: number): string {
  return clip(text.replace(NOT_ONE_LINE, " "), max);
}

function wakeLine(wait: WaitRecord): string {
  const via = (wait.via ?? []).map((threadId) => messageText(threadId, 200));
  const last = via.at(-1);
  const registeredBy = via.length > 1 ? ` (registered by ${via[0]})` : "";
  const handedOver =
    last === undefined
      ? ""
      : wait.handedOverBecause === "stopped"
        ? `Thread ${last}, which you started, was stopped and has not run again, so its wake comes to you (it was not told)${registeredBy}: `
        : `Thread ${last}, which you started, is gone (archived or deleted), so its wait comes to you${registeredBy}: `;
  const result =
    wait.result === undefined
      ? "not ended yet. This wait ends here; check it yourself if you still need it."
      : `${wait.result.outcome}.${wait.result.detail === "" ? "" : ` ${messageText(wait.result.detail, DETAIL_MAX)}`}`;
  return `[wait ${wait.id}] ${handedOver}${messageText(waitTargetText(wait), TARGET_TEXT_MAX)}: ${result}${actionText(wait)}`;
}

/**
 * Fork (review rules): what a wait's `action` does with this result, on the same line. The text is
 * fixed: the server starts the lenses after this message is in the thread, and a second message
 * says why when it could not. Red, it starts them only when every red is a known flake, and a second
 * message names them.
 */
function actionText(wait: WaitRecord): string {
  if (wait.action !== "lens_start" || wait.result === undefined) return "";
  const outcome = wait.result.outcome;
  if (outcome === "passed") {
    return " The server starts the review lenses for this head now (lens_start); do not start them yourself. Their results wake this thread; if they cannot start, a second message says why.";
  }
  return outcome === "failed"
    ? " No review lens starts for this head, unless every red is a known flake: then a second message says the server started them. Else fix and push, then call lens_start {afterCi: true} for the new head."
    : " No review lens starts for this head. Fix and push, then call lens_start {afterCi: true} for the new head.";
}

/**
 * The note as one line, marked as the words of the thread that registered the wait when the
 * message goes to another thread (a parent after a hand-over).
 */
function noteText(wait: WaitRecord): string | null {
  if (wait.note === undefined) return null;
  const note = messageText(wait.note, NOTE_TEXT_MAX);
  const registeredBy = wait.via?.[0];
  return registeredBy === undefined
    ? `Note: ${note}`
    : `Note from thread ${messageText(registeredBy, 200)}: ${note}`;
}

/**
 * One wait's message: `[wait <id>] <target>: <outcome>. <detail>`, and its note on a new line.
 * Every field is one line (`messageText`), so only the first line starts with a marker.
 */
export function wakeMessage(wait: WaitRecord): string {
  const line = wakeLine(wait);
  const note = noteText(wait);
  return note === null ? line : `${line}\n${note}`;
}

/** Several waits for one receiver, one line each; every line starts with its own marker. */
export function joinedWakeMessage(waits: ReadonlyArray<WaitRecord>): string {
  if (waits.length === 0 || waits.length > MAX_JOINED) {
    throw new RangeError(`A joined message holds 1 to ${MAX_JOINED} waits, not ${waits.length}.`);
  }
  if (waits.length === 1) return wakeMessage(waits[0]!);
  return waits
    .map((wait) => {
      const line = wakeLine(wait);
      const note = noteText(wait);
      return note === null ? line : `${line} ${note}`;
    })
    .join("\n");
}

/** Signals in the store in all, kept ones included; the oldest taken or joined go first. */
export const MAX_SIGNALS = 1000;

/** What one `signal_send` does to the store; see `WaitSignal`. */
export type SignalPlan =
  /** The same sender run sent it before: nothing changes. */
  | { readonly type: "duplicate"; readonly signal: WaitSignal }
  /** It meets this open wait; `signal` is stored as taken by it. */
  | { readonly type: "meets"; readonly wait: WaitRecord; readonly signal: WaitSignal }
  /** No open wait: kept for the next one, or joined to the one already kept. */
  | { readonly type: "keeps" | "joins"; readonly signal: WaitSignal };

export function planSignal(input: {
  readonly waits: ReadonlyArray<WaitRecord>;
  readonly signals: ReadonlyArray<WaitSignal>;
  readonly to: ThreadId;
  readonly name: string;
  readonly from: ThreadId;
  /** The sender's run; without one the send is never taken for a duplicate. */
  readonly run: string | null;
  readonly now: number;
}): SignalPlan {
  const { to, name, from, run } = input;
  const same = (signal: WaitSignal) => signal.to === to && signal.name === name;
  const earlier =
    run === null
      ? undefined
      : input.signals.find((signal) => same(signal) && signal.from === from && signal.run === run);
  if (earlier !== undefined) return { type: "duplicate", signal: earlier };
  const sentAt = iso(input.now);
  const base = { to, name, from, run: run ?? `none:${sentAt}`, sentAt };
  const wait = input.waits.find(
    (candidate) =>
      candidate.kind === "signal" &&
      candidate.state === "waiting" &&
      candidate.threadId === to &&
      candidate.spec.name === name,
  );
  if (wait !== undefined) {
    return {
      type: "meets",
      wait,
      signal: { ...base, state: "taken", waitId: wait.id, endedAt: sentAt },
    };
  }
  return input.signals.some((signal) => same(signal) && signal.state === "kept")
    ? { type: "joins", signal: { ...base, state: "joined", endedAt: sentAt } }
    : { type: "keeps", signal: { ...base, state: "kept" } };
}

/** The signal a new `signal` wait of `to` takes at once, if one is kept. */
export function keptSignal(
  signals: ReadonlyArray<WaitSignal>,
  to: ThreadId,
  name: string,
): WaitSignal | undefined {
  return signals.find((signal) => signal.to === to && signal.name === name && signal.state === "kept");
}

/** A signal's wake detail: who sent it and when. */
export function signalDetail(signal: WaitSignal): string {
  return `Signal "${signal.name}" from thread ${messageText(signal.from, 200)} at ${signal.sentAt}.`;
}

/**
 * Taken and joined signals leave after `keepEndedHours` (they only answer a repeated send), and
 * beyond `MAX_SIGNALS` the oldest of them first. A kept signal stays until a wait takes it.
 */
export function pruneSignals(
  signals: ReadonlyArray<WaitSignal>,
  now: number,
  settings: Pick<WaitForSettings, "keepEndedHours">,
): ReadonlyArray<WaitSignal> {
  const endedMs = (signal: WaitSignal) =>
    signal.endedAt === undefined ? Number.NEGATIVE_INFINITY : Date.parse(signal.endedAt);
  const fresh = signals.filter(
    (signal) =>
      signal.state === "kept" || now - endedMs(signal) < settings.keepEndedHours * MS_PER_HOUR,
  );
  const over = fresh.length - MAX_SIGNALS;
  if (over <= 0) return fresh.length === signals.length ? signals : fresh;
  // Not `toSorted`: Hermes lacks it.
  const oldest = new Set(
    fresh
      .filter((signal) => signal.state !== "kept")
      .sort((a, b) => endedMs(a) - endedMs(b))
      .slice(0, over),
  );
  return fresh.filter((signal) => !oldest.has(signal));
}
