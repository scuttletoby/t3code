// oxlint-disable effecttsgo/node-builtin-import -- the runner under test wraps node:child_process; its fakes are built from node parts.
import * as NodeChildProcess from "node:child_process";
import * as NodeEvents from "node:events";
import * as NodeOS from "node:os";
import * as NodeStream from "node:stream";

import * as HostProcess from "@t3tools/shared/HostProcess";
import { describe, expect, it, onTestFinished, vi } from "vite-plus/test";

import type { HostPlatform } from "./hostPath.ts";
import {
  HOST_NAMED_OUTPUT_BYTES,
  HOST_NAMED_TAIL_BYTES,
  type HostNamedDeps,
  type HostNamedSpawn,
  hostNamedOutput,
  hostNamedRun,
  makeNodeHostNamedRunner,
  parseHostNamedCommands,
} from "./hostNamed.ts";

const make = (
  platform: HostPlatform,
  file: unknown,
  env: Record<string, string | undefined> = {},
  exit: Partial<Awaited<ReturnType<HostNamedDeps["run"]>>> = {},
) => {
  const started: HostNamedSpawn[] = [];
  const deps: HostNamedDeps = {
    platform,
    readCommands: async () =>
      file === undefined ? undefined : typeof file === "string" ? file : JSON.stringify(file),
    env,
    run: async (spawn) => {
      started.push(spawn);
      return {
        exitCode: 0,
        signal: null,
        timedOut: false,
        tail: new TextEncoder().encode("done\n"),
        totalBytes: 5,
        ...exit,
      };
    },
  };
  return { deps, started };
};

const ok = { program: "/usr/bin/make", args: ["deploy"], cwd: "/home/me/site" };

describe("parseHostNamedCommands", () => {
  // Every file that cannot be used refuses every name: one bad entry is not skipped.
  it.each<[string, HostPlatform, unknown, string]>([
    ["not JSON", "linux", "{deploy", "not JSON"],
    ["a list", "linux", [ok], "not one object"],
    ["null", "linux", null, "not one object"],
    ["a bad name", "linux", { "Deploy Site": ok }, "is not a name"],
    ["an entry that is not an object", "linux", { deploy: "make deploy" }, "is not an object"],
    ["an unknown key", "linux", { deploy: { ...ok, shell: true } }, 'unknown key "shell"'],
    ["no program", "linux", { deploy: { cwd: "/x" } }, "program must be an absolute path"],
    ["a bare program name", "linux", { deploy: { ...ok, program: "make" } }, "program must be"],
    [
      "a Windows path on Linux",
      "linux",
      { deploy: { ...ok, program: "C:\\make.exe" } },
      "program must be",
    ],
    [
      "a drive-relative path on Windows",
      "win32",
      { deploy: { ...ok, program: "\\make.exe", cwd: "C:\\site" } },
      "program must be",
    ],
    [
      "a batch file on Windows",
      "win32",
      { deploy: { ...ok, program: "C:\\site\\deploy.CMD", cwd: "C:\\site" } },
      "needs cmd.exe",
    ],
    ["args that are not strings", "linux", { deploy: { ...ok, args: ["-j", 4] } }, "args must be"],
    ["a relative cwd", "linux", { deploy: { ...ok, cwd: "site" } }, "cwd must be"],
    ["a zero timeout", "linux", { deploy: { ...ok, timeoutSeconds: 0 } }, "timeoutSeconds"],
    [
      "a timeout over an hour",
      "linux",
      { deploy: { ...ok, timeoutSeconds: 3601 } },
      "timeoutSeconds",
    ],
    ["a bad variable name", "linux", { deploy: { ...ok, env: { "A-B": "x" } } }, 'env "A-B"'],
    ["a variable that is not text", "linux", { deploy: { ...ok, env: { A: 1 } } }, 'env "A"'],
    ["a null field", "linux", { deploy: { ...ok, description: null } }, "description must be"],
  ])("refuses %s", (_label, platform, file, reason) => {
    const read = parseHostNamedCommands(
      platform,
      typeof file === "string" ? file : JSON.stringify(file),
    );
    expect(read.ok).toBe(false);
    expect(read.ok ? "" : read.reason).toContain(reason);
  });

  it("reads Linux and Windows commands with their defaults", () => {
    expect(
      parseHostNamedCommands(
        "linux",
        JSON.stringify({ deploy: ok, "logs.tail_1": { ...ok, args: undefined } }),
      ),
    ).toEqual({
      ok: true,
      commands: new Map([
        ["deploy", { ...ok, timeoutMs: 60_000, env: {}, description: undefined }],
        ["logs.tail_1", { ...ok, args: [], timeoutMs: 60_000, env: {}, description: undefined }],
      ]),
    });
    const windows = parseHostNamedCommands(
      "win32",
      JSON.stringify({
        backup: { program: "\\\\nas\\tools\\backup.exe", cwd: "D:/data", timeoutSeconds: 3600 },
      }),
    );
    expect(windows.ok && windows.commands.get("backup")?.timeoutMs).toBe(3_600_000);
  });
});

describe("hostNamedRun", () => {
  it("is off without a file and refuses a file it cannot read, an unknown name, and a start failure", async () => {
    await expect(hostNamedRun("deploy", make("linux", undefined).deps)).resolves.toMatchObject({
      ok: false,
      kind: "off",
    });
    const unreadable = make("linux", {}).deps;
    await expect(
      hostNamedRun("deploy", {
        ...unreadable,
        readCommands: () => Promise.reject(new Error("EACCES")),
      }),
    ).resolves.toMatchObject({
      ok: false,
      kind: "policy",
      reason: expect.stringContaining("EACCES"),
    });
    // One bad entry refuses the good one beside it.
    await expect(
      hostNamedRun("deploy", make("linux", { deploy: ok, bad: { ...ok, cwd: "x" } }).deps),
    ).resolves.toMatchObject({ ok: false, kind: "policy" });
    await expect(
      hostNamedRun("restart", make("linux", { deploy: ok, logs: ok }).deps),
    ).resolves.toEqual({
      ok: false,
      kind: "unknown",
      reason: 'no named command "restart"; this computer has deploy, logs',
    });
    const { deps } = make("linux", { deploy: ok });
    await expect(
      hostNamedRun("deploy", { ...deps, run: () => Promise.reject(new Error("spawn ENOENT")) }),
    ).resolves.toEqual({
      ok: false,
      kind: "start",
      reason: '"deploy" did not start: spawn ENOENT',
    });
  });

  it("starts exactly the file's command with the base environment and the command's own variables", async () => {
    const { deps, started } = make(
      "linux",
      { deploy: { ...ok, timeoutSeconds: 5, env: { DEPLOY_TOKEN: "s3cr3t-value", LANG: "C" } } },
      {
        PATH: "/usr/bin",
        HOME: "/home/me",
        LANG: "en_GB.UTF-8",
        SSH_AUTH_SOCK: "/run/agent.sock",
        ANTHROPIC_API_KEY: "sk-ant-x",
        T3CODE_HOME: "/home/me/.t3",
        Path: "/wrong-case",
      },
      { tail: new TextEncoder().encode("pushed with s3cr3t-value\n"), totalBytes: 25, exitCode: 2 },
    );
    await expect(hostNamedRun("deploy", deps)).resolves.toEqual({
      ok: true,
      name: "deploy",
      exitCode: 2,
      signal: null,
      timedOut: false,
      output: "pushed with [redacted]\n",
      outputCut: false,
    });
    expect(started).toEqual([
      {
        program: "/usr/bin/make",
        args: ["deploy"],
        cwd: "/home/me/site",
        env: {
          PATH: "/usr/bin",
          HOME: "/home/me",
          LANG: "C",
          SSH_AUTH_SOCK: "/run/agent.sock",
          DEPLOY_TOKEN: "s3cr3t-value",
        },
        timeoutMs: 5000,
        tailBytes: HOST_NAMED_TAIL_BYTES,
      },
    ]);
    // Windows names its variables in any case: the command's own one replaces T3's, not stands beside it.
    const windows = make(
      "win32",
      { deploy: { program: "C:\\tools\\deploy.exe", cwd: "C:\\site", env: { Temp: "D:\\tmp" } } },
      { Path: "C:\\Windows", SYSTEMROOT: "C:\\Windows", TEMP: "C:\\tmp", GITHUB_TOKEN: "ghp_x" },
    );
    await hostNamedRun("deploy", windows.deps);
    expect(windows.started[0]?.env).toEqual({
      Path: "C:\\Windows",
      SYSTEMROOT: "C:\\Windows",
      Temp: "D:\\tmp",
    });
  });
});

describe("hostNamedOutput", () => {
  const bytes = (text: string) => new TextEncoder().encode(text);
  // Built here: the secret scan reads a whole PEM line in this file as a real key.
  const pemLine = (label: string) => `-----${label} PRIVATE KEY-----`;

  /** The output of a command that wrote `before`, then `end` as the last `shownBytes` bytes of its 64 KB. */
  const cut = (before: string, end: string, secrets: ReadonlyArray<string> = []) => {
    const fill = "x".repeat(HOST_NAMED_OUTPUT_BYTES - end.length - 1);
    const all = bytes(`${before}${end}\n${fill}`);
    const result = hostNamedOutput(all, all.length, secrets);
    expect(result.outputCut).toBe(true);
    expect(result.output.endsWith(`\n${fill}`)).toBe(true);
    return result.output.slice(0, -fill.length - 1);
  };

  it("cuts a long output at a line start, so no half token or character shows", () => {
    expect(cut("token ghp_", `${"A".repeat(14)}\nline 2\nline 3`)).toBe("line 2\nline 3");
    const long = bytes(`first\n${"x".repeat(HOST_NAMED_OUTPUT_BYTES)}\n`);
    expect(hostNamedOutput(long, long.length, [])).toEqual({
      output: "[the last line is longer than 64 KB: left out]\n",
      outputCut: true,
    });
    expect(hostNamedOutput(bytes("a\nb"), 3, [])).toEqual({ output: "a\nb", outputCut: false });
  });

  it("redacts the rest of a key or a value that starts before the cut", () => {
    expect(
      cut(`${pemLine("BEGIN RSA")}\nMIIEv\n`, `AAAAB3Nza\nC1yc2E\n${pemLine("END RSA")}\nstep 2`),
    ).toBe("[redacted]\nstep 2");
    const value = "user=deploy\npassword=hunter2\nhost=db";
    expect(cut("user=deploy\npass", "word=hunter2\nhost=db\nstep 2", [value])).toBe(
      "[redacted]\nstep 2",
    );
  });

  it.each([
    ["a token shape", "key ghp_abcdefghij0123456789", "x", "key [redacted]"],
    [
      "a private key cut off at the end",
      `${pemLine("BEGIN")}\nMIIEv`,
      "longsecretvalue",
      "[redacted]",
    ],
    [
      "a value, but not a short one",
      "token=longsecretvalue x",
      "longsecretvalue",
      "token=[redacted] x",
    ],
    ["no value under 8 characters", "a short word", "short", "a short word"],
    [
      "a value that holds a token shape",
      "to postgres://app:p@ssw0rd-long@db/x?key=hunter2 ok",
      "postgres://app:p@ssw0rd-long@db/x?key=hunter2",
      "to [redacted] ok",
    ],
    ["a token that holds a value", `key sk_live_${"a1".repeat(8)}`, "sk_live_", "key [redacted]"],
    ["a percent-encoded value", "?t=p%40ss%2Fword%201 ok", "p@ss/word 1", "?t=[redacted] ok"],
    [
      "a value printed with other line ends",
      "line one\r\nline two\r\nok",
      "line one\nline two\n",
      "[redacted]\r\nok",
    ],
    ["a value cut off at the end", "token=longsecretv", "longsecretvalue", "token=[redacted]"],
  ])("redacts %s", (_label, text, secret, output) => {
    expect(hostNamedOutput(bytes(text), bytes(text).length, [secret]).output).toBe(output);
  });
});

describe("makeNodeHostNamedRunner", () => {
  const platform = HostProcess.Platform.defaultValue() as HostPlatform;
  const run = makeNodeHostNamedRunner(platform);
  const node = (script: string, timeoutMs = 20_000, tailBytes = HOST_NAMED_OUTPUT_BYTES) =>
    run({
      program: process.execPath,
      args: ["-e", script],
      cwd: NodeOS.tmpdir(),
      env: { NAMED: "from-env" },
      timeoutMs,
      tailBytes,
    });

  it("runs with no shell, keeps the output's tail and its exit", async () => {
    // One stream here: the order of stdout and stderr chunks between two pipes is not fixed.
    const exit = await node(
      "process.stderr.write('y'.repeat(8) + 'x'.repeat(40)); process.exitCode = 3",
      20_000,
      32,
    );
    expect(exit).toMatchObject({ exitCode: 3, signal: null, timedOut: false, totalBytes: 48 });
    expect(new TextDecoder().decode(exit.tail)).toBe("x".repeat(32));
    expect(
      new TextDecoder().decode((await node("console.log('$NAMED', process.env.NAMED)")).tail),
    ).toBe("$NAMED from-env\n");
  });

  it("redacts a secret that came in two chunks", async () => {
    const { deps } = make(platform, {
      deploy: {
        program: process.execPath,
        // The second half is written only after the first one left the process.
        args: [
          "-e",
          "const [a, b] = process.env.HOOK.split('|'); const t = 'ghp_abcdefghij0123456789';" +
            "process.stdout.write(a + '|', () => setTimeout(() => process.stdout.write(b + ' ' + t.slice(0, 9), () =>" +
            "setTimeout(() => process.stdout.write(t.slice(9) + ' ok'), 50)), 50))",
        ],
        cwd: NodeOS.tmpdir(),
        env: { HOOK: "https://bot:pw123456@hooks.example/T000|SECRETPATH" },
      },
    });
    await expect(hostNamedRun("deploy", { ...deps, run })).resolves.toMatchObject({
      ok: true,
      output: "[redacted] [redacted] ok",
    });
  });

  const fakeTimeouts = () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    onTestFinished(() => void vi.useRealTimers());
  };
  const spawnOf = (program: string, cwd = NodeOS.tmpdir()): HostNamedSpawn => ({
    program,
    args: [],
    cwd,
    env: {},
    timeoutMs: 5000,
    tailBytes: 100,
  });
  /** A child process that does only what the test makes it do. */
  const fakeChild = (fields: Readonly<Record<string, unknown>>) =>
    Object.assign(new NodeEvents.EventEmitter(), {
      stdout: new NodeStream.PassThrough(),
      stderr: new NodeStream.PassThrough(),
      exitCode: null,
      signalCode: null,
      kill: () => false,
      ...fields,
    }) as unknown as NodeChildProcess.ChildProcess;

  it("kills what the command started too at its timeout", async () => {
    fakeTimeouts();
    // The command's child says it runs, and a second later that it was not killed.
    const child = "console.log('ready'); setTimeout(() => console.log('survived'), 1000)";
    const script = `require("node:child_process").spawn(process.execPath, ["-e", ${JSON.stringify(child)}], { stdio: "inherit" })`;
    let commandStarted = false;
    const runWatched = makeNodeHostNamedRunner(platform, ((
      ...args: Parameters<typeof NodeChildProcess.spawn>
    ) => {
      const started = NodeChildProcess.spawn(...args);
      // On Windows the kill starts a program as well.
      if (!commandStarted) started.stdout?.once("data", () => vi.advanceTimersByTime(5000));
      commandStarted = true;
      return started;
    }) as typeof NodeChildProcess.spawn);
    const exit = await runWatched({
      ...spawnOf(process.execPath),
      args: ["-e", script],
    });
    expect(exit.timedOut).toBe(true);
    expect(new TextDecoder().decode(exit.tail)).toBe("ready\n");
  });

  it("kills the process tree on Windows, and stops waiting when the kill is refused", async () => {
    fakeTimeouts();
    const command = fakeChild({ pid: 4242 });
    const taskkill = fakeChild({ pid: 4243 });
    const spawnChild = vi.fn().mockReturnValueOnce(command).mockReturnValueOnce(taskkill);
    const exit = makeNodeHostNamedRunner("win32", spawnChild)(spawnOf("C:\\cmd.exe"));
    vi.advanceTimersByTime(5000);
    expect(spawnChild).toHaveBeenLastCalledWith(
      expect.stringMatching(/\\System32\\taskkill\.exe$/u),
      ["/PID", "4242", "/T", "/F"],
      expect.anything(),
    );
    taskkill.emit("exit", 1);
    command.emit("error", new Error("kill EPERM"));
    vi.advanceTimersByTime(1000);
    await expect(exit).resolves.toMatchObject({ exitCode: null, signal: null, timedOut: true });
  });

  it("is not timed out when the command ended in time but something holds its output open", async () => {
    fakeTimeouts();
    const command = fakeChild({ pid: 4242, exitCode: 0 });
    const exit = makeNodeHostNamedRunner(
      "win32",
      vi.fn().mockReturnValue(command),
    )(spawnOf("C:\\deploy.exe"));
    vi.advanceTimersByTime(4500);
    command.emit("exit", 0);
    vi.advanceTimersByTime(1000);
    await expect(exit).resolves.toMatchObject({ exitCode: 0, timedOut: false });
  });

  it("refuses a command that cannot start", async () => {
    await expect(run(spawnOf("/no/such/program"))).rejects.toThrow(/program ENOENT/u);
    await expect(run(spawnOf(process.execPath, "/no/such/folder"))).rejects.toThrow(
      "its folder /no/such/folder does not exist",
    );
    // Out of file handles Node gives a child with no pid and no pipes, and then the error event.
    const unstarted = fakeChild({ stdout: undefined, stderr: undefined });
    const exit = makeNodeHostNamedRunner(
      platform,
      vi.fn().mockReturnValue(unstarted),
    )(spawnOf("/usr/bin/make"));
    const refused = expect(exit).rejects.toThrow("spawn EMFILE");
    unstarted.emit("error", new Error("spawn EMFILE"));
    await refused;
  });
});
