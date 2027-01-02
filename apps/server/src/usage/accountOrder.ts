/**
 * Fork: account failover by the owner's order (`accountOrder`): work on a spent account goes to the
 * first account in the order with room, read by the `UsagePacer`'s own rules. {@link moveByOrder}
 * is the one rule for every route that follows it; each route says only what a candidate can run.
 */
import type {
  ProjectId,
  ProviderInstanceId,
  ServerProvider,
  ServerSettings as ServerSettingsValue,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import type { InstancePace, PaceUnknownReason, WindowPace } from "./UsagePacer.ts";
import { sameAccount, type TargetOn } from "./UsagePacingGate.ts";

/**
 * The account order that applies to a project's work (delegated tasks, a launched thread, a handoff's new session): the project's own when it has one
 * (an empty one too: nothing moves there; null is unset), else the server's. Undefined only when neither names one
 * (the server's empty default): then the order moves nothing and the pacing gate may move a task to
 * any account with room, as before there was an order. Read by the order, the pacing gate and the handoff.
 */
export const orderThatApplies = (
  settings: Pick<ServerSettingsValue, "accountOrder" | "projectSettingsOverrides">,
  projectId: ProjectId,
): ReadonlyArray<ProviderInstanceId> | undefined => {
  const own = settings.projectSettingsOverrides[projectId]?.accountOrder;
  if (own !== undefined && own !== null) return own;
  return settings.accountOrder.length === 0 ? undefined : settings.accountOrder;
};

/**
 * The account list that applies for failover on a project: an explicit project or server
 * `accountOrder` when set (an explicit empty project override disables failover there), else when
 * `accountFailover` is on, every account of a provider that has at least two distinct accounts on
 * this server (`automatic: true`). Undefined when off or while no provider has a second account.
 */
export const effectiveOrder = (
  settings: Pick<
    ServerSettingsValue,
    "accountFailover" | "accountOrder" | "projectSettingsOverrides"
  >,
  projectId: ProjectId,
  providers: ReadonlyArray<ServerProvider>,
):
  | { readonly order: ReadonlyArray<ProviderInstanceId>; readonly automatic: boolean }
  | undefined => {
  const explicit = orderThatApplies(settings, projectId);
  if (explicit !== undefined) {
    return explicit.length === 0 ? undefined : { order: explicit, automatic: false };
  }
  if (!settings.accountFailover) return undefined;
  const order = providers
    .filter((provider) =>
      providers.some(
        (other) =>
          other.instanceId !== provider.instanceId &&
          other.driver === provider.driver &&
          !sameAccount(other, provider),
      ),
    )
    .map((provider) => provider.instanceId);
  return order.length === 0 ? undefined : { order, automatic: true };
};

/** How one account stands for the order. */
export type AccountState =
  /** Its usage is known and no window is at its limit; or the owner marked it `noLimits`. */
  | { readonly kind: "open" }
  /** A window whose usage is current is at or over 100 minus the owner's reserve. */
  | { readonly kind: "spent"; readonly windows: ReadonlyArray<WindowPace> }
  /** Its usage is not known now (stale, reset passed, never read...): no new work goes there. */
  | { readonly kind: "unknown"; readonly reason: PaceUnknownReason | "notRead" };

/**
 * A window whose value is current: paced, or fresh without a reset clock. A stale value, or one
 * whose reset passed (it belongs to the window before), says nothing about now.
 */
const isCurrent = (window: WindowPace) =>
  window.usedPercent !== null &&
  (window.verdict !== "unknown" || window.unknownReason === "noResetClock");

/** The owner's reserve as the pacer releases it; the whole reserve where no reset clock places it. */
const isFull = (window: WindowPace, pace: InstancePace) =>
  window.usedPercent! >= 100 - (window.effectiveReservePercent ?? pace.reservePercent);

export function accountStateOf(
  pace: InstancePace | undefined,
  options?: { readonly allowNoLimits?: boolean },
): AccountState {
  if (pace === undefined) return { kind: "unknown", reason: "notRead" };
  const full = pace.windows.filter((window) => isCurrent(window) && isFull(window, pace));
  if (full.length > 0) return { kind: "spent", windows: full };
  if (pace.verdict !== "unknown") return { kind: "open" };
  if (pace.unknownReason === "noLimits" && options?.allowNoLimits !== false) {
    return { kind: "open" };
  }
  return { kind: "unknown", reason: pace.unknownReason ?? "noReading" };
}

export interface OrderCandidate {
  readonly instanceId: ProviderInstanceId;
  readonly state: AccountState;
}

/**
 * The accounts of the order a task on `current` may move to, in the order: the same provider, an
 * instance the server has, and not the same login as `current` (it shares its limits). The caller
 * takes the first `open` one the task can run on.
 */
export function orderCandidateIds(input: {
  readonly order: ReadonlyArray<ProviderInstanceId>;
  readonly current: ServerProvider;
  readonly providers: ReadonlyArray<ServerProvider>;
}): ReadonlyArray<ProviderInstanceId> {
  return input.order.filter((instanceId) => {
    if (instanceId === input.current.instanceId) return false;
    const provider = input.providers.find((entry) => entry.instanceId === instanceId);
    return (
      provider !== undefined &&
      provider.driver === input.current.driver &&
      !sameAccount(provider, input.current)
    );
  });
}

const percent = (value: number) => `${Math.round(value)}%`;

/** "Weekly 100% used", for a note. */
export function describeSpent(windows: ReadonlyArray<WindowPace>): string {
  return windows
    .map((window) => `${window.label} ${percent(window.usedPercent ?? 0)} used`)
    .join("; ");
}

/** Why a candidate took no work, for a note: "claude_second is at its limit (Weekly 100% used)". */
export function describeSkipped(candidate: OrderCandidate): string {
  switch (candidate.state.kind) {
    case "spent":
      return `${candidate.instanceId} is at its limit (${describeSpent(candidate.state.windows)})`;
    case "unknown":
      return `${candidate.instanceId} has no current usage reading (${candidate.state.reason})`;
    case "open":
      return `${candidate.instanceId} has room`;
  }
}

/**
 * A candidate's check could not read the settings it needs (the project's own instance switches:
 * that read dies in `ThreadManagementService`). A route stops its move on it: the work runs as
 * asked, as when the first settings read fails.
 */
export class SettingsUnreadable extends Schema.TaggedError<SettingsUnreadable>()(
  "SettingsUnreadable",
  {},
) {}

/**
 * Whether the project may use `instanceId`; fails with {@link SettingsUnreadable} when the settings
 * cannot be read now, rather than dying in the route.
 */
export const projectAllows = (
  isEnabled: Effect.Effect<boolean>,
): Effect.Effect<boolean, SettingsUnreadable> =>
  isEnabled.pipe(Effect.catchDefect(() => Effect.fail(new SettingsUnreadable())));

/** What the order did with work on a spent account: moved it (`target`), or why it stays. */
export interface OrderMove<Target> {
  /** The work on the first account with room that can run it; absent: it stays as asked. */
  readonly target?: Target;
  readonly note: string;
}

/**
 * The order's rule for work on `from` (`work` names it in the note: "this task"). Only a spent
 * `from` moves; unknown usage takes no work; the first `open` candidate `targetOn` accepts takes
 * it. Undefined when there is nothing to say: `from` is not spent, not listed, or the order has
 * no candidate for it.
 */
export const moveByOrder = Effect.fnUntraced(function* <Target, E, R>(input: {
  readonly order: ReadonlyArray<ProviderInstanceId>;
  readonly from: ProviderInstanceId;
  readonly providers: ReadonlyArray<ServerProvider>;
  readonly paceOf: (id: ProviderInstanceId) => Effect.Effect<InstancePace | undefined, never, R>;
  readonly targetOn: (id: ProviderInstanceId) => Effect.Effect<TargetOn<Target>, E, R>;
  readonly work: string;
  /** True for automatic failover (no hand-written order): never moves subscription work to `noLimits`. */
  readonly automatic?: boolean;
}): Effect.fn.Return<OrderMove<Target> | undefined, E, R> {
  const { from, work } = input;
  const current = input.providers.find((provider) => provider.instanceId === from);
  if (current === undefined) return undefined;
  const fromState = accountStateOf(yield* input.paceOf(from));
  if (fromState.kind !== "spent") return undefined;
  const ids = orderCandidateIds({ order: input.order, current, providers: input.providers });
  if (ids.length === 0) return undefined;
  const paces = yield* Effect.forEach(ids, input.paceOf);
  const full = `${from} is at its limit (${describeSpent(fromState.windows)})`;
  const skipped: Array<string> = [];
  for (const [index, instanceId] of ids.entries()) {
    const candidate: OrderCandidate = {
      instanceId,
      state: accountStateOf(paces[index], { allowNoLimits: input.automatic !== true }),
    };
    if (candidate.state.kind !== "open") {
      skipped.push(describeSkipped(candidate));
      continue;
    }
    const on = yield* input.targetOn(instanceId);
    if ("cannot" in on) {
      skipped.push(`${instanceId} has room, but ${on.cannot}`);
      continue;
    }
    const passed = skipped.length === 0 ? "" : ` (passed over: ${skipped.join("; ")})`;
    return {
      target: on.target,
      note: `Account order: ${full}, so ${work} runs on ${instanceId}, the first account in the order with room${passed}.`,
    };
  }
  return {
    note: `Account order: ${full} and no account in the order can take ${work} (${skipped.join("; ")}), so it runs on ${from} as asked.`,
  };
});
