/**
 * Fork (assistant look, quick replies): which fence offers replies, and what a press
 * does to the composer. The buttons and the hidden fence are in assistantLook.browser.test.tsx.
 */
import { describe, expect, it, vi } from "vite-plus/test";

import { parseQuickReplies, pressQuickReply, registerQuickReplySend } from "./quickReplies";

describe("parseQuickReplies", () => {
  it.each([
    [
      "a closing fence, each reply once",
      "Shall I?\n\n```replies\nYes\n  No, wait \n\nYes\n```",
      ["Yes", "No, wait"],
    ],
    ["white space after it", "Pick one\n```replies\nA\nB\n```\n\n  ", ["A", "B"]],
    ["a longer fence", "Pick\n````replies\nA\n```\n````", ["A", "```"]],
    ["the fence alone", "```replies\nOK\n```", ["OK"]],
    [
      "at most 6, a line over 120 characters left out",
      `Pick\n\`\`\`replies\n${"x".repeat(121)}\n1\n2\n3\n4\n5\n6\n7\n\`\`\``,
      ["1", "2", "3", "4", "5", "6"],
    ],
  ])("offers the replies of %s", (_, text, replies) => {
    expect(parseQuickReplies(text)).toEqual(replies);
  });

  it.each([
    ["no fence", "Shall I?"],
    ["a fence that is not last", "```replies\nYes\n```\nThen I go on."],
    ["another language", "```text\nYes\n```"],
    ["an unclosed fence (still streaming)", "Shall I?\n```replies\nYes\nNo"],
    ["a fence with no reply short enough", `\`\`\`replies\n\n${"x".repeat(121)}\n\`\`\``],
    ["fences that do not match", "```replies\nYes\n````"],
  ])("offers nothing for %s", (_, text) => {
    expect(parseQuickReplies(text)).toBeNull();
  });
});

describe("pressQuickReply", () => {
  const THREAD = "environment-local:thread-1";
  const composer = (draft: { prompt?: string; images?: unknown[] }, options: Options = {}) => {
    const context = {
      prompt: draft.prompt ?? "",
      images: draft.images ?? [],
      files: [],
      terminalContexts: [],
      previewAnnotations: [],
      reviewComments: [],
      threadContexts: [],
      environmentContexts: [],
    };
    return {
      getAttachmentTargetKey: () => options.thread ?? THREAD,
      getSendContext: vi.fn(() => context as never),
      insertTextAtEnd: vi.fn(() => options.accepts ?? true),
    };
  };
  interface Options {
    readonly thread?: string;
    readonly accepts?: boolean;
  }
  const withSend = (run: (send: ReturnType<typeof vi.fn>) => void) => {
    const send = vi.fn();
    const unregister = registerQuickReplySend(THREAD, send);
    try {
      run(send);
    } finally {
      unregister();
    }
  };

  it("sends the reply when the composer is empty", () =>
    withSend((send) => {
      const empty = composer({ prompt: "  " });
      expect(pressQuickReply(THREAD, empty, "Yes")).toBe("sent");
      expect(empty.insertTextAtEnd).toHaveBeenCalledWith("Yes", { ensureLeadingBoundary: true });
      expect(send).toHaveBeenCalledOnce();
    }));

  it.each([
    ["text", { prompt: "my draft" }],
    ["only an image", { images: [{}] }],
  ])("adds the reply to a draft with %s and does not send it", (_, draft) =>
    withSend((send) => {
      const drafted = composer(draft);
      expect(pressQuickReply(THREAD, drafted, "Yes")).toBe("added");
      expect(drafted.insertTextAtEnd).toHaveBeenCalledWith("Yes", { ensureLeadingBoundary: true });
      expect(send).not.toHaveBeenCalled();
    }),
  );

  it.each([
    ["the composer takes no text", () => composer({}, { accepts: false }), true],
    ["no composer is on screen", () => null, true],
    ["the composer on screen is another thread's", () => composer({}, { thread: "other" }), true],
    ["the thread's chat view is closed (no send)", () => composer({}), false],
  ])("changes nothing when %s", (_, make, registered) => {
    const send = vi.fn();
    const unregister = registered ? registerQuickReplySend(THREAD, send) : () => {};
    const shown = make();
    expect(pressQuickReply(THREAD, shown, "Yes")).toBe("refused");
    unregister();
    expect(send).not.toHaveBeenCalled();
  });
});
