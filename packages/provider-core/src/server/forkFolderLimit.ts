import { RuntimeMode } from "@t3tools/contracts";
import * as Schema from "effect/Schema";

/** The project's choice "Only the project" (issue 3229); adapters turn it into their own limits. */
export const ProviderFolderLimit = Schema.Struct({
  /** The thread's access mode, which an adapter may have to lower for its agent. */
  mode: RuntimeMode,
  /** Real folders the agent may change. */
  roots: Schema.Array(Schema.String),
  /** Git folders a commit writes, which a worktree keeps outside the roots. */
  git: Schema.Array(Schema.String),
  /** T3 Code's folder for the temporary files and downloads of this project's tools. */
  scratch: Schema.optional(Schema.String),
  /** Why no agent may start: the choice or the folder cannot be read. */
  stopped: Schema.optional(Schema.String),
});
export type ProviderFolderLimit = typeof ProviderFolderLimit.Type;
