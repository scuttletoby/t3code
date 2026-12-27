/**
 * Fork (usage pacing part 4): what happens to a task an agent delegates, from the `UsagePacer`
 * verdict of its account. Unknown is never a stop: an unreadable account would block all work.
 * Nothing is stored: a held task is refused and the caller asks again, so a restart loses nothing.
 */
import type { ProviderOptionDescriptor, ProviderOptionSelection } from "@t3tools/contracts/model";
import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import type { ServerProvider } from "@t3tools/contracts/server";
import type { ServerSettings } from "@t3tools/contracts/settings";
import { providerAccountIdentity } from "@t3tools/shared/usageLimits";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";

import {
  type InstancePace,
  type PaceUnknownReason,
  RESERVE_RELEASE_MS,
  type WindowPace,
} from "./UsagePacer.ts";

const MINUTE_MS = 60 * 1000;
/** Upstream's band around the even pace (`paceOfShares`): over it by more than this is ahead. */
const PACE_BAND_POINTS = 5;

/** How one account stands, as the gate reads a pace verdict. */
export type PaceStanding =
  /** On or behind pace. `headroomPercent`: points left to its target in its tightest window. */
  | { readonly kind: "room"; readonly headroomPercent: number }
  /** The owner's setting says this account has no limits. */
  | { readonly kind: "noLimits" }
  | { readonly kind: "unknown"; readonly reason: PaceUnknownReason }
  | {
      readonly kind: "ahead";
      /** In the owner's reserve, or full. Not hard: only over the even pace. */
      readonly hard: boolean;
      readonly windows: ReadonlyArray<WindowPace>;
      /** The earliest moment every ahead window can clear with nothing more spent; null if unknown. */
      readonly notBeforeMs: number | null;
    };

const isAhead = (window: WindowPace) => window.verdict === "ahead" && window.usedPercent !== null;
const ceilingOf = (window: WindowPace) => 100 - (window.effectiveReservePercent ?? 0);

/**
 * The earliest moment one ahead window is no longer ahead if nothing more is spent, by the pacer's
 * own two lines: the reserve (released over the window's last hours) and the even pace plus its
 * band. Both only rise with time, so the later of the two is exact, and the reset bounds both.
 */
function clearsAtMs(window: WindowPace, pace: InstancePace, nowMs: number): number | null {
  const resetMs = window.resetsAt === null ? Number.NaN : Date.parse(window.resetsAt);
  const used = window.usedPercent;
  if (!Number.isFinite(resetMs) || used === null) return null;
  let clearsAt = nowMs;
  if (used >= ceilingOf(window)) {
    const room = 100 - used;
    clearsAt =
      room <= 0 || pace.reservePercent <= 0
        ? resetMs
        : resetMs - (RESERVE_RELEASE_MS * room) / pace.reservePercent;
  }
  const even = window.pacePercent;
  const burnsFirst = pace.burnFirstWindows.includes(window.kind);
  if (!burnsFirst && even !== null && used - even > PACE_BAND_POINTS) {
    // The window's length, from how much of it has passed.
    const lengthMs = even >= 100 ? 0 : (resetMs - nowMs) / (1 - even / 100);
    clearsAt = Math.max(clearsAt, resetMs - lengthMs * (1 - (used - PACE_BAND_POINTS) / 100));
  }
  // The lines are met exactly at that moment and cleared after it: the next whole minute.
  return Math.min(resetMs, (Math.floor(clearsAt / MINUTE_MS) + 1) * MINUTE_MS);
}

export function standingOf(pace: InstancePace, nowMs: number): PaceStanding {
  if (pace.verdict === "unknown") {
    return pace.unknownReason === "noLimits"
      ? { kind: "noLimits" }
      : { kind: "unknown", reason: pace.unknownReason ?? "noReading" };
  }
  if (pace.verdict === "ahead") {
    const windows = pace.windows.filter(isAhead);
    const clears = windows.map((window) => clearsAtMs(window, pace, nowMs));
    return {
      kind: "ahead",
      hard: windows.some((window) => window.usedPercent! >= ceilingOf(window)),
      windows,
      notBeforeMs:
        clears.length === 0 || clears.includes(null) ? null : Math.max(...(clears as number[])),
    };
  }
  const rooms = pace.windows.flatMap((window) =>
    window.verdict !== "unknown" && window.usedPercent !== null && window.targetPercent !== null
      ? [window.targetPercent - window.usedPercent]
      : [],
  );
  return { kind: "room", headroomPercent: rooms.length === 0 ? 0 : Math.min(...rooms) };
}

/** The same login counts once: two instances of one account share one set of limits. */
export function sameAccount(left: ServerProvider, right: ServerProvider): boolean {
  const a = providerAccountIdentity(left);
  const b = providerAccountIdentity(right);
  if (a === null || b === null || a.base !== b.base) return false;
  return a.workspaceId === undefined || b.workspaceId === undefined
    ? true
    : a.workspaceId === b.workspaceId;
}

export interface SwitchCandidate {
  readonly instanceId: ProviderInstanceId;
  readonly headroomPercent: number;
}

/**
 * Accounts a task may move to, most room first: the same provider, another account, and a pace that
 * is known to have room. So never one that is ahead, unknown or marked `noLimits` (work that runs
 * on a subscription is not moved to a pay-per-use key by itself). With an `order`, only accounts in
 * it, first to last.
 */
export function switchCandidates(input: {
  readonly current: ServerProvider;
  readonly providers: ReadonlyArray<ServerProvider>;
  readonly paces: ReadonlyArray<InstancePace>;
  readonly nowMs: number;
  readonly order?: ReadonlyArray<ProviderInstanceId> | undefined;
}): ReadonlyArray<SwitchCandidate> {
  const { order } = input;
  const candidates = input.providers
    .flatMap((provider) => {
      if (provider.instanceId === input.current.instanceId) return [];
      if (order !== undefined && !order.includes(provider.instanceId)) return [];
      if (provider.driver !== input.current.driver || sameAccount(provider, input.current)) {
        return [];
      }
      const pace = input.paces.find((entry) => entry.instanceId === provider.instanceId);
      const standing = pace === undefined ? undefined : standingOf(pace, input.nowMs);
      return standing?.kind === "room"
        ? [{ instanceId: provider.instanceId, headroomPercent: standing.headroomPercent }]
        : [];
    })
    .toSorted((left, right) => right.headroomPercent - left.headroomPercent);
  return order === undefined
    ? candidates
    : candidates.toSorted(
        (left, right) => order.indexOf(left.instanceId) - order.indexOf(right.instanceId),
      );
}

/** Ids a model's effort control goes by; a select its agent marks `role: "reasoning"` counts too. */
const EFFORT_OPTION_IDS: ReadonlySet<string> = new Set([
  "effort",
  "reasoningEffort",
  "reasoning_effort",
  "reasoning",
  "thinking_level",
]);

export interface EffortStep {
  readonly optionId: string;
  readonly from: string;
  readonly to: string;
}

/**
 * The effort the owner's `usagePacingLowerEffort` gives this task, or undefined when the model has
 * no effort control, the task's level is not known or not listed, or the model lacks the listed
 * level. `from === to` means the owner lets this level run as it is.
 */
export function effortStep(input: {
  readonly descriptors: ReadonlyArray<ProviderOptionDescriptor> | undefined;
  readonly options: ReadonlyArray<ProviderOptionSelection> | undefined;
  readonly lowerEffort: ServerSettings["usagePacingLowerEffort"];
}): EffortStep | undefined {
  for (const descriptor of input.descriptors ?? []) {
    if (descriptor.type !== "select") continue;
    if (descriptor.role !== "reasoning" && !EFFORT_OPTION_IDS.has(descriptor.id)) continue;
    const selected = input.options?.find((option) => option.id === descriptor.id)?.value;
    const from =
      typeof selected === "string"
        ? selected
        : (descriptor.currentValue ??
          descriptor.options.find((choice) => choice.isDefault === true)?.id);
    if (from === undefined || !Object.hasOwn(input.lowerEffort, from)) return undefined;
    const to = input.lowerEffort[from]!;
    return descriptor.options.some((choice) => choice.id === to)
      ? { optionId: descriptor.id, from, to }
      : undefined;
  }
  return undefined;
}

const percent = (value: number) => `${Math.round(value)}%`;

function describeWindows(windows: ReadonlyArray<WindowPace>): string {
  return windows
    .map((window) => {
      const target =
        window.targetPercent === null ? "" : `, target ${percent(window.targetPercent)}`;
      return `${window.label} ${percent(window.usedPercent ?? 0)} used${target}`;
    })
    .join("; ");
}

export type GateOutcome<Target> =
  /** Run the task as asked. */
  | { readonly action: "pass"; readonly note?: string }
  /** Run it on another account of the same provider. */
  | { readonly action: "switch"; readonly target: Target; readonly note: string }
  /** Run it at the effort the owner allows while ahead of pace. */
  | { readonly action: "lowerEffort"; readonly step: EffortStep; readonly note: string }
  /** Do not start it now. */
  | { readonly action: "hold"; readonly message: string; readonly notBefore: string | null };

export interface GateInput<Target, R, E = never> {
  readonly mode: ServerSettings["usagePacingGate"];
  readonly lowerEffort: ServerSettings["usagePacingLowerEffort"];
  readonly nowMs: number;
  /** The instance the task would run on. */
  readonly instanceId: ProviderInstanceId;
  /** The caller named this instance itself: it is never swapped for another. */
  readonly pinned: boolean;
  /**
   * The task was sent by a linked machine (`fork/linkedLaunchPacing.ts`, with `pinned`): a hold is
   * worded for a reader on that machine. It is paced as a task started here.
   */
  readonly linked?: boolean;
  readonly providers: ReadonlyArray<ServerProvider>;
  /**
   * The account order that applies to the task (`accountOrder`, or its project's own), when one is
   * set: the task moves only to an account in it, first to last, and the reply names only those.
   * Not set: to any other account of the same provider with room, most room first.
   */
  readonly order?: ReadonlyArray<ProviderInstanceId> | undefined;
  readonly descriptors: ReadonlyArray<ProviderOptionDescriptor> | undefined;
  readonly options: ReadonlyArray<ProviderOptionSelection> | undefined;
  /** The pace of one instance; undefined when it cannot be read. */
  readonly paceOf: (
    instanceId: ProviderInstanceId,
  ) => Effect.Effect<InstancePace | undefined, never, R>;
  /**
   * The same task on another instance with room, or why it cannot run there. In `advise` it must
   * change nothing (no folder scan): `wouldScan` marks a refusal that `enforce` would check with a
   * scan first, so the advice says what `enforce` would do.
   */
  readonly targetOn: (instanceId: ProviderInstanceId) => Effect.Effect<TargetOn<Target>, E, R>;
  /**
   * Whether the owner exempts this start (`usagePacingExempt`, `fork/pacingExemption.ts`): run only
   * when the task would otherwise be held or lowered, so a label is read only then. Exempt: it runs
   * as asked (enforce), or the advice says enforce would. Not exempt: the reply says why. Absent or
   * undefined: the gate answers as before.
   */
  readonly exemption?: Effect.Effect<
    { readonly exempt: boolean; readonly why: string } | undefined,
    never,
    R
  >;
}

/**
 * `cannot` finishes "<instance> has room, but …", e.g. "this project turned it off". `wouldScan`
 * (advise only): the instance has no current scan of the folder, and `enforce` would run one first.
 */
export type TargetOn<Target> =
  | { readonly target: Target }
  | { readonly cannot: string; readonly wouldScan?: boolean };

const HOLD = "hold this task";

/**
 * The order as it applies to a task on `current`'s provider. One that names only accounts of other
 * providers (a Claude-only order, a Codex task) says nothing about this provider, so it reads as no
 * order, as the order step reads it. An empty one (a project's "never move") and one with an id
 * the server does not have still keep the task in the order.
 */
export function orderForProvider(
  order: ReadonlyArray<ProviderInstanceId> | undefined,
  current: ServerProvider | undefined,
  providers: ReadonlyArray<ServerProvider>,
): ReadonlyArray<ProviderInstanceId> | undefined {
  if (order === undefined || order.length === 0 || current === undefined) return order;
  const otherProvider = (id: ProviderInstanceId) =>
    providers.some((provider) => provider.instanceId === id && provider.driver !== current.driver);
  return order.every(otherProvider) ? undefined : order;
}

/**
 * The gate. `off` reads nothing. `advise` works out what `enforce` would do and only says it: its
 * outcome is always `pass`. Every note and message starts with "Usage pacing".
 */
export const decide = Effect.fn("UsagePacingGate.decide")(function* <Target, R, E = never>(
  input: GateInput<Target, R, E>,
): Effect.fn.Return<GateOutcome<Target>, E, R> {
  if (input.mode === "off") return { action: "pass" };
  const advising = input.mode === "advise";
  const lead = advising ? "Usage pacing (advice only, the task runs as asked)" : "Usage pacing";
  const from = input.instanceId;
  const pace = yield* input.paceOf(from);
  if (pace === undefined) {
    return {
      action: "pass",
      note: `${lead}: the usage pace of ${from} could not be read, so this task was not paced.`,
    };
  }
  const standing = standingOf(pace, input.nowMs);
  if (standing.kind === "room" || standing.kind === "noLimits") return { action: "pass" };
  if (standing.kind === "unknown") {
    return {
      action: "pass",
      note: `${lead}: the usage pace of ${from} is not known (${standing.reason}), so this task was not paced.`,
    };
  }

  const ahead = `${from} is ahead of its usage pace (${describeWindows(standing.windows)})`;
  const current = input.providers.find((provider) => provider.instanceId === from);
  const order = orderForProvider(input.order, current, input.providers);
  let roomOn: ProviderInstanceId | undefined;
  // Accounts with room that cannot run this task, so the reply does not say none has room.
  const cannot: Array<string> = [];
  // Advise only: accounts with room that `enforce` would scan the folder for before deciding.
  const wouldScan: Array<ProviderInstanceId> = [];
  /** "enforce would <then>", with the scan `enforce` would run first when advice ran none. */
  const enforceWould = (then: string) => {
    if (wouldScan.length === 0) return `"enforce" would ${then}.`;
    const first = `"enforce" would first scan this folder for ${wouldScan.join(", ")}`;
    if (input.pinned && then === HOLD) return `${first}, then ${HOLD} either way.`;
    const one = wouldScan.length === 1;
    // A listed model is not enough: the task must still fit there (options, runtime mode).
    const listed = input.pinned
      ? HOLD
      : `run this task on ${one ? wouldScan[0] : "the first of them where it can"}`;
    return `${first}: if ${one ? "it lists" : "one lists"} the model and the task can run there, it would ${listed}; if not, it would ${then}.`;
  };
  if (current !== undefined) {
    const others = input.providers.filter(
      (provider) =>
        provider.instanceId !== from &&
        provider.driver === current.driver &&
        (order === undefined || order.includes(provider.instanceId)),
    );
    const paces = yield* Effect.forEach(others, (provider) => input.paceOf(provider.instanceId));
    const candidates = switchCandidates({
      current,
      providers: others,
      paces: paces.filter((entry) => entry !== undefined),
      nowMs: input.nowMs,
      order,
    });
    for (const candidate of candidates) {
      const on = yield* input.targetOn(candidate.instanceId);
      if ("cannot" in on) {
        cannot.push(`${candidate.instanceId} has room, but ${on.cannot}`);
        if (advising && on.wouldScan === true) wouldScan.push(candidate.instanceId);
        continue;
      }
      const { target } = on;
      roomOn = candidate.instanceId;
      if (input.pinned) break;
      return advising
        ? {
            action: "pass",
            note: `${lead}: ${ahead}. ${roomOn} has room; ${enforceWould(wouldScan.length === 0 ? "run this task there" : `run this task on ${roomOn}`)}`,
          }
        : {
            action: "switch",
            target,
            note: `${lead}: ${ahead}, so this task runs on ${roomOn}, which has room.`,
          };
    }
  }

  const accounts =
    order === undefined
      ? "no other account of this provider"
      : "no other account in the account order";
  // An id the server has no account for still keeps the task in the order: name it, so the reply
  // says why the order holds a task this provider's own accounts could have taken.
  const gone =
    order === undefined
      ? []
      : order.filter((id) => !input.providers.some((provider) => provider.instanceId === id));
  const goneNote =
    gone.length === 0
      ? ""
      : ` (the account order also names ${gone.join(", ")}, which this server has no account for)`;
  const noRoom =
    (cannot.length === 0
      ? `${accounts} has room`
      : `${accounts} can run it (${cannot.join("; ")})`) + goneNote;
  // A named instance could still name an account outside the order on purpose: say the list is short.
  const orderOnly =
    input.pinned && order !== undefined
      ? " Only accounts in the account order are named here; one outside it may still have room."
      : "";
  // A named instance with room elsewhere is the caller's to change, not an effort to lower.
  const step =
    standing.hard || roomOn !== undefined
      ? undefined
      : effortStep({
          descriptors: input.descriptors,
          options: input.options,
          lowerEffort: input.lowerEffort,
        });
  if (step !== undefined && step.from === step.to) {
    return {
      action: "pass",
      note: `${lead}: ${ahead} and ${noRoom}. The usagePacingLowerEffort setting lets ${step.optionId} ${step.from} run.${orderOnly}${wouldScan.length === 0 ? "" : ` ${enforceWould("run it as asked")}`}`,
    };
  }
  // Only now, as the task would be lowered or held: an exemption lets it run as asked. It lets a
  // start past the even pace only: the owner's reserve (and a full window) stays theirs.
  const asked = input.exemption === undefined ? undefined : yield* input.exemption;
  const exemption =
    asked?.exempt === true && standing.hard
      ? { exempt: false, why: `${asked.why}, but an exemption does not reach into the reserve` }
      : asked;
  if (exemption?.exempt === true) {
    const exempt = `exempt (${exemption.why})`;
    return {
      action: "pass",
      note: advising
        ? `${lead}: ${ahead} and ${noRoom}; ${exempt}, so ${enforceWould("run it as asked, its usage still counted in the pace")}${orderOnly}`
        : `${lead}: ${ahead} and ${noRoom}; ${exempt}, so this task runs as asked, its usage still counted in the pace.${orderOnly}`,
    };
  }
  const notExempt = exemption === undefined ? "" : ` Not exempt: ${exemption.why}.`;
  if (step !== undefined) {
    const change = `${step.optionId} ${step.to} instead of ${step.from} (usagePacingLowerEffort setting)`;
    return advising
      ? {
          action: "pass",
          note: `${lead}: ${ahead} and ${noRoom}.${orderOnly} ${enforceWould(`run this task at ${change}`)}${notExempt}`,
        }
      : {
          action: "lowerEffort",
          step,
          note: `${lead}: ${ahead} and ${noRoom}, so this task runs at ${change}.${orderOnly}${notExempt}`,
        };
  }

  const held =
    input.linked === true
      ? "Usage pacing on the machine asked to start it held this task"
      : "Usage pacing held this task";
  const notBefore =
    standing.notBeforeMs === null
      ? null
      : DateTime.formatIso(DateTime.makeUnsafe(standing.notBeforeMs));
  const when =
    notBefore === null
      ? "Its reset time is not known; ask again later."
      : `With nothing more spent it clears at ${notBefore} at the earliest; ask again then.`;
  const elsewhere =
    (roomOn === undefined
      ? `${noRoom[0]!.toUpperCase()}${noRoom.slice(1)}.`
      : `${roomOn} has room: pass it as target.providerInstanceId, or name no instance and T3 picks it.`) +
    orderOnly;
  return advising
    ? {
        action: "pass",
        note: `${lead}: ${ahead}. ${elsewhere} ${enforceWould(HOLD)} ${when}${notExempt}`,
      }
    : {
        action: "hold",
        message: `${held}: ${ahead}. ${elsewhere} ${when}${notExempt}`,
        notBefore,
      };
});
