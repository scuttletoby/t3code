// oxlint-disable effecttsgo/node-builtin-import -- Reads the server sources to check how agent turns start.
// Fork (go-live kit): `serve --hold-work` holds the work gate from boot. This contract keeps every
// path that can start an agent turn behind that gate. An agent turn reaches a provider only
// through the services frozen below; the outbox daemon is their only caller and it claims
// effects only inside `admission.admit`. The checks are keyed on those services and on the
// `startTurn` name, not on how a call is written, so a renamed variable or a method taken into a
// local still fails here. A new file that uses one of them fails until it is checked against the
// gate and added on purpose. The runtime check (`checkHoldWork` in serverRuntimeStartup.ts) is the
// fail-closed guard; this test catches a new path before it ships.
//
// Out of scope: one-shot model calls through `TextGeneration` (thread titles, commit messages, pull
// request guides). They are not agent turns: no tools, no session, no repo changes. Titles go
// through the outbox, so a held server holds them; commit messages and guides run only when a user
// asks. A future automatic one-shot call on a held server would not be caught here.
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";

import { describe, expect, it } from "vite-plus/test";

import { WORK_ADMISSION_CONSUMERS } from "./workAdmission.ts";

const SRC = import.meta.dirname;

const isTestSupport = (file: string) =>
  /\.(test|testkit|cases)\.ts$|(^|\/)(testkit|testUtils)\/|(^|\/)testing\/|^orchestration-v2\/story\//.test(
    file,
  );

const sources: ReadonlyArray<{ readonly file: string; readonly text: string }> = (
  NodeFS.readdirSync(SRC, { recursive: true }) as string[]
)
  .map((file) => file.split(NodePath.sep).join("/"))
  .filter((file) => file.endsWith(".ts") && !isTestSupport(file))
  .map((file) => ({ file, text: NodeFS.readFileSync(NodePath.join(SRC, file), "utf8") }))
  .toSorted((a, b) => a.file.localeCompare(b.file));

/** The text after the call whose opening "(" is the first one at or after `from`: arguments of any depth. */
const afterCall = (text: string, from: number) => {
  let depth = 0;
  for (let index = text.indexOf("(", from); index < text.length; index++) {
    if (text[index] === "(") depth++;
    else if (text[index] === ")" && --depth === 0) return text.slice(index + 1);
  }
  throw new Error("unclosed call");
};

const filesMatching = (pattern: RegExp, options: { readonly skipAdapters?: boolean } = {}) =>
  sources
    .filter(({ file }) => !(options.skipAdapters && file.startsWith("orchestration-v2/Adapters/")))
    .filter(({ text }) => pattern.test(text))
    .map(({ file }) => file);

// The same order as `sources`, so a list of expected files compares equal however its names are cased.
const byName = (files: ReadonlyArray<string>) => files.toSorted((a, b) => a.localeCompare(b));

const read = (file: string) => {
  const source = sources.find((candidate) => candidate.file === file);
  if (source === undefined) throw new Error(`missing source ${file}`);
  return source.text;
};

describe("agent turn start paths stay behind the work gate", () => {
  it("found the server sources", () => {
    expect(sources.length).toBeGreaterThan(100);
  });

  // Services that start, steer or continue a provider turn. Only the outbox executor in
  // EffectWorker.ts (and each service's own file) may use them.
  it.each([
    [
      "ProviderTurnStartServiceV2",
      ["orchestration-v2/EffectWorker.ts", "orchestration-v2/ProviderTurnStartService.ts"],
    ],
    [
      "RunExecutionServiceV2",
      ["orchestration-v2/ProviderTurnStartService.ts", "orchestration-v2/RunExecutionService.ts"],
    ],
    [
      "ProviderTurnControlServiceV2",
      ["orchestration-v2/EffectWorker.ts", "orchestration-v2/ProviderTurnControlService.ts"],
    ],
    [
      "CheckpointRollbackServiceV2",
      ["orchestration-v2/CheckpointRollbackService.ts", "orchestration-v2/EffectWorker.ts"],
    ],
    ["OrchestrationEffectExecutorV2", ["orchestration-v2/EffectWorker.ts"]],
    ["OrchestrationEffectWorkerV2", ["orchestration-v2/EffectWorker.ts"]],
  ] as const)("only the gated outbox uses %s", (service, files) => {
    expect(filesMatching(new RegExp(`\\b${service}\\b`))).toEqual(byName(files));
  });

  // Services that hold provider sessions or adapters, outside the adapters themselves. Each file
  // was checked: it only reads, releases or shuts down sessions, reads adapter capabilities, or
  // reaches a provider only from the gated outbox executor.
  it.each([
    [
      "ProviderSessionManagerV2",
      [
        // Fork: only reads `get` and calls `releaseUnlessBusy` on the old session of a thread that
        // hands off; never starts a session or a turn.
        "fork/handoff/handoffEndWork.ts",
        // Fork: only reads `get` to see whether a running turn's session reports that it took a
        // steer; never starts a session or a turn.
        "fork/resultsJoinTurn.ts",
        // Fork: only reads `isLive`/`get` and calls `releaseUnlessBusy` on a finished delegated
        // child's idle session; never starts a session or a turn.
        "fork/stopFinishedChildren.ts",
        // Fork: only reads `isLive` of a run's session; never starts a session or a turn.
        "fork/supervise/Supervisor.ts",
        // Reads pending app requests of a live session.
        "mcpApps/McpAppRequests.ts",
        // Signs an MCP server in through a live session; never starts one.
        "mcpApps/McpSignIn.ts",
        // Compacts a copy of a live session while its admitted turn works; never starts a turn.
        "orchestration-v2/BackgroundCompactionService.ts",
        // Opens a session only from an outbox effect (rollback).
        "orchestration-v2/CheckpointRollbackService.ts",
        "orchestration-v2/EffectWorker.ts",
        // Stops and releases sessions; turns are outbox effects.
        "orchestration-v2/Orchestrator.ts",
        "orchestration-v2/ProviderSessionManager.ts",
        "orchestration-v2/ProviderTurnControlService.ts",
        "orchestration-v2/ProviderTurnStartService.ts",
        // Answers runtime requests of a running turn.
        "orchestration-v2/RuntimeRequestService.ts",
        // Releases sessions of archived or deleted threads.
        "orchestration-v2/ThreadManagementService.ts",
        // Stops sessions after a sign-out.
        "provider/ProviderAuthService.ts",
        // Shuts sessions down at exit.
        "serverRuntimeStartup.ts",
        "storageCleanup.ts",
        // Reads session state for clients.
        "ws.ts",
      ],
    ],
    [
      "ProviderAdapterRegistryV2",
      [
        // Fork: only checks that the handoff's instance is registered; the handoff send is an
        // outbox effect.
        "fork/handoff/HandoffService.ts",
        "fork/handoff/handoffOwner.ts",
        // Fork: only hands the registry to the handoff checks above; its resume is a
        // `message.dispatch` command (an outbox effect) from a scheduler sweep.
        "fork/limitResumeAccount.ts",
        // Fork: only reads the target run's turn capabilities; it moves parked steers into a run
        // that is already starting or running by `queued-message.promote-to-steer` commands.
        "fork/steerIn.ts",
        // Lists provider instances.
        "mcp/OrchestratorMcpService.ts",
        // Reads capabilities; turns are outbox effects.
        "orchestration-v2/Orchestrator.ts",
        "orchestration-v2/ProviderAdapterRegistry.ts",
        "orchestration-v2/ProviderSessionManager.ts",
        // Reads metadata to check a provider switch.
        "orchestration-v2/ProviderSwitchService.ts",
        // Opens a session only to read native history on a user's import; starts no turn.
        "project/AgentSessionImporter.ts",
      ],
    ],
  ] as const)("only known files use %s", (service, files) => {
    expect(filesMatching(new RegExp(`\\b${service}\\b`), { skipAdapters: true })).toEqual(
      byName(files),
    );
  });

  // The name, not a call: a method taken into a local or passed on still counts.
  it("only the turn services mention startTurn outside the adapters", () => {
    expect(filesMatching(/\bstartTurn\b/, { skipAdapters: true })).toEqual(
      byName([
        // Fork: wraps each session's startTurn with the MCP profile check and calls it only from
        // that wrap, so the turn still starts only through the gated turn services below.
        "fork/mcpProfileTurnCheck.ts",
        // Fork: wraps it the same way with the check for a protected project's account.
        "fork/protectedAccountCheck.ts",
        "orchestration-v2/ProviderSessionManager.ts",
        "orchestration-v2/ProviderTurnStartService.ts",
        "orchestration-v2/RunExecutionService.ts",
      ]),
    );
  });

  it("the outbox daemon claims effects only inside admission.admit", () => {
    const worker = read("orchestration-v2/EffectWorker.ts");
    const calls = [...worker.matchAll(/\bworker\s*\.(runOnce|runRecoveryOnce|drain)\b/g)];
    expect(calls.map((call) => call[1])).toEqual(["runOnce"]);
    // The claim's first step hands it to the gate, so nothing runs it outside.
    expect(afterCall(worker, calls[0]!.index)).toMatch(
      /^\s*\.pipe\(\s*\(run\) =>\s*admission\.admit\(Effect\.andThen\(Deferred\.succeed\(admitted, undefined\), run\)\),/,
    );
    expect(worker).toMatch(/admission\.register\("outbox"\)/);
  });

  it("worktree preparation for a launch runs only inside admission.admit", () => {
    const launch = read("orchestration-v2/ThreadLaunchService.ts");
    // Its only run, and its first step hands it to the gate.
    expect(launch.match(/(yield\* |\()preparation\b/g)).toEqual(["yield* preparation"]);
    expect(launch).toMatch(
      /yield\* preparation\.pipe\(\s*\(prepare\) => admission\.admit\(Effect\.andThen\(Ref\.set\(admitted, true\), prepare\)\),/,
    );
    expect(launch).toMatch(/admission\.register\("thread-launch"\)/);
  });

  // Every timed source (scheduled tasks, webhook coalescing, waits, usage-limit recovery, usage
  // refresh, the playtest sweep, the agent slot note cleanup, the usage-limit resume on the next
  // account) registers with the shared scheduler, which runs none of them when held from boot.
  it("timed sources run only through the shared scheduler, which the held gate pauses", () => {
    const scheduler = read("scheduling/Scheduler.ts");
    expect(scheduler).toMatch(/admission\.register\("scheduler"\)/);
    expect(scheduler).toMatch(/if \(admission\.heldFromBoot\)/);
    expect(filesMatching(/\bscheduler\.register\(/i).toSorted()).toEqual(
      [
        "fork/agentSlotRoutes.ts",
        // Fork: the usage-limit resume on the next account in the order.
        "fork/limitResumeAccount.ts",
        "orchestration-v2/UsageLimitRecoveryWorker.ts",
        "playtest/PlaytestLayer.ts",
        "scheduledTasks/ScheduledTaskService.ts",
        "usage/HeadlessUsageRefresher.ts",
        "waits/WaitWorker.ts",
      ].sort(),
    );
  });
});

// Fork: with a protected project here T3 starts programs only for one (fork/protectedGate.ts; agents:
// `STARTS` in fork/protectedAccountCheck.ts). This finds the files that can start one and how often
// they do. Red for your change? A start for a project asks the gate, then count it in its group.
const ROOT = NodePath.join(SRC, "../../..");
/** A way to get hold of something that starts programs. */
const STARTER =
  /\b(ProcessRunner\.ProcessRunner|ChildProcessSpawner\.ChildProcessSpawner|VcsProcess\.VcsProcess|PtyAdapter|makeSettingsProgramRunner|utilityProcess)\b|child_process"|node-pty/;
const START = new RegExp(
  [
    String.raw`\bChildProcess\.make\(`,
    String.raw`\b(NodeChildProcess|ChildProcess|childProcess)\.(spawn|spawnSync|exec|execFile|execFileSync|execSync|fork)\(`,
    String.raw`\b(processRunner|runner|processes|vcsProcess|git|vcs)(\.value)?\s*\.run\(`,
    String.raw`\b(options\.ptyAdapter|pty(\.value)?|adapter)\s*\.spawn\(`,
    String.raw`\b(run|runChecked)Program\(|\bmakeSettingsProgramRunner\(`,
    String.raw`(?<!\.)\bspawn(Sync)?\(|\bspawner(\.value)?\s*\.(spawn|string|lines|exitCode)\(`,
  ].join("|"),
  "g",
);
const GATE =
  /yield\* (startRefusal\(|projectStartRefusal\(|assertNoneProtected;|makeSettingsProgramRunner\()|^ *startRefusal\(/m;
/** Judged as a whole: a provider runs only through its instance (`STARTS`), and these speak to git hosts. */
const WHOLE_FOLDERS =
  /^(server\/(provider|orchestration-v2\/Adapters|textGeneration)|provider-[\w-]+|source-control-[\w-]+)\//;

const PROGRAM_STARTS: Readonly<Record<string, Readonly<Record<string, number>>>> = {
  // Ask the gate (`GATE`) in the file, for the folder or project of each start.
  gate: {
    "server/cli/triage.ts": 2,
    "server/fork/checkoutCleanup.ts": 2,
    "server/fork/factsCommand.ts": 1,
    "server/fork/handoff/handoffCommand.ts": 2,
    "server/playtest/PlaytestService.ts": 1,
    "server/scheduledTasks/ScheduledTaskService.ts": 1,
    "server/waits/WaitJudges.ts": 6,
    "server/workspace/TaskFolders.ts": 1,
  },
  // Terminals, whose adapter server.ts puts behind the gate.
  terminal: {
    "server/fork/protectedGate.ts": 1,
    "server/terminal/Manager.ts": 6,
    "server/terminal/NodePtyAdapter.ts": 0,
    "shared/PtyAdapter.ts": 0,
  },
  // Part of a provider's session, which the account check lets start or not.
  session: {
    "server/fork/antigravityUsage/antigravityLimits.ts": 1,
    "server/mcp/StdioMcp.ts": 2,
    "server/mcpApps/McpSignIn.ts": 0,
    "server/orchestration-v2/ProviderSessionManager.ts": 0,
    "server/orchestration-v2/RunExecutionService.ts": 0,
  },
  // A command the person set for T3's own updates. It belongs to no project.
  machine: {
    "server/cloud/autoUpdate.ts": 1,
    "server/golive/updateCommand.ts": 1,
  },
  // git, and gh and the like, which ask git about their folder. The gate in front of the spawner
  // judges each start by its repository (fork/protectedRepositories.ts), so these ask nothing. The
  // search index has no program but git: it reads the files itself.
  git: {
    "server/cli/thread.ts": 1,
    "server/fork/armedSweep/ArmedSweepLayer.ts": 1,
    "server/fork/armedSweep/prStepsRoute.ts": 2,
    "server/fork/pacingExemption.ts": 1,
    "server/fork/reviewRules/lensStartServer.ts": 2,
    "server/fork/supervise/Supervisor.ts": 1,
    "server/orchestration-v2/ThreadFind.ts": 0,
    "server/peer/handoff/HandoffGit.ts": 1,
    "server/project/AgentSessionScanner.ts": 2,
    "server/project/RepositoryIdentityResolver.ts": 4,
    "server/fork/gatedStarts.ts": 0,
    "server/fork/protectedRepositories.ts": 0,
    "server/project/worktreeContainer.ts": 1,
    "server/sourceControl/ServerSourceControlHost.ts": 0,
    "server/sourceControl/SourceControlDiscovery.ts": 0,
    "server/vcs/GitVcsDriver.ts": 4,
    "server/vcs/GitVcsDriverCore.ts": 2,
    "server/vcs/VcsProcess.ts": 3,
    "server/vcs/worktreeRemoval.ts": 2,
    "server/workspace/WorkspaceEntries.ts": 6,
    "server/workspace/WorkspaceFileSystem.ts": 0,
    "server/workspace/WorkspaceSearchIndex.ts": 5,
  },
  // T3's own programs and questions to the system (ports, processes, drives), none in a project's
  // folder, and what the person opens with a click: an editor or file manager gets the folder's path.
  own: {
    "desktop/app/DesktopCliCommand.ts": 4,
    "desktop/app/DesktopClockFormat.ts": 2,
    "desktop/app/DesktopLinuxUrlHandler.ts": 6,
    "desktop/app/DesktopManagedPolicy.ts": 0,
    "desktop/app/DesktopPreReadyPlatform.ts": 1,
    "desktop/app/DesktopPrimaryPaste.ts": 5,
    "desktop/backend/DesktopBackendConfiguration.ts": 0,
    "desktop/backend/DesktopBackendManager.ts": 2,
    "desktop/backend/DesktopBackendPool.ts": 0,
    "desktop/backend/DesktopBackendRecovery.ts": 0,
    "desktop/backend/DesktopBackendRecoveryProcess.ts": 1,
    "desktop/backend/DesktopHomeOwner.ts": 0,
    "desktop/backend/DesktopServerExposure.ts": 0,
    "desktop/backend/tailscaleEndpointProvider.ts": 0,
    "desktop/electron/ElectronUpdater.ts": 1,
    "desktop/electron/forkMacSafeStorage.ts": 2,
    "desktop/permissions/MacSettingsWindow.ts": 1,
    "desktop/preview/BrowserImport/BrowserImport.ts": 0,
    "desktop/preview/BrowserImport/ChromiumCookies.ts": 0,
    "desktop/preview/BrowserImport/ChromiumKeys.ts": 4,
    "desktop/preview/BrowserImport/Sources.ts": 2,
    "desktop/preview/LoopbackTunnel.ts": 2,
    "desktop/shell/DesktopShellEnvironment.ts": 2,
    "desktop/snapShot/ActiveWindow.ts": 1,
    "desktop/snapShot/CaptureShortcutConfig.ts": 0,
    "desktop/snapShot/GlobalShiftShortcutProcess.ts": 1,
    "desktop/snapShot/HyprlandSnapShot.ts": 1,
    "desktop/snapShot/KdeSnapShot.ts": 1,
    "desktop/snapShot/MacModifierPairShortcutProcess.ts": 1,
    "desktop/snapShot/MacSnapShot.ts": 1,
    "desktop/snapShot/NativeCaptureFeedback.ts": 1,
    "desktop/snapShot/RegionSnapShot.ts": 1,
    "desktop/snapShot/SnapShotAccessibilityProcess.ts": 1,
    "desktop/speech/AppleSpeech.ts": 2,
    "desktop/ssh/DesktopSshEnvironment.ts": 0,
    "desktop/window/WslImagePaste.ts": 1,
    "desktop/wsl/DesktopWslEnvironment.ts": 13,
    "secret-provider-core/server/driver.ts": 0,
    "secret-provider-onepassword/server/driver.ts": 1,
    "server/assets/NativeAppIconResolver.ts": 2,
    "server/background/KeepAwake.ts": 2,
    "server/cli/automaticPort.ts": 1,
    "server/cli/browser.ts": 8,
    "server/cli/connect.ts": 0,
    "server/cli/forkWindowsHost.ts": 1,
    "server/cli/install.ts": 2,
    "server/cli/uninstall.ts": 1,
    "server/cli/update.ts": 2,
    "server/cloud/bootService.ts": 9,
    "server/cloud/ConnectReachability.ts": 0,
    "server/cloud/forkWindowsService.ts": 4,
    "server/cloud/ManagedEndpointRuntime.ts": 2,
    "server/cloud/npmRelease.ts": 1,
    "server/cloud/pinnedRuntime.ts": 2,
    "server/cloud/RelayClientLedger.ts": 2,
    "server/cloud/selfUpdate.ts": 0,
    "server/cloud/serviceLauncherClient.ts": 2,
    "server/cloud/servicePreflight.ts": 1,
    "server/cloud/serviceProtection.ts": 3,
    "server/device/DeviceService.ts": 2,
    "server/device/DeviceToolchain.ts": 2,
    "server/device/deviceToolMaintenance.ts": 1,
    "server/device/LocalDeviceHost.ts": 7,
    "server/device/SimlockDeviceHost.ts": 1,
    "server/device/SshDeviceHost.ts": 2,
    "server/environment/DirectEndpoints.ts": 0,
    "server/environment/RemoteOpenTargets.ts": 1,
    "server/environment/ServerEnvironmentLabel.ts": 1,
    "server/environment/ServerEnvironmentMachine.ts": 1,
    "server/fork/protectedSystem.ts": 2,
    "server/hostTools/hostNamed.ts": 0,
    "server/htmlRender/headlessChrome.ts": 2,
    "server/htmlRender/HtmlRender.ts": 0,
    "server/noCopyOnWrite.ts": 1,
    "server/os-jank.ts": 2,
    "server/peer/PeerNameLookup.ts": 1,
    "server/persistence/Migrations.ts": 3,
    "server/preview/PortScanner.ts": 5,
    "server/preview/PreviewBrowserHost.ts": 2,
    "server/preview/ServerBrowser.ts": 0,
    "server/process/agentScope.ts": 2,
    "server/process/externalLauncher.ts": 14,
    "server/process/launchedChild.ts": 3,
    "server/process/NonBlockingSpawner.ts": 3,
    "server/process/ProcessLauncher.ts": 0,
    "server/process/SpawnWorker.ts": 1,
    "server/process/windowsProcessEnvironment.ts": 1,
    "server/process/windowsShellOpen.ts": 1,
    "server/process/windowsTcpListeners.ts": 1,
    "server/process/windowsVerbatimSpawn.ts": 2,
    "server/processRunner.ts": 3,
    "server/resourceTelemetry/HostResources.ts": 6,
    "server/resourceTelemetry/NativeTelemetryClient.ts": 2,
    "server/serverOwnership.ts": 2,
    "server/serviceLauncher.ts": 7,
    "server/slots/KitFacts.ts": 2,
    "server/speech/LocalSpeechSynthesis.ts": 2,
    "server/speech/localSynthesisWorker.ts": 1,
    "server/speech/native.ts": 2,
    "server/workspace/hostDrivePath.ts": 2,
    "shared/capacityReadings.ts": 1,
    "shared/editor.ts": 2,
    "shared/envTrampoline.ts": 1,
    "shared/m4a.ts": 2,
    "shared/managedPolicyFile.ts": 2,
    "shared/relayClient.ts": 4,
    "shared/shell.ts": 2,
    "ssh/auth.ts": 2,
    "ssh/command.ts": 2,
    "ssh/tunnel.ts": 2,
    "tailscale/tailscale.ts": 4,
  },
};

/** The text without its comments, which may name a start. */
const code = (text: string) => text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");

const programStarts = () => {
  const packages = NodeFS.readdirSync(NodePath.join(ROOT, "packages"));
  const found: Record<string, number> = {};
  for (const name of ["server", "desktop", ...packages]) {
    const folder = NodePath.join(ROOT, packages.includes(name) ? "packages" : "apps", name, "src");
    if (!NodeFS.existsSync(folder)) continue;
    for (const entry of NodeFS.readdirSync(folder, { recursive: true }) as string[]) {
      const file = entry.split(NodePath.sep).join("/");
      const key = `${name}/${file}`;
      if (!/(?<!TestHarness)\.tsx?$/.test(file) || isTestSupport(file) || WHOLE_FOLDERS.test(key))
        continue;
      const text = code(NodeFS.readFileSync(NodePath.join(folder, entry), "utf8"));
      const starts = text.match(START)?.length ?? 0;
      if (starts > 0 || STARTER.test(text)) found[key] = starts;
    }
  }
  return found;
};

describe("programs start only for a protected project once one is recorded", () => {
  it("every place that starts a program is judged", () => {
    expect(programStarts()).toEqual(Object.assign({}, ...Object.values(PROGRAM_STARTS)));
  });

  it("the places that start one for a project ask the gate", () => {
    for (const key of Object.keys(PROGRAM_STARTS.gate!)) {
      expect(code(read(key.replace("server/", ""))), key).toMatch(GATE);
    }
    // These two prepare a worktree for a thread: git and the project's setup follow.
    for (const file of [
      "orchestration-v2/ThreadLaunchService.ts",
      "workspace/restoreMissingWorktree.ts",
    ]) {
      expect(read(file)).toMatch(/yield\* assertProjectStarts\(/);
    }
    // Terminals get the gated adapter; the other layer is the sign-in of a provider.
    const server = read("server.ts");
    expect(server).toMatch(
      /Layer\.provide\(ForkLayers\.gatedPty[\s\S]{0,80}\s+Layer\.provide\(layerPtyAdapter\),/,
    );
    expect(server.match(/\blayerPtyAdapter\b/g)).toHaveLength(3);
  });

  it("git starts only through the spawner that has the gate", () => {
    // Wherever server.ts has the server's launcher, the gate is in front of it.
    const server = read("server.ts");
    expect(server.match(/\bProcessLauncher\.layerServer\b/g)).toHaveLength(3);
    for (const both of [
      /ProcessLauncher\.layerServer\.pipe\(Layer\.provideMerge\(layer\)\),\s+\(layer\) => ForkLayers\.gatedStarts\.pipe\(Layer\.provideMerge\(layer\)\),/,
      /Layer\.provideMerge\(ForkLayers\.gatedStarts\),[^\n]*\s+Layer\.provideMerge\(ProcessLauncher\.layerServer\),/,
      /Layer\.provide\(ForkLayers\.gatedStarts\),[^\n]*\s+Layer\.provide\(ProcessLauncher\.layerServer\./,
    ]) {
      expect(server).toMatch(both);
    }
    // The commands that read git in a process of their own.
    for (const file of ["cli/thread.ts", "cli/project.ts"]) {
      expect(read(file)).toMatch(/GatedStarts\.(withCliGate|layerCli\)), \/\/ Fork/);
    }
    // The cleanup of old worktrees and checkpoints passes over them, or each would be a warning.
    expect(
      read("storageCleanup.ts").match(/if \(yield\* startRefusal\(.*\)\) continue;/g),
    ).toHaveLength(2);
    // Node's own way to start a program would go past it.
    for (const key of Object.keys(PROGRAM_STARTS.git!)) {
      expect(code(read(key.replace("server/", ""))), key).not.toMatch(/child_process"/);
    }
  });
});

// A held boot must prove the flag reached the gate every consumer uses, and fail closed if not.
// From the design review of the first version, where removing the pass-through left every test
// green; holdWork.boot.test.ts boots the real server for the same reason.
describe("hold-work boot is fail-closed", () => {
  it("the scheduler is a registered consumer of the shared gate", () => {
    expect(WORK_ADMISSION_CONSUMERS as ReadonlyArray<string>).toContain("scheduler");
  });

  it("a held boot checks that every consumer uses the held gate before serving", () => {
    const boot = read("server.ts") + read("serverRuntimeStartup.ts");
    expect(boot).toMatch(/(holdWork|heldFromBoot)[\s\S]{0,600}missingConsumers/);
    // Before activation: the check fails startup, which aborts activation, so nothing parked runs.
    const startup = read("serverRuntimeStartup.ts");
    const check = startup.indexOf('runStartupPhase("hold-work.check"');
    expect(check).toBeGreaterThan(-1);
    expect(check).toBeLessThan(startup.indexOf("options?.activate"));
    // The outbox registers before activation too, with the gate its daemon admits through.
    expect(startup).toMatch(/EffectWorker\.prepareDaemon\b/);
  });
});
