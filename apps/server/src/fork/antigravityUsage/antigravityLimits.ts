/**
 * Fork: Antigravity limits from the CLI's own `/usage` report, never Google's quota API (it can
 * flag the account). One run at a time, 30 s cap: every 10 minutes while background usage reads
 * may run, or a minute after the last on a refresh or a usage-limit turn.
 */
import type { ServerProvider } from "@t3tools/contracts/server";
import type { AntigravitySettings } from "@t3tools/contracts/settings";
import * as ProviderHost from "@t3tools/provider-core/server/ProviderHost";
import type { ManagedServerProvider } from "@t3tools/provider-core/server/snapshot";
import { spawnAndCollect } from "@t3tools/provider-core/server/snapshotProbe";
import {
  makeUnavailableUsageLimits,
  makeUsageLimits,
} from "@t3tools/provider-core/server/usageLimits";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Cause from "effect/Cause";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as PubSub from "effect/PubSub";
import * as Ref from "effect/Ref";
import * as Schema from "effect/Schema";
import * as Scope from "effect/Scope";
import * as Semaphore from "effect/Semaphore";
import * as Stream from "effect/Stream";
import * as ChildProcess from "effect/process/ChildProcess";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";
// oxlint-disable-next-line effecttsgo/node-builtin-import -- accountDigest stays synchronous: callers compare digests inline.
import * as NodeCrypto from "node:crypto";

import * as BackgroundPolicy from "../../background/BackgroundPolicy.ts";
import { effectiveIntervalMs } from "../../usage/HeadlessUsageRefresher.interval.ts";
import { withCustomBinaryVersionAdvisory } from "./customBinaryAdvisory.ts";
import {
  knownVersion,
  MESSAGES,
  parseUsageReport,
  USAGE_ARGS,
  type UsageOutcome,
  versionIssue,
} from "./usageReport.ts";

const SCHEDULED_GAP_MS = 10 * 60_000;
const ON_DEMAND_GAP_MS = 60_000;
const TICK = "1 minute";
const RUN_TIMEOUT = "30 seconds";

/** Where CLI 1.5.18 keeps a Google sign-in, in ACP mode under `--app-data-dir` and in print mode
 * under `$HOME/.gemini/antigravity-cli`. */
export const SIGN_IN_FILE = "antigravity-oauth-token";
/** In the instance's profile: the CLI version that answered `/usage` with a model turn. */
export const STOPPED_MARKER = "t3-usage-stopped.json";

const StoppedMarker = Schema.Struct({ version: Schema.String });
const decodeStoppedMarker = Schema.decodeUnknownOption(Schema.fromJsonString(StoppedMarker));
const encodeStoppedMarker = Schema.encodeSync(Schema.fromJsonString(StoppedMarker));

/** What the timer and the on-demand runs may do now; read before each run. */
export interface LimitsPolicy {
  /** `antigravityUsageLimits` and the user's usage access for the instance: without both, no runs
   * and the base snapshot as it is (it asks for the access). */
  readonly enabled: Effect.Effect<boolean>;
  /** The headless usage interval, or null while background usage reads may not run. */
  readonly backgroundIntervalMs: Effect.Effect<number | null>;
}

/** The sign-in a run used: its file and a digest of the account in it (never shown or logged). */
export interface RunAccount {
  readonly signIn: string;
  readonly digest: string;
}

/** A run's outcome and, once it copied the instance's sign-in, the account it ran as. */
export interface RunResult {
  readonly outcome: UsageOutcome;
  readonly account?: RunAccount;
}

interface LimitsState {
  /** The account the reading and the reason belong to; both are hidden once the file names another. */
  readonly account?: RunAccount;
  readonly reading?: { readonly checkedAt: string; readonly limits: ServerProvider["usageLimits"] };
  readonly failure?: { readonly checkedAt: string; readonly message: string };
  /** The CLI spent a model turn on `/usage`: not asked again while it reports this version. */
  readonly stopped?: { readonly version: string | undefined };
  readonly lastStartedAt?: number;
}

// "unknown" is the state after a restart until a chat starts: the reading still belongs there.
const signedOut = (provider: ServerProvider) => provider.auth.status === "unauthenticated";

function withLimits(provider: ServerProvider, state: LimitsState): ServerProvider {
  if (!provider.enabled || signedOut(provider)) return provider;
  const { reading, failure } = state;
  if (reading?.limits) {
    const limits = failure
      ? {
          ...reading.limits,
          unavailable: { reason: "probeFailed" as const, message: failure.message },
        }
      : reading.limits;
    return { ...provider, usageLimits: limits };
  }
  if (failure) {
    return {
      ...provider,
      usageLimits: makeUnavailableUsageLimits({
        checkedAt: failure.checkedAt,
        reason: "probeFailed",
        message: failure.message,
      }),
    };
  }
  return provider;
}

const eligible = (snapshot: ServerProvider) =>
  snapshot.enabled && snapshot.installed && !signedOut(snapshot);

/** What a run learns from the base snapshot: the version the ACP handshake (or probe) reported. */
export interface RunContext {
  readonly version: string | undefined;
}

/** Wraps `base` so its snapshots carry the limits `run` reports. Runs live in the current scope. */
export const makeAntigravityLimits = Effect.fn("ForkAntigravityLimits.make")(function* (input: {
  readonly base: ManagedServerProvider;
  readonly run: (context: RunContext) => Effect.Effect<RunResult>;
  /** The digest of the account in a sign-in file now, or undefined if it cannot be read. */
  readonly accountIn: (signIn: string) => Effect.Effect<string | undefined>;
  readonly policy: LimitsPolicy;
}) {
  const { base, policy } = input;
  const scope = yield* Effect.scope;
  const state = yield* Ref.make<LimitsState>({});
  const changes = yield* PubSub.unbounded<void>();
  const permit = yield* Semaphore.make(1);

  const runIfDue = Effect.fn("ForkAntigravityLimits.runIfDue")(function* (gapMs: number) {
    const now = yield* Clock.currentTimeMillis;
    const current = yield* Ref.get(state);
    if (current.lastStartedAt !== undefined && now - current.lastStartedAt < gapMs) return;
    const snapshot = yield* base.getSnapshot;
    if (!eligible(snapshot)) return;
    const version = knownVersion(snapshot.version);
    if (current.stopped && current.stopped.version === version) return;
    yield* Ref.update(state, (previous) => ({ ...previous, lastStartedAt: now }));
    const { outcome, account } = yield* input.run({ version });
    const checkedAt = DateTime.formatIso(yield* DateTime.now);
    yield* Ref.update(state, (previous): LimitsState => {
      if (outcome._tag === "reading") {
        return {
          lastStartedAt: now,
          ...(account ? { account } : {}),
          reading: { checkedAt, limits: makeUsageLimits({ checkedAt, windows: outcome.windows }) },
        };
      }
      // A run that failed before or without copying the sign-in keeps the reading it adds to.
      const sameAccount = account === undefined || account.digest === previous.account?.digest;
      const kept: LimitsState = sameAccount
        ? previous
        : {
            ...(previous.stopped ? { stopped: previous.stopped } : {}),
            lastStartedAt: now,
            account,
          };
      return {
        ...kept,
        failure: { checkedAt, message: outcome.message },
        ...(outcome.stop ? { stopped: { version } } : {}),
      };
    });
    yield* PubSub.publish(changes, undefined);
  });
  /** False once the sign-in file names another account than the one the state came from. */
  const sameAccount = (current: LimitsState) =>
    current.account === undefined
      ? Effect.succeed(true)
      : input
          .accountIn(current.account.signIn)
          .pipe(Effect.map((digest) => digest === current.account?.digest));
  // A refresh or a timer tick that finds a run going leaves it be; refreshUsage waits for it.
  const attempt = (gapMs: number) =>
    permit.withPermitsIfAvailable(1)(runIfDue(gapMs)).pipe(Effect.asVoid);
  // Checked on every read, so a switch or the setting going off shows at once, not at the tick.
  const overlay = Effect.fn("ForkAntigravityLimits.overlay")(function* (snapshot: ServerProvider) {
    const current = yield* Ref.get(state);
    if (!(yield* policy.enabled) || !(yield* sameAccount(current))) return snapshot;
    return withLimits(snapshot, current);
  });

  /** Drops the reading and the reason, so the snapshot is the base one again; keeps the stop. */
  const forget = Effect.fn("ForkAntigravityLimits.forget")(function* (keepGate: boolean) {
    const had = yield* Ref.modify(state, (current): [boolean, LimitsState] => [
      current.reading !== undefined || current.failure !== undefined,
      {
        ...(current.stopped ? { stopped: current.stopped } : {}),
        ...(keepGate && current.lastStartedAt !== undefined
          ? { lastStartedAt: current.lastStartedAt }
          : {}),
      },
    ]);
    if (had) yield* PubSub.publish(changes, undefined);
  });

  const tick = Effect.gen(function* () {
    if (!(yield* policy.enabled)) return yield* forget(true);
    // A reading of a signed-out instance would show the old account's numbers after a sign-in
    // to another one; the next run after the sign-in fills it again.
    if (signedOut(yield* base.getSnapshot)) return yield* forget(false);
    // A sign-in to another account over the old one (no sign-out between): read it now.
    if (!(yield* sameAccount(yield* Ref.get(state)))) yield* forget(false);
    const intervalMs = yield* policy.backgroundIntervalMs;
    if (intervalMs === null) return;
    yield* attempt(Math.max(SCHEDULED_GAP_MS, intervalMs));
  });
  // A crash in one tick must not end the timer: log fixed text (a cause may name the account).
  yield* Effect.sleep(TICK).pipe(
    Effect.andThen(tick),
    Effect.catchCause((cause) =>
      Cause.hasInterruptsOnly(cause)
        ? Effect.interrupt
        : Effect.logWarning("Antigravity limits check failed; the next one runs as planned."),
    ),
    Effect.forever,
    Effect.forkIn(scope),
  );

  const onDemand = policy.enabled.pipe(
    Effect.flatMap((enabled) => (enabled ? attempt(ON_DEMAND_GAP_MS) : Effect.void)),
  );

  return {
    ...base,
    getSnapshot: base.getSnapshot.pipe(Effect.flatMap(overlay)),
    // The headless refresher leaves this instance to the timer above, which follows the same
    // interval and host policy; its "no new reading" backoff would count the 10-minute gap.
    checksOnInterval: Effect.succeed(false),
    refresh: base.refresh.pipe(
      Effect.tap(() => onDemand.pipe(Effect.forkIn(scope))),
      Effect.flatMap(overlay),
    ),
    // After a usage-limit turn or a user's own refresh (`fresh`, which only upstream's read acts
    // on): upstream's own refresh, then a run unless one ran a minute ago.
    refreshUsage: (options?) =>
      (base.refreshUsage?.(options) ?? Effect.void).pipe(
        Effect.andThen(policy.enabled),
        Effect.flatMap((enabled) =>
          enabled ? permit.withPermits(1)(runIfDue(ON_DEMAND_GAP_MS)) : Effect.void,
        ),
      ),
    streamChanges: Stream.merge(
      base.streamChanges,
      Stream.fromPubSub(changes).pipe(Stream.mapEffect(() => base.getSnapshot)),
    ).pipe(Stream.mapEffect(overlay)),
  } satisfies ManagedServerProvider;
});

interface SpawnPlan {
  readonly executable: { readonly version: string | null };
  readonly spawn: {
    readonly command: string;
    readonly args: ReadonlyArray<string>;
    readonly cwd?: string;
    readonly env?: NodeJS.ProcessEnv;
  };
}

type PrepareSpawn<E> = (
  cwd: string,
  baseEnv: NodeJS.ProcessEnv,
) => Effect.Effect<SpawnPlan, E, Scope.Scope>;

function flagValue(args: ReadonlyArray<string>, flag: string): string | undefined {
  const index = args.indexOf(flag);
  return index === -1 ? undefined : args[index + 1];
}

/** The instance's profile and ACP folder, as its ACP sessions get them; null if not found. */
function signInFolders(spawn: SpawnPlan["spawn"], path: Path.Path) {
  const geminiHome = flagValue(spawn.args, "--gemini-dir") ?? spawn.env?.GEMINI_HOME;
  if (!geminiHome) return null;
  const appData = flagValue(spawn.args, "--app-data-dir") ?? "antigravity-acp";
  return { geminiHome, acpDirectory: path.resolve(geminiHome, appData) };
}

/** Variables that could point the CLI at the server's real home, the instance's profile or a
 * shared temp folder; matched in upper case, as Windows names are case-insensitive. */
const REPLACED_VARIABLES = new Set([
  "HOME",
  "USERPROFILE",
  "GEMINI_HOME",
  "XDG_CONFIG_HOME",
  "XDG_CACHE_HOME",
  "XDG_DATA_HOME",
  "XDG_STATE_HOME",
  "TMPDIR",
  "TEMP",
  "TMP",
]);

/** Why a run ended without a report: a tag for the trace and the log, never the account. */
type SkipReason =
  | "noVersion"
  | "tooOld"
  | "noProfile"
  | "stopped"
  | "noSignIn"
  | "keyringSignIn"
  | "notPrepared"
  | "notStarted";

/** Ends a run before the CLI starts: its own message, and its reason on the span and in the log. */
const skip = (
  reason: SkipReason,
  message: string,
  options: { stop?: boolean; warn?: boolean } = {},
) =>
  Effect.annotateCurrentSpan("reason", reason).pipe(
    Effect.andThen(
      (options.warn ? Effect.logWarning : Effect.logDebug)("Antigravity /usage did not run.").pipe(
        Effect.annotateLogs({ reason }),
      ),
    ),
    Effect.as<RunResult>({
      outcome: options.stop ? { _tag: "failed", message, stop: true } : { _tag: "failed", message },
    }),
  );

/** Which account a sign-in file holds, as a digest: its email, else its refresh token, so a
 * refreshed access token keeps the digest. Kept in memory only. */
export function accountDigest(contents: string): string {
  let identity = contents;
  try {
    const parsed = JSON.parse(contents) as {
      id_token_email?: unknown;
      token?: { refresh_token?: unknown };
    };
    const stable = parsed.id_token_email ?? parsed.token?.refresh_token;
    if (typeof stable === "string" && stable !== "") identity = stable;
  } catch {
    // Not JSON: the whole file names the account.
  }
  return NodeCrypto.createHash("sha256").update(identity).digest("hex");
}

/** The profile's folder of run homes, next to the ACP folder's own files. */
const RUNS_FOLDER = "usage-runs";
const RUN_PREFIX = "usage-home-";

/**
 * Removes the homes, sign-in copies included, of runs a crash or a kill ended before their scope
 * closed. A run ends at its timeout, so a home younger than `olderThanMs` may belong to a run that
 * is still going (another instance's on the same profile) and stays.
 */
const removeCrashedRuns = Effect.fn("ForkAntigravityLimits.removeCrashedRuns")(function* (
  runsDirectory: string,
  olderThanMs: number,
) {
  const fileSystem = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const now = yield* Clock.currentTimeMillis;
  const entries = yield* fileSystem
    .readDirectory(runsDirectory)
    .pipe(Effect.orElseSucceed((): Array<string> => []));
  yield* Effect.forEach(
    entries.filter((entry) => entry.startsWith(RUN_PREFIX)),
    (entry) => {
      const folder = path.join(runsDirectory, entry);
      return fileSystem.stat(folder).pipe(
        Effect.flatMap((info) => {
          const changed = Option.getOrUndefined(info.mtime)?.getTime();
          return changed !== undefined && now - changed > olderThanMs
            ? fileSystem.remove(folder, { recursive: true, force: true })
            : Effect.void;
        }),
        Effect.ignore,
      );
    },
    { discard: true },
  );
});

/**
 * One `/usage` run with the driver's executable. Print mode ignores `GEMINI_HOME` and
 * `--gemini-dir` and reads `$HOME/.gemini/antigravity-cli`, so the run gets a throwaway `HOME`
 * holding a copy of this instance's sign-in: the real home and the profile's sign-in stay untouched.
 */
export const makeCliRun = Effect.fn("ForkAntigravityLimits.cliRun")(
  function* <E>(
    prepareSpawn: PrepareSpawn<E>,
    processEnvironment: NodeJS.ProcessEnv,
    settings: Pick<AntigravitySettings, "authMethod">,
    context: RunContext,
    timeout: Duration.Input = RUN_TIMEOUT,
  ) {
    const fileSystem = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    // A failed setup (executable, auth settings, profile) is its own reason, not a run's.
    const prepared = yield* prepareSpawn(".", processEnvironment).pipe(
      Effect.asSome,
      Effect.catchCause((cause) =>
        Cause.hasInterruptsOnly(cause) ? Effect.interrupt : Effect.succeedNone,
      ),
    );
    if (Option.isNone(prepared)) {
      return yield* skip("notPrepared", MESSAGES.notPrepared, { warn: true });
    }
    const { executable, spawn } = prepared.value;
    // A CLI T3 did not install has no recorded version; its ACP handshake reports one.
    const version = knownVersion(executable.version) ?? context.version;
    const issue = versionIssue(version);
    if (issue !== null || version === undefined) {
      return yield* skip(
        version === undefined ? "noVersion" : "tooOld",
        issue ?? MESSAGES.noVersion,
      );
    }
    const folders = signInFolders(spawn, path);
    if (folders === null) return yield* skip("noProfile", MESSAGES.noProfile, { warn: true });
    const markerPath = path.join(folders.geminiHome, STOPPED_MARKER);
    const stoppedVersion = yield* fileSystem.readFileString(markerPath).pipe(
      Effect.map((contents) => Option.getOrUndefined(decodeStoppedMarker(contents))?.version),
      Effect.orElseSucceed(() => undefined),
    );
    if (stoppedVersion === version) {
      return yield* skip("stopped", MESSAGES.spentTurn, { stop: true });
    }
    const signIn = path.join(folders.acpDirectory, SIGN_IN_FILE);
    const contents = yield* fileSystem.readFileString(signIn).pipe(Effect.option);
    if (Option.isNone(contents)) {
      // Without its own file the CLI tries the OS keyring, one entry other accounts share, then
      // waits for a browser login until the cap.
      return yield* settings.authMethod === "oauth-personal"
        ? skip("noSignIn", MESSAGES.noSignIn)
        : skip("keyringSignIn", MESSAGES.keyringSignIn);
    }
    const account: RunAccount = { signIn, digest: accountDigest(contents.value) };
    // The run's home, cwd and temp, in the profile and private to the server's user. The spawn plan
    // names no temp folder, and an inherited one may be shared or missing. Not the profile's ACP
    // `tmp`: the driver retires that folder whole at each start, a running probe's home with it.
    const runsDirectory = path.join(folders.acpDirectory, RUNS_FOLDER);
    yield* fileSystem.makeDirectory(runsDirectory, { recursive: true, mode: 0o700 });
    // makeDirectory leaves an existing folder's mode as it was.
    yield* fileSystem.chmod(runsDirectory, 0o700);
    yield* removeCrashedRuns(runsDirectory, Duration.toMillis(timeout) * 2);
    // Its own folder, removed with this run.
    const home = yield* fileSystem.makeTempDirectoryScoped({
      directory: runsDirectory,
      prefix: RUN_PREFIX,
    });
    const cliDirectory = path.join(home, ".gemini", "antigravity-cli");
    yield* fileSystem.makeDirectory(cliDirectory, { recursive: true, mode: 0o700 });
    const copy = path.join(cliDirectory, SIGN_IN_FILE);
    yield* fileSystem.writeFileString(copy, contents.value, { mode: 0o600 });
    yield* fileSystem.chmod(copy, 0o600);
    const env: NodeJS.ProcessEnv = {};
    for (const [name, value] of Object.entries(spawn.env ?? processEnvironment)) {
      if (!REPLACED_VARIABLES.has(name.toUpperCase())) env[name] = value;
    }
    for (const name of ["HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP"]) env[name] = home;
    // The 1.5 CLI reads the shared keyring before the file unless it believes it runs over SSH.
    env.SSH_CONNECTION ||= "127.0.0.1 0 127.0.0.1 0";
    const result = yield* spawnAndCollect(
      spawn.command,
      ChildProcess.make(spawn.command, USAGE_ARGS, { cwd: home, env, extendEnv: false }),
    );
    const outcome = parseUsageReport(result.stdout, result.stderr);
    if (outcome._tag === "failed" && outcome.stop) {
      // Kept in the profile, so a restart or a rebuild does not spend another turn on this CLI.
      yield* writeFileStringAtomically({
        filePath: markerPath,
        contents: encodeStoppedMarker({ version }),
      }).pipe(
        Effect.catch(() => Effect.logWarning("Could not save that Antigravity /usage is off.")),
      );
    }
    return { outcome, account } satisfies RunResult;
  },
  (effect, _prepareSpawn, _environment, _settings, _context, timeout = RUN_TIMEOUT) =>
    effect.pipe(Effect.scoped, Effect.timeoutOption(timeout)),
  Effect.map(
    Option.getOrElse((): RunResult => ({
      outcome: { _tag: "failed", message: MESSAGES.timedOut },
    })),
  ),
  // Errors and defects alike (the run's folder, the spawn), so the timer always gets a reason.
  // Never log the report or the error's text: either may name the account.
  Effect.catchCause((cause) =>
    Cause.hasInterruptsOnly(cause)
      ? Effect.interrupt
      : skip("notStarted", MESSAGES.notStarted, { warn: true }),
  ),
);

/**
 * The driver's seam: `...(yield* overlay(...))` in its instance. Google account instances get
 * `/usage` limits; any instance with a custom `binaryPath` also gets a manual-only version
 * advisory so outdated custom binaries do not look up to date.
 */
export const overlay = Effect.fn("ForkAntigravityLimits.overlay")(function* <E>(
  snapshot: ManagedServerProvider,
  settings: Pick<AntigravitySettings, "authMethod"> &
    Partial<Pick<AntigravitySettings, "binaryPath" | "enabled">>,
  prepareSpawn: PrepareSpawn<E>,
  processEnvironment: NodeJS.ProcessEnv,
): Effect.fn.Return<
  { readonly snapshot?: ManagedServerProvider },
  never,
  | Scope.Scope
  | ChildProcessSpawner.ChildProcessSpawner
  | FileSystem.FileSystem
  | Path.Path
  | ProviderHost.ProviderHost
> {
  let wrapped = snapshot;
  if (settings.authMethod === "oauth-personal" || settings.authMethod === "oauth-business") {
    const services = yield* Effect.context<
      ChildProcessSpawner.ChildProcessSpawner | FileSystem.FileSystem | Path.Path
    >();
    const host = yield* ProviderHost.ProviderHost;
    // The server provides it; without it (tools, tests) nothing runs in the background.
    const background = yield* Effect.serviceOption(BackgroundPolicy.BackgroundPolicy);
    const serverSettings = host.settings.get.pipe(Effect.option);
    const policy: LimitsPolicy = {
      // Settings that cannot be read run nothing. A run reads the instance's sign-in, so it needs the
      // access upstream's own read needs: "allowed", not just unanswered.
      enabled: Effect.gen(function* () {
        const read = yield* serverSettings;
        if (Option.isNone(read) || !read.value.antigravityUsageLimits) return false;
        const { instanceId } = yield* snapshot.getSnapshot;
        return read.value.providerInstances[instanceId]?.usageAccess === "allowed";
      }),
      backgroundIntervalMs: Effect.gen(function* () {
        const read = yield* serverSettings;
        if (Option.isNone(read) || Option.isNone(background)) return null;
        const intervalMs = effectiveIntervalMs(read.value);
        if (intervalMs === null) return null;
        return (yield* background.value.shouldRunHostWork) ? intervalMs : null;
      }),
    };
    const run = (context: RunContext) =>
      makeCliRun(prepareSpawn, processEnvironment, settings, context).pipe(
        Effect.provideContext(services),
      );
    const accountIn = Effect.fn("ForkAntigravityLimits.accountIn")(
      function* (signIn: string) {
        const fileSystem = yield* FileSystem.FileSystem;
        return accountDigest(yield* fileSystem.readFileString(signIn));
      },
      Effect.orElseSucceed(() => undefined),
      Effect.provideContext(services),
    );
    wrapped = yield* makeAntigravityLimits({ base: snapshot, run, accountIn, policy });
  }
  wrapped = yield* withCustomBinaryVersionAdvisory(wrapped, settings);
  return wrapped === snapshot ? {} : { snapshot: wrapped };
});
