// Fork (assistant): what counts as a new message on its face.
import * as DateTime from "effect/DateTime";
import { describe, expect, it } from "vite-plus/test";

import { unseenReplies } from "./threadRolesAssistantFace.ts";

describe("unseenReplies", () => {
  const message = (id: string, runId: string | null, minute: number, role = "assistant") => ({
    id,
    runId,
    role,
    text: id,
    createdAt: DateTime.makeUnsafe(`2026-12-23T10:${String(minute).padStart(2, "0")}:00.000Z`),
  });
  const messages = [
    message("old", "run-1", 1),
    message("first", "run-2", 5),
    message("second", "run-2", 6),
    message("mine", null, 7, "user"),
    message("third", "run-3", 8),
  ];

  it("counts the turns that answered since the last visit, from the first message on", () => {
    expect(unseenReplies(messages, "2026-12-23T10:02:00.000Z")).toEqual({
      count: 2,
      firstMessageId: "first",
    });
  });

  it("has nothing new without a visit to count from, or after the last message", () => {
    expect(unseenReplies(messages, null)).toBeNull();
    expect(unseenReplies(messages, "2026-12-23T10:30:00.000Z")).toBeNull();
  });
});
