import { assert, it } from "@effect/vitest";
import { MessageId, type OrchestrationV2ThreadProjection, type ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import { Provider, Story, Thread } from "../testkit/story/Story.ts";

export function resultsJoinTurnStories() {
  // A result that arrives while the next turn is still starting used to wait for a turn of
  // its own, behind every message queued before it.
  const receipts = Story.make({
    name: "results-join-turn",
    providers: { codex: { driver: "codex", reportsSteerAcceptance: true } },
  });
  const agentNote = (thread: ThreadId, text: string) =>
    Thread.queue(thread, text, { createdBy: "agent", creationSource: "mcp" });
  const delivery = (p: OrchestrationV2ThreadProjection) =>
    p.subagents.map((task) => task.completionDelivery?.state);

  /** Leaves one finished result queued while the provider has not yet accepted `next`'s turn. */
  const resultBeforeTurn = (parent: ThreadId, child: ThreadId, ...next: ReadonlyArray<string>) => [
    Story.runningTurn(parent, "delegate"),
    Story.when(Thread.delegate(parent, "worker", { as: child, completionWake: "always" })),
    Story.turnStarts(child, /worker/),
    ...next.map((text) => Story.when(agentNote(parent, text))),
    Story.emit(Provider.turnCompleted(parent)),
    Story.call(Provider.startTurn, { threadId: parent, text: new RegExp(next[0]!) }),
    Story.emit(Provider.assistantMessage(child, "RESULT")),
    Story.emit(Provider.turnCompleted(child)),
  ];
  const acceptTurn = (thread: ThreadId) => [
    Story.succeed(Provider.startTurn),
    Story.emit(Provider.turnRunning(thread)),
  ];
  const resultSteers = (parent: ThreadId, status: "pending" | "completed") => [
    Story.call(Provider.steerTurn, { threadId: parent, text: /RESULT/ }),
    Story.succeed(Provider.steerTurn),
    Story.emit(Provider.steerUpdated(parent, { status })),
  ];

  it.effect("[#3119] results of several earlier turns join the next turn of a busy parent", () => {
    const parent = Thread.ref("join-parent");
    const first = Thread.ref("join-first");
    const second = Thread.ref("join-second");
    return receipts(
      Story.runningTurn(parent, "turn one"),
      Story.when(Thread.delegate(parent, "worker one", { as: first, completionWake: "always" })),
      Story.turnStarts(first, /worker one/),
      Story.emit(Provider.turnCompleted(parent)),
      Story.when(Thread.send(parent, "turn two")),
      Story.turnStarts(parent, "turn two"),
      Story.when(Thread.delegate(parent, "worker two", { as: second, completionWake: "always" })),
      Story.turnStarts(second, /worker two/),
      Story.when(agentNote(parent, "note one"), agentNote(parent, "note two")),
      Story.emit(Provider.turnCompleted(parent)),

      // Both finish before the provider accepts the next turn.
      Story.call(Provider.startTurn, { threadId: parent, text: /note one/ }),
      Story.emit(Provider.assistantMessage(first, "RESULT_ONE")),
      Story.emit(Provider.turnCompleted(first)),
      Story.emit(Provider.assistantMessage(second, "RESULT_TWO")),
      Story.emit(Provider.turnCompleted(second)),
      Story.projection(parent, (p) => {
        assert.deepEqual(
          p.runs.map((run) => run.status),
          ["completed", "completed", "running", "queued", "queued", "queued"],
        );
      }),
      Story.succeed(Provider.startTurn),
      Story.emit(Provider.turnRunning(parent)),

      Story.call(Provider.steerTurn, { threadId: parent, text: /RESULT_ONE/ }),
      Story.succeed(Provider.steerTurn),
      Story.emit(Provider.steerUpdated(parent, { status: "completed" })),
      Story.call(Provider.steerTurn, { threadId: parent, text: /RESULT_TWO/ }),
      Story.succeed(Provider.steerTurn),
      Story.emit(Provider.steerUpdated(parent, { status: "completed" })),
      Story.projection(parent, (p) => {
        assert.deepEqual(delivery(p), ["delivered", "delivered"]);
      }),
      Story.emit(Provider.turnCompleted(parent)),
      Story.turnStarts(parent, /note two/),
      Story.emit(Provider.turnCompleted(parent)),
      Story.runs(parent, [
        "completed",
        "completed",
        "completed",
        "completed",
        "cancelled",
        "cancelled",
      ]),
    );
  });

  it.effect("[#3119] a person's queued message starts before a waiting result adds work", () => {
    const parent = Thread.ref("join-typed-parent");
    const child = Thread.ref("join-typed-child");
    return receipts(
      ...resultBeforeTurn(parent, child, "note one"),
      Story.when(Thread.queue(parent, "typed", { explicitQueue: true })),
      ...acceptTurn(parent),
      Story.runs(parent, ["completed", "running", "queued", "queued"]),
      Story.emit(Provider.turnCompleted(parent)),
      Story.turnStarts(parent, "typed"),
      ...resultSteers(parent, "completed"),
      Story.emit(Provider.turnCompleted(parent)),
      Story.runs(parent, ["completed", "completed", "cancelled", "completed"]),
    );
  });

  it.effect("[#3119] a result the turn declined keeps its place and arrives once", () => {
    const parent = Thread.ref("join-declined-parent");
    const child = Thread.ref("join-declined-child");
    return receipts(
      ...resultBeforeTurn(parent, child, "note one"),
      Story.when(agentNote(parent, "note two")),
      ...acceptTurn(parent),
      Story.call(Provider.steerTurn, { threadId: parent, text: /RESULT/ }),
      Story.advance("1 second"),
      Story.fail(Provider.steerTurn, Provider.steerDeclined()),
      Story.emit(Provider.turnCompleted(parent)),
      // Asked for before "note two", so it still runs first.
      Story.turnStarts(parent, /RESULT/),
      Story.emit(Provider.turnCompleted(parent)),
      Story.turnStarts(parent, /note two/),
      Story.emit(Provider.turnCompleted(parent)),
      Story.projection(parent, (p) => {
        assert.deepEqual(delivery(p), ["delivered"]);
        assert.lengthOf(
          p.messages.filter((message) => message.delegatedCompletion !== undefined),
          1,
        );
      }),
    );
  });

  it.effect("[#3119] a result keeps its own turn where the provider confirms no steer", () => {
    const parent = Thread.ref("join-no-receipt-parent");
    const child = Thread.ref("join-no-receipt-child");
    return Story.make({ name: "results-no-receipt", providers: { codex: { driver: "codex" } } })(
      ...resultBeforeTurn(parent, child, "note one"),
      ...acceptTurn(parent),
      Story.runs(parent, ["completed", "running", "queued"]),
      Story.emit(Provider.turnCompleted(parent)),
      Story.turnStarts(parent, /RESULT/),
      Story.emit(Provider.turnCompleted(parent)),
      Story.projection(parent, (p) => assert.deepEqual(delivery(p), ["delivered"])),
    );
  });

  it.effect("[#3119] an interrupt hands an unread joined result to the next turn", () => {
    const parent = Thread.ref("join-interrupt-parent");
    const child = Thread.ref("join-interrupt-child");
    return receipts(
      ...resultBeforeTurn(parent, child, "note one"),
      ...acceptTurn(parent),
      ...resultSteers(parent, "pending"),
      Story.when(Thread.interrupt(parent)),
      Story.turnInterrupts(parent),
      Story.turnStarts(parent, /RESULT/),
      Story.emit(Provider.turnCompleted(parent)),
      Story.projection(parent, (p) => assert.deepEqual(delivery(p), ["delivered"])),
    );
  });

  for (const answer of ["taken", "refused"] as const) {
    it.effect(`[#3119] a result ${answer} only after the interrupt arrives once`, () => {
      const parent = Thread.ref(`join-late-${answer}-parent`);
      const child = Thread.ref(`join-late-${answer}-child`);
      return receipts(
        ...resultBeforeTurn(parent, child, "note one"),
        ...acceptTurn(parent),
        Story.call(Provider.steerTurn, { threadId: parent, text: /RESULT/ }),
        Story.when(Thread.interrupt(parent)),
        Story.turnInterrupts(parent),
        answer === "taken"
          ? Story.succeed(Provider.steerTurn)
          : Story.fail(Provider.steerTurn, Provider.steerDeclined()),
        Story.turnStarts(parent, /RESULT/),
        Story.emit(Provider.turnCompleted(parent)),
        Story.projection(parent, (p) => assert.deepEqual(delivery(p), ["delivered"])),
        Story.runs(parent, ["completed", "interrupted", "cancelled", "completed"]),
      );
    });
  }

  it.effect("[#3119] Stop drops an unread joined result and wakes nothing", () => {
    const parent = Thread.ref("join-stop-parent");
    const child = Thread.ref("join-stop-child");
    return receipts(
      ...resultBeforeTurn(parent, child, "note one"),
      ...acceptTurn(parent),
      ...resultSteers(parent, "pending"),
      Story.when(Thread.stop(parent)),
      Story.turnInterrupts(parent),
      Story.advance("1 minute"),
      Story.runs(parent, ["completed", "interrupted", "cancelled"]),
    );
  });

  for (const read of [true, false]) {
    it.effect(
      `[#3119] a restart ${read ? "never repeats a read" : "keeps an unread"} result`,
      () => {
        const parent = Thread.ref(`join-restart-${read}`);
        const child = Thread.ref(`join-restart-child-${read}`);
        const restarted = Story.make({
          name: "results-join-restart",
          providers: { codex: { driver: "codex", reportsSteerAcceptance: true } },
          continueThreadsAfterServerUpdate: false,
        });
        return restarted(
          ...resultBeforeTurn(parent, child, "note one"),
          ...acceptTurn(parent),
          ...resultSteers(parent, read ? "completed" : "pending"),
          Story.reconcile("startup"),
          ...(read
            ? []
            : [Story.turnStarts(parent, /RESULT/), Story.emit(Provider.turnCompleted(parent))]),
          // A second start finds nothing left to hand over.
          Story.reconcile("startup"),
          Story.projection(parent, (p) => {
            assert.deepEqual(delivery(p), ["delivered"]);
            assert.lengthOf(
              p.runs.filter((run) => run.status === "completed"),
              read ? 1 : 2,
            );
          }),
        );
      },
    );
  }

  it.effect("[#3119] a handoff's own turn never takes a result; the fresh session gets it", () => {
    const parent = Thread.ref("join-handoff-parent");
    const child = Thread.ref("join-handoff-child");
    // The handoff sends its text under this id (fork/handoff/handoffFacts.ts).
    const handoff: ReturnType<typeof Thread.send> = {
      _tag: "CommandBuilder",
      label: "handoff",
      threadId: parent,
      build: (ctx, threadId) =>
        Effect.succeed({
          type: "message.dispatch",
          commandId: ctx.nextCommandId("handoff"),
          threadId,
          messageId: MessageId.make(`handoff:${threadId}:run-source`),
          text: "fresh session",
          attachments: [],
          dispatchMode: { type: "queue_after_active" },
          freshContext: true,
          createdBy: "agent",
          creationSource: "server",
        }),
    };
    return receipts(
      Story.runningTurn(parent, "delegate"),
      Story.when(Thread.delegate(parent, "worker", { as: child, completionWake: "always" })),
      Story.turnStarts(child, /worker/),
      Story.when(handoff),
      Story.emit(Provider.turnCompleted(parent)),
      Story.call(Provider.startTurn, { threadId: parent, text: /fresh session/ }),
      Story.emit(Provider.assistantMessage(child, "RESULT")),
      Story.emit(Provider.turnCompleted(child)),
      ...acceptTurn(parent),
      Story.runs(parent, ["completed", "running", "queued"]),
      Story.emit(Provider.turnCompleted(parent)),
      Story.turnStarts(parent, /RESULT/),
      Story.emit(Provider.turnCompleted(parent)),
      Story.projection(parent, (p) => assert.deepEqual(delivery(p), ["delivered"])),
    );
  });
}
