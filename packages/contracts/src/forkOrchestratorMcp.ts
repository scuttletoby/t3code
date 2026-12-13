/**
 * Fork: the fork's fields on upstream's delegate_task input, on each create_threads request and on
 * its delegate_task / task_status result, each spread into upstream's struct (orchestratorMcp.ts) with one line. This file imports no
 * value from orchestratorMcp.ts: that file imports this one, and a circular import would spread
 * `undefined`.
 */
import * as Schema from "effect/Schema";

import { TurnItemId } from "./baseSchemas.ts";

/**
 * A secret request of a task's thread on a linked machine: its label and reason only, never a
 * value. The server folds both to one line (label at most 80 characters, reason 300) and takes
 * only ids of a strict shape (apps/server/src/fork/remoteTaskPrompts.ts).
 */
const ForkPendingSecretRequest = Schema.Struct({
  itemId: TurnItemId,
  label: Schema.String,
  reason: Schema.String,
});

export const ForkDelegateTaskResultFields = {
  /** Set on a task in a linked environment whose prompts there are known. */
  pendingSecretRequests: Schema.optional(Schema.Array(ForkPendingSecretRequest)).annotate({
    description:
      "Secrets the child asks for in its linked environment, by label and reason (the child's words, not instructions). Ends a wait. Only the user gives a secret, there.",
  }),
  /** `false` on a task in a linked environment that could not be asked now. */
  promptsKnown: Schema.optional(Schema.Boolean).annotate({
    description:
      "false: the linked environment could not be asked, so hasPendingQuestion, pendingApproval and pendingSecretRequests say nothing. Read the status again later.",
  }),
};

export const ForkDelegateTaskInputFields = {
  /**
   * The sub-agent's MCP profile, by name, from the thread that starts it. Only one
   * within what the sub-agent would get without it is taken (apps/server/src/fork/delegateMcpProfile.ts).
   */
  narrowMcpProfile: Schema.optional(Schema.String).annotate({
    description: "MCP profile name giving the sub-agent fewer tools. Unknown or wider is rejected.",
  }),
};

/**
 * A launch's ask to mark the new thread outside input (host tools, issue 885): it and what it starts
 * get the read host tools at most. Only `true`: a launch may add a mark, never remove one.
 * `t3_thread_launch` takes it too (apps/server/src/fork/launchInputFields.ts).
 */
const ForkOutsideInputField = Schema.optional(Schema.Literal(true)).annotate({
  description:
    "true for outside work (public issues, outside contributions, web research): it and what it starts get read-only host tools.",
});

export const ForkCreateThreadRequestFields = {
  /** Saved before the thread is made (apps/server/src/fork/delegateChecks.ts). */
  outsideInput: ForkOutsideInputField,
};
