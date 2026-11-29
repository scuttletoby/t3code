/**
 * Fork: the overrides lens_arm posted, in `<stateDir>/lens-arm-overrides.json` (newest 500). A repeat asks GitHub for
 * the recorded comment by id: still there (not listed yet) posts nothing; deleted is respected like an edited one. A
 * missing file is none posted; an unreadable one is a LensArmRecordError, so nothing is posted until a person moves it
 * aside (it never clears by itself). A failed write is only logged.
 */
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";

/** The record file cannot be read: it never clears by itself, so lens_arm refuses and names what a person does. */
export class LensArmRecordError extends Schema.TaggedError<LensArmRecordError>()(
  "LensArmRecordError",
  { message: Schema.String },
) {}

const LENS_ARM_OVERRIDES_FILE = "lens-arm-overrides.json";
/** The most posted overrides kept; the oldest go first. */
const MAX_POSTED_OVERRIDES = 500;

const PostedOverrideSchema = Schema.Struct({
  repo: Schema.String,
  pr: Schema.Number,
  head: Schema.String,
  /** The issue comment's REST id. */
  commentId: Schema.Number,
  url: Schema.NullOr(Schema.String),
  postedAt: Schema.String,
});
export type PostedOverride = typeof PostedOverrideSchema.Type;

const StoreFile = Schema.Struct({
  version: Schema.Literal(1),
  overrides: Schema.Array(PostedOverrideSchema),
});
const decodeFile = Schema.decodeUnknownOption(Schema.fromJsonString(StoreFile));
const encodeFile = Schema.encodeEffect(Schema.fromJsonString(StoreFile));

const sameKey = (a: Pick<PostedOverride, "repo" | "pr" | "head">, b: typeof a) =>
  a.repo.toLowerCase() === b.repo.toLowerCase() &&
  a.pr === b.pr &&
  a.head.toLowerCase() === b.head.toLowerCase();

export interface PostedOverrides {
  /** T3's override for this pull request's head, if lens_arm posted one; fails when the file cannot be read. */
  readonly find: (key: {
    readonly repo: string;
    readonly pr: number;
    readonly head: string;
  }) => Effect.Effect<PostedOverride | null, LensArmRecordError>;
  /** Adds or replaces (same repo, pull request and head) one; the newest last. */
  readonly add: (posted: PostedOverride) => Effect.Effect<void>;
}

export const make = Effect.fn("LensArmOverrides.make")(function* (stateDir: string) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const filePath = path.join(stateDir, LENS_ARM_OVERRIDES_FILE);
  const lock = yield* Semaphore.make(1);

  const read = Effect.gen(function* () {
    const exists = yield* fs.exists(filePath).pipe(Effect.orElseSucceed(() => true));
    if (!exists) return [] as ReadonlyArray<PostedOverride>;
    const text = yield* fs.readFileString(filePath).pipe(Effect.option);
    const file = text._tag === "None" ? text : decodeFile(text.value);
    if (file._tag === "None") {
      return yield* new LensArmRecordError({
        message:
          `${filePath} (the overrides T3 posted) cannot be read, so T3 posts no override: it could post again ` +
          "one a person deleted. A person moves that file aside (T3 then reads it as none posted) or fixes it",
      });
    }
    return file.value.overrides;
  });

  const find: PostedOverrides["find"] = (key) =>
    lock
      .withPermits(1)(read)
      .pipe(
        Effect.map((overrides) => overrides.findLast((posted) => sameKey(posted, key)) ?? null),
      );

  const add: PostedOverrides["add"] = (posted) =>
    lock.withPermits(1)(
      Effect.gen(function* () {
        const overrides = [...(yield* read).filter((o) => !sameKey(o, posted)), posted];
        yield* encodeFile({ version: 1, overrides: overrides.slice(-MAX_POSTED_OVERRIDES) }).pipe(
          Effect.flatMap((contents) => writeFileStringAtomically({ filePath, contents })),
          Effect.provideService(FileSystem.FileSystem, fs),
          Effect.provideService(Path.Path, path),
        );
      }).pipe(
        // Not kept: the comment is on GitHub, and a repeat finds it listed (only a deletion is then not told apart).
        Effect.catch((error) =>
          Effect.logWarning(`lens_arm: ${LENS_ARM_OVERRIDES_FILE} not written: ${String(error)}`),
        ),
      ),
    );

  return { find, add } satisfies PostedOverrides;
});
