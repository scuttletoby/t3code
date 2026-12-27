/**
 * Fork (MCP profiles, fork issue 875): `fork.mcpProfileFacts`, ws.ts's one-line handler `read`.
 * It reads the starters' picks and the assistant's marks as the resolver's reads do
 * (claudeMcpProfile.ts), each store only if it is there, so ws.ts's requirements do not change.
 */
import type {
  ForkMcpProfileFactsAnswer,
  ForkMcpProfileFactsInput,
} from "@t3tools/contracts/settings";
import { isDelegatedTaskThread } from "@t3tools/provider-core/server/IdAllocator";
import * as Effect from "effect/Effect";

import {
  type AssistantThreadMarks,
  assistantThreadMarksUnreadable,
  makeAssistantThreadMarks,
} from "./assistantThreadMarks.ts";
import {
  STARTER_MCP_PROFILES_FILE,
  type StarterPickStore,
  makeStarterPickStore,
  unreadableStarterPicks,
} from "./starterMcpProfiles.ts";

/**
 * The facts of the threads asked about, from the marks and the starters' picks (`undefined`: no
 * state folder). The picks are read only when one of the threads is a `delegate_task` child, as
 * the resolver reads them, so an unreadable record is unknown only for such a lineage.
 */
const makeRead = (marks: AssistantThreadMarks, picks: StarterPickStore | undefined) =>
  Effect.fn("ForkMcpProfileFacts.read")(function* (input: ForkMcpProfileFactsInput) {
    const threadIds = [...new Set(input.threadIds)];
    const marked = yield* marks.read;
    const children = threadIds.filter((id) => isDelegatedTaskThread(id));
    const record =
      children.length === 0
        ? null
        : picks === undefined
          ? ({ ok: false, issue: "this T3 server has no state folder to read it from" } as const)
          : yield* picks.read;
    return {
      assistantMarks: marked.ok
        ? { state: "answered", threadIds: threadIds.filter((id) => marked.threads.has(id)) }
        : { state: "unknown", reason: assistantThreadMarksUnreadable(marked.issue) },
      starterPicks:
        record === null
          ? { state: "answered", picks: [] }
          : record.ok
            ? {
                state: "answered",
                picks: children.flatMap((threadId) => {
                  const profile = record.picks.get(threadId)?.profile.trim() ?? "";
                  return profile === "" ? [] : [{ threadId, profile }];
                }),
              }
            : {
                state: "unknown",
                reason: unreadableStarterPicks(
                  picks?.where ?? STARTER_MCP_PROFILES_FILE,
                  record.issue,
                ),
              },
    } satisfies ForkMcpProfileFactsAnswer;
  });

/** The handler upstream's ws.ts calls. */
export const read: (input: ForkMcpProfileFactsInput) => Effect.Effect<ForkMcpProfileFactsAnswer> =
  Effect.fn("ForkMcpProfileFacts.handle")(function* (input: ForkMcpProfileFactsInput) {
    const marks = yield* makeAssistantThreadMarks;
    const picks = yield* makeStarterPickStore;
    return yield* makeRead(marks, picks)(input);
  });
