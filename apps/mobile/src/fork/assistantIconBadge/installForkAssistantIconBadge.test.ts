import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import type { ResolvedThreadRoles } from "@t3tools/client-runtime/state/thread-roles";
import { EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type ScopedThreadRef } from "@t3tools/contracts/environment";
import * as AtomRegistry from "effect/reactivity/AtomRegistry";
import { beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { makeThreadShellFixture } from "../../test-fixtures";

const mocks = await vi.hoisted(async () => {
  const { Atom } = await import("effect/reactivity");
  return {
    shells: Atom.make<ReadonlyArray<EnvironmentThreadShell>>([]),
    roles: Atom.make<ReadonlyMap<EnvironmentId, ResolvedThreadRoles>>(new Map()),
    catalog: Atom.make<{
      readonly isReady: boolean;
      readonly entries: ReadonlyMap<EnvironmentId, { readonly enabled: boolean }>;
    }>({ isReady: false, entries: new Map() }),
    settings: Atom.make<{ readonly threadRoles?: { readonly assistant: string | null } } | null>(
      null,
    ),
    kv: new Map<string, string>(),
    writes: [] as number[],
    appState: [] as Array<(state: string) => void>,
  };
});

vi.mock("expo-notifications", () => ({
  getPermissionsAsync: () => Promise.resolve({ granted: true, ios: { allowsBadge: true } }),
  setBadgeCountAsync: (count: number) => {
    mocks.writes.push(count);
    return Promise.resolve(true);
  },
}));

vi.mock("expo-sqlite/kv-store", () => ({
  default: {
    getItemSync: (key: string) => mocks.kv.get(key) ?? null,
    setItemSync: (key: string, value: string) => void mocks.kv.set(key, value),
  },
}));

vi.mock("react-native", () => ({
  Platform: { OS: "ios" },
  AppState: {
    addEventListener: (_event: string, listener: (state: string) => void) => {
      mocks.appState.push(listener);
      return {
        remove: () => mocks.appState.splice(mocks.appState.indexOf(listener), 1),
      };
    },
  },
}));

vi.mock("../../state/threads", async () => {
  const { Atom } = await import("effect/reactivity");
  return {
    environmentThreadShells: {
      environmentThreadIndexAtom: (environmentId: EnvironmentId) =>
        Atom.make(
          (get) =>
            new Map(
              get(mocks.shells)
                .filter((shell) => shell.environmentId === environmentId)
                .map((shell) => [shell.id, shell] as const),
            ),
        ),
      threadShellAtom: (ref: ScopedThreadRef) =>
        Atom.make(
          (get) =>
            get(mocks.shells).find(
              (shell) => shell.environmentId === ref.environmentId && shell.id === ref.threadId,
            ) ?? null,
        ),
    },
  };
});

vi.mock("../calmSidebar/threadRolesAtom", () => ({ forkThreadRolesAtom: mocks.roles }));

vi.mock("../../connection/catalog", () => ({
  environmentCatalog: { catalogValueAtom: mocks.catalog },
}));

vi.mock("../../state/server", () => ({
  serverEnvironment: { settingsValueAtom: () => mocks.settings },
}));

const { assistantLookDeviceStore } = await import("../assistantLook/assistantLookDeviceStore");
const { ASSISTANT_CHAT_VIEW_KEY } = await import("../assistantLook/assistantLook.logic");
const { ASSISTANT_ICON_BADGE_SET_KEY } = await import("./assistantIconBadge.logic");
const { startForkAssistantIconBadge } = await import("./installForkAssistantIconBadge");

const environmentId = EnvironmentId.make("environment-1");
const assistantId = ThreadId.make("assistant");
const assistant = makeThreadShellFixture({
  environmentId,
  projectId: ProjectId.make("project-1"),
  id: assistantId,
  title: "assistant",
});
const withRole = new Map([[environmentId, { assistant: assistantId, orchestrators: new Map() }]]);
const loadedCatalog = { isReady: true, entries: new Map([[environmentId, { enabled: true }]]) };

/** A registry whose server list and settings have loaded, as after the first connect. */
function loadedRegistry(shells: ReadonlyArray<EnvironmentThreadShell>, roles = withRole) {
  const registry = AtomRegistry.make();
  registry.set(mocks.catalog, loadedCatalog);
  registry.set(mocks.settings, {
    threadRoles: { assistant: roles.size === 0 ? null : assistantId },
  });
  registry.set(mocks.shells, shells);
  registry.set(mocks.roles, roles);
  return registry;
}

describe("the assistant icon badge service", () => {
  beforeEach(() => {
    mocks.kv.clear();
    mocks.writes.length = 0;
    assistantLookDeviceStore.set(true);
  });

  it("sets nothing while no thread holds the assistant role", async () => {
    const registry = loadedRegistry([{ ...assistant, hasPendingApprovals: true }], new Map());
    const service = startForkAssistantIconBadge(registry);
    await service.idle();
    expect(mocks.writes).toEqual([]);
    service.dispose();
  });

  it("follows the assistant: 1 while it waits on you, cleared when it stops", async () => {
    const registry = loadedRegistry([assistant]);
    const service = startForkAssistantIconBadge(registry);
    await service.idle();
    expect(mocks.writes).toEqual([]);
    registry.set(mocks.shells, [{ ...assistant, hasPendingApprovals: true }]);
    await service.idle();
    expect(mocks.writes).toEqual([1]);
    registry.set(mocks.shells, [assistant]);
    await service.idle();
    expect(mocks.writes).toEqual([1, 0]);
    service.dispose();
  });

  it("clears its count when the switch is turned off while it shows, and sets nothing while off", async () => {
    const registry = loadedRegistry([{ ...assistant, hasPendingApprovals: true }]);
    const service = startForkAssistantIconBadge(registry);
    await service.idle();
    expect(mocks.writes).toEqual([1]);
    assistantLookDeviceStore.set(false);
    await service.idle();
    expect(mocks.writes).toEqual([1, 0]);
    expect(mocks.kv.get(ASSISTANT_CHAT_VIEW_KEY)).toBe("false");
    registry.set(mocks.shells, [{ ...assistant, hasPendingUserInput: true }]);
    await service.idle();
    expect(mocks.writes).toEqual([1, 0]);
    service.dispose();
  });

  it("stops on dispose, and the next install picks up the count the last one set", async () => {
    const registry = loadedRegistry([{ ...assistant, hasPendingApprovals: true }]);
    const service = startForkAssistantIconBadge(registry);
    await service.idle();
    expect(mocks.writes).toEqual([1]);
    service.dispose();
    expect(mocks.appState).toHaveLength(0);
    registry.set(mocks.shells, [assistant]);
    await service.idle();
    expect(mocks.writes).toEqual([1]);
    expect(mocks.kv.get(ASSISTANT_ICON_BADGE_SET_KEY)).toBe("true");

    // The reload: a new install sees the marker and clears the count the old one left.
    const again = startForkAssistantIconBadge(registry);
    await again.idle();
    expect(mocks.writes).toEqual([1, 0]);
    expect(mocks.kv.get(ASSISTANT_ICON_BADGE_SET_KEY)).toBe("false");
    again.dispose();
  });

  it("on a cold start, keeps a count the last run set until the roles have loaded", async () => {
    mocks.kv.set(ASSISTANT_ICON_BADGE_SET_KEY, "true");
    const registry = AtomRegistry.make();
    const service = startForkAssistantIconBadge(registry);
    await service.idle();
    expect(mocks.writes).toEqual([]);
    registry.set(mocks.catalog, loadedCatalog);
    await service.idle();
    expect(mocks.writes).toEqual([]);
    registry.set(mocks.settings, { threadRoles: { assistant: assistantId } });
    await service.idle();
    expect(mocks.writes).toEqual([]);
    // In the app the roles derive from these settings and threads; the mock sets them first.
    registry.set(mocks.roles, withRole);
    registry.set(mocks.shells, [{ ...assistant, hasPendingApprovals: true }]);
    await service.idle();
    expect(mocks.writes).toEqual([]);
    expect(mocks.kv.get(ASSISTANT_ICON_BADGE_SET_KEY)).toBe("true");
    service.dispose();
  });

  it("on a cold start, clears the count the last run set once the roles load with none", async () => {
    mocks.kv.set(ASSISTANT_ICON_BADGE_SET_KEY, "true");
    const registry = AtomRegistry.make();
    const service = startForkAssistantIconBadge(registry);
    await service.idle();
    registry.set(mocks.catalog, loadedCatalog);
    registry.set(mocks.settings, { threadRoles: { assistant: null } });
    await service.idle();
    expect(mocks.writes).toEqual([0]);
    expect(mocks.kv.get(ASSISTANT_ICON_BADGE_SET_KEY)).toBe("false");
    service.dispose();
  });
});
