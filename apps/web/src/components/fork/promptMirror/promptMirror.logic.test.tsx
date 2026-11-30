// The prompt mirror's cards in a parent thread: what does each card say, when is the
// route read again, and which answers of the server count as cards (never a failed read)?
import type { MirrorEntry, PromptMirror, ScopedThreadRef } from "@t3tools/contracts";
import type { ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

const env = vi.hoisted(() => ({ primary: "env-a" as string | null, token: null as string | null }));

vi.mock("../../../state/environments", () => ({
  readPrimaryEnvironmentId: () => env.primary,
}));
vi.mock("../../../environments/primary/target", () => ({
  resolvePrimaryEnvironmentHttpUrl: (path: string, searchParams?: Record<string, string>) =>
    `http://server.test${path}?${new URLSearchParams(searchParams).toString()}`,
}));
vi.mock("../../../environments/primary/desktopAuth", () => ({
  readDesktopPrimaryBearerToken: async () => env.token,
}));

const { readPromptMirror } = await import("./promptMirrorApi");
const { PROMPT_MIRROR_CARDS_SHOWN, promptMirrorItems } = await import("./promptMirrorItems");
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

const text = (node: ReactNode) =>
  typeof node === "string" ? node : renderToStaticMarkup(node).replaceAll("&#x27;", "'");

const mirror = (entries: ReadonlyArray<MirrorEntry>, threadId = "thread-parent") =>
  ({ threadId, entries }) as unknown as PromptMirror;

const answer = (body: unknown, status = 200) =>
  vi.fn(async () => new Response(JSON.stringify(body), { status }));

afterEach(() => {
  vi.unstubAllGlobals();
  env.primary = "env-a";
});

describe("prompt mirror cards", () => {
  it("names the task, the machine, the kind and its label for an open prompt", () => {
    const [here, linked] = promptMirrorItems([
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

  it("a secret or pairing card says only the owner answers it, and never asks for its value", () => {
    const items = promptMirrorItems([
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
    const items = promptMirrorItems(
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
    const [secret] = promptMirrorItems([entry({ kind: "secret", promptId: "s-1" })], () => null);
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

  it("a task whose prompts are not known shows a card with the reason, never nothing", () => {
    const [unknown] = promptMirrorItems([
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
    const items = promptMirrorItems(entries);
    expect(items).toHaveLength(PROMPT_MIRROR_CARDS_SHOWN + 1);
    expect(items.at(-1)).toMatchObject({
      id: "fork-prompt-mirror:more",
      title: "2 more prompts wait in delegated tasks",
    });
    expect(new Set(items.map((item) => item.id)).size).toBe(items.length);
    expect(promptMirrorItems(entries.slice(0, PROMPT_MIRROR_CARDS_SHOWN + 1)).at(-1)).toMatchObject(
      { title: "1 more prompt waits in delegated tasks" },
    );
    expect(promptMirrorItems([])).toEqual([]);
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
      promptMirrorItems([
        ...shown,
        entry({ promptId: "req-x" }),
        notKnown("t-a"),
        notKnown("t-b"),
      ]).at(-1),
    ).toMatchObject({
      title: "1 more prompt waits in delegated tasks, and 2 more tasks may be waiting (not known)",
    });
    expect(promptMirrorItems([...shown, notKnown("t-a")]).at(-1)).toMatchObject({
      title: "1 more delegated task may be waiting (not known)",
    });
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
    // Another environment's thread: this app cannot ask its server, so it stops.
    expect(nextPromptMirrorRead({ type: "elsewhere" })).toBeNull();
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

  it("no primary environment known yet is a failed read, read again later, not another's", async () => {
    const fetch = answer(mirror([]));
    vi.stubGlobal("fetch", fetch);
    env.primary = null;
    // On main: "elsewhere", which stops the reads until the parent's shell changes.
    const read = await readPromptMirror(REF);
    expect(read).toEqual({ type: "failed" });
    expect(nextPromptMirrorRead(read)).toBe(PROMPT_MIRROR_POLL_IDLE_MS);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("mirror calls that fail to load are a failed read, so the reads go on", async () => {
    // On main the load's rejection went unhandled and no next read was set.
    const gone = () => Promise.reject(new TypeError("Failed to fetch dynamically imported module"));
    expect(await readPromptMirrorWith(gone, REF)).toEqual({ type: "failed" });
    vi.stubGlobal("fetch", answer(mirror([entry()])));
    expect(await readPromptMirrorWith(() => import("./promptMirrorApi"), REF)).toEqual({
      type: "read",
      mirror: mirror([entry()]),
    });
  });

  it("reads the parent's cards from its own server, by thread id", async () => {
    const fetch = answer(mirror([entry()]));
    vi.stubGlobal("fetch", fetch);
    expect(await readPromptMirror(REF)).toEqual({ type: "read", mirror: mirror([entry()]) });
    expect(fetch).toHaveBeenCalledWith(
      "http://server.test/api/fork/prompt-mirror?threadId=thread-parent",
      expect.anything(),
    );
  });

  it("a thread on another environment is not read there", async () => {
    const fetch = answer(mirror([]));
    vi.stubGlobal("fetch", fetch);
    env.primary = "env-other";
    expect(await readPromptMirror(REF)).toEqual({ type: "elsewhere" });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("an older server, a refusal, a failed call, another shape or thread is a failed read", async () => {
    for (const fetch of [
      answer("Not Found", 404),
      answer("Forbidden", 403),
      vi.fn(async () => {
        throw new TypeError("network");
      }),
      answer({ entries: [] }),
      answer(mirror([entry({ secretValue: "x", status: "answered" })])),
      answer(mirror([entry()], "thread-other")),
    ]) {
      vi.stubGlobal("fetch", fetch);
      expect(await readPromptMirror(REF)).toEqual({ type: "failed" });
    }
  });
});
