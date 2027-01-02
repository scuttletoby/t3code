// oxlint-disable effecttsgo/node-builtin-import, t3code/no-global-process-runtime -- Pi runs this in its own Node process without Effect.
// forkExtensionText.ts joins this file to mcpExtension.ts: Pi loads both as one file. An import that
// mcpExtension.ts has too must be the same line there, and no other name may be used twice.
import {
  createEditToolDefinition,
  createFindToolDefinition,
  createGrepToolDefinition,
  createLsToolDefinition,
  createReadToolDefinition,
  createWriteToolDefinition,
  getAgentDir,
} from "@earendil-works/pi-coding-agent";
import type * as PiAgent from "@earendil-works/pi-coding-agent";
import * as NodeChildProcess from "node:child_process";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";
import { piMcpConfig } from "./mcpExtensionSource.ts";

const FOLDER_TOOLS = new Set<string>([
  "read",
  "grep",
  "find",
  "ls",
  ...piMcpConfig.FILE_CHANGE_TOOLS,
]);

/** What mcpExtension.ts already has for every tool call. */
interface FolderGuardHelpers {
  readonly env: (name: string) => string | undefined;
  readonly runtimeMode: () => string;
  readonly resolveEditPath: (path: string, cwd: string) => string | undefined;
  readonly toolInputSummary: (input: unknown) => string;
}

// Under the folder limit a search must not print a file that read would ask for. List the files
// it matches with the same ripgrep and flags: null-separated names cannot be misread, unlike
// grep's own text. Undefined when this cannot be told.
async function searchReachesHardLink(
  env: FolderGuardHelpers["env"],
  args: Record<string, unknown>,
  folder: string,
  signal: AbortSignal | undefined,
): Promise<boolean | undefined> {
  // Older Pi versions let ripgrep read a config file, which can add flags such as --follow.
  if (env("RIPGREP_CONFIG_PATH") !== undefined) return;
  try {
    if (!(await NodeFSP.stat(folder)).isDirectory()) return false;
    const name = process.platform === "win32" ? "rg.exe" : "rg";
    const own = NodePath.join(getAgentDir(), "bin", name);
    const program = await NodeFSP.access(own).then(
      () => own,
      () => name,
    );
    const glob = typeof args.glob === "string" ? args.glob : "";
    const flags = ["--no-config", "--hidden", "--files-with-matches", "--null", "--color=never"];
    if (args.ignoreCase) flags.push("--ignore-case");
    if (args.literal) flags.push("--fixed-strings");
    const rooted = glob ? ["--glob", glob.replace(/^(!?)(?:\.\/)+/, "$1")] : [];
    // Older Pi versions root the glob at Pi's own folder.
    const searches = [[folder, ...rooted, "--", String(args.pattern), "."]];
    if (glob) searches.push([process.cwd(), "--glob", glob, "--", String(args.pattern), folder]);
    for (const [cwd, ...rest] of searches) {
      const names = await new Promise<Buffer>((resolve, reject) => {
        const child = NodeChildProcess.spawn(program, [...flags, ...rest], {
          cwd,
          stdio: ["ignore", "pipe", "ignore"],
          ...(signal === undefined ? {} : { signal }),
        });
        const chunks: Buffer[] = [];
        child.stdout.on("data", (chunk) => chunks.push(chunk));
        child.on("error", reject);
        child.on("close", (code) =>
          code === 0 || code === 1
            ? resolve(Buffer.concat(chunks))
            : reject(new Error("ripgrep exited with code " + code)),
        );
      });
      const base = Buffer.from(cwd + NodePath.sep);
      for (let start = 0; start < names.length;) {
        const end = names.indexOf(0, start);
        const file = names.subarray(start, end);
        start = end + 1;
        const full = NodePath.isAbsolute(file.toString()) ? file : Buffer.concat([base, file]);
        if ((await NodeFSP.lstat(full)).nlink !== 1) return true;
      }
    }
    return false;
  } catch {
    return;
  }
}

/**
 * Asks the server about every tool call and keeps Pi's file tools behind a second check right before
 * they run. `isBuiltinTool` tells Pi's own tool from another extension's tool of that name.
 */
export function folderGuard(
  pi: PiAgent.ExtensionAPI,
  { env, runtimeMode, resolveEditPath, toolInputSummary }: FolderGuardHelpers,
  isBuiltinTool: (name: string) => boolean,
) {
  // Private RPC, answered by the adapter even when MCP is disabled.
  const folderRequest = piMcpConfig.FOLDER_POLICY_REQUEST;
  // The turn's signal ends the wait, as for a question. A slow answer must not refuse a call.
  const whileRunning = (signal: AbortSignal | undefined) =>
    signal === undefined ? {} : { signal };
  const folderDecision = async (name: string, input: unknown, ctx: PiAgent.ExtensionContext) => {
    const args = (input && typeof input === "object" ? input : {}) as Record<string, unknown>;
    const path = "path" in args ? args.path : ".";
    const absolute =
      typeof path === "string" && ctx.cwd ? resolveEditPath(path, ctx.cwd) : undefined;
    const builtin = isBuiltinTool(name);
    const query = JSON.stringify({
      name,
      mode: runtimeMode(),
      builtin,
      keys: Object.keys(args),
      path,
      absolute,
    });
    const decision = await ctx.ui.input(folderRequest, query, whileRunning(ctx.signal));
    if (decision !== "allow" || name !== "grep" || absolute === undefined) return decision;
    const linked = await searchReachesHardLink(env, args, absolute, ctx.signal);
    if (linked === false) return decision;
    return linked ? piMcpConfig.SEARCH_HARD_LINK : piMcpConfig.SEARCH_UNKNOWN;
  };

  // Pi checks every call of a message before it runs the first one, so an open question keeps the
  // earlier answers waiting. Under the limit, Pi's file tools ask again right before they run.
  // Tools that are off count too: another extension can switch one on later.
  const guardedTools = new Set<string>();
  const checkedCalls = new Map<string, string>();
  const guardFileTools = (ctx: PiAgent.ExtensionContext) => {
    const active = pi.getActiveTools();
    const images =
      typeof pi.getSettings === "function" ? pi.getSettings()?.images?.autoResize : undefined;
    const guard = <T extends { name: string; execute: (...args: never[]) => unknown }>(tool: T) => {
      if (guardedTools.has(tool.name) || !isBuiltinTool(tool.name)) return;
      const execute = tool.execute as unknown as (...args: unknown[]) => never;
      pi.registerTool({
        ...(tool as unknown as Parameters<PiAgent.ExtensionAPI["registerTool"]>[0]),
        async execute(id, input, signal, onUpdate, toolCtx) {
          const checked = checkedCalls.get(id);
          checkedCalls.delete(id);
          if (
            checked === undefined ||
            (await folderDecision(tool.name, input, toolCtx)) !== checked
          )
            throw new Error(piMcpConfig.DESTINATION_CHANGED);
          return execute(id, input, signal, onUpdate, toolCtx);
        },
      });
      guardedTools.add(tool.name);
    };
    guard(createReadToolDefinition(ctx.cwd, { autoResizeImages: images ?? true }));
    guard(createWriteToolDefinition(ctx.cwd));
    guard(createEditToolDefinition(ctx.cwd));
    guard(createGrepToolDefinition(ctx.cwd));
    guard(createFindToolDefinition(ctx.cwd));
    guard(createLsToolDefinition(ctx.cwd));
    pi.setActiveTools(active); // Registering may not switch a tool on.
  };

  // Pi takes all tools of a message before the first call, so a guard placed during a message
  // reaches none of its calls.
  let guardedMidMessage = false;
  pi.on("turn_start", () => {
    guardedMidMessage = false;
  });

  let projectFilesChecked = false;
  pi.on("before_agent_start", async (event, ctx) => {
    const notice = await ctx.ui.input(folderRequest, undefined, whileRunning(ctx.signal));
    if (!notice || notice === "anywhere") return;
    guardFileTools(ctx);
    if (!projectFilesChecked) {
      projectFilesChecked = true;
      const own = [".pi", ".agents"].map((name) =>
        NodeFSP.access(NodePath.join(ctx.cwd, name)).then(
          () => true,
          () => false,
        ),
      );
      if ((await Promise.all(own)).includes(true))
        ctx.ui.notify(piMcpConfig.PROJECT_FILES_OFF, "info");
    }
    const prompt = event.systemPromptOptions;
    if (prompt?.sections && prompt.forceSystemPrompt === undefined)
      prompt.sections.t3_folder_limit = notice;
    else return { systemPrompt: event.systemPrompt + "\n\n" + notice };
  }); // Folder guidance also applies to sessions without MCP.

  // Pi's own tool behind the second folder check, unless another extension replaced it.
  const isGuardedTool = (name: string) => {
    const own = env(piMcpConfig.EXTENSION_PATH_ENV);
    const path = pi.getAllTools?.().find((tool) => tool.name === name)?.sourceInfo?.path;
    if (own === undefined || path === undefined || !guardedTools.has(name)) return false;
    return NodePath.resolve(path) === NodePath.resolve(own);
  };

  /** Undefined where the limit leaves the call to Pi's normal permission mode. */
  const check = async (
    event: PiAgent.ToolCallEvent,
    ctx: PiAgent.ExtensionContext,
  ): Promise<{ block: boolean; reason?: string } | undefined> => {
    const name = event.toolName;
    const args = event.input;
    const decision = await folderDecision(name, args, ctx);
    // Kept until the guarded tool asks again. A blocked call never runs, so it leaves nothing.
    if (decision !== undefined && guardedTools.has(name))
      checkedCalls.set(event.toolCallId, decision);
    const refuse = (reason: string) => {
      checkedCalls.delete(event.toolCallId);
      return { block: true, reason };
    };
    if (decision === "anywhere") return undefined;
    if (decision !== "allow" && !decision?.startsWith("ask:"))
      return refuse(decision || piMcpConfig.UNREADABLE_POLICY);
    if (
      FOLDER_TOOLS.has(name) &&
      isBuiltinTool(name) &&
      (guardedMidMessage || !guardedTools.has(name))
    ) {
      // The limit was turned on during this message. The guarded tools run from the next one on.
      guardedMidMessage = true;
      guardFileTools(ctx);
      return refuse(piMcpConfig.LIMIT_TURNED_ON);
    }
    if (decision === "allow") return { block: false };
    const title = piMcpConfig.ONE_TIME_APPROVAL + name + "?";
    const detail = decision.slice(4) + "\n\n" + toolInputSummary(args);
    if (!(await ctx.ui.confirm(title, detail, whileRunning(ctx.signal))))
      return refuse(name + " was declined. " + decision.slice(4));
    if ((await folderDecision(name, args, ctx)) !== decision)
      return refuse(piMcpConfig.DESTINATION_CHANGED);
    return { block: false }; // Only this call was approved.
  };

  return { check, isGuardedTool };
}
