// Fork: the bottom inset shrinks (a question panel gets shorter) while a smooth end follow
// still runs, here from a reply that just arrived. Legend List queues the inset settle's instant
// end pins behind that animation, so without useForkInsetSettlePin the earlier reply the shrink
// reveals shows and the list slides about 1000 px down to the end over half a second.
import { EnvironmentId, MessageId, RunId } from "@t3tools/contracts/baseSchemas";
import type { LegendListRef } from "@legendapp/list/react";
import { createRef, type ComponentProps } from "react";
import { expect, it, vi } from "vite-plus/test";

import "~/index.css";
import { act, render } from "../../../../test/render";
import { MessagesTimeline } from "../../chat/MessagesTimeline";

type TimelineProps = ComponentProps<typeof MessagesTimeline>;
type Entry = TimelineProps["timelineEntries"][number];

const CREATED_AT = "2026-03-17T19:12:28.000Z";
const RUN_ID = RunId.make("active");

function message(id: string, role: "user" | "assistant", text: string, runId: RunId | null): Entry {
  return {
    id: `entry-${id}`,
    kind: "message",
    createdAt: CREATED_AT,
    message: {
      id: MessageId.make(id),
      role,
      text,
      runId,
      createdAt: CREATED_AT,
      updatedAt: CREATED_AT,
      streaming: false,
    },
  };
}

const ENTRIES: Entry[] = [
  message("earlier-prompt", "user", "Run the checks.", null),
  message("earlier-reply", "assistant", "Previous result.\n\n".repeat(36), null),
  message("prompt", "user", "Start another run.", RUN_ID),
  ...Array.from({ length: 12 }, (_, i) =>
    message(`check-${i}`, "assistant", `Checking ${i}.`, RUN_ID),
  ),
  {
    id: "question",
    kind: "work",
    createdAt: CREATED_AT,
    entry: {
      id: "question",
      createdAt: CREATED_AT,
      runId: RUN_ID,
      label: "Input requested",
      itemType: "user_input_request",
      tone: "tool",
    },
  } as Entry,
  message("last", "assistant", "Still working.", RUN_ID),
];

it("keeps the end when the question shrinks during a smooth follow", async () => {
  const listRef = createRef<LegendListRef | null>();
  const props = {
    isWorking: true,
    runningRunId: RUN_ID,
    awaitingUser: "input",
    listRef,
    latestRun: null,
    turnDiffSummaries: [],
    runs: [],
    routeThreadKey: `environment-local:thread-${Math.random().toString(36).slice(2)}`,
    onOpenThread: () => {},
    onForkFromRun: async () => {},
    supportsConversationRollback: false,
    onRevertToTurnCount: () => {},
    isRevertingCheckpoint: false,
    onImageExpand: () => {},
    activeThreadEnvironmentId: EnvironmentId.make("environment-local"),
    markdownCwd: undefined,
    resolvedTheme: "light",
    timestampFormat: "locale",
    workspaceRoot: undefined,
    anchorMessageId: null,
    onAnchorReady: () => {},
    onAnchorSizeChanged: () => {},
    emptyPlaceholderInset: 0,
    liveFollowEnabled: true,
    onIsAtEndChange: () => {},
  } satisfies Omit<TimelineProps, "timelineEntries" | "contentInsetEndAdjustment">;
  const timeline = (entries: Entry[], inset: number) => (
    <div style={{ height: 748, width: 900, display: "flex", flexDirection: "column" }}>
      <MessagesTimeline {...props} timelineEntries={entries} contentInsetEndAdjustment={inset} />
    </div>
  );
  await using screen = await render(timeline(ENTRIES, 500));
  const viewport = listRef.current!.getScrollableNode()!;
  const distance = () => viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop;
  await vi.waitFor(() => {
    expect(screen.container.textContent).toContain("Still working.");
    expect(viewport.scrollTop).toBeGreaterThan(0);
    expect(distance()).toBeLessThanOrEqual(1);
    expect(listRef.current?.getState().isFollowingEnd).toBe(true);
  });
  // Flush the React commit for settlingListIdentity -> null (queued on the same frame that
  // finished initial scroll) so maintainScrollAtEnd is smooth before the next reply lands.
  await act(() => {});

  // What each frame showed: scroll events come early in a frame, before Legend's pins in its
  // resize observer, so a task queued from one reads the frame after its layout and paint.
  const shown: number[] = [];
  viewport.addEventListener("scroll", () => {
    const channel = new MessageChannel();
    channel.port1.onmessage = () => {
      if (viewport.textContent?.includes("Previous result.")) shown.push(distance());
    };
    channel.port2.postMessage(null);
  });

  // Catch Legend List's non-zero smooth follow right when it calls scrollTo, instead of waiting
  // for a mid-animation scroll event that a busy runner can miss on a ~35 px smooth scroll.
  let markSmoothFollowStarted!: () => void;
  const smoothFollowStarted = new Promise<void>((resolve) => {
    markSmoothFollowStarted = resolve;
  });
  const nativeScrollTo = viewport.scrollTo.bind(viewport);
  using _scrollTo = vi.spyOn(viewport, "scrollTo").mockImplementation((...args) => {
    const options = args[0] as ScrollToOptions | number | undefined;
    if (
      typeof options === "object" &&
      options !== null &&
      options.behavior === "smooth" &&
      typeof options.top === "number" &&
      options.top > viewport.scrollTop + 1
    ) {
      markSmoothFollowStarted();
    }
    return Reflect.apply(nativeScrollTo, viewport, args);
  });

  const withReply = [...ENTRIES, message("more", "assistant", "More.", RUN_ID)];
  await screen.rerender(timeline(withReply, 500));
  // The case needs the smooth follow to the new reply still running when the question shrinks.
  await smoothFollowStarted;
  await screen.rerender(timeline(withReply, 275));
  await vi.waitFor(() => {
    expect(shown.length).toBeGreaterThan(0);
    expect(distance()).toBeLessThanOrEqual(1);
  });
  expect(Math.max(...shown)).toBeLessThanOrEqual(1);
});
