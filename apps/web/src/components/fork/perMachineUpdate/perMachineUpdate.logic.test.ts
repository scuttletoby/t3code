import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { markRunsNewestBuild } from "@t3tools/contracts/rpc";
import { type ServerConfig } from "@t3tools/contracts/server";
import { describe, expect, it } from "vite-plus/test";

import { APP_VERSION } from "~/branding";
import { resolveServerConfigVersionMismatch } from "~/versionSkew";
import { collectServerUpdateTargets } from "../../sidebar/updateEverything.logic";

import {
  buildUiHostConfirmMessage,
  buildVisibleDialogRows,
  finishForkRunMachineProviders,
  isUiHostEnvironment,
  isUiHostRow,
  type PerMachineEnvironment,
  registerForkUpdateRunMachines,
  resolveMachineRowActionState,
  resolveRowServerTarget,
  resolveSkippedManualTarget,
  settleForkUpdateRunMachine,
  syncForkUpdateRunState,
} from "./perMachineUpdate.logic";

const ENV_PRIMARY = EnvironmentId.make("env-primary");
const ENV_REMOTE = EnvironmentId.make("env-remote");
const ENV_MAC = EnvironmentId.make("env-mac");
const ENV_MANUAL = EnvironmentId.make("env-manual");

function makeServerConfig(overrides?: {
  readonly serverVersion?: string;
  readonly serverSelfUpdate?: "boot-service" | "desktop-managed" | null;
  readonly desktopAppUpdate?: boolean;
  readonly managedPolicy?: ServerConfig["managedPolicy"];
}): ServerConfig {
  return {
    environment: {
      serverVersion: overrides?.serverVersion ?? "0.1.14-nightly.1",
      capabilities: {
        serverSelfUpdate:
          overrides?.serverSelfUpdate === undefined ? "boot-service" : overrides.serverSelfUpdate,
        desktopAppUpdate: overrides?.desktopAppUpdate ?? false,
        serverInstallation: { kind: "npm-global", prefix: "/usr/local" },
      },
    },
    ...(overrides?.managedPolicy ? { managedPolicy: overrides.managedPolicy } : {}),
  } as unknown as ServerConfig;
}

function makeEnvironment(input: {
  readonly id: EnvironmentId;
  readonly label: string;
  readonly primary?: boolean;
  readonly connected?: boolean;
  readonly config?: ServerConfig | null;
}): PerMachineEnvironment {
  const target = input.primary
    ? {
        _tag: "PrimaryConnectionTarget" as const,
        environmentId: input.id,
        label: input.label,
        httpBaseUrl: "http://127.0.0.1:3773",
        wsBaseUrl: "ws://127.0.0.1:3773/ws",
      }
    : {
        _tag: "BearerConnectionTarget" as const,
        connectionId: `remote:${input.id}`,
        environmentId: input.id,
        label: input.label,
        httpBaseUrl: "https://example.invalid",
        wsBaseUrl: "wss://example.invalid/ws",
      };
  return {
    environmentId: input.id,
    label: input.label,
    connection: { phase: input.connected === false ? "disconnected" : "connected" },
    serverConfig: input.config === undefined ? makeServerConfig() : input.config,
    entry: { target },
  } as unknown as PerMachineEnvironment;
}

describe("perMachineUpdate.logic", () => {
  it("identifies the UI-hosting machine on desktop and web without flagging remote peers", () => {
    const primary = makeEnvironment({ id: ENV_PRIMARY, label: "Primary", primary: true });
    const remote = makeEnvironment({ id: ENV_REMOTE, label: "Remote" });

    expect(isUiHostEnvironment(primary, true)).toBe(true);
    expect(isUiHostEnvironment(primary, false)).toBe(true);
    expect(isUiHostEnvironment(remote, true)).toBe(false);
    expect(isUiHostEnvironment(remote, false)).toBe(false);
    expect(isUiHostRow({ environmentId: null, app: "this-app" }, [primary, remote], true)).toBe(
      true,
    );
    expect(
      isUiHostRow({ environmentId: ENV_PRIMARY, app: "server" }, [primary, remote], false),
    ).toBe(true);
    expect(
      isUiHostRow({ environmentId: ENV_REMOTE, app: "server" }, [primary, remote], false),
    ).toBe(false);
  });

  it("resolves a single machine server target and refuses disconnected, current, manual, denied, or already newest hosts", () => {
    const remote = makeEnvironment({ id: ENV_REMOTE, label: "Server A" });
    const disconnected = makeEnvironment({
      id: EnvironmentId.make("env-off"),
      label: "Offline",
      connected: false,
    });
    const current = makeEnvironment({
      id: EnvironmentId.make("env-curr"),
      label: "Current",
      config: makeServerConfig({ serverVersion: "0.1.14-nightly.2" }),
    });
    const manual = makeEnvironment({
      id: ENV_MANUAL,
      label: "Manual",
      config: makeServerConfig({ serverSelfUpdate: null }),
    });
    const denied = makeEnvironment({
      id: EnvironmentId.make("env-denied"),
      label: "Managed",
      config: makeServerConfig({
        managedPolicy: {
          organization: "Org",
          lockedSettings: [],
          limits: { updates: { mode: "off" } },
        },
      }),
    });
    const desktop = makeServerConfig({
      serverVersion: "0.0.1-nightly.1",
      serverSelfUpdate: "desktop-managed",
      desktopAppUpdate: true,
    });
    const newest = makeEnvironment({
      id: ENV_MAC,
      label: "Mac",
      config: markRunsNewestBuild(desktop),
    });
    const envs = [remote, disconnected, current, manual, denied, newest];

    expect(
      resolveRowServerTarget(
        { environmentId: ENV_REMOTE, label: "Server A", app: "server" },
        envs,
        "0.1.14-nightly.2",
        false,
        true,
      ),
    ).toMatchObject({
      environmentId: ENV_REMOTE,
      serverLabel: "Server A",
      selfUpdate: "boot-service",
      targetVersion: "0.1.14-nightly.2",
    });

    for (const env of [disconnected, current, manual, denied, newest]) {
      expect(
        resolveRowServerTarget(
          { environmentId: env.environmentId, label: env.label, app: "server" },
          envs,
          "0.1.14-nightly.2",
          false,
          true,
        ),
      ).toBeNull();
    }
    expect(
      resolveRowServerTarget(
        { environmentId: ENV_REMOTE, label: "Server A", app: "server" },
        envs,
        "0.1.14-nightly.2",
        false,
        false,
      ),
    ).toBeNull();

    // Upstream's lists offer the same machine nothing either, until it is no longer marked.
    for (const [serverConfig, offers] of [
      [markRunsNewestBuild(desktop), 0],
      [desktop, 1],
    ] as const) {
      expect(resolveServerConfigVersionMismatch(serverConfig) === null).toBe(offers === 0);
      const { targets, skipped } = collectServerUpdateTargets(
        [
          {
            environmentId: ENV_MAC,
            label: "Mac",
            serverConfig,
            connected: true,
            hostedByThisApp: false,
            canMaintain: true,
            updateState: { status: "idle" },
          },
        ],
        "0.1.14-nightly.2",
      );
      expect(targets).toHaveLength(offers);
      expect(skipped).toEqual([]);
    }
  });

  it("skips only the machine serving this web-only release and offers the next server update", () => {
    const old = makeServerConfig({ serverVersion: "0.0.1" });
    const live = { ...old, environment: { ...old.environment, liveWebVersion: APP_VERSION } };
    expect(resolveServerConfigVersionMismatch(old)?.clientVersion).toBe(APP_VERSION);
    expect(resolveServerConfigVersionMismatch(live)).toBeNull();
    expect(
      resolveServerConfigVersionMismatch({
        environment: { ...live.environment, liveWebVersion: "0.0.2" },
      })?.clientVersion,
    ).toBe(APP_VERSION);

    const machines = [live, old].map((serverConfig, index) => ({
      environmentId: index === 0 ? ENV_PRIMARY : ENV_REMOTE,
      label: "Server",
      serverConfig,
      connected: true,
      hostedByThisApp: false,
      canMaintain: true,
      updateState: { status: "idle" } as const,
    }));
    const offered = (version: string) =>
      collectServerUpdateTargets(machines, version).targets.map((target) => target.environmentId);
    expect(offered(APP_VERSION)).toEqual([ENV_REMOTE]);
    expect(offered("1.0.0")).toEqual([ENV_PRIMARY, ENV_REMOTE]);
  });

  it("surfaces a copy-command target only for connected manual-update skipped rows", () => {
    const manual = makeEnvironment({
      id: ENV_MANUAL,
      label: "Manual Host",
      config: makeServerConfig({ serverSelfUpdate: null }),
    });
    const selfUpdating = makeEnvironment({ id: ENV_REMOTE, label: "Server A" });

    expect(
      resolveSkippedManualTarget(
        { environmentId: ENV_MANUAL, label: "Manual Host", skipped: "needs a manual update" },
        [manual, selfUpdating],
        "0.1.14-nightly.2",
      ),
    ).toMatchObject({ environmentId: ENV_MANUAL, selfUpdate: null });

    expect(
      resolveSkippedManualTarget(
        { environmentId: ENV_REMOTE, label: "Server A", skipped: "already updating" },
        [manual, selfUpdating],
        "0.1.14-nightly.2",
      ),
    ).toBeNull();
  });

  it("resolves per-row action state, confirmation requirements, running guards, and retry", () => {
    const bootTarget = {
      environmentId: ENV_REMOTE,
      serverLabel: "Server A",
      selfUpdate: "boot-service" as const,
      targetVersion: "0.1.14-nightly.2",
    };
    const desktopTarget = {
      environmentId: ENV_MAC,
      serverLabel: "Workstation",
      selfUpdate: "desktop-managed" as const,
      desktopAppUpdate: true,
      targetVersion: "0.1.14-nightly.2",
    };

    const base = {
      serverUpdateState: { status: "idle" } as const,
      hasProviderUpdates: false,
      isUpdatingProviders: false,
      isUpdatingLocal: false,
      isDownloadingLocal: false,
      canUpdateLocalApp: true,
      isUiHost: false,
      completedLocally: false,
      isRunningServerLocal: false,
      hasProviderFailure: false,
      hasServerFailure: false,
      hasLocalFailure: false,
      serverCompletedLocally: false,
    };

    // Remote boot service needs no extra confirm.
    expect(
      resolveMachineRowActionState({
        ...base,
        row: { app: "server", providers: [] },
        serverTarget: bootTarget,
      }),
    ).toEqual({ kind: "ready", buttonLabel: "Update", requiresConfirm: null });

    // Web UI-hosting primary server warns first.
    expect(
      resolveMachineRowActionState({
        ...base,
        row: { app: "server", providers: [] },
        serverTarget: bootTarget,
        isUiHost: true,
      }),
    ).toEqual({ kind: "ready", buttonLabel: "Update", requiresConfirm: "ui-host" });

    // Remote desktop app warns before relaunching that desktop.
    expect(
      resolveMachineRowActionState({
        ...base,
        row: { app: "desktop-app", providers: [] },
        serverTarget: desktopTarget,
      }),
    ).toEqual({ kind: "ready", buttonLabel: "Update", requiresConfirm: "remote-desktop" });

    // Running update hides the button to prevent duplicate starts (both live atom and local guard).
    expect(
      resolveMachineRowActionState({
        ...base,
        row: { app: "server", providers: [] },
        serverTarget: bootTarget,
        serverUpdateState: {
          status: "running",
          stage: "downloading",
          fromVersion: "0.1.14-nightly.1",
          targetVersion: "0.1.14-nightly.2",
        },
      }),
    ).toEqual({ kind: "running-server", buttonLabel: null, requiresConfirm: null });
    expect(
      resolveMachineRowActionState({
        ...base,
        row: { app: "server", providers: [] },
        serverTarget: bootTarget,
        isRunningServerLocal: true,
      }),
    ).toEqual({ kind: "running-server", buttonLabel: null, requiresConfirm: null });

    // Failed server update offers Retry.
    expect(
      resolveMachineRowActionState({
        ...base,
        row: { app: "server", providers: [] },
        serverTarget: bootTarget,
        serverUpdateState: {
          status: "failed",
          stage: "downloading",
          fromVersion: "0.1.14-nightly.1",
          targetVersion: "0.1.14-nightly.2",
          message: "network error",
        },
      }),
    ).toEqual({ kind: "failed", buttonLabel: "Retry", requiresConfirm: null });

    // Failed provider-only update stays Retry even if its candidate disappears from live state.
    expect(
      resolveMachineRowActionState({
        ...base,
        row: { app: null, providers: ["Claude"] },
        serverTarget: null,
        hasProviderUpdates: false,
        hasProviderFailure: true,
      }),
    ).toEqual({ kind: "failed", buttonLabel: "Retry", requiresConfirm: null });

    // Mixed row where server succeeded but provider failed stays Retry without re-confirming UI host.
    expect(
      resolveMachineRowActionState({
        ...base,
        row: { app: "server", providers: ["Claude"] },
        serverTarget: bootTarget,
        isUiHost: true,
        hasProviderFailure: true,
        serverCompletedLocally: true,
      }),
    ).toEqual({ kind: "failed", buttonLabel: "Retry", requiresConfirm: null });
  });

  it("includes other pending machines, active runs, fleet order, and running threads in the UI-host warning", () => {
    const individual = buildUiHostConfirmMessage({
      label: "Primary Server",
      isThisApp: false,
      otherPendingCount: 2,
      otherRunningCount: 1,
      runningThreads: 1,
    });
    expect(individual).toContain("Primary Server");
    expect(individual).toContain("1 other machine is currently updating");
    expect(individual).toContain("2 other machines");
    expect(individual).toContain("1 running thread");

    const fleet = buildUiHostConfirmMessage({
      label: "Primary Server",
      isThisApp: false,
      otherPendingCount: 2,
      runningThreads: 3,
      isFleetUpdateAll: true,
    });
    expect(fleet).toContain("2 other machines first");
    expect(fleet).toContain("Primary Server");
    expect(fleet).toContain("3 running threads");
  });

  it("retains environment-keyed local app rows during local download and failure", () => {
    const primary = makeEnvironment({ id: ENV_PRIMARY, label: "This Mac", primary: true });
    const rememberedRow = {
      environmentId: ENV_PRIMARY,
      label: "This Mac",
      app: "this-app" as const,
      skipped: null,
      providers: [],
    };
    const baseInput = {
      rememberedRows: new Map([[ENV_PRIMARY, rememberedRow]]),
      environments: [primary],
      updateStateById: new Map(),
      updatingProvidersIds: new Set<EnvironmentId>(),
      runningServerKeys: new Set<string>(),
      completedKeys: new Set<string>(),
      failedProviderKeys: new Set<string>(),
      failedServerKeys: new Set<string>(),
      hasLocalFailure: false,
      isUpdatingLocal: false,
      isDownloadingLocal: false,
      isDesktop: true,
    };

    // Local app download drops the row from upstream's plan; keep it visible with app "this-app".
    const duringDownload = buildVisibleDialogRows({
      ...baseInput,
      rows: [],
      isDownloadingLocal: true,
    });
    expect(duringDownload.visibleRows).toEqual([rememberedRow]);

    // When a provider update remains on the same local row during download, preserve app "this-app".
    const duringDownloadWithProviders = buildVisibleDialogRows({
      ...baseInput,
      rows: [
        {
          environmentId: ENV_PRIMARY,
          label: "This Mac",
          app: null,
          skipped: null,
          providers: ["Claude"],
        },
      ],
      isDownloadingLocal: true,
    });
    expect(duringDownloadWithProviders.visibleRows).toEqual([
      {
        environmentId: ENV_PRIMARY,
        label: "This Mac",
        app: "this-app",
        skipped: null,
        providers: ["Claude"],
      },
    ]);

    // Local app download/install failure keeps the environment-keyed row visible too.
    const afterLocalFailure = buildVisibleDialogRows({
      ...baseInput,
      rows: [],
      hasLocalFailure: true,
    });
    expect(afterLocalFailure.visibleRows).toEqual([rememberedRow]);
  });

  it("manages fork updateEverythingRun phase transitions, UI-host capsule retry suppression, and desktop localVersion guard", () => {
    const remoteServer = {
      environmentId: ENV_REMOTE,
      serverLabel: "Server A",
      selfUpdate: "boot-service" as const,
      targetVersion: "0.1.14-nightly.2",
    };
    const hostServer = {
      environmentId: ENV_PRIMARY,
      serverLabel: "UI Host",
      selfUpdate: "boot-service" as const,
      targetVersion: "0.1.14-nightly.2",
    };

    // 1) Provider-only success closes the run to null.
    const providerRun = registerForkUpdateRunMachines(
      null,
      [
        {
          environmentId: ENV_REMOTE,
          label: "Server A",
          updatesProviders: true,
          server: null,
          handedOffVersion: null,
          startedAt: 1,
          result: null,
          failure: null,
          providerFailure: null,
        },
      ],
      null,
    );
    expect(providerRun?.phase).toBe("updating");
    expect(
      settleForkUpdateRunMachine(providerRun, { environmentId: ENV_REMOTE, failure: null }),
    ).toBeNull();

    // 2) Failed web UI host clears `server` so capsule Retry only retries non-host remotes.
    const webBatch = registerForkUpdateRunMachines(
      null,
      [
        {
          environmentId: ENV_REMOTE,
          label: "Server A",
          updatesProviders: true,
          server: remoteServer,
          handedOffVersion: null,
          startedAt: 1,
          result: null,
          failure: null,
          providerFailure: null,
        },
        {
          environmentId: ENV_PRIMARY,
          label: "UI Host",
          updatesProviders: false,
          server: hostServer,
          handedOffVersion: null,
          startedAt: 1,
          result: null,
          failure: null,
          providerFailure: null,
        },
      ],
      null,
    );
    const afterProviders = finishForkRunMachineProviders(webBatch, ENV_REMOTE);
    expect(afterProviders?.machines[0]?.updatesProviders).toBe(false);
    const afterRemoteFail = settleForkUpdateRunMachine(afterProviders, {
      environmentId: ENV_REMOTE,
      failure: "remote failed",
    });
    const afterHostFail = settleForkUpdateRunMachine(afterRemoteFail, {
      environmentId: ENV_PRIMARY,
      failure: "host failed",
      preventCapsuleRetry: true,
    });
    expect(afterHostFail?.machines.find((m) => m.environmentId === ENV_REMOTE)?.server).toEqual(
      remoteServer,
    );
    expect(afterHostFail?.machines.find((m) => m.environmentId === ENV_PRIMARY)?.server).toBeNull();

    // 3) Desktop run with downloaded local update keeps localVersion while active, strips server on fail, and closes cleanly on success or dismiss.
    const desktopRun = registerForkUpdateRunMachines(
      null,
      [
        {
          environmentId: ENV_REMOTE,
          label: "Server A",
          updatesProviders: false,
          server: remoteServer,
          handedOffVersion: null,
          startedAt: 1,
          result: null,
          failure: null,
          providerFailure: null,
        },
      ],
      "0.1.14-nightly.2",
    );
    expect(desktopRun?.localVersion).toBe("0.1.14-nightly.2");
    expect(
      settleForkUpdateRunMachine(desktopRun, {
        environmentId: ENV_REMOTE,
        failure: null,
        serverUpdated: true,
      }),
    ).toBeNull();
    const desktopFailed = settleForkUpdateRunMachine(desktopRun, {
      environmentId: ENV_REMOTE,
      failure: "network error",
    });
    expect(desktopFailed?.localVersion).toBe("0.1.14-nightly.2");
    expect(desktopFailed?.machines[0]?.server).toBeNull();
    expect(
      syncForkUpdateRunState(
        { ...desktopFailed!, machines: [] },
        { isDesktop: true, localGuardVersion: "0.1.14-nightly.2" },
      ),
    ).toBeNull();
  });
});
