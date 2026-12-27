/**
 * Fork (issue 880): `wait_list`'s armed rows. Questions: does scope `thread` list only the pull
 * requests that wake the caller and `project` every one of its project? Is nothing listed while
 * the sweep is off, and does a failed sweep, or a repository left out, say so? Who answers a
 * blocked head: its live writer, the slot filler, or nobody yet?
 */
import { describe, expect, it } from "@effect/vitest";
import { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";

import {
  armedRowsFor,
  judgeBlockAnswer,
  publishArmedReport,
  TAKEOVER_MINUTES,
} from "./armedRows.ts";
import type { ArmedRow } from "./armedSweep.ts";

const PROJECT = ProjectId.make("project-1");
const ME = ThreadId.make("thread-me");
const OTHER = ThreadId.make("thread-other");

const row = (
  number: number,
  threadId: ThreadId | null,
  projectId: ProjectId | null,
  notGreenSince: number | null = 0,
): ArmedRow => ({
  pullRequest: `acme/app#${number}`,
  url: `https://github.com/acme/app/pull/${number}`,
  title: `Change ${number}`,
  head: "abcdef1",
  state: "red",
  detail: "failing: test",
  notGreenSince,
  threadId,
  projectId,
  wake: "sent",
  writer: true,
  wokenAt: null,
});

describe("armedRowsFor", () => {
  it("lists the caller's rows, or its project's", () => {
    publishArmedReport({
      mode: "on",
      sweptAt: 60_000,
      pullRequests: [
        row(1, ME, PROJECT),
        row(2, OTHER, PROJECT),
        row(3, null, ProjectId.make("p2")),
      ],
    });
    const mine = armedRowsFor({ threadId: ME, projectId: PROJECT });
    expect(mine?.pullRequests.map((entry) => entry.pullRequest)).toEqual(["acme/app#1"]);
    expect(mine).toMatchObject({ mode: "on", sweptAt: "1970-01-01T00:01:00.000Z" });
    expect(mine?.pullRequests[0]).toEqual(
      expect.objectContaining({ notGreenSince: "1970-01-01T00:00:00.000Z" }),
    );
    expect(mine?.pullRequests[0]).not.toHaveProperty("projectId");
    const project = armedRowsFor({ threadId: ME, projectId: PROJECT, scope: "project" });
    expect(project?.pullRequests.map((entry) => entry.pullRequest)).toEqual([
      "acme/app#1",
      "acme/app#2",
    ]);
  });

  it("lists the longest not green first, each with its age at the sweep", () => {
    publishArmedReport({
      mode: "on",
      sweptAt: 90 * 60_000,
      pullRequests: [
        row(1, ME, PROJECT, 80 * 60_000),
        row(2, ME, PROJECT, null),
        row(3, ME, PROJECT, 0),
      ],
    });
    const rows = armedRowsFor({ threadId: ME, projectId: PROJECT })?.pullRequests;
    expect(rows?.map((entry) => [entry.pullRequest, entry.notGreenMinutes])).toEqual([
      ["acme/app#3", 90],
      ["acme/app#1", 10],
      ["acme/app#2", null],
    ]);
  });

  it("says nothing while the sweep is off; a failed sweep's error is listed", () => {
    publishArmedReport(null);
    expect(armedRowsFor({ threadId: ME, projectId: PROJECT })).toBeUndefined();
    publishArmedReport({
      mode: "dry",
      sweptAt: 0,
      error: "the last sweep failed",
      pullRequests: [],
    });
    expect(armedRowsFor({ threadId: ME, projectId: PROJECT })).toMatchObject({
      mode: "dry",
      error: "the last sweep failed",
      pullRequests: [],
    });
  });

  it("a repository left out of a good sweep is said in the error field", () => {
    publishArmedReport({
      mode: "on",
      sweptAt: 0,
      warning: "left out: acme/big: more than 200 open pull requests of ours, the rest not read",
      pullRequests: [row(1, ME, PROJECT)],
    });
    expect(armedRowsFor({ threadId: ME, projectId: PROJECT })).toMatchObject({
      error: "left out: acme/big: more than 200 open pull requests of ours, the rest not read",
      pullRequests: [{ pullRequest: "acme/app#1" }],
    });
  });
});

describe("judgeBlockAnswer", () => {
  const MIN = 60_000;
  const blocked = (extra: Partial<ArmedRow>): ArmedRow => ({
    ...row(1, ME, PROJECT),
    state: "blocked",
    wokenAt: 10 * MIN,
    ...extra,
  });
  const input = { repository: "acme/app", number: 1, head: "abcdef1234", followed: true };
  const at = (rows: ReadonlyArray<ArmedRow>, nowMs: number, firstSeenMs = 0) =>
    judgeBlockAnswer(input, {
      report: { mode: "on", sweptAt: 10 * MIN, pullRequests: rows },
      sweepOn: true,
      firstSeenMs,
      nowMs,
    }).by;

  it("the woken writer answers until the takeover, then the slot filler", () => {
    expect(at([blocked({})], 11 * MIN)).toBe("writer");
    expect(at([blocked({})], (10 + TAKEOVER_MINUTES) * MIN)).toBe("filler");
  });

  it("the slot filler answers when no linking thread is live or the wake is capped", () => {
    expect(at([blocked({ writer: false })], 11 * MIN)).toBe("filler");
    expect(at([blocked({ wake: "capped" })], 11 * MIN)).toBe("filler");
  });

  it("a head the sweep has not judged yet waits for it; one it judged and did not list is the filler's", () => {
    expect(at([], 11 * MIN, 10 * MIN + 1)).toBe("pending");
    expect(at([], 11 * MIN, 9 * MIN)).toBe("filler");
  });
});
