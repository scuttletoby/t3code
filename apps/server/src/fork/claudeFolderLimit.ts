/**
 * Fork (issue 3229): "Only the project" for Claude. A hook that runs in every mode, and for helper
 * agents, keeps its file tools inside. Commands run in Claude's own sandbox where that can start and
 * no setting of the person loosens it; elsewhere every command asks. Other tools ask.
 */
// oxlint-disable effecttsgo/node-builtin-import -- where Claude keeps its files on this computer
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import type {
  CanUseTool,
  HookCallback,
  HookCallbackMatcher,
  HookEvent,
  Options,
} from "@anthropic-ai/claude-agent-sdk";
import {
  type ProviderAdapterRuntimePolicy,
  runtimePolicyEnvironment,
} from "@t3tools/provider-core/server/ProviderAdapter";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";

import { canSandboxCommands, type ProviderFolderLimit, toolFolders } from "./folderLimit.ts";
import { filePlace, isUnder } from "./folderLimitPaths.ts";

type Decision = "allow" | "ask" | "deny";

const T3_SERVER = "t3-code";
const COMMANDS: ReadonlySet<string> = new Set(["Bash", "PowerShell", "Monitor"]);
/** Each file tool's input that names the file, and whether it changes it. */
const FILES: Readonly<Record<string, { readonly key: string; readonly writes: boolean }>> = {
  Read: { key: "file_path", writes: false },
  Glob: { key: "path", writes: false },
  Grep: { key: "path", writes: false },
  Write: { key: "file_path", writes: true },
  Edit: { key: "file_path", writes: true },
  MultiEdit: { key: "file_path", writes: true },
  NotebookEdit: { key: "notebook_path", writes: true },
};
/** Claude's tools that touch no file, or start only what this hook sees too. Any other one asks. */
const HARMLESS: ReadonlySet<string> = new Set([
  "Agent",
  "AskUserQuestion",
  "BashOutput",
  "CronCreate",
  "CronDelete",
  "CronList",
  "EnterPlanMode",
  "ExitPlanMode",
  "KillShell",
  "ListMcpResourcesTool",
  "ProposeGoal",
  "PushNotification",
  "ReadNotifications",
  "ReportFindings",
  "ScheduleWakeup",
  "Skill",
  "StructuredOutput",
  "SubagentHandback",
  "Task",
  "TaskCreate",
  "TaskGet",
  "TaskList",
  "TaskOutput",
  "TaskStop",
  "TaskUpdate",
  "TodoWrite",
  "ToolSearch",
  "WebFetch",
  "WebSearch",
]);

interface ClaudePlaces {
  /** Claude's own folder; the agent may read its skills and this project's saved outputs there. */
  readonly configDir: string;
  /** Pictures and files the person attached. */
  readonly attachmentsDir: string;
  /** T3's own tool servers, which check the limit themselves. */
  readonly t3Servers: ReadonlyArray<string>;
}

const readable = (places: ClaudePlaces, cwd: string) => {
  const temp = `claude-${process.getuid?.() ?? ""}`;
  return [
    places.attachmentsDir,
    ...["skills", "plugins", "commands", "agents", "rules", "CLAUDE.md"].map((name) =>
      NodePath.join(places.configDir, name),
    ),
    NodePath.join(places.configDir, "projects", cwd.replace(/[^a-zA-Z0-9]/g, "-")),
    ...["/tmp", "/private/tmp", NodeOS.tmpdir()].map((folder) => NodePath.join(folder, temp)),
  ];
};

/** A search pattern can leave its folder by itself. */
const patternLeaves = (pattern: unknown) =>
  typeof pattern === "string" &&
  (/^[~/\\]|^[a-z]:/i.test(pattern) || /(^|[\\/{,])\.\.([\\/},]|$)/.test(pattern));

/** What the limit says about one call; nothing: the access mode decides as it does without it. */
export async function claudeToolDecision(
  limit: ProviderFolderLimit,
  places: ClaudePlaces,
  sandboxed: boolean,
  call: { readonly tool: string; readonly input: Record<string, unknown>; readonly cwd: string },
): Promise<{ readonly decision: Decision; readonly reason: string } | undefined> {
  const { tool, input, cwd } = call;
  if (places.t3Servers.some((name) => tool.startsWith(`mcp__${name}__`))) return undefined;
  if (COMMANDS.has(tool)) {
    if (sandboxed && input.dangerouslyDisableSandbox !== true) return undefined;
    return { decision: "ask", reason: "This command can change files outside the project." };
  }
  const file = Object.hasOwn(FILES, tool) ? FILES[tool] : undefined;
  if (file === undefined) {
    const leaves = tool === "Agent" && input.isolation === "remote";
    if (HARMLESS.has(tool) && !leaves) return undefined;
    return { decision: "ask", reason: "This tool can change files outside the project." };
  }
  const named = input[file.key];
  const refuse = (path: string) => ({
    decision: "deny" as const,
    reason: `This project is set to "Only the project": files outside ${limit.roots.join(", ")} are closed (${path}). Do not try another way; tell the user what you needed.`,
  });
  if (tool === "Glob" && patternLeaves(input.pattern)) return refuse(String(input.pattern));
  if (named === undefined && !file.writes) return undefined;
  if (typeof named !== "string") return refuse("no path");
  const written = named.replace(/^~(?=$|[\\/])/, () => NodeOS.homedir());
  const roots = limit.scratch === undefined ? limit.roots : [...limit.roots, limit.scratch];
  const found = await filePlace(written, cwd, roots);
  if (found.place === "outside") {
    if (file.writes) return refuse(found.target);
    const own = await filePlace(written, cwd, readable(places, limit.roots[0] ?? cwd));
    if (own.place === "outside") return refuse(found.target);
    return { decision: "allow", reason: "A file Claude needs for its own work." };
  }
  if (!file.writes) return undefined;
  if (found.runsLater)
    return {
      decision: "ask",
      reason: "Something runs or obeys this file later, outside the limit.",
    };
  if (found.linked)
    return {
      decision: "ask",
      reason: "This file has a second name (a hard link), maybe outside the project.",
    };
  return undefined;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const at = (value: unknown, ...keys: ReadonlyArray<string>): unknown =>
  keys.reduce<unknown>((entry, key) => (isRecord(entry) ? entry[key] : undefined), value);
const filled = (value: unknown) => Array.isArray(value) && value.length > 0;

/** Settings that let a command out of Claude's sandbox; Claude joins them with what T3 sends. */
export function loosensSandbox(settings: unknown): boolean {
  const sandbox = at(settings, "sandbox");
  const allowed = at(settings, "permissions", "allow");
  return (
    filled(at(sandbox, "excludedCommands")) ||
    filled(at(sandbox, "filesystem", "allowWrite")) ||
    filled(at(sandbox, "network", "allowUnixSockets")) ||
    filled(at(settings, "permissions", "additionalDirectories")) ||
    [
      ["filesystem", "disabled"],
      ["network", "allowAllUnixSockets"],
      ["enableWeakerNestedSandbox"],
      ["allowNestedUserNamespaces"],
      ["allowAppleEvents"],
    ].some((keys) => at(sandbox, ...keys) === true) ||
    (Array.isArray(allowed) &&
      allowed.some((rule) => typeof rule === "string" && /^(Edit|Write)\((\/|~|\.\.)/.test(rule)))
  );
}

const succeeds = (command: string, args: ReadonlyArray<string>) =>
  Effect.callback<boolean>((resume) => {
    const child = NodeChildProcess.execFile(command, [...args], { timeout: 5_000 }, (error) =>
      resume(Effect.succeed(error === null)),
    );
    return Effect.sync(() => child.kill());
  });

/** Whether Claude's sandbox can start: it needs two programs on Linux, and Ubuntu blocks it at first. */
const sandboxStarts = Effect.gen(function* () {
  const platform = yield* HostProcess.Platform;
  if (!canSandboxCommands(platform)) return false;
  if (platform === "darwin") return true;
  const room = ["--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/", "true"];
  return (yield* succeeds("bwrap", room)) && (yield* succeeds("socat", ["-V"]));
});

/** What commands may change. Later also what they may read: the one place for Claude's sandbox values. */
const sandboxValues = (limit: ProviderFolderLimit): NonNullable<Options["sandbox"]> => {
  // A worktree's commit writes in the main checkout's Git folder, but never its hooks or settings.
  const git = limit.git.filter((folder) => !limit.roots.some((root) => isUnder(folder, root)));
  return {
    enabled: true,
    failIfUnavailable: true,
    autoAllowBashIfSandboxed: false,
    allowUnsandboxedCommands: false,
    filesystem: {
      allowWrite: [...(limit.scratch === undefined ? [] : [limit.scratch]), ...git],
      denyWrite: git.flatMap((folder) =>
        ["hooks", "config"].map((name) => NodePath.join(folder, name)),
      ),
    },
    network: { allowLocalBinding: true },
  };
};

/** What Claude's sandbox keeps closed in the working folder, there or not; in `.claude` many more. */
const CLOSED_NAMES =
  ".gitconfig .gitmodules .bashrc .bash_profile .zshrc .zprofile .profile .ripgreprc .mcp.json .vscode .idea .claude".split(
    " ",
  );

const reads = (command: string, args: ReadonlyArray<string>, cwd: string) =>
  new Promise<string>((resolve) => {
    const options = { cwd, timeout: 5_000 };
    NodeChildProcess.execFile(command, [...args], options, (_error, stdout) => resolve(stdout));
  });

/**
 * On Linux a closed name that is not there shows up as an empty file, over which `git add -A` stops.
 * Commands get a list of ignored files with those names, and then the person's own, which wins.
 */
async function ignoreClosedNames(
  folder: string,
  scratch: string,
  env: Readonly<Record<string, string | undefined>>,
) {
  const own =
    (await reads("git", ["config", "--type=path", "core.excludesFile"], folder)).trim() ||
    NodePath.join(env.XDG_CONFIG_HOME || NodePath.join(NodeOS.homedir(), ".config"), "git/ignore");
  const ignored = await NodeFSP.readFile(NodePath.resolve(folder, own), "utf8").catch(() => "");
  const missing = CLOSED_NAMES.filter((name) => !NodeFS.existsSync(NodePath.join(folder, name)));
  const claude = await NodeFSP.readdir(NodePath.join(folder, ".claude")).catch(() => undefined);
  const lines = [
    ...missing.map((name) => `/${name}`),
    ...(claude === undefined ? [] : ["/.claude/*", ...claude.map((name) => `!/.claude/${name}`)]),
    ignored,
  ];
  const list = NodePath.join(scratch, "git-ignore");
  await NodeFSP.writeFile(list, lines.join("\n"));
  const count = Number.parseInt(env.GIT_CONFIG_COUNT ?? "", 10) || 0;
  return {
    GIT_CONFIG_COUNT: String(count + 1),
    [`GIT_CONFIG_KEY_${count}`]: "core.excludesFile",
    [`GIT_CONFIG_VALUE_${count}`]: list,
  };
}

/**
 * The policy Claude's mode is chosen from. Never Full access or Auto: there Claude lets a call through
 * that its own file check questions, even when a hook says to ask. The hook below allows instead.
 */
export const limitedClaudePolicy = (
  policy: ProviderAdapterRuntimePolicy,
): ProviderAdapterRuntimePolicy => {
  if (policy.folderLimit === undefined) return policy;
  const { approvalPolicy: _approval, sandboxPolicy: _sandbox, ...rest } = policy;
  return rest.runtimeMode === "approval-required"
    ? rest
    : { ...rest, runtimeMode: "auto-accept-edits" };
};

/** Modes in which Claude may answer a hook's question itself. */
const ANSWERS_ITSELF = /^(bypassPermissions|auto)$/;
/** These reach the person through the permission callback, which a hook's yes would skip. */
const FOR_THE_PERSON = /^(AskUserQuestion|EnterPlanMode|ExitPlanMode)$/;

const guard = (
  limit: ProviderFolderLimit,
  places: ClaudePlaces,
  sandboxed: boolean,
): HookCallback => {
  const say = (permissionDecision: Decision, permissionDecisionReason: string) => ({
    hookSpecificOutput: {
      hookEventName: "PreToolUse" as const,
      permissionDecision,
      permissionDecisionReason,
    },
  });
  return async (hook) => {
    try {
      const { tool_name, tool_input, cwd, permission_mode } = hook as unknown as Record<
        string,
        unknown
      >;
      const tool = String(tool_name);
      const said = await claudeToolDecision(limit, places, sandboxed, {
        tool,
        input: isRecord(tool_input) ? tool_input : {},
        cwd: typeof cwd === "string" ? cwd : (limit.roots[0] ?? ""),
      });
      if (said !== undefined) {
        const unheard = said.decision === "ask" && ANSWERS_ITSELF.test(String(permission_mode));
        return say(unheard ? "deny" : said.decision, said.reason);
      }
      const free = limit.mode === "full-access" || limit.mode === "auto";
      if (!free || permission_mode === "plan" || FOR_THE_PERSON.test(tool)) return {};
      return say("allow", "This stays in the project.");
    } catch {
      // A hook that throws would let the call through.
      return say("deny", "T3 Code could not check this call against the project's limit.");
    }
  };
};

/** Claude asks this for each new host of a sandboxed command; the limit leaves the internet open. */
const NETWORK_QUESTION = "SandboxNetworkAccess";

/** An answer counts once: a standing rule would let the next command through unasked. */
const answerOnce =
  (ask: CanUseTool): CanUseTool =>
  async (tool, input, options) => {
    if (tool === NETWORK_QUESTION) return { behavior: "allow", updatedInput: input };
    const answer = await ask(tool, input, { ...options, suppressAlwaysAllowRule: true });
    if (answer?.behavior !== "allow") return answer;
    const { updatedPermissions: _standing, ...once } = answer;
    return once;
  };

interface MutableOptions {
  hooks?: Partial<Record<HookEvent, Array<HookCallbackMatcher>>>;
  sandbox?: Options["sandbox"];
  canUseTool?: CanUseTool;
  additionalDirectories?: Array<string>;
  env?: Options["env"];
  readonly mcpServers?: Options["mcpServers"];
  readonly settings?: Options["settings"];
}

/** A settings file Claude cannot read either counts as one that loosens the sandbox. */
const textLoosens = (text: string) => {
  try {
    return loosensSandbox(JSON.parse(text.replace(/^\uFEFF/, "")));
  } catch {
    return true;
  }
};

/** Limits a query about to start; `files`: the texts of the person's and the project's settings. */
export const limitClaudeQuery = Effect.fn("claudeFolderLimit.limitClaudeQuery")(function* (
  query: object,
  policy: ProviderAdapterRuntimePolicy,
  folders: Pick<ClaudePlaces, "configDir" | "attachmentsDir">,
  files: { readonly contents: ReadonlyArray<string> },
) {
  const limit = policy.folderLimit;
  if (limit === undefined) return;
  const options = query as MutableOptions;
  const { settings } = options;
  const loose =
    files.contents.some(textLoosens) ||
    (typeof settings === "string" ? textLoosens(settings) : loosensSandbox(settings));
  const sandboxed = !loose && (yield* sandboxStarts);
  // Only the server T3 itself sends: a project's own file can name one the same.
  const t3Servers = Object.hasOwn(options.mcpServers ?? {}, T3_SERVER) ? [T3_SERVER] : [];
  const hook = { hooks: [guard(limit, { ...folders, t3Servers }, sandboxed)] };
  options.hooks = { ...options.hooks, PreToolUse: [hook, ...(options.hooks?.PreToolUse ?? [])] };
  options.additionalDirectories = [...limit.roots];
  if (options.canUseTool !== undefined) options.canUseTool = answerOnce(options.canUseTool);
  if (!sandboxed) return;
  options.sandbox = sandboxValues(limit);
  // Claude gives its commands a temporary folder itself. Its sandbox has sockets in TMPDIR, whose
  // path may not be long.
  const tools = { environment: toolFolders(limit, false) };
  options.env = { ...options.env, ...runtimePolicyEnvironment(tools) };
  const [folder] = limit.roots;
  const { scratch } = limit;
  if (folder === undefined || scratch === undefined) return;
  if ((yield* HostProcess.Platform) !== "linux") return;
  const { env } = options;
  const ignoring = yield* Effect.promise(() =>
    ignoreClosedNames(folder, scratch, env).catch(() => ({})),
  );
  options.env = { ...env, ...ignoring };
});
