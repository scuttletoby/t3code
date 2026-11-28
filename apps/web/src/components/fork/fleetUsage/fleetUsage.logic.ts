/**
 * Fork (fleet usage, fork issue 1146): the `fork.fleetUsage` answer as the Usage tab shows it. A
 * number only for a `known` account, else unknown and why; nothing without a linked machine. The
 * work panel's usage row reads the same answer through `asLimitAccounts`.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  FORK_FLEET_USAGE_STALE_AFTER_MS,
  type ForkFleetUsageAccount,
  type ForkFleetUsageAnswer,
  type ServerProviderUsageWindow,
} from "@t3tools/contracts";

/** The server's last answer and when this client received it (this client's clock, ms). */
export interface ReceivedFleetUsage {
  readonly answer: ForkFleetUsageAnswer;
  readonly receivedAt: number;
}

export interface FleetWindowView {
  readonly id: string;
  readonly label: string;
  /** Whole percent left, 0 to 100; only for a known account. */
  readonly left: number;
  readonly resetText: string | null;
}

export interface FleetAccountView {
  readonly key: string;
  readonly title: string;
  readonly machinesText: string;
  readonly known: boolean;
  /** For a known account: "Read 3 min ago on Machine B". For an unknown one: why. */
  readonly detail: string;
  readonly windows: ReadonlyArray<FleetWindowView>;
}

export interface FleetMachineView {
  readonly environmentId: string;
  readonly text: string;
  readonly known: boolean;
}

export interface FleetUsageView {
  readonly accounts: ReadonlyArray<FleetAccountView>;
  readonly machines: ReadonlyArray<FleetMachineView>;
}

const agoText = (ms: number) => {
  const minutes = Math.round(ms / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 120) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} d ago`;
};

const inText = (ms: number) => {
  const minutes = Math.max(1, Math.round(ms / 60_000));
  if (minutes < 120) return `${minutes} min`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h` : `${Math.round(hours / 24)} d`;
};

const resetText = (window: ServerProviderUsageWindow, now: number) => {
  if (window.resetsAt === undefined) return null;
  const at = Date.parse(window.resetsAt);
  if (!Number.isFinite(at)) return null;
  return at <= now ? "resets now" : `resets in ${inText(at - now)}`;
};

const leftOf = (window: ServerProviderUsageWindow) =>
  Math.round(100 - Math.max(0, Math.min(100, window.usedPercent)));

const accountView = (account: ForkFleetUsageAccount, now: number): FleetAccountView => {
  const known = account.state === "known";
  return {
    key: account.key,
    title: account.plan ? `${account.name} · ${account.plan}` : account.name,
    machinesText: `Used on ${account.machines.map((machine) => machine.label).join(", ")}`,
    known,
    detail: known
      ? `Read ${agoText(account.ageMs ?? 0)} on ${account.readFrom?.label ?? "an unnamed machine"}`
      : `Unknown: ${account.reason ?? "no machine has a fresh reading."}`,
    windows: known
      ? account.windows.map((window) => ({
          id: window.id,
          label: window.label,
          left: leftOf(window),
          resetText: resetText(window, now),
        }))
      : [],
  };
};

/** Since it arrived: a refresh (once a minute) was missed, so the answer is a kept one. */
const KEPT_AFTER_MS = 2 * 60_000;

/**
 * The answer as of `now`: each reading's age grows by the time since this client received it (one
 * clock), and past the stale limit an account is unknown, as on the server. So an answer kept after
 * the server stopped answering never shows old numbers as current.
 */
function agedFleetUsage(
  received: ReceivedFleetUsage | null,
  now: number,
): ForkFleetUsageAnswer | null {
  if (received === null) return null;
  const elapsed = Math.max(0, now - received.receivedAt);
  const kept = elapsed >= KEPT_AFTER_MS;
  return {
    ...received.answer,
    accounts: received.answer.accounts.map((account): ForkFleetUsageAccount => {
      // The server's reason was true when it answered; a kept one says how long ago that was.
      if (account.state !== "known")
        return kept && account.reason !== undefined
          ? { ...account, reason: `${account.reason} (as of ${agoText(elapsed)})` }
          : account;
      const ageMs = (account.ageMs ?? 0) + elapsed;
      if (ageMs <= FORK_FLEET_USAGE_STALE_AFTER_MS) return { ...account, ageMs };
      const { readFrom, ageMs: _age, ...rest } = account;
      return {
        ...rest,
        state: "unknown",
        reason: `Last read ${agoText(ageMs)} on ${readFrom?.label ?? "an unnamed machine"}, too old to show.`,
        windows: [],
      };
    }),
  };
}

/** What the tab shows, or `null` to show nothing more than upstream's list. */
export function fleetUsageView(
  received: ReceivedFleetUsage | null,
  now: number,
): FleetUsageView | null {
  const answer = agedFleetUsage(received, now);
  if (answer === null || !answer.linked) return null;
  const elapsed = Math.max(0, now - received!.receivedAt);
  // A kept answer's "answered" was then, not now: say how long it has not been refreshed.
  const current = elapsed < KEPT_AFTER_MS;
  return {
    accounts: answer.accounts.map((account) => accountView(account, now)),
    machines: answer.machines.map((machine) => {
      const name = `${machine.label}${machine.here ? " (this server)" : ""}`;
      return {
        environmentId: machine.environmentId,
        known: machine.state === "answered" && current,
        text:
          machine.state !== "answered"
            ? `${machine.label}: unknown. ${machine.reason ?? "It did not answer."}`
            : current
              ? `${name}: answered`
              : `${name}: not refreshed for ${inText(elapsed)}.`,
      };
    }),
  };
}

/**
 * The fleet's accounts in the shape upstream's `LimitAccount` has for the work panel's usage row
 * (`usageAccounts` there), aged to `now`: an unknown account carries its reason as
 * `limits.unavailable`.
 */
export function asLimitAccounts(received: ReceivedFleetUsage | null, now: number) {
  return (agedFleetUsage(received, now)?.accounts ?? []).map((account) => ({
    key: account.key,
    driver: account.driver,
    displayName: account.plan ? `${account.name} · ${account.plan}` : account.name,
    email: undefined,
    limits: {
      windows: account.state === "known" ? account.windows : [],
      ...(account.state === "known"
        ? {}
        : { unavailable: { message: account.reason ?? "No machine has a fresh reading." } }),
    },
  }));
}
