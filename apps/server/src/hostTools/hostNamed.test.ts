import * as NodeOS from "node:os";

import * as HostProcess from "@t3tools/shared/HostProcess";
import { describe, expect, it } from "vite-plus/test";

import type { HostPlatform } from "./hostPath.ts";
import {
  HOST_NAMED_OUTPUT_BYTES,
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
        tailBytes: HOST_NAMED_OUTPUT_BYTES,
      },
    ]);
    // Windows names its variables in any case.
    const windows = make(
      "win32",
      { deploy: { program: "C:\\tools\\deploy.exe", cwd: "C:\\site" } },
      { Path: "C:\\Windows", SYSTEMROOT: "C:\\Windows", GITHUB_TOKEN: "ghp_x" },
    );
    await hostNamedRun("deploy", windows.deps);
    expect(windows.started[0]?.env).toEqual({ Path: "C:\\Windows", SYSTEMROOT: "C:\\Windows" });
  });
});

describe("hostNamedOutput", () => {
  const bytes = (text: string) => new TextEncoder().encode(text);
  // Built here: the secret scan reads a whole PEM line in this file as a real key.
  const pemLine = (label: string) => `-----${label} PRIVATE KEY-----`;

  it("cuts a long output at a line start, so no half token or character shows", () => {
    expect(hostNamedOutput(bytes("_ABCDEFGHIJ1234\nline 2\nline 3"), 500, [])).toEqual({
      output: "line 2\nline 3",
      outputCut: true,
    });
    expect(hostNamedOutput(bytes("one long line"), 500, [])).toEqual({
      output: "",
      outputCut: true,
    });
    expect(hostNamedOutput(bytes("a\nb"), 3, [])).toEqual({ output: "a\nb", outputCut: false });
  });

  it.each([
    ["ghp_abcdefghij0123456789", "[redacted]"],
    ["key sk-ant-api03-abcdefghijk", "key [redacted]"],
    ["eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl", "[redacted]"],
    ["Authorization: Bearer abcdefghijklmnop1234", "Authorization: Bearer [redacted]"],
    ["cloning https://me:hunter2@git.example/repo", "cloning https://[redacted]git.example/repo"],
    [`${pemLine("BEGIN OPENSSH")}\nb3Blbn\n${pemLine("END OPENSSH")}\nok`, "[redacted]\nok"],
    [`${pemLine("BEGIN")}\nMIIEv`, "[redacted]"],
    ["token=longsecretvalue and short", "token=[redacted] and short"],
  ])("redacts %j", (text, output) => {
    expect(hostNamedOutput(bytes(text), text.length, ["longsecretvalue", "short"]).output).toBe(
      output,
    );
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

  it("kills a command at its timeout and refuses one that cannot start", async () => {
    await expect(node("setInterval(() => {}, 1000)", 300)).resolves.toMatchObject({
      timedOut: true,
      signal: "SIGKILL",
    });
    await expect(
      run({
        program: "/no/such/program",
        args: [],
        cwd: NodeOS.tmpdir(),
        env: {},
        timeoutMs: 1000,
        tailBytes: 10,
      }),
    ).rejects.toThrow(/ENOENT/u);
  });
});
