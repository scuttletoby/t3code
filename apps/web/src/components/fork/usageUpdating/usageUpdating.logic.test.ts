import type { UsageProviderKind } from "@t3tools/contracts/usage";
import { describe, expect, it } from "vite-plus/test";

import { fadeOnlyUnanswered } from "./usageUpdating.logic";

const kinds = (...names: string[]) => new Set(names as UsageProviderKind[]);
const answer = (provider: string, records: number) => ({
  summary: { buckets: [{ provider: provider as UsageProviderKind, records }] },
});
const silent = { summary: null };

describe("fadeOnlyUnanswered", () => {
  it("keeps answers readable while another computer has not answered", () => {
    const readable = { partial: false, everyProvider: false };
    expect(fadeOnlyUnanswered(kinds(), [answer("claude", 3), silent], kinds())).toEqual({
      ...readable,
      providers: kinds(),
    });
    // An agent that is still being read and has no answer keeps its placeholder.
    expect(fadeOnlyUnanswered(kinds("claude", "codex"), [answer("claude", 3)], kinds())).toEqual({
      ...readable,
      providers: kinds("codex"),
    });
    // Without an answer to show, upstream's rule stands.
    expect(fadeOnlyUnanswered(kinds(), [silent, answer("codex", 0)], kinds())).toBeNull();
    expect(fadeOnlyUnanswered(kinds(), [answer("claude", 3)], kinds("claude"))).toBeNull();
  });
});
