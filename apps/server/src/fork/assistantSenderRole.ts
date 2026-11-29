/**
 * Fork: keeps the contracts' assistant id (forkAssistantSender.ts) equal to the thread that holds
 * `threadRoles.assistant` now by threadRoles.ts's `threadRoleProblem`, following the setting and that
 * thread's events; a failed read or lost events hold `null`. Wired in forkLayers.ts (boot span).
 */
import {
  type OrchestrationV2DomainEvent,
  setAssistantThreadId,
  type ThreadId,
  threadRoleProblem,
  type ThreadRoleSubject,
} from "@t3tools/contracts";
import { Effect, Layer, Stream } from "effect";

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

type Change =
  | { readonly kind: "pointer"; readonly assistant: ThreadId | null }
  | { readonly kind: "thread"; readonly threadId: ThreadId; readonly thread: ThreadRoleSubject }
  | { readonly kind: "eventsLost" };

export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const settings = yield* ServerSettingsService;
    const orchestrator = yield* OrchestratorV2;
    const changes = yield* settings.subscribeChanges;
    yield* Effect.addFinalizer(() => Effect.sync(() => setAssistantThreadId(null)));

    let pointer: ThreadId | null = null;
    // Without the thread's events an archive would go unseen: hold upstream's note from then on.
    let eventsLost = false;
    const hold = (thread: ThreadRoleSubject | null | undefined) =>
      Effect.sync(() =>
        setAssistantThreadId(
          !eventsLost && pointer !== null && threadRoleProblem(thread, null) === null
            ? pointer
            : null,
        ),
      );
    const point = Effect.fn("AssistantSenderRole.point")(
      function* (assistant: ThreadId | null) {
        pointer = assistant;
        // `null` first, so a failed read never leaves the last pointer's thread holding the role.
        yield* hold(null);
        if (assistant === null) return;
        const thread = yield* orchestrator.getThreadShell(assistant);
        if (pointer === assistant) yield* hold(thread);
      },
      Effect.catch((error) =>
        Effect.logWarning("Assistant thread not read: sender notes stay upstream's", error),
      ),
    );
    const apply = (change: Change) => {
      switch (change.kind) {
        case "pointer":
          return point(change.assistant);
        case "thread":
          return change.threadId === pointer ? hold(change.thread) : Effect.void;
        case "eventsLost":
          eventsLost = true;
          return hold(null);
      }
    };

    yield* settings.getSettings.pipe(
      Effect.flatMap((current) => point(current.threadRoles.assistant)),
      Effect.catch((error) =>
        Effect.logWarning("Assistant role not read: sender notes stay upstream's", error),
      ),
      Effect.andThen(
        Stream.merge(
          changes.pipe(
            Stream.map((next) => next.threadRoles.assistant),
            Stream.changes,
            Stream.map((assistant): Change => ({ kind: "pointer", assistant })),
          ),
          orchestrator.streamDomainEvents.pipe(
            Stream.filter(isThreadPayloadEvent),
            Stream.map((event): Change => ({
              kind: "thread",
              threadId: event.threadId,
              thread: event.payload,
            })),
            Stream.catch((error) =>
              Stream.fromEffect(
                Effect.logWarning(
                  "Thread events lost: sender notes stay upstream's until restart",
                  error,
                ).pipe(Effect.as<Change>({ kind: "eventsLost" })),
              ),
            ),
          ),
        ).pipe(Stream.runForEach(apply)),
      ),
      Effect.forkScoped,
    );
  }).pipe(Effect.withSpan("AssistantSenderRole.make")),
);
