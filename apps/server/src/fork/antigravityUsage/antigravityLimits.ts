/**
 * Fork: Antigravity limits from the CLI's own `/usage` report, never Google's quota API (it can
 * flag the account). One run at a time, 30 s cap: every 10 minutes while background usage reads
 * may run, or a minute after the last on a refresh or a usage-limit turn.
 */
import type { AntigravitySettings, ServerProvider } from "@t3tools/contracts";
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

import * as BackgroundPolicy from "../../background/BackgroundPolicy.ts";
import { effectiveIntervalMs } from "../../usage/HeadlessUsageRefresher.interval.ts";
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
  /** `antigravityUsageLimits`: off means no runs and the base snapshot as it is. */
  readonly enabled: Effect.Effect<boolean>;
  /** The headless usage interval, or null while background usage reads may not run. */
  readonly backgroundIntervalMs: Effect.Effect<number | null>;
}

interface LimitsState {
  readonly reading?: { readonly checkedAt: string; readonly limits: ServerProvider["usageLimits"] };
  readonly failure?: { readonly checkedAt: string; readonly message: string };
  /** The CLI spent a model turn on `/usage`: not asked again while it reports this version. */
  readonly stopped?: { readonly version: string | undefined };
  readonly lastStartedAt?: number;
}

function withLimits(provider: ServerProvider, state: LimitsState): ServerProvider {
  if (!provider.enabled || provider.auth.status !== "authenticated") return provider;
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
  snapshot.enabled && snapshot.installed && snapshot.auth.status === "authenticated";

/** What a run learns from the base snapshot: the version the ACP handshake (or probe) reported. */
export interface RunContext {
  readonly version: string | undefined;
}

/** Wraps `base` so its snapshots carry the limits `run` reports. Runs live in the current scope. */
export const makeAntigravityLimits = Effect.fn("ForkAntigravityLimits.make")(function* (input: {
  readonly base: ManagedServerProvider;
  readonly run: (context: RunContext) => Effect.Effect<UsageOutcome>;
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
    const outcome = yield* input.run({ version });
    const checkedAt = DateTime.formatIso(yield* DateTime.now);
    yield* Ref.update(state, (previous) =>
      outcome._tag === "reading"
        ? {
            lastStartedAt: now,
            reading: {
              checkedAt,
              limits: makeUsageLimits({ checkedAt, windows: outcome.windows }),
            },
          }
        : {
            ...previous,
            failure: { checkedAt, message: outcome.message },
            ...(outcome.stop ? { stopped: { version } } : {}),
          },
    );
    yield* PubSub.publish(changes, undefined);
  });
  // A refresh or a timer tick that finds a run going leaves it be; refreshUsage waits for it.
  const attempt = (gapMs: number) =>
    permit.withPermitsIfAvailable(1)(runIfDue(gapMs)).pipe(Effect.asVoid);
  const overlay = (snapshot: ServerProvider) =>
    Ref.get(state).pipe(Effect.map((current) => withLimits(snapshot, current)));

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
    if ((yield* base.getSnapshot).auth.status === "unauthenticated") return yield* forget(false);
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
    // After a usage-limit turn: upstream's own refresh, then a run unless one ran a minute ago.
    refreshUsage: (base.refreshUsage ?? Effect.void).pipe(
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

/** Variables that could point the CLI at the server's real home or the instance's profile. */
const HOME_VARIABLES = [
  "GEMINI_HOME",
  "XDG_CONFIG_HOME",
  "XDG_CACHE_HOME",
  "XDG_DATA_HOME",
  "XDG_STATE_HOME",
] as const;

/**
 * One `/usage` run with the driver's executable and temp. Print mode ignores `GEMINI_HOME` and
 * `--gemini-dir` and reads `$HOME/.gemini/antigravity-cli`, so the run gets a throwaway `HOME` in
 * its temp holding a copy of this instance's sign-in: the real home and the profile stay untouched.
 */
export const makeCliRun = Effect.fn("ForkAntigravityLimits.cliRun")(
  function* <E>(
    prepareSpawn: PrepareSpawn<E>,
    processEnvironment: NodeJS.ProcessEnv,
    settings: Pick<AntigravitySettings, "authMethod">,
    context: RunContext,
    _timeout: Duration.Input = RUN_TIMEOUT,
  ) {
    const fileSystem = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const { executable, spawn } = yield* prepareSpawn(".", processEnvironment);
    // A CLI T3 did not install has no recorded version; its ACP handshake reports one.
    const version = knownVersion(executable.version) ?? context.version;
    const issue = versionIssue(version);
    if (issue !== null || version === undefined) {
      return { _tag: "failed", message: issue ?? MESSAGES.noVersion } satisfies UsageOutcome;
    }
    const folders = signInFolders(spawn, path);
    // The per-run temp folder the driver made (and removes): no project folder involved.
    const runTemp = spawn.env?.TMPDIR ?? spawn.env?.TEMP;
    if (folders === null || runTemp === undefined) {
      return { _tag: "failed", message: MESSAGES.unreadable } satisfies UsageOutcome;
    }
    const markerPath = path.join(folders.geminiHome, STOPPED_MARKER);
    const stoppedVersion = yield* fileSystem.readFileString(markerPath).pipe(
      Effect.map((contents) => Option.getOrUndefined(decodeStoppedMarker(contents))?.version),
      Effect.orElseSucceed(() => undefined),
    );
    if (stoppedVersion === version) {
      return { _tag: "failed", message: MESSAGES.spentTurn, stop: true } satisfies UsageOutcome;
    }
    const home = path.join(runTemp, "usage-home");
    const cliDirectory = path.join(home, ".gemini", "antigravity-cli");
    yield* fileSystem.makeDirectory(cliDirectory, { recursive: true, mode: 0o700 });
    const signIn = path.join(folders.acpDirectory, SIGN_IN_FILE);
    if (yield* fileSystem.exists(signIn)) {
      const copy = path.join(cliDirectory, SIGN_IN_FILE);
      yield* fileSystem.copyFile(signIn, copy);
      yield* fileSystem.chmod(copy, 0o600);
    } else if (settings.authMethod === "oauth-personal") {
      // A personal sign-in is always a file; without it the CLI would wait for a browser login.
      return { _tag: "failed", message: MESSAGES.noSignIn } satisfies UsageOutcome;
    }
    // A business sign-in may live in the OS keyring, the one entry the instance's sessions use.
    const env: NodeJS.ProcessEnv = { ...(spawn.env ?? processEnvironment) };
    for (const name of HOME_VARIABLES) delete env[name];
    env.HOME = home;
    env.USERPROFILE = home;
    const result = yield* spawnAndCollect(
      spawn.command,
      ChildProcess.make(spawn.command, USAGE_ARGS, { cwd: runTemp, env, extendEnv: false }),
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
    return outcome;
  },
  (effect, _prepareSpawn, _environment, _settings, _context, timeout = RUN_TIMEOUT) =>
    effect.pipe(Effect.scoped, Effect.timeoutOption(timeout)),
  Effect.map(
    Option.getOrElse((): UsageOutcome => ({ _tag: "failed", message: MESSAGES.timedOut })),
  ),
  // Errors and defects alike, so the timer always gets a reason. Never log the report or the
  // error's text: either may name the account.
  Effect.catchCause((cause) =>
    Cause.hasInterruptsOnly(cause)
      ? Effect.interrupt
      : Effect.logWarning("Could not run Antigravity's /usage report.").pipe(
          Effect.as<UsageOutcome>({ _tag: "failed", message: MESSAGES.unreadable }),
        ),
  ),
);

/**
 * The driver's seam: `...(yield* overlay(...))` in its instance. Google account instances get the
 * wrapped snapshot; API key and Vertex ones keep theirs, as `/usage` reports Google plans only.
 */
export const overlay = Effect.fn("ForkAntigravityLimits.overlay")(function* <E>(
  snapshot: ManagedServerProvider,
  settings: Pick<AntigravitySettings, "authMethod">,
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
  if (settings.authMethod !== "oauth-personal" && settings.authMethod !== "oauth-business") {
    return {};
  }
  const services = yield* Effect.context<
    ChildProcessSpawner.ChildProcessSpawner | FileSystem.FileSystem | Path.Path
  >();
  const host = yield* ProviderHost.ProviderHost;
  // The server provides it; without it (tools, tests) nothing runs in the background.
  const background = yield* Effect.serviceOption(BackgroundPolicy.BackgroundPolicy);
  const serverSettings = host.settings.get.pipe(Effect.option);
  const policy: LimitsPolicy = {
    // Settings that cannot be read run nothing.
    enabled: serverSettings.pipe(
      Effect.map((read) => Option.isSome(read) && read.value.antigravityUsageLimits),
    ),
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
  return { snapshot: yield* makeAntigravityLimits({ base: snapshot, run, policy }) };
});
