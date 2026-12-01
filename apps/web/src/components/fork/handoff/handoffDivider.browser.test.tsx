import { EnvironmentId, MessageId, RunId, ThreadId } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";
import type { TimelineRow } from "../../chat/timelineRowContext";
import { TimelineRowCtx } from "../../chat/timelineRowContext";
import { collectThreadFindRanges } from "../../chat/threadFindHighlights";
import { UserMessageRow } from "../../chat/TimelineUserMessageRow";
import { handoffNumber, Label } from "./handoffDivider";

type MessageRow = Extract<TimelineRow, { kind: "message" }>;

const THREAD = "thread-1";
const CREATED_AT = "2026-11-28T12:00:00.000Z";
const WRITE_TEXT =
  "Write the handoff.\n\nStart your reply with this line, alone: [T3 handoff notes]\n\nKeep the reply under 64 KB.";
const HANDOFF_TEXT =
  "[T3 handoff 3] Thread thread-1, made from run run-7 at 2026-11-28T12:00:00.000Z.\n\nRecent conversation:\n…";

/** A user message row as the timeline builds it; `item` overrides the projected item's fields. */
function messageRow(input: {
  readonly id: string;
  readonly text: string;
  readonly item?: Record<string, unknown> | null;
}): MessageRow {
  const item =
    input.item === null
      ? undefined
      : {
          type: "user_message",
          id: `item:${input.id}`,
          threadId: THREAD,
          runId: "run-8",
          messageId: input.id,
          text: input.text,
          attachments: [],
          freshContext: true,
          createdAt: CREATED_AT,
          ...input.item,
        };
  return {
    kind: "message",
    id: input.id,
    createdAt: CREATED_AT,
    message: {
      id: MessageId.make(input.id),
      role: "user",
      text: input.text,
      runId: RunId.make("run-8"),
      streaming: false,
      createdAt: CREATED_AT,
    },
    ...(item === undefined ? {} : { projectedItem: { item } }),
    showAssistantMeta: false,
    showAssistantCopyButton: false,
    assistantCopyStreaming: false,
  } as never;
}

const handoffRow = (item: Record<string, unknown> = {}) =>
  messageRow({ id: `handoff:${THREAD}:run-7`, text: HANDOFF_TEXT, item });

async function renderRow(row: MessageRow, findActive = false) {
  const container = document.createElement("div");
  container.dataset.timelineRowId = row.id;
  container.style.cssText = "width: 900px; display: flex; flex-direction: column;";
  return render(
    <TimelineRowCtx
      value={
        {
          threadRef: {
            environmentId: EnvironmentId.make("environment-1"),
            threadId: ThreadId.make(THREAD),
          },
          activeThreadEnvironmentId: EnvironmentId.make("environment-1"),
          workspaceRoot: "/repo",
          findActive,
        } as never
      }
    >
      <UserMessageRow row={row} />
    </TimelineRowCtx>,
    { container },
  );
}

/** The text a person sees: hidden elements (upstream's divider and bubble under the line) have none. */
const visibleText = (container: HTMLElement) => container.innerText.replace(/\s+/g, " ").trim();
const handoffLine = (number: number) => `Context handed off to a fresh session · Handoff ${number}`;

/** The dividers a person sees: those whose box is laid out (upstream's hidden one has none). */
const visibleDividers = (container: HTMLElement) =>
  [...container.querySelectorAll<HTMLElement>("div")]
    .filter((element) => element.querySelector("div") === null)
    .filter((element) => element.getClientRects().length > 0)
    .map((element) => element.innerText.replace(/\s+/g, " ").trim())
    .filter((text) => text === "New session" || text?.startsWith("Context handed off"));

describe("handoff line (HO5)", () => {
  it("shows a handoff's first message as one gray line that opens its full text", async () => {
    await using screen = await renderRow(handoffRow());
    expect(visibleText(screen.container)).toBe(handoffLine(3));
    // Upstream's divider and bubble are still rendered, only hidden: their lines stay as they are.
    const upstream = [...screen.container.querySelectorAll<HTMLElement>("div")].find(
      (element) => element.textContent?.trim() === "New session",
    );
    expect(upstream).toBeDefined();
    expect(getComputedStyle(upstream!).display).toBe("none");
    expect(screen.container.textContent).toContain("Recent conversation");

    await page.getByRole("button", { name: "Show what was handed off" }).click();
    expect(visibleText(screen.container)).toBe(
      `${handoffLine(3)} ${HANDOFF_TEXT}`.replace(/\s+/g, " "),
    );
    await page.getByRole("button", { name: "Hide the handoff" }).click();
    expect(visibleText(screen.container)).toBe(handoffLine(3));
  });

  it("gives find one copy of a handoff, which a match opens, and none of the write prompt", async () => {
    await using screen = await renderRow(handoffRow(), true);
    const ranges = collectThreadFindRanges(screen.container, "Recent conversation");
    expect(ranges).toHaveLength(1);
    const fold = ranges[0]!.range.startContainer.parentElement!.closest("[hidden]")!;
    fold.dispatchEvent(new Event("beforematch"));
    await expect.poll(() => visibleText(screen.container)).toContain("Recent conversation");

    const write = messageRow({
      id: `handoff-write:${THREAD}:run-7`,
      text: WRITE_TEXT,
      item: { freshContext: false },
    });
    await using writeScreen = await renderRow(write, true);
    expect(collectThreadFindRanges(writeScreen.container, "Write the handoff")).toEqual([]);
  });

  it("shows nothing for the write turn's prompt, also with the fallback and loud marks", async () => {
    for (const suffix of ["", ":fallback", ":fallback:loud"]) {
      await using screen = await renderRow(
        messageRow({
          id: `handoff-write:${THREAD}:run-7${suffix}`,
          text: WRITE_TEXT,
          item: { freshContext: false },
        }),
      );
      expect(visibleText(screen.container), suffix).toBe("");
      expect(screen.container.querySelector("[data-fork-handoff-write]"), suffix).not.toBeNull();
    }
  });

  it("reads N from the header, also for the loud and the retried handoff ids", async () => {
    for (const suffix of [":loud", ":retry1", ":loud:retry1"]) {
      const text = HANDOFF_TEXT.replace("[T3 handoff 3]", "[T3 handoff 12]");
      await using screen = await renderRow(
        messageRow({ id: `handoff:${THREAD}:run-7${suffix}`, text }),
      );
      expect(visibleDividers(screen.container)).toEqual([handoffLine(12)]);
    }
  });

  it("leaves any other fresh-session message to upstream's New session divider", async () => {
    const handoffId = `handoff:${THREAD}:run-7`;
    const others: Array<[string, MessageRow]> = [
      ["a /clear message", messageRow({ id: "message-1", text: "start over" })],
      ["a typed look-alike header", messageRow({ id: "message-2", text: HANDOFF_TEXT })],
      [
        "another thread's handoff id",
        messageRow({ id: "handoff:thread-2:run-7", text: HANDOFF_TEXT }),
      ],
      ["a handoff id without a run", messageRow({ id: `handoff:${THREAD}:`, text: HANDOFF_TEXT })],
      [
        "a write turn's id",
        messageRow({ id: `handoff-write:${THREAD}:run-7`, text: HANDOFF_TEXT }),
      ],
      [
        "a typed write turn prompt",
        messageRow({ id: "message-3", text: WRITE_TEXT, item: { freshContext: false } }),
      ],
      [
        "a handoff id without the header",
        messageRow({ id: handoffId, text: "Recent conversation" }),
      ],
      ["a header with no number", messageRow({ id: handoffId, text: "[T3 handoff ] x" })],
      ["a header with number 0", messageRow({ id: handoffId, text: "[T3 handoff 0] x" })],
      ["a header not on the first line", messageRow({ id: handoffId, text: `x\n${HANDOFF_TEXT}` })],
    ];
    for (const [what, row] of others) {
      expect(handoffNumber(row), what).toBeNull();
      await using screen = await renderRow(row);
      const fresh =
        row.projectedItem?.item.type === "user_message" && row.projectedItem.item.freshContext;
      expect(visibleDividers(screen.container), what).toEqual(fresh ? ["New session"] : []);
      expect(
        screen.container.querySelector("[data-fork-handoff-line], [data-fork-handoff-write]"),
        what,
      ).toBeNull();
    }
  });

  it("renders nothing and hides nothing for a message that starts no fresh session", async () => {
    for (const freshContext of [false, undefined]) {
      await using screen = await renderRow(handoffRow({ freshContext }));
      expect(visibleDividers(screen.container)).toEqual([]);
      expect(screen.container.querySelector("[data-fork-handoff-line]")).toBeNull();
    }
  });

  it("renders nothing for old or partial rows, without throwing", async () => {
    const handoff = handoffRow();
    const partial: Array<[string, unknown]> = [
      ["no row", undefined],
      ["a null row", null],
      [
        "no projected item",
        messageRow({ id: `handoff:${THREAD}:run-7`, text: HANDOFF_TEXT, item: null }),
      ],
      ["an empty projected item", { ...handoff, projectedItem: {} }],
      ["an item of another type", handoffRow({ type: "assistant_message" })],
      ["no thread id", handoffRow({ threadId: undefined })],
      ["an empty thread id", handoffRow({ threadId: "" })],
      ["no message id", handoffRow({ messageId: undefined })],
      ["a message id that is not a string", handoffRow({ messageId: 7 })],
      ["no text anywhere", { ...handoffRow({ text: undefined }), message: undefined }],
      ["text that is not a string", { ...handoffRow({ text: 7 }), message: { text: 7 } }],
    ];
    for (const [what, row] of partial) {
      expect(() => handoffNumber(row as MessageRow), what).not.toThrow();
      expect(handoffNumber(row as MessageRow), what).toBeNull();
      await using screen = await render(<Label row={row as MessageRow} />);
      expect(screen.container.innerHTML, what).toBe("");
    }
  });

  it("falls back to the projected item's text when the message has none", () => {
    const row = handoffRow();
    expect(handoffNumber({ ...row, message: undefined } as never)).toBe(3);
  });
});
