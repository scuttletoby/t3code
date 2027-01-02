/**
 * Fork (issue 3377): cards an agent took back while the linked machine that shows them was away
 * (`card-withdrawals.json` in the server's state folder). They are sent once it answers again
 * (cardWithdrawalsSend.ts). Taking back only removes, so an old one sent late allows nothing.
 */
import { EnvironmentId, ProviderInstanceId, RuntimeRequestId, ThreadId } from "@t3tools/contracts";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";

import * as ServerConfig from "../config.ts";

const FILE = "card-withdrawals.json";

export const CardWithdrawal = Schema.Struct({
  environmentId: EnvironmentId,
  threadId: ThreadId,
  requestId: RuntimeRequestId,
  reason: Schema.String,
  /** The thread that took it back: the other machine checks that it delegated the card's thread. */
  parentThreadId: ThreadId,
  providerInstanceId: ProviderInstanceId,
  at: Schema.Number,
});
export type CardWithdrawal = typeof CardWithdrawal.Type;

const File = Schema.fromJsonString(
  Schema.Struct({ version: Schema.Literal(1), withdrawals: Schema.Array(CardWithdrawal) }),
);
const decode = Schema.decodeUnknownEffect(File);
const encode = Schema.encodeEffect(File);

const writing = Semaphore.makeUnsafe(1);

export const sameCard = (a: CardWithdrawal, b: CardWithdrawal) =>
  a.environmentId === b.environmentId && a.requestId === b.requestId;

export interface CardWithdrawals {
  readonly read: Effect.Effect<ReadonlyArray<CardWithdrawal>, string>;
  readonly update: (
    change: (waiting: ReadonlyArray<CardWithdrawal>) => ReadonlyArray<CardWithdrawal>,
  ) => Effect.Effect<void, string>;
}

/** Without the server's config (a test of a part alone) nothing is kept, and a change says so. */
export const makeCardWithdrawals: Effect.Effect<CardWithdrawals> = Effect.gen(function* () {
  const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
  const fileSystem = yield* Effect.serviceOption(FileSystem.FileSystem);
  const paths = yield* Effect.serviceOption(Path.Path);
  if (Option.isNone(config) || Option.isNone(fileSystem) || Option.isNone(paths))
    return { read: Effect.succeed([]), update: () => Effect.fail("this server keeps no files") };
  const fs = fileSystem.value;
  const filePath = paths.value.join(config.value.stateDir, FILE);
  const read = fs.readFileString(filePath).pipe(
    Effect.flatMap(decode),
    Effect.map((file) => file.withdrawals),
    Effect.catchIf(
      (error) => error._tag === "PlatformError" && error.reason._tag === "NotFound",
      () => Effect.succeed([]),
    ),
    Effect.mapError((error) => `${FILE} cannot be read: ${error.message}`),
  );
  return {
    read,
    update: (change) =>
      writing.withPermits(1)(
        Effect.gen(function* () {
          const before = yield* read;
          const withdrawals = change(before);
          if (withdrawals === before) return;
          const contents = yield* encode({ version: 1, withdrawals });
          yield* writeFileStringAtomically({ filePath, contents }).pipe(
            Effect.provideService(FileSystem.FileSystem, fs),
            Effect.provideService(Path.Path, paths.value),
          );
        }).pipe(
          Effect.mapError((error) =>
            typeof error === "string" ? error : `${FILE} could not be written: ${error.message}`,
          ),
        ),
      ),
  };
});
