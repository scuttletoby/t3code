/**
 * Fork: the model policy's check of Claude's own Agent and Skill tools (claudeAgentModelPolicy.ts):
 * each policy state, the alias read as the full id and a row naming the alias, a fork, a skill that
 * runs in a sub-agent, and failing closed. The adapter test (claudeMcpProfile.adapter.test.ts) shows
 * every Claude query carries the hook once.
 */
// oxlint-disable effecttsgo/node-builtin-import -- file names as the policy writes them on each system.
import * as NodePath from "node:path";

import * as NodeServices from "@effect/platform-node/NodeServices";
import type { HookInput } from "@anthropic-ai/claude-agent-sdk";
import { assert, describe, it } from "@effect/vitest";
import {
  DEFAULT_SERVER_SETTINGS,
  MODEL_POLICY_START_ROWS,
  type ServerSettings,
} from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";

import { BUNDLED_CLAUDE_MODEL_CATALOG } from "../provider/ClaudeModelCatalog.ts";
import * as ServerSettingsService from "../serverSettings.ts";
import {
  CLAUDE_AGENT_TOOLS,
  claudeAgentCallPick,
  claudeConfigDirOfTranscript,
  makeClaudeAgentModelPolicyHook,
} from "./claudeAgentModelPolicy.ts";

type Policy = ServerSettings["modelPolicy"];
const policy = (mode: string, allow: unknown = MODEL_POLICY_START_ROWS) =>
  ({ mode, allow }) as unknown as Policy;
const ENFORCE = policy("enforce");
const ADVISE = policy("advise");
const OFF = policy("off");
/** Rows saved before the Agent tool was checked that name the alias, as Settings lets a person save. */
const ALIAS_ROWS = [{ driver: "claudeAgent", model: "opus", efforts: ["high"] }];

/** Where the call runs: Claude's transcript (under its config folder) and the session's folder. */
interface Place {
  readonly transcript: string;
  readonly cwd: string;
}
const NOWHERE: Place = { transcript: "/tmp/t.jsonl", cwd: "/workspace" };

const callInput = (toolInput: unknown, tool = "Agent", place = NOWHERE) =>
  ({
    hook_event_name: "PreToolUse",
    tool_name: tool,
    tool_input: toolInput,
    tool_use_id: "toolu_agent",
    session_id: "s",
    transcript_path: place.transcript,
    cwd: place.cwd,
  }) as unknown as HookInput;

type Settings = Policy | "no-settings" | "unreadable" | { readonly held: unknown };

/** Under these settings (`no-settings`: a host without them), with a file system. */
const withSettings =
  (modelPolicy: Settings, environment: NodeJS.ProcessEnv = {}) =>
  <A, E, R>(effect: Effect.Effect<A, E, R>) =>
    (modelPolicy === "no-settings"
      ? effect
      : modelPolicy === "unreadable"
        ? Effect.provideService(effect, ServerSettingsService.ServerSettingsService, {
            getSettings: Effect.die("settings read failed"),
          } as never)
        : "held" in modelPolicy
          ? // As the server holds a policy from the file that does not parse.
            Effect.provideService(effect, ServerSettingsService.ServerSettingsService, {
              getSettings: Effect.succeed({
                ...DEFAULT_SERVER_SETTINGS,
                modelPolicy: modelPolicy.held,
              }),
            } as never)
          : Effect.provide(effect, ServerSettingsService.layerTest({ modelPolicy } as never))
    ).pipe(
      // No managed folder unless the environment names ProgramFiles: the host's skills are not read.
      Effect.provideService(HostProcess.Platform, "win32"),
      Effect.provideService(HostProcess.Environment, environment),
      Effect.provide(NodeServices.layer),
    );

/** The PreToolUse matcher a query opens with, under these settings. */
const matcherFor = (modelPolicy: Settings) =>
  Effect.flatten(makeClaudeAgentModelPolicyHook).pipe(
    Effect.map((hooks) => hooks.PreToolUse),
    withSettings(modelPolicy),
  );

/** The UserPromptExpansion matcher a query opens with, under these settings. */
const expansionMatcherFor = (modelPolicy: Settings) =>
  Effect.flatten(makeClaudeAgentModelPolicyHook).pipe(
    Effect.map((hooks) => hooks.UserPromptExpansion),
    withSettings(modelPolicy),
  );

/** The hook's answer for one call, under these settings. */
const answer = (
  modelPolicy: Settings,
  toolInput: unknown,
  tool = "Agent",
  place = NOWHERE,
  environment: NodeJS.ProcessEnv = {},
) =>
  Effect.gen(function* () {
    const matcher = (yield* Effect.flatten(makeClaudeAgentModelPolicyHook)).PreToolUse;
    return yield* Effect.promise(() =>
      matcher.hooks[0]!(callInput(toolInput, tool, place), "toolu_agent", {
        signal: new AbortController().signal,
      }),
    );
  }).pipe(withSettings(modelPolicy, environment));

/** A slash command Claude Code expands (`/name args`), as its UserPromptExpansion hook gets it. */
const expansionInput = (
  name: unknown,
  place = NOWHERE,
  type: "slash_command" | "mcp_prompt" = "slash_command",
) =>
  ({
    hook_event_name: "UserPromptExpansion",
    expansion_type: type,
    command_name: name,
    command_args: "go",
    command_source: "projectSettings",
    prompt: `/${String(name)} go`,
    session_id: "s",
    transcript_path: place.transcript,
    cwd: place.cwd,
  }) as unknown as HookInput;

/** The UserPromptExpansion hook's answer for one command, under these settings. */
const expansionAnswer = (
  modelPolicy: Settings,
  name: unknown,
  place = NOWHERE,
  type: "slash_command" | "mcp_prompt" = "slash_command",
) =>
  Effect.gen(function* () {
    const matcher = yield* expansionMatcherFor(modelPolicy);
    return yield* Effect.promise(() =>
      matcher.hooks[0]!(expansionInput(name, place, type), undefined, {
        signal: new AbortController().signal,
      }),
    );
  });

const blocked = (output: unknown) => (output as { decision?: string }).decision;
const blockReason = (output: unknown) => (output as { reason?: string }).reason ?? "";

const decision = (output: unknown) =>
  (output as { hookSpecificOutput?: { permissionDecision?: string } }).hookSpecificOutput
    ?.permissionDecision;
const reason = (output: unknown) =>
  (output as { hookSpecificOutput?: { permissionDecisionReason?: string } }).hookSpecificOutput
    ?.permissionDecisionReason ?? "";
const context = (output: unknown) =>
  (output as { hookSpecificOutput?: { additionalContext?: string } }).hookSpecificOutput
    ?.additionalContext;

const START_PASSES =
  'Agent calls that pass: model "opus" (claude-opus-5-6 here) with effort high, xhigh; model "fable" (claude-fable-5-2 here) with effort high, xhigh.';

describe("claudeAgentCallPick", () => {
  it("reads the alias as the full id this machine's Claude list maps it to, keeping the alias", () => {
    assert.deepStrictEqual(
      claudeAgentCallPick(BUNDLED_CLAUDE_MODEL_CATALOG, { model: "opus", effort: "high" }),
      {
        driver: "claudeAgent",
        model: "claude-opus-5-6",
        namedAs: "opus",
        options: [{ id: "effort", value: "high" }],
      },
    );
    // A name the list does not map stays as given; inherit and none name no model.
    assert.deepStrictEqual(claudeAgentCallPick(BUNDLED_CLAUDE_MODEL_CATALOG, { model: "x-1" }), {
      driver: "claudeAgent",
      model: "x-1",
    });
    for (const input of [{}, { model: "inherit" }, { model: " " }, null, "text"]) {
      assert.isUndefined(claudeAgentCallPick(BUNDLED_CLAUDE_MODEL_CATALOG, input)?.model);
    }
    // A fork is read like any call (Claude runs it on the session's model; the owner's decision
    // and the model guard still have every call name an allowed one).
    assert.strictEqual(
      claudeAgentCallPick(BUNDLED_CLAUDE_MODEL_CATALOG, { subagent_type: "fork", model: "sonnet" })
        .model,
      "claude-sonnet-5-6",
    );
  });
});

describe("the Agent tool under the model policy (#128)", () => {
  it.effect("enforce: refuses a model outside the rows, an effort it does not allow, or none", () =>
    Effect.gen(function* () {
      for (const [input, why] of [
        [{ model: "sonnet", effort: "high" }, "claude-sonnet-5-6 (claudeAgent) is in no row"],
        [{ model: "opus", effort: "max" }, "claude-opus-5-6 does not allow effort max"],
        [
          { model: "opus" },
          "claude-opus-5-6 needs an effort from its row, and the pick names none",
        ],
        [{ effort: "high" }, "the call names no model"],
        [{ model: "inherit", effort: "high" }, "the call names no model"],
        [
          { model: "opus", effort: 3 },
          "claude-opus-5-6's effort option effort holds no effort name",
        ],
      ] as const) {
        // Runs again: the same answer.
        for (const _ of [1, 2]) {
          const output = yield* answer(ENFORCE, input);
          assert.strictEqual(decision(output), "deny", JSON.stringify(input));
          assert.include(reason(output), `Model policy refused this pick: ${why}.`);
          // The refusal says what passes on this tool, which names only aliases.
          assert.include(reason(output), START_PASSES);
          assert.include(
            reason(output),
            "Name one of these models in the Agent call's model, with one of its efforts in effort.",
          );
        }
      }
      // Task (older Claude Code) is read alike.
      assert.strictEqual(
        decision(yield* answer(ENFORCE, { model: "sonnet", effort: "high" }, "Task")),
        "deny",
      );
    }),
  );

  it.effect("enforce: an inside pick runs with its row's useFor; other tools pass", () =>
    Effect.gen(function* () {
      const inside = yield* answer(ENFORCE, { model: "opus", effort: "high" });
      assert.isUndefined(decision(inside));
      assert.strictEqual(
        context(inside),
        "Model policy: claude-opus-5-6 is for general coding, planning, and reviews.",
      );
      // The full id reads the same as its alias; an older id the alias no longer runs stays its own row.
      assert.isUndefined(
        decision(yield* answer(ENFORCE, { model: "claude-fable-5-2", effort: "xhigh" })),
      );
      assert.isUndefined(
        decision(yield* answer(ENFORCE, { model: "claude-opus-5-5", effort: "high" })),
      );
      // A fork must name an allowed model too: none is refused, an inside one runs.
      assert.strictEqual(decision(yield* answer(ENFORCE, { subagent_type: "fork" })), "deny");
      assert.isUndefined(
        decision(yield* answer(ENFORCE, { subagent_type: "fork", model: "opus", effort: "high" })),
      );
      assert.deepStrictEqual(yield* answer(ENFORCE, { command: "ls" }, "Bash"), {});
      assert.deepStrictEqual(CLAUDE_AGENT_TOOLS, ["Agent", "Task"]);
    }),
  );

  it.effect("a row saved with the alias matches the alias the call names, in both modes", () =>
    Effect.gen(function* () {
      for (const mode of ["enforce", "advise"]) {
        const rows = policy(mode, ALIAS_ROWS);
        // Old state: a row saved as `opus` lets the Agent call `opus` run, as delegate_task does.
        const inside = yield* answer(rows, { model: "opus", effort: "high" });
        assert.isUndefined(decision(inside), mode);
        assert.isUndefined(context(inside), mode);
        const outside = yield* answer(rows, { model: "sonnet", effort: "high" });
        const text = mode === "enforce" ? reason(outside) : (context(outside) ?? "");
        assert.strictEqual(decision(outside), mode === "enforce" ? "deny" : undefined);
        assert.include(
          text,
          'Agent calls that pass: model "opus" (claude-opus-5-6 here) with effort high.',
        );
        // The effort is still the row's.
        const effort = yield* answer(rows, { model: "opus", effort: "max" });
        assert.strictEqual(decision(effort), mode === "enforce" ? "deny" : undefined);
      }
      // A full-id row matches the alias that names it (both modes: the start rows above).
      const advised = yield* answer(ADVISE, { model: "fable", effort: "high" });
      assert.isUndefined(decision(advised));
      assert.notInclude(context(advised) ?? "", "outside the policy");
    }),
  );

  it.effect(
    "rows no alias reaches: the refusal says no Agent call passes and what still runs",
    () =>
      Effect.gen(function* () {
        const rows = policy("enforce", [
          { driver: "claudeAgent", model: "claude-opus-4-7", efforts: ["high"] },
          { driver: "claudeAgent", model: "opus", efforts: ["ultracode"] },
          { driver: "codex", model: "gpt-5.5", efforts: ["high"] },
        ]);
        const output = yield* answer(rows, { model: "opus", effort: "high" });
        assert.strictEqual(decision(output), "deny");
        assert.include(
          reason(output),
          "No Agent call passes: no claudeAgent row names a model that an Agent alias (sonnet, opus, haiku, fable) runs here, at an effort the Agent tool can name.",
        );
        assert.include(reason(output), "through delegate_task, which takes the full id");
      }),
  );

  it.effect("advise runs it with a note; off and a host without settings check nothing", () =>
    Effect.gen(function* () {
      const advised = yield* answer(ADVISE, { model: "sonnet", effort: "high" });
      assert.isUndefined(decision(advised));
      assert.include(
        context(advised) ?? "",
        "Model policy (advise): this pick is outside the policy",
      );
      assert.deepStrictEqual(yield* answer(OFF, { model: "sonnet" }), {});
      assert.deepStrictEqual(yield* answer("no-settings", { model: "sonnet" }), {});
    }),
  );

  it.effect("fails closed: unreadable policy or settings, and a check that throws, refuse", () =>
    Effect.gen(function* () {
      const bad = yield* answer(
        { held: { mode: "enforce", allow: [], unreadable: { mode: "on", allow: "x" } } },
        { model: "opus", effort: "high" },
      );
      assert.strictEqual(decision(bad), "deny");
      assert.include(reason(bad), "does not parse), so every agent pick is refused");
      // A settings read that dies: the hook refuses rather than letting the call through.
      const died = yield* answer("unreadable", { model: "opus", effort: "high" });
      assert.strictEqual(decision(died), "deny");
      const matcher = yield* matcherFor(ENFORCE);
      const throwing = {
        hook_event_name: "PreToolUse",
        get tool_name(): string {
          throw new Error("malformed hook input");
        },
      } as unknown as HookInput;
      const output = yield* Effect.promise(() =>
        matcher.hooks[0]!(throwing, undefined, { signal: new AbortController().signal }),
      );
      assert.strictEqual(decision(output), "deny");
      assert.include(reason(output), "could not check this call");
    }),
  );

  it.effect(
    "a hook that fails or times out refuses only under enforce or unreadable (onFailure block), never under advise",
    () =>
      Effect.gen(function* () {
        for (const settings of [ENFORCE, "unreadable"] as const) {
          assert.strictEqual((yield* matcherFor(settings)).onFailure, "block", String(settings));
          const expansion = yield* expansionMatcherFor(settings);
          assert.strictEqual(expansion.onFailure, "block", String(settings));
        }
        // Advise and off: never block, so advise warns without refusing and older Claude Code still runs.
        for (const settings of [ADVISE, OFF, "no-settings"] as const) {
          assert.isUndefined((yield* matcherFor(settings)).onFailure, String(settings));
          assert.notProperty(yield* expansionMatcherFor(settings), "onFailure", String(settings));
        }
        assert.strictEqual((yield* matcherFor(ENFORCE)).matcher, "^(Agent|Task|Skill)$");
        // Every command: a matcher there would be read against the command's name.
        assert.notProperty(yield* expansionMatcherFor(ENFORCE), "matcher");
      }),
  );
});

describe("claudeConfigDirOfTranscript", () => {
  it.effect("reads the config folder above projects/, for a session and a sub-agent", () =>
    Effect.gen(function* () {
      const path = yield* Path.Path;
      assert.strictEqual(
        claudeConfigDirOfTranscript(path, "/h/.claude/projects/-w/s.jsonl"),
        "/h/.claude",
      );
      assert.strictEqual(
        claudeConfigDirOfTranscript(path, "/h/cfg/projects/-w/s/subagents/agent-a.jsonl"),
        "/h/cfg",
      );
      for (const odd of ["/tmp/t.jsonl", "relative/projects/-w/s.jsonl", undefined, 3]) {
        assert.isUndefined(claudeConfigDirOfTranscript(path, odd), String(odd));
      }
    }).pipe(Effect.provide(NodeServices.layer)),
  );
});

describe("a skill that starts a sub-agent under the model policy (#128)", () => {
  /** A config folder and a project, each with skills; the call's place in that project. */
  const fixture = Effect.gen(function* () {
    const fileSystem = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const root = yield* fileSystem.makeTempDirectoryScoped({ prefix: "t3-policy-skills-" });
    const config = path.join(root, "claude");
    const project = path.join(root, "project");
    const write = (dir: string, name: string, text: string) =>
      Effect.gen(function* () {
        yield* fileSystem.makeDirectory(path.join(dir, name), { recursive: true });
        yield* fileSystem.writeFileString(path.join(dir, name, "SKILL.md"), text);
      });
    const user = path.join(config, "skills");
    const own = path.join(project, ".claude", "skills");
    yield* write(user, "fork-opus", "---\ncontext: fork\nmodel: opus\neffort: high\n---\nDo it.");
    yield* write(user, "fork-sonnet", "---\ncontext: fork\nmodel: sonnet\neffort: high\n---\n");
    yield* write(user, "fork-none", "---\ncontext: fork\nagent: Explore\n---\nLook.");
    yield* write(user, "fork-inherit", "---\ncontext: fork\nmodel: inherit\neffort: high\n---\n");
    yield* write(user, "inline", "---\ndescription: plain\n---\nInline.");
    yield* write(user, "no-frontmatter", "Just text.");
    yield* write(user, "inline-model", "---\nmodel: claude-sonnet-5-5\neffort: high\n---\n");
    // Frontmatter that does not start the file: Claude Code may still read it.
    yield* write(user, "late", "\n---\ncontext: fork\nmodel: sonnet\n---\n");
    yield* write(user, "bad-yaml", "---\ncontext: fork\ncontext: inline\n---\n");
    // An unquoted ": " in a value: Claude Code and T3's skill list read it (its repair step).
    const colon = "description: Review the code: bugs and style";
    yield* write(user, "inline-colon", `---\n${colon}\n---\nInline.`);
    yield* write(user, "fork-colon", `---\n${colon}\ncontext: fork\nmodel: sonnet\n---\n`);
    // The list's second repair quotes a value starting with "[": read as the model "[opus".
    yield* write(user, "colon-broken", `---\n${colon}\ncontext: fork\nmodel: [opus\n---\n`);
    yield* write(own, "project-fork", "---\ncontext: fork\nmodel: haiku\neffort: high\n---\n");
    yield* write(
      own,
      "project-alias",
      '---\ncontext: "fork"\nmodel: "fable"\neffort: xhigh\n---\n',
    );
    // The same name in more than one place T3 reads.
    const opusHigh = "---\ncontext: fork\nmodel: opus\neffort: high\n---\n";
    const managed = path.join(root, "pf", "ClaudeCode", ".claude", "skills");
    for (const dir of [user, own]) yield* write(dir, "twice-same", opusHigh);
    yield* write(
      own,
      "twice-alias",
      "---\ncontext: fork\nmodel: claude-opus-5-6\neffort: high\n---\n",
    );
    yield* write(user, "twice-alias", opusHigh);
    yield* write(user, "twice-diff", opusHigh);
    yield* write(own, "twice-diff", "---\ncontext: fork\nmodel: sonnet\neffort: high\n---\n");
    yield* write(user, "twice-inline", "---\ndescription: plain\n---\nInline.");
    yield* write(own, "twice-inline", opusHigh);
    // T3's list drops a copy it cannot parse and takes the next; Claude Code may run the first.
    yield* write(user, "twice-dropped", "---\ncontext: fork\ncontext: inline\n---\n");
    yield* write(own, "twice-dropped", opusHigh);
    yield* write(user, "twice-late", "\n---\ncontext: fork\nmodel: sonnet\n---\n");
    yield* write(user, "twice-late-first", opusHigh);
    yield* write(own, "twice-late-first", "\n---\ncontext: fork\nmodel: sonnet\n---\n");
    yield* write(managed, "fenced", "---\ncontext: fork\ncontext: inline\n---\n");
    yield* write(user, "fenced", opusHigh);
    // A folder without a SKILL.md is not a skill.
    yield* fileSystem.makeDirectory(path.join(own, "fork-opus"), { recursive: true });
    // Legacy commands (`<name>.md`): Claude Code runs each as a skill of that name.
    const command = (dir: string, name: string, text: string) =>
      Effect.gen(function* () {
        yield* fileSystem.makeDirectory(dir, { recursive: true });
        yield* fileSystem.writeFileString(path.join(dir, `${name}.md`), text);
      });
    const userCommands = path.join(config, "commands");
    const ownCommands = path.join(project, ".claude", "commands");
    const sonnetFork = "---\ncontext: fork\nmodel: sonnet\neffort: high\n---\n";
    yield* command(userCommands, "cmd-opus", opusHigh);
    yield* command(userCommands, "cmd-sonnet", sonnetFork);
    yield* command(ownCommands, "cmd-plain", "Review the diff.");
    yield* command(ownCommands, "cmd-alias", "---\nmodel: fable\neffort: xhigh\n---\nGo.");
    yield* command(userCommands, "cmd-late", "\n---\ncontext: fork\nmodel: sonnet\n---\n");
    yield* command(userCommands, "cmd-twice", opusHigh);
    yield* command(ownCommands, "cmd-twice", sonnetFork);
    yield* command(userCommands, "cmd-twice-same", opusHigh);
    yield* command(ownCommands, "cmd-twice-same", opusHigh);
    // A skill and a command of one name.
    yield* write(user, "both-same", opusHigh);
    yield* command(ownCommands, "both-same", opusHigh);
    yield* write(user, "both-diff", opusHigh);
    yield* command(userCommands, "both-diff", sonnetFork);
    // A skill T3's list drops, with a command of its name: Claude Code may run either.
    yield* write(user, "dropped-cmd", "---\ncontext: fork\ncontext: inline\n---\n");
    yield* command(userCommands, "dropped-cmd", opusHigh);
    // A command in a subfolder is not read.
    yield* command(path.join(userCommands, "frontend"), "nested", opusHigh);
    // A command written as a folder (`commands/<name>/SKILL.md`, the file name in any case) is a
    // command of the folder's name, one more copy of it.
    const folderCommand = (dir: string, name: string, file: string, text: string) =>
      Effect.gen(function* () {
        yield* fileSystem.makeDirectory(path.join(dir, name), { recursive: true });
        yield* fileSystem.writeFileString(path.join(dir, name, file), text);
      });
    yield* folderCommand(ownCommands, "cmd-folder", "skill.md", opusHigh);
    yield* command(userCommands, "cmd-folder-diff", opusHigh);
    yield* folderCommand(ownCommands, "cmd-folder-diff", "SKILL.md", sonnetFork);
    return {
      programFiles: path.join(root, "pf"),
      session: { transcript: path.join(config, "projects", "-p", "s.jsonl"), cwd: project },
      subagent: {
        transcript: path.join(config, "projects", "-p", "s", "subagents", "agent-a.jsonl"),
        cwd: project,
      },
    };
  });
  const skill = (settings: Settings, name: unknown, place: Place) =>
    answer(settings, { skill: name }, "Skill", place);

  it.effect("enforce: checks the frontmatter of a skill that runs forked or names a model", () =>
    Effect.gen(function* () {
      const { session, subagent } = yield* fixture;
      // Inside the rows, by alias or full id, from the user's skills or the project's.
      for (const name of ["fork-opus", "/fork-opus", "project-alias"]) {
        for (const place of [session, subagent]) {
          assert.isUndefined(decision(yield* skill(ENFORCE, name, place)), name);
        }
      }
      // Runs inline and names no model: it runs on the session's own model, nothing to check.
      for (const name of ["inline", "no-frontmatter", "inline-colon"]) {
        assert.deepStrictEqual(yield* skill(ENFORCE, name, session), {}, name);
        assert.deepStrictEqual(yield* skill(ADVISE, name, session), {}, name);
      }
      for (const [name, why] of [
        ["fork-sonnet", "claude-sonnet-5-6 (claudeAgent) is in no row"],
        ["fork-none", "the call names no model"],
        ["fork-inherit", "the call names no model"],
        ["inline-model", "claude-sonnet-5-5 (claudeAgent) is in no row"],
        ["fork-colon", "claude-sonnet-5-6 (claudeAgent) is in no row"],
        ["colon-broken", "[opus (claudeAgent) is in no row"],
        ["project-fork", "claude-haiku-5-5 (claudeAgent) is in no row"],
      ] as const) {
        // Runs again: the same answer.
        for (const _ of [1, 2]) {
          const output = yield* skill(ENFORCE, name, session);
          assert.strictEqual(decision(output), "deny", name);
          assert.include(reason(output), `Model policy refused this pick: ${why}.`, name);
          assert.include(reason(output), "the skill's frontmatter: model", name);
        }
      }
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("fails closed: a skill T3 cannot find or read is refused under enforce", () =>
    Effect.gen(function* () {
      const { session } = yield* fixture;
      for (const [name, place, why] of [
        ["simplify", session, "T3 does not find the skill simplify among Claude's skills"],
        ["", session, "the Skill call names no skill"],
        [3, session, "the Skill call names no skill"],
        ["late", session, "T3 cannot read the frontmatter of the skill late"],
        // T3's list drops these; the hook reads them where they are.
        ["bad-yaml", session, "T3 cannot read the frontmatter of the skill bad-yaml"],
        [
          "fork-opus",
          { ...session, transcript: "/elsewhere/t.jsonl" },
          "T3 cannot tell which Claude config folder holds the skill fork-opus",
        ],
      ] as const) {
        const output = yield* skill(ENFORCE, name, place);
        assert.strictEqual(decision(output), "deny", String(name));
        assert.include(reason(output), `Model policy refused this call (fail closed): ${why}`);
      }
      // The way out names a copy under another name: Claude Code runs some bundled skills
      // (cannotBeShadowed) over a project copy of the same name, which T3 would read.
      const wayOut = reason(yield* skill(ENFORCE, "simplify", session)) ?? "";
      assert.include(wayOut, "under another name");
      assert.include(wayOut, "cannot be replaced by a copy of the same name");
      // Advise runs it with a note; off reads nothing.
      const advised = yield* skill(ADVISE, "simplify", session);
      assert.isUndefined(decision(advised));
      assert.include(context(advised) ?? "", "Model policy (advise): T3 does not find the skill");
      assert.deepStrictEqual(yield* skill(OFF, "fork-sonnet", session), {});
      assert.deepStrictEqual(yield* skill("no-settings", "simplify", session), {});
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("a name in two places T3 reads runs only when every copy reads the same", () =>
    Effect.gen(function* () {
      const { session, programFiles } = yield* fixture;
      const atHost = { ProgramFiles: programFiles };
      // Each copy runs the same model and effort (by alias or full id), or a project folder has
      // no SKILL.md: read as one skill.
      for (const name of ["twice-same", "twice-alias", "fork-opus"]) {
        assert.isUndefined(decision(yield* skill(ENFORCE, name, session)), name);
        assert.isUndefined(blocked(yield* expansionAnswer(ENFORCE, name, session)), name);
      }
      for (const [name, why, environment] of [
        ["twice-diff", "the skill twice-diff is in more than one place T3 reads", {}],
        ["twice-inline", "the skill twice-inline is in more than one place T3 reads", {}],
        ["twice-dropped", "T3 cannot read the frontmatter of the skill twice-dropped at", {}],
        ["twice-late-first", "T3 cannot read the frontmatter of the skill twice-late-first at", {}],
        ["fenced", "T3 cannot read the frontmatter of the skill fenced at", atHost],
      ] as const) {
        const output = yield* answer(ENFORCE, { skill: name }, "Skill", session, environment);
        assert.strictEqual(decision(output), "deny", name);
        assert.include(reason(output), `Model policy refused this call (fail closed): ${why}`);
        assert.include(reason(output), "Claude Code may run", name);
      }
      // Without the managed folder, the user's copy is the only one.
      assert.isUndefined(decision(yield* skill(ENFORCE, "fenced", session)));
      // Each copy is named, so a person can tell which one to fix.
      const diff = reason(yield* skill(ENFORCE, "twice-diff", session));
      assert.include(
        diff,
        `${NodePath.join("skills", "twice-diff", "SKILL.md")} (context: fork, model opus, effort high)`,
      );
      assert.include(diff, "(context: fork, model sonnet, effort high)");
      // A copy T3 lists first that it cannot read still says so, as before.
      assert.include(
        reason(yield* skill(ENFORCE, "twice-late", session)),
        "T3 cannot read the frontmatter of the skill twice-late",
      );
      // The slash command reads the same; advise runs it with a note.
      assert.strictEqual(blocked(yield* expansionAnswer(ENFORCE, "twice-diff", session)), "block");
      const advised = yield* skill(ADVISE, "twice-diff", session);
      assert.isUndefined(decision(advised));
      assert.include(context(advised) ?? "", "is in more than one place T3 reads");
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  // Claude Code runs a legacy command (`.claude/commands/<name>.md`) as a skill of that name,
  // with the same frontmatter, by a Skill call or a slash command.
  it.effect(
    "a legacy command is read like a skill, and must agree with each copy of its name",
    () =>
      Effect.gen(function* () {
        const { session, subagent } = yield* fixture;
        // Inside the rows (the config folder's or the project's), or inline naming no model: runs.
        for (const name of [
          "cmd-opus",
          "/cmd-opus",
          "cmd-alias",
          "cmd-twice-same",
          "both-same",
          "cmd-folder",
        ]) {
          for (const place of [session, subagent]) {
            assert.isUndefined(decision(yield* skill(ENFORCE, name, place)), name);
            assert.isUndefined(blocked(yield* expansionAnswer(ENFORCE, name, place)), name);
          }
        }
        assert.deepStrictEqual(yield* skill(ENFORCE, "cmd-plain", session), {});
        assert.deepStrictEqual(yield* expansionAnswer(ENFORCE, "cmd-plain", session), {});
        // Outside the rows: refused with the rows, as a skill is.
        const outside = yield* skill(ENFORCE, "cmd-sonnet", session);
        assert.strictEqual(decision(outside), "deny");
        assert.include(
          reason(outside),
          "Model policy refused this pick: claude-sonnet-5-6 (claudeAgent) is in no row.",
        );
        assert.strictEqual(
          blocked(yield* expansionAnswer(ENFORCE, "cmd-sonnet", session)),
          "block",
        );
        // Fails closed: a command it cannot read, copies that run differently, a dropped skill.
        for (const [name, why] of [
          ["cmd-late", "T3 cannot read the frontmatter of the skill cmd-late"],
          ["cmd-twice", "the skill cmd-twice is in more than one place T3 reads"],
          ["both-diff", "the skill both-diff is in more than one place T3 reads"],
          ["cmd-folder-diff", "the skill cmd-folder-diff is in more than one place T3 reads"],
          ["dropped-cmd", "T3 cannot read the frontmatter of the skill dropped-cmd"],
          ["nested", "T3 does not find the skill nested"],
          ["frontend:nested", "T3 does not find the skill frontend:nested"],
        ] as const) {
          const output = yield* skill(ENFORCE, name, session);
          assert.strictEqual(decision(output), "deny", name);
          assert.include(reason(output), `Model policy refused this call (fail closed): ${why}`);
          assert.strictEqual(
            blocked(yield* expansionAnswer(ENFORCE, name, session)),
            "block",
            name,
          );
        }
        // Each copy is named.
        const both = reason(yield* skill(ENFORCE, "both-diff", session));
        assert.include(
          both,
          `${NodePath.join("skills", "both-diff", "SKILL.md")} (context: fork, model opus, effort high)`,
        );
        assert.include(
          both,
          `${NodePath.join("commands", "both-diff.md")} (context: fork, model sonnet, effort high)`,
        );
        assert.include(
          reason(yield* skill(ENFORCE, "cmd-folder-diff", session)),
          `${NodePath.join("commands", "cmd-folder-diff", "SKILL.md")} (context: fork, model sonnet, effort high)`,
        );
        // The refusal names where commands are read.
        assert.include(
          reason(yield* skill(ENFORCE, "nested", session)),
          "commands named nested.md",
        );
        // Advise runs it with a note; off reads nothing.
        const advised = yield* skill(ADVISE, "cmd-sonnet", session);
        assert.isUndefined(decision(advised));
        assert.include(context(advised) ?? "", "Model policy (advise)");
        assert.deepStrictEqual(yield* skill(OFF, "cmd-sonnet", session), {});
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  // `/name` in a turn's text (a `$name` mention becomes one) runs the skill, forked on
  // its frontmatter model, without a Skill tool call, so PreToolUse never sees it.
  it.effect("a slash command that expands a skill is checked as a Skill call", () =>
    Effect.gen(function* () {
      const { session, subagent } = yield* fixture;
      // Inside the rows, or inline and naming no model: it runs.
      for (const name of ["fork-opus", "project-alias", "inline", "no-frontmatter"]) {
        for (const place of [session, subagent]) {
          assert.isUndefined(blocked(yield* expansionAnswer(ENFORCE, name, place)), name);
        }
      }
      for (const [name, why] of [
        ["fork-sonnet", "claude-sonnet-5-6 (claudeAgent) is in no row"],
        ["fork-none", "the call names no model"],
        ["inline-model", "claude-sonnet-5-5 (claudeAgent) is in no row"],
        ["project-fork", "claude-haiku-5-5 (claudeAgent) is in no row"],
      ] as const) {
        // Runs again: the same answer.
        for (const _ of [1, 2]) {
          const output = yield* expansionAnswer(ENFORCE, name, session);
          assert.strictEqual(blocked(output), "block", name);
          assert.include(blockReason(output), `Model policy refused this pick: ${why}.`, name);
          assert.include(blockReason(output), "the skill's frontmatter: model", name);
        }
      }
      // Fails closed: a command T3 does not find (bundled, built in) or cannot read is refused
      // under enforce, as a Skill call naming it is.
      for (const [name, why] of [
        ["simplify", "T3 does not find the skill simplify among Claude's skills"],
        ["init", "T3 does not find the skill init among Claude's skills"],
        ["", "the slash command names no skill"],
        [undefined, "the slash command names no skill"],
        ["late", "T3 cannot read the frontmatter of the skill late"],
      ] as const) {
        const output = yield* expansionAnswer(ENFORCE, name, session);
        assert.strictEqual(blocked(output), "block", String(name));
        assert.include(blockReason(output), `Model policy refused this call (fail closed): ${why}`);
      }
      // An inside pick runs with its row's useFor as context, like a Skill call.
      const inside = yield* expansionAnswer(ENFORCE, "fork-opus", session);
      const tool = yield* skill(ENFORCE, "fork-opus", session);
      assert.isDefined(context(tool));
      assert.strictEqual(context(inside), context(tool));
      {
        assert.strictEqual(
          (inside as { hookSpecificOutput?: { hookEventName?: string } }).hookSpecificOutput
            ?.hookEventName,
          "UserPromptExpansion",
        );
      }
      // Advise runs it with a note; off and a host without settings read nothing.
      const advised = yield* expansionAnswer(ADVISE, "fork-sonnet", session);
      assert.isUndefined(blocked(advised));
      assert.include(context(advised) ?? "", "Model policy (advise)");
      assert.deepStrictEqual(yield* expansionAnswer(OFF, "fork-sonnet", session), {});
      assert.deepStrictEqual(yield* expansionAnswer("no-settings", "simplify", session), {});
      // An MCP server's prompt runs inline on the session's model: not read.
      assert.deepStrictEqual(
        yield* expansionAnswer(ENFORCE, "fork-sonnet", session, "mcp_prompt"),
        {},
      );
      // Another event's input reaching this hook passes; a check that throws refuses.
      const matcher = yield* expansionMatcherFor(ENFORCE);
      assert.deepStrictEqual(
        yield* Effect.promise((signal) => matcher.hooks[0]!(callInput({}), undefined, { signal })),
        {},
      );
      const throwing = {
        hook_event_name: "UserPromptExpansion",
        get expansion_type(): string {
          throw new Error("malformed hook input");
        },
      } as unknown as HookInput;
      const output = yield* Effect.promise((signal) =>
        matcher.hooks[0]!(throwing, undefined, { signal }),
      );
      assert.strictEqual(blocked(output), "block");
      assert.include(blockReason(output), "could not check this call");
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );
});
