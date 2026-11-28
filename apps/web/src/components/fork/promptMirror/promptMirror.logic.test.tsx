// The prompt mirror's cards in a parent thread: what does each card say, when is the
// route read again, and which answers of the server count as cards (never a failed read)?
import type { MirrorEntry, PromptMirror, ScopedThreadRef } from "@t3tools/contracts";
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
const {
  nextPromptMirrorRead,
  promptMirrorEntries,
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
