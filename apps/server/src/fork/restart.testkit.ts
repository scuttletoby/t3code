import { CommandId, MessageId, ProjectId, type ThreadId } from "@t3tools/contracts/baseSchemas";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import * as Effect from "effect/Effect";

import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ServerSettings from "../serverSettings.ts";

export const enableContinuation = Effect.gen(function* () {
  const settings = yield* ServerSettings.ServerSettingsService;
  const { continueThreadsAfterServerUpdate } = yield* settings.getSettings;
  yield* settings.updateSettings({ continueThreadsAfterServerUpdate: true });
  yield* Effect.addFinalizer(() =>
    settings.updateSettings({ continueThreadsAfterServerUpdate }).pipe(Effect.orDie),
  );
});

export const sendDuringUpdate = Effect.fnUntraced(function* (
  threadId: ThreadId,
  modelSelection: ModelSelection,
  createdBy: "user" | "agent",
  text: string,
) {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  yield* orchestrator.dispatch({
    type: "thread.create",
    createdBy: "user",
    creationSource: "web",
    commandId: CommandId.make(`${threadId}:create`),
    threadId,
    projectId: ProjectId.make(`${threadId}:project`),
    title: "Arrives during the update window",
    modelSelection,
    runtimeMode: "full-access",
    interactionMode: "default",
    branch: null,
    worktreePath: process.cwd(),
  });
  yield* orchestrator.dispatch({
    type: "message.dispatch",
    createdBy,
    creationSource: createdBy === "user" ? "web" : "mcp",
    commandId: CommandId.make(`${threadId}:message`),
    threadId,
    messageId: MessageId.make(`${threadId}:message`),
    text,
    attachments: [],
    dispatchMode: { type: "start_immediately" },
  });
  return threadId;
});
