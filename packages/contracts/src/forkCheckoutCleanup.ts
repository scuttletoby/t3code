/**
 * Fork: `checkoutCleanupCommand`, the program T3 tells which threads and pull requests ended, so it can remove
 * their checkouts (fork-kit/checkout-cleanup). Empty by default, as upstream: no command runs.
 */
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as SchemaTransformation from "effect/SchemaTransformation";

import { TrimmedNonEmptyString } from "./baseSchemas.ts";

/** Program and fixed arguments, run without a shell. Strict: a save with a bad value is refused. */
export const CheckoutCleanupCommand = Schema.Array(
  TrimmedNonEmptyString.check(
    Schema.makeFilter((word: string) => !word.includes("\0"), { expected: "no NUL character" }),
  ),
);
export type CheckoutCleanupCommand = typeof CheckoutCleanupCommand.Type;

const decodeOption = Schema.decodeUnknownOption(CheckoutCleanupCommand);

/** The settings file's value: a bad one reads as off with a warning, and the rest of the file still loads. */
export const CheckoutCleanupCommandFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    Schema.toType(CheckoutCleanupCommand),
    SchemaTransformation.transformEffect({
      decode: Effect.fn("CheckoutCleanupCommandFromSettingsFile.decode")(function* (raw: unknown) {
        const command = decodeOption(raw);
        if (Option.isSome(command)) return command.value;
        yield* Effect.logWarning(
          "settings: checkoutCleanupCommand is not a list of texts and reads as off; the next settings save replaces it",
        );
        return [];
      }),
      encode: (command) => Effect.succeed(command as unknown),
    }),
  ),
);
