/** Fork: the `agent` source's write turn text and the checks on its reply. */
import { describe, expect, it } from "@effect/vitest";
import { MessageId, RunId, ScheduledTaskId } from "@t3tools/contracts/baseSchemas";

import { runId, threadId, turnItem } from "./handoff.testkit.ts";
import {
  HANDOFF_AGENT_INSTRUCTIONS,
  HANDOFF_AGENT_MARKER,
  HANDOFF_NOTES_CUT,
  HANDOFF_WRITE_STOP_REASON,
  handoffAgentReply,
  handoffWriteJoined,
  handoffWriteText,
} from "./handoffAgent.ts";
import { HANDOFF_COMMAND_MAX_BYTES } from "./handoffCommand.ts";

const M = HANDOFF_AGENT_MARKER;
const writeId = MessageId.make(`handoff-write:${threadId}:${runId}`);
const writeRun = RunId.make("write-run");
const ended = (status: "completed" | "interrupted" | "failed" | "cancelled" = "completed") => ({
  status,
  userMessageId: writeId,
});
const items = (...replies: ReadonlyArray<string>) => [
  turnItem(writeRun, 1, { type: "user_message", messageId: writeId, text: "Write the handoff." }),
  ...replies.map((text, index) =>
    turnItem(writeRun, 10 + index, { type: "assistant_message", text }),
  ),
];
const failed = (reason: string) => ({ ok: false, reason });

describe("handoffWriteText", () => {
  it("is the instructions, else the built-in text, then what T3 adds, the marker line and the size", () => {
    const [own, adds, ...rest] = handoffWriteText(" List the open PRs. ").split("\n\n");
    expect(own).toBe("List the open PRs.");
    // The facts part 1 of the handoff message always has (`stateLines`).
    for (const fact of ["child tasks", "waits", "scheduled tasks", "pull requests", "queued"]) {
      expect(adds).toContain(fact);
    }
    expect(rest).toEqual([
      `Start your reply with this line, alone: ${M}`,
      "Keep the reply under 6 KB. Reply once, with the handoff only.",
    ]);
    expect(handoffWriteText("").startsWith(`${HANDOFF_AGENT_INSTRUCTIONS}\n\n`)).toBe(true);
    // A session that began from a handoff updates that one's notes.
    expect(handoffWriteText("", true)).toContain("previous handoff's notes");
  });
});

describe("handoffAgentReply", () => {
  it("is the last reply, without its marker line", () => {
    expect(
      handoffAgentReply(ended(), items("Reading the state.", `${M}\nGoal: X.\nNext: Y.`)),
    ).toEqual({ ok: true, text: "Goal: X.\nNext: Y." });
    // Exactly at the cap still counts.
    const full = `${M}\n${"x".repeat(HANDOFF_COMMAND_MAX_BYTES - M.length - 1)}`;
    expect(handoffAgentReply(ended(), items(full)).ok).toBe(true);
  });

  it("a reply without the marker line, empty or only the marker does not count", () => {
    const reply = (text?: string) =>
      handoffAgentReply(ended(), text === undefined ? items() : items(text));
    const noMarker = failed("its reply does not start with the marker line");
    expect(reply("Goal: X.")).toEqual(noMarker);
    expect(reply(`Goal: X.\n${M}`)).toEqual(noMarker);
    expect(reply()).toEqual(failed("it wrote no reply"));
    expect(reply(" \n ")).toEqual(failed("it wrote no reply"));
    expect(reply(`${M}\n  `)).toEqual(failed("its reply has only the marker line"));
  });

  it("is every reply that starts with the marker: neither a short word nor an addition after the notes hides them", () => {
    expect(handoffAgentReply(ended(), items(`${M}\nGoal: X.`, "Done."))).toEqual({
      ok: true,
      text: "Goal: X.",
    });
    expect(
      handoffAgentReply(ended(), items(`${M}\nGoal: X.`, "Thinking.", `${M}\nAlso Y.`, "Done.")),
    ).toEqual({ ok: true, text: "Goal: X.\n\nAlso Y." });
  });

  it("notes over the cap are cut, not dropped, and a second reply never costs the first", () => {
    const text = (...replies: ReadonlyArray<string>) => {
      const result = handoffAgentReply(ended(), items(...replies));
      if (!result.ok) throw new Error(result.reason);
      expect(new TextEncoder().encode(result.text).length).toBeLessThanOrEqual(
        HANDOFF_COMMAND_MAX_BYTES,
      );
      return result.text;
    };
    const lines = Array.from({ length: 1_000 }, (_, i) => `Line ${i}: ${"é".repeat(20)}`);
    // At a line's end; the cap is in UTF-8 bytes, as the command source's.
    const cut = text(`${M}\n${lines.join("\n")}`).split("\n");
    expect(cut.slice(0, 3)).toEqual([HANDOFF_NOTES_CUT, "", lines[0]]);
    expect(cut.at(-1)).toBe(lines[cut.length - 3]);
    // The addition goes first, whole, and the first notes follow up to the cap.
    const both = text(`${M}\n${lines.join("\n")}`, `${M}\nAlso Y.`);
    expect(both.startsWith(`${HANDOFF_NOTES_CUT}\n\nAlso Y.\n\n${lines[0]}\n`)).toBe(true);
    // One long line: cut inside it, at a whole character.
    const line = text(`${M}\n${"é".repeat(HANDOFF_COMMAND_MAX_BYTES)}`);
    expect(line).toMatch(/é{10000}$/u);
  });

  it("a write turn a person stopped, or one joined by a message, means no handoff", () => {
    const stoppedBy = (message: string) => [
      ...items(`${M}\nGoal: X.`),
      turnItem(writeRun, 20, { type: "run_interrupt_request", message }),
    ];
    // Also one that completed or failed before the stop reached it.
    for (const status of ["interrupted", "cancelled", "completed", "failed"] as const) {
      expect(handoffAgentReply(ended(status), stoppedBy("Stopped by user"))).toEqual({
        ok: false,
        reason: "the write turn was stopped",
        noHandoff: true,
      });
    }
    // Stopped without any stop request (a restart): the old session carries on too.
    expect(handoffAgentReply(ended("interrupted"), items(`${M}\nGoal: X.`))).toMatchObject({
      noHandoff: true,
    });
    const joined = [
      ...items(`${M}\nGoal: X.`),
      turnItem(writeRun, 5, { type: "user_message", messageId: "message-2", text: "And X?" }),
    ];
    expect(handoffAgentReply(ended(), joined)).toEqual({
      ok: false,
      reason: "another message joined the write turn",
      noHandoff: true,
    });
    // Joined decides first: a person's message in a failed turn is theirs, not a fallback's.
    expect(handoffAgentReply(ended("failed"), joined)).toMatchObject({ noHandoff: true });
    // Automated deliveries (agent wakes, scheduled tasks) never count as a person taking back the write turn.
    const agentSteer = {
      ...turnItem(writeRun, 5, {
        type: "user_message",
        messageId: "message-wake",
        text: "Child done.",
      }),
      createdBy: "agent" as const,
      creationSource: "server" as const,
    };
    const scheduledSteer = {
      ...turnItem(writeRun, 6, {
        type: "user_message",
        messageId: "message-cron",
        text: "Daily check.",
      }),
      scheduledTaskId: ScheduledTaskId.make("scheduled:daily"),
    };
    expect(handoffWriteJoined(ended(), [...items(`${M}\nGoal: X.`), agentSteer])).toBe(false);
    expect(handoffWriteJoined(ended(), [...items(`${M}\nGoal: X.`), scheduledSteer])).toBe(false);
    expect(
      handoffAgentReply(ended(), [...items(`${M}\nGoal: X.`), agentSteer, scheduledSteer]),
    ).toEqual({
      ok: true,
      text: "Goal: X.",
    });
  });

  it("a failed, restart-cancelled, or timed-out write turn does not count (the fallback)", () => {
    expect(handoffAgentReply(ended("failed"), items(`${M}\nGoal: X.`))).toEqual(
      failed("the write turn failed"),
    );
    expect(handoffAgentReply(ended("cancelled"), items(`${M}\nGoal: X.`))).toEqual(
      failed("the write turn was cancelled"),
    );
    const timedOut = [
      ...items(),
      turnItem(writeRun, 20, { type: "run_interrupt_request", message: HANDOFF_WRITE_STOP_REASON }),
    ];
    expect(handoffAgentReply(ended("interrupted"), timedOut)).toEqual(
      failed("the write turn did not end in time"),
    );
  });
});
