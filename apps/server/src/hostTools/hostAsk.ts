// Fork only (host tools, docs/fork/host-tools.md §4.2 and §16 r7): the one batched ask, stage 1 core, pure (no tool,
// dialog or store file yet). Plans an ask against the owner's remembered answers, one dialog at a time, with the
// wear-down rules; applies the answer; gives `HostReadPolicy.granted` for one task. Fail closed: a malformed store
// reads as nothing allowed and nothing open; an answer that does not fit the open ask changes nothing.
import type { HostAskArea } from "./hostPolicy.ts";

/** §4.2: a remembered answer holds for the task that asked, the project, or always. */
export type HostAskScope = "task" | "project" | "always";

/** §4.2 default scopes: profile config "this project", other users' data "this task". */
const DEFAULT_SCOPE: Record<HostAskArea, HostAskScope> = {
  "profile-config": "project",
  "other-user": "task",
  // Not in the §4.2 table: a name that hides which area it is in gets the narrowest scope.
  "unclear-name": "task",
  "short-name": "task",
};

const ASK_AREAS = new Set<string>(Object.keys(DEFAULT_SCOPE));
const SCOPES = new Set<string>(["task", "project", "always"]);

/** §4.2: unanswered after 2 minutes, the ask is denied for that call. */
export const HOST_ASK_TIMEOUT_MS = 2 * 60_000;
/** §4.2 and §16 r7: the window for recent denies and for counting asks. */
export const HOST_ASK_WINDOW_MS = 10 * 60_000;
/** §16 r7: a task's fourth dialog in the window is too many. */
const MAX_ASKS_PER_TASK = 3;
/** §16 r7: the seventh dialog across tasks in the window is too many. */
const MAX_ASKS_ACROSS_TASKS = 6;

export interface HostAskItem {
  /** The folder the item opens, as `resolveHostPath` made its `compareKey`; what `HostReadPolicy.granted` holds. */
  readonly root: string;
  /** Why it is on the list: the area `decide` named. */
  readonly area: HostAskArea;
}

/** Who asks: the T3 turn chain (task) and its project. */
export interface HostAsker {
  readonly taskId: string;
  readonly projectId: string;
}

interface HostAskAnswerRecord extends HostAsker {
  readonly root: string;
  readonly allow: boolean;
  /** For an allow, where it holds. A deny always counts for its own task (and, for 10 minutes, for every ask). */
  readonly scope: HostAskScope;
  readonly at: number;
}

export interface HostOpenAsk extends HostAsker {
  /** Made by the caller (a one-time nonce); an answer must name it. */
  readonly id: string;
  readonly at: number;
  /** The items the dialog shows, each with its default scope. */
  readonly items: ReadonlyArray<HostAskItem & { readonly defaultScope: HostAskScope }>;
  /** The agent's own words, shown last and marked unverified. */
  readonly reason: string;
  /** Dialogs this task opened before this one (the dialog shows the count). */
  readonly earlierAsks: number;
}

export interface HostAskStore {
  readonly answers: ReadonlyArray<HostAskAnswerRecord>;
  /** Every dialog opened (task and time), for the too-many counts. */
  readonly asked: ReadonlyArray<{ readonly taskId: string; readonly at: number }>;
  readonly open: HostOpenAsk | null;
}

export const EMPTY_HOST_ASK_STORE: HostAskStore = { answers: [], asked: [], open: null };

export type HostAskPlan =
  /** Every item is already allowed in a scope that covers this task: no dialog. */
  | { readonly kind: "allowed"; readonly store: HostAskStore }
  /** A dialog opened; `store` holds it. Items denied earlier in this task are left out and listed. */
  | {
      readonly kind: "dialog";
      readonly store: HostAskStore;
      readonly ask: HostOpenAsk;
      readonly alreadyAllowed: ReadonlyArray<string>;
      readonly deniedInTask: ReadonlyArray<string>;
    }
  | {
      readonly kind: "refused";
      readonly why: "invalid" | "busy" | "too-many" | "denied" | "recently-denied";
      readonly reason: string;
      readonly store: HostAskStore;
    };

export type HostAskReply =
  /** Allow: the items listed, each with the scope the owner picked. A shown item left out is denied. */
  | {
      readonly askId: string;
      readonly allow: ReadonlyArray<{ readonly root: string; readonly scope: HostAskScope }>;
    }
  | { readonly askId: string; readonly deny: true };

export type HostAskApplied =
  | { readonly ok: true; readonly store: HostAskStore; readonly allowed: ReadonlyArray<string> }
  | {
      readonly ok: false;
      readonly why: "no-such-ask" | "expired" | "invalid";
      readonly reason: string;
      readonly store: HostAskStore;
    };

const isText = (value: unknown): value is string => typeof value === "string" && value.length > 0;
const isTime = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value) && value >= 0;
const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function isAnswerRecord(value: unknown): value is HostAskAnswerRecord {
  return (
    isRecord(value) &&
    isText(value.root) &&
    typeof value.allow === "boolean" &&
    typeof value.scope === "string" &&
    SCOPES.has(value.scope) &&
    isText(value.taskId) &&
    isText(value.projectId) &&
    isTime(value.at)
  );
}

function isOpenAsk(value: unknown): value is HostOpenAsk {
  return (
    isRecord(value) &&
    isText(value.id) &&
    isText(value.taskId) &&
    isText(value.projectId) &&
    isTime(value.at) &&
    typeof value.reason === "string" &&
    isTime(value.earlierAsks) &&
    Array.isArray(value.items) &&
    value.items.length > 0 &&
    value.items.every(
      (item: unknown) =>
        isRecord(item) &&
        isText(item.root) &&
        typeof item.area === "string" &&
        ASK_AREAS.has(item.area) &&
        typeof item.defaultScope === "string" &&
        SCOPES.has(item.defaultScope),
    )
  );
}

/**
 * Reads a stored ask store. Anything malformed (an old or partly written file, a wrong type anywhere) reads as the
 * empty store: nothing allowed, nothing open. Fail closed: an answer the store cannot vouch for opens nothing.
 */
export function readHostAskStore(raw: unknown): HostAskStore {
  if (!isRecord(raw) || !Array.isArray(raw.answers) || !Array.isArray(raw.asked)) {
    return EMPTY_HOST_ASK_STORE;
  }
  if (!raw.answers.every(isAnswerRecord)) return EMPTY_HOST_ASK_STORE;
  const asked = raw.asked;
  if (
    !asked.every((entry: unknown) => isRecord(entry) && isText(entry.taskId) && isTime(entry.at))
  ) {
    return EMPTY_HOST_ASK_STORE;
  }
  if (raw.open !== null && !isOpenAsk(raw.open)) return EMPTY_HOST_ASK_STORE;
  return {
    answers: raw.answers,
    asked: asked as HostAskStore["asked"],
    open: raw.open as HostOpenAsk | null,
  };
}

const covers = (answer: HostAskAnswerRecord, asker: HostAsker): boolean =>
  answer.scope === "always" ||
  (answer.scope === "project" && answer.projectId === asker.projectId) ||
  (answer.scope === "task" && answer.taskId === asker.taskId);

/** The folders open to this task's reads: `HostReadPolicy.granted`. */
export function grantedRoots(store: HostAskStore, asker: HostAsker): ReadonlyArray<string> {
  const roots = new Set<string>();
  for (const answer of store.answers) {
    if (answer.allow && covers(answer, asker)) roots.add(answer.root);
  }
  return [...roots];
}

/** An open ask past its 2 minutes closes as a timeout: denied for that call, not recorded as a Deny. */
function expire(store: HostAskStore, now: number): HostAskStore {
  if (store.open === null || now - store.open.at < HOST_ASK_TIMEOUT_MS) return store;
  return { ...store, open: null };
}

/** Plans one `host_ask {items, reason}` call. `askId` is a fresh nonce the caller made; `now` is ms. */
export function planHostAsk(
  rawStore: HostAskStore,
  request: {
    readonly asker: HostAsker;
    readonly items: ReadonlyArray<HostAskItem>;
    readonly reason: string;
  },
  askId: string,
  now: number,
): HostAskPlan {
  const { asker } = request;
  if (
    !isText(askId) ||
    !isText(asker.taskId) ||
    !isText(asker.projectId) ||
    !isTime(now) ||
    request.items.length === 0 ||
    !request.items.every((item) => isText(item.root) && ASK_AREAS.has(item.area))
  ) {
    return {
      kind: "refused",
      why: "invalid",
      reason: "The ask needs a task, a project and at least one folder with its area.",
      store: rawStore,
    };
  }
  const store = expire(rawStore, now);
  const refuse = (
    why: Extract<HostAskPlan, { kind: "refused" }>["why"],
    reason: string,
  ): HostAskPlan => ({
    kind: "refused",
    why,
    reason,
    store,
  });
  // One item per folder; the first area named wins (an area follows from the folder).
  const items = [...new Map(request.items.map((item) => [item.root, item] as const)).values()];

  const allowed = new Set(grantedRoots(store, asker));
  const alreadyAllowed = items.filter((item) => allowed.has(item.root)).map((item) => item.root);
  const needed = items.filter((item) => !allowed.has(item.root));
  if (needed.length === 0) return { kind: "allowed", store };

  if (store.open !== null) {
    return refuse(
      "busy",
      "Another ask is open; only one is shown at a time. Ask again after it is answered.",
    );
  }

  const denies = store.answers.filter((answer) => !answer.allow);
  const deniedHere = new Set(denies.filter((d) => d.taskId === asker.taskId).map((d) => d.root));
  const deniedInTask = needed.filter((item) => deniedHere.has(item.root)).map((item) => item.root);
  const shown = needed.filter((item) => !deniedHere.has(item.root));
  if (shown.length === 0) {
    return refuse(
      "denied",
      "The owner denied every folder in this ask earlier in this task; it is not shown again.",
    );
  }
  const recentlyDenied = new Set(
    denies.filter((d) => now - d.at < HOST_ASK_WINDOW_MS).map((d) => d.root),
  );
  if (shown.every((item) => recentlyDenied.has(item.root))) {
    return refuse(
      "recently-denied",
      "The owner denied every folder in this ask in the last 10 minutes; it is dropped without a dialog.",
    );
  }

  const askedHere = store.asked.filter((entry) => entry.taskId === asker.taskId);
  const recent = store.asked.filter((entry) => now - entry.at < HOST_ASK_WINDOW_MS);
  const recentHere = recent.filter((entry) => entry.taskId === asker.taskId).length;
  if (recentHere >= MAX_ASKS_PER_TASK || recent.length >= MAX_ASKS_ACROSS_TASKS) {
    return refuse("too-many", "Too many requests: wait before asking the owner again.");
  }

  const ask: HostOpenAsk = {
    id: askId,
    taskId: asker.taskId,
    projectId: asker.projectId,
    at: now,
    items: shown.map((item) => ({ ...item, defaultScope: DEFAULT_SCOPE[item.area] })),
    reason: request.reason,
    earlierAsks: askedHere.length,
  };
  return {
    kind: "dialog",
    store: {
      answers: store.answers,
      asked: [...store.asked, { taskId: asker.taskId, at: now }],
      open: ask,
    },
    ask,
    alreadyAllowed,
    deniedInTask,
  };
}

/** Applies the owner's answer to the open ask. Anything that does not fit it changes nothing. */
export function applyHostAskReply(
  rawStore: HostAskStore,
  reply: HostAskReply,
  now: number,
): HostAskApplied {
  const open = rawStore.open;
  if (open === null || open.id !== reply.askId || !isTime(now)) {
    return { ok: false, why: "no-such-ask", reason: "No open ask has this id.", store: rawStore };
  }
  const store = expire(rawStore, now);
  if (store.open === null) {
    return {
      ok: false,
      why: "expired",
      reason: "The ask was unanswered for 2 minutes and was denied for that call.",
      store,
    };
  }
  const shown = new Set(open.items.map((item) => item.root));
  const picked = new Map<string, HostAskScope>();
  if ("allow" in reply) {
    for (const entry of reply.allow) {
      if (!shown.has(entry.root) || !SCOPES.has(entry.scope) || picked.has(entry.root)) {
        return {
          ok: false,
          why: "invalid",
          reason:
            "The answer names a folder the ask did not show, a folder twice, or an unknown scope.",
          store: rawStore,
        };
      }
      picked.set(entry.root, entry.scope);
    }
  }
  const records = open.items.map((item): HostAskAnswerRecord => ({
    root: item.root,
    allow: picked.has(item.root),
    scope: picked.get(item.root) ?? "task",
    taskId: open.taskId,
    projectId: open.projectId,
    at: now,
  }));
  return {
    ok: true,
    store: { answers: [...store.answers, ...records], asked: store.asked, open: null },
    allowed: [...picked.keys()],
  };
}

/**
 * Ends "this task" grants (§4.2). A task that ended (`{ taskId }`) loses its task grants and its open ask; its denies
 * and its asks stay for the 10-minute rules, then go. On pause and on the kill switch (`"pause"`) every task grant
 * ends; tasks go on, so their denies, counts and an open ask stay. Project and always answers stay either way.
 */
export function endHostAskTasks(
  store: HostAskStore,
  which: { readonly taskId: string } | "pause",
  now: number,
): HostAskStore {
  if (which === "pause") {
    return {
      ...store,
      answers: store.answers.filter((answer) => !(answer.allow && answer.scope === "task")),
    };
  }
  const gone = (entry: { readonly taskId: string; readonly at: number }) =>
    entry.taskId === which.taskId && !(now - entry.at < HOST_ASK_WINDOW_MS);
  return {
    answers: store.answers.filter((answer) =>
      answer.allow ? !(answer.scope === "task" && answer.taskId === which.taskId) : !gone(answer),
    ),
    asked: store.asked.filter((entry) => !gone(entry)),
    open: store.open?.taskId === which.taskId ? null : store.open,
  };
}
