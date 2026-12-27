import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import type { EnvironmentCatalogState } from "@t3tools/client-runtime/state/connections";
import type { ResolvedThreadRoles } from "@t3tools/client-runtime/state/thread-roles";
import { EnvironmentId, ProjectId, RunId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type ScopedThreadRef } from "@t3tools/contracts/environment";
import * as Atom from "effect/reactivity/Atom";
import * as AtomRegistry from "effect/reactivity/AtomRegistry";
import { describe, expect, it } from "vite-plus/test";

import { makeThreadShellFixture } from "../../test-fixtures";
import {
  type AssistantIconBadgeBackend,
  createAssistantIconBadge,
  createAssistantIconCountAtom,
  permissionsAllowBadge,
} from "./assistantIconBadge.logic";

const environmentId = EnvironmentId.make("environment-1");
const otherEnvironmentId = EnvironmentId.make("environment-2");
const projectId = ProjectId.make("project-1");
const completedAt = "2026-06-01T10:00:00.000Z";

function thread(id: string, overrides: Partial<EnvironmentThreadShell> = {}) {
  return makeThreadShellFixture({
    environmentId,
    projectId,
    id: ThreadId.make(id),
    title: id,
    ...overrides,
  });
}

const newReply = {
  latestRun: {
    runId: RunId.make("run-1"),
    status: "completed" as const,
    requestedAt: completedAt,
    startedAt: completedAt,
    completedAt,
    assistantMessageId: null,
  },
  lastVisitedAt: "2026-06-01T09:00:00.000Z",
};

function roles(assistant: string | null): ResolvedThreadRoles {
  return {
    assistant: assistant === null ? null : ThreadId.make(assistant),
    orchestrators: new Map(),
  };
}

/** What has loaded: by default the server list and each listed server's settings and threads. */
interface Loaded {
  readonly catalogReady?: boolean;
  /** Settings per server; a server missing here has settings naming its resolved assistant. */
  readonly settings?: ReadonlyMap<
    EnvironmentId,
    { readonly threadRoles: { readonly assistant: string | null } } | null
  >;
}

function countOf(
  shells: ReadonlyArray<EnvironmentThreadShell>,
  byEnvironment: ReadonlyArray<readonly [EnvironmentId, ResolvedThreadRoles]>,
  loaded: Loaded = {},
) {
  const shellsAtom = Atom.make(shells);
  const environments = new Set([
    ...byEnvironment.map(([environmentId]) => environmentId),
    ...(loaded.settings?.keys() ?? []),
  ]);
  const resolved = new Map(byEnvironment);
  const count = createAssistantIconCountAtom({
    catalogValueAtom: Atom.make({
      isReady: loaded.catalogReady ?? true,
      entries: new Map(
        [...environments].map((environmentId) => [
          environmentId,
          { enabled: true } as unknown as EnvironmentCatalogState["entries"] extends ReadonlyMap<
            EnvironmentId,
            infer Entry
          >
            ? Entry
            : never,
        ]),
      ),
    }),
    settingsValueAtom: (environmentId) =>
      Atom.make(
        loaded.settings?.has(environmentId) === true
          ? (loaded.settings.get(environmentId) ?? null)
          : { threadRoles: { assistant: resolved.get(environmentId)?.assistant ?? null } },
      ),
    environmentThreadIndexAtom: (environmentId) =>
      Atom.make(
        (get) =>
          new Map(
            get(shellsAtom)
              .filter((shell) => shell.environmentId === environmentId)
              .map((shell) => [shell.id, shell] as const),
          ),
      ),
    threadShellAtom: (ref: ScopedThreadRef) =>
      Atom.make(
        (get) =>
          get(shellsAtom).find(
            (shell) => shell.environmentId === ref.environmentId && shell.id === ref.threadId,
          ) ?? null,
      ),
    rolesAtom: Atom.make<ReadonlyMap<EnvironmentId, ResolvedThreadRoles>>(resolved),
  });
  return AtomRegistry.make().get(count);
}

describe("the assistant's icon count", () => {
  it("is not known yet while the server list, a server's settings or its threads load", () => {
    const waiting = thread("a", { hasPendingApprovals: true });
    expect(countOf([], [], { catalogReady: false })).toBeUndefined();
    expect(countOf([], [], { settings: new Map([[environmentId, null]]) })).toBeUndefined();
    const pointerOnly = new Map([[environmentId, { threadRoles: { assistant: "a" } }]]);
    expect(countOf([], [], { settings: pointerOnly })).toBeUndefined();
    expect(countOf([thread("other")], [], { settings: pointerOnly })).toBeNull();
    expect(countOf([waiting], [[environmentId, roles("a")]], { catalogReady: false })).toBe(1);
  });

  it("is 1 when one server's assistant has a badge while another server still loads", () => {
    const waiting = thread("a", { hasPendingApprovals: true });
    const loading = new Map([[otherEnvironmentId, null]]);
    expect(countOf([waiting], [[environmentId, roles("a")]], { settings: loading })).toBe(1);
    expect(
      countOf([thread("a")], [[environmentId, roles("a")]], { settings: loading }),
    ).toBeUndefined();
  });

  it("is null while no server has an assistant role", () => {
    expect(countOf([thread("a")], [])).toBeNull();
    expect(countOf([thread("a")], [[environmentId, roles(null)]])).toBeNull();
  });

  it("is null while the role points at a thread that cannot hold it", () => {
    expect(countOf([thread("other")], [[environmentId, roles("gone")]])).toBeNull();
    const archived = thread("a", { ...newReply, archivedAt: completedAt });
    expect(countOf([archived], [[environmentId, roles("a")]])).toBeNull();
  });

  it("is 0 while the assistant thread is quiet", () => {
    expect(countOf([thread("a")], [[environmentId, roles("a")]])).toBe(0);
  });

  it("is 1 while the assistant waits on you", () => {
    const waiting = thread("a", { hasPendingApprovals: true });
    expect(countOf([waiting], [[environmentId, roles("a")]])).toBe(1);
  });

  it("is 1 while the assistant has a new reply, and 0 once you opened it", () => {
    expect(countOf([thread("a", newReply)], [[environmentId, roles("a")]])).toBe(1);
    const read = thread("a", { ...newReply, lastVisitedAt: "2026-06-01T11:00:00.000Z" });
    expect(countOf([read], [[environmentId, roles("a")]])).toBe(0);
  });

  it("is 1 when any server's assistant has something, never more", () => {
    const quiet = thread("a");
    const busy = makeThreadShellFixture({
      environmentId: otherEnvironmentId,
      projectId,
      id: ThreadId.make("b"),
      title: "b",
      hasPendingUserInput: true,
    });
    const both: ReadonlyArray<readonly [EnvironmentId, ResolvedThreadRoles]> = [
      [environmentId, roles("a")],
      [otherEnvironmentId, roles("b")],
    ];
    expect(countOf([quiet, busy], both)).toBe(1);
    expect(countOf([quiet, { ...busy, hasPendingUserInput: false }], both)).toBe(0);
  });
});

describe("whether notifications may show a badge", () => {
  it("follows iOS's badge permission", () => {
    expect(permissionsAllowBadge("ios", { granted: true, ios: { allowsBadge: true } })).toBe(true);
    expect(permissionsAllowBadge("ios", { granted: true, ios: { allowsBadge: false } })).toBe(
      false,
    );
    expect(permissionsAllowBadge("ios", { granted: true })).toBe(false);
  });

  it("follows Android's notification permission, and is off elsewhere", () => {
    expect(permissionsAllowBadge("android", { granted: true })).toBe(true);
    expect(permissionsAllowBadge("android", { granted: false })).toBe(false);
    expect(permissionsAllowBadge("web", { granted: true })).toBe(false);
  });
});

function fakeBackend(options: { allowed?: boolean; marker?: boolean } = {}) {
  const state = {
    allowed: options.allowed ?? true,
    marker: options.marker ?? false,
    writes: [] as number[],
    warnings: [] as string[],
    failNextWrite: false,
  };
  const backend: AssistantIconBadgeBackend = {
    mayShowBadge: async () => state.allowed,
    setCount: async (count) => {
      if (state.failNextWrite) {
        state.failNextWrite = false;
        throw new Error("no badge");
      }
      state.writes.push(count);
    },
    readSet: () => state.marker,
    writeSet: (set) => {
      state.marker = set;
    },
    warn: (message) => void state.warnings.push(message),
  };
  return { state, backend };
}

describe("the icon badge writer", () => {
  it("sets 1 once while wanted, then clears its own count", async () => {
    const { state, backend } = fakeBackend();
    const badge = createAssistantIconBadge(backend);
    badge.update(1);
    badge.update(1);
    await badge.idle();
    badge.refresh();
    await badge.idle();
    expect(state.writes).toEqual([1]);
    expect(state.marker).toBe(true);
    badge.update(0);
    await badge.idle();
    expect(state.writes).toEqual([1, 0]);
    expect(state.marker).toBe(false);
  });

  it("changes nothing while the count is not known yet, not even a count it set", async () => {
    const { state, backend } = fakeBackend({ marker: true });
    const badge = createAssistantIconBadge(backend);
    badge.update(undefined);
    await badge.idle();
    badge.refresh();
    await badge.idle();
    expect(state.writes).toEqual([]);
    expect(state.marker).toBe(true);
    badge.update(1);
    badge.update(undefined);
    await badge.idle();
    expect(state.writes).toEqual([]);
    badge.update(null);
    await badge.idle();
    expect(state.writes).toEqual([0]);
  });

  it("never writes 0 over a count it did not set", async () => {
    const { state, backend } = fakeBackend();
    const badge = createAssistantIconBadge(backend);
    badge.update(0);
    await badge.idle();
    badge.update(null);
    await badge.idle();
    expect(state.writes).toEqual([]);
  });

  it("clears its own count when it stops acting (switch off, or the role is gone)", async () => {
    const { state, backend } = fakeBackend();
    const badge = createAssistantIconBadge(backend);
    badge.update(1);
    await badge.idle();
    badge.update(null);
    await badge.idle();
    expect(state.writes).toEqual([1, 0]);
    badge.update(null);
    await badge.idle();
    expect(state.writes).toEqual([1, 0]);
  });

  it("sets nothing while badges are not allowed, and sets 1 on a refresh once they are", async () => {
    const { state, backend } = fakeBackend({ allowed: false });
    const badge = createAssistantIconBadge(backend);
    badge.update(1);
    await badge.idle();
    expect(state.writes).toEqual([]);
    state.allowed = true;
    badge.refresh();
    await badge.idle();
    expect(state.writes).toEqual([1]);
  });

  it("clears its own count on a refresh after badges were turned off", async () => {
    const { state, backend } = fakeBackend();
    const badge = createAssistantIconBadge(backend);
    badge.update(1);
    await badge.idle();
    state.allowed = false;
    badge.refresh();
    await badge.idle();
    expect(state.writes).toEqual([1, 0]);
  });

  it("after a reload or restart, clears a count the last run set and does not set it twice", async () => {
    const left = fakeBackend({ marker: true });
    const quiet = createAssistantIconBadge(left.backend);
    quiet.update(null);
    await quiet.idle();
    expect(left.state.writes).toEqual([0]);
    expect(left.state.marker).toBe(false);

    const kept = fakeBackend({ marker: true });
    const busy = createAssistantIconBadge(kept.backend);
    busy.update(1);
    await busy.idle();
    expect(kept.state.writes).toEqual([]);
  });

  it("writes against the latest count only", async () => {
    const { state, backend } = fakeBackend();
    const badge = createAssistantIconBadge(backend);
    badge.update(1);
    badge.update(0);
    await badge.idle();
    expect(state.writes).toEqual([]);
  });

  it("writes nothing once disposed", async () => {
    const { state, backend } = fakeBackend();
    const badge = createAssistantIconBadge(backend);
    badge.dispose();
    badge.update(1);
    badge.refresh();
    await badge.idle();
    expect(state.writes).toEqual([]);
  });

  it("keeps the marker unset when the write fails, so it tries again", async () => {
    const { state, backend } = fakeBackend();
    state.failNextWrite = true;
    const badge = createAssistantIconBadge(backend);
    badge.update(1);
    await badge.idle();
    expect(state.marker).toBe(false);
    expect(state.warnings).toHaveLength(1);
    badge.refresh();
    await badge.idle();
    expect(state.writes).toEqual([1]);
    expect(state.marker).toBe(true);
  });
});
