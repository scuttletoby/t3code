/**
 * Fork: which handoff ids `t3_thread_import` refuses before anything names a folder or git ref
 * with them. The refusal on the server's /mcp is in ../mcpT3ToolFilter.test.ts.
 */
import { describe, expect, it } from "@effect/vitest";

import { unsafeHandoffImport } from "./handoffImportId.ts";

const importWith = (handoffId: unknown) => ({
  name: "t3_thread_import",
  arguments: { source: { environmentId: "there", threadId: "thread-there", handoffId } },
});

describe("the handoff id of a thread import", () => {
  it.each([
    ["../../outside", true],
    ["a/b", true],
    ["..", true],
    [".hidden", true],
    ["a b", true],
    ["a..b", true],
    ["main@{1}", true],
    ["a~1", true],
    ["a:b", true],
    ["a\\b", true],
    ["-leading-dash", true],
    ["_leading-underscore", true],
    ["aé", true],
    // T3's own ids (32 hex digits), older dashed ones, and the ones tests use pass.
    ["0f1e2d3c4b5a69788796a5b4c3d2e1f0", false],
    ["0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", false],
    ["handoff-1", false],
    ["handoff_alias", false],
    // Read trimmed, as the tool's schema keeps it.
    ["  handoff-1  ", false],
    // Missing, blank or not text: the tool's own schema refuses it.
    [undefined, false],
    ["   ", false],
    [42, false],
  ])("%j unsafe: %s", (handoffId, unsafe) => {
    expect(unsafeHandoffImport("t3_thread_import", importWith(handoffId))).toBe(unsafe);
  });

  it("another tool, or a call with no arguments, is not an import", () => {
    expect(unsafeHandoffImport("t3_thread_launch", importWith("../x"))).toBe(false);
    expect(unsafeHandoffImport("t3_thread_import", { name: "t3_thread_import" })).toBe(false);
    expect(unsafeHandoffImport("t3_thread_import", undefined)).toBe(false);
  });
});
