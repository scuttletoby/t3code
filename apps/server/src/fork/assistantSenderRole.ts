/**
 * Fork: keeps the contracts' assistant id (forkAssistantSender.ts) equal to `threadRoles.assistant`.
 * Subscribes before the first read so no change is lost; a failed read leaves `null` (upstream's
 * note). Cleared on shutdown. Wired in forkLayers.ts; holdWork.boot.test.ts checks its make span.
 */
import { setAssistantThreadId } from "@t3tools/contracts";
import { Effect, Layer, Stream } from "effect";

import { ServerSettingsService } from "../serverSettings.ts";

export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const settings = yield* ServerSettingsService;
    const changes = yield* settings.subscribeChanges;
    yield* Effect.addFinalizer(() => Effect.sync(() => setAssistantThreadId(null)));
    const apply = (assistant: string | null) => Effect.sync(() => setAssistantThreadId(assistant));
    yield* settings.getSettings.pipe(
      Effect.flatMap((current) => apply(current.threadRoles.assistant)),
      Effect.catch((error) =>
        Effect.logWarning("Assistant role not read: sender notes stay upstream's", error),
      ),
      Effect.andThen(
        changes.pipe(
          Stream.map((next) => next.threadRoles.assistant),
          Stream.changes,
          Stream.runForEach(apply),
        ),
      ),
      Effect.forkScoped,
    );
  }).pipe(Effect.withSpan("AssistantSenderRole.make")),
);
