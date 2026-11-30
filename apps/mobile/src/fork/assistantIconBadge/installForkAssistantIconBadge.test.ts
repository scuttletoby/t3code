import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import type { ResolvedThreadRoles } from "@t3tools/client-runtime/state/thread-roles";
import { EnvironmentId, ProjectId, type ScopedThreadRef, ThreadId } from "@t3tools/contracts";
import { AtomRegistry } from "effect/reactivity";
import { beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { makeThreadShellFixture } from "../../test-fixtures";

const mocks = await vi.hoisted(async () => {
  const { Atom } = await import("effect/reactivity");
  return {
    shells: Atom.make<ReadonlyArray<EnvironmentThreadShell>>([]),
    roles: Atom.make<ReadonlyMap<EnvironmentId, ResolvedThreadRoles>>(new Map()),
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

describe("the assistant icon badge service", () => {
  beforeEach(() => {
    mocks.kv.clear();
    mocks.writes.length = 0;
    assistantLookDeviceStore.set(true);
  });

  it("sets nothing while no thread holds the assistant role", async () => {
    const registry = AtomRegistry.make();
    registry.set(mocks.shells, [{ ...assistant, hasPendingApprovals: true }]);
    registry.set(mocks.roles, new Map());
    const service = startForkAssistantIconBadge(registry);
    await service.idle();
    expect(mocks.writes).toEqual([]);
    service.dispose();
  });

  it("follows the assistant: 1 while it waits on you, cleared when it stops", async () => {
    const registry = AtomRegistry.make();
    registry.set(mocks.shells, [assistant]);
    registry.set(mocks.roles, withRole);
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
    const registry = AtomRegistry.make();
    registry.set(mocks.shells, [{ ...assistant, hasPendingApprovals: true }]);
    registry.set(mocks.roles, withRole);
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
    const registry = AtomRegistry.make();
    registry.set(mocks.shells, [{ ...assistant, hasPendingApprovals: true }]);
    registry.set(mocks.roles, withRole);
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
});
