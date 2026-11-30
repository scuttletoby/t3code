// What the "Waiting on you" page shows of the steps only a person at a machine can take.
import { ThreadId } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import { needsYouStepsView } from "./needsYouSteps.logic";

const step = (id: string, extra: { why?: string; threadTitle?: string | null } = {}) => ({
  id,
  step: `Do ${id}`,
  why: extra.why ?? "",
  threadId: ThreadId.make(`thread:${id}`),
  threadTitle: extra.threadTitle ?? null,
  createdAt: 1,
});

describe("needsYouStepsView", () => {
  it("shows nothing while loading", () => {
    expect(needsYouStepsView({ type: "loading" }, "Desk")).toEqual({ rows: [], problem: null });
  });

  it("gives each open step a row naming the machine, with why and the asking thread", () => {
    const view = needsYouStepsView(
      {
        type: "loaded",
        answer: {
          state: "read",
          steps: [
            step("a", { why: "Screen capture needs it", threadTitle: "Build" }),
            step("b", { why: "It asked for a key!" }),
            step("c"),
          ],
        },
      },
      "Desk",
    );
    expect(view.problem).toBeNull();
    expect(view.rows).toEqual([
      {
        id: "a",
        title: "Needs you at Desk",
        step: "Do a",
        detail: 'Screen capture needs it. Asked by the thread "Build".',
      },
      { id: "b", title: "Needs you at Desk", step: "Do b", detail: "It asked for a key!" },
      { id: "c", title: "Needs you at Desk", step: "Do c", detail: "" },
    ]);
  });

  it("hides a step pressed Done here until the next read", () => {
    const view = needsYouStepsView(
      { type: "loaded", answer: { state: "read", steps: [step("a"), step("b")] } },
      "Desk",
      new Set(["a"]),
    );
    expect(view.rows.map((row) => row.id)).toEqual(["b"]);
  });

  it("names a failed read and an unreadable file, never showing them as nothing waiting", () => {
    expect(needsYouStepsView({ type: "loaded", answer: null }, "Desk").problem).toContain(
      "Could not read the steps that need you at Desk",
    );
    expect(
      needsYouStepsView(
        { type: "loaded", answer: { state: "unreadable", issue: "it is not JSON" } },
        "Desk",
      ).problem,
    ).toBe("The steps that need you at Desk cannot be read: it is not JSON.");
  });
});
