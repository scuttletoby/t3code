import { it } from "@effect/vitest";
import { ChatAttachmentId, ChatFileAttachment } from "@t3tools/contracts/chatAttachment";
import { Provider, Story, Thread } from "../testkit/story/Story.ts";

const recording = ChatFileAttachment.make({
  type: "file",
  id: ChatAttachmentId.make("voice-note-12345678-1234-1234-1234-123456789abc"),
  name: "recording.wav",
  mimeType: "audio/wav",
  sizeBytes: 1,
});

export function typedQueueStories() {
  it.effect("steers a typed send that races the provider starting", () => {
    const story = Story.make({ name: "typed-at-start" });
    const t = Thread.ref("typed-at-start");
    const noted = { threadId: t, text: "while running", typedNote: true };
    return story(
      Story.when(Thread.create(t), Thread.send(t, "open")),
      Story.when(Thread.send(t, "change direction", { deliveryIntent: "auto" })),
      Story.turnStarts(t, "open"),
      Story.call(Provider.steerTurn, { threadId: t, text: "change direction" }),
      Story.succeed(Provider.steerTurn),
      Story.when(Thread.send(t, "while running", { deliveryIntent: "auto" })),
      // The agent also gets the note that it may finish an unsafe step first.
      Story.call(Provider.steerTurn, noted),
      Story.succeed(Provider.steerTurn),
    );
  });

  // No steer, interrupt or restart call: the story fails on any provider call it does not expect.
  it.effect.each([
    ["would restart the turn", { supportsActiveSteering: false }, []],
    ["would interrupt its tools", { activeSteeringInterruptsTools: true }, []],
    ["would restart for a file", { activeSteeringAcceptsAttachments: false }, [recording]],
  ] as const)(
    "puts a typed message first in line where the provider %s, and restarts only when asked",
    ([, turns, attachments]) => {
      const story = Story.make({
        name: "typed-waits",
        providers: { codex: { driver: "codex", capabilities: { turns } } },
      });
      const t = Thread.ref("typed-waits");
      return story(
        Story.runningTurn(t, "busy"),
        Story.when(
          Thread.queue(t, "wake", { createdBy: "agent", creationSource: "server" }),
          Thread.send(t, "typed", { deliveryIntent: "steer", attachments }),
        ),
        Story.runs(t, ["running", "queued", "queued"]),
        Story.emit(Provider.turnCompleted(t)),
        Story.turnStarts(t, "typed"),
        Story.emit(Provider.turnCompleted(t)),
        Story.turnStarts(t, "wake"),
        Story.when(Thread.send(t, "start over", { deliveryIntent: "restart" })),
        Story.turnInterrupts(t),
        Story.turnStarts(t, "start over"),
      );
    },
  );

  it.effect("sends a typed steer the turn's end overtook as the next turn, once", () => {
    const story = Story.make({ name: "typed-at-end" });
    const t = Thread.ref("typed-at-end");
    return story(
      Story.runningTurn(t, "busy"),
      Story.when(
        Thread.queue(t, "wake", { createdBy: "agent", creationSource: "server" }),
        Thread.send(t, "typed", { deliveryIntent: "steer" }),
      ),
      Story.call(Provider.steerTurn, { threadId: t, text: "typed" }),
      Story.emit(Provider.turnCompleted(t)),
      Story.fail(Provider.steerTurn, Provider.steerError("turn already completed")),
      Story.turnStarts(t, "typed"),
      Story.emit(Provider.turnCompleted(t)),
      Story.turnStarts(t, "wake"),
      Story.emit(Provider.turnCompleted(t)),
      Story.runs(t, ["completed", "completed", "completed"]),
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
