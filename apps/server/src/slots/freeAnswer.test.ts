// oxlint-disable effecttsgo/node-builtin-import -- reads the shared fixtures file of the kit.
/**
 * Fork (dynamic slots D8): does the TypeScript free/v1 reader give every answer the same verdict as the
 * kit's Python reader? Both run packages/shared/src/capacity/free-fixtures.json (free_contract.test.py runs the
 * Python side), so a case added there is checked here too.
 */
import * as NodeFS from "node:fs";

import { assert, describe, it } from "@effect/vitest";

import { FREE_MAX_BYTES, judgeFree } from "./freeAnswer.ts";

interface FreeCase {
  readonly name: string;
  readonly exit: number | null;
  readonly stdout: string;
  readonly verdict: "free" | "busy" | "unavailable";
  readonly needMb?: number;
  readonly padTo?: number;
}

const fixtures = JSON.parse(
  NodeFS.readFileSync(
    new URL("../../../../packages/shared/src/capacity/free-fixtures.json", import.meta.url),
    "utf8",
  ),
) as { readonly now: string; readonly cases: ReadonlyArray<FreeCase> };
const nowMs = Date.parse(fixtures.now);

describe("free/v1 answers (free-fixtures.json)", () => {
  it("has the shared cases", () => {
    assert.isAbove(fixtures.cases.length, 20);
  });

  it.each(fixtures.cases)("$name", (fixture) => {
    const stdout =
      fixture.padTo === undefined
        ? fixture.stdout
        : fixture.stdout.replace("PAD", "x".repeat(fixture.padTo - fixture.stdout.length + 3));
    if (fixture.padTo !== undefined) assert.strictEqual(stdout.length, fixture.padTo);
    const judged = judgeFree(fixture.exit, stdout, nowMs, fixture.needMb);
    assert.strictEqual(judged.verdict, fixture.verdict);
    if (judged.verdict !== "free") assert.notStrictEqual(judged.reason.trim(), "");
  });
});

describe("free/v1 answers (this reader)", () => {
  it("a busy reason is one line of at most 200 characters", () => {
    const judged = judgeFree(
      75,
      JSON.stringify({
        v: 1,
        free: false,
        reason: `  heavy\n jobs ${"x".repeat(300)}`,
        at: "2026-11-15T05:00:00Z",
      }),
      nowMs,
    );
    assert.strictEqual(judged.verdict, "busy");
    if (judged.verdict === "busy") {
      assert.isTrue(judged.reason.startsWith("heavy jobs x"));
      assert.strictEqual(judged.reason.length, 200);
    }
  });

  it("counts bytes, not characters, against the limit", () => {
    const head = '{"v": 1, "free": true, "at": "2026-11-15T05:00:00Z", "pad": "';
    // Two bytes per "é": within the limit in characters, past it in bytes.
    const pad = "é".repeat(Math.ceil((FREE_MAX_BYTES - head.length) / 2));
    const judged = judgeFree(0, `${head}${pad}"}`, nowMs);
    assert.deepStrictEqual(judged, {
      verdict: "unavailable",
      reason: `more than ${FREE_MAX_BYTES} bytes on stdout`,
    });
  });
});
