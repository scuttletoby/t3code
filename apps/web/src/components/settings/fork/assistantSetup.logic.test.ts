import { describe, expect, it } from "vite-plus/test";

import { assistantThreadState } from "./assistantSetup.logic";

describe("assistant thread in Settings", () => {
  it("shows an assistant thread that is not active (archived or deleted) as not shown", () => {
    const active = [{ id: "a", title: "Assistant" }];
    expect(assistantThreadState(null, active)).toEqual({ kind: "none" });
    expect(assistantThreadState("a", active)).toMatchObject({ kind: "ok", title: "Assistant" });
    expect(assistantThreadState("b", active)).toEqual({ kind: "inactive", threadId: "b" });
  });
});
