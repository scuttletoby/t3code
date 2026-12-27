/**
 * Fork (issue 808): a question call from a thread that holds a role now is kept as an open owner
 * question (roleQuestionKeep.ts) and answered at once; `null`: it waits as upstream's does. The role
 * is read at the call, of the turn's thread. Without config, settings or files, every call waits.
 */
import type { PermissionResult } from "@anthropic-ai/claude-agent-sdk";
import type {
  OrchestrationV2AppThread,
  OrchestrationV2UserInputQuestion,
} from "@t3tools/contracts/orchestrationV2";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import type * as CodexSchema from "effect-codex-app-server/schema";
import { isClaudeResumeCompactionQuestion } from "@t3tools/shared/claudeCompaction";

import { ServerConfig } from "../config.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import * as OwnerQuestionStore from "./ownerQuestionStore.ts";
import { keepRoleQuestion } from "./roleQuestionKeep.ts";

/** What the seat reads of a Claude turn: its thread is the one the turn started with. */
export interface ClaudeRoleQuestionTurn {
  readonly input: { readonly appThread: OrchestrationV2AppThread };
}

/**
 * What the seat reads of a Codex turn. A sub-agent's turn keeps its parent's `input`; the thread it
 * belongs to (and the adapter's own card lands on) is `projectionAppThread`, for a root turn the same
 * thread as `input.appThread`.
 */
export interface CodexRoleQuestionTurn {
  readonly projectionAppThread: OrchestrationV2AppThread;
}

const text = (value: unknown): string => (typeof value === "string" ? value.trim() : "");

/**
 * Claude's AskUserQuestion input as T3's questions, as the Claude adapter reads it for its card:
 * the question text is its id, a question with no text is left out.
 */
function claudeQuestions(
  toolInput: Record<string, unknown>,
): ReadonlyArray<OrchestrationV2UserInputQuestion> {
  const questions = toolInput.questions;
  if (!Array.isArray(questions)) return [];
  return questions.flatMap((value: unknown, index) => {
    if (typeof value !== "object" || value === null) return [];
    const record = value as Record<string, unknown>;
    const question = text(record.question);
    if (question.length === 0) return [];
    const options = (Array.isArray(record.options) ? record.options : []).flatMap(
      (option: unknown) => {
        if (typeof option !== "object" || option === null) return [];
        const label = text((option as Record<string, unknown>).label);
        if (label.length === 0) return [];
        const description = text((option as Record<string, unknown>).description);
        const preview = (option as Record<string, unknown>).preview;
        return [
          {
            label,
            description: description || label,
            ...(typeof preview === "string" ? { preview } : {}),
          },
        ];
      },
    );
    return [
      {
        id: question,
        header: text(record.header) || `Question ${index + 1}`,
        question,
        options,
        multiSelect: record.multiSelect === true,
      },
    ];
  });
}

/** Codex's questions as T3's, with the ids the Codex adapter gives them (blank: `question-N`). */
function codexQuestions(
  questions: CodexSchema.ToolRequestUserInputParams["questions"],
): ReadonlyArray<OrchestrationV2UserInputQuestion> {
  return questions.map((question, index) => ({
    id: text(question.id) || `question-${index + 1}`,
    header: text(question.header) || "Question",
    question: text(question.question) || "Choose an answer.",
    options: (question.options ?? []).map((option, optionIndex) => ({
      label: text(option.label) || `Option ${optionIndex + 1}`,
      description: text(option.description) || text(option.label) || `Option ${optionIndex + 1}`,
    })),
  }));
}

export const make = Effect.gen(function* () {
  const config = yield* Effect.serviceOption(ServerConfig);
  const settings = yield* Effect.serviceOption(ServerSettingsService);
  const fileSystem = yield* Effect.serviceOption(FileSystem.FileSystem);
  const path = yield* Effect.serviceOption(Path.Path);

  /** The reply the call returns at once, or null: it waits. */
  const replyFor = Effect.fn("RoleQuestionSeat.replyFor")(function* (
    thread: OrchestrationV2AppThread,
    toolCallId: string,
    questions: ReadonlyArray<OrchestrationV2UserInputQuestion>,
  ) {
    if (
      Option.isNone(config) ||
      Option.isNone(settings) ||
      Option.isNone(fileSystem) ||
      Option.isNone(path)
    ) {
      return null;
    }
    const plan = yield* Effect.gen(function* () {
      const store = yield* OwnerQuestionStore.forStateDir(config.value.stateDir);
      return yield* keepRoleQuestion({ thread, toolCallId, questions }).pipe(
        Effect.provideService(OwnerQuestionStore.OwnerQuestionStore, store),
      );
    }).pipe(
      Effect.provideService(ServerSettingsService, settings.value),
      Effect.provideService(FileSystem.FileSystem, fileSystem.value),
      Effect.provideService(Path.Path, path.value),
    );
    return plan.type === "keep" ? plan.reply : null;
  });

  return {
    /**
     * First in the adapter's AskUserQuestion branch: the call's result, or null to wait. T3's own
     * "Resume session" dialog goes through the same branch; it is not the agent's question, so it
     * always waits for the owner, as upstream's does.
     */
    claude: Effect.fn("RoleQuestionSeat.claude")(function* (
      turn: ClaudeRoleQuestionTurn,
      callbackOptions: { readonly toolUseID: string },
      toolInput: Record<string, unknown>,
    ) {
      const questions = claudeQuestions(toolInput);
      if (questions.some((question) => isClaudeResumeCompactionQuestion(question.question))) {
        return null;
      }
      const reply = yield* replyFor(turn.input.appThread, callbackOptions.toolUseID, questions);
      // The agent reads a denied call's message as the tool's result: nobody answered it.
      return reply === null
        ? null
        : ({
            behavior: "deny",
            message: reply,
            toolUseID: callbackOptions.toolUseID,
          } satisfies PermissionResult);
    }),
    /** First in the adapter's requestUserInput handler: the response, or null to wait. */
    codex: Effect.fn("RoleQuestionSeat.codex")(function* (
      turn: CodexRoleQuestionTurn,
      payload: Pick<CodexSchema.ToolRequestUserInputParams, "itemId" | "questions">,
    ) {
      const reply = yield* replyFor(
        turn.projectionAppThread,
        payload.itemId,
        codexQuestions(payload.questions),
      );
      // Codex has no refusal here: each question's answer is the note that it is kept.
      return reply === null
        ? null
        : ({
            answers: Object.fromEntries(
              payload.questions.map((question) => [question.id, { answers: [reply] }]),
            ),
          } satisfies CodexSchema.ToolRequestUserInputResponse);
    }),
  };
});
