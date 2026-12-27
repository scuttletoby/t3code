// The prompt mirror's cards in a parent thread: what does each card say, when is the
// route read again, and which answers of the server count as cards (never a failed read)?
import type { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import type { MirrorEntry, PromptMirror } from "@t3tools/contracts/settings";
import type { ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

const env = vi.hoisted(() => ({ primary: "env-a" as string | null }));
const rpc = vi.hoisted(() => ({ readOwnerView: vi.fn(), actOwnerView: vi.fn() }));

vi.mock("../../../state/environments", () => ({
  readPrimaryEnvironmentId: () => env.primary,
}));
vi.mock("../ownerViews/ownerViewsApi", () => rpc);

const { readPromptMirror } = await import("./promptMirrorApi");
const { PROMPT_MIRROR_CARDS_SHOWN, entriesNotShownHere, promptIndexShownWhere, promptMirrorItems } =
  await import("./promptMirrorItems");
const { PromptMirrorAnswer, PromptMirrorMachineName } = await import("./PromptMirrorAnswer");
const {
  nextPromptMirrorRead,
  promptMirrorAnswerCard,
  promptMirrorEntries,
  readPromptMirrorWith,
  PROMPT_MIRROR_POLL_IDLE_MS,
  PROMPT_MIRROR_POLL_SHOWN_MS,
} = await import("./useForkPromptMirrorItems");

const REF = { environmentId: "env-a", threadId: "thread-parent" } as unknown as ScopedThreadRef;

const entry = (
  patch: Partial<Record<keyof MirrorEntry | "secretValue", unknown>> = {},
): MirrorEntry =>
  ({
    taskId: "task-1",
    task: "fix the login test",
    machine: null,
    childThreadId: "thread-child",
    promptId: "req-1",
    kind: "approval",
    label: "command",
    status: "open",
    reason: null,
    ...patch,
  }) as MirrorEntry;

type AnswerCard = Parameters<typeof promptMirrorItems>[2];

/** The cards with this app connected to `connected` (none by default). */
const cards = (
  entries: ReadonlyArray<MirrorEntry>,
  connected: ReadonlyArray<string> = [],
  answerCard?: AnswerCard,
) =>
  promptMirrorItems(
    entries,
    new Set(connected) as unknown as ReadonlySet<EnvironmentId>,
    answerCard,
  );

const text = (node: ReactNode) =>
  typeof node === "string" ? node : renderToStaticMarkup(node).replaceAll("&#x27;", "'");

const mirror = (entries: ReadonlyArray<MirrorEntry>, threadId = "thread-parent") =>
  ({ threadId, entries }) as unknown as PromptMirror;

/** The machine answers this view (`null`: offline, an older server, refused). */
const answer = (body: unknown) => rpc.readOwnerView.mockResolvedValue(body);

afterEach(() => {
  rpc.readOwnerView.mockReset();
  env.primary = "env-a";
});

describe("prompt mirror cards", () => {
  it("names the task, the machine, the kind and its label for an open prompt", () => {
    const [here, linked] = cards([
      entry(),
      entry({
        taskId: "task-2",
        promptId: "q-1",
        kind: "question",
        label: null,
        machine: { environmentId: "env-b", label: "Build box" },
      }),
    ]);
    expect(here).toMatchObject({
      variant: "warning",
      title: "Task “fix the login test” on this machine waits on an approval: command",
      description: "Answer it in the task's own thread on that machine.",
    });
    expect(linked).toMatchObject({
      title: "Task “fix the login test” on Build box waits on a question",
    });
    expect(here!.id).not.toBe(linked!.id);
  });

  it("an index card names the asking thread; an offline machine's last card cannot be answered", () => {
    const offered: MirrorEntry[] = [];
    const answerCard: AnswerCard = (value) => {
      offered.push(value);
      return { card: "the approval buttons", machine: "Studio" };
    };
    const [launched, offline] = cards(
      [
        entry({ taskId: null, task: "nightly build", childThreadId: "thread-launched" }),
        entry({
          taskId: null,
          task: "box work",
          kind: "secret",
          label: "Box key",
          status: "offline",
          machine: { environmentId: "env-b", label: "Build box" },
        }),
      ],
      ["env-a", "env-b"],
      answerCard,
    );
    expect(launched).toMatchObject({
      title: "Thread “nightly build” on this machine waits on an approval: command",
      children: "the approval buttons",
    });
    expect(text(launched!.description)).toBe(
      "Answer it here or in its own thread. It goes from this app straight to Studio; no agent is woken for it.",
    );
    expect(offline).toMatchObject({
      title: "Thread “box work” on Build box waits on a secret: Box key",
      description:
        "Machine offline, cannot be answered now. This was open when it last answered; the card goes or updates once it is back.",
    });
    expect(offline!.children).toBeUndefined();
    // The offline card was never offered an answer.
    expect(offered.map((value) => value.status)).toEqual(["open"]);
  });

  it("a Waiting on you row says which thread shows it, or that none does", () => {
    const launched = entry({ taskId: null, task: "nightly build" });
    const reading = { environmentId: "env-a", threadId: "thread-orchestrator", title: "Fleet" };
    expect(promptIndexShownWhere({ entry: launched, reading } as never)).toBe("Shown in “Fleet”.");
    expect(promptIndexShownWhere({ entry: launched, reading: null })).toMatch(
      /^No thread shows it/,
    );
    expect(
      promptIndexShownWhere({
        entry: entry({ taskId: null, status: "offline" }),
        reading,
      } as never),
    ).toMatch(/^Machine offline, cannot be answered now/);
  });

  it("a secret or pairing card says only the owner answers it, and never asks for its value", () => {
    const items = cards([
      entry({ kind: "secret", label: "GitHub token", promptId: "s-1" }),
      entry({ kind: "pairing", label: "Pair Build box", promptId: "p-1", task: null }),
    ]);
    expect(items.map((item) => item.title)).toEqual([
      "Task “fix the login test” on this machine waits on a secret: GitHub token",
      "A delegated task on this machine waits on a pairing code: Pair Build box",
    ]);
    for (const item of items) {
      expect(item.description).toBe(
        "Only you can answer it, in the task's own thread on that machine. Never paste the value in chat.",
      );
    }
  });

  it("a secret or pairing card answered here holds the task's own card and says where it goes", () => {
    const asked: MirrorEntry[] = [];
    // The machine's name is this app's own for the machine the card is bound to, not the label
    // the parent's server sent (here "Studio" for the entry that says "Build box").
    const card = (value: MirrorEntry) => {
      asked.push(value);
      if (value.kind !== "secret" && value.kind !== "pairing") return null;
      return { card: <span>card</span>, machine: value.machine === null ? "Home" : "Studio" };
    };
    const items = cards(
      [
        entry({ kind: "secret", label: "GitHub token", promptId: "s-1" }),
        entry({
          kind: "pairing",
          label: "Pair Build box",
          promptId: "p-1",
          machine: { environmentId: "env-b", label: "Build box" },
        }),
        entry({ kind: "question", promptId: "q-1", label: null }),
      ],
      [],
      card,
    );
    expect(items.map((item) => text(item.description))).toEqual([
      "Only you can answer it, here or in the task's own thread. It goes from this app straight to Home, never through the agents. Never paste the value in chat.",
      "Only you can answer it, here or in the task's own thread. It goes from this app straight to Studio, never through the agents. Never paste the value in chat.",
      "Answer it in the task's own thread on that machine.",
    ]);
    expect(items[0]!.children).toEqual(<span>card</span>);
    expect(items[2]!.children).toBeUndefined();
    // A question or approval is answered on upstream's own cards; the answer card is not asked.
    expect(asked.map((value) => value.kind)).toEqual(["secret", "pairing"]);
  });

  it("a secret card answered there keeps its text and holds no card", () => {
    const [secret] = cards([entry({ kind: "secret", promptId: "s-1" })], [], () => null);
    expect(secret!.description).toBe(
      "Only you can answer it, in the task's own thread on that machine. Never paste the value in chat.",
    );
    expect(secret!.children).toBeUndefined();
  });

  it("the answer card is the task's own card on its machine, only for a connected machine", () => {
    const connected = ["env-a", "env-b"] as never;
    const linked = entry({
      kind: "secret",
      promptId: "s-1",
      machine: { environmentId: "env-b", label: "Build box" },
    });
    const here = promptMirrorAnswerCard(REF, connected)(linked) as unknown as Record<
      "card" | "machine",
      { type: unknown; props: unknown }
    >;
    const node = here.card;
    expect(node.type).toBe(PromptMirrorAnswer);
    // The banner names the machine the card is bound to, by its id here.
    expect(here.machine.type).toBe(PromptMirrorMachineName);
    expect(here.machine.props).toEqual({ environmentId: "env-b" });
    expect(node.props).toEqual({
      answer: {
        threadRef: { environmentId: "env-b", threadId: "thread-child" },
        kind: "secret",
        promptId: "s-1",
      },
    });
    expect(promptMirrorAnswerCard(REF, ["env-a"] as never)(linked)).toBeNull();
    expect(promptMirrorAnswerCard(REF, connected)(entry())).toBeNull();
  });

  it("needs-you steps share one block, each whole with its reason, and never count as prompts", () => {
    const step = (machine: unknown, patch: Partial<Record<keyof MirrorEntry, unknown>> = {}) =>
      entry({
        taskId: null,
        task: "back up photos",
        kind: "step",
        promptId: "step-1",
        label: "Allow the disk access prompt",
        why: "the backup reads the photos folder",
        machine,
        ...patch,
      });
    const long = "Open System Settings and allow screen recording for the helper. "
      .repeat(4)
      .trim();
    const linked = step({ environmentId: "env-b", label: "Build box" });
    const prompts = Array.from({ length: PROMPT_MIRROR_CARDS_SHOWN + 1 }, (_, index) =>
      entry({ promptId: `req-${index}` }),
    );
    const items = cards([...prompts, linked, step(null, { promptId: "step-2", label: long })]);
    expect(items.map((item) => item.id).slice(-2)).toEqual([
      "fork-prompt-mirror:more",
      "fork-prompt-mirror:steps",
    ]);
    expect(items.at(-2)!.title).toBe("1 more prompt waits in delegated tasks");
    const block = items.at(-1)!;
    expect(block.title).toBe("2 steps only you can take");
    // No line that cuts the step off, so no hover to read it.
    expect(block.description).toBeUndefined();
    const shown = text(block.children);
    for (const part of [
      "Allow the disk access prompt",
      "the backup reads the photos folder",
      long,
      "Recorded by “back up photos” on Build box. Only a person there can do it; mark it done on that machine's Waiting on you page.",
    ]) {
      expect(shown).toContain(part);
    }
    // This machine's step: its Done goes to this app's own server, and it opens the thread that
    // recorded it, unless that is the thread shown.
    const props = (parent: ScopedThreadRef) =>
      (
        promptMirrorAnswerCard(parent, ["env-a"] as never)(step(null)) as unknown as Record<
          "card",
          { props: unknown }
        >
      ).card.props;
    expect(props(REF)).toEqual({
      answer: {
        threadRef: { environmentId: "env-a", threadId: "thread-child" },
        kind: "step",
        promptId: "step-1",
      },
      opensThread: true,
    });
    expect(props({ ...REF, threadId: "thread-child" as ThreadId })).not.toHaveProperty(
      "opensThread",
    );
  });

  it("a task whose prompts are not known shows a card with the reason, never nothing", () => {
    const [unknown] = cards([
      entry({
        status: "unknown",
        kind: null,
        label: null,
        promptId: null,
        reason: "unreachable",
        machine: { environmentId: "env-b", label: "Build box" },
      }),
    ]);
    expect(unknown).toMatchObject({
      variant: "warning",
      title: "Task “fix the login test” on Build box: what it waits on is not known",
      description:
        "Not known because its machine cannot be reached now. It may be waiting on you; look in its thread.",
    });
  });

  it("shows the first cards one by one and counts the rest in one card", () => {
    const entries = Array.from({ length: PROMPT_MIRROR_CARDS_SHOWN + 2 }, (_, index) =>
      entry({ promptId: `req-${index}` }),
    );
    const items = cards(entries);
    expect(items).toHaveLength(PROMPT_MIRROR_CARDS_SHOWN + 1);
    expect(items.at(-1)).toMatchObject({
      id: "fork-prompt-mirror:more",
      title: "2 more prompts wait in delegated tasks",
    });
    expect(new Set(items.map((item) => item.id)).size).toBe(items.length);
    expect(cards(entries.slice(0, PROMPT_MIRROR_CARDS_SHOWN + 1)).at(-1)).toMatchObject({
      title: "1 more prompt waits in delegated tasks",
    });
    expect(cards([])).toEqual([]);
  });

  it("the count card counts tasks whose prompts are not known apart from waiting prompts", () => {
    const notKnown = (taskId: string) =>
      entry({
        taskId,
        status: "unknown",
        kind: null,
        label: null,
        promptId: null,
        reason: "older",
      });
    const shown = Array.from({ length: PROMPT_MIRROR_CARDS_SHOWN }, (_, index) =>
      entry({ promptId: `req-${index}` }),
    );
    // On main: "3 more prompts wait" and "1 more prompt waits", the not-known tasks counted as prompts.
    expect(
      cards([...shown, entry({ promptId: "req-x" }), notKnown("t-a"), notKnown("t-b")]).at(-1),
    ).toMatchObject({
      title: "1 more prompt waits in delegated tasks, and 2 more tasks may be waiting (not known)",
    });
    expect(cards([...shown, notKnown("t-a")]).at(-1)).toMatchObject({
      title: "1 more delegated task may be waiting (not known)",
    });
  });

  it("a linked machine this app is not connected to: the card says the prompt is answered there", () => {
    const linked = (kind: string, promptId: string) =>
      entry({
        kind,
        promptId,
        label: null,
        machine: { environmentId: "env-b", label: "Build box" },
      });
    const entries = [linked("approval", "req-1"), linked("question", "q-1")];
    // On main: "Answer it in the task's own thread on that machine.", as if the owner could here.
    for (const item of cards(entries)) {
      expect(item.description).toBe(
        "This app is not connected to Build box, so it is answered there, in the task's own thread. Connect Build box to this app to answer it here.",
      );
    }
    // Connected to that machine, or a task on this machine: answered in the task's own thread.
    for (const item of [...cards(entries, ["env-b"]), ...cards([entry()])]) {
      expect(item.description).toBe("Answer it in the task's own thread on that machine.");
    }
    // A secret keeps its own text (row 6), connected or not.
    expect(cards([linked("secret", "s-1")])[0]!.description).toBe(
      "Only you can answer it, in the task's own thread on that machine. Never paste the value in chat.",
    );
  });
});

describe("cards upstream already shows in the parent", () => {
  const child = (environmentId: string, id: string) =>
    ({ environmentId, id }) as unknown as { environmentId: EnvironmentId; id: ThreadId };
  const PARENT_ENV = "env-a" as EnvironmentId;
  const linked = (patch: Parameters<typeof entry>[0] = {}) =>
    entry({ machine: { environmentId: "env-b", label: "Build box" }, ...patch });
  /** Upstream lists `children`; this app is connected to `connected` (both machines by default). */
  const upstream = (
    children: ReadonlyArray<ReturnType<typeof child>>,
    connected: ReadonlyArray<string> = ["env-a", "env-b"],
    childQuestionsHidden = false,
  ) => ({
    children,
    connected: new Set(connected) as unknown as ReadonlySet<EnvironmentId>,
    childQuestionsHidden,
  });

  it("drops a question or approval whose task's thread upstream lists as asking this parent", () => {
    const here = entry();
    const there = linked({ taskId: "task-2", promptId: "q-1", kind: "question", label: null });
    const other = linked({ taskId: "task-3", childThreadId: "thread-other", promptId: "req-3" });
    // On main: every card stays, so the owner sees a read-only copy beside upstream's answerable one.
    expect(
      entriesNotShownHere(
        [here, there, other],
        PARENT_ENV,
        upstream([child("env-a", "thread-child"), child("env-b", "thread-child")]),
      ),
    ).toEqual([other]);
  });

  it("matches the task's own machine: the same thread id on another environment is not it", () => {
    const there = linked();
    expect(
      entriesNotShownHere([there], PARENT_ENV, upstream([child("env-a", "thread-child")])),
    ).toEqual([there]);
    expect(
      entriesNotShownHere([entry()], PARENT_ENV, upstream([child("env-b", "thread-child")])),
    ).toEqual([entry()]);
  });

  it("keeps the card of a machine this app is not connected to, though upstream still lists it", () => {
    // Upstream keeps a machine's last thread list when its connection drops, and loads a cached
    // one at start-up before it connects: the child still asks there, but nothing answers it here.
    const question = linked({ taskId: "task-2", promptId: "q-1", kind: "question", label: null });
    const entries = [linked(), question];
    const listed = [child("env-b", "thread-child")];
    // On the round-0 head: both dropped, so the owner saw only upstream's stale card.
    for (const connected of [["env-a"], []]) {
      const kept = entriesNotShownHere(entries, PARENT_ENV, upstream(listed, connected));
      expect(kept).toBe(entries);
      for (const item of cards(kept, connected)) {
        expect(item.description).toBe(
          "This app is not connected to Build box, so it is answered there, in the task's own thread. Connect Build box to this app to answer it here.",
        );
      }
    }
    // Connected again: upstream's card answers them, so the mirror's go.
    expect(entriesNotShownHere(entries, PARENT_ENV, upstream(listed))).toEqual([]);
    // A task on the parent's own machine, which this app is not connected to now, stays too.
    expect(
      entriesNotShownHere([entry()], PARENT_ENV, upstream([child("env-a", "thread-child")], [])),
    ).toEqual([entry()]);
  });

  it("keeps a child's question while upstream hides its banner; approvals still go", () => {
    // The parent waits on the owner, or a run stop is unresponsive: upstream shows no "Subagent
    // waiting" banner then, but its child approval cards still show.
    const question = linked({ taskId: "task-2", promptId: "q-1", kind: "question", label: null });
    const approval = linked();
    const listed = [child("env-b", "thread-child")];
    // On the round-0 head: the question was dropped, so it showed nowhere in the parent.
    expect(
      entriesNotShownHere([approval, question], PARENT_ENV, upstream(listed, undefined, true)),
    ).toEqual([question]);
    expect(entriesNotShownHere([approval, question], PARENT_ENV, upstream(listed))).toEqual([]);
  });

  it("keeps secrets, pairing codes and cards that are not known: upstream shows none of them", () => {
    const kept = [
      linked({ kind: "secret", promptId: "s-1", label: "GitHub token" }),
      linked({ kind: "pairing", promptId: "p-1", label: "Pair" }),
      linked({ status: "unknown", kind: null, promptId: null, label: null, reason: "unreachable" }),
    ];
    expect(
      entriesNotShownHere(kept, PARENT_ENV, upstream([child("env-b", "thread-child")])),
    ).toEqual(kept);
  });

  it("keeps the same list when nothing is dropped", () => {
    const entries = [entry()];
    expect(entriesNotShownHere(entries, PARENT_ENV, upstream([]))).toBe(entries);
    expect(entriesNotShownHere(entries, PARENT_ENV, upstream([child("env-a", "thread-x")]))).toBe(
      entries,
    );
    expect(entriesNotShownHere([], PARENT_ENV, upstream([child("env-a", "thread-child")]))).toEqual(
      [],
    );
  });
});

describe("prompt mirror reads", () => {
  it("reads again soon while cards show, slowly while none do, and after a failed read", () => {
    const read = { type: "read", mirror: mirror([entry()]) } as const;
    expect(nextPromptMirrorRead(read)).toBe(PROMPT_MIRROR_POLL_SHOWN_MS);
    expect(nextPromptMirrorRead({ type: "read", mirror: mirror([]) })).toBe(
      PROMPT_MIRROR_POLL_IDLE_MS,
    );
    expect(nextPromptMirrorRead({ type: "failed" })).toBe(PROMPT_MIRROR_POLL_IDLE_MS);
    expect(promptMirrorEntries(read)).toEqual([entry()]);
    expect(promptMirrorEntries({ type: "failed" })).toEqual([]);
  });

  it("cards that are only not known are read at the idle pace, not every 10 s", () => {
    const notKnown = entry({
      status: "unknown",
      kind: null,
      promptId: null,
      reason: "unreachable",
    });
    // On main: 10 s, so a down machine is tried again every 10 s for each open task.
    expect(nextPromptMirrorRead({ type: "read", mirror: mirror([notKnown]) })).toBe(
      PROMPT_MIRROR_POLL_IDLE_MS,
    );
    expect(nextPromptMirrorRead({ type: "read", mirror: mirror([notKnown, entry()]) })).toBe(
      PROMPT_MIRROR_POLL_SHOWN_MS,
    );
  });

  it("mirror calls that fail to load are a failed read, so the reads go on", async () => {
    // On main the load's rejection went unhandled and no next read was set.
    const gone = () => Promise.reject(new TypeError("Failed to fetch dynamically imported module"));
    expect(await readPromptMirrorWith(gone, REF)).toEqual({ type: "failed" });
    answer({ view: "mirror", mirror: mirror([entry()]) });
    expect(await readPromptMirrorWith(() => import("./promptMirrorApi"), REF)).toEqual({
      type: "read",
      mirror: mirror([entry()]),
    });
  });

  it("reads a thread's cards from the machine that holds it, on any connected machine", async () => {
    // On main: a thread on another machine than this app's own server was never read ("elsewhere").
    for (const environmentId of ["env-a", "env-other"]) {
      const ref = { ...REF, environmentId } as ScopedThreadRef;
      answer({ view: "mirror", mirror: mirror([entry()]) });
      expect(await readPromptMirror(ref)).toEqual({ type: "read", mirror: mirror([entry()]) });
      expect(rpc.readOwnerView).toHaveBeenLastCalledWith(
        environmentId,
        { view: "mirror", threadId: "thread-parent" },
        {},
      );
    }
  });

  it("an offline machine, an older server, or another thread's cards is a failed read", async () => {
    for (const body of [null, { view: "mirror", mirror: mirror([entry()], "thread-other") }]) {
      answer(body);
      expect(await readPromptMirror(REF)).toEqual({ type: "failed" });
    }
  });
});
