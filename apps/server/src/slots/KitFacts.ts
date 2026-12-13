// oxlint-disable effecttsgo/node-builtin-import -- lstat, readlink and owner ids, path by path, which FileSystem does not give.
/**
 * Fork (dynamic slots D8): the slot gate asks the host kit's `heavy facts` (free/v1, FREE.md), which
 * sees heavy's jobs, reservations and other users' work. Linux only; its path is judged part by part
 * as `free_contract.py` judges a free script (root's or this user's, no one else may change it).
 */
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";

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
/** heavy's own callers give `heavy facts` this long (fork-kit/heavy/README.md, "Facts"). */
const KIT_FACTS_TIMEOUT = Duration.seconds(5);

export type KitAnswer =
  /** No kit here: the gate's own rule alone decides, as before. */
  | { readonly type: "absent" }
  | { readonly type: "free" }
  | { readonly type: "busy"; readonly reason: string }
  /** A kit that gave no answer (unsafe path, timeout, a broken answer): the gate's rule decides. */
  | { readonly type: "unavailable"; readonly reason: string };

export interface KitAsk {
  /** The capacity kind of the start (`agent-writer`, `agent-light`, ...). */
  readonly kind: string;
  /** What the gate counts that the kit cannot see yet (this start and the starts before it, MB). */
  readonly mb: number;
}

/** Where the kit is, for the work panel's capacity; nothing is run to find it. */
export type KitLocation =
  /** `path`: where the server looks; null where it looks for none (not Linux). */
  | { readonly type: "absent"; readonly path: string | null }
  | { readonly type: "present"; readonly path: string }
  /** Found, but never run: a part of its path someone else could change (`reason`). */
  | { readonly type: "unsafe"; readonly path: string; readonly reason: string };

export class KitFacts extends Context.Service<
  KitFacts,
  {
    readonly ask: (input: KitAsk) => Effect.Effect<KitAnswer>;
    readonly locate: Effect.Effect<KitLocation>;
    /** Each kind's learned cost per start (`readKitCosts`); a kind the kit cannot say is left out. */
    readonly costs: (
      kinds: ReadonlyArray<string>,
    ) => Effect.Effect<Readonly<Record<string, number>>>;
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
      return { type: "busy", reason: judged.reason } satisfies KitAnswer;
    default: {
      const said = stderr.trim().split(/\r?\n/u)[0]?.slice(0, 200);
      return {
        type: "unavailable",
        reason: `heavy facts: ${judged.reason}${said === undefined || said === "" ? "" : ` (${said})`}`,
      } satisfies KitAnswer;
    }
  }
});

/**
 * The learned cost per start in one `heavy facts --kind K` answer (`memory.costMb`: what that kind's
 * last runs used, its start cost until it has runs), when it is a whole number above 0; else none.
 * Its exit code does not matter: heavy exits 75 when the kind does not fit now, with the same answer.
 */
const costOf = (stdout: string): number | undefined => {
  let parsed: unknown;
  try {
    parsed = JSON.parse(stdout);
  } catch {
    return undefined;
  }
  const memory =
    typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>).memory
      : undefined;
  const mb =
    typeof memory === "object" && memory !== null && !Array.isArray(memory)
      ? (memory as Record<string, unknown>).costMb
      : undefined;
  return typeof mb === "number" && Number.isInteger(mb) && mb > 0 ? mb : undefined;
};

/**
 * Fork: the kit's learned cost per start of each kind, from `heavy facts --kind K` (the
 * slot filler reads this machine's the same way), so a filler on another machine can place by them.
 * A kind whose answer is missing, slow, cut or not a whole cost is left out; never fails.
 */
export const readKitCosts = Effect.fn("KitFacts.readKitCosts")(function* (
  heavyPath: string,
  uid: number,
  kinds: ReadonlyArray<string>,
) {
  const resolved = yield* Effect.promise(() => resolveTrusted(heavyPath, uid));
  if (resolved.type !== "file") return {};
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
        Effect.map((out) =>
          out.timedOut || out.stdoutTruncated || out.stdoutInvalidUtf8
            ? undefined
            : costOf(out.stdout),
        ),
        Effect.orElseSucceed(() => undefined),
        Effect.map((mb) => [kind, mb] as const),
      );
  const answers = yield* Effect.forEach(kinds, one, { concurrency: "unbounded" });
  return Object.fromEntries(
    answers.flatMap(([kind, mb]) => (mb === undefined ? [] : [[kind, mb] as const])),
  ) as Readonly<Record<string, number>>;
});

/** Where the kit at `heavyPath` is, its path judged as an ask judges it; never runs it. */
export const locateKit = (heavyPath: string, uid: number): Effect.Effect<KitLocation> =>
  Effect.promise(() => resolveTrusted(heavyPath, uid)).pipe(
    Effect.map((resolved): KitLocation => {
      switch (resolved.type) {
        case "missing":
          return { type: "absent", path: heavyPath };
        case "unsafe":
          return { type: "unsafe", path: heavyPath, reason: resolved.reason };
        default:
          return { type: "present", path: heavyPath };
      }
    }),
  );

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
        locate: Effect.suspend(() => locateKit(heavyPath, uid)),
        costs: Effect.fn("KitFacts.costs")(function* (kinds: ReadonlyArray<string>) {
          return yield* readKitCosts(heavyPath, uid, kinds).pipe(
            Effect.provideService(ProcessRunner.ProcessRunner, runner),
          );
        }),
      });
    }),
  );

/** The server's: the installed kit on Linux; elsewhere no kit (every ask is `absent`). */
export const layer = Layer.unwrap(
  Effect.gen(function* () {
    const platform = yield* HostProcess.Platform;
    const uid = yield* HostProcess.UserId;
    return platform === "linux" && uid !== undefined
      ? layerAt(KIT_HEAVY_PATH, uid).pipe(Layer.provide(ProcessRunner.layer))
      : Layer.succeed(
          KitFacts,
          KitFacts.of({
            ask: Effect.fn("KitFacts.absent")(function* () {
              return yield* Effect.succeed({ type: "absent" } satisfies KitAnswer);
            }),
            locate: Effect.succeed({ type: "absent", path: null } satisfies KitLocation),
            costs: Effect.fn("KitFacts.noCosts")(function* () {
              return yield* Effect.succeed({});
            }),
          }),
        );
  }),
);
