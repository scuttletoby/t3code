/**
 * Fork: on a computer with a protected project two T3s run: Work, and Free time in an account of its
 * own. Each says which one it is. Who believes what: client-runtime's fork/protectedSides.ts.
 */
import * as Schema from "effect/Schema";

import { EnvironmentId, TrimmedNonEmptyString } from "./baseSchemas.ts";

/** Set in the one start of Free time, and so in all it starts: the public key of its Work. */
export const FREE_TIME_OF = "T3CODE_FREE_TIME_OF";

/** One T3: its environment, and the thumbprint of the key it proved to have. */
export const FreeTimeEntry = Schema.Struct({
  environmentId: EnvironmentId,
  key: TrimmedNonEmptyString,
});
export type FreeTimeEntry = typeof FreeTimeEntry.Type;

export const ProtectedSide = Schema.Union([
  Schema.Struct({
    side: Schema.Literal("work"),
    key: TrimmedNonEmptyString,
    /** The T3s that answered in this computer's Free-time account, the present one first. */
    freeTime: Schema.Array(FreeTimeEntry),
  }),
  Schema.Struct({
    side: Schema.Literal("free-time"),
    key: TrimmedNonEmptyString,
    /** The key of the Work that starts it. */
    work: TrimmedNonEmptyString,
  }),
]);
export type ProtectedSide = typeof ProtectedSide.Type;
