import { EnvironmentId, MessageId, RunId, ThreadId } from "@t3tools/contracts";
import * as Atom from "effect/reactivity/Atom";
import { describe, expect, it, vi } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";
import { environmentThreadDetails } from "../../../state/threads";
import { AssistantMetaTimelineRow, AssistantTimelineRow } from "../../chat/TimelineAssistantRows";
import { collectThreadFindRanges } from "../../chat/threadFindHighlights";
import {
  deriveTimelineMinimapItems,
  resolveTimelineMinimapPreview,
} from "../../chat/timelineMinimapItems";
import type { TimelineRow } from "../../chat/timelineRowContext";
import { TimelineRowCtx } from "../../chat/timelineRowContext";
import { UserMessageRow } from "../../chat/TimelineUserMessageRow";
import { formatHandoffTokens, handoffLineSummary, handoffNumber, Label } from "./handoffDivider";

type MessageRow = Extract<TimelineRow, { kind: "message" }>;
type AssistantMetaRow = Extract<TimelineRow, { kind: "assistant-meta" }>;

const ENV = EnvironmentId.make("environment-1");
const THREAD = "thread-1";
const CREATED_AT = "2026-11-28T12:00:00.000Z";
const WRITE_TEXT =
  "T3 is about to move this thread to a fresh session.\n\nStart your reply with this line, alone: [T3 handoff notes]\n\nKeep the reply under 32 KB.";
const NOTES_TEXT =
  "[T3 handoff notes]\n\nGoal: finish handoff fold.\nUnique note fact: alpha-notes-only.";
const HANDOFF_TEXT =
  "[T3 handoff 3] Thread thread-1, made from run run-7 at 2026-11-28T12:00:00.000Z.\n\nRecent conversation:\n…";

/** A user message row as the timeline builds it; `item` overrides the projected item's fields. */
function messageRow(input: {
  readonly id: string;
  readonly text: string;
  readonly role?: "user" | "assistant";
  readonly runId?: string;
  readonly createdBy?: "user" | "agent";
  readonly creationSource?: "user" | "server";
  readonly item?: Record<string, unknown> | null;
}): MessageRow {
  const role = input.role ?? "user";
  const runId = input.runId ?? "run-8";
  const item =
    input.item === null
      ? undefined
      : role === "user"
        ? {
            type: "user_message",
            id: `item:${input.id}`,
            threadId: THREAD,
            runId,
            messageId: input.id,
            text: input.text,
            attachments: [],
            freshContext: true,
            createdAt: CREATED_AT,
            ...(input.createdBy ? { createdBy: input.createdBy } : {}),
            ...(input.creationSource ? { creationSource: input.creationSource } : {}),
            ...input.item,
          }
        : {
            type: "assistant_message",
            id: `item:${input.id}`,
            threadId: THREAD,
            runId,
            messageId: input.id,
            text: input.text,
            streaming: false,
            status: "completed",
            createdAt: CREATED_AT,
            ...input.item,
          };
  return {
    kind: "message",
    id: input.id,
    createdAt: CREATED_AT,
    message: {
      id: MessageId.make(input.id),
      role,
      text: input.text,
      runId: RunId.make(runId),
      streaming: false,
      createdAt: CREATED_AT,
      updatedAt: CREATED_AT,
      ...(input.createdBy ? { createdBy: input.createdBy } : {}),
      ...(input.creationSource ? { creationSource: input.creationSource } : {}),
    },
    ...(item === undefined ? {} : { projectedItem: { item } }),
    showAssistantMeta: false,
    showAssistantCopyButton: false,
    assistantCopyStreaming: false,
  } as never;
}

function assistantMetaRow(messageRowInput: MessageRow): AssistantMetaRow {
  return {
    kind: "assistant-meta",
    id: `${messageRowInput.id}:meta`,
    createdAt: CREATED_AT,
    message: messageRowInput.message,
    projectedItem: messageRowInput.projectedItem,
    showAssistantCopyButton: true,
    assistantCopyStreaming: false,
  } as never;
}

const handoffRow = (item: Record<string, unknown> = {}) =>
  messageRow({ id: `handoff:${THREAD}:run-7`, text: HANDOFF_TEXT, item });

const writeRow = (suffix = "", runId = "run-write-7") =>
  messageRow({
    id: `handoff-write:${THREAD}:run-7${suffix}`,
    text: WRITE_TEXT,
    runId,
    createdBy: "agent",
    creationSource: "server",
    item: { freshContext: false },
  });

const notesRow = (runId = "run-write-7", text = NOTES_TEXT) =>
  messageRow({
    id: `notes:${runId}`,
    role: "assistant",
    text,
    runId,
  });

function timelineCtx(findActive = false) {
  return {
    threadRef: { environmentId: ENV, threadId: ThreadId.make(THREAD) },
    activeThreadEnvironmentId: ENV,
    workspaceRoot: "/repo",
    timestampFormat: "24-hour",
    listRef: { current: null },
    citationRequest: null,
    skills: [],
    findActive,
  } as never;
}

async function renderRow(row: MessageRow, findActive = false) {
  const container = document.createElement("div");
  container.dataset.timelineRowId = row.id;
  container.style.cssText = "width: 900px; display: flex; flex-direction: column;";
  return render(
    <TimelineRowCtx value={timelineCtx(findActive)}>
      {row.message.role === "assistant" ? (
        <AssistantTimelineRow row={row} />
      ) : (
        <UserMessageRow row={row} />
      )}
    </TimelineRowCtx>,
    { container },
  );
}

/** Seeds `quietThreadAtom` with a projection containing `rows` and `runs` for the scope of a test. */
function seedProjection(input: {
  readonly rows: ReadonlyArray<MessageRow>;
  readonly runs: ReadonlyArray<{
    readonly id: string;
    readonly userMessageId: string;
    readonly restartContinuationOfRunId?: string;
  }>;
}) {
  const projection = {
    runs: input.runs.map((run) => ({
      ...run,
      threadId: THREAD,
    })),
    messages: input.rows.map((row) => ({
      id: row.message.id,
      role: row.message.role,
      text: row.message.text,
      runId: row.message.runId,
    })),
    visibleTurnItems: input.rows.flatMap((row) =>
      row.projectedItem ? [{ item: row.projectedItem.item }] : [],
    ),
  };
  const quietAtom = Atom.make<unknown>({ environmentId: ENV, projection });
  return vi.spyOn(environmentThreadDetails, "quietThreadAtom").mockReturnValue(quietAtom as never);
}

/** The text a person sees: hidden elements (upstream's divider and bubble under the line) have none. */
const visibleText = (container: HTMLElement) => container.innerText.replace(/\s+/g, " ").trim();

/** The dividers a person sees: those whose box is laid out (upstream's hidden one has none). */
const visibleDividers = (container: HTMLElement) =>
  [...container.querySelectorAll<HTMLElement>("div")]
    .filter((element) => element.querySelector("div") === null)
    .filter((element) => element.getClientRects().length > 0)
    .map((element) => element.innerText.replace(/\s+/g, " ").trim())
    .filter(
      (text) =>
        text === "New session" ||
        text?.startsWith("Context handed off") ||
        text?.startsWith("Handoff notes"),
    );

describe("handoff line (HO5)", () => {
  it("shows a handoff's first message as one gray line with tokens and a fold chevron", async () => {
    const expectedLine = handoffLineSummary(HANDOFF_TEXT);
    expect(expectedLine).toMatch(/^Context handed off · ~\d+ tokens$/);
    expect(expectedLine).not.toContain("Handoff 3");
    expect(formatHandoffTokens("")).toBeNull();
    expect(formatHandoffTokens("   ")).toBeNull();
    expect(formatHandoffTokens("a".repeat(16_800))).toBe("~4.20K tokens");

    await using screen = await renderRow(handoffRow());
    expect(visibleText(screen.container)).toBe(expectedLine);
    const chevron = screen.container.querySelector("[data-fork-handoff-chevron]");
    expect(chevron).not.toBeNull();
    expect(chevron!.classList.contains("rotate-180")).toBe(false);
    // Upstream's divider and bubble are still rendered, only hidden: their lines stay as they are.
    const upstream = [...screen.container.querySelectorAll<HTMLElement>("div")].find(
      (element) => element.textContent?.trim() === "New session",
    );
    expect(upstream).toBeDefined();
    expect(getComputedStyle(upstream!).display).toBe("none");
    expect(screen.container.textContent).toContain("Recent conversation");

    await page.getByRole("button", { name: "Show what was handed off" }).click();
    expect(chevron!.classList.contains("rotate-180")).toBe(true);
    expect(visibleText(screen.container)).toBe(
      `${expectedLine} ${HANDOFF_TEXT}`.replace(/\s+/g, " "),
    );
    await page.getByRole("button", { name: "Hide the handoff" }).click();
    expect(chevron!.classList.contains("rotate-180")).toBe(false);
    expect(visibleText(screen.container)).toBe(expectedLine);
  });

  it("folds request, notes reply, and handoff message into one gray line with clean thread find", async () => {
    const request = writeRow();
    const notes = notesRow();
    const meta = assistantMetaRow(notes);
    const handoff = handoffRow();
    const retry = messageRow({ id: `handoff:${THREAD}:run-7:retry1`, text: HANDOFF_TEXT });
    using _seed = seedProjection({
      rows: [request, notes, handoff, retry],
      runs: [
        { id: "run-write-7", userMessageId: request.id },
        { id: "run-8", userMessageId: handoff.id },
        { id: "run-9", userMessageId: retry.id },
      ],
    });

    const renderTimeline = (findActive: boolean) =>
      render(
        <TimelineRowCtx value={timelineCtx(findActive)}>
          <div data-timeline-row-id={request.id}>
            <UserMessageRow row={request} />
          </div>
          <div data-timeline-row-id={notes.id}>
            <AssistantTimelineRow row={notes} />
          </div>
          <div data-timeline-row-id={meta.id}>
            <AssistantMetaTimelineRow row={meta} />
          </div>
          <div data-timeline-row-id={handoff.id}>
            <UserMessageRow row={handoff} />
          </div>
          <div data-timeline-row-id={retry.id}>
            <UserMessageRow row={retry} />
          </div>
        </TimelineRowCtx>,
      );

    await using screen = await renderTimeline(false);
    const rowEl = (id: string) =>
      screen.container.querySelector<HTMLElement>(`[data-timeline-row-id="${id}"]`)!;

    // Request, notes reply, and notes meta are completely hidden (no "Sent by T3 Code" bubble).
    expect(visibleText(rowEl(request.id))).toBe("");
    expect(visibleText(rowEl(notes.id))).toBe("");
    expect(visibleText(rowEl(meta.id))).toBe("");
    // The handoff row is the single gray line; closed by default.
    expect(visibleText(rowEl(handoff.id))).toBe(handoffLineSummary(HANDOFF_TEXT));

    // Clicking opens request + notes + handoff message (with the counter inside); clicking again closes.
    const buttons = screen.container.querySelectorAll<HTMLButtonElement>(
      'button[aria-label="Show what was handed off"]',
    );
    buttons[0]!.click();
    await expect.poll(() => visibleText(rowEl(handoff.id))).toContain("Handoff request");
    expect(visibleText(rowEl(handoff.id))).toContain("T3 is about to move this thread");
    expect(visibleText(rowEl(handoff.id))).toContain("alpha-notes-only");
    expect(visibleText(rowEl(handoff.id))).toContain("Handoff 3");
    expect(visibleText(rowEl(handoff.id))).toContain("Recent conversation");

    screen.container
      .querySelector<HTMLButtonElement>('button[aria-label="Hide the handoff"]')!
      .click();
    await expect.poll(() => visibleText(rowEl(handoff.id))).toBe(handoffLineSummary(HANDOFF_TEXT));

    // Thread find across all rows (including the retry) finds each hidden item once and reveals it.
    await using findScreen = await renderTimeline(true);
    expect(
      collectThreadFindRanges(findScreen.container, "T3 is about to move this thread"),
    ).toHaveLength(1);
    const noteRanges = collectThreadFindRanges(findScreen.container, "alpha-notes-only");
    expect(noteRanges).toHaveLength(1);
    const fold = noteRanges[0]!.range.startContainer.parentElement!.closest("[hidden]")!;
    fold.dispatchEvent(new Event("beforematch"));
    await expect.poll(() => visibleText(findScreen.container)).toContain("alpha-notes-only");
  });

  it("folds an orphan write-turn notes reply into one line, while leaving normal replies alone", async () => {
    const request = writeRow();
    const notes = notesRow();
    const meta = assistantMetaRow(notes);
    const normalUser = messageRow({
      id: "user-normal",
      text: "Show an example marker",
      runId: "run-normal",
      item: { freshContext: false },
    });
    const normalNotesLookAlike = messageRow({
      id: "assistant-normal",
      role: "assistant",
      text: NOTES_TEXT,
      runId: "run-normal",
    });
    const normalMeta = assistantMetaRow(normalNotesLookAlike);

    using _seed = seedProjection({
      rows: [request, notes, normalUser, normalNotesLookAlike],
      runs: [
        { id: "run-write-7", userMessageId: request.id },
        { id: "run-normal", userMessageId: normalUser.id },
      ],
    });

    await using screen = await render(
      <TimelineRowCtx value={timelineCtx(true)}>
        <div data-timeline-row-id={notes.id}>
          <AssistantTimelineRow row={notes} />
        </div>
        <div data-timeline-row-id={meta.id}>
          <AssistantMetaTimelineRow row={meta} />
        </div>
        <div data-timeline-row-id={normalNotesLookAlike.id}>
          <AssistantTimelineRow row={normalNotesLookAlike} />
        </div>
        <div data-timeline-row-id={normalMeta.id}>
          <AssistantMetaTimelineRow row={normalMeta} />
        </div>
      </TimelineRowCtx>,
    );
    const rowEl = (id: string) =>
      screen.container.querySelector<HTMLElement>(`[data-timeline-row-id="${id}"]`)!;

    const expectedNotesLine = `Handoff notes · ${formatHandoffTokens(NOTES_TEXT)}`;
    expect(visibleText(rowEl(notes.id))).toBe(expectedNotesLine);
    expect(visibleText(rowEl(meta.id))).toBe("");
    // Find sees one copy of the write turn's notes reply and opens it on match.
    const orphanRanges = collectThreadFindRanges(rowEl(notes.id), "alpha-notes-only");
    expect(orphanRanges).toHaveLength(1);
    orphanRanges[0]!.range.startContainer
      .parentElement!.closest("[hidden]")!
      .dispatchEvent(new Event("beforematch"));
    await expect.poll(() => visibleText(rowEl(notes.id))).toContain("alpha-notes-only");
    expect(visibleText(rowEl(notes.id))).toContain("Handoff request");

    // A normal assistant reply starting with `[T3 handoff notes]` stays visible with its meta row.
    expect(visibleText(rowEl(normalNotesLookAlike.id))).toContain("alpha-notes-only");
    expect(
      rowEl(normalNotesLookAlike.id).querySelector("[data-fork-handoff-notes-line]"),
    ).toBeNull();
    expect(rowEl(normalMeta.id).querySelector("[data-fork-handoff-notes-meta]")).toBeNull();
  });

  it("shows the short handoff label in the minimap preview and drops the write turn", () => {
    const userBefore = messageRow({
      id: "user-1",
      text: "Check status",
      runId: "run-7",
      item: { freshContext: false },
    });
    const assistantBefore = messageRow({
      id: "asst-1",
      role: "assistant",
      text: "All good.",
      runId: "run-7",
    });
    const request = writeRow();
    const notes = notesRow();
    const handoff = handoffRow();
    const ack = messageRow({
      id: "asst-handoff",
      role: "assistant",
      text: "Ready.",
      runId: "run-8",
    });

    const items = deriveTimelineMinimapItems([
      userBefore,
      assistantBefore,
      request,
      notes,
      handoff,
      ack,
    ]);
    expect(items.map((item) => item.id)).toEqual(["user-1", handoff.id]);
    const handoffPreview = resolveTimelineMinimapPreview(items[1]!);
    expect(handoffPreview?.userText).toBe(handoffLineSummary(HANDOFF_TEXT));
    expect(handoffPreview?.userText).not.toContain("Recent conversation");
    expect(handoffPreview?.assistantText).toBe("Ready.");
  });

  it("gives find one copy of a handoff, which a match opens, and none of the write prompt", async () => {
    await using screen = await renderRow(handoffRow(), true);
    const ranges = collectThreadFindRanges(screen.container, "Recent conversation");
    expect(ranges).toHaveLength(1);
    const fold = ranges[0]!.range.startContainer.parentElement!.closest("[hidden]")!;
    fold.dispatchEvent(new Event("beforematch"));
    await expect.poll(() => visibleText(screen.container)).toContain("Recent conversation");

    await using writeScreen = await renderRow(writeRow(), true);
    expect(
      collectThreadFindRanges(writeScreen.container, "T3 is about to move this thread"),
    ).toEqual([]);
  });

  it("shows nothing for the write turn's prompt, also with the fallback and loud marks", async () => {
    for (const suffix of ["", ":fallback", ":fallback:loud"]) {
      await using screen = await renderRow(writeRow(suffix));
      expect(visibleText(screen.container), suffix).toBe("");
      expect(screen.container.querySelector("[data-fork-handoff-write]"), suffix).not.toBeNull();
    }
  });

  it("reads N from the header, also for the loud and the retried handoff ids", async () => {
    for (const suffix of [":loud", ":retry1", ":loud:retry1"]) {
      const text = HANDOFF_TEXT.replace("[T3 handoff 3]", "[T3 handoff 12]");
      const row = messageRow({ id: `handoff:${THREAD}:run-7${suffix}`, text });
      expect(handoffNumber(row), suffix).toBe(12);
      await using screen = await renderRow(row);
      expect(visibleDividers(screen.container)).toEqual([handoffLineSummary(text)]);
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
