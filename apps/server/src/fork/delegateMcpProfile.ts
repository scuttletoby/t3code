/**
 * Fork: `delegate_task` `narrowMcpProfile`, checked at seat 2 before the dispatch. A pick that names no
 * profile, or keeps more than the sub-agent would get without it, is refused; one that passes is
 * recorded for the child's id. A retry never re-records: a different pick is refused.
 */
import { type CommandId, OrchestratorMcpFailure, type ThreadId } from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";

import { type FindThread, type LineageThread, makeStarterPickCheck } from "./claudeMcpProfile.ts";
import { makeStarterPickStore, unreadableStarterPicks } from "./starterMcpProfiles.ts";

export interface DelegateMcpProfileInput {
  /** A retry of a delegation that was accepted: its child runs already. */
  readonly isRetry: boolean;
  readonly callerThreadId: ThreadId;
  /** The call's command id (the child's id follows from it) and its input; absent: no pick. */
  readonly request?:
    | {
        readonly commandId: CommandId;
        readonly input: { readonly narrowMcpProfile?: string | undefined };
      }
    | undefined;
}

const failure = (code: OrchestratorMcpFailure["code"], message: string) =>
  new OrchestratorMcpFailure({ code, message });

const OMIT = "or omit narrowMcpProfile (the sub-agent then gets the profile it would get anyway)";

/** The seat-2 check; `findThread` replaces the thread store (tests). */
export const makeDelegateMcpProfile = Effect.fnUntraced(function* (
  options: { readonly findThread?: FindThread } = {},
) {
  const { check, findThread } = yield* makeStarterPickCheck(options.findThread);
  const store = yield* makeStarterPickStore;
  return Effect.fn("DelegateMcpProfile.check")(function* (input: DelegateMcpProfileInput) {
    const request = input.request;
    const pick = request?.input.narrowMcpProfile?.trim() ?? "";
    if (request === undefined || pick === "") return;
    const childId = IdAllocator.derive.delegatedTaskThread({ commandId: request.commandId });
    if (input.isRetry) {
      // The child runs with what the first call recorded; a retry never re-records, wider or not.
      const kept = store === undefined ? undefined : yield* store.read;
      if (kept !== undefined && !kept.ok) {
        return yield* failure("invalid_request", unreadableStarterPicks(store!.where, kept.issue));
      }
      const first = kept?.picks.get(childId)?.profile;
      if (first === pick) return;
      const was = first === undefined ? "no narrowMcpProfile" : `narrowMcpProfile "${first}"`;
      return yield* failure(
        "invalid_request",
        `This call retries a delegate_task already accepted (the same clientRequestId), whose sub-agent started with ${was}, so it cannot be given narrowMcpProfile "${pick}": a running sub-agent's MCP profile does not change. Retry with ${was}, or use a new clientRequestId for a new sub-agent.`,
      );
    }
    if (store === undefined) {
      return yield* failure(
        "invalid_request",
        `This T3 server has no state folder to record a sub-agent's MCP profile in, so narrowMcpProfile "${pick}" cannot be taken and nothing was started: ${OMIT}.`,
      );
    }
    const parent = findThread === undefined ? null : yield* findThread(input.callerThreadId);
    if (parent === null) {
      return yield* failure(
        "invalid_request",
        `This thread cannot be read from T3's store, so its sub-agent's MCP profile cannot be checked and nothing was started: retry, ${OMIT}.`,
      );
    }
    const child: LineageThread = {
      id: childId,
      projectId: parent.projectId,
      lineage: {
        parentThreadId: parent.id,
        relationshipToParent: "subagent",
        rootThreadId: parent.lineage?.rootThreadId ?? parent.id,
      },
    };
    const checked = yield* check(child, pick, true).pipe(
      Effect.mapError((refusal) =>
        failure(
          "invalid_request",
          `The sub-agent's MCP profile cannot be worked out, so narrowMcpProfile "${pick}" cannot be checked and nothing was started. ${refusal.reason}`,
        ),
      ),
    );
    const picked = checked.pick;
    if (!picked.ok) {
      return yield* picked.problem === "wider"
        ? failure(
            "capability_denied",
            `The sub-agent would get MCP profile "${checked.base.name}", and narrowMcpProfile "${pick}" keeps ${picked.parts} that one does not, so nothing was started: a pick may only take tools away. Pick a profile within "${checked.base.name}", ${OMIT}.`,
          )
        : failure(
            "invalid_request",
            `${picked.message} So narrowMcpProfile "${pick}" cannot be given to the sub-agent and nothing was started: name a profile from Settings, ${OMIT}.`,
          );
    }
    const recordedAt = DateTime.formatIso(yield* DateTime.now);
    yield* store
      .record(childId, { profile: picked.name, parentThreadId: parent.id, recordedAt })
      .pipe(
        Effect.mapError((issue) =>
          failure(
            "invalid_request",
            `The sub-agent's MCP profile "${picked.name}" could not be recorded (${store.where}: ${issue}), so nothing was started: retry, ${OMIT}.`,
          ),
        ),
      );
  });
});
