import * as Schema from "effect/Schema";

import { MessageId, ThreadId } from "./baseSchemas.ts";

/**
 * `t3_thread_send` from a client outside T3 that found no free agent slot: this server keeps the
 * message and sends it itself, so there is no run yet.
 */
export const OrchestratorMcpThreadSendHeld = Schema.Struct({
  threadId: ThreadId,
  link: Schema.optional(Schema.String),
  messageId: MessageId,
  status: Schema.Literal("queued"),
  delivery: Schema.Literal("held"),
});
export type OrchestratorMcpThreadSendHeld = typeof OrchestratorMcpThreadSendHeld.Type;
