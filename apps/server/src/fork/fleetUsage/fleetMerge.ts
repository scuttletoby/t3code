/**
 * Fork (fleet usage, fork issue 1146): the fleet's accounts from each machine's last answer, pure.
 * An account several machines use is one row, shown from the freshest reading and listing every
 * machine. A number is shown only from a machine that answered this round with a reading younger
 * than `STALE_AFTER_MS`; otherwise the account is `unknown` with why, never 0 or 100.
 */
import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import {
  FORK_FLEET_USAGE_STALE_AFTER_MS,
  type ForkFleetMachineRef,
  type ForkFleetUsageAccount,
  type ForkFleetUsageAnswer,
  type ForkFleetUsageMachine,
  type ForkUsageReading,
  type ForkUsageSnapshot,
} from "@t3tools/contracts/settings";
import { withKnownWeeklyCosts } from "@t3tools/shared/usageLimits";

/** Older than this, a reading is not shown (the usage pacer's limit too: six missed UI checks). */
export const STALE_AFTER_MS = FORK_FLEET_USAGE_STALE_AFTER_MS;

/**
 * The shared key a reading is shown under, by upstream's Limits rule (`accountKeyResolver` in
 * packages/shared/src/usageLimits.ts): a reading with no workspace (`key` equal to its `base`)
 * joins the one account of its `base` that has a workspace; with two or more such accounts it is
 * not merged (`null`); with none it keeps its key. A reading with a workspace keeps its key.
 */
export const sharedKeyResolver = (readings: Iterable<ForkUsageReading>) => {
  const workspaces = new Map<string, Set<string>>();
  for (const reading of readings) {
    if (!reading.shared || reading.base === undefined || reading.base === reading.key) continue;
    workspaces.set(reading.base, (workspaces.get(reading.base) ?? new Set()).add(reading.key));
  }
  return (reading: ForkUsageReading): string | null => {
    if (!reading.shared) return null;
    // An older version sends no `base`; a key that is some login's `base` is that login's
    // reading without a workspace.
    const base = reading.base ?? (workspaces.has(reading.key) ? reading.key : undefined);
    if (base === undefined || base !== reading.key) return reading.key;
    const known = workspaces.get(base);
    if (known === undefined) return reading.key;
    return known.size === 1 ? [...known][0]! : null;
  };
};

export const REASON_OLD_VERSION =
  "This machine's version does not report its usage, so its accounts are unknown here.";
export const REASON_NEVER_ANSWERED = "This machine has not answered since this server started.";

/** One machine's part of a round. */
export interface MachineRound {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly here: boolean;
  /** This round: an answer (`snapshot: null` is a version without usage), or why there is none. */
  readonly now:
    | { readonly _tag: "answered"; readonly snapshot: ForkUsageSnapshot | null }
    | { readonly _tag: "failed"; readonly reason: string };
  /**
   * The last answer with a snapshot (this round's when it gave one), and when it arrived (this
   * server's clock): it names a silent machine's accounts, never their numbers.
   */
  readonly last: { readonly snapshot: ForkUsageSnapshot; readonly receivedAt: number } | null;
}

const minutes = (ms: number) => {
  const total = Math.max(1, Math.round(ms / 60_000));
  return total < 120 ? `${total} min` : `${Math.round(total / 60)} h`;
};

/** A reading's age when the server answers: its machine's own clock, then the time in transit. */
const ageOf = (
  reading: ForkUsageReading,
  last: NonNullable<MachineRound["last"]>,
  answeredAt: number,
): number | null => {
  const checkedAt = Date.parse(reading.checkedAt);
  if (!Number.isFinite(checkedAt)) return null;
  const atRead = Math.max(0, last.snapshot.readAt - checkedAt);
  return atRead + Math.max(0, answeredAt - last.receivedAt);
};

const compareAge = (a: number | null, b: number | null): number => {
  if (a === b) return 0;
  if (a === null) return 1;
  if (b === null) return -1;
  return a - b;
};

interface Seen {
  readonly here: boolean;
  readonly machine: ForkFleetMachineRef;
  readonly reading: ForkUsageReading;
  readonly shared: boolean;
  readonly ageMs: number | null;
  /** The machine answered this round with this reading. */
  readonly current: boolean;
  readonly silentReason: string | null;
}

const accountOf = (key: string, seen: ReadonlyArray<Seen>): ForkFleetUsageAccount => {
  const byAge = seen.toSorted((a, b) => compareAge(a.ageMs, b.ageMs));

  const fresh = byAge.find(
    (entry): entry is Seen & { readonly ageMs: number } =>
      entry.current &&
      entry.reading.unavailable === undefined &&
      entry.ageMs !== null &&
      entry.ageMs <= STALE_AFTER_MS,
  );
  const named = fresh ?? byAge.find((entry) => entry.current) ?? byAge[0]!;
  const sharedBase = seen.find((entry) => entry.shared && entry.reading.base !== undefined)?.reading
    .base;
  const machines = [
    ...new Map(byAge.map((entry) => [entry.machine.environmentId, entry.machine])).values(),
  ].toSorted((a, b) => a.label.localeCompare(b.label));
  const base = {
    key,
    ...(sharedBase !== undefined ? { base: sharedBase } : {}),
    driver: named.reading.driver,
    name: named.reading.name,
    ...(named.reading.plan ? { plan: named.reading.plan } : {}),
    machines,
  };
  if (fresh !== undefined) {
    return {
      ...base,
      state: "known",
      readFrom: fresh.machine,
      ageMs: Math.round(fresh.ageMs),
      windows: withKnownWeeklyCosts(
        fresh.reading,
        seen
          .toSorted(
            (a, b) =>
              Number(b.here) - Number(a.here) ||
              a.machine.environmentId.localeCompare(b.machine.environmentId),
          )
          .map((entry) => entry.reading),
      ),
    };
  }
  const unavailable = byAge.find((entry) => entry.current && entry.reading.unavailable);
  const stale = byAge.find(
    (entry): entry is Seen & { readonly ageMs: number } => entry.current && entry.ageMs !== null,
  );
  const unknownAge = byAge.find((entry) => entry.current && entry.ageMs === null);
  const silent = byAge.find((entry) => !entry.current);
  const reason =
    unavailable !== undefined
      ? `${unavailable.machine.label}: ${unavailable.reading.unavailable}`
      : stale !== undefined
        ? `Last read ${minutes(stale.ageMs)} ago on ${stale.machine.label}, too old to show.`
        : unknownAge !== undefined
          ? `${unknownAge.machine.label} reported an unreadable reading timestamp.`
          : `${silent!.machine.label} did not answer: ${silent!.silentReason ?? REASON_NEVER_ANSWERED}`;
  return { ...base, state: "unknown", reason, windows: [] };
};

export const mergeFleet = (input: {
  readonly answeredAt: number;
  readonly linked: boolean;
  readonly machines: ReadonlyArray<MachineRound>;
}): ForkFleetUsageAnswer => {
  const machines: Array<ForkFleetUsageMachine> = [];
  const seen = new Map<string, Array<Seen>>();
  const sharedKey = sharedKeyResolver(
    input.machines.flatMap((round) => round.last?.snapshot.accounts ?? []),
  );
  for (const round of input.machines) {
    const ref = { environmentId: round.environmentId, label: round.label };
    const answeredAgoMs =
      round.last === null
        ? {}
        : { answeredAgoMs: Math.max(0, input.answeredAt - round.last.receivedAt) };
    const current = round.now._tag === "answered" && round.now.snapshot !== null;
    const silentReason =
      round.now._tag === "failed"
        ? round.now.reason
        : round.now.snapshot === null
          ? REASON_OLD_VERSION
          : null;
    machines.push(
      silentReason === null
        ? { ...ref, here: round.here, state: "answered", ...answeredAgoMs }
        : { ...ref, here: round.here, state: "unknown", reason: silentReason, ...answeredAgoMs },
    );
    if (round.last === null) continue;
    for (const reading of round.last.snapshot.accounts) {
      // An account with no stable id (or no single workspace to join) is this machine's alone.
      const resolved = sharedKey(reading);
      const key = resolved ?? `${round.environmentId}:${reading.key}`;
      const entry: Seen = {
        here: round.here,
        machine: ref,
        reading,
        shared: resolved !== null,
        ageMs: ageOf(reading, round.last, input.answeredAt),
        current,
        silentReason,
      };
      seen.set(key, [...(seen.get(key) ?? []), entry]);
    }
  }
  const accounts = [...seen]
    .map(([key, entries]) => accountOf(key, entries))
    .toSorted((a, b) => a.driver.localeCompare(b.driver) || a.name.localeCompare(b.name));
  return {
    answeredAt: input.answeredAt,
    linked: input.linked,
    machines: machines.toSorted(
      (a, b) => Number(b.here) - Number(a.here) || a.label.localeCompare(b.label),
    ),
    accounts,
  };
};

/**
 * Advance a cached fleet answer to `now` (same server clock), so rereads within `ROUND_TTL` carry
 * accurate reading ages, machine ages, and stale transitions instead of resetting to the round's
 * original age.
 */
export const ageFleetAnswer = (answer: ForkFleetUsageAnswer, now: number): ForkFleetUsageAnswer => {
  const elapsed = Math.max(0, now - answer.answeredAt);
  if (elapsed === 0) return answer;
  return {
    ...answer,
    answeredAt: now,
    machines: answer.machines.map((machine) =>
      machine.answeredAgoMs === undefined
        ? machine
        : { ...machine, answeredAgoMs: Math.round(machine.answeredAgoMs + elapsed) },
    ),
    accounts: answer.accounts.map((account): ForkFleetUsageAccount => {
      if (account.state !== "known") return account;
      if (account.ageMs === undefined) {
        if (elapsed <= STALE_AFTER_MS) return account;
        const { readFrom, ...rest } = account;
        return {
          ...rest,
          state: "unknown",
          reason: `Last read ${minutes(elapsed)} ago on ${readFrom?.label ?? "an unnamed machine"}, too old to show.`,
          windows: [],
        };
      }
      const ageMs = Math.round(account.ageMs + elapsed);
      if (ageMs <= STALE_AFTER_MS) return { ...account, ageMs };
      const { readFrom, ageMs: _age, ...rest } = account;
      return {
        ...rest,
        state: "unknown",
        reason: `Last read ${minutes(ageMs)} ago on ${readFrom?.label ?? "an unnamed machine"}, too old to show.`,
        windows: [],
      };
    }),
  };
};
