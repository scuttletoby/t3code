// oxlint-disable effecttsgo/node-builtin-import -- lstat, readlink and owner ids, path by path, which FileSystem does not give.
/**
 * Fork (dynamic slots D8): the slot gate asks the host kit's `heavy facts` (free/v1, FREE.md):
 * root's install on Linux, this user's own on macOS. Its path is judged part by part as
 * `free_contract.py` judges a free script (root's or this user's, no one else may change it).
 */
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";

import type { SlotKitObservation } from "@t3tools/contracts/waitFor";
import { type AgentGrowthPoint, CAPACITY_RULE } from "@t3tools/shared/capacityRule";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Clock from "effect/Clock";
import * as Context from "effect/Context";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as ServerConfig from "../config.ts";
import * as ProcessRunner from "../processRunner.ts";
import { FREE_MAX_BYTES, judgeFree } from "./freeAnswer.ts";
import {
  bookingFolder,
  type KitBooking,
  type KitBookingPlaces,
  writeBookings,
} from "./kitBookings.ts";

/** Where the kit's installer keeps the release in use (fork-kit/heavy/README.md, "Files"). */
const KIT_HEAVY_PATH = "/usr/local/libexec/heavy/current/bin/heavy";

/**
 * The kit this server asks: root's on Linux, this user's own on macOS (no root there: README,
 * "macOS, per user"); no path elsewhere. A path with nothing there is "no kit" (tier `none`).
 */
const kitHeavyPath = (platform: string, home: string): string | null =>
  platform === "linux"
    ? KIT_HEAVY_PATH
    : platform === "darwin" && NodePath.isAbsolute(home)
      ? NodePath.join(home, ".local", "libexec", "heavy", "current", "bin", "heavy")
      : null;
/** heavy's own callers give `heavy facts` this long (fork-kit/heavy/README.md, "Facts"). */
const KIT_FACTS_TIMEOUT = Duration.seconds(5);
/** A home that hangs holds no decision of the gate for longer. */
const KIT_BOOK_TIMEOUT = Duration.seconds(2);

export type KitAnswer =
  /** No kit here: the gate's own rule alone decides, as before. */
  | { readonly type: "absent" }
  /** `fits`: how many more of the asked kind the kit admits, the pending ones not taken off. */
  | { readonly type: "free"; readonly fits?: number }
  /** `said`: the reason and the kit's own numbers, for the observe log. */
  | {
      readonly type: "busy";
      readonly reason: string;
      readonly said?: SlotKitObservation;
      /**
       * Only when the budget alone refused, at level ok: the MB free once everything but the asked
       * start is paid (the pending ones too). Negative: what is counted already does not fit.
       */
      readonly spareMb?: number;
    }
  /** A kit that gave no answer (unsafe path, timeout, a broken answer): the gate's rule decides. */
  | { readonly type: "unavailable"; readonly reason: string };

/** Starts of one kind the gate counts that the kit cannot see yet (they run nowhere yet). */
export interface KitPending {
  readonly kind: string;
  readonly count: number;
  /** What one of them costs (MB), for a kit that cannot price them itself (`KitForm`). */
  readonly mb: number;
}

export interface KitAsk {
  /** The capacity kind of the start (`agent-writer`, `agent-light`, ...). */
  readonly kind: string;
  /** What this start costs (MB): the asked piece's own declared size. */
  readonly mb: number;
  /** The gate's starts before it that the kit cannot see yet (none: absent or empty). */
  readonly pending?: ReadonlyArray<KitPending>;
  /** The thread whose own booking (`book`) is not held back from this ask. */
  readonly bookedFor?: string;
}

/**
 * What the kit in use accepts, learned from its answers (`"accepts"`): `pending` once one said
 * `--pending`. Until then, and after an answer without it (an older kit), pending starts go as one
 * sum in `--mb`, the form every kit reads. A restart forgets it: its first ask uses that form.
 */
export interface KitForm {
  pending: boolean;
}

/** `--pending`'s limits in the kit (`heavy_facts.PENDING_KINDS`, `PENDING_MAX`): past them, `--mb`. */
const PENDING_KINDS = 16;
const PENDING_MAX = 999;
/** The kit's own kind names (`heavy_facts.KIND_RE`). */
const KIND_NAME = /^(?=.{1,60}$)[a-z0-9][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*$/u;
/** The usage line an older kit prints when it does not know an option (exit 2). */
const KIT_USAGE = /^usage: heavy facts/u;

/** Whether a kit's answer says it accepts `--pending` (`"accepts": ["pending", ...]`). */
const acceptsPending = (facts: Readonly<Record<string, unknown>>): boolean =>
  Array.isArray(facts.accepts) && facts.accepts.includes("pending");

/**
 * What `heavy facts` says beyond one ask, for a filler elsewhere. `tier`: the capacity rule's (`full`,
 * `machine`, `macos`, or `basic`: never OK); `windows`: no kit by design, free memory alone decides;
 * `none`: the kit is missing; `unknown`: no answer says it (a kit not run, broken or older).
 */
export interface KitReading {
  readonly costs: Readonly<Record<string, number>>;
  readonly tier: string;
  /**
   * What the kit measured all agents to grow together (`agentGrowth.byAgents`), only while it decides
   * by it (`heavy.capacity.mode` `real`); absent: an older kit, another mode, or none measured yet.
   */
  readonly agentGrowth?: ReadonlyArray<AgentGrowthPoint>;
  /** The same, by how many of them were starting (`agentGrowth.byStarting`); never without `agentGrowth`. */
  readonly startGrowth?: ReadonlyArray<AgentGrowthPoint>;
}

const NO_KIT: KitReading = { costs: {}, tier: "none" };
const WINDOWS: KitReading = { costs: {}, tier: "windows" };

/** The reading of a system no kit exists for: constant, so known before any read; else null. */
export const fixedReading = (platform: string): KitReading | null =>
  platform === "win32" ? WINDOWS : null;

export class KitFacts extends Context.Service<
  KitFacts,
  {
    readonly ask: (input: KitAsk) => Effect.Effect<KitAnswer>;
    /** Each kind's learned cost per start and the kit's tier (`readKit`). */
    readonly reading: (kinds: ReadonlyArray<string>) => Effect.Effect<KitReading>;
    /**
     * Makes this server's bookings on the host exactly these (`kitBookings.ts`), so heavy's queue
     * and every other start leave that memory alone. False: not booked. Absent where the gate is
     * the only one that starts work by the rule: no kit, or macOS (no heavy queue there).
     */
    readonly book?: (bookings: ReadonlyArray<KitBooking>) => Effect.Effect<boolean>;
  }
>()("t3/slots/KitFacts") {}

const isMissing = (error: unknown) =>
  typeof error === "object" &&
  error !== null &&
  "code" in error &&
  (error.code === "ENOENT" || error.code === "ENOTDIR");

const STICKY = 0o1000;

/** Why the folder (or file) at `path` may not be trusted to hold what is run, or null. */
const untrusted = (
  path: string,
  stat: { uid: number; mode: number },
  uid: number,
  dir: boolean,
) => {
  if (stat.uid !== 0 && stat.uid !== uid) return `${path} belongs to uid ${stat.uid}`;
  if ((stat.mode & 0o022) !== 0 && !(dir && (stat.mode & STICKY) !== 0)) {
    return `${path} may be changed by others`;
  }
  return null;
};

type Resolved =
  | { readonly type: "file"; readonly path: string }
  | { readonly type: "missing" }
  | { readonly type: "unsafe"; readonly reason: string };

/**
 * The file `command` (absolute) leads to, its path as written followed one part at a time (the
 * port of `free_contract.resolve` and `unsafe`): folders, links and the file are judged.
 */
const resolveTrusted = async (command: string, uid: number): Promise<Resolved> => {
  const parts = command.split("/").slice(1);
  let path = "/";
  let links = 0;
  let name = "";
  try {
    while (parts.length > 0) {
      name = parts.shift()!;
      if (name === "" || name === ".") continue;
      if (name === "..") {
        path = NodePath.dirname(path);
        continue;
      }
      const why = untrusted(path, await NodeFSP.stat(path), uid, true);
      if (why !== null) return { type: "unsafe", reason: why };
      const here = NodePath.join(path, name);
      const stat = await NodeFSP.lstat(here);
      if (!stat.isSymbolicLink()) {
        path = here;
        continue;
      }
      if (stat.uid !== 0 && stat.uid !== uid) {
        return { type: "unsafe", reason: `${here} is a link of uid ${stat.uid}` };
      }
      links += 1;
      if (links > 40) return { type: "unsafe", reason: `${command}: too many levels of links` };
      const target = await NodeFSP.readlink(here);
      parts.unshift(...target.split("/"));
      if (target.startsWith("/")) path = "/";
    }
    const stat = await NodeFSP.stat(path);
    if (!stat.isFile() || (stat.mode & 0o111) === 0) {
      return { type: "unsafe", reason: `${path} is not an executable file` };
    }
    const why = untrusted(path, stat, uid, false);
    return why === null ? { type: "file", path } : { type: "unsafe", reason: why };
  } catch (error) {
    if (isMissing(error)) return { type: "missing" };
    const code =
      typeof error === "object" && error !== null && "code" in error ? String(error.code) : "error";
    return { type: "unsafe", reason: `${NodePath.join(path, name)}: ${code}` };
  }
};

/** The kit's reason when its memory budget refused (`<kind>: budget (...)`), not the level or a ceiling. */
const BUDGET_REASON = /^[^:\s]+: budget \(/u;
/** Whole MB for `--mb`, never above the rule's largest machine (a larger one reads as a unit slip). */
const wholeAskMb = (mb: number) =>
  Math.min(CAPACITY_RULE.readingBounds.maxTotalMb, Math.max(0, Math.ceil(mb)));

/**
 * `heavy facts --kind K --mb MB [--pending KIND=N,...] --fresh` from the kit at `heavyPath`, judged;
 * never fails. `--fresh`: the kit reads now, never from its 5 s cache, so an agent whose scope the
 * gate has read is in the answer and is never also pending. `form` (`KitForm`) picks `--pending` or one `--mb` sum; a kit that refuses `--pending` (an
 * older one put back) is asked again at once by sum, so no pending start goes uncounted.
 */
export const askKit = Effect.fn("KitFacts.askKit")(function* (
  heavyPath: string,
  uid: number,
  input: KitAsk,
  form: KitForm = { pending: false },
  /** The folder it is asked from (`bookingFolder` for a start whose memory is booked). */
  cwd = "/",
) {
  const resolved = yield* Effect.promise(() => resolveTrusted(heavyPath, uid));
  if (resolved.type === "missing") return { type: "absent" } satisfies KitAnswer;
  if (resolved.type === "unsafe") {
    return { type: "unavailable", reason: `not run: ${resolved.reason}` } satisfies KitAnswer;
  }
  const runner = yield* ProcessRunner.ProcessRunner;
  const pending = (input.pending ?? []).filter((entry) => entry.count > 0);
  const summed = [
    "facts",
    "--kind",
    input.kind,
    "--mb",
    String(wholeAskMb(pending.reduce((sum, entry) => sum + entry.count * entry.mb, input.mb))),
    "--fresh",
  ];
  const byKind =
    pending.length > 0 &&
    pending.length <= PENDING_KINDS &&
    new Set(pending.map((entry) => entry.kind)).size === pending.length &&
    pending.every(
      (entry) =>
        KIND_NAME.test(entry.kind) &&
        Number.isSafeInteger(entry.count) &&
        entry.count <= PENDING_MAX,
    )
      ? [
          "facts",
          "--kind",
          input.kind,
          "--mb",
          String(wholeAskMb(input.mb)),
          "--pending",
          pending.map((entry) => `${entry.kind}=${entry.count}`).join(","),
          "--fresh",
        ]
      : null;
  /** The pending starts' part of the ask when it goes as one sum: inside its cost, not owed. */
  let pendingInCostMb = 0;
  const run = (args: ReadonlyArray<string>) => {
    pendingInCostMb =
      args === summed ? pending.reduce((sum, entry) => sum + entry.count * entry.mb, 0) : 0;
    return runner
      .run({
        // The file it leads to, judged above, so a link changed since is not followed.
        command: resolved.path,
        args: [...args],
        cwd,
        timeout: KIT_FACTS_TIMEOUT,
        timeoutBehavior: "timedOutResult",
        // One byte past the limit, so a cut answer is one that was too long.
        maxOutputBytes: FREE_MAX_BYTES + 1,
        outputMode: "truncate",
      })
      .pipe(Effect.result);
  };
  let result = yield* run(form.pending && byKind !== null ? byKind : summed);
  if (
    form.pending &&
    byKind !== null &&
    result._tag === "Success" &&
    result.success.code === 2 &&
    KIT_USAGE.test(result.success.stderr.trim())
  ) {
    form.pending = false;
    result = yield* run(summed);
  }
  if (result._tag === "Failure") {
    return {
      type: "unavailable",
      reason: `heavy facts could not run (${result.failure._tag})`,
    } satisfies KitAnswer;
  }
  const { code, stdout, stderr, stdoutTruncated, stdoutInvalidUtf8, timedOut } = result.success;
  if (timedOut) {
    return {
      type: "unavailable",
      reason: `heavy facts did not answer within ${Duration.toSeconds(KIT_FACTS_TIMEOUT)} seconds`,
    } satisfies KitAnswer;
  }
  if (stdoutTruncated) {
    return {
      type: "unavailable",
      reason: `heavy facts: more than ${FREE_MAX_BYTES} bytes on stdout`,
    } satisfies KitAnswer;
  }
  if (stdoutInvalidUtf8) {
    return { type: "unavailable", reason: "heavy facts: stdout is not JSON" } satisfies KitAnswer;
  }
  const nowMs = yield* Clock.currentTimeMillis;
  const judged = judgeFree(code, stdout, nowMs);
  if (judged.verdict !== "unavailable") form.pending = acceptsPending(judged.facts);
  switch (judged.verdict) {
    case "free": {
      const fits = count(objectAt(judged.facts, "fits")?.[input.kind]);
      return { type: "free", ...(fits === null ? {} : { fits }) } satisfies KitAnswer;
    }
    case "busy": {
      const said = kitSaid(judged.reason, judged.facts);
      const budgetOnly = BUDGET_REASON.test(judged.reason) && said.level === "ok";
      const freeMb = said.freeMb ?? null;
      return {
        type: "busy",
        reason: judged.reason,
        said,
        ...(budgetOnly && freeMb !== null ? { spareMb: Math.floor(freeMb - pendingInCostMb) } : {}),
      } satisfies KitAnswer;
    }
    default: {
      const said = stderr.trim().split(/\r?\n/u)[0]?.slice(0, 200);
      return {
        type: "unavailable",
        reason: `heavy facts: ${judged.reason}${said === undefined || said === "" ? "" : ` (${said})`}`,
      } satisfies KitAnswer;
    }
  }
});

const objectAt = (value: unknown, key: string): Readonly<Record<string, unknown>> | null => {
  const inner =
    typeof value === "object" && value !== null ? (value as Record<string, unknown>)[key] : null;
  return typeof inner === "object" && inner !== null && !Array.isArray(inner)
    ? (inner as Record<string, unknown>)
    : null;
};
const wholeMb = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) ? Math.round(value) : null;
const count = (value: unknown): number | null =>
  Number.isSafeInteger(value) && (value as number) >= 0 ? (value as number) : null;

/**
 * A busy answer's reason and the kit's own numbers (free/v1 `memory` and `queue`), so a refusal
 * can be explained later. A number it does not give (an older kit) is `null`.
 */
const kitSaid = (reason: string, facts: Readonly<Record<string, unknown>>): SlotKitObservation => {
  const memory = objectAt(facts, "memory");
  const queue = objectAt(facts, "queue");
  return {
    detail: reason,
    availableMb: wholeMb(memory?.availableMb),
    marginMb: wholeMb(memory?.marginMb),
    owedMb: wholeMb(memory?.owedMb),
    holdMb: wholeMb(memory?.holdMb),
    costMb: wholeMb(memory?.costMb),
    freeMb: wholeMb(memory?.freeMb),
    level: typeof facts.level === "string" ? facts.level.slice(0, 20) : null,
    jobs: count(queue?.running),
    waiting: count(queue?.waiting),
    agents: count(queue?.agents),
  };
};

/**
 * The learned cost per start in one `heavy facts --kind K` answer (`memory.costMb`: what that kind's
 * last runs used, its start cost until it has runs), when it is a whole number above 0; else none.
 * Its exit code does not matter: heavy exits 75 when the kind does not fit now, with the same answer.
 */
interface KindFacts {
  readonly cost?: number;
  readonly tier?: string;
  /** Whether the answer says it accepts `--pending` (absent: no answer object). */
  readonly accepts?: boolean;
  readonly growth?: Pick<KitReading, "agentGrowth" | "startGrowth">;
}

/** The kit's measured points when each is whole and both numbers rise; else null (today's rule). */
const growthPoints = (value: unknown): ReadonlyArray<AgentGrowthPoint> | null => {
  if (!Array.isArray(value) || value.length === 0) return null;
  const points: Array<AgentGrowthPoint> = [];
  for (const entry of value as Array<unknown>) {
    const { agents, mb } = (entry ?? {}) as Record<string, unknown>;
    // The kit explicitly disabled shared growth. A missing curve would restore per-agent debts.
    if (value.length === 1 && agents === 1 && mb === 0) return [{ agents, mb }];
    const last = points.at(-1) ?? { agents: 0, mb: 0 };
    const rises = (next: unknown, from: number): next is number =>
      Number.isSafeInteger(next) && (next as number) > from;
    if (!rises(agents, last.agents) || !rises(mb, last.mb)) return null;
    points.push({ agents, mb });
  }
  return points;
};

const factsOf = (stdout: string, kind: string): KindFacts => {
  let parsed: unknown;
  try {
    parsed = JSON.parse(stdout);
  } catch {
    return {};
  }
  const answer =
    typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  const said = objectAt(answer, "agentGrowth");
  const growth = said?.mode === "real" ? growthPoints(said.byAgents) : null;
  const starts = growth === null ? null : growthPoints(said?.byStarting);
  const memory = objectAt(answer, "memory");
  const mb = memory?.costMb;
  const costLearned = memory?.costLearned;
  const startMb = Object.hasOwn(CAPACITY_RULE.kinds, kind)
    ? CAPACITY_RULE.kinds[kind]?.startMb
    : undefined;
  // A cold start price from the kit must not replace a cost T3 has learned: trust `costLearned`
  // when the kit reports it, and for older kits without it only accept a cost that moved off startMb.
  const learned =
    typeof costLearned === "boolean"
      ? costLearned
      : typeof mb === "number" && startMb !== undefined && mb !== startMb;
  return {
    ...(typeof mb === "number" && Number.isInteger(mb) && mb > 0 && learned ? { cost: mb } : {}),
    ...(typeof answer.tier === "string" && /^[a-z]{1,16}$/u.test(answer.tier)
      ? { tier: answer.tier }
      : {}),
    ...(typeof answer.v === "number" ? { accepts: acceptsPending(answer) } : {}),
    ...(growth === null
      ? {}
      : { growth: { agentGrowth: growth, ...(starts === null ? {} : { startGrowth: starts }) } }),
  };
};

/**
 * Fork: the kit's learned cost per start of each kind, from `heavy facts --kind K` (the
 * slot filler reads this machine's the same way), and the tier those answers name, so a filler on
 * another machine can place by them. A kind whose answer is missing, slow, cut, unlearned or not a
 * whole cost is left out; never fails.
 */
export const readKit = Effect.fn("KitFacts.readKit")(function* (
  heavyPath: string,
  uid: number,
  kinds: ReadonlyArray<string>,
  form: KitForm = { pending: false },
) {
  const resolved = yield* Effect.promise(() => resolveTrusted(heavyPath, uid));
  if (resolved.type === "missing") return NO_KIT;
  if (resolved.type === "unsafe") return { costs: {}, tier: "unknown" } satisfies KitReading;
  const runner = yield* ProcessRunner.ProcessRunner;
  const one = (kind: string) =>
    runner
      .run({
        command: resolved.path,
        args: ["facts", "--kind", kind],
        cwd: "/",
        timeout: KIT_FACTS_TIMEOUT,
        timeoutBehavior: "timedOutResult",
        maxOutputBytes: FREE_MAX_BYTES + 1,
        outputMode: "truncate",
      })
      .pipe(
        Effect.map((out): KindFacts =>
          out.timedOut || out.stdoutTruncated || out.stdoutInvalidUtf8
            ? {}
            : factsOf(out.stdout, kind),
        ),
        Effect.orElseSucceed((): KindFacts => ({})),
        Effect.map((facts) => [kind, facts] as const),
      );
  const answers = yield* Effect.forEach(kinds, one, { concurrency: "unbounded" });
  // What this kit accepts, from the answers that are answers (none: as it was).
  const said = answers.flatMap(([, { accepts }]) => (accepts === undefined ? [] : [accepts]));
  if (said.length > 0) form.pending = said.every(Boolean);
  // Every kind's answer names the same measurement; one without it (the setting just changed): none.
  const growth = answers.every(([, facts]) => facts.tier === undefined || facts.growth)
    ? answers.find(([, facts]) => facts.growth)?.[1].growth
    : undefined;
  return {
    costs: Object.fromEntries(
      answers.flatMap(([kind, { cost }]) => (cost === undefined ? [] : [[kind, cost] as const])),
    ),
    tier: answers.find(([, { tier }]) => tier !== undefined)?.[1].tier ?? "unknown",
    ...growth,
  } satisfies KitReading;
});

/**
 * The kit at `heavyPath` (tests give their own); `uid`: the user this server runs as; `places`:
 * where its bookings go, `null` where none are made.
 */
export const layerAt = (heavyPath: string, uid: number, places: KitBookingPlaces | null) =>
  Layer.effect(
    KitFacts,
    Effect.gen(function* () {
      const runner = yield* ProcessRunner.ProcessRunner;
      /** One kit path, one form: learned from every answer it gives here (ask or reading). */
      const form: KitForm = { pending: false };
      /** The folder an ask is made from; one that is not there (nothing booked) would fail the ask. */
      const askedFrom = async (holder: string | undefined) => {
        if (holder === undefined || places === null) return "/";
        const folder = bookingFolder(places, holder);
        return (await NodeFSP.stat(folder).catch(() => null))?.isDirectory() === true
          ? folder
          : "/";
      };
      const book =
        places === null
          ? {}
          : {
              book: Effect.fn("KitFacts.book")(function* (bookings: ReadonlyArray<KitBooking>) {
                const problem = yield* Effect.promise(async () => {
                  // No kit: nobody reads them, so a host without one gets no file.
                  const found = await resolveTrusted(heavyPath, uid);
                  if (found.type !== "file" && bookings.length > 0) return "no kit";
                  return writeBookings(places, bookings).then(
                    (written) => (written ? null : "a space in the state folder's path"),
                    (error: unknown) => String(error),
                  );
                }).pipe(
                  Effect.timeoutOrElse({
                    duration: KIT_BOOK_TIMEOUT,
                    orElse: () => Effect.succeed("no answer in time"),
                  }),
                );
                if (problem !== null && problem !== "no kit") {
                  yield* Effect.logWarning(
                    "agent slots: a held slot could not be booked on this host; other jobs may take its memory",
                    { problem },
                  );
                }
                return problem === null;
              }),
            };
      return KitFacts.of({
        ...book,
        ask: Effect.fn("KitFacts.ask")(function* (input: KitAsk) {
          const cwd = yield* Effect.promise(() => askedFrom(input.bookedFor));
          return yield* askKit(heavyPath, uid, input, form, cwd).pipe(
            Effect.provideService(ProcessRunner.ProcessRunner, runner),
          );
        }),
        reading: Effect.fn("KitFacts.reading")(function* (kinds: ReadonlyArray<string>) {
          return yield* readKit(heavyPath, uid, kinds, form).pipe(
            Effect.provideService(ProcessRunner.ProcessRunner, runner),
          );
        }),
      });
    }),
  );

/** The server's: the installed kit (`kitHeavyPath`); elsewhere no kit (every ask is `absent`). */
export const layer = Layer.unwrap(
  Effect.gen(function* () {
    const platform = yield* HostProcess.Platform;
    const uid = yield* HostProcess.UserId;
    const home = yield* HostProcess.HomeDirectory;
    const heavyPath = kitHeavyPath(platform, home);
    const { stateDir } = yield* ServerConfig.ServerConfig;
    // `heavy_facts.reserve_dir`: the kit reads its caller's.
    const named = (yield* HostProcess.Environment).T3_CAPACITY_RESERVE_DIR;
    const places =
      platform === "linux"
        ? {
            reserveDir:
              named !== undefined && named !== ""
                ? named
                : NodePath.join(home, ".config", "t3-capacity", "reserve.d"),
            stateDir,
          }
        : null;
    return heavyPath !== null && uid !== undefined
      ? layerAt(heavyPath, uid, places).pipe(Layer.provide(ProcessRunner.layer))
      : Layer.succeed(
          KitFacts,
          KitFacts.of({
            ask: Effect.fn("KitFacts.absent")(function* () {
              return yield* Effect.succeed({ type: "absent" } satisfies KitAnswer);
            }),
            reading: Effect.fn("KitFacts.noKit")(function* () {
              return yield* Effect.succeed(fixedReading(platform) ?? NO_KIT);
            }),
          }),
        );
  }),
);
