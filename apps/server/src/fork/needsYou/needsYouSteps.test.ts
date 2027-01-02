// The rules for steps only a person at this machine can take: what is recorded or refused, that
// each step is settled once, and that a thread sees only its own steps.
import { describe, expect, it } from "@effect/vitest";

import {
  KEEP_SETTLED_MS,
  MAX_OPEN,
  MAX_OPEN_PER_THREAD,
  STEP_MAX,
  openStepsForPage,
  ownStep,
  recordStep,
  settleStep,
  type StepRecord,
} from "./needsYouSteps.ts";

const NOW = 1_800_000_000_000;

const open = (id: string, threadId: string, step = `step ${id}`, createdAt = NOW): StepRecord => ({
  id,
  threadId,
  step,
  why: "",
  createdAt,
  state: "open",
  settledAt: null,
});

const ASK = { blocks: "this_task", until: "the dialog is gone" } as const;

const record = (records: ReadonlyArray<StepRecord>, threadId: string, step: string, why = "") =>
  recordStep(records, { threadId, step, why, ask: ASK, now: NOW, newId: "step_new" });

describe("recordStep", () => {
  it("records a step as one plain line, with its why", () => {
    const result = record([], "thread:a", "  Open System Settings →\n Privacy​, allow T3  ", "a\tb");
    expect(result.type).toBe("recorded");
    if (result.type !== "recorded") return;
    expect(result.record).toEqual({
      id: "step_new",
      threadId: "thread:a",
      step: "Open System Settings → Privacy , allow T3",
      why: "a b",
      ...ASK,
      createdAt: NOW,
      state: "open",
      settledAt: null,
    });
    expect(result.records).toEqual([result.record]);
  });

  it("refuses long steps instead of saving part of them", () => {
    const result = record([], "thread:a", "x".repeat(STEP_MAX + 50));
    expect(result.type).toBe("refused");
  });

  it("keeps the complete code and safe link and distinguishes a replacement code", () => {
    const input = {
      threadId: "thread:a",
      step: "Enter the code",
      why: "",
      now: NOW,
      newId: "step_1",
      link: "https://example.org/login",
      code: "A  B-123",
      ask: ASK,
    };
    const first = recordStep([], input);
    expect(first).toMatchObject({
      type: "recorded",
      record: { link: input.link, code: input.code },
    });
    if (first.type !== "recorded") return;
    expect(recordStep(first.records, { ...input, newId: "step_2", code: "CDE" }).type).toBe(
      "recorded",
    );
    expect(recordStep([], { ...input, link: "javascript:alert(1)" }).type).toBe("refused");
  });

  it("refuses an empty step", () => {
    expect(record([], "thread:a", " \n\t ")).toEqual({
      type: "refused",
      reason: "the step is empty",
    });
  });

  it("refuses a step or why that holds a token shape, and points to request_secret", () => {
    const before = [open("step_1", "thread:a", "Allow the dialog")];
    const stored = JSON.stringify(before);
    for (const [step, why] of [
      ["Paste the key into the prompt", "it is ghp_abcdefghijklmnopqrstuvwxyz0123456789"],
      ["Use Bearer abcdefghijklmnop0123 to sign in", ""],
      // Folding to one line must not hide a key block that spans lines.
      [
        "Allow the dialog",
        "-----BEGIN OPENSSH PRIVATE KEY-----\nb3Blbn\n-----END OPENSSH PRIVATE KEY-----",
      ],
    ] as const) {
      const result = record(before, "thread:a", step, why);
      expect(result.type).toBe("refused");
      expect(result.type === "refused" && result.reason).toContain("request_secret");
    }
    expect(JSON.stringify(before)).toBe(stored);
  });

  it("answers the same thread's same open step as already there, not a second one", () => {
    const first = open("step_1", "thread:a", "Allow the dialog");
    expect(record([first], "thread:a", "Allow   the dialog")).toEqual({
      type: "already",
      record: first,
    });
    // Another thread's same words are its own step.
    expect(record([first], "thread:b", "Allow the dialog").type).toBe("recorded");
  });

  it("records a step again once the earlier one was done", () => {
    const done: StepRecord = {
      ...open("step_1", "thread:a", "Allow it"),
      state: "done",
      settledAt: NOW,
    };
    expect(record([done], "thread:a", "Allow it").type).toBe("recorded");
  });

  it("refuses over the thread's and the machine's limits of open steps", () => {
    const mine = Array.from({ length: MAX_OPEN_PER_THREAD }, (_, i) => open(`m${i}`, "thread:a"));
    expect(record(mine, "thread:a", "one more").type).toBe("refused");
    expect(record(mine, "thread:b", "one more").type).toBe("recorded");
    const full = Array.from({ length: MAX_OPEN }, (_, i) => open(`f${i}`, `thread:${i}`));
    const refused = record(full, "thread:new", "one more");
    expect(refused.type === "refused" && refused.reason).toContain(`${MAX_OPEN} open steps`);
  });

  it("drops settled steps older than a week when it writes", () => {
    const old: StepRecord = {
      ...open("old", "thread:a"),
      state: "done",
      settledAt: NOW - KEEP_SETTLED_MS,
    };
    const recent: StepRecord = {
      ...open("recent", "thread:a"),
      state: "withdrawn",
      settledAt: NOW - 1,
    };
    const result = record([old, recent], "thread:a", "new");
    expect(result.type === "recorded" && result.records.map((r) => r.id)).toEqual([
      "recent",
      "step_new",
    ]);
  });
});

describe("settleStep", () => {
  const steps = [open("step_1", "thread:a"), open("step_2", "thread:b")];

  it("a person's Done settles any open step once", () => {
    const done = settleStep(steps, { id: "step_2", by: { kind: "person" }, now: NOW + 5 });
    expect(done.type).toBe("settled");
    if (done.type !== "settled") return;
    expect(done.record).toMatchObject({ id: "step_2", state: "done", settledAt: NOW + 5 });
    expect(done.records.map((r) => r.state)).toEqual(["open", "done"]);
    // Done twice (two clients): the second changes nothing.
    expect(
      settleStep(done.records, { id: "step_2", by: { kind: "person" }, now: NOW + 9 }),
    ).toEqual({
      type: "already",
      record: done.record,
    });
    // The thread withdraws it after the person did it: still done.
    const late = settleStep(done.records, {
      id: "step_2",
      by: { kind: "thread", threadId: "thread:b" },
      now: NOW + 9,
    });
    expect(late.type === "already" && late.record.state).toBe("done");
  });

  it("a thread withdraws only its own step; another's reads as unknown", () => {
    expect(
      settleStep(steps, { id: "step_2", by: { kind: "thread", threadId: "thread:a" }, now: NOW }),
    ).toEqual({ type: "unknown" });
    const withdrawn = settleStep(steps, {
      id: "step_1",
      by: { kind: "thread", threadId: "thread:a" },
      now: NOW,
    });
    expect(withdrawn.type === "settled" && withdrawn.record.state).toBe("withdrawn");
  });

  it("an id that is not there is unknown", () => {
    expect(settleStep(steps, { id: "nope", by: { kind: "person" }, now: NOW })).toEqual({
      type: "unknown",
    });
  });
});

describe("ownStep and openStepsForPage", () => {
  it("a thread reads only its own step", () => {
    const steps = [open("step_1", "thread:a")];
    expect(ownStep(steps, { id: "step_1", threadId: "thread:a", now: NOW })?.id).toBe("step_1");
    expect(ownStep(steps, { id: "step_1", threadId: "thread:b", now: NOW })).toBeNull();
  });

  it("the page gets the open steps, oldest first, with each thread's title", () => {
    const steps: ReadonlyArray<StepRecord> = [
      open("late", "thread:a", "second", NOW + 10),
      { ...open("gone", "thread:a"), state: "done", settledAt: NOW },
      open("early", "thread:b", "first", NOW),
    ];
    expect(
      openStepsForPage(steps, (threadId) => (threadId === "thread:a" ? "Build" : null)),
    ).toEqual([
      {
        id: "early",
        step: "first",
        why: "",
        threadId: "thread:b",
        threadTitle: null,
        createdAt: NOW,
      },
      {
        id: "late",
        step: "second",
        why: "",
        threadId: "thread:a",
        threadTitle: "Build",
        createdAt: NOW + 10,
      },
    ]);
  });
});
