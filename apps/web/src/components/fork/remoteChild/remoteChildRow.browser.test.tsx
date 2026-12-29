// Fork (remote child look, fork issue 1599): the lineage row for a task delegated to a linked
// machine, rendered whole. Each test names the question it answers. Mocks as upstream's
// ThreadRelationshipsControl.browser.test.tsx.
import "~/index.css";
import { EnvironmentId, NodeId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import { expect, it, vi } from "vite-plus/test";

const state = vi.hoisted(() => ({
  projection: null as unknown,
  phases: new Map<string, string>(),
  providers: new Map<unknown, ReadonlyArray<unknown>>(),
  machineAtoms: new Set<unknown>(),
}));

vi.mock(import("../../../state/query"), async (original) => ({
  ...(await original()),
  useEnvironmentQuery: (() => ({ data: null, isSuccess: false, isPending: false })) as never,
}));
// The offline mark reads the machine's presentation atom, a real one here so a phase change
// re-renders the row as in the app.
vi.mock(import("@effect/atom-react"), async (original) => {
  const actual = await original();
  return {
    ...actual,
    useAtomValue: ((atom: unknown, select?: (value: unknown) => unknown) =>
      state.machineAtoms.has(atom)
        ? actual.useAtomValue(atom as never, select as never)
        : false) as never,
  };
});
vi.mock(import("../../../state/presentation"), async (original) => {
  const actual = await original();
  const { Atom } = await import("effect/reactivity");
  const presentationAtom = Atom.family((id: string) => {
    const phase = state.phases.get(id);
    const atom = Atom.make<unknown>(
      phase === undefined ? null : { entry: { enabled: true }, connection: { phase } },
    );
    state.machineAtoms.add(atom);
    return atom;
  });
  return {
    ...actual,
    environmentPresentations: { ...actual.environmentPresentations, presentationAtom } as never,
  };
});
vi.mock(import("../lineagePins/ForkLineagePins"), async (original) => ({
  ...(await original()),
  useForkLineagePins: (() => []) as never,
}));
vi.mock(import("../../../state/entities"), () => ({
  useReopenedRemoteTasks: () => new Set(),
  useQuietThreadShell: (() => null) as never,
  // Upstream's rows read one field of the shell through a selector; the shell is absent here too.
  useQuietThreadShellSelector: ((_ref: unknown, select: (shell: null) => unknown) =>
    select(null)) as never,
  useQuietThreadProjection: ((ref: unknown) =>
    ref === null ? null : { projection: state.projection }) as never,
  useThreadRelationshipShells: (() =>
    state.projection === null ? [] : [(state.projection as { thread: unknown }).thread]) as never,
  useProjects: (() => []) as never,
  useHiddenThreadKeys: (() => new Set()) as never,
  useAnyEnvironmentHiding: (() => false) as never,
  useThreadHasSubagents: (() => false) as never,
  // The family read is settled: a remote child is still no local agent without a thread.
  useSubagentChildShellsComplete: (() => true) as never,
}));
vi.mock(import("../../../state/environments"), () => ({
  useEnvironments: (() => []) as never,
  usePrimaryEnvironment: (() => null) as never,
  useEnvironmentLabel: ((id: string | null) =>
    id !== null && state.phases.has(id) ? "Linked machine" : null) as never,
  useEnvironmentConnected: ((id: string | null) =>
    id !== null && state.phases.get(id) === "connected") as never,
  useEnvironmentProviders: (() => state.providers) as never,
  // ThreadRelationshipsControl reads providers through this one since upstream's checkedAt change
  useEnvironmentProvidersIgnoringCheckedAt: (() => state.providers) as never,
}));
vi.mock(import("../../../state/peerLinks"), () => ({
  peerLinkEnvironment: { readThread: {} } as never,
  useLinkedEnvironments: (() => new Map()) as never,
}));
vi.mock(import("../../../lib/archivedThreadsState"), () => ({
  useArchivedThreadSnapshots: (() => ({ snapshots: [] })) as never,
}));

import { RegistryContext } from "@effect/atom-react";
import { render } from "../../../../test/render";
import { appAtomRegistry } from "../../../rpc/atomRegistry";
import { environmentPresentations } from "../../../state/presentation";
import { makeThreadProjectionFixture } from "../../../test-fixtures";
import { ThreadRelationshipsPanel } from "../../chat/ThreadRelationshipsControl";

const here = EnvironmentId.make("local");
const there = EnvironmentId.make("linked");

function remoteTask(
  title: string,
  instanceId: string,
  projection: ReturnType<typeof makeThreadProjectionFixture>,
) {
  return {
    id: NodeId.make(`task-${instanceId}`),
    threadId: projection.thread.id,
    runId: null,
    parentNodeId: NodeId.make("parent"),
    origin: "app_owned",
    createdBy: "agent",
    driver: "remote",
    providerInstanceId: ProviderInstanceId.make(instanceId),
    providerThreadId: null,
    childThreadId: null,
    nativeTaskRef: null,
    prompt: "Work there",
    title,
    model: null,
    status: "running",
    result: null,
    startedAt: null,
    completedAt: null,
    updatedAt: projection.thread.updatedAt,
    remoteChild: {
      environmentId: there,
      threadId: ThreadId.make(`there-${instanceId}`),
      label: "Rig",
    },
  };
}

it("a child on an unreachable machine keeps its icon from the task record, never a local instance's, and is marked offline", async () => {
  const projection = makeThreadProjectionFixture();
  const connected = EnvironmentId.make("connected");
  state.phases = new Map([
    [there, "offline"],
    [connected, "connected"],
  ]);
  // This machine has an instance named "work" too, on another driver than the one there.
  state.providers = new Map([
    [
      here,
      [
        {
          instanceId: ProviderInstanceId.make("work"),
          driver: ProviderDriverKind.make("codex"),
        } as unknown as ServerProvider,
      ],
    ],
  ]);
  state.providers.set(connected, [{ instanceId: "old", driver: "claudeAgent", displayName: "A2" }]);
  const olderTask = remoteTask("Older task", "old", projection);
  const saved = remoteTask("Saved account task", "codex_123", projection);
  state.projection = {
    ...projection,
    subagents: [
      remoteTask("Default instance task", "claudeAgent", projection),
      remoteTask("Named instance task", "work", projection),
      { ...olderTask, remoteChild: { ...olderTask.remoteChild, environmentId: connected } },
      {
        ...saved,
        remoteChild: {
          ...saved.remoteChild,
          provider: {
            instanceId: "codex_123",
            driver: "codex",
            displayName: "C1",
            accentColor: "#336699",
          },
        },
      },
    ],
  };
  await using screen = await render(
    <RegistryContext.Provider value={appAtomRegistry}>
      <ThreadRelationshipsPanel
        environmentId={here}
        threadId={projection.thread.id}
        showLineage
        showSideChats
      />
    </RegistryContext.Provider>,
  );
  const row = async (name: string) => {
    const button = screen.getByRole("button", { name: new RegExp(name) });
    await expect.element(button).toBeVisible();
    return button.element().closest("li")!;
  };
  const known = await row("Default instance task");
  expect(known.querySelector("svg")).not.toBeNull();
  expect(known.querySelector(".lucide-bot")).toBeNull();
  expect(known.querySelector('[data-testid="fork-remote-child-offline"]')).not.toBeNull();
  // Its id names an instance there; this machine's "work" (codex) must not lend its icon.
  const named = await row("Named instance task");
  expect(named.querySelector(".lucide-bot")).not.toBeNull();
  expect(named.querySelector('[data-testid="fork-remote-child-offline"]')).not.toBeNull();

  const account = await row("Saved account task");
  expect(account.querySelector(".lucide-bot")).toBeNull();
  expect(account.querySelector('[data-provider-accent-color="#336699"] svg')).not.toBeNull();
  expect(account.textContent).toContain("C1");
  expect(account.textContent).toContain("on Rig");
  expect(account.textContent).toContain("offline");

  const older = await row("Older task");
  expect(older.querySelector(".lucide-bot")).toBeNull();
  expect(older.textContent).toContain("A2");
  expect(older.textContent).not.toContain("offline");

  // The machine comes back: the mark clears.
  appAtomRegistry.set(environmentPresentations.presentationAtom(there) as never, {
    entry: { enabled: true },
    connection: { phase: "connected" },
  });
  await vi.waitFor(async () =>
    expect(
      (await row("Default instance task")).querySelector(
        '[data-testid="fork-remote-child-offline"]',
      ),
    ).toBeNull(),
  );
});
