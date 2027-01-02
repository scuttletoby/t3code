import * as Console from "effect/Console";
import { networkHelp } from "./forkBootMode.ts";
export { hostFlag } from "./forkBootMode.ts";
import type * as Boot from "../cloud/bootService.ts";
import * as ServerConfig from "../config.ts";
import type { waitForReachability } from "./connect.ts";
import packageJson from "../../package.json" with { type: "json" };
import { compareExactServiceVersions } from "../cloud/serviceProtocol.ts";
import * as NodeWS from "@effect/platform-node/NodeWS";
import {
  AuthOrchestrationReadScope,
  ORCHESTRATION_PROTOCOL_QUERY_PARAM,
  ORCHESTRATION_PROTOCOL_VERSION,
  WS_METHODS,
  WsRpcGroup,
} from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { isLocalLoopbackHost } from "@t3tools/shared/hostClassification";
import * as RelayClient from "@t3tools/shared/relayClient";
import { windowsPowerShellPath } from "@t3tools/shared/windowsSystem";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schedule from "effect/Schedule";
import * as CliError from "effect/cli/CliError";
import { RpcClient, RpcSerialization } from "effect/rpc";
import * as Socket from "effect/socket/Socket";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as CliTokenManager from "../cloud/CliTokenManager.ts";
import { RELAY_ENVIRONMENT_CREDENTIAL_SECRET } from "../cloud/config.ts";
import * as ProcessRunner from "../processRunner.ts";
import { readLiveServerRuntimeState } from "../serverRuntimeState.ts";

const hostError = (userMessage: string) =>
  new CliError.UserError({ cause: "always-on", userMessage });
const inspect = Effect.fn("cli.windowsHost.inspect")(function* (script: string) {
  const runner = yield* ProcessRunner.make();
  const result = yield* runner
    .run({
      command: windowsPowerShellPath(yield* HostProcess.Environment),
      args: [
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "$ErrorActionPreference='Stop'; " + script,
      ],
      timeout: Duration.seconds(30),
    })
    .pipe(Effect.orElseSucceed(() => null));
  return result?.code ?? -1;
});

const checkWindowsHost = Effect.fn("cli.windowsHost.check")(function* () {
  if (!(yield* HostProcess.isWindows))
    return yield* hostError(
      "--always-on requires Windows Task Scheduler. Run this command on your Windows host.",
    );
  const code = yield* inspect(String.raw`
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    if ($id.IsSystem -or $id.Name -ne "$env:USERDOMAIN\$env:USERNAME" -or !(New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {exit 2}
    try {
      $git = Get-Command git.exe -CommandType Application -ErrorAction Stop
      $version = & $git.Source --version
      if ($LASTEXITCODE -ne 0 -or "$version" -notmatch '^git version \d+\.\d+') {exit 3}
    } catch {exit 3}
    if ((Get-Service Schedule).Status -ne 'Running') {exit 4}
    foreach ($t in Get-ScheduledTask) {
      foreach ($a in $t.Actions) {
        if ($a.Execute -match '(^|[\\/])t3(\.exe|\.cmd)?"?$' -and $a.Arguments -match '^\s*"?serve\b') { exit 5 }
      }
    }
    exit 0`);
  if (code === 2)
    return yield* hostError(
      "Open PowerShell as administrator with your own Windows account and run the same command again. Do not switch accounts.",
    );
  if (code === 3)
    return yield* hostError(
      "Install Git for Windows from https://git-scm.com/download/win with Git on PATH. Reopen PowerShell and run the same command again.",
    );
  if (code === 5)
    return yield* hostError(
      "An existing scheduled task runs t3 serve. Check its data folder and stop and remove that task before retrying with the same --base-dir.",
    );
  if (code !== 0)
    return yield* hostError(
      "Cannot check Task Scheduler. Start the Task Scheduler service and ask your administrator to allow PowerShell and Log on as a batch job for this account.",
    );
});

const canResumeLink = Effect.gen(function* () {
  const tokens = yield* CliTokenManager.CloudCliTokenManager;
  const secrets = yield* ServerSecretStore.ServerSecretStore;
  const relay = yield* RelayClient.RelayClient;
  return (
    ((yield* tokens.hasCredential) ||
      Option.isSome(yield* secrets.get(RELAY_ENVIRONMENT_CREDENTIAL_SECRET))) &&
    (yield* relay.resolve).status === "available"
  );
});

const checkHostProvider = Effect.fn("cli.windowsHost.provider")(function* (runtimePath: string) {
  const state = yield* readLiveServerRuntimeState(runtimePath);
  if (
    Option.isNone(state) ||
    !state.value.serviceManaged ||
    (yield* inspect(`if ((Get-Process -Id ${state.value.pid}).SessionId -ne 0) {exit 2}`)) !== 0
  )
    return yield* hostError(
      "The background server did not start in session 0. Stop any foreground T3 server using this home, check t3 service status and retry.",
    );
  const url = new URL("/ws", state.value.origin);
  if (!isLocalLoopbackHost(url.hostname))
    return yield* hostError(
      "The service is not on loopback. Check the host setting in service.env and retry.",
    );
  url.searchParams.set(ORCHESTRATION_PROTOCOL_QUERY_PARAM, String(ORCHESTRATION_PROTOCOL_VERSION));
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  const auth = yield* EnvironmentAuth.EnvironmentAuth;
  yield* Effect.acquireUseRelease(
    auth.issueSession({
      scopes: [AuthOrchestrationReadScope],
      subject: "cli",
      label: "Windows host setup",
      ttl: Duration.minutes(1),
    }),
    (session) =>
      Effect.gen(function* () {
        const client = yield* RpcClient.make(WsRpcGroup);
        const ready = client[WS_METHODS.serverGetConfig]({}).pipe(
          Effect.map((config) =>
            config.providers.some(
              (p) =>
                p.enabled &&
                p.installed &&
                p.status !== "error" &&
                p.status !== "disabled" &&
                p.auth.status === "authenticated",
            ),
          ),
        );
        return yield* ready.pipe(
          Effect.repeat({ while: (ok) => !ok, times: 5, schedule: Schedule.spaced("2 seconds") }),
        );
      }).pipe(
        Effect.scoped,
        Effect.provide(
          RpcClient.layerProtocolSocket().pipe(
            Layer.provide(
              Socket.layerWebSocket(url.toString(), {
                headers: { authorization: `Bearer ${session.token}` },
              }).pipe(Layer.provide(NodeWS.layerWebSocketConstructor)),
            ),
            Layer.provide(RpcSerialization.layerJson),
          ),
        ),
        Effect.timeout("25 seconds"),
      ),
    (session) => auth.revokeSession(session.sessionId).pipe(Effect.ignore),
  ).pipe(
    Effect.mapError(() =>
      hostError(
        "Could not read the running service's provider status. Check Settings → Providers on this server and retry.",
      ),
    ),
    Effect.filterOrFail(Boolean, () =>
      hostError(
        "The service has no signed-in coding provider. In Settings → Providers on this server, install and sign in to one provider, then run the same command again.",
      ),
    ),
  );
});

type Service = Boot.BootService["Service"];
export const hostChecks = (reach: typeof waitForReachability) => ({
  check: checkWindowsHost,
  canResume: canResumeLink,
  reach,
  provider: checkHostProvider,
});
export type HostChecks = ReturnType<typeof hostChecks>;
export const explainPublishing = Console.log(
  "Publish this environment through T3 Connect. Open the sign-in page on a trusted device.",
);

export const prepareHost = Effect.fn("cli.windowsHost.prepare")(function* <
  A extends { readonly connect: Option.Option<boolean>; readonly lan: Option.Option<boolean> },
>(
  flags: A,
  before: {
    readonly service: Boot.BootServiceStatus;
    readonly host: string | undefined;
    readonly connect: boolean | null;
  },
  checks: HostChecks,
) {
  if (Option.contains(flags.connect, false) || Option.contains(flags.lan, true))
    return yield* hostError(
      "--always-on uses T3 Connect and loopback. Remove --no-connect or --lan and retry.",
    );
  if (before.connect === null)
    return yield* hostError(
      "T3 Connect is unavailable in this build. Download the latest standalone Windows ZIP and retry.",
    );
  if (!before.service.supported)
    return yield* hostError("Enable Windows Task Scheduler and retry as your own account.");
  if (before.host !== undefined && !["localhost", "127.0.0.1", "::1"].includes(before.host))
    return yield* hostError(
      "Remove the T3CODE_HOST override in service.env before using --always-on. This host only needs loopback.",
    );
  const version = before.service.installedVersion;
  if (
    !before.service.alwaysOn &&
    version &&
    compareExactServiceVersions(version, packageJson.version) > 0
  )
    return yield* hostError(
      "Run this command from the latest Windows ZIP to change the newer installed service.",
    );
  yield* checks.check();
  return { ...flags, connect: Option.some(true), lan: Option.some(false), headless: true };
});
export const failSetup = <E, R>(restore: Effect.Effect<void, E, R>, message: string) =>
  restore.pipe(Effect.andThen(Effect.fail(hostError(message))));
export const verifyHost = Effect.fn("cli.windowsHost.verify")(function* (
  service: Service,
  checks: HostChecks,
) {
  if ((yield* checks.reach()) === false) return yield* Console.error(networkHelp);
  const status = yield* service.status;
  if (!status.alwaysOn || status.problems?.length)
    return yield* hostError(
      "The boot task needs repair. Run t3 service status and retry as administrator.",
    );
  yield* checks.provider((yield* ServerConfig.ServerConfig).serverRuntimeStatePath);
  yield* Console.log(
    "✓ Windows runs T3 while signed out. A coding provider is signed in. Sign in with the same account on your other devices.",
  );
});
