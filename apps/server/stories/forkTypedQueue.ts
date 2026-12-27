import { it } from "@effect/vitest";
import { Provider, Story, Thread } from "../testkit/story/Story.ts";

export function typedQueueStories() {
  it.effect("steers a typed send that races the provider starting", () => {
    const story = Story.make({ name: "typed-at-start" });
    const t = Thread.ref("typed-at-start");
    return story(
      Story.when(Thread.create(t), Thread.send(t, "open")),
      Story.when(Thread.send(t, "change direction", { deliveryIntent: "auto" })),
      Story.turnStarts(t, "open"),
      Story.call(Provider.steerTurn, { threadId: t, text: "change direction" }),
      Story.succeed(Provider.steerTurn),
      Story.when(Thread.send(t, "while running", { deliveryIntent: "auto" })),
      Story.call(Provider.steerTurn, { threadId: t, text: "while running" }),
      Story.succeed(Provider.steerTurn),
    );
  });

  it.effect(
    "drains typed messages in order before automatic work and delivers each wake once",
    () => {
      const story = Story.make({ name: "typed-before-wake" });
      const t = Thread.ref("typed-before-wake");
      return story(
        Story.runningTurn(t, "busy"),
        Story.when(
          Thread.queue(t, "wake", {
            createdBy: "agent",
            creationSource: "provider",
            notification: {
              source: { kind: "background_task" },
              outcome: "updated",
              summary: "Ready",
            },
          }),
          Thread.queue(t, "first"),
          Thread.queue(t, "second"),
        ),
        Story.emit(Provider.turnCompleted(t)),
        Story.turnStarts(t, "first"),
        Story.emit(Provider.turnCompleted(t)),
        Story.turnStarts(t, "second"),
        Story.emit(Provider.turnCompleted(t)),
        Story.turnStarts(t, "wake"),
        Story.emit(Provider.turnCompleted(t)),
        Story.runs(t, ["completed", "completed", "completed", "completed"]),
      );
    },
  );
}
