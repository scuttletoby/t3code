import {
  AuthEnvironmentMaintainScope,
  EnvironmentId,
  type DesktopUpdateState,
  type ServerConfig,
} from "@t3tools/contracts";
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

const mocks = vi.hoisted(() => ({
  sessionMarker: Symbol("session"),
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
  providerMachines: [] as Array<{
    environmentId: EnvironmentId;
    label: string;
    candidates: Array<{ driver: string; instanceId: string }>;
  }>,
  desktopState: null as DesktopUpdateState | null,
  updateServer: vi.fn(async (_target: ServerUpdateTarget) => ({ status: "updated" as const })),
  updateProvider: vi.fn(async (_args: unknown) => ({
    _tag: "Success" as const,
    value: { providers: [] },
  })),
  downloadLocal: vi.fn(async (..._args: unknown[]) => true),
  installLocal: vi.fn(async (..._args: unknown[]) => true),
}));

vi.mock("~/env", () => ({
  get isElectron() {
    return mocks.isElectron;
  },
}));
vi.mock("~/state/environments", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/environments")>()),
  useEnvironments: () => ({ environments: mocks.environments }),
}));
vi.mock("~/state/desktopUpdate", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/desktopUpdate")>()),
  useDesktopUpdateState: () => mocks.desktopState,
}));
vi.mock("~/state/session", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/session")>()),
  environmentSessionStatesAtom: () => mocks.sessionMarker,
}));
vi.mock("~/state/server", async (importOriginal) => ({
  ...(await importOriginal<typeof import("~/state/server")>()),
  environmentUpdateStatesAtom: () => ({}),
  serverEnvironment: { updateProvider: "updateProvider" },
}));
vi.mock("~/state/use-atom-command", () => ({
  useAtomCommand: () => mocks.updateProvider,
}));
vi.mock("@effect/atom-react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@effect/atom-react")>();
  return {
    ...actual,
    useAtomValue: (atom: unknown) => {
      if (typeof atom === "object" && atom !== null && "label" in atom) {
        const label = String((atom as { label?: string }).label ?? "");
        if (label.startsWith("fork-per-machine-update-running-threads:")) return 0;
      }
      // Return authenticated maintain session states and idle update states matching environments length.
      if (atom === mocks.sessionMarker) {
        return mocks.environments.map(() =>
          AsyncResult.success({
            authenticated: true,
            scopes: [AuthEnvironmentMaintainScope],
          }),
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
  waitForServerUpdateHandoff: async (_envId: EnvironmentId, finished: Promise<unknown>) => {
    await finished;
  },
}));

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

function makeEnv(id: EnvironmentId, label: string, primary = false) {
  return {
    environmentId: id,
    label,
    connection: { phase: "connected" },
    serverConfig: makeConfig(),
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
  mocks.providerMachines = [];
  mocks.desktopState = null;
  mocks.updateServer.mockReset().mockResolvedValue({ status: "updated" });
  mocks.updateProvider.mockReset().mockResolvedValue({
    _tag: "Success",
    value: { providers: [] },
  });
  mocks.downloadLocal.mockReset().mockResolvedValue(true);
  mocks.installLocal.mockReset().mockResolvedValue(true);
}

describe("ForkUpdateMachinesDialog", () => {
  it("updates only the clicked remote machine and never restarts other servers", async () => {
    resetMocks();
    mocks.environments = [
      makeEnv(ENV_REMOTE_A, "Server Alpha"),
      makeEnv(ENV_REMOTE_B, "Server Beta"),
    ];
    const rows: UpdateEverythingRow[] = [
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
    const onConfirm = vi.fn();

    await using _screen = await render(
      <ForkUpdateMachinesDialog
        open
        onOpenChange={() => {}}
        cancelRef={createRef()}
        version="0.1.14-nightly.2"
        providerCount={0}
        rows={rows}
        restarts={[]}
        onConfirm={onConfirm}
      />,
    );

    await userEvent.click(page.getByRole("button", { name: "Update Server Alpha" }));
    await vi.waitFor(() => expect(mocks.updateServer).toHaveBeenCalledTimes(1));
    expect(mocks.updateServer.mock.calls[0]![0].environmentId).toBe(ENV_REMOTE_A);
    expect(onConfirm).not.toHaveBeenCalled();

    // Update all remains available in the footer.
    await userEvent.click(page.getByRole("button", { name: "Update all" }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it("warns and waits for confirmation before restarting the UI-hosting primary server", async () => {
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

    await using _screen = await render(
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

    // Cancelling the warning starts nothing.
    await userEvent.click(alert.getByRole("button", { name: "Cancel" }));
    expect(mocks.updateServer).not.toHaveBeenCalled();

    // Confirming restarts only the UI host server.
    await userEvent.click(page.getByRole("button", { name: "Update UI Host Server" }));
    await userEvent.click(
      page.getByRole("alert").getByRole("button", { name: "Update UI Host Server" }),
    );
    await vi.waitFor(() => expect(mocks.updateServer).toHaveBeenCalledTimes(1));
    expect(mocks.updateServer.mock.calls[0]![0].environmentId).toBe(ENV_PRIMARY);
  });

  it("updates only providers on a provider-only machine without restarting any server", async () => {
    resetMocks();
    mocks.environments = [makeEnv(ENV_REMOTE_A, "Server Alpha")];
    mocks.providerMachines = [
      {
        environmentId: ENV_REMOTE_A,
        label: "Server Alpha",
        candidates: [{ driver: "claudeAgent", instanceId: "claudeAgent" }],
      },
    ];
    const rows: UpdateEverythingRow[] = [
      {
        environmentId: ENV_REMOTE_A,
        label: "Server Alpha",
        app: null,
        skipped: null,
        providers: ["Claude"],
      },
    ];

    await using _screen = await render(
      <ForkUpdateMachinesDialog
        open
        onOpenChange={() => {}}
        cancelRef={createRef()}
        version={null}
        providerCount={1}
        rows={rows}
        restarts={[]}
        onConfirm={() => {}}
      />,
    );

    await userEvent.click(page.getByRole("button", { name: "Update Server Alpha" }));
    await vi.waitFor(() => expect(mocks.updateProvider).toHaveBeenCalledTimes(1));
    expect(mocks.updateProvider).toHaveBeenCalledWith({
      environmentId: ENV_REMOTE_A,
      input: { provider: "claudeAgent", instanceId: "claudeAgent" },
    });
    expect(mocks.updateServer).not.toHaveBeenCalled();
  });

  it("in web mode, Update all updates remote servers first and the UI-hosting primary server last", async () => {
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
    const callOrder: EnvironmentId[] = [];
    mocks.updateServer.mockImplementation(async (target: ServerUpdateTarget) => {
      callOrder.push(target.environmentId);
      return { status: "updated" as const };
    });

    await using _screen = await render(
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

    await userEvent.click(page.getByRole("button", { name: "Update all" }));
    await vi.waitFor(() => expect(callOrder).toEqual([ENV_REMOTE_A, ENV_PRIMARY]));
  });
});
