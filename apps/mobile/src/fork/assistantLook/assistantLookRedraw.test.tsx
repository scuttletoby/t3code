// Fork (assistant look): flipping the switch, or the assistant role moving, redraws the rows the
// feed has already drawn (the look is part of the list's extraData), not only the rows drawn later;
// a visual in the assistant's column is drawn and sized at the column's width.
import type { ThreadFeedEntry } from "@t3tools/client-runtime/work-log/thread-feed";
import { EnvironmentId, MessageId, ThreadId, TurnItemId } from "@t3tools/contracts/baseSchemas";
import { htmlRenderFrameHeight } from "@t3tools/shared/htmlRender";
import { act, createElement, Fragment, useEffect, useMemo, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ThreadFeed } from "../../features/threads/ThreadFeed";
import type { MarkdownImageRenderer } from "../../native/SelectableMarkdownText";
import { OFF_LOOK, ON_LOOK } from "./assistantLook.logic";

type DrawRow = (info: { item: ThreadFeedEntry; index: number }) => ReactNode;

const look = vi.hoisted(() => ({
  on: false,
  listeners: new Set<() => void>(),
  set(on: boolean) {
    look.on = on;
    for (const listener of look.listeners) listener();
  },
}));
vi.mock("./ForkAssistantLook", async (importOriginal) => {
  const { useSyncExternalStore } = await import("react");
  const actual = await importOriginal<typeof import("./ForkAssistantLook")>();
  return {
    ...actual,
    // The switch and the role, as one value the test flips.
    useLook: () =>
      useSyncExternalStore(
        (listener) => {
          look.listeners.add(listener);
          return () => look.listeners.delete(listener);
        },
        () => (look.on ? ON_LOOK : OFF_LOOK),
      ),
  };
});

const audio = vi.hoisted(() => ({
  status: {
    playing: false,
    isLoaded: false,
    error: null,
    didJustFinish: false,
    currentTime: 0,
    duration: 10,
    isBuffering: false,
  },
  player: {
    play: vi.fn(),
    pause: vi.fn((_deactivateSession?: boolean) => {}),
    release: vi.fn(),
    replace: vi.fn(),
    seekTo: vi.fn(async () => {}),
  },
  refresh: vi.fn<() => Promise<string | null>>(),
  setAudioMode: vi.fn(async (_mode: unknown) => {}),
  setActive: vi.fn(async (_active: boolean) => {}),
  setSessionOwner: vi.fn((_owned: boolean) => {}),
  sessionOwned: false,
  enabled: true,
  played: vi.fn(),
  video: {
    playing: false,
    playbackRequested: false,
    status: "readyToPlay",
    play: vi.fn(),
    pause: vi.fn(),
    replaceAsync: vi.fn(async (_source: unknown) => {}),
    addListener: vi.fn(),
  },
  videoListeners: new Set<(event: { isPlaying: boolean }) => void>(),
  videoStatusListeners: new Set<(event: { status: string }) => void>(),
  videoEndListeners: new Set<() => void>(),
  videoRequestListeners: new Set<(event: { isPlaybackRequested: boolean }) => void>(),
  navigate: vi.fn(),
  query: vi.fn(),
}));
vi.mock("expo-audio", () => ({
  AudioModule: { setAudioSessionOwner: audio.setSessionOwner },
  useAudioPlayer: () => audio.player,
  createAudioPlayer: () => audio.player,
  useAudioPlayerStatus: () => audio.status,
  setAudioModeAsync: audio.setAudioMode,
  setIsAudioActiveAsync: audio.setActive,
}));
vi.mock("@react-navigation/native", () => ({
  createNavigationContainerRef: () => ({ isReady: () => false }),
  useIsFocused: () => true,
  useNavigation: () => ({ navigate: audio.navigate }),
  useRoute: () => ({ name: "Thread", params: {} }),
  useFocusEffect: (callback: () => (() => void) | undefined) => useEffect(callback, [callback]),
}));
vi.mock("react-native", () => ({
  Platform: { OS: "android", select: (values: { android?: unknown }) => values.android },
  StyleSheet: { create: (styles: unknown) => styles },
  useWindowDimensions: () => ({ width: 390, height: 844, fontScale: 1 }),
  Text: ({ children }: { children?: ReactNode }) => createElement("span", null, children),
  AppState: { currentState: "active", addEventListener: () => ({ remove() {} }) },
  AccessibilityInfo: {
    isReduceMotionEnabled: async () => true,
    addEventListener: () => ({ remove() {} }),
  },
  View: ({ children, className }: { children?: ReactNode; className?: string }) =>
    createElement("div", { className }, children),
  ScrollView: ({ children }: { children?: ReactNode }) => createElement("div", null, children),
  Pressable: (props: {
    children?: ReactNode;
    onPress: () => void;
    disabled?: boolean;
    accessibilityLabel?: string;
    accessibilityState?: { busy: boolean };
  }) =>
    createElement(
      "button",
      {
        onClick: props.onPress,
        disabled: props.disabled,
        "aria-label": props.accessibilityLabel,
        "aria-busy": props.accessibilityState?.busy,
      },
      props.children,
    ),
}));
vi.mock("../assistantFace/AssistantFace", () => ({
  AssistantFace: () => createElement("i", { "data-face": "" }),
}));
vi.mock("../../components/PierreEntryIcon", () => ({ PierreEntryIcon: () => null }));
vi.mock("../../components/ui/AppText", () => ({
  AppText: ({ children }: { children?: ReactNode }) => createElement("span", null, children),
}));
vi.mock("../../components/ui/AppSymbol", () => ({ SymbolView: () => null }));
// Upstream's feed shows a toast now; the real one pulls in the native gesture handler.
vi.mock("../../components/ui/Toast", () => ({ Toast: () => null }));
vi.mock("../../components/ui/Button", () => ({
  Button: (props: { label: string; onPress(): void; disabled?: boolean }) =>
    createElement("button", { onClick: props.onPress, disabled: props.disabled }, props.label),
}));
vi.mock("expo", () => ({
  requireNativeModule: () => ({ is24HourFormat: () => true }),
  useEvent: (_player: unknown, _event: unknown, initial: unknown) => initial,
  useReleasingSharedObjectWithLifecycle: (
    lifecycle: {
      factory: () => typeof audio.player;
      release: (player: typeof audio.player) => void;
    },
    dependencies: ReadonlyArray<unknown>,
  ) => {
    const player = useMemo(lifecycle.factory, dependencies);
    useEffect(() => () => lifecycle.release(player), [player]);
    return player;
  },
}));
vi.mock("expo-video", () => ({
  useVideoPlayer: () => audio.video,
  VideoView: () => null,
}));
vi.mock("../../components/VideoThumbnailImage", () => ({ VideoThumbnailImage: () => null }));
vi.mock("../../components/ui/AppActivityIndicator", () => ({ AppActivityIndicator: () => null }));
vi.mock("../../components/MediaActionsMenu", () => ({
  MediaActionsMenu: ({ children }: { children?: ReactNode }) => children,
}));
vi.mock("../../state/mediaActions", () => ({
  useMediaActions: () => ({ sharing: false, actions: [] }),
}));
vi.mock("../../lib/videoAudioSession", () => ({
  useMediaAudioSessionHold() {},
  useFullscreenVideoOpen: () => false,
}));
vi.mock("../../state/assets", () => ({
  useRefreshAssetUrl: () => audio.refresh,
  useAssetUrlState: () => ({ _tag: "Success", url: "https://example.com/clip.mp4" }),
  assetEnvironment: {},
}));
vi.mock("../../features/threads/ThreadMarkdownVideo", async (importOriginal) => {
  const { createContext } = await import("react");
  const actual =
    await importOriginal<typeof import("../../features/threads/ThreadMarkdownVideo")>();
  return {
    ...actual,
    ThreadMediaVisibleContext: createContext(true),
    ThreadMarkdownVideo: (props: Parameters<typeof actual.ThreadMarkdownVideo>[0]) =>
      createElement(actual.ThreadMarkdownVideo, { ...props, thumbnailVisible: true }),
  };
});

vi.mock("@t3tools/client-runtime/state/runtime", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@t3tools/client-runtime/state/runtime")>()),
  executeAtomQuery: (...args: unknown[]) => audio.query(...args),
}));
vi.mock("../../state/projects", () => ({
  projectEnvironment: {
    searchEntries: (input: unknown) => input,
    fileMetadata: (input: unknown) => input,
  },
}));
// Upstream's markdown rows read the server config (Windows drive paths); none is loaded here.
vi.mock("../../state/server", async () => {
  const { Atom } = await import("effect/reactivity");
  const noConfig = Atom.make(null);
  return { serverEnvironment: { configValueAtom: () => noConfig } };
});
vi.mock("../../state/session", () => ({
  readEnvironmentScope: () => true,
  usePreparedConnection: () => ({ _tag: "Some", value: { httpBaseUrl: "https://example.com" } }),
}));
vi.mock("../../state/atom-registry", () => ({ appAtomRegistry: {} }));
vi.mock("../../state/threads", () => ({ environmentThreadShells: {}, threadEnvironment: {} }));
vi.mock("../../state/entities", () => ({
  useLiveThreadLinkLabels: (text: string) => text,
  useThreadChipIcons: () => new Map(),
  useEnvironmentPreviewTunnelOff: () => false,
}));
vi.mock("../../state/peerLinks", () => ({ useLinkedEnvironments: () => new Map() }));
// Upstream's subagent group asks where a delegated thread runs, which pulls in the real connection.
vi.mock("../../state/linkedThread", () => ({
  useLinkedThreadReach: () => ({ ownConnection: () => undefined, isLinked: () => false }),
}));
vi.mock("../../features/threads/useOpenThreadLink", () => ({ useOpenThreadLink: () => vi.fn() }));
// Upstream's rows now fork a run and draw thread chip icons through these hooks; their native
// imports (haptics, dialogs, chip images) do not load in this test, and neither is under test.
vi.mock("../../features/threads/useForkFromRun", () => ({
  useForkFromRun: () => ({ fork: vi.fn(), busy: false }),
}));
vi.mock("../../features/threads/useThreadChipIcons", () => ({
  useThreadChipIcons: () => new Map(),
}));
vi.mock("../../state/use-thread-selection", () => ({
  useThreadSelection: () => ({ selectedThread: null }),
}));
vi.mock("../../state/presentation", () => ({
  useEnvironmentPresentation: () => ({ isReady: true, presentation: null }),
}));
vi.mock("../../state/use-atom-query-runner", () => ({ useAtomQueryRunner: () => vi.fn() }));
vi.mock("../../state/use-atom-command", () => ({}));
vi.mock("../../state/v2-item-support", () => ({}));
vi.mock("../../native/SelectableMarkdownText", () => ({
  SelectableMarkdownText: (props: {
    markdown: string;
    onLinkPress(href: string): void;
    renderImage?: MarkdownImageRenderer;
  }) => {
    const embeds = [...props.markdown.matchAll(/!\[([^\]]*)\]\(([^)]+)\)/g)];
    return createElement(
      "div",
      null,
      createElement("button", { onClick: () => props.onLinkPress("target.ts") }, props.markdown),
      embeds.map((match) =>
        createElement(
          Fragment,
          { key: match.index },
          props.renderImage?.({ href: match[2]!, alt: match[1]!, title: null }),
        ),
      ),
    );
  },
}));
// Read aloud loads native speech and crypto modules; a reply shows as its plain markdown here.
vi.mock("../../features/read-aloud/playback", () => ({
  readAloudController: { getSnapshot: () => ({ id: null }), stop() {} },
}));
vi.mock("../../features/read-aloud/ReadAloudButton", () => ({ ReadAloudButton: () => null }));
vi.mock("../../features/read-aloud/ReadAloudMarkdownText", async () => ({
  ReadAloudMarkdownText: (await import("../../native/SelectableMarkdownText"))
    .SelectableMarkdownText,
}));
// As LegendList: a row already drawn is drawn again only when its item or the list's extraData
// changes (React Compiler keeps extraData's object while none of its fields change).
const list = vi.hoisted(() => ({ fixedSize: (_item: ThreadFeedEntry): number | undefined => 0 }));
vi.mock("@legendapp/list/keyboard", async () => {
  const { memo } = await import("react");
  const sameFields = (a: object, b: object) =>
    Object.keys(a).length === Object.keys(b).length &&
    Object.entries(a).every(([key, value]) =>
      Object.is(value, (b as Record<string, unknown>)[key]),
    );
  const Row = memo(
    (props: { item: ThreadFeedEntry; index: number; extraData: object; draw: DrawRow }) =>
      props.draw({ item: props.item, index: props.index }),
    (before, after) => before.item === after.item && sameFields(before.extraData, after.extraData),
  );
  return {
    KeyboardAwareLegendList: (props: {
      data: ThreadFeedEntry[];
      extraData: object;
      renderItem: DrawRow;
      getFixedItemSize: (item: ThreadFeedEntry) => number | undefined;
    }) => {
      list.fixedSize = props.getFixedItemSize;
      return props.data.map((item, index) =>
        createElement(Row, {
          key: item.id,
          item,
          index,
          extraData: props.extraData,
          draw: props.renderItem,
        }),
      );
    },
  };
});
vi.mock("@legendapp/list/react-native", () => ({
  useViewabilityAmount: (callback: (token: { sizeVisible: number }) => void) =>
    useEffect(() => callback({ sizeVisible: 1 }), [callback]),
}));
vi.mock("react-native-reanimated", () => {
  const transition = { delay: () => transition, duration: () => transition };
  return {
    default: { View: ({ children }: { children?: ReactNode }) => children },
    FadeIn: transition,
    FadeInDown: transition,
    FadeInUp: transition,
  };
});
vi.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, bottom: 0 }),
}));
// Upstream's feed reaches the native highlighter and the keyboard directly now.
vi.mock("react-native-nitro-modules", () => ({ NitroModules: { hasHybridObject: () => false } }));
vi.mock("react-native-keyboard-controller", () => ({}));
vi.mock("expo-haptics", () => ({ selectionAsync: async () => {} }));
vi.mock("expo-image", () => ({ Image: () => null }));
vi.mock("expo/fetch", () => ({}));
vi.mock("react-native-svg", () => ({}));
vi.mock("uniwind", () => ({}));
vi.mock("../../components/ui/Dialog", () => ({}));
vi.mock("../../components/ui/Sheet", () => ({
  Sheet: ({ children }: { children?: ReactNode }) => children,
}));
vi.mock("../../components/ui/ListActionRow", () => ({
  ListActionRow: ({ label, onPress }: { label: string; onPress(): void }) =>
    createElement("button", { onClick: onPress }, label),
}));
vi.mock("../../components/ui/NativePresentation", () => ({
  PresentationSource: ({ children }: { children?: ReactNode }) => children,
}));
vi.mock("../../components/ui/Menu", () => ({
  Menu: ({ children }: { children?: ReactNode }) => children,
}));
vi.mock("../../components/ui/FilePreviewModal", () => ({ FilePreviewModal: () => null }));
vi.mock("../../components/ui/VideoPreviewModal", () => ({ VideoPreviewModal: () => null }));
vi.mock("../../components/ComposerContextSheet", () => ({}));
vi.mock("../../features/threads/HandoffRequestCard", () => ({ HandoffRequestCard: () => null }));
vi.mock("../../native/useOpenPullRequest", () => ({ useOpenPullRequest: () => vi.fn() }));
vi.mock("../../native/useMarkdownImageSource", () => ({ useMarkdownImageSource: () => vi.fn() }));
vi.mock("../../native/useEnrichedLinkVariants", () => ({
  enrichedThreadLinkCustomization: () => undefined,
  enrichedContextLinkCustomization: () => undefined,
  withChipIcon: (value: unknown) => value,
}));
vi.mock("../../native/NativeScrollViewMarker", () => ({
  NativeScrollViewMarker: ({ children }: { children?: ReactNode }) => children,
}));
vi.mock("../../native/NativeWorkspaceColumns", () => ({
  useNativeWorkspaceColumnsSupported: () => false,
}));
vi.mock("../../native/native-layout-metrics", () => ({
  useDeviceType: () => "phone",
  useNativeColumnLayoutMetrics: () => null,
}));
vi.mock("../../features/layout/workspace-content-width", () => ({
  useWorkspaceSettledContentWidth: () => null,
}));
vi.mock("../../features/settings/appearance/AppearancePreferencesProvider", () => ({
  useAppearancePreferences: () => ({
    appearance: { baseFontSize: 14 },
    themeAppearance: "dark",
    fontFamilies: { regular: "System", medium: "System", bold: "System" },
    monoFontFamily: "ui-monospace",
  }),
}));
vi.mock("../../lib/useUniwindTheme", () => ({
  useUniwindTheme: () => new Proxy({}, { get: () => "#000000" }),
}));
vi.mock("../../lib/composerContextClipboard", () => ({}));
vi.mock("../../lib/copyTextWithHaptic", () => ({}));
vi.mock("../../lib/openExternalUrl", () => ({}));
vi.mock("../../lib/attachmentDownload", () => ({}));
vi.mock("../../lib/uuid", () => ({}));
vi.mock("../../features/threads/thread-context-divider", () => ({}));
vi.mock("../../features/threads/thread-handoff-row", () => ({
  ThreadModelSwitchDivider: () => null,
}));
vi.mock("../../features/threads/ThreadGuestShareBar", () => ({ useThreadGuestShare: () => null }));
vi.mock("../../features/threads/SecretRequestCard", () => ({}));
vi.mock("../../features/threads/LinkRequestCard", () => ({ LinkRequestCard: () => null }));
vi.mock("../../features/threads/worktree-setup-card", () => ({}));
vi.mock("../../features/threads/CopyTextButton", () => ({ CopyTextButton: () => null }));
vi.mock("../../features/threads/thread-work-log", () => ({ THREAD_DISCLOSURE_TRANSITION_MS: 100 }));
vi.mock("../../features/threads/CollapsibleUserMessageBody", () => ({
  CollapsibleUserMessageBody: (props: { children: ReactNode }) => props.children,
}));
vi.mock("../../features/threads/HtmlRenderWebView", () => ({
  htmlRenderRowHeight: (frameHeight: number) => frameHeight + 40,
  ThreadHtmlRender: (props: { frameWidth: number }) =>
    createElement("span", { "data-frame-width": props.frameWidth }),
}));
vi.mock("../../features/threads/McpAppWebView", () => ({}));
vi.mock("../../features/layout/AdaptiveWorkspaceLayout", () => ({
  useWorkspacePaneState: () => ({ fileInspector: { supported: false } }),
}));
vi.mock("../../features/threads/thread-workflow-opening", () => ({
  useWorkflowOpening: () => null,
}));
vi.mock("../../features/threads/useFileChipShare", () => ({ useFileChipShare: () => vi.fn() }));
vi.mock("../../features/threads/ZoomableImagePressable", async () => {
  const { Pressable } = await import("react-native");
  return { ZoomableImagePressable: Pressable };
});
// The values a release build keeps from render to render (React Compiler, gt's own hook), held
// still here so the list's extraData changes only when one of its inputs does.
const stable = vi.hoisted(() => ({
  reviewCommentColors: {},
  // A message with its values, or anything else gt is called with (a tag), read as text.
  gt: (text: unknown, options?: Record<string, unknown>) =>
    typeof text === "string"
      ? text.replace(/\{(\w+)\}/g, (_match, key: string) => String(options?.[key] ?? ""))
      : String(text),
}));
vi.mock("../../features/review/ReviewCommentCard", () => ({
  useReviewCommentColors: () => stable.reviewCommentColors,
}));
vi.mock("gt-react-native", async (importOriginal) => ({
  ...(await importOriginal<typeof import("gt-react-native")>()),
  useGT: () => stable.gt,
}));
vi.mock("../../features/prompt-links/prompt-link-actions", () => ({}));
vi.mock("@react-navigation/elements", async () => {
  const { createContext } = await import("react");
  return { HeaderHeightContext: createContext(0) };
});

const environmentId = EnvironmentId.make("environment-1");
const threadId = ThreadId.make("thread-assistant");
const timestamp = "2026-11-29T10:00:00.000Z";
const feed: ThreadFeedEntry[] = [
  {
    type: "message",
    id: "message-1",
    createdAt: timestamp,
    message: {
      id: MessageId.make("message-1"),
      role: "assistant",
      text: "Done.",
      attachments: [],
      createdAt: timestamp,
      updatedAt: timestamp,
      runId: null,
      streaming: false,
      visibility: "local",
      sourceThreadId: threadId,
    },
  },
];

describe("assistant look on rows already drawn", () => {
  let root: ReturnType<typeof createRoot> | undefined;
  afterEach(async () => {
    await act(async () => root?.unmount());
    root = undefined;
    look.listeners.clear();
  });

  async function drawFeed(
    on: boolean,
    rows: ThreadFeedEntry[] = feed,
    listRef: { current: unknown } = { current: null },
  ) {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    look.on = on;
    const container = document.createElement("div");
    root = createRoot(container);
    await act(async () =>
      root!.render(
        createElement(ThreadFeed, {
          environmentId,
          threadId,
          detailRef: null,
          threadTitle: "assistant",
          workspaceRoot: "/repo",
          feed: rows,
          queuedMessages: [],
          dispatchingMessageId: null,
          onEditPendingMessage: null,
          contentPresentation: { kind: "ready" },
          latestRun: null,
          activeWorkStartedAt: null,
          listRef: listRef as Parameters<typeof ThreadFeed>[0]["listRef"],
          freeze: { value: false } as Parameters<typeof ThreadFeed>[0]["freeze"],
          contentInsetEndAdjustment: { value: 0 } as Parameters<
            typeof ThreadFeed
          >[0]["contentInsetEndAdjustment"],
          anchorMessageId: null,
          keyboardOffset: 0,
        }),
      ),
    );
    return {
      // The face's backdrop is the bubble's only element with this class.
      bubbles: () => container.querySelectorAll(".bg-user-bubble").length,
      faces: () => container.querySelectorAll("[data-face]").length,
      frameWidth: () =>
        Number(container.querySelector("[data-frame-width]")?.getAttribute("data-frame-width")),
    };
  }

  it("draws the drawn reply as a bubble once the look turns on", async () => {
    const { bubbles } = await drawFeed(false);
    expect(bubbles()).toBe(0);
    await act(async () => look.set(true));
    expect(bubbles()).toBe(1);
  });

  it("draws the drawn bubble as upstream's row once the look turns off", async () => {
    const { bubbles } = await drawFeed(true);
    expect(bubbles()).toBe(1);
    await act(async () => look.set(false));
    expect(bubbles()).toBe(0);
  });

  const visual: ThreadFeedEntry = {
    type: "html-render",
    itemId: TurnItemId.make("visual-1"),
    id: "visual-1",
    createdAt: timestamp,
    runId: null,
    render: {
      attachmentId: "visual",
      title: "Weekly chart",
      height: 600,
      heights: [
        [200, 900],
        [260, 700],
        [320, 500],
        [380, 300],
      ],
    },
  };

  it("draws a visual beside the face, framed and sized at the column's width", async () => {
    const { faces, frameWidth } = await drawFeed(false, [...feed, visual]);
    const upstreamWidth = frameWidth();
    const height = (width: number) => htmlRenderFrameHeight(visual.render, width) + 40;
    expect(faces()).toBe(0);
    expect(list.fixedSize(visual)).toBe(height(upstreamWidth));

    await act(async () => look.set(true));
    // The reply's face and the visual's face; the visual is the face and its gap narrower.
    expect(faces()).toBe(2);
    expect(frameWidth()).toBe(upstreamWidth - 40);
    expect(list.fixedSize(visual)).toBe(height(upstreamWidth - 40));
    expect(height(upstreamWidth - 40)).not.toBe(height(upstreamWidth));
  });

  it.each([
    ["holds a visual", [...feed, visual], 1],
    ["holds no visual", feed, 0],
  ] as const)("clears the list's sizes on a flip only when the feed %s", async (_n, rows, n) => {
    const clearCaches = vi.fn();
    // A list that has not laid out yet (no state), as upstream's own effects find it at first.
    await drawFeed(false, [...rows], { current: { clearCaches, getState: () => undefined } });
    expect(clearCaches).not.toHaveBeenCalled();
    await act(async () => look.set(true));
    expect(clearCaches).toHaveBeenCalledTimes(n);
    if (n > 0) expect(clearCaches).toHaveBeenCalledWith({ mode: "sizes" });
  });
});
