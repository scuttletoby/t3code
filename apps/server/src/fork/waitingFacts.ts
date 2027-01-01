/**
 * Fork (issue 3290): the `waitingFacts` view for the "Waiting on you" page. `waiting-since.json` in
 * the server's state folder keeps since when a provider is signed out and since when this version
 * runs here, so a restart does not start the wait again. `question-checks/` beside it holds what the
 * daily check (fork-kit/gardener, waiting-list) found, one file per repository.
 */
import type { QuestionCheck, ServerProvider, WaitingFacts } from "@t3tools/contracts";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import packageJson from "../../package.json" with { type: "json" };
import { ServerConfig } from "../config.ts";
import { ProviderRegistry } from "../provider/ProviderRegistry.ts";
import { forkParked } from "../serverActivation.ts";
import * as OwnerViews from "./ownerViews/ownerViewsRpc.ts";

export const WAITING_SINCE_FILE = "waiting-since.json";
export const QUESTION_CHECKS_FOLDER = "question-checks";

const WaitingSince = Schema.Struct({
  version: Schema.Literal(1),
  build: Schema.Struct({ version: Schema.String, since: Schema.Number }),
  /** Each provider seen signed in or out; `since` is null when its sign-out was not seen. */
  providers: Schema.Record(
    Schema.String,
    Schema.Struct({ signedOut: Schema.Boolean, since: Schema.NullOr(Schema.Number) }),
  ),
});
export type WaitingSince = typeof WaitingSince.Type;
const decodeSince = Schema.decodeUnknownOption(Schema.fromJsonString(WaitingSince));
const encodeSince = Schema.encodeEffect(Schema.fromJsonString(WaitingSince));

const QuestionChecksFile = Schema.Struct({
  version: Schema.Literal(1),
  repository: Schema.String,
  checkedAt: Schema.Number,
  questions: Schema.Array(
    Schema.Struct({
      number: Schema.Number,
      reason: Schema.String,
      issue: Schema.optionalKey(Schema.Number),
    }),
  ),
});
const decodeChecks = Schema.decodeUnknownOption(Schema.fromJsonString(QuestionChecksFile));

/** What is kept after these statuses; `before` itself when nothing changed, so nothing is written. */
export function waitingSince(
  before: WaitingSince | null,
  version: string,
  providers: ReadonlyArray<Pick<ServerProvider, "instanceId" | "auth">>,
  now: number,
): WaitingSince {
  const build = before?.build.version === version ? before.build : { version, since: now };
  const next: Record<string, { signedOut: boolean; since: number | null }> = {
    ...before?.providers,
  };
  let changed = build !== before?.build;
  for (const { instanceId, auth } of providers) {
    // Not known now: keep what was known, a check that failed is no sign-in.
    if (auth.status === "unknown") continue;
    const signedOut = auth.status === "unauthenticated";
    const seen = next[instanceId];
    if (seen?.signedOut === signedOut) continue;
    // Signed out at the first look: since when is not known.
    next[instanceId] = { signedOut, since: signedOut && seen !== undefined ? now : null };
    changed = true;
  }
  return changed || before === null ? { version: 1, build, providers: next } : before;
}

/** The flagged questions of every file; a file that cannot be read makes them all unreadable. */
export const readQuestionChecks = Effect.fn("fork.waitingFacts.questionChecks")(
  function* (folder: string) {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    if (!(yield* fs.exists(folder))) return { state: "read" as const, questions: [] };
    const names = (yield* fs.readDirectory(folder)).filter((name) => name.endsWith(".json"));
    const files = yield* Effect.forEach(names, (name) =>
      fs.readFileString(path.join(folder, name)).pipe(Effect.map(decodeChecks)),
    );
    if (files.some(Option.isNone)) return { state: "unreadable" as const };
    return {
      state: "read" as const,
      questions: files.flatMap((file) =>
        Option.isNone(file)
          ? []
          : file.value.questions.map((question): QuestionCheck => ({
              ...question,
              repository: file.value.repository,
              checkedAt: file.value.checkedAt,
            })),
      ),
    };
  },
  Effect.catchCause((cause) =>
    Effect.logWarning("waiting list: the question checks cannot be read", { cause }).pipe(
      Effect.as({ state: "unreadable" as const }),
    ),
  ),
);

export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const { stateDir } = yield* ServerConfig;
    const registry = yield* ProviderRegistry;
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const filePath = path.join(stateDir, WAITING_SINCE_FILE);
    // No file, or one that cannot be read: every start is unknown, as on the first run.
    let kept = yield* fs.readFileString(filePath).pipe(
      Effect.map((text) => Option.getOrNull(decodeSince(text))),
      Effect.orElseSucceed(() => null),
    );
    const see = Effect.fn("fork.waitingFacts.see")(
      function* (providers: ReadonlyArray<ServerProvider>) {
        const next = waitingSince(
          kept,
          packageJson.version,
          providers,
          yield* Clock.currentTimeMillis,
        );
        if (next === kept) return;
        kept = next;
        yield* writeFileStringAtomically({ filePath, contents: `${yield* encodeSince(next)}\n` });
      },
      Effect.provideService(FileSystem.FileSystem, fs),
      Effect.provideService(Path.Path, path),
      Effect.catchCause((cause) =>
        Effect.logWarning("waiting list: the waiting times cannot be saved", { filePath, cause }),
      ),
    );
    yield* forkParked(
      Effect.gen(function* () {
        // Subscribed before the first read, so no status published in between is missed.
        const changes = yield* registry.subscribeChanges;
        const first = yield* registry.getProviders;
        yield* Stream.runForEach(Stream.concat(Stream.make(first), changes), see);
      }),
    );
    yield* OwnerViews.register({
      waitingFacts: readQuestionChecks(path.join(stateDir, QUESTION_CHECKS_FOLDER)).pipe(
        Effect.provideService(FileSystem.FileSystem, fs),
        Effect.provideService(Path.Path, path),
        Effect.map((questionChecks): WaitingFacts => ({
          signedOutSince: Object.fromEntries(
            Object.entries(kept?.providers ?? {}).flatMap(([id, seen]) =>
              seen.signedOut && seen.since !== null ? [[id, seen.since]] : [],
            ),
          ),
          ...(kept === null ? {} : { build: kept.build }),
          questionChecks,
        })),
      ),
    });
  }),
);
