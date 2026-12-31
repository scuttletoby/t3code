import * as Context from "effect/Context";
import * as Option from "effect/Option";
import type * as FileSystem from "effect/FileSystem";
import type * as PlatformError from "effect/PlatformError";
import {
  BootServiceCommandError,
  BootServiceInstallError,
  type BootServiceManager,
  type BootServicePlan,
  type WindowsSession,
  type renderBootServiceTask,
} from "./bootService.ts";
import type * as ProcessRunner from "../processRunner.ts";
import { serviceUnitBaseDirOf } from "./serviceProtocol.ts";
import { publishServiceLauncher, serviceLauncherDir } from "../serviceLauncher.ts";
import type * as Path from "effect/Path";
import * as Effect from "effect/Effect";
import { ChildProcess, ChildProcessSpawner } from "effect/process";

export const passwordTask = (xml: string) => xml.includes("<LogonType>Password</LogonType>");

const matchesBootTask = Effect.fn("windows.boot.matches")(function* (
  registered: string,
  unit: string,
  session: WindowsSession,
  runner: Windows["runner"],
) {
  if (!passwordTask(registered)) return false;
  const principal = /<UserId>([^<]*)<\/UserId>/.exec(registered)?.[1];
  // Task Scheduler exports SIDs even when given DOMAIN\user.
  if (principal?.startsWith("S-")) {
    const sid = yield* runner
      .run({
        command: session.systemRoot + "\\System32\\whoami.exe",
        args: ["/user", "/fo", "csv", "/nh"],
        timeout: "5 seconds",
      })
      .pipe(
        Effect.map((result) =>
          result.code === 0 ? /S-1-[\d-]+/.exec(result.stdout)?.[0] : undefined,
        ),
        Effect.orElseSucceed(() => undefined),
      );
    if (!sid || sid !== principal) return false;
  } else if (principal !== /<UserId>([^<]*)<\/UserId>/.exec(unit)?.[1]) return false;
  const command = (xml: string) => /<Command>([^<]+)<\/Command>/.exec(xml)?.[1];
  const action = (xml: string) => /<Arguments>([^<]+)<\/Arguments>/.exec(xml)?.[1];
  return (
    command(registered) === command(unit) &&
    !/<MultipleInstancesPolicy>(?!IgnoreNew<)/.test(registered) &&
    /<BootTrigger\s*\/?>/.test(registered) &&
    registered.includes("<Interval>PT1M</Interval>") &&
    registered.includes("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>") &&
    !registered.includes("<RunLevel>HighestAvailable</RunLevel>") &&
    !/<(?:Boot|Time)Trigger>[\s\S]*?<Enabled>false<\/Enabled>[\s\S]*?<\/(?:Boot|Time)Trigger>/.test(
      registered,
    ) &&
    action(registered) === action(unit)
  );
});

// Only schtasks owns the prompt. Never route the password through ProcessRunner or a shell.
type Prompt = (command: string, args: readonly string[]) => Effect.Effect<boolean>;
export const PromptOverride = Context.Reference<Prompt | undefined>("windows.service.prompt", {
  defaultValue: () => undefined,
});
export const taskPrompt = Effect.gen(function* () {
  const override = yield* PromptOverride;
  if (override) return override;
  if (!process.stdin.isTTY || !process.stdout.isTTY) return () => Effect.succeed(false);
  const spawner = yield* ChildProcessSpawner.ChildProcessSpawner;
  return (command: string, args: readonly string[]) =>
    spawner
      .exitCode(
        ChildProcess.make(command, args, {
          stdin: "inherit",
          stdout: "inherit",
          stderr: "inherit",
        }),
      )
      .pipe(
        Effect.map((code) => code === 0),
        Effect.orElseSucceed(() => false),
      );
});

type Unit = Effect.Effect<string, PlatformError.PlatformError>;
export const isBootUnit = (unit: Unit) =>
  unit.pipe(
    Effect.map(passwordTask),
    Effect.orElseSucceed(() => false),
  );
export const launcherPath = (baseDir: string, path: Path.Path) =>
  path.join(serviceLauncherDir(baseDir), "t3.exe");
export const bootPlan = (plan: BootServicePlan, path: Path.Path): BootServicePlan => ({
  ...plan,
  alwaysOn: true,
  program: [launcherPath(plan.baseDir, path), "__service-launcher"],
});
export function renderBootTask(
  plan: BootServicePlan,
  options: Parameters<typeof renderBootServiceTask>[1],
  render: typeof renderBootServiceTask,
) {
  return render({ ...plan, alwaysOn: false }, options)
    .replace(/<LogonTrigger>[\s\S]*?<\/LogonTrigger>/, "<BootTrigger/>")
    .replace("<LogonType>InteractiveToken</LogonType>", "<LogonType>Password</LogonType>");
}
export const taskDrifted = Effect.fn("windows.boot.drifted")(function* (
  task: Option.Option<ProcessRunner.ProcessRunOutput>,
  unit: Option.Option<string>,
  session: WindowsSession,
  runner: Windows["runner"],
) {
  return (
    Option.isSome(task) &&
    Option.isSome(unit) &&
    passwordTask(unit.value) &&
    !(yield* matchesBootTask(task.value.stdout, unit.value, session, runner))
  );
});

const failure = (step: string) => new BootServiceCommandError({ step });
export const removeLauncher = (baseDir: string, fs: FileSystem.FileSystem) =>
  fs
    .remove(serviceLauncherDir(baseDir), { recursive: true, force: true })
    .pipe(Effect.mapError((cause) => new BootServiceInstallError({ cause })));

interface Windows {
  path: Path.Path;
  windowsSession: WindowsSession;
  runner: ProcessRunner.ProcessRunner["Service"];
  runningInsideService: boolean;
  taskPrompt: Prompt;
  isThisHome: (dir: string) => Effect.Effect<boolean>;
}
export const prepare = Effect.fn("windows.boot.prepare")(function* (
  { path, windowsSession, runner, runningInsideService, taskPrompt, isThisHome }: Windows,
  manager: BootServiceManager,
  plan: BootServicePlan,
  options: { alwaysOn?: boolean; start?: boolean } | undefined,
  readUnit: Unit,
) {
  if (manager.kind !== "schtasks") {
    if (options?.alwaysOn)
      return yield* failure("setting up --always-on (requires Windows Task Scheduler)");
    return;
  }
  const previous = yield* readUnit.pipe(Effect.orElseSucceed(() => ""));
  if (!options?.alwaysOn && serviceUnitBaseDirOf(previous) && !passwordTask(previous)) return;
  const command = windowsSession.systemRoot + "\\System32\\schtasks.exe";
  const task = ["/TN", windowsSession.taskName];
  const query = yield* runner
    .run({ command, args: ["/Query", ...task, "/XML", "/HRESULT"], timeout: "5 seconds" })
    .pipe(Effect.orElseSucceed(() => null));
  if (!query || (query.code !== 0 && Number(query.code) >>> 0 !== 0x80070002))
    return yield* failure(
      "reading Task Scheduler. Open PowerShell as administrator with your own account and retry",
    );
  const registered = query.code === 0 ? query.stdout : "";
  if (registered) {
    const dir = serviceUnitBaseDirOf(registered);
    if ((!dir && !serviceUnitBaseDirOf(previous)) || (dir && !(yield* isThisHome(dir))))
      return yield* failure(
        "checking the existing task. Check its T3 home in Task Scheduler before retrying",
      );
  }
  if (!options?.alwaysOn && !passwordTask(previous) && !passwordTask(registered)) return;
  const fixed = bootPlan(plan, path);
  const unit = manager.render(fixed);
  const register = !(yield* matchesBootTask(registered, unit, windowsSession, runner));
  const publish = options?.start !== false && !runningInsideService;
  if (
    register &&
    (!publish || /\\(SYSTEM|LOCAL SERVICE|NETWORK SERVICE)$/i.test(windowsSession.userId))
  )
    return yield* failure(
      "registering the boot task. Run t3 service install --always-on in an administrator PowerShell as your own account",
    );

  return {
    hasTask: registered.length > 0,
    manager: {
      ...manager,
      render: () => unit,
      activate: manager.restart,
      ...(manager.handoff ? { handoff: { ...manager.handoff, prepare: [] } } : {}),
    },
    publish: (entry: string, version: string) =>
      publish
        ? Effect.tryPromise({
            try: () => publishServiceLauncher(serviceLauncherDir(plan.baseDir), entry, version),
            catch: (cause) => new BootServiceInstallError({ cause }),
          })
        : Effect.void,
    register: Effect.gen(function* () {
      if (
        register &&
        !(yield* taskPrompt(command, [
          "/Create",
          "/XML",
          plan.unitPath,
          ...task,
          "/F",
          "/RU",
          windowsSession.userId,
          "/RP",
          "*",
        ]))
      )
        return yield* failure(
          "registering the boot task. Retry in an administrator PowerShell as your own account. Enter your Windows password, not a PIN, and check Log on as a batch job",
        );
      return fixed;
    }),
  };
});
