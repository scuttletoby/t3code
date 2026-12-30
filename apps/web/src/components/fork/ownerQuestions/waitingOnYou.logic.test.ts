import { Cause } from "effect";
import { AsyncResult } from "effect/reactivity";
import { describe, expect, it } from "vite-plus/test";

import { readOfDetail } from "./waitingOnYou.logic";

describe("readOfDetail", () => {
  const detail = {
    comments: [{ body: "Owner decision: yes." }],
    events: [
      {
        kind: "labeled" as const,
        detail: "status:needs-owner-decision",
        actor: { login: "github-actions", name: null, avatarUrl: null, isBot: true },
        createdAt: "2026-11-02T00:00:00Z",
      },
      { kind: "closed" as const, detail: null, actor: null, createdAt: "2026-11-03T00:00:00Z" },
    ],
  };

  it("gives the comments and label events a read returned", () => {
    expect(readOfDetail(AsyncResult.success(detail))).toEqual({
      comments: detail.comments,
      labelEvents: [
        { label: "status:needs-owner-decision", byBot: true, createdAt: "2026-11-02T00:00:00Z" },
      ],
    });
  });

  it("is not known yet while the first read runs", () => {
    expect(readOfDetail(AsyncResult.initial(true))).toBeNull();
    expect(readOfDetail(AsyncResult.failure(Cause.fail("offline"), { waiting: true }))).toBe(null);
  });

  it("keeps a failed read distinct from an unanswered question", () => {
    const read = readOfDetail(AsyncResult.failure(Cause.fail("offline")));
    expect(read).toBe("unavailable");
    expect(readOfDetail(AsyncResult.success({ comments: [], events: [] }))).toEqual({
      comments: [],
      labelEvents: [],
    });
  });
});
