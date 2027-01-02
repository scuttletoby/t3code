import * as Schema from "effect/Schema";

/** Why an agent does not start, in words the person reads (`failure.ts` shows this cause). Light: loads nothing else. */
export class ClaudeMcpProfileError extends Schema.TaggedError<ClaudeMcpProfileError>()(
  "ClaudeMcpProfileError",
  { reason: Schema.String },
) {
  override get message(): string {
    return this.reason;
  }
}
