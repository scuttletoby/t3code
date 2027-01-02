// oxlint-disable effecttsgo/node-builtin-import -- Reads the server sources to find every way out.
/**
 * Fork: every way out of this server, found in its source and placed: what it does while a
 * protected project is recorded. A new file that reaches the network, takes somebody in or answers
 * a route is in no list and turns this red: decide what it does with a record, then place it.
 */
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";

import { describe, expect, it } from "vite-plus/test";

const SRC = NodePath.join(import.meta.dirname, "..");

const isTestSupport = (file: string) =>
  /\.(test|testkit|cases)\.ts$|(^|\/)(testkit|testUtils|testing|orchestration-v2\/story)\//.test(
    file,
  );

const sources: ReadonlyMap<string, string> = new Map(
  (NodeFS.readdirSync(SRC, { recursive: true }) as Array<string>)
    .map((file) => file.split(NodePath.sep).join("/"))
    .filter((file) => file.endsWith(".ts") && !isTestSupport(file))
    .map((file) => [file, NodeFS.readFileSync(NodePath.join(SRC, file), "utf8")]),
);

const filesWith = (pattern: RegExp) =>
  [...sources].flatMap(([file, text]) => (pattern.test(text) ? [file] : [])).toSorted();

const read = (file: string) => {
  const text = sources.get(file);
  if (text === undefined) throw new Error(`missing source ${file}`);
  return text;
};

/** Says which file is new and which is gone, by name. */
const expectPlaced = (found: ReadonlyArray<string>, placed: ReadonlyArray<string>) => {
  expect(
    found.filter((file) => !placed.includes(file)),
    "a new way out: what does it do with a protected project?",
  ).toEqual([]);
  expect(
    placed.filter((file) => !found.includes(file)),
    "placed here, and no longer a way out",
  ).toEqual([]);
  expect(placed.length).toBe(new Set(placed).size);
};

const NETWORK =
  /\bHttpClient\b|\bFetchHttpClient\b|globalThis\.fetch|(?<![.\w])fetch\(|new WebSocket\b|\bNode(Http|Https|Http2|Net|Tls|Dgram)\b|\bundici\b/;

const LINK = /\blinks\s*\.resolve\(/;

/**
 * Closed with a record, each with the code in it that closes it. What a person reads then is
 * tested where that code is (protectedOutside, protectedDevices, protectedAccount, handoffAlert).
 */
const CLOSED: Readonly<Record<string, RegExp>> = {
  // Another machine: no link resolves, made before or not.
  "peer/PeerLinks.ts":
    /"PeerLinks\.resolve"\)\(\s*function\* \([^)]*\) \{\s*if \(disabled !== undefined\)/,
  "peer/PeerClientPairing.ts": /if \(links\.disabled !== undefined\)/,
  "peer/PeerMcpClient.ts": LINK,
  "peer/PeerThreadRelay.ts": /if \(links\.disabled !== undefined\)/,
  "peer/handoff/ThreadHandoff.ts": /= movesRefusedHere\(/,
  "fork/linkedAttachmentUpload.ts": LINK,
  "fork/machineRoom.ts": LINK,
  "fork/promptIndex.ts": LINK,
  "fork/remoteMcpProfile.ts": LINK,
  "fork/remoteTaskPrompts.ts": LINK,
  "fork/promptMirror.ts": /RemoteTaskPrompts\.makeReader\(links\.value,/,
  "fork/remoteTaskPromptWakes.ts": /RemoteTaskPrompts\.makeReader\(/,
  "fork/fillerDelegate.ts": /MachineRoom\.askLinked\(links,/,
  // The relay gets no names, and usage events and the voice over the internet are off.
  "relay/AgentAwarenessRelay.ts":
    /nameless = yield\* withoutNames\(\{ threads, projects \}\);[^;]*if \(nameless !== undefined\) return yield\* makeWithSource\(nameless\);/,
  "telemetry/AnalyticsService.ts": /ManagedPolicy\.deniedBy\([^)]*, "telemetry"\)/,
  "speech/CloudSpeech.ts": /\bnoCloudVoice\(/,
};

/** Sends only for the files named here, which ask first. A new user of one turns this red. */
const SENDS_FOR: Readonly<Record<string, ReadonlyArray<string>>> = {
  "peer/PeerNameLookup.ts": ["peer/PeerLinks.ts"],
  "fork/peerLinkRevokeCheck.ts": ["peer/PeerClientPairing.ts", "peer/PeerThreadRelay.ts"],
  // An outside agent's event webhooks live and end with its session, and none gets in.
  "mcp/McpWebhookTransport.ts": ["mcp/McpHttpServer.ts"],
  // `TextGeneration` asks which account may have a text (fork/protectedText.ts). The socket lists
  // the models a person can pick and sends no text.
  "textGeneration/TextGenerators.ts": ["textGeneration/TextGeneration.ts", "ws.ts"],
  "textGeneration/textGeneratorDrivers.ts": ["textGeneration/TextGenerators.ts"],
};

const OPEN = {
  /** The person's own approved devices, and this server's answers to them. */
  ownDevices: [
    "auth/utils.ts",
    "device/DeviceHubProxy.ts",
    "environment/DirectEndpoints.ts",
    "http.ts",
    "httpResponseErrorGuard.ts",
    "preview/PreviewTunnel.ts",
    "server.ts",
    "startupAccess.ts",
  ],
  /** T3 Connect's own traffic: keys, the tunnel and its state. No project, thread or model in it. */
  connect: [
    "cli/connect.ts",
    "cloud/CliTokenManager.ts",
    "cloud/CloudLink.ts",
    "cloud/ConnectReachability.ts",
    "cloud/HostEnrollment.ts",
    "cloud/ManagedEndpointRuntime.ts",
    "cloud/managedTunnelStartup.ts",
    "relay/relayEnvironmentClient.ts",
  ],
  /** The provider of the picked account; no other account starts (fork/protectedAccount.ts). */
  pickedAccount: [
    "cli/managedChatGptToken.ts",
    "orchestration-v2/Adapters/CodexAdapter.ts",
    "provider/acp/AntigravityAcpSupport.ts",
    "provider/antigravityCallback.ts",
    "provider/claudeResetCredits.ts",
    "provider/CodexChatGptAuth.ts",
    "provider/CodexChatGptModels.ts",
    "provider/CodexManagedTokenBroker.ts",
    "provider/CodexManagedTokenProtocol.ts",
    "provider/Drivers/ClaudeDriver.ts",
    "provider/Drivers/CodexDriver.ts",
    "provider/Drivers/CodexManagedProvider.ts",
    "usage/cliproxyApi.ts",
    "usage/UsageLimitSources.ts",
    "usage/UsageService.ts",
  ],
  /** Gets a program, a model or a version number. Asks with nothing of a project. */
  downloads: [
    "cli/update.ts",
    "cloud/autoUpdate.ts",
    "cloud/bootService.ts",
    "cloud/npmRelease.ts",
    "cloud/pinnedRuntime.ts",
    "cloud/selfUpdate.ts",
    "provider/AntigravityInstallation.ts",
    "provider/CodexInstallation.ts",
    "provider/Drivers/ClaudeMaintenance.ts",
    "provider/ModelManifest.ts",
    "provider/providerMaintenanceRunner.ts",
    "speech/cleanup/CleanupTagger.ts",
    "speech/SpeechModelStore.ts",
  ],
  /** Talks only to this computer: loopback, a pipe, or it passes a client on. */
  thisComputer: [
    "binCli.ts",
    "bootstrap.ts",
    "cli/app.ts",
    "cli/forkBootMode.ts",
    "cli/pair.ts",
    "cli/project.ts",
    "cli/runningServer.ts",
    "cli/sshHelper.ts",
    "cli/usage.ts",
    "device/LocalDeviceHost.ts",
    "fork/activityProbe.ts",
    "fork/forkFeatures.ts",
    "golive/activityProbeRead.ts",
    "htmlRender/publicProxy.ts",
    "loopbackClaim.ts",
    "outboundHttp.ts",
    "preview/DesktopBrowserChannel.ts",
    "preview/PortScanner.ts",
    "preview/PreviewBrowser.ts",
    "resourceTelemetry/DesktopTelemetryReceiver.ts",
    "terminal/NodePtyAdapter.ts",
  ],
  /**
   * Goes where the person set it up to go: tools, device hosts, a trace address, the Git host. The
   * design closes none of these; the screens have to tell.
   */
  setUpByThePerson: [
    "device/AgentDeviceTarget.ts",
    "device/DeviceHubOperations.ts",
    "device/DeviceService.ts",
    "device/EasDeviceHost.ts",
    "device/ExpoApi.ts",
    "device/localSshDeviceHost.ts",
    "device/SimlockDeviceHost.ts",
    "device/SshDeviceHost.ts",
    "mcp/McpClientOAuth.ts",
    "mcp/McpGatewayHttp.ts",
    "mcp/McpServerIcons.ts",
    "mcp/mcpUpstreamDestination.ts",
    "observability/OtlpEndpointCheck.ts",
    "observability/OtlpExportFailures.ts",
    "pullRequest/PullRequestReviewGuideService.ts",
    "speech/OpenRouterSignIn.ts",
  ],
} as const;

describe("every way out of a computer with a protected project", () => {
  it("found the server sources", () => {
    expect(sources.size).toBeGreaterThan(500);
  });

  it("is placed, when it reaches the network", () => {
    expectPlaced(filesWith(NETWORK), [
      ...Object.keys(CLOSED),
      ...Object.keys(SENDS_FOR),
      ...Object.values(OPEN).flat(),
    ]);
  });

  it.each(Object.entries(CLOSED))("%s still has what closes it", (file, closing) => {
    expect(read(file)).toMatch(closing);
  });

  it.each(Object.entries(SENDS_FOR))("%s still sends only for who asks first", (file, users) => {
    const name = file.slice(file.lastIndexOf("/") + 1).replaceAll(".", "\\.");
    expectPlaced(filesWith(new RegExp(`from "[^"]*/${name}"`)), users);
  });

  // All of them let in who has signed in; nobody else. Who signs in is the next test.
  it("is placed, when it answers a route", () => {
    expectPlaced(filesWith(/\bHttpRouter\.(add|use)\(|\bHttpApiBuilder\.(group|layer)\(/), [
      // The person's devices, with a session of theirs.
      "auth/http.ts",
      "cloud/http.ts",
      "device/DeviceHubProxy.ts",
      "http.ts",
      "orchestration-v2/http.ts",
      "preview/http.ts",
      "preview/PreviewTunnel.ts",
      "preview/ServerBrowserStream.ts",
      "project/http.ts",
      "pullRequest/http.ts",
      "server.ts",
      "speech/http.ts",
      "speech/stream.ts",
      "speech/synthesisStreams.ts",
      "ws.ts",
      // Local programs of this account.
      "cloud/CliTokenManager.ts",
      "fork/activityProbe.ts",
      "fork/armedSweep/prStepsRoute.ts",
      "fork/fillerDelegate.ts",
      "fork/guardApprovals/guardApprovalsRoutes.ts",
      "fork/handoff/handoffRoutes.ts",
      "fork/machineDrain.ts",
      "fork/needsYou/needsYouRoutes.ts",
      "fork/promptMirror.ts",
      "fork/roleQuestionRoutes.ts",
      "fork/updateBarrier.ts",
      "mcp/McpGatewayHttp.ts",
      "playtest/playtestRoutes.ts",
      // Outside agents and other machines: `authenticateMcpClient` turns them away.
      "auth/mcpOAuthHttp.ts",
      "fork/forkFeatures.ts",
      "fork/machineRoom.ts",
      "fork/promptIndex.ts",
      "fork/remoteTaskPrompts.ts",
      "peer/http.ts",
      "peer/linkThreadHttp.ts",
      // Guests: the locked setting. Webhooks: the closed limit.
      "guest/http.ts",
      "scheduledTasks/webhookRoute.ts",
    ]);
    expect(read("scheduledTasks/webhookRoute.ts")).toMatch(
      /deniedBy\(managedPolicy, "webhookTasks"\)/,
    );
    expect(read("guest/GuestShareService.ts")).toMatch(/settings\.guestSharingEnabled/);
  });

  it("asks who it is before a code or a socket lets a device in", () => {
    // Every file that turns a code into a session.
    expectPlaced(
      filesWith(
        /\b(exchangeBootstrapCredentialForAccessToken|createBrowserSession|consumeMcpApprovalCode)\b/,
      ),
      ["auth/EnvironmentAuth.ts", "auth/http.ts", "auth/McpOAuth.ts"],
    );
    const routes = read("auth/http.ts");
    for (const call of ["createBrowserSession(", "exchangeBootstrapCredentialForAccessToken("]) {
      const before = routes.slice(0, routes.indexOf(`serverAuth.${call}`));
      expect(before.slice(before.lastIndexOf("function* (args)")), call).toContain(
        "yield* refuseDevice(request,",
      );
      expect(routes.split(`serverAuth.${call}`).length, call).toBe(2);
    }
    expect(read("auth/McpOAuth.ts")).toMatch(/outsideRefusal\(serverSettings, "outside agents"\)/);
    // Sessions made without a code are this computer's own command line.
    expectPlaced(filesWith(/\.issueSession\(|\bissueMcpClientSession\b|\bsessions\s*\.issue\(/), [
      "auth/EnvironmentAuth.ts",
      "auth/McpOAuth.ts",
      "cli/auth.ts",
      "cli/forkThreadSession.ts",
      "cli/forkWindowsHost.ts",
      "cli/runningServer.ts",
      "cli/thread.ts",
      "cli/usage.ts",
      "cloud/forkConnectOwner.ts",
    ]);
    const auth = read("auth/EnvironmentAuth.ts");
    // The app's socket, asked before anything is served on it.
    expectPlaced(filesWith(/authenticateWebSocketUpgrade\(request, "rpc"\)/), ["ws.ts"]);
    expect(read("ws.ts")).toMatch(
      /authenticateWebSocketUpgrade\(request, "rpc"\)\.pipe\((?:(?!const )[^])*yield\* refuseSocket\(request, session\);/,
    );
    expect(auth).toMatch(/ProtectedOutside\.turnAwayOutsider\(managedPolicy, client\)/);
  });

  it("gives the relay nothing but what has no name in it", () => {
    expectPlaced(filesWith(/\bRelayApi\b/), [
      "relay/AgentAwarenessRelay.ts",
      "relay/relayEnvironmentClient.ts",
    ]);
    expectPlaced(filesWith(/\.publishAgentActivity\(/), ["relay/AgentAwarenessRelay.ts"]);
    // The other user only asks whether the relay would show a thread, with made-up names.
    expectPlaced(filesWith(/\bprojectThreadAwareness\w*\(/), [
      "fork/handoff/handoffRelayView.ts",
      "relay/AgentAwarenessRelay.ts",
    ]);
  });

  it("asks before a thread moves or a project is copied", () => {
    const moves = read("peer/handoff/ThreadHandoff.ts");
    for (const step of ["propose", "start"]) {
      expect(moves, step).toMatch(
        new RegExp(
          `"ThreadHandoff\\.${step}"\\)\\(\\s*function\\* \\([^)]*\\) \\{\\s*yield\\* refuseMoves;`,
        ),
      );
    }
    expectPlaced(filesWith(/\.listIgnoredFiles\(/), ["ws.ts"]);
    expect(read("ws.ts")).toMatch(/unlessCopyRefused\(serverSettings, input\)/);
  });
});
