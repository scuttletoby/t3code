import {
  AuthEnvironmentMaintainScope,
  EnvironmentId,
  type DesktopUpdateState,
  type ServerConfig,
} from "@t3tools/contracts";
import type { ServerUpdateState } from "@t3tools/client-runtime/state/server";
import { AsyncResult } from "effect/reactivity";
import { createRef } from "react";
import { describe, expect, it, vi } from "vite-plus/test";
import { page, userEvent } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";
import type { ServerUpdateTarget } from "../../ServerUpdateAction";
import type { UpdateEverythingRow } from "../../sidebar/updateEverything.logic";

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

const mocks = vi.hoisted(() => ({
  sessionMarker: Symbol("session"),
  updateStatesMarker: Symbol("updateStates"),
  threadsMarker: Symbol("threads"),
  isElectron: false,
  environments: [] as Array<{
    environmentId: EnvironmentId;
    label: string;
    connection: { phase: string };
    serverConfig: ServerConfig | null;
    entry: {
      target: {
        _tag: "PrimaryConnectionTarget" | "BearerConnectionTarget";
        environmentId: EnvironmentId;
        label: string;
        httpBaseUrl: string;
        wsBaseUrl: string;
      };
      enabled: boolean;
    };
  }>,
  updateStatesById: new Map<EnvironmentId, ServerUpdateState>(),
  runningThreadsById: new Map<EnvironmentId, number>(),
  providerMachines: [] as Array<{
    environmentId: EnvironmentId;
    label: string;
    candidates: Array<{ driver: string; instanceId: string }>;
  }>,
  desktopState: null as DesktopUpdateState | null,
  updateServer: vi.fn(
    async (
      _target: ServerUpdateTarget,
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
  downloadLocal: vi.fn(async (..._args: unknown[]) => true),
  installLocal: vi.fn(async (..._args: unknown[]) => true),
  requestConfirmDialog: vi.fn(async (_message: string, _opts?: unknown) => true),
  setUpdateEverythingRun: vi.fn(),
  settleUpdateRunMachine: vi.fn(),
  handoffResolvers: new Map<EnvironmentId, () => void>(),
}));

vi.mock("~/env", () => ({
  get isElectron() {
    return mocks.isElectron;
  },
}));
vi.mock("~/confirmDialog", () => ({
  requestConfirmDialog: (message: string, opts?: unknown) =>
    mocks.requestConfirmDialog(message, opts),
}));
vi.mock("~/state/environments", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/environments")>()),
  useEnvironments: () => ({ environments: mocks.environments }),
}));
vi.mock("~/state/desktopUpdate", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/desktopUpdate")>()),
  useDesktopUpdateState: () => mocks.desktopState,
}));
vi.mock("~/state/managedPolicy", () => ({
  useManagedPolicy: () => undefined,
}));
vi.mock("~/state/session", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/session")>()),
  environmentSessionStatesAtom: () => mocks.sessionMarker,
  environmentSession: {
    sessionStateAtom: () => mocks.sessionMarker,
  },
}));
vi.mock("~/state/threads", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/threads")>()),
  environmentThreadShells: {
    environmentThreadsAtom: (envId: EnvironmentId) => ({
      marker: mocks.threadsMarker,
      envId,
    }),
  },
}));
vi.mock("~/state/server", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/server")>()),
  environmentUpdateStatesAtom: () => mocks.updateStatesMarker,
  serverEnvironment: {
    updateProvider: "updateProvider",
    updateStateAtom: (envId: EnvironmentId) => ({ marker: mocks.updateStatesMarker, envId }),
  },
}));
vi.mock("~/rpc/atomRegistry", () => ({
  appAtomRegistry: {
    get: (atom: unknown) => {
      if (atom === mocks.sessionMarker) {
        return AsyncResult.success({
          authenticated: true,
          scopes: [AuthEnvironmentMaintainScope],
        });
      }
      if (
        typeof atom === "object" &&
        atom !== null &&
        "marker" in atom &&
        (atom as { marker?: unknown }).marker === mocks.threadsMarker &&
        "envId" in atom
      ) {
        const envId = (atom as { envId: EnvironmentId }).envId;
        const count = mocks.runningThreadsById.get(envId) ?? 0;
        return Array.from({ length: count }, () => ({ status: "running" }));
      }
      return { status: "idle" as const };
    },
    subscribe: (
      atom: unknown,
      cb: (value: ServerUpdateState) => void,
      opts?: { immediate?: boolean },
    ) => {
      if (opts?.immediate) {
        const envId = (atom as { envId?: EnvironmentId })?.envId;
        cb((envId ? mocks.updateStatesById.get(envId) : undefined) ?? { status: "idle" });
      }
      return () => {};
    },
  },
}));
vi.mock("~/state/use-atom-command", () => ({
  useAtomCommand: () => mocks.updateProvider,
}));
vi.mock("@effect/atom-react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@effect/atom-react")>();
  return {
    ...actual,
    useAtomValue: (atom: unknown, selector?: (value: unknown) => unknown) => {
      if (typeof atom === "object" && atom !== null && "label" in atom) {
        const rawLabel = (atom as { label?: string | readonly [string, ...unknown[]] }).label;
        const label = Array.isArray(rawLabel) ? String(rawLabel[0] ?? "") : String(rawLabel ?? "");
        if (label.startsWith("fork-per-machine-update-running-threads:")) {
          const ids = label
            .slice("fork-per-machine-update-running-threads:".length)
            .split("\n")
            .filter(Boolean);
          return ids.reduce(
            (sum, id) => sum + (mocks.runningThreadsById.get(EnvironmentId.make(id)) ?? 0),
            0,
          );
        }
      }
      if (
        typeof atom === "object" &&
        atom !== null &&
        "marker" in atom &&
        (atom as { marker?: unknown }).marker === mocks.threadsMarker &&
        "envId" in atom
      ) {
        const envId = (atom as { envId: EnvironmentId }).envId;
        const count = mocks.runningThreadsById.get(envId) ?? 0;
        const threads = Array.from({ length: count }, () => ({ status: "running" }));
        return selector ? selector(threads) : threads;
      }
      if (atom === mocks.sessionMarker) {
        if (selector) {
          return selector(
            AsyncResult.success({
              authenticated: true,
              scopes: [AuthEnvironmentMaintainScope],
            }),
          );
        }
        return mocks.environments.map(() =>
          AsyncResult.success({
            authenticated: true,
            scopes: [AuthEnvironmentMaintainScope],
          }),
        );
      }
      if (atom === mocks.updateStatesMarker) {
        return mocks.environments.map(
          (env) => mocks.updateStatesById.get(env.environmentId) ?? ({ status: "idle" } as const),
        );
      }
      return mocks.environments.map(() => ({ status: "idle" as const }));
    },
  };
});
vi.mock("../../ProviderUpdatesAction", () => ({
  useProviderUpdates: () => ({
    machines: mocks.providerMachines,
    updateAll: vi.fn(async () => []),
  }),
}));
vi.mock("../../ServerUpdateAction", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../ServerUpdateAction")>()),
  canUpdateServer: () => true,
  useServerUpdate: () => mocks.updateServer,
}));
vi.mock("../../sidebar/SidebarUpdatePill", () => ({
  downloadLocalUpdate: (...args: unknown[]) => mocks.downloadLocal(...args),
  installLocalUpdate: (...args: unknown[]) => mocks.installLocal(...args),
}));
vi.mock("../../sidebar/updateEverythingRun", () => ({
  setUpdateEverythingRun: (...args: unknown[]) => mocks.setUpdateEverythingRun(...args),
  settleUpdateRunMachine: (...args: unknown[]) => mocks.settleUpdateRunMachine(...args),
  waitForServerUpdateHandoff: (envId: EnvironmentId, finished: Promise<unknown>) =>
    new Promise<void>((resolve) => {
      mocks.handoffResolvers.set(envId, resolve);
      void finished.then(
        () => resolve(),
        () => resolve(),
      );
    }),
}));

import { Action as ForkBannerMachineUpdateAction } from "./ForkBannerMachineUpdate";
import { Dialog as ForkUpdateMachinesDialog } from "./ForkUpdateMachinesDialog";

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
) {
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

function resetMocks() {
  mocks.isElectron = false;
  mocks.environments = [];
  mocks.updateStatesById.clear();
  mocks.runningThreadsById.clear();
  mocks.providerMachines = [];
  mocks.desktopState = null;
  mocks.handoffResolvers.clear();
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
  mocks.downloadLocal.mockReset().mockResolvedValue(true);
  mocks.installLocal.mockReset().mockResolvedValue(true);
  mocks.requestConfirmDialog.mockReset().mockResolvedValue(true);
  mocks.setUpdateEverythingRun.mockReset();
  mocks.settleUpdateRunMachine.mockReset();
}

describe("ForkUpdateMachinesDialog", () => {
  it("keeps an active remote visible, blocks Update all while running, tracks it in updateEverythingRun, and keeps completed rows visible", async () => {
    resetMocks();
    mocks.environments = [
      makeEnv(ENV_REMOTE_A, "Server Alpha"),
      makeEnv(ENV_REMOTE_B, "Server Beta"),
    ];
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
      <ForkUpdateMachinesDialog
        open
        onOpenChange={() => {}}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={0}
        rows={initialRows}
        restarts={[]}
        onConfirm={onConfirm}
      />,
    );

    await userEvent.click(page.getByRole("button", { name: "Update Server Alpha" }));
    await vi.waitFor(() => expect(mocks.updateServer).toHaveBeenCalledTimes(1));
    expect(mocks.updateServer.mock.calls[0]![0].environmentId).toBe(ENV_REMOTE_A);
    expect(mocks.setUpdateEverythingRun).toHaveBeenCalled();

    // Simulate useUpdateEverything moving the running server into skipped.
    mocks.updateStatesById.set(ENV_REMOTE_A, {
      status: "running",
      stage: "downloading",
      fromVersion: "0.1.14-nightly.1",
      targetVersion: "0.1.14-nightly.2",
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
      <ForkUpdateMachinesDialog
        open
        onOpenChange={() => {}}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={0}
        rows={runningRows}
        restarts={[]}
        onConfirm={onConfirm}
      />,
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
    mocks.updateStatesById.set(ENV_REMOTE_A, { status: "idle" });
    alphaDeferred.resolve({ status: "updated" });
    await vi.waitFor(() => expect(mocks.settleUpdateRunMachine).toHaveBeenCalled());
    await screen.rerender(
      <ForkUpdateMachinesDialog
        open
        onOpenChange={() => {}}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={0}
        rows={[initialRows[1]!]}
        restarts={[]}
        onConfirm={onConfirm}
      />,
    );

    await expect
      .element(table.getByRole("cell", { name: "Server Alpha", exact: true }))
      .toBeVisible();
    await expect.element(table.getByText("Updated")).toBeVisible();
    const updateRemainingButton = page.getByRole("button", { name: "Update all" });
    await expect.element(updateRemainingButton).toBeEnabled();
    await userEvent.click(updateRemainingButton);
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it("warns with live counts and re-checks eligibility before restarting the UI-hosting primary server", async () => {
    resetMocks();
    mocks.environments = [
      makeEnv(ENV_PRIMARY, "UI Host Server", true),
      makeEnv(ENV_REMOTE_A, "Server Alpha"),
    ];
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

    await using screen = await render(
      <ForkUpdateMachinesDialog
        open
        onOpenChange={() => {}}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={0}
        rows={rows}
        restarts={[]}
        onConfirm={() => {}}
      />,
    );

    await userEvent.click(page.getByRole("button", { name: "Update UI Host Server" }));
    const alert = page.getByRole("alert");
    await expect.element(alert).toBeVisible();
    await expect.element(alert.getByText(/hosting the T3 Code UI you are using/)).toBeVisible();
    expect(mocks.updateServer).not.toHaveBeenCalled();

    // A new running thread starts while the confirmation warning is open.
    mocks.runningThreadsById.set(ENV_PRIMARY, 2);
    await screen.rerender(
      <ForkUpdateMachinesDialog
        open
        onOpenChange={() => {}}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={0}
        rows={[...rows]}
        restarts={[]}
        onConfirm={() => {}}
      />,
    );
    await expect
      .element(alert.getByText(/2 running threads on this machine will be interrupted/))
      .toBeVisible();

    // Disconnecting the host while the warning is open invalidates the confirmation.
    mocks.environments = [
      makeEnv(ENV_PRIMARY, "UI Host Server", true, { connected: false }),
      makeEnv(ENV_REMOTE_A, "Server Alpha"),
    ];
    await screen.rerender(
      <ForkUpdateMachinesDialog
        open
        onOpenChange={() => {}}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={0}
        rows={[...rows]}
        restarts={[]}
        onConfirm={() => {}}
      />,
    );
    await vi.waitFor(() => expect(document.querySelector('[role="alert"]')).toBeNull());
    expect(mocks.updateServer).not.toHaveBeenCalled();

    // Reconnect and confirm restarts only the UI host server.
    mocks.environments = [
      makeEnv(ENV_PRIMARY, "UI Host Server", true),
      makeEnv(ENV_REMOTE_A, "Server Alpha"),
    ];
    await screen.rerender(
      <ForkUpdateMachinesDialog
        open
        onOpenChange={() => {}}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={0}
        rows={[...rows]}
        restarts={[]}
        onConfirm={() => {}}
      />,
    );
    await userEvent.click(page.getByRole("button", { name: "Update UI Host Server" }));
    await userEvent.click(
      page.getByRole("alert").getByRole("button", { name: "Update UI Host Server" }),
    );
    await vi.waitFor(() => expect(mocks.updateServer).toHaveBeenCalledTimes(1));
    expect(mocks.updateServer.mock.calls[0]![0].environmentId).toBe(ENV_PRIMARY);
  });

  it("keeps failed provider-only and mixed rows actionable for Retry without re-running completed servers", async () => {
    resetMocks();
    mocks.environments = [
      makeEnv(ENV_REMOTE_A, "Server Alpha"),
      makeEnv(ENV_REMOTE_B, "Server Beta"),
    ];
    mocks.providerMachines = [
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
    ];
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

    await using screen = await render(
      <ForkUpdateMachinesDialog
        open
        onOpenChange={() => {}}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={2}
        rows={rows}
        restarts={[]}
        onConfirm={() => {}}
      />,
    );

    // 1) Provider-only failure stays Retry even if its candidate disappears from live state.
    await userEvent.click(page.getByRole("button", { name: "Update Server Alpha" }));
    await vi.waitFor(() => expect(mocks.updateProvider).toHaveBeenCalledTimes(1));
    mocks.providerMachines = [mocks.providerMachines[1]!];
    await screen.rerender(
      <ForkUpdateMachinesDialog
        open
        onOpenChange={() => {}}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={1}
        rows={[rows[1]!]}
        restarts={[]}
        onConfirm={() => {}}
      />,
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
    await userEvent.click(retryBeta);
    await vi.waitFor(() => expect(mocks.updateProvider).toHaveBeenCalledTimes(4));
    expect(mocks.updateServer).toHaveBeenCalledTimes(1);
  });

  it("in web mode, Update all warns first, waits for deferred remote handoff before restarting UI host, and stays open on failure", async () => {
    resetMocks();
    mocks.environments = [
      makeEnv(ENV_PRIMARY, "UI Host Server", true),
      makeEnv(ENV_REMOTE_A, "Server Alpha"),
    ];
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
    ];
    const remoteDeferred = deferred<{ readonly status: "updated" }>();
    const callOrder: EnvironmentId[] = [];
    mocks.updateServer.mockImplementation(async (target: ServerUpdateTarget) => {
      callOrder.push(target.environmentId);
      if (target.environmentId === ENV_REMOTE_A) {
        return remoteDeferred.promise;
      }
      return { status: "failed", message: "primary restart failed" };
    });
    const onOpenChange = vi.fn();

    await using screen = await render(
      <ForkUpdateMachinesDialog
        open
        onOpenChange={onOpenChange}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={0}
        rows={initialRows}
        restarts={[]}
        onConfirm={() => {}}
      />,
    );

    // Mixed web fleet Update all shows an explicit UI-host warning before starting.
    await userEvent.click(page.getByRole("button", { name: "Update all" }));
    const alert = page.getByRole("alert");
    await expect.element(alert).toBeVisible();
    await expect.element(alert.getByText(/1 other machine first/)).toBeVisible();
    expect(callOrder).toEqual([]);

    // Confirm starts remote first; while remote is downloading, UI host is NOT started.
    await userEvent.click(alert.getByRole("button", { name: "Update all" }));
    await vi.waitFor(() => expect(callOrder).toEqual([ENV_REMOTE_A]));

    // Simulate live transition of remote to running/skipped while downloading.
    mocks.updateStatesById.set(ENV_REMOTE_A, {
      status: "running",
      stage: "downloading",
      fromVersion: "0.1.14-nightly.1",
      targetVersion: "0.1.14-nightly.2",
    });
    await screen.rerender(
      <ForkUpdateMachinesDialog
        open
        onOpenChange={onOpenChange}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={0}
        rows={[
          initialRows[0]!,
          {
            environmentId: ENV_REMOTE_A,
            label: "Server Alpha",
            app: null,
            skipped: "already updating",
            providers: [],
          },
        ]}
        restarts={[]}
        onConfirm={() => {}}
      />,
    );
    await expect.element(page.getByRole("table").getByText("Downloading…")).toBeVisible();
    expect(callOrder).toEqual([ENV_REMOTE_A]);

    // Hand off the remote; only then does the UI-hosting primary start.
    mocks.updateStatesById.set(ENV_REMOTE_A, {
      status: "running",
      stage: "resuming",
      fromVersion: "0.1.14-nightly.1",
      targetVersion: "0.1.14-nightly.2",
    });
    mocks.handoffResolvers.get(ENV_REMOTE_A)?.();
    await vi.waitFor(() => expect(callOrder).toEqual([ENV_REMOTE_A, ENV_PRIMARY]));

    // Complete remote, while primary failed: dialog stays open with Retry on primary.
    remoteDeferred.resolve({ status: "updated" });
    await vi.waitFor(() =>
      expect(document.querySelector('button[aria-label="Retry UI Host Server"]')).not.toBeNull(),
    );
    expect(onOpenChange).not.toHaveBeenCalledWith(false);
    expect(mocks.setUpdateEverythingRun).toHaveBeenCalled();
  });
});

describe("ForkBannerMachineUpdate", () => {
  it("guards double-click through confirmation and includes live pending and running-thread counts", async () => {
    resetMocks();
    const primary = makeEnv(ENV_PRIMARY, "UI Host Server", true);
    const remote = makeEnv(ENV_REMOTE_A, "Server Alpha");
    mocks.environments = [primary, remote];
    mocks.runningThreadsById.set(ENV_PRIMARY, 2);

    const confirmDeferred = deferred<boolean>();
    mocks.requestConfirmDialog.mockImplementationOnce(() => confirmDeferred.promise);

    await using _screen = await render(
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
      />,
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
