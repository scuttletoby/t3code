/** Fork (issue 1824): a thread as the guard cards' walks read it, for the routes and the agents' tool. */
import { ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import type * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import type { ServerSettingsService } from "../../serverSettings.ts";
import { inactiveThread } from "../needsYou/needsYouSteps.ts";
import type { GuardThread } from "./guardApprovals.ts";

type Threads = Pick<ThreadManagement.ThreadManagementService["Service"], "getThreadShell">;
type Settings = Pick<ServerSettingsService["Service"], "getSettings">;

/** The orchestrator `threadId` is marked to work for (`threadRoles.subOrchestrators`); unread: none. */
const orchestratorOf = (settings: Settings, threadId: string) =>
  settings.getSettings.pipe(
    Effect.map((value) => value.threadRoles.subOrchestrators?.[ThreadId.make(threadId)] ?? null),
    Effect.orElseSucceed(() => null),
  );

/** A thread as the walk reads it; `null` when it is not there or its read failed. */
export const shellOf =
  (threads: Threads, settings: Settings) =>
  (threadId: string): Effect.Effect<GuardThread | null> =>
    threads.getThreadShell(ThreadId.make(threadId)).pipe(
      Effect.flatMap((shell) =>
        shell === null
          ? Effect.succeed(null)
          : orchestratorOf(settings, threadId).pipe(
              Effect.map((orchestratorThreadId): GuardThread => ({
                title: shell.deletedAt === null ? shell.title : null,
                projectId: shell.projectId,
                parentThreadId: shell.lineage.parentThreadId ?? null,
                fork: shell.lineage.relationshipToParent === "fork",
                archived: inactiveThread(shell),
                orchestratorThreadId,
              })),
            ),
      ),
      Effect.orElseSucceed(() => null),
      Effect.catchDefect(() => Effect.succeed(null)),
    );
