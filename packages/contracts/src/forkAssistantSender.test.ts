// Fork: the assistant's sender note, through upstream's withMessageSenderNote as the
// server calls it. Each test that names the assistant fails without the fork guard, or with it
// placed before upstream's slash-command check.
import { afterEach, describe, expect, it } from "@effect/vitest";

import { EnvironmentId, ScheduledTaskId, ThreadId } from "./baseSchemas.ts";
import {
  currentAssistantThreadId,
  isAssistantSender,
  setAssistantThreadId,
} from "./forkAssistantSender.ts";
import { withMessageSenderNote } from "./orchestrationV2.ts";

const ASSISTANT = ThreadId.make("assistant-thread");
const fromAssistant = {
  createdBy: "agent",
  creationSource: "mcp",
  senderThreadId: ASSISTANT,
} as const;
const assistantNote =
  '[T3 Code: the user\'s assistant (the agent in T3 thread "assistant-thread") sent this message, not the user.]';
const agentNote = (threadId: string) =>
  `[T3 Code: the agent in T3 thread ${JSON.stringify(threadId)} sent this message, not the user.]`;

afterEach(() => setAssistantThreadId(null));

describe("withMessageSenderNote with an assistant role", () => {
  it("names the assistant when its thread sent the message", () => {
    setAssistantThreadId(ASSISTANT);
    expect(withMessageSenderNote(fromAssistant, "Look at this")).toBe(
      `${assistantNote}\n\nLook at this`,
    );
  });

  it("gives empty text the note alone, as upstream's note", () => {
    setAssistantThreadId(ASSISTANT);
    expect(withMessageSenderNote(fromAssistant, "")).toBe(assistantNote);
  });

  it.each([" /git/review staged", "/compact", "$deploy ship it"])(
    "sends the assistant's %j unchanged, so the provider still reads the command",
    (text) => {
      setAssistantThreadId(ASSISTANT);
      expect(withMessageSenderNote(fromAssistant, text)).toBe(text);
    },
  );

  it("still notes text that only starts with a price", () => {
    setAssistantThreadId(ASSISTANT);
    expect(withMessageSenderNote(fromAssistant, "$25 left")).toBe(`${assistantNote}\n\n$25 left`);
  });

  it.each([
    ["a person typed it", { createdBy: "user", creationSource: "web", senderThreadId: ASSISTANT }],
    ["the server made it", { createdBy: "agent", creationSource: "server" }],
  ] as const)("adds no note when %s", (_why, message) => {
    setAssistantThreadId(ASSISTANT);
    expect(withMessageSenderNote(message, "Hi")).toBe("Hi");
  });

  it("keeps upstream's note for another agent's thread", () => {
    setAssistantThreadId(ASSISTANT);
    const message = { ...fromAssistant, senderThreadId: ThreadId.make("other") };
    expect(withMessageSenderNote(message, "Hi")).toBe(`${agentNote("other")}\n\nHi`);
  });

  it("keeps upstream's note for a linked sender, even with the same thread id", () => {
    setAssistantThreadId(ASSISTANT);
    const linkedSender = {
      environmentId: EnvironmentId.make("e"),
      threadId: ASSISTANT,
      title: "x",
    };
    expect(withMessageSenderNote({ ...fromAssistant, linkedSender }, "Hi")).toBe(
      '[T3 Code: the agent in T3 thread "assistant-thread" on linked environment "e" sent this message, not the user.]\n\nHi',
    );
  });

  it("keeps upstream's note for a scheduled task", () => {
    setAssistantThreadId(ASSISTANT);
    const message = {
      createdBy: "user",
      creationSource: "web",
      scheduledTaskId: ScheduledTaskId.make("s"),
    } as const;
    expect(withMessageSenderNote(message, "Hi")).toBe(
      '[T3 Code: scheduled task "s" sent this prompt, not the user typing in this chat.]\n\nHi',
    );
  });

  it("keeps upstream's note while no assistant is known", () => {
    expect(currentAssistantThreadId()).toBeNull();
    expect(withMessageSenderNote(fromAssistant, "Hi")).toBe(`${agentNote(ASSISTANT)}\n\nHi`);
  });
});

describe("isAssistantSender", () => {
  it("follows the held id, and nothing is the assistant without one", () => {
    expect(isAssistantSender(fromAssistant)).toBe(false);
    setAssistantThreadId(ASSISTANT);
    expect(isAssistantSender(fromAssistant)).toBe(true);
    setAssistantThreadId("someone-else");
    expect(isAssistantSender(fromAssistant)).toBe(false);
  });
});
