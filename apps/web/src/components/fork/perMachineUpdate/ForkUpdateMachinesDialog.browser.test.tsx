import { AuthEnvironmentMaintainScope } from "@t3tools/contracts/auth";
import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { type DesktopBridge, type DesktopUpdateState } from "@t3tools/contracts/ipc";
import { type ServerConfig } from "@t3tools/contracts/server";
import type { ServerUpdateState } from "@t3tools/client-runtime/state/server";
import { useAtomValue } from "@effect/atom-react";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import * as Atom from "effect/reactivity/Atom";
import { createRef } from "react";
import { describe, expect, it, vi } from "vite-plus/test";
import { page, userEvent } from "vite-plus/test/browser";

import "~/index.css";
import { AppAtomRegistryProvider, appAtomRegistry } from "~/rpc/atomRegistry";
import { act, render, stubGlobal } from "../../../../test/render";
import type { ServerUpdateTarget } from "../../ServerUpdateAction";
import type {
  UpdateEverythingRow,
  UpdateEverythingRun,
} from "../../sidebar/updateEverything.logic";

const ENV_PRIMARY = EnvironmentId.make("env-primary");
const ENV_REMOTE_A = EnvironmentId.make("env-remote-a");
const ENV_REMOTE_B = EnvironmentId.make("env-remote-b");

function deferred<T = void>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

type TestEnvironment = {
  environmentId: EnvironmentId;
  label: string;
  connection: { phase: string };
  serverConfig: ServerConfig | null;
  entry: {
    target: {
      _tag: "PrimaryConnectionTarget" | "BearerConnectionTarget";
      connectionId?: string;
      environmentId: EnvironmentId;
      label: string;
      httpBaseUrl: string;
      wsBaseUrl: string;
    };
    enabled: boolean;
  };
};

type TestProviderMachine = {
  environmentId: EnvironmentId;
  label: string;
  candidates: Array<{ driver: string; instanceId: string }>;
};

const mocks = vi.hoisted(() => ({
  isElectron: false,
  environments: [] as TestEnvironment[],
  providerMachines: [] as TestProviderMachine[],
  desktopState: null as DesktopUpdateState | null,
  atoms: {} as {
    environmentsAtom: Atom.Writable<ReadonlyArray<TestEnvironment>>;
    providerMachinesAtom: Atom.Writable<ReadonlyArray<TestProviderMachine>>;
    desktopStateAtom: Atom.Writable<DesktopUpdateState | null>;
    testPresentationsAtom: Atom.Atom<ReadonlyMap<EnvironmentId, TestEnvironment>>;
    testSessionStateAtom: (envId: EnvironmentId) => Atom.Atom<unknown>;
    testSessionStatesAtom: (idsKey: string) => Atom.Atom<unknown>;
    testUpdateStatesAtom: (idsKey: string) => Atom.Atom<ReadonlyArray<ServerUpdateState>>;
    testConfigValueAtom: (envId: EnvironmentId) => Atom.Atom<ServerConfig | null>;
    testThreadsAtom: (envId: EnvironmentId) => Atom.Atom<ReadonlyArray<{ status: string }>>;
    getUpdateStateAtom: (envId: EnvironmentId) => Atom.Writable<ServerUpdateState>;
  },
  updateServer: vi.fn(
    async (
      _target: ServerUpdateTarget,
      _options?: { readonly quiet?: boolean },
    ): Promise<
      | { readonly status: "updated" | "skipped" }
      | { readonly status: "failed"; readonly message: string }
    > => ({ status: "updated" }),
  ),
  updateProvider: vi.fn(
    async (
      _args: unknown,
    ): Promise<{
      readonly _tag: "Success";
      readonly value: {
        readonly providers: ReadonlyArray<{
          readonly instanceId: string;
          readonly driver: string;
          readonly updateState: {
            readonly status: "succeeded" | "failed";
            readonly message: string;
          };
        }>;
      };
    }> => ({
      _tag: "Success",
      value: {
        providers: [
          {
            instanceId: "claudeAgent",
            driver: "claudeAgent",
            updateState: { status: "succeeded", message: "Updated" },
          },
        ],
      },
    }),
  ),
  requestConfirmDialog: vi.fn(async (_message: string, _opts?: unknown) => true),
  localConfirm: vi.fn(async (_message: string, _opts?: unknown) => true),
}));

const environmentsAtom = Atom.make<ReadonlyArray<TestEnvironment>>([]).pipe(Atom.keepAlive);
const providerMachinesAtom = Atom.make<ReadonlyArray<TestProviderMachine>>([]).pipe(Atom.keepAlive);
const desktopStateAtom = Atom.make<DesktopUpdateState | null>(null).pipe(Atom.keepAlive);
const updateStateAtomById = new Map<EnvironmentId, Atom.Writable<ServerUpdateState>>();
const runningThreadCountById = new Map<EnvironmentId, Atom.Writable<number>>();

function getUpdateStateAtom(envId: EnvironmentId): Atom.Writable<ServerUpdateState> {
  let atom = updateStateAtomById.get(envId);
  if (!atom) {
    atom = Atom.make<ServerUpdateState>({ status: "idle" }).pipe(Atom.keepAlive);
    updateStateAtomById.set(envId, atom);
  }
  return atom;
}

function getRunningThreadsCountAtom(envId: EnvironmentId): Atom.Writable<number> {
  let atom = runningThreadCountById.get(envId);
  if (!atom) {
    atom = Atom.make<number>(0).pipe(Atom.keepAlive);
    runningThreadCountById.set(envId, atom);
  }
  return atom;
}

const sessionOkResult = AsyncResult.success({
  authenticated: true,
  scopes: [AuthEnvironmentMaintainScope],
});

const testSessionStateAtom = Atom.family((_envId: EnvironmentId) =>
  Atom.make(sessionOkResult).pipe(Atom.keepAlive),
);

const testSessionStatesAtom = Atom.family((idsKey: string) =>
  Atom.make(() =>
    idsKey
      .split("\n")
      .filter(Boolean)
      .map(() => sessionOkResult),
  ),
);

const testUpdateStatesAtom = Atom.family((idsKey: string) =>
  Atom.make((get) =>
    idsKey
      .split("\n")
      .filter(Boolean)
      .map((id) => get(getUpdateStateAtom(EnvironmentId.make(id)))),
  ),
);

const testConfigValueAtom = Atom.family((envId: EnvironmentId) =>
  Atom.make(
    (get) => get(environmentsAtom).find((env) => env.environmentId === envId)?.serverConfig ?? null,
  ),
);

const testThreadsAtom = Atom.family((envId: EnvironmentId) =>
  Atom.make((get) =>
    Array.from({ length: get(getRunningThreadsCountAtom(envId)) }, () => ({
      status: "running",
    })),
  ),
);

const testPresentationsAtom = Atom.make((get) => {
  const map = new Map<EnvironmentId, TestEnvironment>();
  for (const env of get(environmentsAtom)) {
    map.set(env.environmentId, env);
  }
  return map;
}).pipe(Atom.keepAlive);

mocks.atoms = {
  environmentsAtom,
  providerMachinesAtom,
  desktopStateAtom,
  testPresentationsAtom,
  testSessionStateAtom,
  testSessionStatesAtom,
  testUpdateStatesAtom,
  testConfigValueAtom,
  testThreadsAtom,
  getUpdateStateAtom,
};

vi.mock("~/env", () => ({
  get isElectron() {
    return mocks.isElectron;
  },
}));
vi.mock("~/confirmDialog", () => ({
  requestConfirmDialog: (message: string, opts?: unknown) =>
    mocks.requestConfirmDialog(message, opts),
}));
vi.mock("~/localApi", () => ({
  ensureLocalApi: () => ({
    dialogs: {
      confirm: (message: string, opts?: unknown) => mocks.localConfirm(message, opts),
    },
  }),
}));
vi.mock("~/state/environments", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/environments")>()),
  useEnvironments: () => ({ environments: useAtomValue(mocks.atoms.environmentsAtom) }),
}));
vi.mock("~/state/presentation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/presentation")>()),
  environmentPresentations: {
    get presentationsAtom() {
      return mocks.atoms.testPresentationsAtom;
    },
  },
}));
vi.mock("~/state/desktopUpdate", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/desktopUpdate")>()),
  useDesktopUpdateState: () => useAtomValue(mocks.atoms.desktopStateAtom),
}));
vi.mock("~/state/managedPolicy", () => ({
  useManagedPolicy: () => undefined,
  usePrimaryManagedPolicy: () => undefined,
}));
vi.mock("~/state/session", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/session")>()),
  environmentSessionStatesAtom: (idsKey: string) => mocks.atoms.testSessionStatesAtom(idsKey),
  environmentSession: {
    sessionStateAtom: (envId: EnvironmentId) => mocks.atoms.testSessionStateAtom(envId),
  },
}));
vi.mock("~/state/threads", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/threads")>()),
  environmentThreadShells: {
    environmentThreadsAtom: (envId: EnvironmentId) => mocks.atoms.testThreadsAtom(envId),
  },
}));
vi.mock("~/state/server", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/server")>()),
  environmentUpdateStatesAtom: (idsKey: string) => mocks.atoms.testUpdateStatesAtom(idsKey),
  serverEnvironment: {
    updateProvider: "updateProvider",
    stageServerUpdate: "stageServerUpdate",
    updateStateAtom: (envId: EnvironmentId) => mocks.atoms.getUpdateStateAtom(envId),
    configValueAtom: (envId: EnvironmentId) => mocks.atoms.testConfigValueAtom(envId),
  },
}));
vi.mock("~/state/use-atom-command", () => ({
  useAtomCommand: () => mocks.updateProvider,
}));
// The real module keeps upstream's providerUpdateCheckFailedAtom, which the pill reads.
vi.mock("../../ProviderUpdatesAction", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../ProviderUpdatesAction")>()),
  useProviderUpdates: () => ({
    machines: useAtomValue(mocks.atoms.providerMachinesAtom),
    updateAll: vi.fn(async () => []),
  }),
  useCheckProviderUpdates: () => async () => {},
}));
vi.mock("../../ServerUpdateAction", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../ServerUpdateAction")>()),
  canUpdateServer: () => true,
  useServerUpdate: () => mocks.updateServer,
}));

import { SidebarUpdatePill } from "../../sidebar/SidebarUpdatePill";
import { setUpdateEverythingRun } from "../../sidebar/updateEverythingRun";
import { Action as ForkBannerMachineUpdateAction } from "./ForkBannerMachineUpdate";
import { Dialog as ForkUpdateMachinesDialog } from "./ForkUpdateMachinesDialog";
import type { NothingNewerOutcome } from "./newestBuild";

function makeConfig(serverVersion = "0.1.14-nightly.1"): ServerConfig {
  return {
    environment: {
      serverVersion,
      capabilities: {
        serverSelfUpdate: "boot-service",
        desktopAppUpdate: false,
      },
    },
    settings: { continueThreadsAfterServerUpdate: false },
  } as unknown as ServerConfig;
}

function makeEnv(
  id: EnvironmentId,
  label: string,
  primary = false,
  { connected = true, serverVersion = "0.1.14-nightly.1" } = {},
): TestEnvironment {
  return {
    environmentId: id,
    label,
    connection: { phase: connected ? "connected" : "disconnected" },
    serverConfig: makeConfig(serverVersion),
    entry: {
      enabled: true,
      target: primary
        ? {
            _tag: "PrimaryConnectionTarget" as const,
            environmentId: id,
            label,
            httpBaseUrl: "http://127.0.0.1:3773",
            wsBaseUrl: "ws://127.0.0.1:3773/ws",
          }
        : {
            _tag: "BearerConnectionTarget" as const,
            connectionId: `remote:${id}`,
            environmentId: id,
            label,
            httpBaseUrl: "https://example.invalid",
            wsBaseUrl: "wss://example.invalid/ws",
          },
    },
  };
}

function makeDesktopUpdateState(overrides: Partial<DesktopUpdateState> = {}): DesktopUpdateState {
  return {
    enabled: true,
    status: "available",
    channel: "nightly",
    currentVersion: "0.1.14-nightly.1",
    hostArch: "arm64",
    appArch: "arm64",
    runningUnderArm64Translation: false,
    availableVersion: "0.1.14-nightly.2",
    downloadedVersion: null,
    releaseNotes: [],
    omittedReleaseCount: 0,
    downloadPercent: null,
    checkedAt: null,
    message: null,
    errorContext: null,
    canRetry: false,
    ...overrides,
  };
}

function setEnvironments(envs: ReadonlyArray<TestEnvironment>) {
  mocks.environments = [...envs];
  appAtomRegistry.set(environmentsAtom, mocks.environments);
}

function setProviderMachines(machines: ReadonlyArray<TestProviderMachine>) {
  mocks.providerMachines = [...machines];
  appAtomRegistry.set(providerMachinesAtom, mocks.providerMachines);
}

function setDesktopState(state: DesktopUpdateState | null) {
  mocks.desktopState = state;
  appAtomRegistry.set(desktopStateAtom, state);
}

function setServerUpdateState(envId: EnvironmentId, state: ServerUpdateState) {
  appAtomRegistry.set(getUpdateStateAtom(envId), state);
}

function setRunningThreads(envId: EnvironmentId, count: number) {
  appAtomRegistry.set(getRunningThreadsCountAtom(envId), count);
}

function readUpdateEverythingRun(): UpdateEverythingRun | null {
  let snapshot: UpdateEverythingRun | null = null;
  setUpdateEverythingRun((current) => {
    snapshot = current;
    return current;
  });
  return snapshot;
}

function resetMocks() {
  mocks.isElectron = false;
  setEnvironments([]);
  setProviderMachines([]);
  setDesktopState(null);
  for (const atom of updateStateAtomById.values()) {
    appAtomRegistry.set(atom, { status: "idle" });
  }
  for (const atom of runningThreadCountById.values()) {
    appAtomRegistry.set(atom, 0);
  }
  setUpdateEverythingRun(() => null);
  mocks.updateServer.mockReset().mockResolvedValue({ status: "updated" });
  mocks.updateProvider.mockReset().mockResolvedValue({
    _tag: "Success",
    value: {
      providers: [
        {
          instanceId: "claudeAgent",
          driver: "claudeAgent",
          updateState: { status: "succeeded", message: "Updated" },
        },
      ],
    },
  });
  mocks.requestConfirmDialog.mockReset().mockResolvedValue(true);
  mocks.localConfirm.mockReset().mockResolvedValue(true);
}

describe("ForkUpdateMachinesDialog", () => {
  it("keeps an active remote visible, blocks Update all while running, tracks it in updateEverythingRun, and keeps completed rows visible", async () => {
    resetMocks();
    setEnvironments([makeEnv(ENV_REMOTE_A, "Server Alpha"), makeEnv(ENV_REMOTE_B, "Server Beta")]);
    const initialRows: UpdateEverythingRow[] = [
      {
        environmentId: ENV_REMOTE_A,
        label: "Server Alpha",
        app: "server",
        skipped: null,
        providers: [],
      },
      {
        environmentId: ENV_REMOTE_B,
        label: "Server Beta",
        app: "server",
        skipped: null,
        providers: [],
      },
    ];
    const alphaDeferred = deferred<{ readonly status: "updated" }>();
    mocks.updateServer.mockImplementationOnce(async () => alphaDeferred.promise);
    const onConfirm = vi.fn();

    await using screen = await render(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={() => {}}
          cancelRef={createRef()}
          version="0.1.14-nightly.2"
          providerCount={0}
          rows={initialRows}
          restarts={[]}
          onConfirm={onConfirm}
        />
      </AppAtomRegistryProvider>,
    );

    await userEvent.click(page.getByRole("button", { name: "Update Server Alpha" }));
    await vi.waitFor(() => expect(mocks.updateServer).toHaveBeenCalledTimes(1));
    expect(mocks.updateServer.mock.calls[0]![0].environmentId).toBe(ENV_REMOTE_A);
    expect(readUpdateEverythingRun()?.machines.map((m) => m.environmentId)).toEqual([ENV_REMOTE_A]);

    // Simulate useUpdateEverything moving the running server into skipped.
    await act(() => {
      setServerUpdateState(ENV_REMOTE_A, {
        status: "running",
        stage: "downloading",
        fromVersion: "0.1.14-nightly.1",
        targetVersion: "0.1.14-nightly.2",
      });
    });
    const runningRows: UpdateEverythingRow[] = [
      {
        environmentId: ENV_REMOTE_A,
        label: "Server Alpha",
        app: null,
        skipped: "already updating",
        providers: [],
      },
      initialRows[1]!,
    ];
    await screen.rerender(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={() => {}}
          cancelRef={createRef()}
          version="0.1.14-nightly.2"
          providerCount={0}
          rows={runningRows}
          restarts={[]}
          onConfirm={onConfirm}
        />
      </AppAtomRegistryProvider>,
    );

    // Active remote row stays visible in the table with live progress, and Update all is blocked.
    const table = page.getByRole("table");
    await expect
      .element(table.getByRole("cell", { name: "Server Alpha", exact: true }))
      .toBeVisible();
    await expect.element(table.getByText("Downloading…")).toBeVisible();
    await expect.element(page.getByRole("button", { name: "Update all" })).toBeDisabled();
    expect(onConfirm).not.toHaveBeenCalled();

    // Finish Server Alpha and drop it from upstream rows as now current.
    await act(() => {
      setServerUpdateState(ENV_REMOTE_A, { status: "idle" });
      alphaDeferred.resolve({ status: "updated" });
    });
    await vi.waitFor(() => expect(readUpdateEverythingRun()).toBeNull());
    await screen.rerender(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={() => {}}
          cancelRef={createRef()}
          version="0.1.14-nightly.2"
          providerCount={0}
          rows={[initialRows[1]!]}
          restarts={[]}
          onConfirm={onConfirm}
        />
      </AppAtomRegistryProvider>,
    );

    await expect
      .element(table.getByRole("cell", { name: "Server Alpha", exact: true }))
      .toBeVisible();
    await expect.element(table.getByText("Updated")).toBeVisible();
    const updateRemainingButton = page.getByRole("button", { name: "Update all" });
    await expect.element(updateRemainingButton).toBeEnabled();
    await userEvent.click(updateRemainingButton);
    expect(onConfirm).toHaveBeenCalledTimes(1);

    // A machine with nothing newer to install is finished too, but was not updated.
    const nothingNewer: NothingNewerOutcome = { status: "updated", nothingNewer: true };
    mocks.updateServer.mockResolvedValueOnce(nothingNewer);
    await userEvent.click(page.getByRole("button", { name: "Update Server Beta" }));
    await expect.element(table.getByText("Up to date")).toBeVisible();
  });

  it("warns with live counts and re-checks eligibility before restarting the UI-hosting primary server", async () => {
    resetMocks();
    setEnvironments([
      makeEnv(ENV_PRIMARY, "UI Host Server", true),
      makeEnv(ENV_REMOTE_A, "Server Alpha"),
    ]);
    const rows: UpdateEverythingRow[] = [
      {
        environmentId: ENV_PRIMARY,
        label: "UI Host Server",
        app: "server",
        skipped: null,
        providers: [],
      },
      {
        environmentId: ENV_REMOTE_A,
        label: "Server Alpha",
        app: "server",
        skipped: null,
        providers: [],
      },
    ];

    await using _screen = await render(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={() => {}}
          cancelRef={createRef()}
          version="0.1.14-nightly.2"
          providerCount={0}
          rows={rows}
          restarts={[]}
          onConfirm={() => {}}
        />
      </AppAtomRegistryProvider>,
    );

    await userEvent.click(page.getByRole("button", { name: "Update UI Host Server" }));
    const alert = page.getByRole("alert");
    await expect.element(alert).toBeVisible();
    await expect.element(alert.getByText(/hosting the T3 Code UI you are using/)).toBeVisible();
    expect(mocks.updateServer).not.toHaveBeenCalled();

    // A new running thread starts while the confirmation warning is open.
    await act(() => {
      setRunningThreads(ENV_PRIMARY, 2);
    });
    await expect
      .element(alert.getByText(/2 running threads on this machine will be interrupted/))
      .toBeVisible();

    // Disconnecting the host while the warning is open invalidates the confirmation.
    await act(() => {
      setEnvironments([
        makeEnv(ENV_PRIMARY, "UI Host Server", true, { connected: false }),
        makeEnv(ENV_REMOTE_A, "Server Alpha"),
      ]);
    });
    await vi.waitFor(() => expect(document.querySelector('[role="alert"]')).toBeNull());
    expect(mocks.updateServer).not.toHaveBeenCalled();

    // Reconnect and confirm restarts only the UI host server.
    await act(() => {
      setEnvironments([
        makeEnv(ENV_PRIMARY, "UI Host Server", true),
        makeEnv(ENV_REMOTE_A, "Server Alpha"),
      ]);
    });
    await userEvent.click(page.getByRole("button", { name: "Update UI Host Server" }));
    await userEvent.click(
      page.getByRole("alert").getByRole("button", { name: "Update UI Host Server" }),
    );
    await vi.waitFor(() => expect(mocks.updateServer).toHaveBeenCalledTimes(1));
    expect(mocks.updateServer.mock.calls[0]![0].environmentId).toBe(ENV_PRIMARY);
  });

  it("keeps failed provider-only and mixed rows actionable for row and footer Retry without re-running completed servers", async () => {
    resetMocks();
    setEnvironments([makeEnv(ENV_REMOTE_A, "Server Alpha"), makeEnv(ENV_REMOTE_B, "Server Beta")]);
    setProviderMachines([
      {
        environmentId: ENV_REMOTE_A,
        label: "Server Alpha",
        candidates: [{ driver: "claudeAgent", instanceId: "claudeAgent" }],
      },
      {
        environmentId: ENV_REMOTE_B,
        label: "Server Beta",
        candidates: [{ driver: "claudeAgent", instanceId: "claudeAgent" }],
      },
    ]);
    mocks.updateProvider.mockResolvedValue({
      _tag: "Success",
      value: {
        providers: [
          {
            instanceId: "claudeAgent",
            driver: "claudeAgent",
            updateState: { status: "failed", message: "npm EACCES" },
          },
        ],
      },
    });
    const rows: UpdateEverythingRow[] = [
      {
        environmentId: ENV_REMOTE_A,
        label: "Server Alpha",
        app: null,
        skipped: null,
        providers: ["Claude"],
      },
      {
        environmentId: ENV_REMOTE_B,
        label: "Server Beta",
        app: "server",
        skipped: null,
        providers: ["Claude"],
      },
    ];
    const onConfirm = vi.fn();

    await using screen = await render(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={() => {}}
          cancelRef={createRef()}
          version="0.1.14-nightly.2"
          providerCount={2}
          rows={rows}
          restarts={[]}
          onConfirm={onConfirm}
        />
      </AppAtomRegistryProvider>,
    );

    // 1) Provider-only failure stays Retry even if its candidate disappears from live state.
    await userEvent.click(page.getByRole("button", { name: "Update Server Alpha" }));
    await vi.waitFor(() => expect(mocks.updateProvider).toHaveBeenCalledTimes(1));
    await act(() => {
      setProviderMachines([mocks.providerMachines[1]!]);
    });
    await screen.rerender(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={() => {}}
          cancelRef={createRef()}
          version="0.1.14-nightly.2"
          providerCount={1}
          rows={[rows[1]!]}
          restarts={[]}
          onConfirm={onConfirm}
        />
      </AppAtomRegistryProvider>,
    );
    const retryAlpha = page.getByRole("button", { name: "Retry Server Alpha" });
    await expect.element(retryAlpha).toBeVisible();
    await userEvent.click(retryAlpha);
    await vi.waitFor(() => expect(mocks.updateProvider).toHaveBeenCalledTimes(2));
    expect(mocks.updateServer).not.toHaveBeenCalled();

    // 2) Mixed row where provider fails and server succeeds stays Retry and retries ONLY provider.
    await userEvent.click(page.getByRole("button", { name: "Update Server Beta" }));
    await vi.waitFor(() => expect(mocks.updateServer).toHaveBeenCalledTimes(1));
    const retryBeta = page.getByRole("button", { name: "Retry Server Beta" });
    await expect.element(retryBeta).toBeVisible();

    // 3) Footer "Retry all" submits the saved failed candidates (including disappeared Alpha) without calling onConfirm or re-running Beta's server.
    await act(() => {
      setProviderMachines([]);
    });
    await screen.rerender(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={() => {}}
          cancelRef={createRef()}
          version="0.1.14-nightly.2"
          providerCount={0}
          rows={[]}
          restarts={[]}
          onConfirm={onConfirm}
        />
      </AppAtomRegistryProvider>,
    );
    mocks.updateProvider.mockResolvedValue({
      _tag: "Success",
      value: {
        providers: [
          {
            instanceId: "claudeAgent",
            driver: "claudeAgent",
            updateState: { status: "succeeded", message: "Updated" },
          },
        ],
      },
    });
    const footerRetryAll = page.getByRole("button", { name: "Retry all" });
    await expect.element(footerRetryAll).toBeVisible();
    await userEvent.click(footerRetryAll);
    await vi.waitFor(() => expect(mocks.updateProvider).toHaveBeenCalledTimes(5));
    expect(onConfirm).not.toHaveBeenCalled();
    expect(mocks.updateServer).toHaveBeenCalledTimes(1);
  });

  it("in web mode, Update all warns first, waits for deferred remote handoff (including externally started remotes) before restarting UI host, and stays open on failure", async () => {
    resetMocks();
    setEnvironments([
      makeEnv(ENV_PRIMARY, "UI Host Server", true),
      makeEnv(ENV_REMOTE_A, "Server Alpha"),
      makeEnv(ENV_REMOTE_B, "Provider Node"),
    ]);
    setProviderMachines([
      {
        environmentId: ENV_REMOTE_B,
        label: "Provider Node",
        candidates: [{ driver: "claudeAgent", instanceId: "claudeAgent" }],
      },
    ]);
    const initialRows: UpdateEverythingRow[] = [
      {
        environmentId: ENV_PRIMARY,
        label: "UI Host Server",
        app: "server",
        skipped: null,
        providers: [],
      },
      {
        environmentId: ENV_REMOTE_A,
        label: "Server Alpha",
        app: "server",
        skipped: null,
        providers: [],
      },
      {
        environmentId: ENV_REMOTE_B,
        label: "Provider Node",
        app: null,
        skipped: null,
        providers: ["Claude"],
      },
    ];
    const providerDeferred = deferred<{
      readonly _tag: "Success";
      readonly value: {
        readonly providers: ReadonlyArray<{
          readonly instanceId: string;
          readonly driver: string;
          readonly updateState: { readonly status: "succeeded"; readonly message: string };
        }>;
      };
    }>();
    mocks.updateProvider.mockImplementationOnce(() => providerDeferred.promise);

    const callOrder: EnvironmentId[] = [];
    mocks.updateServer.mockImplementation(async (target: ServerUpdateTarget) => {
      callOrder.push(target.environmentId);
      if (target.environmentId === ENV_REMOTE_A) {
        // Simulates ServerUpdateAction returning "skipped" because another entry point already started Server Alpha.
        return { status: "skipped" };
      }
      return { status: "failed", message: "primary restart failed" };
    });
    const onOpenChange = vi.fn();

    await using _screen = await render(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={onOpenChange}
          cancelRef={createRef()}
          version="0.1.14-nightly.2"
          providerCount={1}
          rows={initialRows}
          restarts={[]}
          onConfirm={() => {}}
        />
      </AppAtomRegistryProvider>,
    );

    // Mixed web fleet Update all shows an explicit UI-host warning before starting.
    await userEvent.click(page.getByRole("button", { name: "Update all" }));
    const alert = page.getByRole("alert");
    await expect.element(alert).toBeVisible();
    await expect.element(alert.getByText(/2 other machines first/)).toBeVisible();
    expect(callOrder).toEqual([]);

    // Confirm starts provider-only node first.
    await userEvent.click(alert.getByRole("button", { name: "Update all" }));
    await vi.waitFor(() => expect(mocks.updateProvider).toHaveBeenCalledTimes(1));

    // While waiting on the provider node, another entry point starts Server Alpha externally.
    await act(() => {
      setServerUpdateState(ENV_REMOTE_A, {
        status: "running",
        stage: "downloading",
        fromVersion: "0.1.14-nightly.1",
        targetVersion: "0.1.14-nightly.2",
      });
    });

    // Finish provider node -> fleet calls Server Alpha (which returns skipped because it's already running).
    await act(() => {
      providerDeferred.resolve({
        _tag: "Success",
        value: {
          providers: [
            {
              instanceId: "claudeAgent",
              driver: "claudeAgent",
              updateState: { status: "succeeded", message: "Updated" },
            },
          ],
        },
      });
    });
    await vi.waitFor(() => expect(callOrder).toEqual([ENV_REMOTE_A]));

    // Flush microtasks and verify live Downloading state: UI host MUST NOT restart while external Server Alpha is still downloading.
    await expect.element(page.getByRole("table").getByText("Downloading…")).toBeVisible();
    await Promise.resolve();
    expect(callOrder).toEqual([ENV_REMOTE_A]);

    // External Server Alpha hands off ("resuming") -> ONLY NOW may UI host start.
    await act(() => {
      setServerUpdateState(ENV_REMOTE_A, {
        status: "running",
        stage: "resuming",
        fromVersion: "0.1.14-nightly.1",
        targetVersion: "0.1.14-nightly.2",
      });
    });
    await vi.waitFor(() => expect(callOrder).toEqual([ENV_REMOTE_A, ENV_PRIMARY]));

    // Complete external Server Alpha while primary failed: dialog stays open with Retry on primary.
    await act(() => {
      setServerUpdateState(ENV_REMOTE_A, { status: "idle" });
    });
    await vi.waitFor(() =>
      expect(document.querySelector('button[aria-label="Retry UI Host Server"]')).not.toBeNull(),
    );
    expect(onOpenChange).not.toHaveBeenCalledWith(false);
  });

  it("keeps environment-keyed This app row visible with Downloading progress and keys local provider failure properly", async () => {
    resetMocks();
    mocks.isElectron = true;
    setEnvironments([makeEnv(ENV_PRIMARY, "This Mac", true)]);
    const downloadDeferred = deferred<{
      readonly accepted: boolean;
      readonly completed: boolean;
      readonly state: DesktopUpdateState;
    }>();
    const initialDesktopState = makeDesktopUpdateState({ status: "available" });
    setDesktopState(initialDesktopState);
    const bridgeStub = {
      downloadUpdate: vi.fn(() => downloadDeferred.promise),
      installUpdate: vi.fn(async () => ({
        accepted: true,
        completed: true,
        state: makeDesktopUpdateState({
          status: "downloaded",
          downloadedVersion: "0.1.14-nightly.2",
        }),
      })),
      onUpdateState: vi.fn(() => () => {}),
    } as unknown as DesktopBridge;
    using _bridge = stubGlobal("desktopBridge", bridgeStub);

    const initialRows: UpdateEverythingRow[] = [
      {
        environmentId: ENV_PRIMARY,
        label: "This Mac",
        app: "this-app",
        skipped: null,
        providers: [],
      },
    ];

    await using screen = await render(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={() => {}}
          cancelRef={createRef()}
          version="0.1.14-nightly.2"
          providerCount={0}
          rows={initialRows}
          restarts={[]}
          onConfirm={() => {}}
        />
      </AppAtomRegistryProvider>,
    );

    await userEvent.click(page.getByRole("button", { name: "Update This Mac" }));
    await userEvent.click(page.getByRole("alert").getByRole("button", { name: "Update This Mac" }));
    await vi.waitFor(() => expect(bridgeStub.downloadUpdate).toHaveBeenCalledTimes(1));

    // Upstream stops emitting the local app row while desktopState is downloading.
    await act(() => {
      setDesktopState(
        makeDesktopUpdateState({
          status: "downloading",
          downloadPercent: 42,
        }),
      );
    });
    await screen.rerender(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={() => {}}
          cancelRef={createRef()}
          version={null}
          providerCount={0}
          rows={[]}
          restarts={[]}
          onConfirm={() => {}}
        />
      </AppAtomRegistryProvider>,
    );

    const table = page.getByRole("table");
    await expect.element(table.getByRole("cell", { name: "This Mac", exact: true })).toBeVisible();
    await expect.element(table.getByText("Downloading 42%")).toBeVisible();

    // Finish with download failure -> row stays visible with Retry.
    await act(() => {
      const errorState = makeDesktopUpdateState({
        status: "error",
        errorContext: "download",
        message: "network timeout",
      });
      setDesktopState(errorState);
      downloadDeferred.resolve({ accepted: true, completed: false, state: errorState });
    });
    await expect.element(page.getByRole("button", { name: "Retry This Mac" })).toBeVisible();

    // Environment-keyed local provider failure and completion also key by environmentId (not hardcoded "this-app").
    await act(() => {
      setDesktopState(makeDesktopUpdateState({ status: "up-to-date", availableVersion: null }));
      setProviderMachines([
        {
          environmentId: ENV_PRIMARY,
          label: "This Mac",
          candidates: [{ driver: "claudeAgent", instanceId: "claudeAgent" }],
        },
      ]);
    });
    mocks.updateProvider.mockResolvedValueOnce({
      _tag: "Success",
      value: {
        providers: [
          {
            instanceId: "claudeAgent",
            driver: "claudeAgent",
            updateState: { status: "failed", message: "local provider error" },
          },
        ],
      },
    });
    await screen.rerender(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={() => {}}
          cancelRef={createRef()}
          version={null}
          providerCount={1}
          rows={[
            {
              environmentId: ENV_PRIMARY,
              label: "This Mac",
              app: "this-app",
              skipped: null,
              providers: ["Claude"],
            },
          ]}
          restarts={[]}
          onConfirm={() => {}}
        />
      </AppAtomRegistryProvider>,
    );
    await userEvent.click(page.getByRole("button", { name: "Retry This Mac" }));
    await vi.waitFor(() => expect(mocks.updateProvider).toHaveBeenCalledTimes(1));
    await expect.element(table.getByText(/local provider error/)).toBeVisible();

    mocks.updateProvider.mockResolvedValueOnce({
      _tag: "Success",
      value: {
        providers: [
          {
            instanceId: "claudeAgent",
            driver: "claudeAgent",
            updateState: { status: "succeeded", message: "Updated" },
          },
        ],
      },
    });
    await userEvent.click(page.getByRole("button", { name: "Retry This Mac" }));
    await vi.waitFor(() => expect(mocks.updateProvider).toHaveBeenCalledTimes(2));
    await act(() => {
      setProviderMachines([]);
    });
    await screen.rerender(
      <AppAtomRegistryProvider>
        <ForkUpdateMachinesDialog
          open
          onOpenChange={() => {}}
          cancelRef={createRef()}
          version={null}
          providerCount={0}
          rows={[]}
          restarts={[]}
          onConfirm={() => {}}
        />
      </AppAtomRegistryProvider>,
    );
    await expect.element(table.getByText("Updated")).toBeVisible();
  });

  it("enforces capsule safeguards through SidebarUpdatePill: never retries web UI host from capsule, hides desktop Restart to update during remote download, and clears completed provider-only runs", async () => {
    // 1) Web capsule Retry after both remote and UI host fail only retries the remote, never the UI host.
    resetMocks();
    setEnvironments([
      makeEnv(ENV_PRIMARY, "UI Host Server", true, { serverVersion: "0.0.1-old" }),
      makeEnv(ENV_REMOTE_A, "Server Alpha", false, { serverVersion: "0.0.1-old" }),
    ]);
    mocks.updateServer.mockImplementation(async (target: ServerUpdateTarget) => ({
      status: "failed",
      message: `${target.serverLabel} failed`,
    }));

    {
      await using _screen = await render(
        <AppAtomRegistryProvider>
          <SidebarUpdatePill />
        </AppAtomRegistryProvider>,
      );

      // Open dialog from the real sidebar pill button.
      await userEvent.click(page.getByRole("button", { name: /Update 2 servers/i }));
      await userEvent.click(page.getByRole("button", { name: "Update all" }));
      await userEvent.click(page.getByRole("alert").getByRole("button", { name: "Update all" }));
      await vi.waitFor(() => expect(mocks.updateServer).toHaveBeenCalledTimes(2));

      // Close dialog to expose the real SidebarUpdateCapsule.
      await userEvent.click(page.getByRole("button", { name: "Cancel" }));
      const capsuleRetry = page.getByRole("button", { name: "Retry" });
      await expect.element(capsuleRetry).toBeVisible();

      const retriedEnvIds: EnvironmentId[] = [];
      mocks.updateServer.mockImplementation(async (target: ServerUpdateTarget) => {
        retriedEnvIds.push(target.environmentId);
        return { status: "updated" };
      });
      await userEvent.click(capsuleRetry);
      await vi.waitFor(() => expect(retriedEnvIds).toEqual([ENV_REMOTE_A]));
      // Once the remote retry finishes, the capsule offers only Dismiss for the failed UI host — never retrying it unconfirmed.
      await expect.element(page.getByRole("button", { name: "Dismiss" })).toBeVisible();
      expect(retriedEnvIds).toEqual([ENV_REMOTE_A]);
    }

    // 2) Provider-only individual success clears the real updateEverythingRun so no stuck "1 of 1 updated" capsule remains and later updates work.
    resetMocks();
    setEnvironments([
      makeEnv(ENV_REMOTE_A, "Server Alpha", false, { serverVersion: "99.0.0" }),
      makeEnv(ENV_REMOTE_B, "Server Beta", false, { serverVersion: "99.0.0" }),
    ]);
    setProviderMachines([
      {
        environmentId: ENV_REMOTE_A,
        label: "Server Alpha",
        candidates: [{ driver: "claudeAgent", instanceId: "claudeAgent" }],
      },
    ]);
    const providerOnlyDeferred = deferred<{
      readonly _tag: "Success";
      readonly value: {
        readonly providers: ReadonlyArray<{
          readonly instanceId: string;
          readonly driver: string;
          readonly updateState: { readonly status: "succeeded"; readonly message: string };
        }>;
      };
    }>();
    mocks.updateProvider.mockImplementationOnce(() => providerOnlyDeferred.promise);
    {
      await using _screen = await render(
        <AppAtomRegistryProvider>
          <SidebarUpdatePill />
        </AppAtomRegistryProvider>,
      );

      await userEvent.click(page.getByRole("button", { name: /Update 1 provider/i }));
      await userEvent.click(page.getByRole("button", { name: "Update Server Alpha" }));
      await vi.waitFor(() => expect(mocks.updateProvider).toHaveBeenCalledTimes(1));

      // Close dialog while provider update is running -> capsule tracks it.
      await userEvent.click(page.getByRole("button", { name: "Cancel" }));
      await expect.element(page.getByRole("button", { name: /0 of 1 updated/i })).toBeVisible();

      // Finish provider-only update -> run clears cleanly instead of sticking on "1 of 1 updated".
      await act(() => {
        providerOnlyDeferred.resolve({
          _tag: "Success",
          value: {
            providers: [
              {
                instanceId: "claudeAgent",
                driver: "claudeAgent",
                updateState: { status: "succeeded", message: "Updated" },
              },
            ],
          },
        });
      });
      await vi.waitFor(() => expect(readUpdateEverythingRun()).toBeNull());
      await act(() => {
        setProviderMachines([]);
      });
      expect(document.body.textContent).not.toContain("1 of 1 updated");

      // A later update arrives and restores the normal sidebar update trigger.
      await act(() => {
        setProviderMachines([
          {
            environmentId: ENV_REMOTE_B,
            label: "Server Beta",
            candidates: [{ driver: "claudeAgent", instanceId: "claudeAgent" }],
          },
        ]);
      });
      await expect.element(page.getByRole("button", { name: /Update 1 provider/i })).toBeVisible();
    }

    // 3) On desktop with a downloaded local app update, starting an individual remote update and closing the dialog MUST NOT expose "Restart to update" during the remote download.
    resetMocks();
    setEnvironments([
      makeEnv(ENV_REMOTE_A, "Server Alpha", false, { serverVersion: "0.1.14-nightly.1" }),
    ]);
    setDesktopState(
      makeDesktopUpdateState({
        status: "downloaded",
        downloadedVersion: "0.1.14-nightly.2",
      }),
    );
    const bridgeStub = {
      downloadUpdate: vi.fn(),
      installUpdate: vi.fn(async () => ({
        accepted: true,
        completed: true,
        state: makeDesktopUpdateState({
          status: "downloaded",
          downloadedVersion: "0.1.14-nightly.2",
        }),
      })),
      onUpdateState: vi.fn(() => () => {}),
    } as unknown as DesktopBridge;
    using _bridge = stubGlobal("desktopBridge", bridgeStub);

    const remoteDeferred = deferred<
      { readonly status: "updated" } | { readonly status: "failed"; readonly message: string }
    >();
    mocks.updateServer.mockImplementationOnce(async () => remoteDeferred.promise);

    {
      await using _screen = await render(
        <AppAtomRegistryProvider>
          <SidebarUpdatePill />
        </AppAtomRegistryProvider>,
      );

      await userEvent.click(page.getByRole("button", { name: /Update this app and 1 server/i }));
      await userEvent.click(page.getByRole("button", { name: "Update Server Alpha" }));
      await vi.waitFor(() => expect(mocks.updateServer).toHaveBeenCalledTimes(1));
      await act(() => {
        setServerUpdateState(ENV_REMOTE_A, {
          status: "running",
          stage: "downloading",
          fromVersion: "0.1.14-nightly.1",
          targetVersion: "0.1.14-nightly.2",
        });
      });

      // Close dialog and open the sidebar capsule popover.
      await userEvent.click(page.getByRole("button", { name: "Cancel" }));
      await userEvent.click(page.getByRole("button", { name: /0 of 1 updated/i }));
      await expect.element(page.getByText("Server Alpha")).toBeVisible();
      expect(document.body.textContent).not.toContain("Restart to update");
      expect(bridgeStub.installUpdate).not.toHaveBeenCalled();

      // Finish remote update with failure -> still no "Restart to update", and Dismiss clears the capsule cleanly.
      await act(() => {
        setServerUpdateState(ENV_REMOTE_A, { status: "idle" });
        remoteDeferred.resolve({ status: "failed", message: "remote unreachable" });
      });
      await expect.element(page.getByRole("button", { name: "Dismiss" }).first()).toBeVisible();
      expect(document.body.textContent).not.toContain("Restart to update");
      await userEvent.click(page.getByRole("button", { name: "Dismiss" }).first());
      await vi.waitFor(() => expect(readUpdateEverythingRun()).toBeNull());
    }
  });
});

describe("ForkBannerMachineUpdate", () => {
  it("guards double-click through confirmation and includes live pending and running-thread counts", async () => {
    resetMocks();
    const primary = makeEnv(ENV_PRIMARY, "UI Host Server", true);
    const remote = makeEnv(ENV_REMOTE_A, "Server Alpha");
    setEnvironments([primary, remote]);
    setRunningThreads(ENV_PRIMARY, 2);

    const confirmDeferred = deferred<boolean>();
    mocks.requestConfirmDialog.mockImplementationOnce(() => confirmDeferred.promise);

    await using _screen = await render(
      <AppAtomRegistryProvider>
        <ForkBannerMachineUpdateAction
          machine={{
            environmentId: ENV_PRIMARY,
            serverLabel: "UI Host Server",
            selfUpdate: "boot-service",
            targetVersion: "0.1.14-nightly.2",
            connected: true,
            remoteUpdate: true,
            state: { status: "idle" },
          }}
          environments={mocks.environments as never}
        />
      </AppAtomRegistryProvider>,
    );

    const button = page.getByRole("button", { name: "Update UI Host Server" });
    await userEvent.click(button);
    await vi.waitFor(() => expect(mocks.requestConfirmDialog).toHaveBeenCalledTimes(1));
    await expect.element(button).toBeDisabled();

    // Confirm message includes live counts rather than hardcoded zeros.
    const message = mocks.requestConfirmDialog.mock.calls[0]![0];
    expect(message).toContain("1 other machine still has an update waiting");
    expect(message).toContain("2 running threads on this machine will be interrupted");

    // Resolve confirmation -> executes updateServer once and re-enables on completion.
    confirmDeferred.resolve(true);
    await vi.waitFor(() => expect(mocks.updateServer).toHaveBeenCalledTimes(1));
    expect(mocks.requestConfirmDialog).toHaveBeenCalledTimes(1);
  });
});
