// Fork: sets up a computer over SSH for an app whose own release is no longer published. The app's own
// version goes first, as the host may have it. A newer build takes its place only when it speaks the
// app's protocol, which it is asked before it starts anything.
import { ORCHESTRATION_PROTOCOL_VERSION } from "@t3tools/contracts";
import {
  CLI_RELEASE_CHECKSUMS_FILE,
  cliReleaseChannelOf,
  cliReleaseIndexPageUrl,
} from "@t3tools/shared/cliRelease";
import { compareSemverVersions } from "@t3tools/shared/semver";
import * as Clock from "effect/Clock";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import { HttpClient, HttpClientRequest, HttpClientResponse } from "effect/http";

import { SshCommandError, SshLaunchError } from "../errors.ts";
import type { RemoteT3RunnerOptions } from "../tunnel.ts";

const isSshCommandError = Schema.is(SshCommandError);
const PAGE_SIZE = 100;
const MAX_PAGES = 10;
const LIST_TIMEOUT = "15 seconds";
/** Reconnects retry often, and GitHub allows an address 60 unsigned reads an hour. */
const LIST_TTL_MS = 10 * 60_000;

const ReleasePage = Schema.Array(
  Schema.Struct({
    tag_name: Schema.String,
    draft: Schema.optional(Schema.Boolean),
    assets: Schema.optional(Schema.Array(Schema.Struct({ name: Schema.String }))),
  }),
);

type Listed =
  | { readonly type: "published" }
  | { readonly type: "gone"; readonly replacement: string | undefined };

/** Whether `version` is still published, and if not the nearest newer build of its track that is whole. */
const findBuild = Effect.fn("ssh/missingBuild.findBuild")(function* (version: string) {
  const http = yield* HttpClient.HttpClient;
  let replacement: string | undefined;
  for (let page = 1; page <= MAX_PAGES; page += 1) {
    const releases = yield* http
      .execute(
        HttpClientRequest.get(cliReleaseIndexPageUrl(page, PAGE_SIZE)).pipe(
          HttpClientRequest.setHeader("Accept", "application/vnd.github+json"),
        ),
      )
      .pipe(
        Effect.flatMap(HttpClientResponse.filterStatusOk),
        Effect.flatMap(HttpClientResponse.schemaBodyJson(ReleasePage)),
        Effect.timeout(LIST_TIMEOUT),
      );
    for (const { tag_name, draft, assets = [] } of releases) {
      if (draft === true || !/^v\d+\.\d+\.\d+/u.test(tag_name)) continue;
      const candidate = tag_name.slice(1);
      if (cliReleaseChannelOf(candidate) !== cliReleaseChannelOf(version)) continue;
      // A release that is half made or half removed has no whole build to install.
      const whole =
        assets.some(({ name }) => name === CLI_RELEASE_CHECKSUMS_FILE) &&
        assets.some(({ name }) => name.startsWith(`t3-${candidate}-`));
      if (whole && candidate === version) return { type: "published" } satisfies Listed;
      if (!whole || compareSemverVersions(candidate, version) <= 0) continue;
      if (replacement === undefined || compareSemverVersions(candidate, replacement) < 0) {
        replacement = candidate;
      }
    }
    if (releases.length < PAGE_SIZE) break;
  }
  return { type: "gone", replacement } satisfies Listed;
});

const couldNotDownload = (error: SshCommandError, version: string) =>
  error.stderr.includes(`Could not download t3 ${version} from `);

/** Windows' own shells name the missing `sh` in every display language. */
const isWindowsShell = (error: SshCommandError) =>
  /^'sh' |CommandNotFoundException/mu.test(error.stderr);

/** Lines for the launch script: a build that stands in for the app's own says its protocol before it starts. */
export const protocolCheckScript = (runner: RemoteT3RunnerOptions | undefined): string =>
  runner?.standsInFor === undefined
    ? ""
    : `T3_PROTOCOL="$("$RUNNER_NEXT" __ssh-helper orchestration-protocol 2>/dev/null)" || T3_PROTOCOL=
  if [ "$T3_PROTOCOL" != "${ORCHESTRATION_PROTOCOL_VERSION}" ]; then
    printf 'This T3 Code app (%s) is no longer published, and the next published version (%s) does not work with it. Nothing was started on this host. Update the app, then connect again.\\n' '${runner.standsInFor}' '${runner.archiveVersion ?? ""}' >&2
    exit 1
  fi`;

/** The build that stands in for the app's own during one attempt. */
const StandIn = Context.Reference<RemoteT3RunnerOptions | undefined>("@t3tools/ssh/fork/StandIn", {
  defaultValue: () => undefined,
});

/** The runner a launch or pairing uses: the app's own, or what stands in for it in this attempt. */
export const buildToLaunch = (runner: RemoteT3RunnerOptions | undefined) =>
  Effect.map(StandIn, (standIn) => standIn ?? runner);

/** Wraps the SSH manager's `ensureEnvironment`: a second attempt with another build when the own one is gone. */
export const withMissingBuild = <Args extends ReadonlyArray<unknown>, A, E, R, E2, R2>(
  resolveRunner: Effect.Effect<RemoteT3RunnerOptions | undefined, E2, R2> | undefined,
  ensure: (...args: Args) => Effect.Effect<A, E | SshCommandError, R>,
) => {
  let known: { readonly version: string; readonly listed: Listed; readonly at: number } | undefined;

  const retry = Effect.fn("ssh/missingBuild.retry")(function* (
    error: SshCommandError,
    attempt: Effect.Effect<A, E | SshCommandError, R>,
  ) {
    if (isWindowsShell(error)) {
      return yield* new SshLaunchError({
        message:
          "That computer runs Windows, which T3 Code cannot set up over SSH. Install T3 Code on it, then pair this app with it.",
        stdout: error.stdout ?? "",
        cause: error,
      });
    }
    const runner = resolveRunner === undefined ? undefined : yield* resolveRunner;
    const version = runner?.archiveVersion?.trim();
    // A mirror has no release list to look in, and its error names the mirror.
    if (!version || runner?.releaseBaseUrl || !couldNotDownload(error, version)) {
      return yield* error;
    }
    const now = yield* Clock.currentTimeMillis;
    if (known?.version !== version || now - known.at > LIST_TTL_MS) {
      // Without the list nothing says the build is gone, so the download's own error stands.
      const listed = yield* findBuild(version).pipe(Effect.mapError(() => error));
      known = { version, listed, at: now };
    }
    const { listed } = known;
    if (listed.type === "published") return yield* error;
    const { replacement } = listed;
    if (replacement === undefined) {
      return yield* new SshLaunchError({
        message: `This T3 Code app (${version}) is no longer published, and there is no newer version to set up that computer with. Update the app, then connect again.`,
        stdout: error.stdout ?? "",
        cause: error,
      });
    }
    yield* Effect.logWarning("ssh.remoteServer.launch.buildGone", { version, replacement });
    return yield* attempt.pipe(
      Effect.provideService(StandIn, {
        ...runner,
        archiveVersion: replacement,
        standsInFor: version,
      }),
      // That one is gone by now too: the next try reads the list again.
      Effect.tapError((failure) =>
        Effect.sync(() => {
          if (isSshCommandError(failure) && couldNotDownload(failure, replacement)) {
            known = undefined;
          }
        }),
      ),
    );
  });

  const ensureEnvironment = (...args: Args) =>
    ensure(...args).pipe(
      Effect.catchIf(isSshCommandError, (error) => retry(error, ensure(...args))),
    );
  // Optional only in the type: the manager spreads this over its own, which TypeScript refuses otherwise.
  return { ensureEnvironment } as { readonly ensureEnvironment?: typeof ensureEnvironment };
};
