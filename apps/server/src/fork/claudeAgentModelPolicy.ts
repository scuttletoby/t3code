/**
 * Fork: `modelPolicy` for calls that start Claude's own sub-agents, as each is made: the Agent tool
 * (Task in older Claude Code), Skill for a skill that forks or names a model or effort, and a slash
 * command's expansion, read like a Skill call. An alias matches a row naming it or its full id here.
 */
import type {
  HookCallback,
  HookCallbackMatcher,
  PreToolUseHookInput,
  UserPromptExpansionHookInput,
} from "@anthropic-ai/claude-agent-sdk";
import type { AgentInput } from "@anthropic-ai/claude-agent-sdk/sdk-tools";
import {
  type ModelPolicyRow,
  modelPolicyRowsText,
  modelPolicyStance,
  ProviderDriverKind,
} from "@t3tools/contracts";
import * as ModelCatalog from "@t3tools/provider-core/server/ModelCatalog";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";

import {
  BUNDLED_CLAUDE_MODEL_CATALOG,
  type ClaudeModelCatalog,
  resolveClaudeModelCatalog,
  resolveClaudeModelSlug,
} from "../provider/ClaudeModelCatalog.ts";
import { discoverClaudeSkills, parseSkillFrontmatter } from "../provider/Drivers/ClaudeSkills.ts";
import * as ServerSettings from "../serverSettings.ts";
import { makePickCheck, type PolicyRoute, type ServerPick } from "./modelPolicyCheck.ts";

const CLAUDE_DRIVER = "claudeAgent";
/** Claude Code's tools that start a sub-agent: Agent, and Task in older versions. */
export const CLAUDE_AGENT_TOOLS: ReadonlyArray<string> = ["Agent", "Task"];
/** Claude Code's tool that runs a skill, in a sub-agent when its frontmatter says `context: fork`. */
const CLAUDE_SKILL_TOOL = "Skill";

/** The Agent tool's model names and efforts (the SDK's `AgentInput`): a change there fails the typecheck. */
const AGENT_MODELS: Record<NonNullable<AgentInput["model"]>, true> = {
  sonnet: true,
  opus: true,
  haiku: true,
  fable: true,
};
const AGENT_EFFORTS: Record<NonNullable<AgentInput["effort"]>, true> = {
  low: true,
  medium: true,
  high: true,
  xhigh: true,
  max: true,
};

/**
 * The pick a Claude model name and effort make: `inherit` and a missing model name no model. An alias
 * is read as the full id this machine's Claude list maps it to, keeping the name given (`namedAs`),
 * so a row naming either matches.
 */
function claudeModelPick(catalog: ClaudeModelCatalog, model: unknown, effort: unknown): ServerPick {
  const named = typeof model === "string" ? model.trim() : "";
  const resolved =
    named === "" || named === "inherit" ? undefined : resolveClaudeModelSlug(catalog, named);
  return {
    driver: CLAUDE_DRIVER,
    model: resolved,
    ...(resolved !== undefined && resolved !== named ? { namedAs: named } : {}),
    // A value that is not a string reads as an effort with no name, which is refused.
    ...(effort === undefined || effort === null
      ? {}
      : { options: [{ id: "effort", value: effort }] }),
  };
}

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};

/** The pick an Agent call makes (a fork's too). */
export function claudeAgentCallPick(catalog: ClaudeModelCatalog, input: unknown): ServerPick {
  const args = record(input);
  return claudeModelPick(catalog, args.model, args.effort);
}

/**
 * What passes the rows on the Agent tool, which names only aliases: each alias whose name or full id
 * here a Claude row names, with the efforts the tool can name. None: says so, and where a row's model
 * can still run.
 */
function claudeAgentPassesText(
  catalog: ClaudeModelCatalog,
  allow: ReadonlyArray<ModelPolicyRow>,
): string {
  const aliases = Object.keys(AGENT_MODELS);
  const passes = aliases.flatMap((alias) => {
    const id = resolveClaudeModelSlug(catalog, alias);
    const rows = allow.filter(
      (row) => row.driver === CLAUDE_DRIVER && (row.model === alias || row.model === id),
    );
    const efforts = [
      ...new Set(
        rows.flatMap(
          (row) => row.efforts?.filter((one) => Object.hasOwn(AGENT_EFFORTS, one)) ?? [],
        ),
      ),
    ];
    const ways = [
      ...(efforts.length === 0 ? [] : [`effort ${efforts.join(", ")}`]),
      ...(rows.some((row) => row.efforts === undefined) ? ["no effort"] : []),
    ];
    return ways.length === 0
      ? []
      : [`model "${alias}"${id === alias ? "" : ` (${id} here)`} with ${ways.join(" or ")}`];
  });
  return passes.length > 0
    ? `Agent calls that pass: ${passes.join("; ")}.`
    : `No Agent call passes: no ${CLAUDE_DRIVER} row names a model that an Agent alias (${aliases.join(", ")}) runs here, at an effort the Agent tool can name. Rows: ${modelPolicyRowsText(allow)}. A row's model can still run as a task through delegate_task, which takes the full id.`;
}

/**
 * Claude Code's config folder for this call: the folder above `projects/` in the hook's transcript
 * path (`<config>/projects/<project>/<session>.jsonl`, or a sub-agent's
 * `<config>/projects/<project>/<session>/subagents/<agent>.jsonl`). `undefined` for another shape.
 */
export function claudeConfigDirOfTranscript(
  path: Path.Path,
  transcript: unknown,
): string | undefined {
  if (typeof transcript !== "string" || !path.isAbsolute(transcript)) return undefined;
  const up = (from: string, levels: number): string =>
    levels === 0 ? from : up(path.dirname(from), levels - 1);
  const subagent = path.basename(path.dirname(transcript)) === "subagents";
  const projects = up(transcript, subagent ? 4 : 2);
  return path.basename(projects) === "projects" ? path.dirname(projects) : undefined;
}

/**
 * A SKILL.md's frontmatter as T3's skill list reads it (`parseSkillFrontmatter`, which repairs the
 * unquoted `: ` in a value that Claude Code accepts); `undefined` when it cannot be read.
 */
function skillFrontmatter(
  text: string,
  parseYaml: typeof import("yaml").parse,
): Record<string, unknown> | undefined {
  // The skill list's own block match (ClaudeSkills.ts' FRONTMATTER_PATTERN); the parse is shared.
  const block = /^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/.exec(text);
  // Something that looks like frontmatter but is not read as such here may be read by Claude Code.
  if (block === null) return /^\uFEFF?\s*---/.test(text) ? undefined : {};
  const read = parseSkillFrontmatter(block[1] ?? "", parseYaml);
  return read.kind === "parsed" && !Array.isArray(read.record) ? read.record : undefined;
}

const unreadableSkill = (why: string): ServerPick => ({
  driver: CLAUDE_DRIVER,
  model: undefined,
  unreadable: `${why}, so T3 cannot tell whether it starts a sub-agent (context: fork) on a model outside the policy. Do the work without it, or a person puts a copy under another name in the project's .claude/skills that names a model from the rows in its frontmatter model and effort (some skills bundled with Claude Code cannot be replaced by a copy of the same name: Claude Code runs its own)`,
});

/** Where a skill runs from: a Skill tool call, or a slash command Claude Code expands. */
type SkillCall = {
  readonly raw: unknown;
  /** "the Skill call" or "the slash command", for the refusal. */
  readonly via: string;
} & Pick<PreToolUseHookInput, "transcript_path" | "cwd">;

/**
 * Where T3 reads a skill without a plugin prefix: its skill list's folders in its order (managed,
 * config, project), and the legacy command folders (`<name>.md` or `<name>/SKILL.md`, run as a skill
 * of that name). The hook does not see launch args, so `--add-dir` folders are not read, nor are the
 * folders above the project.
 */
function claudeSkillPlaces(
  path: Path.Path,
  platform: NodeJS.Platform,
  environment: NodeJS.ProcessEnv,
  configDir: string,
  cwd: string | undefined,
): { readonly skills: ReadonlyArray<string>; readonly commands: ReadonlyArray<string> } {
  // As `claudeManagedDirectory` in ClaudeSkills.ts (Windows keys read without case).
  const programFiles = Object.entries(environment)
    .find(([key]) => key.toLowerCase() === "programfiles")?.[1]
    ?.trim();
  const managed =
    platform === "darwin"
      ? "/Library/Application Support/ClaudeCode"
      : platform === "win32"
        ? programFiles
          ? path.join(programFiles, "ClaudeCode")
          : undefined
        : "/etc/claude-code";
  const under = (folder: string) => [
    ...(managed === undefined ? [] : [path.join(managed, ".claude", folder)]),
    path.join(configDir, folder),
    ...(cwd ? [path.join(cwd, ".claude", folder)] : []),
  ];
  return { skills: under("skills"), commands: under("commands") };
}

/** One copy of a skill: what it runs (`undefined` inline on the session's model), or unreadable. */
type SkillCopy =
  | { readonly kind: "read"; readonly pick: ServerPick | undefined; readonly text: string }
  | { readonly kind: "unreadable" };

const readSkillCopy = Effect.fn("readSkillCopy")(function* (
  catalog: ClaudeModelCatalog,
  file: string,
) {
  const fileSystem = yield* FileSystem.FileSystem;
  const text = yield* fileSystem.readFileString(file).pipe(Effect.orElseSucceed(() => undefined));
  const frontmatter =
    text === undefined
      ? undefined
      : skillFrontmatter(text, (yield* Effect.promise(() => import("yaml"))).parse);
  if (frontmatter === undefined) return { kind: "unreadable" } satisfies SkillCopy;
  const { context, model, effort } = frontmatter;
  const named = (value: unknown) => value !== undefined && value !== null;
  const shown = (value: unknown) => (typeof value === "string" ? value : JSON.stringify(value));
  const inline = context !== "fork" && !named(model) && !named(effort);
  return {
    kind: "read",
    pick: inline ? undefined : claudeModelPick(catalog, model, effort),
    text: inline
      ? "runs inline, names no model"
      : [
          context === "fork" ? "context: fork" : "inline",
          named(model) ? `model ${shown(model)}` : "no model",
          named(effort) ? `effort ${shown(effort)}` : "no effort",
        ].join(", "),
  } satisfies SkillCopy;
});

/** What a copy runs: its model (an alias as its full id here) and effort, or inline. */
const runsKey = (pick: ServerPick | undefined) =>
  pick === undefined ? "inline" : JSON.stringify([pick.model ?? null, pick.options ?? null]);

/**
 * The pick a skill run makes (`undefined`: inline on the session's model): T3's listed skill, else a
 * legacy command. Unreadable when not found or read, or when copies of the name in the places T3
 * reads differ, since Claude Code may run another copy than the one T3 reads first.
 */
const claudeSkillCallPick = Effect.fn("claudeSkillCallPick")(function* (
  catalog: ClaudeModelCatalog,
  input: SkillCall,
) {
  const fileSystem = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const raw = input.raw;
  const name = typeof raw === "string" ? raw.trim().replace(/^\//, "") : "";
  if (name === "") return unreadableSkill(`${input.via} names no skill`);
  const configDir = claudeConfigDirOfTranscript(path, input.transcript_path);
  if (configDir === undefined) {
    return unreadableSkill(`T3 cannot tell which Claude config folder holds the skill ${name}`);
  }
  const environment = yield* HostProcess.Environment;
  const skills = yield* discoverClaudeSkills({ homePath: configDir }, input.cwd, environment);
  const listed = skills.find((candidate) => candidate.name === name)?.path;
  // A plugin's skill is named with its plugin's prefix; a folder's by its folder, trimmed as the
  // skill list does, and a command by its file name or its folder's. A folder without a SKILL.md is
  // not a skill; a command in a subfolder is not read.
  const found: Array<string> = listed === undefined ? [] : [listed];
  if (!name.includes(":")) {
    const places = claudeSkillPlaces(
      path,
      yield* HostProcess.Platform,
      environment,
      configDir,
      input.cwd,
    );
    const entriesOf = (folder: string) =>
      fileSystem.readDirectory(folder).pipe(
        Effect.map((entries) => [...entries].sort()),
        Effect.orElseSucceed((): ReadonlyArray<string> => []),
      );
    const exists = (file: string) =>
      fileSystem.exists(file).pipe(Effect.orElseSucceed(() => false));
    for (const folder of places.skills) {
      for (const entry of yield* entriesOf(folder)) {
        if (entry.trim() !== name) continue;
        const file = path.join(folder, entry, "SKILL.md");
        if (!found.includes(file) && (yield* exists(file))) found.push(file);
      }
    }
    // A command is `<name>.md`, or a folder `<name>` with a SKILL.md (its file name in any case).
    for (const folder of places.commands) {
      for (const entry of yield* entriesOf(folder)) {
        if (entry === `${name}.md`) {
          const file = path.join(folder, entry);
          if (yield* exists(file)) found.push(file);
        } else if (entry === name) {
          for (const inner of yield* entriesOf(path.join(folder, entry))) {
            if (inner.toLowerCase() !== "skill.md") continue;
            const file = path.join(folder, entry, inner);
            if (yield* exists(file)) found.push(file);
          }
        }
      }
    }
  }
  const first = found[0];
  if (first === undefined) {
    return unreadableSkill(
      `T3 does not find the skill ${name} among Claude's skills it reads (managed, user, project and plugin skills, and commands named ${name}.md or ${name}/SKILL.md): a skill bundled with Claude Code, an MCP server's, or one in another folder cannot be read`,
    );
  }
  const copies: Array<{ readonly file: string; readonly copy: SkillCopy & { kind: "read" } }> = [];
  for (const file of found) {
    const copy = yield* readSkillCopy(catalog, file);
    if (copy.kind === "unreadable") {
      return unreadableSkill(
        file === first
          ? `T3 cannot read the frontmatter of the skill ${name}`
          : `T3 cannot read the frontmatter of the skill ${name} at ${file} (T3 reads ${first} first, and Claude Code may run it)`,
      );
    }
    copies.push({ file, copy });
  }
  if (new Set(copies.map(({ copy }) => runsKey(copy.pick))).size > 1) {
    const shown = copies.map(({ file, copy }) => `${file} (${copy.text})`).join("; ");
    return unreadableSkill(
      `the skill ${name} is in more than one place T3 reads, and the copies run differently: ${shown}. Claude Code may run another copy than the first one T3 lists`,
    );
  }
  return copies[0]!.copy.pick;
});

const deny = (reason: string) => ({
  hookSpecificOutput: {
    hookEventName: "PreToolUse" as const,
    permissionDecision: "deny" as const,
    permissionDecisionReason: reason,
  },
});

const note = (text: string) => ({
  hookSpecificOutput: { hookEventName: "PreToolUse" as const, additionalContext: text },
});

/** A slash command's expansion refused: Claude Code drops the prompt and shows the reason. */
const blockExpansion = (reason: string) => ({ decision: "block" as const, reason });

const expansionNote = (text: string) => ({
  hookSpecificOutput: { hookEventName: "UserPromptExpansion" as const, additionalContext: text },
});

/** The model policy's hooks a query opens with, one per event it reads. */
export interface ClaudeAgentModelPolicyHooks {
  /** Claude's Agent, Task and Skill tool calls. */
  readonly PreToolUse: HookCallbackMatcher;
  /**
   * A slash command's expansion: Claude Code runs a `/name` skill (with its `context: fork`,
   * `model` and `effort`) without a Skill tool call, so PreToolUse never sees it.
   */
  readonly UserPromptExpansion: HookCallbackMatcher;
}

/**
 * Only an enforced or unreadable policy should block on hook errors or timeouts. Omit
 * onFailure in other modes so older Claude Code versions can still open the query.
 */
export const makeClaudeAgentModelPolicyHook = Effect.gen(function* () {
  const check = yield* makePickCheck;
  const settings = yield* Effect.serviceOption(ServerSettings.ServerSettingsService);
  const catalogService = yield* Effect.serviceOption(ModelCatalog.ModelCatalog);
  const fileSystem = yield* Effect.serviceOption(FileSystem.FileSystem);
  const path = yield* Effect.serviceOption(Path.Path);
  const loadCatalog = Option.match(catalogService, {
    onNone: () => Effect.succeed(BUNDLED_CLAUDE_MODEL_CATALOG),
    onSome: (service) =>
      service.current(ProviderDriverKind.make(CLAUDE_DRIVER)).pipe(
        Effect.map(resolveClaudeModelCatalog),
        Effect.orElseSucceed(() => BUNDLED_CLAUDE_MODEL_CATALOG),
      ),
  });
  const readSkill = (catalog: ClaudeModelCatalog, input: SkillCall) =>
    Option.isSome(fileSystem) && Option.isSome(path)
      ? claudeSkillCallPick(catalog, input).pipe(
          Effect.provideService(FileSystem.FileSystem, fileSystem.value),
          Effect.provideService(Path.Path, path.value),
        )
      : Effect.succeed(unreadableSkill("T3 cannot read files here"));
  const run = Effect.runPromiseWith(yield* Effect.context<never>());

  /** A refusal's text, from the policy check's failure. */
  const refusal = {
    OrchestratorMcpFailure: (failure: { readonly message: string }) =>
      Effect.succeed({ refuse: failure.message }),
  };
  const couldNotCheck =
    "Model policy: T3 could not check this call against the model policy, so it refused it. Try again; if it stays, name a model and effort from the policy's rows.";

  const isEnforceOrUnreadable = Option.match(settings, {
    onNone: () => Effect.succeed(false),
    onSome: (service) =>
      Effect.map(Effect.exit(service.getSettings), (read) =>
        Exit.isSuccess(read) ? modelPolicyStance(read.value.modelPolicy).mode === "enforce" : true,
      ),
  });

  const toolHook: HookCallback = async (input) => {
    try {
      if (input.hook_event_name !== "PreToolUse") return {};
      const skill = input.tool_name === CLAUDE_SKILL_TOOL;
      if (!skill && !CLAUDE_AGENT_TOOLS.includes(input.tool_name)) return {};
      // Read only while a policy is on: `check` skips it when off.
      const readPick = Effect.flatMap(loadCatalog, (catalog) =>
        skill
          ? readSkill(catalog, {
              raw: record(input.tool_input).skill,
              via: "the Skill call",
              transcript_path: input.transcript_path,
              cwd: input.cwd,
            })
          : Effect.succeed({
              ...claudeAgentCallPick(catalog, input.tool_input),
              allowedText: (allow: ReadonlyArray<ModelPolicyRow>) =>
                claudeAgentPassesText(catalog, allow),
            }),
      );
      const route: PolicyRoute = skill ? "Skill" : "Agent";
      const answer = await run(
        check(route, readPick).pipe(
          Effect.map((text) => ({ note: text })),
          Effect.catchTags(refusal),
        ),
      );
      if ("refuse" in answer) return deny(answer.refuse);
      return answer.note === undefined ? {} : note(answer.note);
    } catch {
      const refuse = await run(isEnforceOrUnreadable).catch(() => true);
      return refuse ? deny(couldNotCheck) : {};
    }
  };

  // A slash command is read as the skill of its name, like a Skill call (a legacy command too): one
  // T3 does not find (a command bundled with Claude Code, a plugin's) is unreadable, so `enforce`
  // refuses it. An MCP server's prompt runs inline on the session's model and is not read.
  const expansionHook: HookCallback = async (input) => {
    try {
      if (input.hook_event_name !== "UserPromptExpansion") return {};
      const expansion: UserPromptExpansionHookInput = input;
      if (expansion.expansion_type !== "slash_command") return {};
      const readPick = Effect.flatMap(loadCatalog, (catalog) =>
        readSkill(catalog, {
          raw: expansion.command_name,
          via: "the slash command",
          transcript_path: expansion.transcript_path,
          cwd: expansion.cwd,
        }),
      );
      const answer = await run(
        check("Skill", readPick).pipe(
          Effect.map((text) => ({ note: text })),
          Effect.catchTags(refusal),
        ),
      );
      if ("refuse" in answer) return blockExpansion(answer.refuse);
      return answer.note === undefined ? {} : expansionNote(answer.note);
    } catch {
      const refuse = await run(isEnforceOrUnreadable).catch(() => true);
      return refuse ? blockExpansion(couldNotCheck) : {};
    }
  };

  const matchers = (onFailure: HookCallbackMatcher["onFailure"]): ClaudeAgentModelPolicyHooks => ({
    PreToolUse: {
      matcher: `^(${[...CLAUDE_AGENT_TOOLS, CLAUDE_SKILL_TOOL].join("|")})$`,
      hooks: [toolHook],
      ...(onFailure === undefined ? {} : { onFailure }),
    },
    // Every command: a matcher here would be read against the command's name.
    UserPromptExpansion: {
      hooks: [expansionHook],
      ...(onFailure === undefined ? {} : { onFailure }),
    },
  });
  return Effect.map(isEnforceOrUnreadable, (block) => matchers(block ? "block" : undefined));
});
