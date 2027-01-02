import { assert, it } from "@effect/vitest";
import { ProviderInstanceId, type ThreadId } from "@t3tools/contracts";

import { forkAccounts } from "../testkit/story/forkAccounts.ts";
import { Provider, Story, type Steps, Thread } from "../testkit/story/Story.ts";

const main = { instanceId: ProviderInstanceId.make("codex"), model: "gpt-5.4" };
const other = { instanceId: ProviderInstanceId.make("codex_2"), model: "gpt-5.4" };
const HOUR = 60 * 60_000;

const bench = (name: string, options: { readonly autoResume?: boolean } = {}) => {
  const accounts = forkAccounts(options);
  const story = Story.make({
    name,
    attach: accounts.attach,
    defaultModel: main,
    providers: { codex: { driver: "codex" }, codex_2: { driver: "codex" } },
  });
  return { accounts, story, t: Thread.ref(name) };
};
const limited = (t: ThreadId, resetInMs = HOUR) =>
  Story.emit(
    Provider.turnFailed(t, {
      message: "Usage limit reached",
      class: "usage_limit",
      code: "usage_limit",
      resetInMs,
    }),
  );
/** A turn that stopped on the limit, and the reading that shows it. */
const stopped = ({ accounts, t }: ReturnType<typeof bench>): ReadonlyArray<Steps> => [
  Story.runningTurn(t, "work"),
  limited(t),
  accounts.reads("codex", { spentFor: "1 hour" }),
  accounts.tick,
];
/** The reset each waiting message shows, as minutes from the story's start; `null`: it has no note. */
const waits = (t: ThreadId, ...minutes: ReadonlyArray<number | null>) =>
  Story.projection(t, ({ runs }) =>
    assert.deepEqual(
      runs
        .filter((run) => run.status === "queued")
        .map((run) =>
          run.usageHold === undefined ? null : Date.parse(run.usageHold.resetsAt) / 60_000,
        ),
      [...minutes],
    ),
  );
const done = (t: ThreadId) => Story.emit(Provider.turnCompleted(t));
const prompts = (t: ThreadId, ...texts: ReadonlyArray<string>) =>
  Story.projection(t, ({ messages }) =>
    assert.deepEqual(
      messages.filter((message) => message.role === "user").map((message) => message.text),
      [...texts],
    ),
  );

export function usageHoldStories() {
  it.effect.each([false, true])(
    "sends typed messages once at the reset, in order, with auto-resume %s",
    (autoResume) => {
      const b = bench(`hold-reset-${autoResume}`, { autoResume });
      const { accounts, story, t } = b;
      return story(
        ...stopped(b),
        Story.when(Thread.send(t, "first"), Thread.send(t, "second")),
        Story.runs(t, ["failed", "queued", "queued"]),
        waits(t, 60, 60),
        ...accounts.later("59 minutes"),
        Story.runs(t, ["failed", "queued", "queued"]),
        ...accounts.later("1 minute"),
        Story.turnStarts(t, "first"),
        ...accounts.later("5 seconds"),
        done(t),
        Story.turnStarts(t, "second"),
        done(t),
        ...accounts.later("1 hour"),
        Story.runs(t, ["failed", "completed", "completed"]),
        prompts(t, "work", "first", "second"),
      );
    },
  );

  it.effect("keeps waiting over a restart that has no reading yet, and then goes once", () => {
    const b = bench("hold-restart");
    const { accounts, story, t } = b;
    return story(
      ...stopped(b),
      Story.when(Thread.send(t, "typed")),
      Story.reconcile("shutdown"),
      accounts.reads("codex", "none"),
      accounts.restart,
      Story.reconcile("startup"),
      Story.resumeQueuedRuns(),
      accounts.tick,
      Story.runs(t, ["failed", "queued"]),
      waits(t, 60),
      // A reading that fails says nothing new either.
      accounts.reads("codex", "failed"),
      ...accounts.later("59 minutes"),
      Story.runs(t, ["failed", "queued"]),
      ...accounts.later("1 minute"),
      Story.turnStarts(t, "typed"),
      done(t),
      ...accounts.later("1 hour"),
      Story.runs(t, ["failed", "completed"]),
    );
  });

  it.effect.each(["while it waits", "from a restart on"])(
    "keeps one thread's unreadable records from stopping the others (%s)",
    (since) => {
      const name = `hold-unreadable-${since.split(" ")[0]}`;
      const { accounts, story, t: resumes } = bench(name, { autoResume: true });
      // The unreadable thread comes first in every list.
      const [bad, good] = [Thread.ref(`${name}-a`), Thread.ref(`${name}-b`)];
      return story(
        ...[bad, good].flatMap((t) => [Story.runningTurn(t, "work"), done(t)]),
        Story.runningTurn(resumes, "work"),
        limited(resumes),
        accounts.reads("codex", { spentFor: "1 hour" }),
        accounts.tick,
        Story.when(Thread.send(bad, "typed"), Thread.send(good, "typed")),
        waits(bad, 60),
        waits(good, 60),
        accounts.canRead(bad, false),
        ...(since === "from a restart on" ? [accounts.restart, accounts.tick] : []),
        ...accounts.later("59 minutes"),
        Story.runs(good, ["completed", "queued"]),
        ...accounts.later("1 minute"),
        Story.turnStarts(good, "typed"),
        done(good),
        // The unreadable message is due too: resumes let it go first, for 30 seconds only.
        accounts.resumesWait("codex", since === "while it waits"),
        ...accounts.later("30 seconds"),
        accounts.resumesWait("codex", false),
        Story.turnStarts(resumes, "Continue where you left off."),
        done(resumes),
        Story.runs(bad, ["completed", "queued"]),
        accounts.canRead(bad, true),
        ...accounts.later("5 minutes"),
        Story.turnStarts(bad, "typed"),
        done(bad),
        ...accounts.later("1 hour"),
        ...[bad, good].map((t) => Story.runs(t, ["completed", "completed"])),
      );
    },
  );

  it.effect("follows a reset that moves, and goes as soon as the usage is back", () => {
    const b = bench("hold-moved");
    const { accounts, story, t } = b;
    return story(
      ...stopped(b),
      Story.when(Thread.send(t, "typed")),
      accounts.reads("codex", { spentFor: "3 hours" }),
      accounts.tick,
      waits(t, 180),
      ...accounts.later("1 hour"),
      Story.runs(t, ["failed", "queued"]),
      accounts.reads("codex", "room"),
      accounts.tick,
      Story.turnStarts(t, "typed"),
      done(t),
    );
  });

  it.effect.each([["none"], ["failed"], ["room"], [{ spentFor: null }]] as const)(
    "sends at once when the account is not known to be out of usage until a time (%j)",
    ([reading]) => {
      const { accounts, story, t } = bench("hold-unknown");
      return story(
        Story.runningTurn(t, "work"),
        limited(t),
        accounts.reads("codex", reading),
        Story.when(Thread.send(t, "typed")),
        Story.turnStarts(t, "typed"),
        done(t),
      );
    },
  );

  it.effect("sends only the message a person sends anyway, and holds it again if refused", () => {
    const b = bench("hold-anyway", { autoResume: true });
    const { accounts, story, t } = b;
    return story(
      ...stopped(b),
      Story.when(Thread.send(t, "first"), Thread.send(t, "second")),
      Story.when(Thread.startQueued(t, 0)),
      Story.turnStarts(t, "first"),
      limited(t),
      Story.runs(t, ["failed", "failed", "queued", "queued"]),
      waits(t, 60, 60),
      prompts(t, "work", "first", "second"),
      ...accounts.later("1 hour"),
      Story.turnStarts(t, "first"),
      done(t),
      Story.turnStarts(t, "second"),
      done(t),
      ...accounts.later("1 hour"),
      prompts(t, "work", "first", "second"),
    );
  });

  it.effect("goes on the other account at once when a person switches it", () => {
    const b = bench("hold-switch");
    const { accounts, story, t } = b;
    return story(
      ...stopped(b),
      accounts.reads("codex_2", "room"),
      Story.when(Thread.send(t, "typed")),
      Story.when(Thread.editQueued(t, 0, { text: "typed", modelSelection: other })),
      Story.call(Provider.unloadThread, { threadId: t }),
      Story.succeed(Provider.unloadThread),
      Story.turnStarts(t, /typed$/, { provider: story.providers.codex_2! }),
      done(t),
      ...accounts.later("2 hours"),
      Story.runs(t, ["failed", "completed"]),
    );
  });

  it.effect("sends the edited text once, and nothing for a cancelled message", () => {
    const b = bench("hold-edit-cancel");
    const { accounts, story, t } = b;
    return story(
      ...stopped(b),
      Story.when(Thread.send(t, "draft"), Thread.send(t, "never")),
      Story.when(Thread.editQueued(t, 0, { text: "final" }), Thread.cancelQueued(t, 1)),
      waits(t, 60),
      ...accounts.later("1 hour"),
      Story.turnStarts(t, "final"),
      done(t),
      ...accounts.later("1 hour"),
      Story.runs(t, ["failed", "completed", "cancelled"]),
    );
  });

  it.effect("leaves a message queued before the limit to the turn that resumes", () => {
    const b = bench("hold-unmarked", { autoResume: true });
    const { accounts, story, t } = b;
    return story(
      Story.runningTurn(t, "work"),
      Story.when(Thread.queue(t, "after")),
      accounts.reads("codex", { spentFor: "1 hour" }),
      Story.advance("1 second"),
      limited(t),
      accounts.tick,
      waits(t, null),
      ...accounts.later("1 hour"),
      Story.turnStarts(t, "Continue where you left off."),
      done(t),
      Story.turnStarts(t, "after"),
      done(t),
    );
  });

  it.effect("marks a message queued before the limit when no turn resumes by itself", () => {
    const b = bench("hold-unmarked-off");
    const { accounts, story, t } = b;
    return story(
      Story.runningTurn(t, "work"),
      Story.when(Thread.queue(t, "after")),
      accounts.reads("codex", { spentFor: "1 hour" }),
      Story.advance("1 second"),
      limited(t),
      waits(t, 60),
      ...accounts.later("1 hour"),
      Story.turnStarts(t, "after"),
      done(t),
    );
  });

  it.effect("leaves the hold of another provider failure in place", () => {
    const { accounts, story, t } = bench("hold-other-failure");
    return story(
      Story.runningTurn(t, "work"),
      Story.when(Thread.queue(t, "after")),
      accounts.reads("codex", { spentFor: "1 hour" }),
      Story.emit(Provider.turnFailed(t, { message: "Broken", class: "provider_error" })),
      ...accounts.later("2 hours"),
      Story.runs(t, ["failed", "queued:held"]),
    );
  });

  it.effect("leaves a queue a person paused in place", () => {
    const { accounts, story, t } = bench("hold-paused");
    return story(
      Story.runningTurn(t, "work"),
      accounts.reads("codex", { spentFor: "1 hour" }),
      Story.when(Thread.queue(t, "after"), Thread.interrupt(t, { holdQueue: true })),
      Story.turnInterrupts(t),
      ...accounts.later("2 hours"),
      Story.runs(t, ["interrupted", "queued:held"]),
    );
  });
}
