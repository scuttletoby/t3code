import { describe, expect, it } from "vite-plus/test";

import { CodexShadowHomeFileSystemError } from "./CodexHomeLayout.ts";
import { codexCheckFailureMessage } from "./CodexManagedProvider.ts";

describe("codexCheckFailureMessage", () => {
  it("names the real reason a managed Codex check failed", () => {
    const cause = new CodexShadowHomeFileSystemError({
      sharedHomePath: "C:\\Users\\me\\.codex",
      effectiveHomePath: "C:\\shadow",
      operation: "symlink",
      path: "C:\\shadow\\sessions",
      targetPath: "C:\\Users\\me\\.codex\\sessions",
      cause: new Error("EPERM"),
    });
    expect(codexCheckFailureMessage(cause)).toContain(
      "Could not check Codex right now: Codex shadow home filesystem operation 'symlink' failed",
    );
    // Other errors may carry received data, so they keep the plain text.
    for (const other of [undefined, new Error('decode failed: {"access_token":"x"}')]) {
      expect(codexCheckFailureMessage(other)).toBe(
        "Could not check Codex right now. Retry, or reconnect in provider settings.",
      );
    }
  });
});
