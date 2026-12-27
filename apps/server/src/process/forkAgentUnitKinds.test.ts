// oxlint-disable effecttsgo/node-builtin-import -- fake systemd binaries and cgroup folders live in a temp dir.
/**
 * Fork (dynamic slots D5): the kind the slot gate gives a thread's agent (`markKind`) is in the unit
 * name of that agent's own scope, and only there. The host kit learns each kind from these units
 * (packages/shared/src/capacity/agent-units.json). A fork file, so upstream's agentScope.test.ts
 * stays as it is.
 */
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, expect, it } from "@effect/vitest";
import { AgentScope } from "@t3tools/shared/AgentScope";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { readAgentUnit } from "@t3tools/shared/slotObserve";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as ChildProcess from "effect/process/ChildProcess";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

import * as ServerConfig from "../config.ts";
import { makeCodexAppServerSpawnCommand } from "../orchestration-v2/Adapters/CodexAdapter.ts";
import * as ProcessRunner from "../processRunner.ts";
import { make, ownedAgentSlice } from "./agentScope.ts";
import * as ProviderProcesses from "./providerProcesses.ts";

const output = (stdout: string): ProcessRunner.ProcessRunOutput => ({
  stdout,
  stderr: "",
  code: ChildProcessSpawner.ExitCode(0),
  timedOut: false,
  stdoutTruncated: false,
  stderrTruncated: false,
  stdoutInvalidUtf8: false,
  stderrInvalidUtf8: false,
});

/** The agent scope service over a fake systemd whose agents slice lives at `/agents`. */
const withScope = <A, E>(
  body: (input: {
    readonly scope: Effect.Success<typeof make>;
    readonly stateDir: string;
    readonly cgroupRoot: string;
  }) => Effect.Effect<A, E>,
) =>
  Effect.gen(function* () {
    const bin = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "t3-agent-unit-kinds-"));
    for (const name of ["systemd-run", "systemctl", "agent", "sh"]) {
      NodeFS.writeFileSync(NodePath.join(bin, name), "", { mode: 0o755 });
    }
    const cgroupRoot = NodePath.join(bin, "cgroup");
    const runner = ProcessRunner.ProcessRunner.of({
      run: ({ args }) =>
        Effect.sync(() => {
          const [, verb, unit = ""] = args;
          if (verb !== "show") return output("");
          return output(
            unit === "app-t3code-agents.slice"
              ? "LoadState=loaded\nActiveState=active\nResult=success\nControlGroup=/agents\n"
              : "LoadState=not-found\nActiveState=inactive\nResult=success\n",
          );
        }),
    });
    const fileSystem = yield* FileSystem.FileSystem;
    // The scope names cgroup files with this system's separator, "\\" on Windows.
    const inCgroupRoot = (path: string) =>
      path.replaceAll("\\", "/").replace("/sys/fs/cgroup", cgroupRoot);
    const { stateDir } = yield* ServerConfig.ServerConfig;
    const scope = yield* make.pipe(
      Effect.provideService(ProviderProcesses.ProviderProcesses, { hasOtherLiveOwner: false }),
      Effect.provideService(ProcessRunner.ProcessRunner, runner),
      Effect.provideService(HostProcess.Platform, "linux"),
      Effect.provideService(HostProcess.Environment, {
        PATH: bin,
        XDG_RUNTIME_DIR: "/run/user/1",
      }),
      Effect.provideService(FileSystem.FileSystem, {
        ...fileSystem,
        readFileString: (path, encoding) =>
          path === "/proc/meminfo"
            ? Effect.succeed("MemTotal:       16384 kB\nSwapTotal:      2097152 kB\n")
            : fileSystem.readFileString(inCgroupRoot(path), encoding),
        readDirectory: (path, options) => fileSystem.readDirectory(inCgroupRoot(path), options),
        writeFileString: (path, data, options) =>
          fileSystem.writeFileString(inCgroupRoot(path), data, options),
      }),
    );
    return yield* body({ scope, stateDir, cgroupRoot }).pipe(
      Effect.ensuring(Effect.sync(() => NodeFS.rmSync(bin, { recursive: true, force: true }))),
    );
  }).pipe(
    Effect.scoped,
    Effect.provide(
      ServerConfig.layerTest(process.cwd(), { prefix: "t3-agent-unit-kinds-" }).pipe(
        Layer.provideMerge(NodeServices.layer),
      ),
    ),
  );

const unitOf = (launch: { readonly args: ReadonlyArray<unknown> }) =>
  launch.args
    .map(String)
    .find((arg) => arg.startsWith("--unit="))
    ?.slice("--unit=".length) ?? "";

describe("agent scope unit names by kind (fork, dynamic slots D5)", () => {
  it.effect("names the kind the slot gate gave an agent's own scope, and nothing else's", () =>
    withScope(({ scope, stateDir, cgroupRoot }) =>
      Effect.gen(function* () {
        const markKind = scope.markKind!;
        yield* markKind("w", "agent-writer");
        yield* markKind("l", "agent-light");
        yield* markKind("t", "agent-writer");
        yield* markKind("b", "agent-light");
        const launch = (name: string, threadId: string, survivesRestart?: boolean) =>
          scope.wrap({ command: "agent", args: [], name, threadId, survivesRestart });
        const writer = yield* launch("claude", "w");
        const light = yield* launch("claude", "l");
        const plain = yield* launch("claude", "u");
        const terminal = yield* launch("terminal", "t", true);
        const browser = yield* launch("preview-browser", "b");
        // Codex's app server is a shared scope: it serves threads of any kind.
        const codex = yield* makeCodexAppServerSpawnCommand({
          command: "agent",
          args: ["app-server"],
          threadId: "w",
        }).pipe(
          Effect.provideService(AgentScope, scope),
          Effect.provideService(HostProcess.Platform, "linux"),
          Effect.map(({ command }) => {
            assert(ChildProcess.isStandardCommand(command));
            return command;
          }),
        );
        yield* markKind("w", undefined);
        const forgotten = yield* launch("claude", "w");
        expect(
          [writer, light, plain, terminal, browser, codex, forgotten].map((started) =>
            unitOf(started).replace(/-[0-9a-f]{8}\.scope$/, ""),
          ),
        ).toEqual([
          "t3code-claude-writer",
          "t3code-claude-light",
          "t3code-claude",
          "t3code-terminal",
          "t3code-preview-browser",
          "t3code-codex",
          "t3code-claude",
        ]);

        // controlGroups keeps upstream's reading of a unit name: the tagged name, which
        // readAgentUnit splits into the agent and its kind.
        const owned = NodePath.join("/agents", ownedAgentSlice(stateDir));
        for (const unit of [unitOf(writer), unitOf(light)]) {
          NodeFS.mkdirSync(NodePath.join(cgroupRoot, owned, unit), { recursive: true });
        }
        const groups = yield* scope.controlGroups;
        expect(groups?.scopes.map((entry) => entry.agent).toSorted()).toEqual([
          "claude-light",
          "claude-writer",
        ]);
        expect(
          groups?.scopes
            .map((entry) => readAgentUnit(NodePath.basename(entry.path)))
            .toSorted((a, b) => String(a?.kind).localeCompare(String(b?.kind))),
        ).toEqual([
          { name: "claude", kind: "agent-light" },
          { name: "claude", kind: "agent-writer" },
        ]);
      }),
    ),
  );
});
