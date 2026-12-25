// oxlint-disable effecttsgo/node-builtin-import -- lstat, readlink and owner ids, path by path, which FileSystem does not give.
/**
 * Fork (dynamic slots D8): the slot gate asks the host kit's `heavy facts` (free/v1, FREE.md):
 * root's install on Linux, this user's own on macOS. Its path is judged part by part as
 * `free_contract.py` judges a free script (root's or this user's, no one else may change it).
 */
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";

import type { SlotKitObservation } from "@t3tools/contracts/waitFor";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Clock from "effect/Clock";
import * as Context from "effect/Context";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as ProcessRunner from "../processRunner.ts";
import { FREE_MAX_BYTES, judgeFree } from "./freeAnswer.ts";

/** Where the kit's installer keeps the release in use (fork-kit/heavy/README.md, "Files"). */
const KIT_HEAVY_PATH = "/usr/local/libexec/heavy/current/bin/heavy";

/**
 * The kit this server asks: root's on Linux, this user's own on macOS (no root there: README,
 * "macOS, per user"); none elsewhere. A path with nothing there is "no kit" (tier `none`).
 */
const kitHeavyPath = (platform: string, home: string): string | null =>
  platform === "linux"
    ? KIT_HEAVY_PATH
    : platform === "darwin" && NodePath.isAbsolute(home)
      ? NodePath.join(home, ".local", "libexec", "heavy", "current", "bin", "heavy")
      : null;
/** heavy's own callers give `heavy facts` this long (fork-kit/heavy/README.md, "Facts"). */
const KIT_FACTS_TIMEOUT = Duration.seconds(5);

export type KitAnswer =
  /** No kit here: the gate's own rule alone decides, as before. */
  | { readonly type: "absent" }
  | { readonly type: "free" }
  /** `said`: the reason and the kit's own numbers, for the observe log. */
  | { readonly type: "busy"; readonly reason: string; readonly said?: SlotKitObservation }
  /** A kit that gave no answer (unsafe path, timeout, a broken answer): the gate's rule decides. */
  | { readonly type: "unavailable"; readonly reason: string };

export interface KitAsk {
  /** The capacity kind of the start (`agent-writer`, `agent-light`, ...). */
  readonly kind: string;
  /** What the gate counts that the kit cannot see yet (this start and the starts before it, MB). */
  readonly mb: number;
}

/**
 * What the kit's `heavy facts` answers say beyond one ask, for a slot filler on another machine.
 * `tier`: the capacity rule's tier there (`full`, `machine`, or `basic`, where t3-capacity never
 * says OK); `none` with no kit; `unknown` when no answer says it (a kit not run, broken or older).
 */
export interface KitReading {
  readonly costs: Readonly<Record<string, number>>;
  readonly tier: string;
}

const NO_KIT: KitReading = { costs: {}, tier: "none" };

export class KitFacts extends Context.Service<
  KitFacts,
  {
    readonly ask: (input: KitAsk) => Effect.Effect<KitAnswer>;
    /** Each kind's learned cost per start and the kit's tier (`readKit`). */
    readonly reading: (kinds: ReadonlyArray<string>) => Effect.Effect<KitReading>;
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

/** `heavy facts --kind K --mb MB` from the kit at `heavyPath`, judged; never fails. */
export const askKit = Effect.fn("KitFacts.askKit")(function* (
  heavyPath: string,
  uid: number,
  input: KitAsk,
) {
  const resolved = yield* Effect.promise(() => resolveTrusted(heavyPath, uid));
  if (resolved.type === "missing") return { type: "absent" } satisfies KitAnswer;
  if (resolved.type === "unsafe") {
    return { type: "unavailable", reason: `not run: ${resolved.reason}` } satisfies KitAnswer;
  }
  const runner = yield* ProcessRunner.ProcessRunner;
  const mb = Math.min(9_999_999, Math.max(0, Math.ceil(input.mb)));
  const result = yield* runner
    .run({
      // The file it leads to, judged above, so a link changed since is not followed.
      command: resolved.path,
      args: ["facts", "--kind", input.kind, "--mb", String(mb)],
      cwd: "/",
      timeout: KIT_FACTS_TIMEOUT,
      timeoutBehavior: "timedOutResult",
      // One byte past the limit, so a cut answer is one that was too long.
      maxOutputBytes: FREE_MAX_BYTES + 1,
      outputMode: "truncate",
    })
    .pipe(Effect.result);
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
  switch (judged.verdict) {
    case "free":
      return { type: "free" } satisfies KitAnswer;
    case "busy":
      return {
        type: "busy",
        reason: judged.reason,
        said: kitSaid(judged.reason, judged.facts),
      } satisfies KitAnswer;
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
export const kitSaid = (
  reason: string,
  facts: Readonly<Record<string, unknown>>,
): SlotKitObservation => {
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
}

const factsOf = (stdout: string): KindFacts => {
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
  const memory = answer.memory;
  const mb =
    typeof memory === "object" && memory !== null && !Array.isArray(memory)
      ? (memory as Record<string, unknown>).costMb
      : undefined;
  return {
    ...(typeof mb === "number" && Number.isInteger(mb) && mb > 0 ? { cost: mb } : {}),
    ...(typeof answer.tier === "string" && /^[a-z]{1,16}$/u.test(answer.tier)
      ? { tier: answer.tier }
      : {}),
  };
};

/**
 * Fork: the kit's learned cost per start of each kind, from `heavy facts --kind K` (the
 * slot filler reads this machine's the same way), and the tier those answers name, so a filler on
 * another machine can place by them. A kind whose answer is missing, slow, cut or not a whole cost
 * is left out; never fails.
 */
export const readKit = Effect.fn("KitFacts.readKit")(function* (
  heavyPath: string,
  uid: number,
  kinds: ReadonlyArray<string>,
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
          out.timedOut || out.stdoutTruncated || out.stdoutInvalidUtf8 ? {} : factsOf(out.stdout),
        ),
        Effect.orElseSucceed((): KindFacts => ({})),
        Effect.map((facts) => [kind, facts] as const),
      );
  const answers = yield* Effect.forEach(kinds, one, { concurrency: "unbounded" });
  return {
    costs: Object.fromEntries(
      answers.flatMap(([kind, { cost }]) => (cost === undefined ? [] : [[kind, cost] as const])),
    ),
    tier: answers.find(([, { tier }]) => tier !== undefined)?.[1].tier ?? "unknown",
  } satisfies KitReading;
});

/** The kit at `heavyPath` (tests give their own); `uid`: the user this server runs as. */
const layerAt = (heavyPath: string, uid: number) =>
  Layer.effect(
    KitFacts,
    Effect.gen(function* () {
      const runner = yield* ProcessRunner.ProcessRunner;
      return KitFacts.of({
        ask: Effect.fn("KitFacts.ask")(function* (input: KitAsk) {
          return yield* askKit(heavyPath, uid, input).pipe(
            Effect.provideService(ProcessRunner.ProcessRunner, runner),
          );
        }),
        reading: Effect.fn("KitFacts.reading")(function* (kinds: ReadonlyArray<string>) {
          return yield* readKit(heavyPath, uid, kinds).pipe(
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
    const heavyPath = kitHeavyPath(platform, yield* HostProcess.HomeDirectory);
    return heavyPath !== null && uid !== undefined
      ? layerAt(heavyPath, uid).pipe(Layer.provide(ProcessRunner.layer))
      : Layer.succeed(
          KitFacts,
          KitFacts.of({
            ask: Effect.fn("KitFacts.absent")(function* () {
              return yield* Effect.succeed({ type: "absent" } satisfies KitAnswer);
            }),
            reading: Effect.fn("KitFacts.noKit")(function* () {
              return yield* Effect.succeed(NO_KIT);
            }),
          }),
        );
  }),
);
