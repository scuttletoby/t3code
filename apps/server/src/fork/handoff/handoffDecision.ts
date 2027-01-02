/**
 * Fork: whether a thread hands off to a fresh session now, later or never. Pure: the caller (the
 * handoff service, a later PR) reads the facts; the same facts always give the same answer, so a
 * second call for the same run is harmless. Nothing here sends or changes anything.
 */
import {
  HANDOFF_MIN_TOKENS,
  HANDOFF_REFUSE_MARGIN_TOKENS,
  type HandoffMode,
  type HandoffSource,
} from "@t3tools/contracts";

/**
 * The agent writes its handoff in the warm cache, so it starts earlier than a command. `none` keeps
 * the lead it had before the sources existed (the old default, `agent`).
 */
export const HANDOFF_IDLE_LEAD_MS: Readonly<Record<HandoffSource, number>> = {
  none: 4 * 60_000,
  agent: 4 * 60_000,
  command: 2 * 60_000,
};

/**
 * How far a fresh session must grow past its own start (about 54K) before a size or idle handoff
 * is due again: under this, a handoff's note turn and fresh cache write are not won back.
 */
const HANDOFF_MIN_GROWTH_TOKENS = 30_000;

/**
 * The size at which a threshold (`sizeTokens` or `idleTokens`) is due: a fresh session is due only
 * once it grew `HANDOFF_MIN_GROWTH_TOKENS` past its own start (`startTokens`).
 */
export function handoffDueAt(threshold: number, startTokens: number | undefined): number {
  return startTokens !== undefined && Number.isFinite(startTokens)
    ? Math.max(threshold, startTokens + HANDOFF_MIN_GROWTH_TOKENS)
    : threshold;
}

/** `turn-end`: a run finished. `idle-timer`: the timer set at a turn end fired. `asked`: a person. */
export type HandoffTrigger = "turn-end" | "idle-timer" | "asked";

/** What keeps a thread from being quiet; `detail` names it for the "handoff waiting on" chip. */
export type HandoffBlocker =
  | { readonly kind: "run-active" }
  | { readonly kind: "request-pending" }
  | { readonly kind: "child-result-waiting" }
  | { readonly kind: "fork-or-merge" }
  | { readonly kind: "background-work"; readonly detail: string }
  | { readonly kind: "goal-active" }
  | { readonly kind: "slot-waiting"; readonly detail: string };

export interface HandoffFacts {
  readonly trigger: HandoffTrigger;
  /** The run the trigger is about: the one that ended, or the one the idle timer was set for. */
  readonly runId: string;
  readonly threadId: string;
  /** The thread's resolved mode (`resolveHandoffSettings`). */
  readonly mode: HandoffMode;
  readonly source: HandoffSource;
  readonly sizeTokens: number;
  /** 0: never at the idle trigger. */
  readonly idleTokens: number;
  /** False for an archived, deleted or unreadable thread. */
  readonly threadAvailable: boolean;
  /** The thread's newest run; absent when it has none. */
  readonly lastRun?:
    | {
        readonly id: string;
        /** `handoff`: a handoff's fresh run. `handoff-write`: the agent writing its handoff. */
        readonly kind: "turn" | "handoff" | "handoff-write" | "compact";
        readonly state: "completed" | "failed" | "interrupted";
      }
    | undefined;
  /** The last provider turn's `usedTokens`; absent when the provider reports none. */
  readonly usedTokens?: number | undefined;
  /** Claude's auto-compact point (the provider turn's `autoCompactThreshold`); absent when unknown. */
  readonly compactAtTokens?: number | undefined;
  /** The settings' `refuseMarginTokens` (absent: the default); with `compactAtTokens` it sets {@link handoffHardLine}. */
  readonly refuseMarginTokens?: number | undefined;
  /**
   * The current session's size at its start (its handoff run's first reading); absent for a
   * thread never handed off. A size or idle handoff waits until the session grew
   * `HANDOFF_MIN_GROWTH_TOKENS` past it.
   */
  readonly startTokens?: number | undefined;
  /** When the prompt cache expires (ms); absent when unknown. */
  readonly cacheExpiresAtMs?: number | undefined;
  readonly nowMs: number;
  /** Empty when the thread is quiet. Running T3 children never block, so they are not listed. */
  readonly blockers: ReadonlyArray<HandoffBlocker>;
  /**
   * Until when a due size handoff waits for the session's background work (`backgroundWaits`);
   * absent: for as long as it runs.
   */
  readonly backgroundUntilMs?: number | undefined;
  /**
   * The thread's account is spent and the account order has another with room for the new session
   * (`handoffAccountPlan`'s `due`): a turn end hands off now, below the size backstop too.
   */
  readonly accountDue?: boolean | undefined;
  /**
   * The last run failed at its account's usage limit (its root error's class `usage_limit`). With
   * `accountDue` (the order has another account with room), its turn end hands off (`limit`).
   */
  readonly lastRunLimitHit?: boolean | undefined;
}

export type HandoffSkipReason =
  | "mode-not-handoff"
  | "thread-unavailable"
  | "no-runs"
  | "newer-run"
  | "last-run-handoff"
  | "last-run-compact"
  | "last-run-not-completed"
  | "no-size"
  | "too-small"
  | "idle-off"
  | "cache-expiry-unknown"
  | "cache-expired"
  | "busy";

/**
 * `account`: the thread's account is spent and the order moves the new session (`accountDue`).
 * `limit`: the last run already failed at the usage limit, and the order moves the new session.
 */
export type HandoffReason = "size" | "idle" | "asked" | "account" | "limit";

export type HandoffDecision =
  /** Nothing now; the next turn end decides again. */
  | { readonly kind: "skip"; readonly reason: HandoffSkipReason }
  /**
   * A handoff is due but the thread is not quiet: show what it waits on, try at the next turn end.
   * `untilMs`: only background work holds it, and from then on it goes out anyway.
   */
  | {
      readonly kind: "wait";
      readonly blockers: ReadonlyArray<HandoffBlocker>;
      readonly untilMs?: number;
    }
  /** Set the thread's one idle timer (it replaces an older one), then decide again. */
  | { readonly kind: "sleep"; readonly untilMs: number }
  /** Hand off now. Ids are per run, so every trigger for one run shares them: only one runs. */
  | {
      readonly kind: "handoff";
      readonly reason: HandoffReason;
      readonly commandId: string;
      readonly messageId: string;
      /** Blockers a size handoff goes past ({@link sizeHandoffHolds}); the handover names them. */
      readonly passed?: ReadonlyArray<HandoffBlocker>;
    };

const skip = (reason: HandoffSkipReason): HandoffDecision => ({ kind: "skip", reason });

export function handoffDecision(facts: HandoffFacts): HandoffDecision {
  if (facts.mode !== "handoff") return skip("mode-not-handoff");
  if (!facts.threadAvailable) return skip("thread-unavailable");
  const run = facts.lastRun;
  if (run === undefined) return skip("no-runs");
  // A newer run replaces this trigger: its own turn end decides.
  if (run.id !== facts.runId) return skip("newer-run");
  if (run.kind === "handoff-write") return skip("last-run-handoff");
  // A reading that is not a number (NaN, Infinity) counts as missing: comparisons with it lie.
  const finite = (value: number | undefined) =>
    value !== undefined && Number.isFinite(value) ? value : undefined;
  const size = finite(facts.usedTokens);
  const start = finite(facts.startTokens);
  // A handoff run may do real work (its open items): once it grew past its own start by the
  // minimum growth, decisions apply again; before that (or with no start size) it never re-hands off.
  if (
    run.kind === "handoff" &&
    (size === undefined || start === undefined || size < start + HANDOFF_MIN_GROWTH_TOKENS)
  ) {
    return skip("last-run-handoff");
  }
  // Its size may still be the one before the compaction.
  if (run.kind === "compact") return skip("last-run-compact");
  const asked = facts.trigger === "asked";
  // A run that failed at the usage limit, with an account in the order that has room: its turn end
  // moves the thread there. Any other failed run, or an interrupted one, is never handed off unasked.
  const limitMove =
    facts.trigger === "turn-end" &&
    run.state === "failed" &&
    facts.lastRunLimitHit === true &&
    facts.accountDue === true;
  if (!asked && run.state !== "completed" && !limitMove) return skip("last-run-not-completed");
  const cacheExpiresAtMs = finite(facts.cacheExpiresAtMs);
  if (size === undefined && !asked) return skip("no-size");
  if (size !== undefined && size < HANDOFF_MIN_TOKENS) return skip("too-small");
  // A threshold at or under a fresh session's start would hand off again at once: it is due only
  // once the session grew a real amount past its own start.
  const dueAt = (threshold: number) => handoffDueAt(threshold, facts.startTokens);

  const handoff = (reason: HandoffReason, holding = facts.blockers): HandoffDecision => {
    if (holding.length > 0) return { kind: "wait", blockers: holding };
    const passed = facts.blockers.filter((blocker) => !holding.includes(blocker));
    return {
      kind: "handoff",
      reason,
      commandId: `server:handoff:${facts.threadId}:${run.id}`,
      messageId: `handoff:${facts.threadId}:${run.id}`,
      ...(passed.length > 0 ? { passed } : {}),
    };
  };
  if (asked) return handoff("asked");
  if (limitMove) return handoff("limit");
  if (facts.trigger === "turn-end" && size !== undefined && size >= dueAt(facts.sizeTokens)) {
    const hold = {
      usedTokens: size,
      hardLine: handoffHardLine(facts.compactAtTokens, facts.refuseMarginTokens),
      nowMs: facts.nowMs,
      backgroundUntilMs: facts.backgroundUntilMs,
    };
    const holding = facts.blockers.filter((blocker) => sizeHandoffHolds(blocker, hold));
    const decision = handoff("size", holding);
    return decision.kind === "wait" &&
      facts.backgroundUntilMs !== undefined &&
      holding.every((blocker) => blocker.kind === "background-work")
      ? { ...decision, untilMs: facts.backgroundUntilMs }
      : decision;
  }
  // Before the account runs out: the next turn would spend the reserve the order keeps.
  if (facts.trigger === "turn-end" && facts.accountDue === true) return handoff("account");

  // The idle trigger: only while the cache is warm, and only at a quiet thread.
  if (facts.idleTokens === 0) return skip("idle-off");
  if ((size ?? 0) < dueAt(facts.idleTokens)) return skip("too-small");
  if (cacheExpiresAtMs === undefined) return skip("cache-expiry-unknown");
  if (facts.nowMs >= cacheExpiresAtMs) return skip("cache-expired");
  const windowStartMs = cacheExpiresAtMs - HANDOFF_IDLE_LEAD_MS[facts.source];
  // The timer reads the thread again then; a busy thread now may be quiet by then.
  if (facts.nowMs < windowStartMs) return { kind: "sleep", untilMs: windowStartMs };
  // Inside the window a busy thread is not waited for: its next turn end starts over.
  return facts.blockers.length > 0 ? skip("busy") : handoff("idle");
}

/**
 * The turn end's decision if the turn under way ended now: the clean pause holds a call only when
 * this hands off. The caller reads the facts as at that run's end (`recordsAtRunEnd`): only its
 * own activity is gone, so a queued follow-up is still the newer run and still a blocker.
 */
export function handoffAtTurnEnd(facts: Omit<HandoffFacts, "trigger">): HandoffDecision {
  return handoffDecision({ ...facts, trigger: "turn-end" });
}

/**
 * Claude's auto-compact point less the margin: past it a turn's tool calls are refused, but for the
 * agent writing its own state. Absent when Claude reports no compact point or the margin is 0 (never
 * refuse). A margin not set is the default one.
 */
export function handoffHardLine(
  compactAtTokens: number | undefined,
  refuseMarginTokens: number = HANDOFF_REFUSE_MARGIN_TOKENS,
): number | undefined {
  if (compactAtTokens === undefined || !Number.isFinite(compactAtTokens)) return undefined;
  if (!(refuseMarginTokens > 0)) return undefined;
  return compactAtTokens - refuseMarginTokens;
}

/**
 * How far under the compact point an ordinary thread (`handoffWhen`: `full`) hands off at a turn
 * end. Measured over 8 days: a turn grows a long thread by 5K (half of them) to 27K (nine in ten),
 * so the next turn would often compact; further out most threads end before they ever fill up.
 */
const HANDOFF_FULL_MARGIN_TOKENS = 20_000;

/**
 * The size at which an ordinary thread hands off: just before its provider compacts it. Absent when
 * the compact point is unknown, or so low that a fresh session would not fit under it: the
 * provider's own compaction is then the way on.
 */
export function handoffFullLine(compactAtTokens: number | undefined): number | undefined {
  if (compactAtTokens === undefined || !Number.isFinite(compactAtTokens)) return undefined;
  const line = compactAtTokens - HANDOFF_FULL_MARGIN_TOKENS;
  return line >= HANDOFF_MIN_TOKENS ? line : undefined;
}

/** What decides whether background work holds a size handoff. */
export interface SizeHandoffHold {
  readonly usedTokens: number;
  readonly hardLine: number | undefined;
  readonly nowMs: number;
  /** {@link HandoffFacts.backgroundUntilMs} */
  readonly backgroundUntilMs: number | undefined;
}

/**
 * Whether `blocker` still holds a due size handoff (issue 877). A landing child result never does
 * (it arrives in the same thread). The session's own background work ends with the session, so it
 * holds, but only until `backgroundUntilMs`, from the size backstop on: an orchestrator always has
 * some, and a wait without end up to the hard line left Claude's compaction to act first.
 */
export function sizeHandoffHolds(blocker: HandoffBlocker, hold: SizeHandoffHold): boolean {
  if (blocker.kind === "child-result-waiting") return false;
  if (blocker.kind !== "background-work") return true;
  return hold.backgroundUntilMs === undefined || hold.nowMs < hold.backgroundUntilMs;
}

/**
 * Claude tools whose call leaves work running in the session after it returns: an agent (in the
 * background unless `run_in_background: false`; a remote one always), a monitor, a workflow, and a
 * shell command sent to the background. `SendMessage` stays: a running agent may wait for a reply.
 */
const BACKGROUND_TOOLS = new Set(["Agent", "Task", "Monitor", "Workflow"]);
const BACKGROUND_FLAG_TOOLS = new Set(["Bash", "PowerShell"]);

/** Whether a Claude tool call starts or wakes background work of the session (`BACKGROUND_TOOLS`). */
export function startsSessionBackgroundWork(name: string, input: unknown): boolean {
  const fields =
    typeof input === "object" && input !== null
      ? (input as { readonly run_in_background?: unknown; readonly isolation?: unknown })
      : {};
  const flag = fields.run_in_background;
  if (name === "Agent" || name === "Task") return flag !== false || fields.isolation === "remote";
  if (BACKGROUND_TOOLS.has(name)) return true;
  return BACKGROUND_FLAG_TOOLS.has(name) && flag === true;
}

/** What a tool call gets in a turn whose end hands off for size (`handoffSizeGuard`). */
export type HandoffSizeGuard =
  | { readonly kind: "note"; readonly text: string }
  | { readonly kind: "refuse"; readonly text: string };

/** Past the hard line these still run: the agent writing its own state, never a command. */
const WRAP_UP_TOOLS = new Set(["Write", "Edit", "MultiEdit", "NotebookEdit", "TodoWrite"]);
/** A `Read` at most this big also runs past the hard line (Edit needs the file read first). */
export const HANDOFF_WRAP_UP_READ_BYTES = 16 * 1024;

const kilo = (tokens: number) => `${Math.round(tokens / 1000)}K`;

/**
 * One tool call in a turn whose end hands off for size (`handoffAtTurnEnd`): a wrap-up note; past
 * the hard line a refusal unless it writes the agent's own state; and a refusal of new background
 * work at any size, as the handoff waits for it. Pure: the hook running twice answers the same.
 */
export function handoffSizeGuard(input: {
  readonly usedTokens: number;
  readonly hardLine: number | undefined;
  readonly tool: {
    readonly name: string;
    readonly readBytes?: number | undefined;
    /** It starts or wakes the session's background work (`startsSessionBackgroundWork`). */
    readonly startsBackground?: boolean | undefined;
  };
}): HandoffSizeGuard {
  const { usedTokens, hardLine, tool } = input;
  const size = kilo(usedTokens);
  if (tool.startsBackground === true) {
    return {
      kind: "refuse",
      text: `Refused: context ${size} is past the handoff size, and the handoff waits for this session's background work, so none is started now. Start new work as a T3 child (delegate_task or t3_thread_launch): it keeps running across the handoff. Then end the turn; the handoff runs once your background work is done.`,
    };
  }
  if (hardLine === undefined || usedTokens < hardLine) {
    return {
      kind: "note",
      text:
        `Context ${size}: finish this step, save your work state to your state file and end the turn with a normal short reply; T3 starts the handoff at the turn end and asks for the handoff notes itself.` +
        (hardLine === undefined
          ? ""
          : ` From ${kilo(hardLine)} tool calls are refused except Write and Edit of your state file.`),
    };
  }
  const wrapUp =
    WRAP_UP_TOOLS.has(tool.name) ||
    (tool.name === "Read" &&
      tool.readBytes !== undefined &&
      tool.readBytes <= HANDOFF_WRAP_UP_READ_BYTES);
  return wrapUp
    ? {
        kind: "note",
        text: `Context ${size}, past the handoff line: save your state to your state file and end the turn now with a normal short reply.`,
      }
    : {
        kind: "refuse",
        text: `Refused: context ${size} is past the handoff line (${kilo(hardLine)}), just under Claude's compaction. Save your state to your state file with Write or Edit if it is not saved, then end the turn with a normal short reply (no handoff notes: T3 asks for those itself); the handoff runs at the turn end and the new session carries on.`,
      };
}
