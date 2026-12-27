import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import { EnvironmentId, ProjectId, RunId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { describe, expect, it } from "vite-plus/test";

import { makeThreadShellFixture } from "../../test-fixtures";
import { assistantThreadMood } from "./assistantThreadMood";
import { homeFaceBottom } from "./homeFace.logic";

const completedAt = "2026-06-01T10:00:00.000Z";

function mood(overrides: Partial<EnvironmentThreadShell>) {
  return assistantThreadMood(
    makeThreadShellFixture({
      environmentId: EnvironmentId.make("environment-1"),
      projectId: ProjectId.make("project-1"),
      id: ThreadId.make("assistant"),
      title: "Assistant",
      lastVisitedAt: "2026-06-01T09:00:00.000Z",
      ...overrides,
    }),
  );
}

const run = (status: "completed" | "interrupted") => ({
  runId: RunId.make("run-1"),
  status,
  requestedAt: completedAt,
  startedAt: completedAt,
  completedAt,
  assistantMessageId: null,
});

describe("what the assistant's face says", () => {
  it("is new after a reply, until its thread is opened", () => {
    expect(mood({})).toBe("quiet");
    expect(mood({ latestRun: run("completed") })).toBe("new");
    expect(mood({ latestRun: run("completed"), lastVisitedAt: "2026-06-01T11:00:00.000Z" })).toBe(
      "quiet",
    );
    expect(mood({ latestRun: run("interrupted") })).toBe("quiet");
  });

  it("is a question before a new reply", () => {
    expect(mood({ hasPendingApprovals: true })).toBe("question");
    expect(mood({ hasPendingUserInput: true, latestRun: run("completed") })).toBe("question");
  });
});

describe("where the face sits over the home list", () => {
  const phone = {
    android: true,
    safeBottom: 24,
    tabsClearance: 104,
    floatingTabs: false,
    fabTop: 0,
    noticeClearance: 0,
  };

  it("stays above the New thread button, the tab bar and a notice", () => {
    expect(homeFaceBottom(phone)).toBe(36);
    expect(homeFaceBottom({ ...phone, fabTop: 92 })).toBe(104);
    expect(homeFaceBottom({ ...phone, floatingTabs: true })).toBe(104);
    expect(homeFaceBottom({ ...phone, android: false })).toBe(104);
    expect(homeFaceBottom({ ...phone, fabTop: 92, noticeClearance: 160 })).toBe(160);
  });
});
