import { scopedThreadKey } from "@t3tools/client-runtime/environment";
import type {
  ResolvedThreadRoles,
  ThreadRoleCandidate,
} from "@t3tools/client-runtime/state/thread-roles";
import {
  EnvironmentId,
  MessageId,
  ProjectId,
  RunId,
  ThreadId,
  TurnItemId,
} from "@t3tools/contracts/baseSchemas";
import { type ScopedThreadRef } from "@t3tools/contracts/environment";
import * as Atom from "effect/reactivity/Atom";
import * as AtomRegistry from "effect/reactivity/AtomRegistry";
import { describe, expect, it } from "vite-plus/test";

import type {
  GroupedThreadFeedRow,
  ThreadFeedRow,
} from "../../features/threads/pending-thread-feed";
import {
  ASSISTANT_CHAT_VIEW_KEY,
  bubbleContentWidth,
  cardBesideFace,
  isModuleNotFound,
  loadOrFallback,
  OFF_LOOK,
  ON_LOOK,
  readAssistantChatView,
  rowProps,
  sentAsReply,
  writeAssistantChatView,
} from "./assistantLook.logic";
import { createAssistantLookStore } from "./assistantLookStore";
import { createIsAssistantThreadAtom } from "./assistantThread";

const ON = ON_LOOK;
const threadId = ThreadId.make("thread-assistant");

// Upstream's feed grouping; the fork's rules read only `terminalAssistant` of it.
const grouped = (row: ThreadFeedRow, terminalAssistant = false): GroupedThreadFeedRow => ({
  ...row,
  terminalAssistant,
  failedRun: false,
  userMessageGrouping: {
    groupedWithPrevious: false,
    groupedWithNext: false,
    continuesSteer: false,
  },
});

const sentRow = grouped({
  type: "sent-message",
  id: "sent-message:local:thread-assistant:item-1",
  createdAt: "2026-11-29T10:00:00.000Z",
  runId: RunId.make("run-1"),
  itemId: TurnItemId.make("item-1"),
  text: "Your build is green.",
});

const replyRow = grouped(
  {
    type: "message",
    id: "message-1",
    createdAt: "2026-11-29T10:00:00.000Z",
    message: {
      id: MessageId.make("message-1"),
      role: "assistant",
      text: "Done.",
      attachments: [],
      runId: RunId.make("run-1"),
      streaming: false,
      visibility: "local",
      sourceThreadId: threadId,
      createdAt: "2026-11-29T10:00:00.000Z",
      updatedAt: "2026-11-29T10:00:00.000Z",
    },
  },
  true,
);

const rowPropsFor = (look = ON) => ({
  forkAssistantLook: look,
  threadId,
  onCiteAssistantText: () => {},
  markdownContentWidth: 360,
});

// Is the switch off (or the thread not the assistant) exactly upstream's feed?
describe("the off look", () => {
  it("adds no style and no face, and leaves the markdown width upstream's", () => {
    expect(OFF_LOOK.on).toBe(false);
    expect(OFF_LOOK.bubble).toBeUndefined();
    const spread = rowProps(OFF_LOOK, 360);
    expect(spread).toEqual({ forkAssistantLook: OFF_LOOK });
    expect(Object.keys(spread)).toEqual(["forkAssistantLook"]);
  });

  it("leaves a send_to_user row to upstream's own row", () => {
    expect(sentAsReply({ item: sentRow, index: 3 }, rowPropsFor(OFF_LOOK))).toBeUndefined();
  });
});

describe("the on look", () => {
  it("narrows the markdown width to the bubble's inside", () => {
    expect(rowProps(ON, 360)).toEqual({ forkAssistantLook: ON, markdownContentWidth: 260 });
    expect(bubbleContentWidth(100)).toBe(32);
    expect(bubbleContentWidth(10)).toBe(0);
  });

  it("puts the bubble on the left, beside the face, at most 80% wide", () => {
    expect(ON.on).toBe(true);
    expect(ON.bubble).toMatchObject({
      alignSelf: "flex-start",
      marginLeft: 40,
      maxWidth: "80%",
      paddingHorizontal: 14,
      paddingVertical: 10,
    });
    // Colors come from theme classes, so the style sets none and follows every theme.
    expect(ON.bubble).not.toHaveProperty("backgroundColor");
  });

  it("leaves every other row alone, the assistant's own replies included", () => {
    expect(sentAsReply({ item: replyRow, index: 1 }, rowPropsFor())).toBeUndefined();
  });
});

// Which rows are cards the assistant shows, drawn in its column beside the face (as on the web)?
describe("the cards the assistant shows", () => {
  const createdAt = "2026-11-29T10:00:00.000Z";
  // The rule reads only a row's type, and a request's status and where it is answered.
  const row = (fields: Record<string, unknown>) =>
    grouped({
      id: `row-${String(fields.type)}`,
      createdAt,
      runId: null,
      ...fields,
    } as ThreadFeedRow);
  const STATUS = {
    secret_request: "secretStatus",
    link_request: "linkStatus",
    feedback_request: "feedbackStatus",
  } as const;
  const request = (
    type: keyof typeof STATUS,
    status: string,
    visibility: "local" | "inherited" = "local",
  ) => {
    const item = { type, [STATUS[type]]: status };
    return row({ type: "activity-group", activities: [{ projectedItem: { item, visibility } }] });
  };
  const cardProps = (look = ON) => ({ ...rowPropsFor(look), contentWidth: 400 });

  it.each([
    ["a visual", true, row({ type: "html-render" })],
    ["an MCP app", true, row({ type: "mcp-app" })],
    ["an open secret card", true, request("secret_request", "pending")],
    ["an open link card", true, request("link_request", "pending")],
    ["an open feedback card", true, request("feedback_request", "pending")],
    ["a settled secret card", false, request("secret_request", "declined")],
    ["a settled link card", false, request("link_request", "declined")],
    [
      "a card answered in another thread",
      false,
      request("feedback_request", "pending", "inherited"),
    ],
    ["an assistant reply", false, replyRow],
  ] as const)("%s: beside the face is %s", (_name, beside, item) => {
    const drawn = cardBesideFace({ item, index: 2 }, cardProps());
    expect(drawn !== undefined).toBe(beside);
    expect(cardBesideFace({ item, index: 2 }, cardProps(OFF_LOOK))).toBeUndefined();
  });

  it("is drawn by upstream's own row with the off look, at the column's width", () => {
    const visual = { item: row({ type: "html-render" }), index: 2 };
    const [info, props] = cardBesideFace(visual, cardProps())!;
    expect(info).toBe(visual);
    expect(props.forkAssistantLook).toBe(OFF_LOOK);
    expect(props.contentWidth).toBe(400 - 30 - 10);
    expect(props.markdownContentWidth).toBe(360);
  });
});

// Does a send_to_user row become an assistant bubble that stays as plain as upstream's row?
describe("a send_to_user row while the look is on", () => {
  const converted = sentAsReply({ item: sentRow, index: 3 }, rowPropsFor());

  it("is drawn through the assistant reply row with its text", () => {
    expect(converted).toBeDefined();
    const [info] = converted!;
    expect(info.index).toBe(3);
    expect(info.item.type).toBe("message");
    if (info.item.type !== "message") throw new Error("not a message row");
    expect(info.item.id).toBe(sentRow.id);
    expect(info.item.message).toMatchObject({
      role: "assistant",
      text: "Your build is green.",
      attachments: [],
      streaming: false,
      sourceThreadId: threadId,
    });
    expect(info.item.message.projectedItem).toBeUndefined();
  });

  it("has no cite action, copy button or time stamp, as upstream's row", () => {
    const [info, props] = converted!;
    expect(props).not.toHaveProperty("onCiteAssistantText");
    // The reply row shows its copy, share and time line only for a run's finished reply.
    expect(info.item.terminalAssistant).toBe(false);
    expect(props.forkAssistantLook).toBe(ON);
    expect(props.markdownContentWidth).toBe(360);
  });
});

// A phone that never set the switch, or whose stored value is bad, gets the default (on).
describe("the stored switch", () => {
  const memoryBackend = (initial: Record<string, string> = {}) => {
    const values = new Map(Object.entries(initial));
    return {
      values,
      getItemSync: (key: string) => values.get(key) ?? null,
      setItemSync: (key: string, value: string) => void values.set(key, value),
    };
  };

  it("reads missing, empty or unknown values as on and only false as off", () => {
    expect(readAssistantChatView(null)).toBe(true);
    expect(readAssistantChatView(undefined)).toBe(true);
    expect(readAssistantChatView("")).toBe(true);
    expect(readAssistantChatView("no")).toBe(true);
    expect(readAssistantChatView("true")).toBe(true);
    expect(readAssistantChatView("false")).toBe(false);
    expect(writeAssistantChatView(false)).toBe("false");
    expect(writeAssistantChatView(true)).toBe("true");
  });

  it("is on for a phone that never set it and keeps a saved off", () => {
    const backend = memoryBackend();
    const store = createAssistantLookStore(ASSISTANT_CHAT_VIEW_KEY, () => backend);
    expect(store.get()).toBe(true);
    store.set(false);
    expect(backend.values.get(ASSISTANT_CHAT_VIEW_KEY)).toBe("false");
    const again = createAssistantLookStore(ASSISTANT_CHAT_VIEW_KEY, () => backend);
    expect(again.get()).toBe(false);
  });

  it("reads a bad stored value or a store that cannot be read as on", () => {
    const bad = memoryBackend({ [ASSISTANT_CHAT_VIEW_KEY]: "{garbage" });
    expect(createAssistantLookStore(ASSISTANT_CHAT_VIEW_KEY, () => bad).get()).toBe(true);
    const broken = {
      getItemSync: () => {
        throw new Error("database closed");
      },
      setItemSync: () => {},
    };
    expect(createAssistantLookStore(ASSISTANT_CHAT_VIEW_KEY, () => broken).get()).toBe(true);
  });

  it("keeps what is stored when a save fails, and tells listeners", () => {
    const backend = memoryBackend({ [ASSISTANT_CHAT_VIEW_KEY]: "false" });
    const failing = {
      getItemSync: backend.getItemSync,
      setItemSync: () => {
        throw new Error("disk full");
      },
    };
    const store = createAssistantLookStore(ASSISTANT_CHAT_VIEW_KEY, () => failing);
    let told = 0;
    store.subscribe(() => void told++);
    store.set(true);
    expect(store.get()).toBe(false);
    expect(told).toBe(1);
  });
});

// Only the thread holding the assistant role now changes.
describe("which thread is the assistant", () => {
  const environmentId = EnvironmentId.make("local");
  const projectId = ProjectId.make("project-scratch");
  const other = ThreadId.make("thread-other");
  const shell = (
    id: ThreadId,
    changes: Partial<ThreadRoleCandidate> = {},
  ): ThreadRoleCandidate => ({
    id,
    projectId,
    lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: id },
    archivedAt: null,
    deletedAt: null,
    ...changes,
  });

  const setup = () => {
    const shells = Atom.make(
      new Map<ThreadId, ThreadRoleCandidate>([
        [threadId, shell(threadId)],
        [other, shell(other)],
      ]),
    );
    const roles = Atom.make<ReadonlyMap<EnvironmentId, ResolvedThreadRoles>>(
      new Map([[environmentId, { assistant: threadId, orchestrators: new Map() }]]),
    );
    const isAssistant = createIsAssistantThreadAtom({
      threadShellAtom: (ref: ScopedThreadRef) =>
        Atom.make((get) => get(shells).get(ref.threadId) ?? null),
      rolesAtom: roles,
    });
    const registry = AtomRegistry.make();
    const read = (id: ThreadId) =>
      registry.get(isAssistant(scopedThreadKey({ environmentId, threadId: id })));
    return { registry, shells, roles, read, isAssistant };
  };

  it("is only the thread the role names", () => {
    const { read } = setup();
    expect(read(threadId)).toBe(true);
    expect(read(other)).toBe(false);
  });

  it("follows the role when it moves to another thread", () => {
    const { registry, roles, read } = setup();
    registry.set(roles, new Map([[environmentId, { assistant: other, orchestrators: new Map() }]]));
    expect(read(threadId)).toBe(false);
    expect(read(other)).toBe(true);
  });

  it("is no thread while no server names a role", () => {
    const { registry, roles, read } = setup();
    registry.set(roles, new Map());
    expect(read(threadId)).toBe(false);
  });

  it("is not an archived or child thread, nor one with no shell yet", () => {
    const { registry, shells, read, isAssistant } = setup();
    registry.set(shells, new Map([[threadId, shell(threadId, { archivedAt: "2026-11-29" })]]));
    expect(read(threadId)).toBe(false);
    registry.set(
      shells,
      new Map([
        [
          threadId,
          shell(threadId, {
            lineage: {
              parentThreadId: other,
              relationshipToParent: "subagent",
              rootThreadId: other,
            },
          }),
        ],
      ]),
    );
    expect(read(threadId)).toBe(false);
    registry.set(shells, new Map());
    expect(read(threadId)).toBe(false);
    expect(registry.get(isAssistant("not a key"))).toBe(false);
  });
});

describe("loading the look's wiring", () => {
  const notFound = Object.assign(new Error("Cannot find module './assistantLookDeviceStore'"), {
    code: "MODULE_NOT_FOUND",
  });

  it("uses what loads, and reports nothing", () => {
    const reported: unknown[] = [];
    expect(
      loadOrFallback(
        () => "wired",
        "upstream",
        (cause) => reported.push(cause),
      ),
    ).toBe("wired");
    expect(reported).toEqual([]);
  });

  it("falls back quietly when a module is not found", () => {
    const reported: unknown[] = [];
    const got = loadOrFallback<string>(
      () => {
        throw notFound;
      },
      "upstream",
      (cause) => reported.push(cause),
    );
    expect(got).toBe("upstream");
    expect(reported).toEqual([]);
  });

  it("reports any other failure, then falls back", () => {
    const initFailure = new TypeError("Cannot read properties of undefined (reading 'make')");
    const reported: unknown[] = [];
    const got = loadOrFallback<string>(
      () => {
        throw initFailure;
      },
      "upstream",
      (cause) => reported.push(cause),
    );
    expect(got).toBe("upstream");
    expect(reported).toEqual([initFailure]);
  });

  it("counts only the MODULE_NOT_FOUND code as not found", () => {
    expect(isModuleNotFound(notFound)).toBe(true);
    expect(isModuleNotFound(new Error("Cannot find module './x'"))).toBe(false);
    expect(isModuleNotFound({ code: "ERR_MODULE_NOT_FOUND_ELSEWHERE" })).toBe(false);
    expect(isModuleNotFound("MODULE_NOT_FOUND")).toBe(false);
    expect(isModuleNotFound(null)).toBe(false);
    expect(isModuleNotFound(undefined)).toBe(false);
  });
});
