import { Cause, Option } from "effect";
import { AsyncResult } from "effect/reactivity";
import { describe, expect, it, vi } from "vite-plus/test";

import {
  savedVerdicts,
  saveVerdicts,
  verdictKey,
  needsDetailRead,
  needsLabelledList,
  hideAnswered,
  readOfDetail,
} from "./waitingOnYou.logic";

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

  it("keeps the last answer or lack of one when a refresh fails", () => {
    for (const comments of [detail.comments, []]) {
      const previous = AsyncResult.success({ ...detail, comments });
      const result = AsyncResult.failure(Cause.fail("rate limited"), {
        previousSuccess: Option.some(previous),
      });
      expect(readOfDetail(result)).toMatchObject({ comments, stale: true });
    }
  });

  it("keeps a failed read distinct from an unanswered question", () => {
    const read = readOfDetail(AsyncResult.failure(Cause.fail("offline")));
    expect(read).toBe("unavailable");
    expect(readOfDetail(AsyncResult.failure(Cause.fail("offline")), "waiting")).toEqual({
      comments: [],
      labelEvents: [],
      stale: true,
    });
    expect(readOfDetail(AsyncResult.initial(true), "waiting")).toMatchObject({ stale: true });
    expect(
      hideAnswered(
        "answered",
        {
          updatedAt: "2026-01-01T10:00:00Z",
          commentCount: 1,
          state: { category: "open", name: "Open" },
          labels: [],
        },
        null,
      ),
    ).toBe(true);
    expect(readOfDetail(AsyncResult.success({ comments: [], events: [] }))).toEqual({
      comments: [],
      labelEvents: [],
    });
  });
});

it("skips a redundant labelled search only after a complete live listing", () => {
  const full = { nextCursors: {}, errors: [] };
  const saved = { ...full, saved: true };
  expect(needsLabelledList(undefined, false)).toBe(false);
  expect(needsLabelledList(full, false)).toBe(false);
  expect(needsLabelledList(saved, false)).toBe(true);
  expect(needsLabelledList(undefined, true)).toBe(true);
  expect(needsLabelledList({ ...full, nextCursors: { repo: "more" } }, false)).toBe(true);
});

it("hides only the posted revision and checks a new comment or a new ask at the same URL", () => {
  const row = {
    url: "https://example.org/repo/issues/1",
    updatedAt: "2026-01-01T10:00:00Z",
    commentCount: 0,
    state: { category: "open", name: "Open" },
    labels: [],
  } as const;
  let raw = "bad";
  vi.stubGlobal("sessionStorage", {
    getItem: () => raw,
    setItem: (_key: string, value: string) => {
      raw = value;
    },
  });
  let saved: ReturnType<typeof savedVerdicts>;
  try {
    expect(savedVerdicts().size).toBe(0);
    saveVerdicts(new Map([[verdictKey(row), "posted"]]));
    saved = savedVerdicts();
  } finally {
    vi.unstubAllGlobals();
  }
  const posted = saved.get(verdictKey(row));
  expect(hideAnswered(posted, row, null)).toBe(true);
  expect(hideAnswered(posted, row, row)).toBe(true);
  expect(needsDetailRead(row, row)).toBe(false);
  const comment = { ...row, commentCount: 1 };
  expect(needsDetailRead(comment, row)).toBe(true);
  const again = {
    ...comment,
    updatedAt: "2026-01-01T10:01:00Z",
    labels: [{ name: "status:needs-owner-decision", color: null }],
  };
  expect(hideAnswered(saved.get(verdictKey(again)), again, row)).toBe(false);
  expect(hideAnswered(posted, row, again)).toBe(false);
  expect(needsDetailRead(again, comment)).toBe(true);
  expect(needsDetailRead(comment, again)).toBe(false);
});
