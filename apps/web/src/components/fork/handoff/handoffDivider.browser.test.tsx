import { EnvironmentId, MessageId, RunId, ThreadId } from "@t3tools/contracts";
import * as Atom from "effect/reactivity/Atom";
import { describe, expect, it, vi } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";
import { environmentThreadDetails } from "../../../state/threads";
import { AssistantMetaTimelineRow, AssistantTimelineRow } from "../../chat/TimelineAssistantRows";
import { collectThreadFindRanges, useThreadFindHighlights } from "../../chat/threadFindHighlights";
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
const NOTES_BODY = "Goal: finish handoff fold.\nUnique note fact: alpha-notes-only.";
const NOTES_TEXT = `[T3 handoff notes]\n${NOTES_BODY}`;
const HANDOFF_TEXT =
  "[T3 handoff 3] Thread thread-1, made from run run-7 at 2026-11-28T12:00:00.000Z.\n\n" +
  "Handoff written by the old session:\n" +
  "----- begin handoff from the old session deadbeef -----\n" +
  `${NOTES_BODY}\n` +
  "----- end handoff from the old session deadbeef -----\n\n" +
  "Recent conversation:\n…";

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

/** Drives `useThreadFindHighlights` against a rendered timeline container. */
function FindSelection(props: Parameters<typeof useThreadFindHighlights>[0]) {
  useThreadFindHighlights(props);
  return null;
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
    const request = writeRow(":account:fallback");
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

    // Request, notes reply, notes meta, and the identical retry are all hidden; one gray line shows.
    expect(visibleText(rowEl(request.id))).toBe("");
    expect(visibleText(rowEl(notes.id))).toBe("");
    expect(visibleText(rowEl(meta.id))).toBe("");
    expect(visibleText(rowEl(retry.id))).toBe("");
    expect(visibleDividers(screen.container)).toEqual([handoffLineSummary(HANDOFF_TEXT)]);
    expect(visibleText(rowEl(handoff.id))).toBe(handoffLineSummary(HANDOFF_TEXT));

    // Clicking opens request + notes + handoff message (with the counter inside); clicking again closes.
    const buttons = screen.container.querySelectorAll<HTMLButtonElement>(
      'button[aria-label="Show what was handed off"]',
    );
    expect(buttons).toHaveLength(1);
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

    // Thread find across all rows (including the retry): hidden companion rows contribute nothing
    // themselves, retry does not duplicate handoff-body hits, and real Find selection opens the fold
    // for matches unique to the request, unique to the notes, and in the handoff body.
    await using rangeScreen = await renderTimeline(true);
    const rangeRowEl = (id: string) =>
      rangeScreen.container.querySelector<HTMLElement>(`[data-timeline-row-id="${id}"]`)!;
    expect(
      collectThreadFindRanges(rangeRowEl(request.id), "T3 is about to move this thread"),
    ).toEqual([]);
    expect(
      collectThreadFindRanges(rangeScreen.container, "T3 is about to move this thread").map(
        (match) => match.rowId,
      ),
    ).toEqual([request.id]);
    expect(
      collectThreadFindRanges(rangeScreen.container, "[T3 handoff notes] Goal:").map(
        (match) => match.rowId,
      ),
    ).toEqual([notes.id]);
    expect(
      collectThreadFindRanges(rangeScreen.container, "alpha-notes-only").map(
        (match) => match.rowId,
      ),
    ).toEqual([notes.id, handoff.id]);
    expect(
      collectThreadFindRanges(rangeScreen.container, "Recent conversation").map(
        (match) => match.rowId,
      ),
    ).toEqual([handoff.id]);

    for (const [label, query, activeRowId] of [
      ["request match", "T3 is about to move this thread", request.id],
      ["notes match", "[T3 handoff notes] Goal:", notes.id],
      ["handoff body match", "Recent conversation", handoff.id],
    ] as const) {
      await using findScreen = await renderTimeline(true);
      const onActiveRange = vi.fn<(range: Range | null) => void>();
      await using _highlights = await render(
        <FindSelection
          container={findScreen.container}
          query={query}
          activeRowId={activeRowId}
          activeOccurrence={0}
          onActiveRange={onActiveRange}
        />,
      );
      await expect
        .poll(() => visibleText(findScreen.container), { message: label })
        .toContain(query);
      await expect
        .poll(() => onActiveRange.mock.lastCall?.[0]?.toString().replace(/\s+/g, " ") ?? null, {
          message: label,
        })
        .toBe(query);
      const matchedRowId = onActiveRange.mock.lastCall?.[0]?.startContainer.parentElement
        ?.closest("[data-timeline-row-id]")
        ?.getAttribute("data-timeline-row-id");
      expect(matchedRowId, label).toBe(activeRowId);
    }
  });

  it("folds an orphan write-turn notes reply into one line, while leaving normal and partial-history replies alone", async () => {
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
    const partialHistoryLookAlike = messageRow({
      id: "assistant-partial",
      role: "assistant",
      text: NOTES_TEXT,
      runId: "run-missing-from-projection",
    });
    const partialMeta = assistantMetaRow(partialHistoryLookAlike);

    using _seed = seedProjection({
      rows: [request, notes, normalUser, normalNotesLookAlike, partialHistoryLookAlike],
      runs: [
        { id: "run-write-7", userMessageId: request.id },
        { id: "run-normal", userMessageId: normalUser.id },
      ],
    });

    await using screen = await render(
      <TimelineRowCtx value={timelineCtx(true)}>
        <div data-timeline-row-id={request.id}>
          <UserMessageRow row={request} />
        </div>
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
        <div data-timeline-row-id={partialHistoryLookAlike.id}>
          <AssistantTimelineRow row={partialHistoryLookAlike} />
        </div>
        <div data-timeline-row-id={partialMeta.id}>
          <AssistantMetaTimelineRow row={partialMeta} />
        </div>
      </TimelineRowCtx>,
    );
    const rowEl = (id: string) =>
      screen.container.querySelector<HTMLElement>(`[data-timeline-row-id="${id}"]`)!;

    const expectedNotesLine = `Handoff notes · ${formatHandoffTokens(NOTES_TEXT)}`;
    expect(visibleText(rowEl(notes.id))).toBe(expectedNotesLine);
    expect(visibleText(rowEl(meta.id))).toBe("");
    // Find selection on the relocated request opens the orphan notes panel too.
    expect(collectThreadFindRanges(rowEl(notes.id), "alpha-notes-only")).toHaveLength(1);
    const onActiveRange = vi.fn<(range: Range | null) => void>();
    await using _highlights = await render(
      <FindSelection
        container={screen.container}
        query="T3 is about to move this thread"
        activeRowId={request.id}
        activeOccurrence={0}
        onActiveRange={onActiveRange}
      />,
    );
    await expect.poll(() => visibleText(rowEl(notes.id))).toContain("Handoff request");
    expect(visibleText(rowEl(notes.id))).toContain("alpha-notes-only");

    // Both a confirmed non-write reply and a partial-history reply (missing run and prompt)
    // starting with `[T3 handoff notes]` stay visible with their action/timestamp meta bar.
    for (const [label, replyRow, metaRow] of [
      ["confirmed normal reply", normalNotesLookAlike, normalMeta],
      ["partial-history reply", partialHistoryLookAlike, partialMeta],
    ] as const) {
      expect(visibleText(rowEl(replyRow.id)), label).toContain("alpha-notes-only");
      expect(
        rowEl(replyRow.id).querySelector(
          "[data-fork-handoff-notes-line], [data-fork-handoff-notes-hidden]",
        ),
        label,
      ).toBeNull();
      expect(rowEl(metaRow.id).querySelector("[data-fork-handoff-notes-meta]"), label).toBeNull();
      expect(visibleText(rowEl(metaRow.id)), label).not.toBe("");
    }
  });

  it("shows nothing for the write turn's prompt, also with the account, fallback and loud marks", async () => {
    for (const suffix of [
      "",
      ":account",
      ":fallback",
      ":account:fallback",
      ":account:fallback:loud",
    ]) {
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
