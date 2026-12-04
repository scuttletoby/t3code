// @effect-diagnostics nodeBuiltinImport:off - real scratch files, laid out as the gardener writes them.
// Fork (fleet activity): each project's gardener and its last run, for the gardener row. Each test
// names the question it answers.
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import { assert, describe, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as TestClock from "effect/testing/TestClock";

import { GARDENER_LATE_MS, readGardenerRuns } from "./gardenerRuns.ts";

const NOW = Date.parse("2026-12-04T12:00:00Z");
/** Just over two days (GARDENER_LATE_MS) before NOW: a late run. */
const LATE_RUN = "2026-12-02T11:59:59.999Z";
const state = (changes: Record<string, unknown>) => ({
  version: 1,
  doneDay: "2026-12-04",
  lastRun: "2026-12-04T05:00:00+00:00",
  findings: 0,
  issue: 7,
  reportRepo: "owner/repo",
  reportPending: false,
  reportTries: 0,
  ...changes,
});

/** A home with the machine file and each project's state (a string: written as is). */
const scratch = (machineFile: unknown, states: Record<string, unknown>) => {
  const home = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "gardener-runs-"));
  const path = NodePath.join(home, "machine.json");
  NodeFS.writeFileSync(path, JSON.stringify(machineFile));
  for (const [name, body] of Object.entries(states)) {
    const dir = NodePath.join(home, "state", name);
    NodeFS.mkdirSync(dir, { recursive: true });
    NodeFS.writeFileSync(
      NodePath.join(dir, "state.json"),
      typeof body === "string" ? body : JSON.stringify(body),
    );
  }
  return { home, path };
};

const project = (name: string, extra: Record<string, unknown> = {}) => ({
  name,
  reportRepo: "owner/repo",
  checks: [],
  ...extra,
});

describe("readGardenerRuns", () => {
  it.effect(
    "gives each project's last run: ok, findings or failed, the thread and the issue link",
    () =>
      Effect.gen(function* () {
        yield* TestClock.setTime(NOW);
        assert.strictEqual(NOW - Date.parse(LATE_RUN), GARDENER_LATE_MS + 1);
        const { home, path } = scratch(
          {
            version: 1,
            gardener: {
              stateDir: "~/state",
              projects: [
                project("clean", { thread: "thread-g" }),
                project("busy"),
                project("pending"),
                project("late"),
                project("broken"),
                project("moved", { reportRepo: "owner/other" }),
                project("new"),
                project("Bad Name"),
              ],
            },
          },
          {
            clean: state({}),
            busy: state({ findings: 12 }),
            pending: state({ findings: 3, reportPending: true }),
            late: state({ lastRun: LATE_RUN }),
            broken: "{not json",
            moved: state({}),
          },
        );
        const runs = yield* readGardenerRuns(path, home);
        const short = (runs ?? []).map((run) => [
          run.name,
          run.result,
          run.findings,
          run.threadId,
          run.reportUrl,
        ]);
        assert.deepStrictEqual(short, [
          ["clean", "ok", 0, "thread-g", "https://github.com/owner/repo/issues/7"],
          ["busy", "findings", 12, null, "https://github.com/owner/repo/issues/7"],
          ["pending", "failed", 3, null, "https://github.com/owner/repo/issues/7"],
          ["late", "failed", 0, null, "https://github.com/owner/repo/issues/7"],
          ["broken", "failed", 0, null, null],
          // The state's report went to another repository than the config names now: no link.
          ["moved", "ok", 0, null, null],
          // Not run yet: no result, no time.
          ["new", null, 0, null, null],
        ]);
        assert.strictEqual(runs?.[0]?.lastRunAt, Date.parse("2026-12-04T05:00:00Z"));
        assert.match(runs?.[2]?.why ?? "", /report issue was not written/u);
        assert.match(runs?.[3]?.why ?? "", /no run for over two days/u);
      }),
  );

  it.effect("gives nothing where no gardener is set up or the machine file is missing", () =>
    Effect.gen(function* () {
      const { home, path } = scratch({ version: 1, cleaner: {} }, {});
      assert.isUndefined(yield* readGardenerRuns(path, home));
      assert.isUndefined(yield* readGardenerRuns(NodePath.join(home, "missing.json"), home));
      assert.isUndefined(yield* readGardenerRuns(null, home));
    }),
  );
});
