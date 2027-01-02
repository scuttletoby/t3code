import { expect, assert } from "@effect/vitest";
import * as Effect from "effect/Effect";
import type * as FileSystem from "effect/FileSystem";
import type * as ProcessRunner from "../processRunner.ts";
import * as BootService from "./bootService.ts";
import type { WindowsHarness } from "./bootService.test.ts";
import { PromptOverride } from "./forkWindowsService.ts";
export const withPrompt = (runner: ProcessRunner.ProcessRunner["Service"]) =>
  Effect.provideService(PromptOverride, (command, args) =>
    runner.run({ command, args }).pipe(
      Effect.map((result) => result.code === 0),
      Effect.orDie,
    ),
  );
const SCHTASKS = "D:\\WinNT\\System32\\schtasks.exe";
export const retry = (makeHarness: WindowsHarness) => () =>
  Effect.gen(function* () {
    const { service, control, fs, commands, makeService } = yield* makeHarness("win32");
    const { unitPath } = yield* service.status;
    const prompt = `${SCHTASKS} /Create /XML ${unitPath} /TN t3code-PC-theo /F /RU PC\\theo /RP *`;
    control.failCommand = prompt;
    expect((yield* service.install({ alwaysOn: true }).pipe(Effect.flip))._tag).toBe(
      "BootServiceCommandError",
    );
    expect(control.task).toBeUndefined();
    control.failCommand = undefined;
    const plan = yield* service.install();
    expect(plan.alwaysOn).toBe(true);
    const xml = control.task?.xml ?? "";
    expect(xml).toContain("<BootTrigger");
    expect(xml).toContain("<LogonType>Password</LogonType>");
    expect(xml).toContain("<RunLevel>LeastPrivilege</RunLevel>");
    expect(xml).toContain("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>");
    expect(xml).toContain("<Interval>PT1M</Interval>");
    expect(xml).not.toContain("LogonTrigger");
    expect(xml).not.toContain("versions");
    expect(commands.filter((c) => c === prompt)).toHaveLength(2);
    commands.length = 0;
    yield* service.install({ alwaysOn: true });
    const newer = yield* makeService(undefined, "1.2.4");
    yield* newer.install({ start: false });
    yield* newer.restart;
    yield* (yield* makeService(undefined, "1.2.4", undefined, true)).restart;
    expect(commands.some((c) => c.includes("/Create"))).toBe(false);
    expect(control.task?.xml).toBe(xml);
    yield* fs.remove(unitPath);
    expect((yield* newer.install()).alwaysOn).toBe(true);
    expect(control.task?.xml).toBe(xml);
    expect(yield* newer.uninstall).toBe(true);
    expect(yield* fs.exists(plan.program[0]!)).toBe(false);
  });
export const repair = (makeHarness: WindowsHarness) => () =>
  Effect.gen(function* () {
    const { service, control, commands } = yield* makeHarness("win32");
    yield* service.install();
    const original = control.task?.xml ?? "";
    expect(original).toContain("InteractiveToken");
    yield* service.install();
    expect(control.task?.xml).toBe(original);
    yield* service.install({ alwaysOn: true });
    const xml = control.task?.xml;
    expect(xml).toContain("<BootTrigger");
    control.task = { xml: original, enabled: true };
    expect((yield* service.status).problems).toContain("service-disabled");
    yield* service.install();
    expect(control.task?.xml).toBe(xml);
    delete control.task;
    yield* service.install();
    expect((yield* service.status).alwaysOn).toBe(true);
    expect(
      commands
        .filter((c) => c.includes("/Create"))
        .every((c) => c.includes("/TN t3code-PC-theo /F")),
    ).toBe(true);
  });
export const remote =
  <E, R, E2, R2>(
    commitUpdate: (render: typeof BootService.renderBootServiceUnit) => Effect.Effect<
      {
        fs: FileSystem.FileSystem;
        unit: { path: string; loadedContents: string; reloads: number };
        recover: () => Effect.Effect<void, E2, R2>;
      },
      E,
      R
    >,
  ) =>
  () =>
    Effect.gen(function* () {
      const { fs, unit, recover } = yield* commitUpdate((plan) =>
        BootService.renderBootServiceTask(
          {
            ...plan,
            alwaysOn: true,
            program: [`${plan.baseDir}/runtime/launcher/t3.exe`, "__service-launcher"],
          },
          { userId: "PC\\user", homeDir: "C:\\Users\\user", conhostPath: "conhost.exe" },
        ),
      );
      yield* recover();
      assert.equal(yield* fs.readFileString(unit.path), unit.loadedContents);
      assert.equal(unit.reloads, 0);
    });
