/**
 * Fork: waits (`wait_for`) and agent slots. An agent registers a condition and ends its turn; the
 * server judges it and sends one message when it is met, times out or fails. Agent slots limit how
 * many agents `delegate_task` may start. Both are off by default and change nothing while off.
 *
 * This file holds the settings, the stored record and the tool schemas only.
 */
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as SchemaTransformation from "effect/SchemaTransformation";

import {
  IsoDateTime,
  NonNegativeInt,
  PositiveInt,
  ProjectId,
  ThreadId,
  TrimmedNonEmptyString,
  TrimmedString,
} from "./baseSchemas.ts";
import { ForkSupervisorDryRun } from "./forkSupervisor.ts";
import { ProviderInstanceId } from "./providerInstance.ts";

const positiveIntDefault = (value: number) =>
  PositiveInt.pipe(Schema.withDecodingDefault(Effect.succeed(value)));
const nonNegativeIntDefault = (value: number) =>
  NonNegativeInt.pipe(Schema.withDecodingDefault(Effect.succeed(value)));

/** Server-wide wait settings. `enabled: false` judges and delivers nothing; list and cancel work. */
export const WaitForSettings = Schema.Struct({
  enabled: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(true))),
  /** Deadline when the caller gives none. */
  defaultTimeoutHours: positiveIntDefault(24),
  /** Largest deadline a caller may ask for. */
  maxTimeoutHours: positiveIntDefault(168),
  /**
   * Open waits per thread. The server also holds at most 1000 open waits in all, and keeps at most
   * 2 × this many ended waits per thread and 1000 in all (the oldest go first).
   */
  maxPerThread: positiveIntDefault(20),
  fileSweepSeconds: positiveIntDefault(5),
  unitSweepSeconds: positiveIntDefault(15),
  /** How often one pull request is read. */
  prSweepSeconds: positiveIntDefault(120),
  /** A head with no checks at all is reported as `no_checks` after this long. */
  noChecksGraceSeconds: nonNegativeIntDefault(900),
  /**
   * A wait whose source fails this long without one good read ends as `check_error`. When its thread is
   * woken anyway, a wait failing for half this long ends in the same message (one wake, all bad news).
   */
  errorGraceSeconds: nonNegativeIntDefault(900),
  /**
   * When a source fails for many threads at once, at most this many threads are woken with
   * `check_error` per sweep; the rest follow in later sweeps. One thread's failing waits are
   * joined into one message.
   */
  maxErrorWakesPerSweep: positiveIntDefault(3),
  /**
   * Ended waits stay listed this long, then are removed; sooner beyond the caps on `maxPerThread`.
   * The store file is never written above 8 MiB.
   */
  keepEndedHours: nonNegativeIntDefault(24),
  /**
   * A thread a person stopped is not woken. Still stopped this long after it was first seen
   * stopped, its wake goes to its parent instead.
   */
  stoppedHandOverHours: positiveIntDefault(24),
});
export type WaitForSettings = typeof WaitForSettings.Type;

const WAIT_CHECK_NAME_PATTERN = /^[a-z0-9][a-z0-9-]{0,39}$/u;
/**
 * Names, paths, refs and versions. The first character is a letter, digit, `.`, `_`, `:` or `/`:
 * never `-` (an option), `=`, `@` or `+`, which some programs read as an option, an
 * assignment, a response file or a command. Checks saved with the older default keep it.
 */
const DEFAULT_WAIT_CHECK_ARG_PATTERN = "^[A-Za-z0-9._:/][A-Za-z0-9._:/@=+-]{0,199}$";

export const WaitCheckName = Schema.String.check(Schema.isPattern(WAIT_CHECK_NAME_PATTERN));
export type WaitCheckName = typeof WaitCheckName.Type;

const compiles = (pattern: string): boolean => {
  try {
    return new RegExp(pattern, "u") instanceof RegExp;
  } catch {
    return false;
  }
};

/**
 * One check command. It runs as an argument list without a shell: exit 0 = met, 1 = not yet,
 * anything else = error. Only settings can add or change one. It runs unsandboxed, in the project
 * folder, with the server's environment (its tokens too): use fixed programs that do not run
 * files from the repository (no test runners, no build or package scripts) and print no secrets.
 */
export const WaitCheck = Schema.Struct({
  /** Program and fixed arguments. */
  argv: Schema.Array(TrimmedNonEmptyString).check(Schema.isMinLength(1)),
  /** How many arguments an agent may add. */
  maxArgs: NonNegativeInt.check(Schema.isLessThanOrEqualTo(20)).pipe(
    Schema.withDecodingDefault(Effect.succeed(0)),
  ),
  /**
   * Every added argument must match all of it; one starting with `-` is always refused. The
   * server tests it with a time limit (2 s), so a slow pattern refuses the argument instead of
   * holding the server.
   */
  argPattern: Schema.String.check(
    Schema.makeFilter(compiles, { expected: "a valid regular expression" }),
  ).pipe(Schema.withDecodingDefault(Effect.succeed(DEFAULT_WAIT_CHECK_ARG_PATTERN))),
  intervalSeconds: Schema.Int.check(Schema.isGreaterThanOrEqualTo(5)).pipe(
    Schema.withDecodingDefault(Effect.succeed(30)),
  ),
  /**
   * One run is stopped after this long. After a server crash, only Linux (`timeout`, when it takes
   * `-k`) still ends the run, a few seconds later; on macOS and Windows it runs until it ends.
   */
  timeoutSeconds: Schema.Int.check(Schema.isBetween({ minimum: 1, maximum: 600 })).pipe(
    Schema.withDecodingDefault(Effect.succeed(20)),
  ),
  description: TrimmedString.check(Schema.isMaxLength(500)).pipe(
    Schema.withDecodingDefault(Effect.succeed("")),
  ),
});
export type WaitCheck = typeof WaitCheck.Type;

/**
 * By name. A project override replaces the whole map. Strict: a bad name or entry fails the decode,
 * so a save (settings patch) refuses it. Reading the settings file uses
 * {@link WaitChecksFromSettingsFile} instead.
 */
export const WaitChecks = Schema.Record(Schema.String, WaitCheck).check(
  Schema.makeFilter(
    (checks: { readonly [name: string]: unknown }) =>
      Object.keys(checks).every((name) => WAIT_CHECK_NAME_PATTERN.test(name)),
    { expected: "check names of lower-case letters, digits and dashes (at most 40)" },
  ),
);
export type WaitChecks = typeof WaitChecks.Type;

const decodeWaitCheckOption = Schema.decodeUnknownOption(WaitCheck);

/**
 * The settings file's check map. One bad entry (name, field or pattern) is dropped with a warning
 * and the rest load, so a typo in a hand-edited file cannot fail the whole settings decode. A
 * dropped check is answered as `unknown_check` with the list of names, and the next settings save
 * leaves it out of the file, like upstream's forward-compatible fields.
 */
export const WaitChecksFromSettingsFile = Schema.Record(Schema.String, Schema.Unknown).pipe(
  Schema.decodeTo(
    Schema.toType(WaitChecks),
    SchemaTransformation.transformEffect({
      decode: Effect.fn("WaitChecksFromSettingsFile.decode")(function* (raw: {
        readonly [name: string]: unknown;
      }) {
        const checks: Record<string, WaitCheck> = {};
        const dropped: Array<string> = [];
        for (const [name, value] of Object.entries(raw)) {
          const check = WAIT_CHECK_NAME_PATTERN.test(name)
            ? decodeWaitCheckOption(value)
            : Option.none();
          if (Option.isSome(check)) checks[name] = check.value;
          else dropped.push(name);
        }
        if (dropped.length > 0) {
          yield* Effect.logWarning(
            "settings: invalid wait checks dropped; the next settings save removes them from the file",
            { dropped },
          );
        }
        return checks as WaitChecks;
      }),
      encode: (checks) => Effect.succeed(checks as Record<string, unknown>),
    }),
  ),
);

/**
 * How the slot gate decides. `fixed`: the typed limits only. `observe` (default on fresh installs):
 * typed limits still refuse starts while `enabled`, while the capacity rule only records what it
 * would do. `enforce`: the capacity rule decides (derived ceilings, fixed ones after an OOM kill or
 * full swap), even while `enabled` is false; typed limits also apply while `enabled`.
 */
export const AgentSlotsMode = Schema.Literals(["fixed", "observe", "enforce"]);
export type AgentSlotsMode = typeof AgentSlotsMode.Type;

/**
 * Server-wide agent slot limits (`fixed`/`observe` off when `enabled: false`; `enforce` still
 * applies the capacity rule). Field defaults preserve legacy saved sparse files; fresh installs
 * without an `agentSlots` block receive {@link DEFAULT_AGENT_SLOTS_SETTINGS}.
 */
export const AgentSlotsSettings = Schema.Struct({
  enabled: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(false))),
  /**
   * {@link AgentSlotsMode}, read by `agentSlotsMode` (shared/agentSlots.ts): absent on a saved
   * profile is `fixed` while `enabled` and `enforce` while off; fresh installs default to `observe`
   * ({@link DEFAULT_AGENT_SLOTS_SETTINGS}). Any other text (a mode of a newer build) is `fixed`.
   * Kept as written.
   */
  mode: Schema.optionalKey(Schema.String),
  /** Most running agents on this server; 0 = no limit. */
  maxPerMachine: nonNegativeIntDefault(0),
  /** Most running agents per provider instance; a missing instance or 0 has no limit. */
  maxPerAccount: Schema.Record(ProviderInstanceId, NonNegativeInt).pipe(
    Schema.withDecodingDefault(Effect.succeed({})),
  ),
  /**
   * Refuse a new child below this much available memory; 0 = off. Set it together with the count
   * limits: when the running agents cannot be counted in time (an overloaded machine), the counts
   * let the call through and only this floor still holds.
   */
  minFreeMemoryMb: nonNegativeIntDefault(0),
  /** How long a woken slot wait keeps its slot. */
  reserveSeconds: nonNegativeIntDefault(120),
  /**
   * How long an accepted delegation still counts after its dispatch ended while its child shows no
   * run (a queued run). While the dispatch runs it always counts, so 0 still never lets more in.
   */
  startGraceSeconds: nonNegativeIntDefault(30),
});
export type AgentSlotsSettings = typeof AgentSlotsSettings.Type;

/**
 * Working-setup default for fresh installs (when `agentSlots` is absent from `settings.json`):
 * `enabled: true` in `observe` mode with `maxPerMachine: 10` and `minFreeMemoryMb: 1024`. The typed
 * limits refuse new starts when reached, while the capacity rule only observes without refusing.
 */
export const DEFAULT_AGENT_SLOTS_SETTINGS: AgentSlotsSettings = {
  enabled: true,
  mode: "observe",
  maxPerMachine: 10,
  maxPerAccount: {},
  minFreeMemoryMb: 1024,
  reserveSeconds: 120,
  startGraceSeconds: 30,
};

const PositiveIntPatch = Schema.optionalKey(PositiveInt);
const NonNegativeIntPatch = Schema.optionalKey(NonNegativeInt);

/** A field left out keeps its stored value. */
export const WaitForSettingsPatch = Schema.Struct({
  enabled: Schema.optionalKey(Schema.Boolean),
  defaultTimeoutHours: PositiveIntPatch,
  maxTimeoutHours: PositiveIntPatch,
  maxPerThread: PositiveIntPatch,
  fileSweepSeconds: PositiveIntPatch,
  unitSweepSeconds: PositiveIntPatch,
  prSweepSeconds: PositiveIntPatch,
  noChecksGraceSeconds: NonNegativeIntPatch,
  errorGraceSeconds: NonNegativeIntPatch,
  maxErrorWakesPerSweep: PositiveIntPatch,
  keepEndedHours: NonNegativeIntPatch,
  stoppedHandOverHours: PositiveIntPatch,
} satisfies Record<keyof WaitForSettings, unknown>);
export type WaitForSettingsPatch = typeof WaitForSettingsPatch.Type;

/** A field left out keeps its stored value; `maxPerAccount` is replaced whole. */
export const AgentSlotsSettingsPatch = Schema.Struct({
  enabled: Schema.optionalKey(Schema.Boolean),
  /** Any text, like the stored value it may be sent back from; an unknown one reads as `fixed`. */
  mode: Schema.optionalKey(Schema.String),
  maxPerMachine: NonNegativeIntPatch,
  maxPerAccount: Schema.optionalKey(Schema.Record(ProviderInstanceId, NonNegativeInt)),
  minFreeMemoryMb: NonNegativeIntPatch,
  reserveSeconds: NonNegativeIntPatch,
  startGraceSeconds: NonNegativeIntPatch,
} satisfies Record<keyof AgentSlotsSettings, unknown>);
export type AgentSlotsSettingsPatch = typeof AgentSlotsSettingsPatch.Type;

export const WaitKind = Schema.Literals(["pr", "file", "unit", "check", "slot", "signal"]);
export type WaitKind = typeof WaitKind.Type;

export const WaitPrUntil = Schema.Literals(["checks", "merged"]);
export const WaitFileUntil = Schema.Literals(["exists", "gone"]);
export const WaitUnitScope = Schema.Literals(["system", "user"]);
/**
 * A `unit` wait on a unit systemd does not know when the wait is asked: `refuse` (the default) the
 * call, or `ended`: it counts as ended at once (it is known to have run and been forgotten).
 */
export const WaitUnitMissing = Schema.Literals(["refuse", "ended"]);

const PrNumber = PositiveInt;
const PrRepository = TrimmedNonEmptyString.check(Schema.isMaxLength(200));
const PrHost = TrimmedNonEmptyString.check(Schema.isMaxLength(255));
const FilePath = Schema.String.check(Schema.isMinLength(1), Schema.isMaxLength(1000));
const UnitName = Schema.String.check(Schema.isMinLength(1), Schema.isMaxLength(200));
const CheckArg = Schema.String.check(Schema.isMaxLength(1000));
const SlotAccount = ProviderInstanceId;
/** A `signal` wait's name: one word of letters, digits and `._:/-`, such as `pr-2535-ready`. */
export const WaitSignalName = Schema.String.check(
  Schema.isPattern(/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$/u),
);

/** Stored form: every default filled in, so the same condition always gives the same key. */
export const WaitPrSpec = Schema.Struct({
  number: PrNumber,
  repository: Schema.optionalKey(PrRepository),
  /**
   * Stored only, never asked for: the pull request's host, written with its repository at the
   * wait's first read, so a later change of the project's remote never moves the wait to another
   * pull request. A wait without it (stored before it existed) gets both at its next read.
   */
  host: Schema.optionalKey(PrHost),
  until: WaitPrUntil,
  /**
   * Fork (review rules): only these checks count, by name; set by `lens_start {afterCi}` from the
   * project's config, never asked for by `wait_for`. A named check not listed yet is not met.
   */
  checks: Schema.optionalKey(
    Schema.Array(TrimmedNonEmptyString.check(Schema.isMaxLength(200))).check(
      Schema.isMinLength(1),
      Schema.isMaxLength(20),
    ),
  ),
  /** Fork (review rules): the head these checks are for; another head ends the wait as `moved`. */
  head: Schema.optionalKey(Schema.String.check(Schema.isPattern(/^[0-9a-f]{40}$/u))),
});
export const WaitFileSpec = Schema.Struct({ path: FilePath, until: WaitFileUntil });
export const WaitUnitSpec = Schema.Struct({
  name: UnitName,
  scope: WaitUnitScope,
  /** Stored only when asked: the default `refuse` is left out, so older waits keep their key. */
  missing: Schema.optionalKey(Schema.Literal("ended")),
});
export const WaitCheckSpec = Schema.Struct({
  name: WaitCheckName,
  args: Schema.Array(CheckArg),
});
export const WaitSlotSpec = Schema.Struct({ account: Schema.optionalKey(SlotAccount) });
export const WaitSignalSpec = Schema.Struct({ name: WaitSignalName });

export const WaitTarget = Schema.Union([
  Schema.Struct({ kind: Schema.Literal("pr"), spec: WaitPrSpec }),
  Schema.Struct({ kind: Schema.Literal("file"), spec: WaitFileSpec }),
  Schema.Struct({ kind: Schema.Literal("unit"), spec: WaitUnitSpec }),
  Schema.Struct({ kind: Schema.Literal("check"), spec: WaitCheckSpec }),
  Schema.Struct({ kind: Schema.Literal("slot"), spec: WaitSlotSpec }),
  Schema.Struct({ kind: Schema.Literal("signal"), spec: WaitSignalSpec }),
]);
export type WaitTarget = typeof WaitTarget.Type;

/** `w_` plus 10 random base32 characters; never built from the event. */
export const WaitId = Schema.String.check(Schema.isPattern(/^w_[a-z2-7]{10}$/u));
export type WaitId = typeof WaitId.Type;

export const WaitState = Schema.Literals([
  "waiting",
  "delivering",
  "delivered",
  "cancelled",
  /** Gone (archived or deleted) and no parent could take the wake. */
  "thread_gone",
  /** Stopped past `stoppedHandOverHours` and no parent could take the wake. */
  "thread_stopped",
  /** Still refused by the thread long after its deadline. */
  "dropped",
]);
export type WaitState = typeof WaitState.Type;

export const WaitOutcome = Schema.Literals([
  "passed",
  "failed",
  "needs_action",
  "no_checks",
  "merged",
  "closed",
  "exists",
  "gone",
  "ended",
  "met",
  "free",
  /** Fork (review rules): the pull request's head is no longer the one the wait is for. */
  "moved",
  "timeout",
  "check_error",
]);
export type WaitOutcome = typeof WaitOutcome.Type;

export const WaitResult = Schema.Struct({
  outcome: WaitOutcome,
  detail: Schema.String,
  at: IsoDateTime,
});
export type WaitResult = typeof WaitResult.Type;

const WaitRecordFields = {
  id: WaitId,
  /** The thread the message goes to; after a hand-over, the parent that took it. */
  threadId: ThreadId,
  projectId: ProjectId,
  /** 16 hex characters over thread, kind and spec; one open wait per key and thread. */
  key: Schema.String.check(Schema.isPattern(/^[0-9a-f]{16}$/u)),
  note: Schema.optionalKey(Schema.String.check(Schema.isMaxLength(200))),
  createdAt: IsoDateTime,
  deadlineAt: IsoDateTime,
  state: WaitState,
  /** Frozen when the wait leaves `waiting`. */
  result: Schema.optionalKey(WaitResult),
  /** Delivery attempts whose command was refused; part of the command id. */
  attempt: NonNegativeInt,
  /** Message id of the first send to the current receiver; every retry reuses it. */
  messageId: Schema.optionalKey(TrimmedNonEmptyString),
  /** First failed read of the current run of failures. */
  errorSince: Schema.optionalKey(IsoDateTime),
  lastError: Schema.optionalKey(Schema.String),
  /** Slot waits only: the slot is held for this thread until then. */
  reservedUntil: Schema.optionalKey(IsoDateTime),
  endedAt: Schema.optionalKey(IsoDateTime),
  /** The receiver's parent, kept at registration so a deleted child still reaches it. */
  parentThreadId: Schema.optionalKey(ThreadId),
  /** Threads that could not take the wake, oldest first; the first one registered it. */
  via: Schema.optionalKey(Schema.Array(ThreadId)),
  /** Why the last hand-over happened. */
  handedOverBecause: Schema.optionalKey(Schema.Literals(["gone", "stopped"])),
  /** When the receiver was first seen stopped; cleared when it runs again. */
  stoppedSince: Schema.optionalKey(IsoDateTime),
  /**
   * Fork (review rules): what the server does once the wake is in the thread. `lens_start`: when
   * the narrowed checks passed at the wait's head, start that head's review lenses (lens_start
   * {afterCi}). It is part of the record, so a restart before the delivery is written runs it again.
   */
  action: Schema.optionalKey(Schema.Literal("lens_start")),
};

export const WaitRecord = Schema.Union([
  Schema.Struct({ ...WaitRecordFields, kind: Schema.Literal("pr"), spec: WaitPrSpec }),
  Schema.Struct({ ...WaitRecordFields, kind: Schema.Literal("file"), spec: WaitFileSpec }),
  Schema.Struct({ ...WaitRecordFields, kind: Schema.Literal("unit"), spec: WaitUnitSpec }),
  Schema.Struct({ ...WaitRecordFields, kind: Schema.Literal("check"), spec: WaitCheckSpec }),
  Schema.Struct({ ...WaitRecordFields, kind: Schema.Literal("slot"), spec: WaitSlotSpec }),
  Schema.Struct({ ...WaitRecordFields, kind: Schema.Literal("signal"), spec: WaitSignalSpec }),
]);
export type WaitRecord = typeof WaitRecord.Type;

/** 2 added `signal` waits and `signals`; a version 1 file is read as it is. */
const WAIT_STORE_VERSION = 2;

/**
 * A message the server still owes a thread whose waits were lost in a store file that could not be
 * read. Kept in the file until it is sent, so a restart before the send does not lose it.
 */
export const WaitStoreNotice = Schema.Struct({
  /** The thread it goes to; after a hand-over, the parent that took it. */
  threadId: ThreadId,
  messageId: TrimmedNonEmptyString,
  text: Schema.String,
  /** Threads that could not take it, oldest first; the first one lost the waits. */
  via: Schema.optionalKey(Schema.Array(ThreadId)),
  handedOverBecause: Schema.optionalKey(Schema.Literals(["gone", "stopped"])),
  /** When the receiver was seen stopped (its latest stop); the notice is held from then. */
  stoppedSince: Schema.optionalKey(IsoDateTime),
});
export type WaitStoreNotice = typeof WaitStoreNotice.Type;

/**
 * One `signal_send`. A signal meets the open `signal` wait of its name that `to` registered, or is
 * kept until `to` registers one: either order meets once. One signal is kept per receiver and name;
 * another sent meanwhile joins it. A signal never meets a second wait, and the same sender run
 * sending again is the same signal, so a wait registered again later needs a new one.
 */
export const WaitSignal = Schema.Struct({
  /** The thread whose wait it meets; after a hand-over, that wait's first holder (`via[0]`). */
  to: ThreadId,
  name: WaitSignalName,
  from: ThreadId,
  /** The sender's run when it sent. */
  run: TrimmedNonEmptyString.check(Schema.isMaxLength(200)),
  sentAt: IsoDateTime,
  /** `kept` until a wait takes it; `joined`: sent while another of its name was kept. */
  state: Schema.Literals(["kept", "taken", "joined"]),
  /** The wait it met; absent when a registration took it (nothing was stored then). */
  waitId: Schema.optionalKey(WaitId),
  /** When it was taken or joined; it leaves the file `keepEndedHours` later. */
  endedAt: Schema.optionalKey(IsoDateTime),
});
export type WaitSignal = typeof WaitSignal.Type;

/** `<stateDir>/waits.json`. A file with a higher version is neither read nor written. */
export const WaitStoreFile = Schema.Struct({
  version: Schema.Literals([1, WAIT_STORE_VERSION]),
  waits: Schema.Array(WaitRecord),
  notices: Schema.optionalKey(Schema.Array(WaitStoreNotice)),
  signals: Schema.optionalKey(Schema.Array(WaitSignal)),
});
export type WaitStoreFile = typeof WaitStoreFile.Type;

/** Flat on purpose: provider tool schemas must be one object, not a union. */
export const WaitForInput = Schema.Struct({
  kind: WaitKind,
  pr: Schema.optionalKey(
    Schema.Struct({
      /** Needed unless `url` names the pull request. */
      number: Schema.optionalKey(PrNumber),
      repository: Schema.optionalKey(PrRepository),
      /**
       * The pull request's web URL, read as T3's pull request tools read one: it gives the host,
       * so the wait needs no remote in this thread's project.
       */
      url: Schema.optionalKey(
        TrimmedNonEmptyString.check(Schema.isMaxLength(500)).annotate({
          description:
            "The pull request's URL. Gives its host, so no git remote is needed. Use it when this project's remote is not the PR's repository.",
        }),
      ),
      until: Schema.optionalKey(WaitPrUntil),
    }),
  ),
  file: Schema.optionalKey(
    Schema.Struct({ path: FilePath, until: Schema.optionalKey(WaitFileUntil) }),
  ),
  unit: Schema.optionalKey(
    Schema.Struct({
      name: UnitName,
      scope: Schema.optionalKey(WaitUnitScope),
      missing: Schema.optionalKey(WaitUnitMissing),
    }),
  ),
  check: Schema.optionalKey(
    Schema.Struct({
      name: TrimmedNonEmptyString.check(Schema.isMaxLength(40)),
      args: Schema.optionalKey(Schema.Array(CheckArg).check(Schema.isMaxLength(20))),
    }),
  ),
  slot: Schema.optionalKey(Schema.Struct({ account: Schema.optionalKey(SlotAccount) })),
  signal: Schema.optionalKey(WaitSignalSpec),
  timeoutMinutes: Schema.optionalKey(PositiveInt),
  note: Schema.optionalKey(Schema.String.check(Schema.isMaxLength(200))),
});
export type WaitForInput = typeof WaitForInput.Type;

export const WaitForResult = Schema.Union([
  Schema.Struct({
    state: Schema.Literal("waiting"),
    waitId: WaitId,
    deadlineAt: IsoDateTime,
    deduped: Schema.optionalKey(Schema.Boolean),
    next: Schema.String,
  }),
  Schema.Struct({
    state: Schema.Literal("met"),
    outcome: WaitOutcome,
    detail: Schema.String,
    next: Schema.String,
  }),
]);
export type WaitForResult = typeof WaitForResult.Type;

export const WaitListInput = Schema.Struct({
  scope: Schema.optionalKey(Schema.Literals(["thread", "project"])),
  includeEnded: Schema.optionalKey(Schema.Boolean),
});
export type WaitListInput = typeof WaitListInput.Type;

const SlotUse = Schema.Struct({ used: NonNegativeInt, max: Schema.NullOr(NonNegativeInt) });

const SlotAnswer = Schema.Literals(["allow", "refuse"]);

/** One slot decision with what the capacity rule would have answered (`observe` mode). */
export const SlotRuleObservation = Schema.Struct({
  at: IsoDateTime,
  /** The gate's answer, the one that counted. */
  today: SlotAnswer,
  /** The rule's answer and why (`capacityDecision` reasons: fits, budget, elevated, ...). */
  rule: SlotAnswer,
  reason: Schema.String,
  level: Schema.Literals(["ok", "elevated", "severe"]),
  /** MB; `null` when the readings failed. Free can be negative. */
  freeMb: Schema.NullOr(Schema.Int),
  marginMb: Schema.NullOr(NonNegativeInt),
  owedMb: Schema.NullOr(NonNegativeInt),
  costMb: NonNegativeInt,
  /** Agents the rule counted (running, starting, held); `null` when they could not be read. */
  pieces: Schema.NullOr(NonNegativeInt),
  /**
   * `ok`: the reads finished (a file in them may still be unreadable; then `reason` says so).
   * `failed`, `slow` (over the time limit) or `busy` (earlier reads still hang): the rule saw nothing.
   */
  readings: Schema.Literals(["ok", "failed", "slow", "busy"]),
});
export type SlotRuleObservation = typeof SlotRuleObservation.Type;

/** The rule beside the gate, or deciding (`enforce`), since the server started (memory only). */
export const SlotRuleStatus = Schema.Struct({
  mode: Schema.Literals(["observe", "enforce"]),
  /** `enforce`: on the fixed ceilings after an OOM kill or a swap-full reading (and after a start). */
  fallback: Schema.optionalKey(Schema.Boolean),
  last: Schema.NullOr(SlotRuleObservation),
  /** Decisions observed, and how many the rule answered the other way. */
  observed: NonNegativeInt,
  disagreed: NonNegativeInt,
  /** Decisions not observed: too many observations were already waiting. */
  skipped: NonNegativeInt,
});
export type SlotRuleStatus = typeof SlotRuleStatus.Type;

/**
 * Fork (issue 880): one armed pull request the armed PR sweep follows that is not green, as its
 * last sweep judged it. `state` is the judge's reason (`waiting`: not green, not yet a reason).
 * `notGreenMinutes`: how long, at the sweep. `wake`: sent, would be sent (dry mode), held by the
 * cap per head, no thread to send to, or nothing to send.
 */
export const WaitArmedPullRequest = Schema.Struct({
  pullRequest: Schema.String,
  url: Schema.String,
  title: Schema.String,
  head: Schema.String,
  state: Schema.Literals([
    "waiting",
    "blocked",
    "conflict",
    "red",
    "stalled",
    "disarmed",
    "closed",
  ]),
  detail: Schema.String,
  notGreenSince: Schema.NullOr(IsoDateTime),
  notGreenMinutes: Schema.NullOr(NonNegativeInt),
  threadId: Schema.NullOr(ThreadId),
  wake: Schema.Literals(["none", "sent", "would-send", "capped", "no-thread", "retry"]),
});
export type WaitArmedPullRequest = typeof WaitArmedPullRequest.Type;

export const WaitListResult = Schema.Struct({
  enabled: Schema.Boolean,
  /** Set when the store cannot be read, for example a file from a newer build. */
  storeError: Schema.optionalKey(Schema.String),
  waits: Schema.Array(
    Schema.Struct({
      waitId: WaitId,
      threadId: ThreadId,
      kind: WaitKind,
      target: Schema.String,
      state: WaitState,
      outcome: Schema.optionalKey(WaitOutcome),
      createdAt: IsoDateTime,
      deadlineAt: IsoDateTime,
      lastError: Schema.optionalKey(Schema.String),
      via: Schema.optionalKey(Schema.Array(ThreadId)),
    }),
  ),
  checks: Schema.Array(
    Schema.Struct({ name: WaitCheckName, description: Schema.String, maxArgs: NonNegativeInt }),
  ),
  /** The capacity rule beside the slot gate, while agent slots are in `observe` mode. */
  slotRule: Schema.optionalKey(SlotRuleStatus),
  /** Only when agent slots are on. */
  slots: Schema.optionalKey(
    Schema.Struct({
      machine: SlotUse,
      accounts: Schema.Array(Schema.Struct({ id: ProviderInstanceId, ...SlotUse.fields })),
      freeMemoryMb: Schema.NullOr(NonNegativeInt),
    }),
  ),
  /** Fork (issue 880): while the armed PR sweep is on or dry, its last sweep's not-green rows. */
  armedSweep: Schema.optionalKey(
    Schema.Struct({
      mode: Schema.Literals(["dry", "on"]),
      sweptAt: Schema.NullOr(IsoDateTime),
      error: Schema.optionalKey(Schema.String),
      pullRequests: Schema.Array(WaitArmedPullRequest),
    }),
  ),
  /** Fork (issue 1627): what the supervisor would send about this thread (its project's, with scope "project"); dry run, nothing is sent. */
  supervisor: Schema.optionalKey(ForkSupervisorDryRun),
});
export type WaitListResult = typeof WaitListResult.Type;

/** Exactly one of `waitId` and `threadId`; the handler refuses both or neither. */
export const WaitCancelInput = Schema.Struct({
  waitId: Schema.optionalKey(WaitId),
  threadId: Schema.optionalKey(ThreadId),
});
export type WaitCancelInput = typeof WaitCancelInput.Type;

export const WaitCancelResult = Schema.Struct({
  cancelled: Schema.Array(WaitId),
  notCancelled: Schema.Array(Schema.Struct({ waitId: WaitId, state: WaitState })),
});
export type WaitCancelResult = typeof WaitCancelResult.Type;

/** `signal_send`: to the caller's parent unless `threadId` names another thread. */
export const WaitSignalInput = Schema.Struct({
  name: WaitSignalName,
  threadId: Schema.optionalKey(ThreadId),
});
export type WaitSignalInput = typeof WaitSignalInput.Type;

export const WaitSignalResult = Schema.Struct({
  /** `met`: it met that thread's wait (`waitId`); `kept`: no wait yet, the next one takes it. */
  state: Schema.Literals(["met", "kept"]),
  threadId: ThreadId,
  waitId: Schema.optionalKey(WaitId),
  /** This run had sent it already; nothing changed. */
  duplicate: Schema.optionalKey(Schema.Boolean),
});
export type WaitSignalResult = typeof WaitSignalResult.Type;

export const WaitToolFailureCode = Schema.Literals([
  "waits_off",
  "invalid",
  "unknown_check",
  "too_many",
  "not_supported",
  "not_found",
  "store_unavailable",
]);
export type WaitToolFailureCode = typeof WaitToolFailureCode.Type;

export class WaitToolFailure extends Schema.TaggedError<WaitToolFailure>()("WaitToolFailure", {
  code: WaitToolFailureCode,
  message: Schema.String,
}) {}
