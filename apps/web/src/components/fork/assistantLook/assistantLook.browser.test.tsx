// Fork (assistant texting look): the real timeline in a browser, with the thread
// shells and the resolved roles faked. The look is CSS on upstream's row markup, so these tests read
// the computed style: if upstream changes a row's markup and the selector stops matching, they fail.
// Each test names the question it answers.
import { useAtomSet } from "@effect/atom-react";
import {
  EnvironmentId,
  MessageId,
  NodeId,
  PlanId,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  RunId,
  ThreadId,
  TurnItemId,
} from "@t3tools/contracts";
import { DEFAULT_CLIENT_SETTINGS } from "@t3tools/contracts/settings";
import type { LegendListRef } from "@legendapp/list/react";
import * as DateTime from "effect/DateTime";
import { createRef, useEffect, type ComponentProps, type ReactNode } from "react";
import { describe, expect, it, vi } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import "~/index.css";
import { act, render } from "../../../../test/render";

const ENV = "environment-local";
const PROJECT = "project-game";
const CREATED_AT = "2026-11-29T12:00:00.000Z";

const fake = vi.hoisted(() => ({
  shells: new Map<string, unknown>(),
  shellAtoms: new Map<string, unknown>(),
}));

const roles = (assistant: string) =>
  new Map([
    [
      EnvironmentId.make(ENV),
      { assistant: ThreadId.make(assistant), orchestrators: new Map<ProjectId, ThreadId>() },
    ],
  ]);

vi.mock(import("../calmSidebar/threadRolesAtom"), async () => {
  const { Atom: A } = await import("effect/reactivity");
  return { forkThreadRolesAtom: A.make(new Map()) as never };
});
vi.mock(import("../../../state/threads"), async (original) => {
  const actual = await original();
  const { Atom: A } = await import("effect/reactivity");
  return {
    ...actual,
    environmentThreadShells: {
      ...actual.environmentThreadShells,
      threadShellAtom: ((ref: { threadId: string }) => {
        let atom = fake.shellAtoms.get(ref.threadId);
        if (atom === undefined) {
          atom = A.make(fake.shells.get(ref.threadId) ?? null);
          fake.shellAtoms.set(ref.threadId, atom);
        }
        return atom;
      }) as never,
    },
  };
});

import { __setClientSettingsForTests } from "../../../hooks/useSettings";
import { MessagesTimeline } from "../../chat/MessagesTimeline";
import { forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";
import { ComposerHandleContext } from "../../../composerHandleContext";
import { useForkQuickReplySend } from "./quickReplies";

type TimelineProps = ComponentProps<typeof MessagesTimeline>;
type Entry = TimelineProps["timelineEntries"][number];

let nextThread = 0;
/** A top-level thread shell; every test gets fresh ids, since the timeline remembers per thread. */
function thread(name: string): string {
  const id = `${name}-${(nextThread += 1)}`;
  fake.shells.set(id, {
    environmentId: EnvironmentId.make(ENV),
    id: ThreadId.make(id),
    projectId: ProjectId.make(PROJECT),
    lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: ThreadId.make(id) },
    delegatedFrom: null,
    archivedAt: null,
    deletedAt: null,
  });
  return id;
}

function message(id: string, role: "user" | "assistant", text: string): Entry {
  return {
    id: `entry-${id}`,
    kind: "message",
    createdAt: CREATED_AT,
    message: {
      id: MessageId.make(id),
      role,
      text,
      runId: null,
      createdAt: CREATED_AT,
      updatedAt: CREATED_AT,
      streaming: false,
    },
  };
}

const AT = DateTime.makeUnsafe(CREATED_AT);
const CARD_THREAD = ThreadId.make("thread-cards");

/** An event row as the server projects a request item into this thread (visibility "local"). */
function request(id: string, fields: Record<string, unknown>): Entry {
  return {
    id: `entry-${id}`,
    kind: "event",
    createdAt: CREATED_AT,
    projectedItem: {
      position: 0,
      visibility: "local",
      sourceThreadId: CARD_THREAD,
      sourceItemId: TurnItemId.make(id),
      item: {
        id: TurnItemId.make(id),
        threadId: CARD_THREAD,
        runId: null,
        nodeId: null,
        providerThreadId: null,
        providerTurnId: null,
        nativeItemRef: null,
        parentItemId: null,
        ordinal: 0,
        status: "completed",
        title: null,
        startedAt: AT,
        completedAt: AT,
        updatedAt: AT,
        ...fields,
      },
    },
  } as never;
}

function feedbackPreview(subject: string) {
  return {
    kind: "bug",
    subject,
    expected: "It loads",
    actual: "It timed out",
    workaround: "",
    trace: null,
  };
}

const ENTRIES: ReadonlyArray<Entry> = [
  message("question", "user", "Can you book the table?"),
  message("answer", "assistant", "Booked for seven."),
  // A new turn, so "Booked for seven." stays its turn's last reply: a second assistant message in
  // the same turn would fold it into upstream's "Worked for" group, out of the tests' sight.
  message("follow-up", "user", "Thanks. What about the train?"),
  // A reply that offers quick replies: its closing fence becomes buttons in the look.
  message(
    "offer",
    "assistant",
    "Shall I book the train too?\n\n```replies\nYes, book it\nNot yet\n```",
  ),
  {
    id: "sent",
    kind: "sent-message",
    createdAt: CREATED_AT,
    runId: RunId.make("run-sent"),
    text: "The draft you asked for",
  } as Entry,
  // Cards the assistant shows: a visual (html_render) and a proposed plan.
  {
    id: "visual",
    kind: "html-render",
    createdAt: CREATED_AT,
    runId: RunId.make("run-visual"),
    htmlRender: { attachmentId: "visual", title: "Weekly chart", height: 200 },
  } as Entry,
  {
    id: "plan",
    kind: "proposed-plan",
    createdAt: CREATED_AT,
    proposedPlan: {
      id: PlanId.make("plan-trip"),
      runId: null,
      planMarkdown: "# Trip plan\n\n- Book the train",
      status: "active",
      createdAt: CREATED_AT,
      updatedAt: CREATED_AT,
    },
  } as Entry,
  // The request cards, as upstream draws them: each open card and its settled line.
  request("secret-open", {
    type: "secret_request",
    label: "Restaurant token",
    reason: "Paste the token for the booking site",
    secretStatus: "pending",
  }),
  request("secret-settled", {
    type: "secret_request",
    label: "Old token",
    reason: "Paste the old token",
    secretStatus: "saved",
  }),
  request("link-open", {
    type: "link_request",
    url: "https://laptop.example.test",
    reason: "Link the laptop so I can read the menu",
    linkStatus: "pending",
  }),
  request("link-settled", {
    type: "link_request",
    url: "https://desk.example.test",
    reason: "Link the desk machine",
    linkStatus: "linked",
    linkedLabel: "Desk machine",
  }),
  request("feedback-open", {
    type: "feedback_request",
    preview: feedbackPreview("The booking page timed out"),
    feedbackStatus: "pending",
  }),
  request("feedback-settled", {
    type: "feedback_request",
    preview: feedbackPreview("The menu did not load"),
    feedbackStatus: "sent",
  }),
  // A lifecycle row (a subagent): not a card the assistant shows, so it keeps upstream's look.
  request("subagent", {
    type: "subagent",
    title: "Check the opening hours",
    subagentId: NodeId.make("subagent-hours"),
    origin: "app_owned",
    driver: ProviderDriverKind.make("codex"),
    providerInstanceId: ProviderInstanceId.make("codex"),
    childThreadId: null,
    prompt: "",
    result: null,
  }),
];

let setRoles: ((value: ReturnType<typeof roles>) => void) | null = null;

/** What a quick-reply press did to the fake composer (its draft is empty) and to the send. */
const pressed = { inserted: [] as string[], sends: 0 };
const EMPTY_DRAFT = {
  prompt: "",
  images: [],
  files: [],
  terminalContexts: [],
  previewAnnotations: [],
  reviewComments: [],
  threadContexts: [],
  environmentContexts: [],
};
const composerFor = (threadKey: string) => ({
  current: {
    getAttachmentTargetKey: () => threadKey,
    getSendContext: () => EMPTY_DRAFT,
    insertTextAtEnd: (text: string) => {
      pressed.inserted.push(text);
      return true;
    },
  },
});
const countSend = () => {
  pressed.sends += 1;
};

/** The app's composer handle (CommandPalette's provider) and ChatView's send, as the app has them. */
function QuickReplyHost(props: { readonly threadKey: string; readonly children: ReactNode }) {
  useForkQuickReplySend(props.threadKey, countSend);
  return (
    <ComposerHandleContext value={composerFor(props.threadKey) as never}>
      {props.children}
    </ComposerHandleContext>
  );
}
function RolesHandle() {
  const set = useAtomSet(forkThreadRolesAtom as never) as never;
  useEffect(() => {
    setRoles = set;
  }, [set]);
  return null;
}

/** The window: a wide desktop by default. `lane` is what ChatCanvas sets on wide windows. */
interface Layout {
  readonly width?: number;
  readonly lane?: { readonly offset: number; readonly width: number };
  readonly isWorking?: boolean;
  readonly entries?: ReadonlyArray<Entry>;
}

async function renderTimeline(
  threadId: string,
  assistant: string,
  chatView: boolean,
  layout: Layout = {},
) {
  __setClientSettingsForTests({ ...DEFAULT_CLIENT_SETTINGS, assistantChatView: chatView });
  const container = document.createElement("div");
  container.style.cssText = `height: 3200px; width: ${layout.width ?? 900}px; display: flex; flex-direction: column;`;
  if (layout.lane !== undefined) {
    container.style.setProperty("--html-preview-lane-offset", `${layout.lane.offset}px`);
    container.style.setProperty("--html-preview-lane-width", `${layout.lane.width}px`);
  }
  const props = {
    isWorking: layout.isWorking ?? false,
    listRef: createRef<LegendListRef | null>(),
    latestRun: null,
    turnDiffSummaries: [],
    runs: [],
    routeThreadKey: `${ENV}:${threadId}`,
    onOpenThread: () => {},
    onForkFromRun: async () => {},
    supportsConversationRollback: false,
    onRevertToTurnCount: () => {},
    isRevertingCheckpoint: false,
    onImageExpand: () => {},
    activeThreadEnvironmentId: EnvironmentId.make(ENV),
    markdownCwd: undefined,
    resolvedTheme: "light",
    timestampFormat: "locale",
    workspaceRoot: undefined,
    anchorMessageId: null,
    onAnchorReady: () => {},
    onAnchorSizeChanged: () => {},
    contentInsetEndAdjustment: 0,
    emptyPlaceholderInset: 0,
    liveFollowEnabled: true,
    onIsAtEndChange: () => {},
  } satisfies Omit<TimelineProps, "timelineEntries">;
  const timelineEntries = (layout.entries ?? ENTRIES) as Entry[];
  // No renderHtmlRender: the visual is upstream's real row, with its .html-preview-lane wrapper.
  const screen = await render(
    <>
      <RolesHandle />
      <QuickReplyHost threadKey={props.routeThreadKey}>
        <MessagesTimeline {...props} timelineEntries={timelineEntries} />
      </QuickReplyHost>
    </>,
    { container },
  );
  await act(() => setRoles?.(roles(assistant)));
  if (layout.entries === undefined) {
    await expect.element(screen.getByText("Booked for seven.")).toBeVisible();
  }
  return screen;
}

/** The row's content box, which the look draws as a bubble; null while the row is not rendered. */
function bubble(container: HTMLElement, selector: string): HTMLElement {
  const content = container.querySelector<HTMLElement>(`${selector} > div`);
  if (content === null) throw new Error(`Missing row ${selector}`);
  return content;
}
const ASSISTANT_ROW = '[data-timeline-row-kind="message"][data-message-role="assistant"]';
const SENT_ROW = '[data-timeline-row-kind="sent-message"]';
const USER_ROW = '[data-timeline-row-kind="message"][data-message-role="user"]';
const VISUAL_ROW = '[data-timeline-row-kind="html-render"]';
const PLAN_ROW = '[data-timeline-row-kind="proposed-plan"]';

/**
 * A request row's own child, found by the text upstream's card shows (not by its classes): the
 * look is CSS on that child, so if upstream wraps the card or moves `data-v2-item-type`, this
 * throws or the style checks fail.
 */
async function requestCard(container: HTMLElement, text: string): Promise<HTMLElement> {
  return vi.waitFor(() => {
    const row = [...container.querySelectorAll('[data-timeline-row-kind="event"]')].find((el) =>
      el.textContent?.includes(text),
    );
    if (row === undefined) throw new Error(`Missing request row "${text}"`);
    const card = row.firstElementChild;
    if (!(card instanceof HTMLElement) || !card.hasAttribute("data-v2-item-type")) {
      throw new Error(`Request row "${text}" has no data-v2-item-type child`);
    }
    return card;
  });
}
/** A settled line: the row's `data-v2-item-type` element (upstream nests the subagent's in its work log). */
async function settledLine(container: HTMLElement, text: string): Promise<HTMLElement> {
  return vi.waitFor(() => {
    const row = [...container.querySelectorAll('[data-timeline-row-kind="event"]')].find((el) =>
      el.textContent?.includes(text),
    );
    const line = row?.querySelector("[data-v2-item-type]");
    if (!(line instanceof HTMLElement)) throw new Error(`Missing settled line "${text}"`);
    return line;
  });
}
const OPEN_CARDS = [
  "Paste the token for the booking site",
  "Link the laptop so I can read the menu",
  "The booking page timed out",
] as const;
// The settled lines show the item's label and its outcome, not the reason. The subagent row is
// here too: if the card selector is ever widened to all `data-v2-item-type` rows, it turns red.
const SETTLED_LINES = [
  "Old token · Saved",
  "Linked Desk machine",
  "T3 team · Sent",
  "Check the opening hours",
] as const;

/** Where a mascot avatar starts on screen: the mounted mascot element when present, else `::before`. */
function faceLeft(element: HTMLElement): number {
  const rowAvatar = element.parentElement?.querySelector<HTMLElement>(
    ":scope > [data-fork-assistant-avatar]",
  );
  if (rowAvatar !== null && rowAvatar !== undefined) {
    return rowAvatar.getBoundingClientRect().left;
  }
  const style = getComputedStyle(element);
  return (
    element.getBoundingClientRect().left +
    Number.parseFloat(style.borderLeftWidth) +
    Number.parseFloat(getComputedStyle(element, "::before").left)
  );
}
/** Two faces or edges line up: within the 1px a card's own border adds. */
function expectAligned(actual: number, expected: number, label: string) {
  expect(Math.abs(actual - expected), label).toBeLessThanOrEqual(1.5);
}
const contentLeft = (element: HTMLElement) =>
  element.getBoundingClientRect().left +
  Number.parseFloat(getComputedStyle(element).borderLeftWidth) +
  Number.parseFloat(getComputedStyle(element).paddingLeft);

/** A card keeps its own frame: it gets the assistant's column and face, but no bubble. */
function sitsInAssistantColumn(element: HTMLElement): boolean {
  const style = getComputedStyle(element);
  const face = getComputedStyle(element, "::before");
  return (
    style.paddingInlineStart === "40px" &&
    style.backgroundColor === "rgba(0, 0, 0, 0)" &&
    face.content === '""' &&
    face.width === "30px" &&
    face.left === "0px"
  );
}

/** An open request card: moved 2.5rem in, with the face in the margin left of it. */
function cardInAssistantColumn(element: HTMLElement): boolean {
  const face = getComputedStyle(element, "::before");
  return (
    getComputedStyle(element).marginInlineStart === "40px" &&
    face.content === '""' &&
    face.width === "30px" &&
    face.left === "-40px"
  );
}

function looksLikeBubble(element: HTMLElement): boolean {
  const style = getComputedStyle(element);
  const rowAvatar = element.parentElement?.querySelector<HTMLElement>(
    ":scope > [data-fork-assistant-avatar]",
  );
  const hasRowMascot =
    rowAvatar !== null &&
    rowAvatar !== undefined &&
    Math.abs(rowAvatar.getBoundingClientRect().width - 30) <= 1 &&
    rowAvatar.querySelector("[data-fork-mascot]") !== null;
  const face = getComputedStyle(element, "::before");
  const hasPseudoFace = face.content === '""' && face.width === "30px";
  return (
    style.borderTopLeftRadius !== "0px" &&
    style.backgroundColor !== "rgba(0, 0, 0, 0)" &&
    style.marginInlineStart === "40px" &&
    (hasRowMascot || hasPseudoFace)
  );
}
const lookRoot = (container: HTMLElement) => container.querySelector("[data-fork-look]");

async function expectNoCardLook(container: HTMLElement) {
  for (const row of [VISUAL_ROW, PLAN_ROW]) {
    expect(sitsInAssistantColumn(bubble(container, row)), row).toBe(false);
    expect(getComputedStyle(bubble(container, row), "::before").content, row).toBe("none");
  }
  for (const text of OPEN_CARDS) {
    const card = await requestCard(container, text);
    expect(getComputedStyle(card).marginInlineStart, text).toBe("0px");
    expect(getComputedStyle(card, "::before").content, text).toBe("none");
  }
}

describe("assistant texting look", () => {
  it("draws the assistant's replies and its send_to_user text as left bubbles with a face", async () => {
    const id = thread("assistant");
    await using screen = await renderTimeline(id, id, true);
    expect(lookRoot(screen.container)?.getAttribute("data-fork-look")).toBe("assistant");
    await vi.waitFor(() => {
      expect(looksLikeBubble(bubble(screen.container, ASSISTANT_ROW))).toBe(true);
      expect(looksLikeBubble(bubble(screen.container, SENT_ROW))).toBe(true);
    });
    const assistantBox = bubble(screen.container, ASSISTANT_ROW).getBoundingClientRect();
    const rowBox = screen.container.querySelector(ASSISTANT_ROW)!.getBoundingClientRect();
    // Left: the bubble starts after the face, and leaves room on the right.
    expect(assistantBox.left - rowBox.left).toBeLessThan(rowBox.width / 4);
    expect(assistantBox.right).toBeLessThan(rowBox.right);
  });

  it("sits the cards the assistant shows (a visual, a plan) in its column with the face, without a bubble", async () => {
    const id = thread("assistant");
    await using screen = await renderTimeline(id, id, true);
    await vi.waitFor(() => {
      expect(bubble(screen.container, VISUAL_ROW).classList.contains("html-preview-lane")).toBe(
        true,
      );
      expect(sitsInAssistantColumn(bubble(screen.container, VISUAL_ROW))).toBe(true);
      expect(sitsInAssistantColumn(bubble(screen.container, PLAN_ROW))).toBe(true);
    });
    // The faces line up with the bubbles' face, and the cards start where the bubbles do.
    const reply = bubble(screen.container, ASSISTANT_ROW);
    for (const row of [VISUAL_ROW, PLAN_ROW]) {
      const wrapper = bubble(screen.container, row);
      expectAligned(faceLeft(wrapper), faceLeft(reply), row);
      expectAligned(contentLeft(wrapper), reply.getBoundingClientRect().left, row);
    }
  });

  it("in a wide window, the visual's wider lane keeps the face and the visual in the assistant's column", async () => {
    const id = thread("assistant");
    // ChatCanvas: the preview lane runs 120px left of the chat column and is 1140px wide.
    await using screen = await renderTimeline(id, id, true, {
      width: 900,
      lane: { offset: -120, width: 1140 },
    });
    const lane = await vi.waitFor(() => {
      const wrapper = bubble(screen.container, VISUAL_ROW);
      expect(wrapper.classList.contains("html-preview-lane")).toBe(true);
      // The test really is the wide case: upstream's lane sits 120px left of the chat column.
      expect(getComputedStyle(wrapper).marginInlineStart).toBe("-120px");
      expect(getComputedStyle(wrapper, "::before").content).toBe('""');
      return wrapper;
    });
    const reply = bubble(screen.container, ASSISTANT_ROW);
    const row = screen.container.querySelector(VISUAL_ROW)!.getBoundingClientRect();
    expectAligned(faceLeft(lane), faceLeft(reply), "face");
    expectAligned(contentLeft(lane), reply.getBoundingClientRect().left, "visual");
    // The visual keeps the lane's extra width on the right, as upstream sets it.
    expectAligned(lane.getBoundingClientRect().right, row.left - 120 + 1140, "right edge");
  });

  it("sits an open secret, link or feedback card in the assistant's column; settled lines stay", async () => {
    const id = thread("assistant");
    await using screen = await renderTimeline(id, id, true);
    const reply = bubble(screen.container, ASSISTANT_ROW);
    for (const text of OPEN_CARDS) {
      const card = await requestCard(screen.container, text);
      await vi.waitFor(() => expect(cardInAssistantColumn(card), text).toBe(true));
      expectAligned(faceLeft(card), faceLeft(reply), text);
    }
    for (const text of SETTLED_LINES) {
      const line = await settledLine(screen.container, text);
      expect(getComputedStyle(line).marginInlineStart, text).toBe("0px");
      expect(getComputedStyle(line, "::before").content, text).toBe("none");
    }
  });

  it("at phone width, the bubbles and cards keep the face column and fit the screen", async () => {
    const id = thread("assistant");
    // A phone's window, so the timeline's own breakpoints are the phone's too.
    const viewport = { width: window.innerWidth, height: window.innerHeight };
    await page.viewport(375, 800);
    await using _viewport = {
      [Symbol.asyncDispose]: () => page.viewport(viewport.width, viewport.height),
    };
    await using screen = await renderTimeline(id, id, true, { width: 375 });
    const right = screen.container.getBoundingClientRect().right;
    const reply = bubble(screen.container, ASSISTANT_ROW);
    await vi.waitFor(() => expect(looksLikeBubble(reply)).toBe(true));
    const cards = [
      bubble(screen.container, VISUAL_ROW),
      bubble(screen.container, PLAN_ROW),
      ...(await Promise.all(OPEN_CARDS.map((text) => requestCard(screen.container, text)))),
    ];
    for (const [index, card] of [reply, ...cards].entries()) {
      expectAligned(faceLeft(card), faceLeft(reply), `card ${index}`);
      expect(card.getBoundingClientRect().right, `card ${index}`).toBeLessThanOrEqual(right + 0.5);
    }
    // The 2.5rem column leaves the visual most of a 375px screen.
    const visual = bubble(screen.container, VISUAL_ROW);
    const style = getComputedStyle(visual);
    const visualWidth =
      visual.clientWidth -
      Number.parseFloat(style.paddingLeft) -
      Number.parseFloat(style.paddingRight);
    expect(visualWidth).toBeGreaterThan(280);
  });

  it("keeps the user's own messages as upstream's bubbles, without a face", async () => {
    const id = thread("assistant");
    await using screen = await renderTimeline(id, id, true);
    await vi.waitFor(() => expect(lookRoot(screen.container)).not.toBeNull());
    expect(looksLikeBubble(bubble(screen.container, USER_ROW))).toBe(false);
    expect(getComputedStyle(bubble(screen.container, USER_ROW), "::before").content).toBe("none");
  });

  it("offers a reply's closing replies fence as buttons that send through the composer, not as a code block", async () => {
    const id = thread("assistant");
    await using screen = await renderTimeline(id, id, true);
    const yes = screen.getByRole("button", { name: "Yes, book it" });
    await expect.element(yes).toBeVisible();
    await expect.element(screen.getByRole("button", { name: "Not yet" })).toBeVisible();
    const fence = screen.container.querySelector<HTMLElement>('[data-language="replies"]');
    expect(fence === null || getComputedStyle(fence).display === "none").toBe(true);
    pressed.inserted.length = 0;
    pressed.sends = 0;
    await yes.click();
    expect(pressed).toEqual({ inserted: ["Yes, book it"], sends: 1 });
  });

  it("with the setting off, the assistant's thread is upstream's timeline", async () => {
    const id = thread("assistant");
    await using screen = await renderTimeline(id, id, false);
    expect(lookRoot(screen.container)).toBeNull();
    // Quick replies: no buttons, and the fence is upstream's code block.
    await vi.waitFor(() =>
      expect(screen.container.querySelector('[data-language="replies"]')).not.toBeNull(),
    );
    expect(screen.container.querySelector("[data-fork-quick-replies]")).toBeNull();
    expect(looksLikeBubble(bubble(screen.container, ASSISTANT_ROW))).toBe(false);
    expect(looksLikeBubble(bubble(screen.container, SENT_ROW))).toBe(false);
    await expectNoCardLook(screen.container);
  });

  it("leaves a thread that is not the assistant unchanged", async () => {
    const assistant = thread("assistant");
    const other = thread("other");
    await using screen = await renderTimeline(other, assistant, true);
    expect(lookRoot(screen.container)).toBeNull();
    expect(looksLikeBubble(bubble(screen.container, ASSISTANT_ROW))).toBe(false);
    await expectNoCardLook(screen.container);
  });

  it("follows the role: when it moves to another thread, the look goes", async () => {
    const id = thread("assistant");
    const next = thread("next");
    await using screen = await renderTimeline(id, id, true);
    await vi.waitFor(() => expect(lookRoot(screen.container)).not.toBeNull());
    await act(() => setRoles?.(roles(next)));
    await vi.waitFor(() => expect(lookRoot(screen.container)).toBeNull());
    expect(looksLikeBubble(bubble(screen.container, ASSISTANT_ROW))).toBe(false);
  });

  it("an unknown thread key (no shell yet) shows upstream's timeline", async () => {
    await using screen = await renderTimeline("not-loaded", "not-loaded", true);
    expect(lookRoot(screen.container)).toBeNull();
  });

  it("renders the animated neutral mascot (no blue primary) beside assistant messages", async () => {
    const id = thread("assistant");
    await using screen = await renderTimeline(id, id, true);
    const root = lookRoot(screen.container) as HTMLElement;
    expect(root).not.toBeNull();
    // Neutral charcoal primary inside the assistant timeline, never upstream's blue.
    expect(getComputedStyle(root).getPropertyValue("--primary").trim()).toBe("#18181b");
    const mascots = screen.container.querySelectorAll<HTMLElement>(
      `${ASSISTANT_ROW} [data-fork-mascot]`,
    );
    expect(mascots.length).toBeGreaterThan(0);
    const latestMascot = mascots[mascots.length - 1]!;
    expect(latestMascot.dataset.mood).toBe("idle");
    // Neutral white body, rosy cheeks, dark pill eyes (styled via CSS, never blue).
    const body = latestMascot.querySelector<SVGElement>('[data-fork-mascot-part="body"]')!;
    const eyes = latestMascot.querySelector<SVGElement>('[data-fork-mascot-part="eyes"]')!;
    expect(getComputedStyle(body).fill).toBe("rgb(255, 255, 255)");
    expect(getComputedStyle(eyes).fill).toBe("rgb(17, 17, 17)");
    // No mascot avatar on user messages.
    expect(screen.container.querySelector(`${USER_ROW} [data-fork-mascot]`)).toBeNull();
  });

  it("shows the thinking mascot and chat bubble while working, and folds completed tool activity quietly", async () => {
    const id = thread("assistant");
    const runId = RunId.make("run-tools");
    const entries: Entry[] = [
      message("ask-tools", "user", "Check my open tasks"),
      {
        id: "work-check",
        kind: "work",
        createdAt: CREATED_AT,
        entry: {
          id: "work-check",
          createdAt: CREATED_AT,
          runId,
          label: "Read threads",
          tone: "tool",
          itemType: "dynamic_tool",
        },
      } as unknown as Entry,
      {
        id: "entry-reply-tools",
        kind: "message",
        createdAt: CREATED_AT,
        message: {
          id: MessageId.make("reply-tools"),
          role: "assistant",
          text: "You have two open tasks.",
          runId,
          createdAt: CREATED_AT,
          updatedAt: CREATED_AT,
          streaming: false,
        },
      },
      message("ask-next", "user", "Summarize the second one"),
    ];
    await using screen = await renderTimeline(id, id, true, { isWorking: true, entries });
    await expect.element(screen.getByText("You have two open tasks.")).toBeVisible();
    // Completed turn's tool work folds away behind a compact borderless pill.
    const fold = await vi.waitFor(() => {
      const el = screen.container.querySelector<HTMLElement>(
        '[data-timeline-row-kind="turn-fold"] > div',
      );
      expect(el).not.toBeNull();
      return el!;
    });
    expect(getComputedStyle(fold).borderBottomWidth).toBe("0px");
    expect(getComputedStyle(fold).marginInlineStart).toBe("40px");
    // Active turn's thinking row renders as a chat bubble with the animated thinking mascot.
    const thinking = await vi.waitFor(() => {
      const el = screen.container.querySelector<HTMLElement>(
        '[data-timeline-row-kind="thinking"] > div',
      );
      expect(el).not.toBeNull();
      return el!;
    });
    expect(getComputedStyle(thinking).marginInlineStart).toBe("40px");
    expect(getComputedStyle(thinking).backgroundColor).not.toBe("rgba(0, 0, 0, 0)");
    expect(getComputedStyle(thinking, "::before").content).toBe('""');
    expect(getComputedStyle(thinking, "::before").width).toBe("30px");
  });

  it("switches a streaming reply's mascot from thinking to happy when the reply lands", async () => {
    const id = thread("assistant");
    const streamingEntries: Entry[] = [
      message("ask-stream", "user", "Hi there"),
      {
        id: "entry-stream",
        kind: "message",
        createdAt: CREATED_AT,
        message: {
          id: MessageId.make("stream-reply"),
          role: "assistant",
          text: "Working on it",
          runId: null,
          createdAt: CREATED_AT,
          updatedAt: CREATED_AT,
          streaming: true,
        },
      },
    ];
    const finishedEntries: Entry[] = [
      streamingEntries[0]!,
      {
        id: "entry-stream",
        kind: "message",
        createdAt: CREATED_AT,
        message: {
          id: MessageId.make("stream-reply"),
          role: "assistant",
          text: "All set!",
          runId: null,
          createdAt: CREATED_AT,
          updatedAt: CREATED_AT,
          streaming: false,
        },
      },
    ];
    const screen = await renderTimeline(id, id, true, { entries: streamingEntries });
    await using _screen = screen;
    await expect.element(screen.getByText("Working on it")).toBeVisible();
    const mascot = () =>
      screen.container.querySelector<HTMLElement>(`${ASSISTANT_ROW} [data-fork-mascot]`);
    await vi.waitFor(() => expect(mascot()?.dataset.mood).toBe("thinking"));
    const props = {
      isWorking: false,
      listRef: createRef<LegendListRef | null>(),
      latestRun: null,
      turnDiffSummaries: [],
      runs: [],
      routeThreadKey: `${ENV}:${id}`,
      onOpenThread: () => {},
      onForkFromRun: async () => {},
      supportsConversationRollback: false,
      onRevertToTurnCount: () => {},
      isRevertingCheckpoint: false,
      onImageExpand: () => {},
      activeThreadEnvironmentId: EnvironmentId.make(ENV),
      markdownCwd: undefined,
      resolvedTheme: "light" as const,
      timestampFormat: "locale" as const,
      workspaceRoot: undefined,
      anchorMessageId: null,
      onAnchorReady: () => {},
      onAnchorSizeChanged: () => {},
      contentInsetEndAdjustment: 0,
      emptyPlaceholderInset: 0,
      liveFollowEnabled: true,
      onIsAtEndChange: () => {},
    };
    await screen.rerender(
      <>
        <RolesHandle />
        <QuickReplyHost threadKey={props.routeThreadKey}>
          <MessagesTimeline {...props} timelineEntries={finishedEntries} />
        </QuickReplyHost>
      </>,
    );
    await vi.waitFor(() => expect(mascot()?.dataset.mood).toBe("happy"));
  });
});
