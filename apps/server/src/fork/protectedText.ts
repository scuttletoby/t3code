/**
 * Fork: a protected project's titles, branch names, commit and pull request texts, review
 * guides and voice clean-up. {@link protectedText} stands before upstream's choice of an account
 * in TextGeneration.ts, so every caller meets it: only the picked account is asked, never another
 * one. When that account gives no answer, {@link plainText} writes the text without a model.
 */
import {
  isProviderAvailable,
  isProviderTextGenerationCapable,
  type ModelSelection,
  type ProjectId,
  type TextGenerationError,
} from "@t3tools/contracts";
import type { ProviderInstance } from "@t3tools/provider-core/server/driver";
import type { ProviderTextGeneration } from "@t3tools/provider-core/server/textGeneration";
import {
  sanitizeCommitSubject,
  sanitizePrTitle,
  sanitizeThreadTitle,
} from "@t3tools/provider-core/server/textGenerationUtils";
import {
  formatGeneratedBranchName,
  sanitizeBranchFragment,
  sanitizeFeatureBranchName,
} from "@t3tools/shared/git";
import { graphemePrefix } from "@t3tools/shared/graphemes";
import { fallbackTextGenerationModelSelection } from "@t3tools/shared/serverSettings";
import { exhaustedUsageWindow } from "@t3tools/shared/usageLimits";
import * as Cause from "effect/Cause";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import type * as ProviderInstallationGate from "../provider/ProviderInstallationGate.ts";
import type * as ProviderInstanceRegistry from "../provider/ProviderInstanceRegistry.ts";
import type * as ServerSettings from "../serverSettings.ts";
import { loginRefusal, protectionFor, recordIn } from "./protectedAccount.ts";
import type { ProtectedAccount } from "./protectedRecord.ts";

const PLAIN_TITLE_CHARS = 60;

const firstLine = (text: string) =>
  text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .find((line) => line !== "") ?? "";

/** Up to `max` characters, cut after a whole word where there is one. */
const shortened = (text: string, max: number) => {
  if (text.length <= max) return text;
  const cut = graphemePrefix(text, max);
  const words = cut.replace(/\s+\S*$/, "");
  return `${(words === "" ? cut : words).trimEnd()}...`;
};

const CHANGE_WORDS: Readonly<Record<string, string>> = {
  A: "Add",
  C: "Copy",
  D: "Delete",
  M: "Update",
  R: "Rename",
  T: "Update",
};

/** `git diff --name-status` lines as "Update a.ts"; a cut-off or unknown line is left out. */
const changesIn = (nameStatus: string) =>
  nameStatus.split(/\r?\n/).flatMap((line) => {
    const [status = "", path, renamedTo] = line.split("\t");
    const word = CHANGE_WORDS[status.charAt(0)];
    if (word === undefined || !path) return [];
    return [renamedTo ? `${word} ${path} to ${renamedTo}` : `${word} ${path}`];
  });

/** `git log --oneline` subjects, newest first. */
const subjectsIn = (log: string) =>
  log.split(/\r?\n/).flatMap((line) => {
    const subject = /^[0-9a-f]{4,64} (.+)$/.exec(line)?.[1]?.trim();
    return subject ? [subject] : [];
  });

const list = (lines: ReadonlyArray<string>) => lines.map((line) => `- ${line}`).join("\n");

/** Every text from what T3 already has here. It sends nothing and cannot fail. */
const plainText: ProviderTextGeneration = {
  generateThreadTitle: (input) =>
    Effect.succeed({
      // A title that is there stays: the start of the prompt would be worse.
      title:
        input.previousTitle ??
        sanitizeThreadTitle(shortened(firstLine(input.message), PLAIN_TITLE_CHARS)),
    }),
  generateBranchName: (input) => {
    const name = sanitizeBranchFragment(
      shortened(firstLine(input.message), PLAIN_TITLE_CHARS),
    ).replaceAll("/", "-");
    return Effect.succeed({ branch: formatGeneratedBranchName(name, input.naming) });
  },
  generateCommitMessage: (input) => {
    const changes = changesIn(input.stagedSummary);
    const subject = changes.length === 1 ? changes[0]! : `Update ${changes.length} files`;
    const shown = sanitizeCommitSubject(changes.length === 0 ? "" : subject);
    return Effect.succeed({
      subject:
        input.policy?.kind === "conventional_commits"
          ? sanitizeCommitSubject(`chore: ${shown.charAt(0).toLowerCase()}${shown.slice(1)}`)
          : shown,
      body: changes.length > 1 ? list(changes) : "",
      ...(input.includeBranch ? { branch: sanitizeFeatureBranchName(shown) } : {}),
    });
  },
  generatePrContent: (input) => {
    const subjects = subjectsIn(input.commitSummary);
    return Effect.succeed({
      title: sanitizePrTitle(
        subjects.length === 1 ? subjects[0]! : input.headBranch.replace(/[-_/]+/g, " "),
      ),
      body: list(subjects),
    });
  },
  // The guide's own normalizing lists every changed file after this stop.
  generateReviewGuide: () =>
    Effect.succeed({
      stops: [
        {
          title: "Changed files",
          summary:
            "This list was made without a model. The project is protected, and the account picked for it gave no answer.",
          attention: null,
          excerpts: [],
          files: [],
          notes: [],
          questions: [],
        },
      ],
    }),
  // Empty: the caller then keeps the words as they were heard.
  generateTranscriptionPostProcessing: () => Effect.succeed({ transcription: "" }),
};

interface TextServices {
  readonly registry: ProviderInstanceRegistry.ProviderInstanceRegistry["Service"];
  readonly serverSettings: ServerSettings.ServerSettingsService["Service"];
  readonly installationGate: ProviderInstallationGate.ProviderInstallationGate["Service"];
}

/** The picked account's service and a model it can write `operation` with, or why not. */
const pickedWriter = Effect.fn("ProtectedText.pickedWriter")(function* (
  services: TextServices,
  operation: keyof ProviderTextGeneration,
  account: ProtectedAccount,
  asked: ModelSelection,
): Effect.fn.Return<
  | { readonly instance: ProviderInstance; readonly selection: ModelSelection }
  | { readonly reason: string }
> {
  const instance = yield* services.registry.getInstance(account.instanceId);
  if (instance === undefined) return { reason: `${account.instanceId} is not available` };
  const provider = yield* instance.snapshot.getSnapshot;
  const login = loginRefusal(account, provider);
  if (login !== undefined) return { reason: login };
  if (
    !provider.enabled ||
    !isProviderAvailable(provider) ||
    !isProviderTextGenerationCapable(provider) ||
    provider.auth.status === "unauthenticated" ||
    (operation === "generateReviewGuide" && instance.investigatesCheckout !== true)
  ) {
    return { reason: `${account.instanceId} cannot write this text now` };
  }
  const now = DateTime.toEpochMillis(yield* DateTime.now);
  const writes = (model: string) =>
    provider.models.find((candidate) => candidate.slug === model)?.supportsTextGeneration !==
      false && !exhaustedUsageWindow(provider, now, model);
  if (asked.instanceId === account.instanceId && writes(asked.model)) {
    return { instance, selection: asked };
  }
  const settings = yield* services.serverSettings.getSettings.pipe(Effect.option);
  if (Option.isNone(settings)) return { reason: "the settings cannot be read" };
  const selection = fallbackTextGenerationModelSelection(
    settings.value.providerInstances,
    (instanceId, _driver, model) => instanceId === account.instanceId && writes(model),
    { defaultModelSelection: settings.value.defaultModelSelection },
  );
  return selection === null
    ? { reason: `${account.instanceId} has no usage left, or no model that writes texts` }
    : { instance, selection };
});

/**
 * The text of a computer with a protected project, or undefined when none is recorded: then
 * upstream picks the account as ever.
 */
export const protectedText = Effect.fn("ProtectedText.generate")(function* <A>(
  services: TextServices,
  operation: keyof ProviderTextGeneration,
  asked: ModelSelection,
  projectId: ProjectId | null | undefined,
  invoke: (
    service: ProviderTextGeneration,
    selection: ModelSelection,
  ) => Effect.Effect<A, TextGenerationError>,
): Effect.fn.Return<{ readonly text: A } | undefined, TextGenerationError> {
  const record = recordIn(services.serverSettings);
  if (record.kind === "none") return undefined;
  const plain = (why: string) =>
    Effect.logInfo("Protected project: a text was made without a model").pipe(
      Effect.annotateLogs({ operation, why }),
      Effect.andThen(invoke(plainText, asked)),
      Effect.map((text) => ({ text })),
    );
  if (record.kind === "free-time") {
    const waiting = yield* record.desk.refusal;
    return waiting === undefined ? undefined : yield* plain(waiting);
  }
  const protection = yield* protectionFor(record, projectId);
  if (protection.kind === "refused") return yield* plain(protection.reason);
  const writer = yield* pickedWriter(services, operation, protection.account, asked);
  if ("reason" in writer) return yield* plain(writer.reason);
  return yield* services.installationGate
    .execute(writer.instance.instanceId, invoke(writer.instance.textGeneration, writer.selection))
    .pipe(
      Effect.map((text) => ({ text })),
      Effect.catchCauseIf(
        (cause) => !Cause.hasInterruptsOnly(cause),
        () => plain(`${writer.instance.instanceId} gave no answer`),
      ),
    );
});
