/**
 * Fork: keeps the contracts' assistant id (forkAssistantSender.ts) equal to the thread that holds
 * `threadRoles.assistant` now by threadRolesRule.ts's `threadRoleProblem`, following the setting and that
 * thread's events; a failed read, lost events or a stopped follower hold `null`. Wired in
 * forkLayers.ts (boot span).
 */
import { type ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2DomainEvent } from "@t3tools/contracts/orchestrationV2";
import { threadRoleProblem, type ThreadRoleSubject } from "@t3tools/contracts/rpc";
import { type ServerSettings, setAssistantThreadId } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import { OrchestratorV2 } from "../orchestration-v2/Orchestrator.ts";
import { ServerSettingsService } from "../serverSettings.ts";

/** A domain event whose payload is the whole thread after it. */
type ThreadPayloadEvent = Extract<
  OrchestrationV2DomainEvent,
  { readonly payload: { readonly lineage: unknown } }
>;

const isThreadPayloadEvent = (event: OrchestrationV2DomainEvent): event is ThreadPayloadEvent =>
  typeof event.payload === "object" &&
  event.payload !== null &&
  "lineage" in event.payload &&
  "projectId" in event.payload &&
  "archivedAt" in event.payload &&
  "deletedAt" in event.payload;

export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const settings = yield* ServerSettingsService;
    const orchestrator = yield* OrchestratorV2;
    // Taken before the first read, so no change between the two goes unseen.
    const changes = yield* settings.subscribeChanges;
    const clear = Effect.sync(() => setAssistantThreadId(null));
    yield* Effect.addFinalizer(() => clear);

    let pointer: ThreadId | null = null;
    // Without the thread's events an archive would go unseen: hold upstream's note from then on.
    let eventsLost = false;
    const hold = (assistant: ThreadId, thread: ThreadRoleSubject | null | undefined) =>
      Effect.sync(() => {
        // A follow the next pointer replaced must not set the id for its old thread.
        if (pointer !== assistant) return;
        setAssistantThreadId(
          !eventsLost && threadRoleProblem(thread, null) === null ? assistant : null,
        );
      });

    /**
     * One pointer's follow: the thread's last event sequence is read before its shell, and its
     * events are streamed from that sequence, so an archive between the read and the
     * subscription is replayed, not missed.
     */
    const follow = (assistant: ThreadId | null): Stream.Stream<void> =>
      Stream.unwrap(
        Effect.gen(function* () {
          pointer = assistant;
          // `null` first, so a failed read never leaves the last pointer's thread holding the role.
          yield* clear;
          if (assistant === null) return Stream.empty;
          const afterSequence = yield* orchestrator.getThreadEventSequence(assistant);
          yield* orchestrator.getThreadShell(assistant).pipe(
            Effect.flatMap((thread) => hold(assistant, thread)),
            Effect.catch((error) =>
              Effect.logWarning("Assistant thread not read: sender notes stay upstream's", error),
            ),
          );
          return orchestrator.streamStoredEventsFrom({ threadId: assistant, afterSequence }).pipe(
            Stream.map((stored) => stored.event),
            Stream.filter(isThreadPayloadEvent),
            Stream.mapEffect((event) => hold(assistant, event.payload)),
            Stream.catch((error) =>
              Stream.fromEffect(
                Effect.logWarning(
                  "Thread events lost: sender notes stay upstream's until restart",
                  error,
                ).pipe(
                  Effect.andThen(
                    Effect.sync(() => {
                      eventsLost = true;
                      setAssistantThreadId(null);
                    }),
                  ),
                ),
              ),
            ),
          );
        }).pipe(
          Effect.catch((error) =>
            Effect.logWarning(
              "Assistant thread not read: sender notes stay upstream's",
              error,
            ).pipe(Effect.as(Stream.empty)),
          ),
        ),
      );

    const activeAssistant = (
      current: Pick<ServerSettings, "assistant" | "threadRoles">,
    ): ThreadId | null => (current.assistant.enabled ? current.threadRoles.assistant : null);

    const first = settings.getSettings.pipe(
      Effect.map(activeAssistant),
      Effect.catch((error) =>
        Effect.logWarning("Assistant role not read: sender notes stay upstream's", error).pipe(
          Effect.as(null),
        ),
      ),
    );

    yield* Stream.fromEffect(first).pipe(
      Stream.concat(changes.pipe(Stream.map(activeAssistant))),
      Stream.changes,
      Stream.switchMap(follow),
      Stream.runDrain,
      // A defect ends the follow; the id it set must not outlive it.
      Effect.ensuring(clear),
      Effect.forkScoped,
    );
  }).pipe(Effect.withSpan("AssistantSenderRole.make")),
);
