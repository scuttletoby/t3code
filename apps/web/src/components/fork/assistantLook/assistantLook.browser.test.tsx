// Fork (assistant texting look): the real timeline in a browser, with the thread
// shells and the resolved roles faked. The look is CSS on upstream's row markup, so these tests read
// the computed style: if upstream changes a row's markup and the selector stops matching, they fail.
// Each test names the question it answers.
import { useAtomSet } from "@effect/atom-react";
import { EnvironmentId, MessageId, ProjectId, RunId, ThreadId } from "@t3tools/contracts";
import { DEFAULT_CLIENT_SETTINGS } from "@t3tools/contracts/settings";
import type { LegendListRef } from "@legendapp/list/react";
import { createRef, useEffect, type ComponentProps } from "react";
import { describe, expect, it, vi } from "vite-plus/test";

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

const ENTRIES: ReadonlyArray<Entry> = [
  message("question", "user", "Can you book the table?"),
  message("answer", "assistant", "Booked for seven."),
  {
    id: "sent",
    kind: "sent-message",
    createdAt: CREATED_AT,
    runId: RunId.make("run-sent"),
    text: "The draft you asked for",
  } as Entry,
];

let setRoles: ((value: ReturnType<typeof roles>) => void) | null = null;
function RolesHandle() {
  const set = useAtomSet(forkThreadRolesAtom as never) as never;
  useEffect(() => {
    setRoles = set;
  }, [set]);
  return null;
}

async function renderTimeline(threadId: string, assistant: string, chatView: boolean) {
  __setClientSettingsForTests({ ...DEFAULT_CLIENT_SETTINGS, assistantChatView: chatView });
  const container = document.createElement("div");
  container.style.cssText = "height: 900px; width: 900px; display: flex; flex-direction: column;";
  const props = {
    isWorking: false,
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
  const screen = await render(
    <>
      <RolesHandle />
      <MessagesTimeline {...props} timelineEntries={ENTRIES as Entry[]} />
    </>,
    { container },
  );
  await act(() => setRoles?.(roles(assistant)));
  await expect.element(screen.getByText("Booked for seven.")).toBeVisible();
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

function looksLikeBubble(element: HTMLElement): boolean {
  const style = getComputedStyle(element);
  const face = getComputedStyle(element, "::before");
  return (
    style.borderTopLeftRadius !== "0px" &&
    style.backgroundColor !== "rgba(0, 0, 0, 0)" &&
    style.marginInlineStart === "40px" &&
    face.content === '""' &&
    face.width === "30px"
  );
}
const lookRoot = (container: HTMLElement) => container.querySelector("[data-fork-look]");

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

  it("keeps the user's own messages as upstream's bubbles, without a face", async () => {
    const id = thread("assistant");
    await using screen = await renderTimeline(id, id, true);
    await vi.waitFor(() => expect(lookRoot(screen.container)).not.toBeNull());
    expect(looksLikeBubble(bubble(screen.container, USER_ROW))).toBe(false);
    expect(getComputedStyle(bubble(screen.container, USER_ROW), "::before").content).toBe("none");
  });

  it("with the setting off, the assistant's thread is upstream's timeline", async () => {
    const id = thread("assistant");
    await using screen = await renderTimeline(id, id, false);
    expect(lookRoot(screen.container)).toBeNull();
    expect(looksLikeBubble(bubble(screen.container, ASSISTANT_ROW))).toBe(false);
    expect(looksLikeBubble(bubble(screen.container, SENT_ROW))).toBe(false);
  });

  it("leaves a thread that is not the assistant unchanged", async () => {
    const assistant = thread("assistant");
    const other = thread("other");
    await using screen = await renderTimeline(other, assistant, true);
    expect(lookRoot(screen.container)).toBeNull();
    expect(looksLikeBubble(bubble(screen.container, ASSISTANT_ROW))).toBe(false);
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
});
