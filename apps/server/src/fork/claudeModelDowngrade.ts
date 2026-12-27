/**
 * Fork: a Claude run never finishes on another model than it asked for. The refusal fallback is off;
 * a downgrade, an organization's model restriction (a downgrade or outside the model policy) or a
 * refusal fails the turn. Text generation (`claude -p`) calls `fallbackOffEnv`.
 */
import type { SDKMessage } from "@anthropic-ai/claude-agent-sdk";
import type { ModelSelection } from "@t3tools/contracts/modelSelection";
import type { OrchestrationV2ProviderFailure } from "@t3tools/contracts/orchestrationV2";
import { makeProviderFailure } from "@t3tools/provider-core/server/failure";
import * as Effect from "effect/Effect";
import type * as Option from "effect/Option";
import * as Ref from "effect/Ref";

import type { ClaudeAgentSdkQueryRunnerError } from "../orchestration-v2/Adapters/ClaudeAdapter.ts";
import {
  type ClaudeModelCatalog,
  resolveClaudeCatalogModel,
} from "../provider/ClaudeModelCatalog.ts";
import type * as ServerSettings from "../serverSettings.ts";
import { modelSwitchRefusal } from "./modelPolicyPick.ts";

/** Claude Code's switch that turns the refusal fallback off. */
const NO_REFUSAL_FALLBACK_ENV = "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK";

/** `environment` (the server's own when unset) with the switch on. */
export function fallbackOffEnv(environment: NodeJS.ProcessEnv | undefined): NodeJS.ProcessEnv {
  return { ...(environment ?? process.env), [NO_REFUSAL_FALLBACK_ENV]: "1" };
}

/**
 * Sets the env switch on the query options. It goes in the process env, not the flag settings,
 * so a `--settings <file>` launch argument keeps working and recorded `query.open` frames stay
 * as they are.
 */
export function turnFallbackOff(options: { env?: NodeJS.ProcessEnv | undefined }): void {
  options.env = fallbackOffEnv(options.env);
}

/**
 * Upstream follows a session-wide refusal fallback: it moves the live process and the thread to
 * the fallback model. The fork refuses the fallback instead (`observe`), so the thread keeps the
 * model it asked for and the next turn sets that model on the process again.
 */
export const followsRefusalFallback: boolean = false;

/** Why a model id cannot be compared: a custom model, or an id the catalog does not list. */
type UnplacedKind = "custom" | "not-in-catalog";

function catalogSlug(
  catalog: ClaudeModelCatalog,
  model: string,
): { readonly slug: string } | { readonly unplaced: UnplacedKind } {
  // `[1m]` and other context-window suffixes name the same model.
  const unsuffixed = model.replace(/\[[^\]]*\]$/, "").trim();
  const entry =
    resolveClaudeCatalogModel(catalog, unsuffixed) ??
    // Claude reports dated ids, such as `claude-opus-4-5-20251101`.
    resolveClaudeCatalogModel(catalog, unsuffixed.replace(/-\d{8}$/, ""));
  if (entry === undefined) return { unplaced: "not-in-catalog" };
  // A custom model can borrow an alias's name; only first-party models compare.
  return entry.model.isCustom === true ? { unplaced: "custom" } : { slug: entry.model.slug };
}

/**
 * Whether Claude reported running a first-party model T3 never asked for: neither the turn's
 * model nor the one T3 last set on the live process (a live switch that failed keeps the old
 * one). Aliases resolve through the catalog. A model T3 cannot place (a gateway or backend id,
 * a custom model) is never a downgrade: the check is skipped, and says which side and why.
 */
function claudeModelDowngradeCheck(
  catalog: ClaudeModelCatalog,
  askedFor: ReadonlyArray<string>,
  reported: string,
):
  | { readonly downgrade: boolean }
  | { readonly skipped: { readonly side: "reported" | "requested"; readonly kind: UnplacedKind } } {
  const reportedPlace = catalogSlug(catalog, reported);
  if ("unplaced" in reportedPlace) {
    return { skipped: { side: "reported", kind: reportedPlace.unplaced } };
  }
  const askedSlugs: Array<string> = [];
  for (const model of askedFor) {
    const place = catalogSlug(catalog, model);
    if ("unplaced" in place) return { skipped: { side: "requested", kind: place.unplaced } };
    askedSlugs.push(place.slug);
  }
  return { downgrade: askedSlugs.length > 0 && !askedSlugs.includes(reportedPlace.slug) };
}

const categoryNote = (category: string | null | undefined) =>
  category === null || category === undefined || category.length === 0
    ? ""
    : ` (safeguard category: ${category})`;

function claudeModelDowngradeFailure(input: {
  readonly requested: string;
  readonly ran: string;
  readonly category?: string | null | undefined;
}): OrchestrationV2ProviderFailure {
  return makeProviderFailure({
    class: "provider_error",
    code: "model_downgrade_refused",
    retryable: false,
    message:
      `Refused: model downgrade. Claude switched from ${input.requested} to ${input.ran}` +
      `${categoryNote(input.category)}, so this run stopped instead of finishing on another model. ` +
      "Send it again, rephrase it, or pick another model or provider on purpose.",
  });
}

function claudeModelRestrictionFailure(input: {
  readonly requested: string;
  readonly effective: string;
  readonly policy?: string | undefined;
}): OrchestrationV2ProviderFailure {
  return makeProviderFailure({
    class: "provider_error",
    code: "model_downgrade_refused",
    retryable: false,
    message:
      `Refused: model downgrade. Your organization's settings restrict ${input.requested}, and ` +
      `Claude switched to ${input.effective}, so this run stopped instead of finishing on another ` +
      `model. The thread keeps ${input.requested}: pick another model or provider on purpose, or ` +
      `have the restriction lifted.${input.policy === undefined ? "" : ` ${input.policy}`}`,
  });
}

function claudeModelRefusalFailure(input: {
  readonly model: string;
  readonly category?: string | null | undefined;
}): OrchestrationV2ProviderFailure {
  return makeProviderFailure({
    class: "provider_error",
    code: "model_refused",
    retryable: false,
    message:
      `Refused: Claude's safeguards declined this request on ${input.model}` +
      `${categoryNote(input.category)}. The run is blocked, not completed. ` +
      "Rephrase it, or pick another model or provider on purpose.",
  });
}

/** The adapter's turn context, as far as this file reads it. */
interface TurnLike {
  readonly input: { readonly modelSelection: ModelSelection };
}

/** The adapter's live query; `selection` is what T3 last set on the process. */
interface LiveLike {
  selection: { readonly queryIdentity: string; readonly apiModelId: string };
  readonly query: {
    readonly interrupt: Effect.Effect<void, ClaudeAgentSdkQueryRunnerError>;
    readonly close: Effect.Effect<void, ClaudeAgentSdkQueryRunnerError>;
  };
}

/** How long the stop waits for Claude to answer an interrupt, and for a closed process to end. */
const STOP_WAIT = "10 seconds";

type TurnStatus = "completed" | "interrupted" | "failed" | "cancelled";

/**
 * One adapter's downgrade guard. `stop` is the adapter's stalled-turn stop, the last resort for
 * a turn that neither an interrupt nor a closed process settled: it closes the process whatever
 * turn runs there by then, so it runs only while the refused turn is still the active one.
 * `catalog` is read at each check: the adapter reloads its catalog every turn and steer.
 */
export const make = Effect.fn("ClaudeModelDowngrade.make")(function* <C extends TurnLike, E>(
  catalog: () => ClaudeModelCatalog,
  stop: (
    context: C,
    failure: OrchestrationV2ProviderFailure,
    stillRunning: Effect.Effect<boolean>,
  ) => Effect.Effect<void, E>,
  activeTurn: Ref.Ref<C | null>,
) {
  const scope = yield* Effect.scope;
  // Set once Claude ran another model in a turn; the turn settles failed with it.
  const downgraded = new WeakMap<C, OrchestrationV2ProviderFailure>();
  // A safeguard refusal ended a reply; without a fallback the turn is blocked.
  const refused = new WeakMap<
    C,
    { readonly model: string; readonly category?: string | null | undefined }
  >();
  // Processes that had a refusal or a refused restriction: their later replies from an unasked
  // model are downgrades.
  const refusedProcesses = new WeakSet<LiveLike>();
  // Turns this guard sent an interrupt; any other interrupted turn was a user Stop.
  const stopped = new WeakSet<C>();

  /**
   * Interrupts the refused turn and closes its process, each only while that turn is still the
   * active one: once it settled, the process may already run the next turn, and a user Stop that
   * settled it keeps its outcome.
   */
  const stopTurn = Effect.fn("ClaudeModelDowngrade.stopTurn")(function* (
    context: C,
    live: LiveLike,
    failure: OrchestrationV2ProviderFailure,
  ) {
    const stillRunning = Effect.map(Ref.get(activeTurn), (active) => active === context);
    // This runs on its own fiber, so the turn may have settled since the refusal was read.
    if (!(yield* stillRunning)) return;
    stopped.add(context);
    yield* live.query.interrupt.pipe(Effect.timeoutOption(STOP_WAIT), Effect.ignore);
    if (!(yield* stillRunning)) return;
    yield* live.query.close.pipe(Effect.timeoutOption(STOP_WAIT), Effect.ignore);
    // A closed process ends its stream, and the adapter settles the turn from there.
    yield* Effect.sleep(STOP_WAIT);
    if (!(yield* stillRunning)) return;
    yield* stop(context, failure, stillRunning);
  });

  const refuse = Effect.fn("ClaudeModelDowngrade.refuse")(function* (
    context: C,
    live: LiveLike,
    failure: OrchestrationV2ProviderFailure,
  ) {
    if (downgraded.has(context)) return;
    downgraded.set(context, failure);
    // A cleared identity makes the next turn call setModel, undoing Claude's session swap.
    live.selection = { ...live.selection, queryIdentity: "" };
    yield* Effect.logWarning("orchestration-v2.claude-model-downgrade-refused", {
      requestedModel: context.input.modelSelection.model,
      code: failure.code,
    });
    if ((yield* Ref.get(activeTurn)) !== context) return;
    // The stop waits on frames the caller's handler reads, so it runs on its own fiber.
    yield* stopTurn(context, live, failure).pipe(Effect.forkIn(scope));
  });

  /**
   * Reads one SDK frame of `context`'s turn. `replayed` frames (held subagent frames the adapter
   * releases late) are skipped: the frames this reads, root replies and fallback notices, are
   * never held.
   */
  const observe = (
    context: C,
    live: LiveLike,
    message: SDKMessage,
    replayed: boolean | undefined,
  ): Effect.Effect<void> => {
    if (replayed === true) return Effect.void;
    const requested = context.input.modelSelection.model;
    if (message.type === "system" && message.subtype === "model_refusal_fallback") {
      refusedProcesses.add(live);
      const failure = claudeModelDowngradeFailure({
        requested: message.original_model,
        ran: message.fallback_model,
        category: message.api_refusal_category,
      });
      return refuse(context, live, failure);
    }
    if (message.type === "system" && message.subtype === "model_refusal_no_fallback") {
      refusedProcesses.add(live);
      const category = message.api_refusal_category;
      refused.set(context, { model: message.original_model, category });
      return Effect.void;
    }
    if (message.type !== "assistant" || message.parent_tool_use_id !== null) return Effect.void;
    const reported = message.message.model;
    const known = typeof reported === "string" && reported !== "<synthetic>";
    // A superseding reply may be the silent refusal fallback's retry, which has no refusal frame, or
    // a harmless same-model retry of a dropped reply. So only this reply's model is compared and the
    // process stays unmarked: a later reply may come from a skill's own `model:`.
    const superseding = (message.supersedes?.length ?? 0) > 0;
    if (message.message.stop_reason === "refusal") {
      refusedProcesses.add(live);
      if (!refused.has(context)) refused.set(context, { model: known ? reported : requested });
      return Effect.void;
    }
    if (!known || !(superseding || refusedProcesses.has(live))) return Effect.void;
    const asked = [requested, live.selection.apiModelId];
    const check = claudeModelDowngradeCheck(catalog(), asked, reported);
    if ("skipped" in check) {
      // Ids are not logged: a gateway id can name a private deployment.
      return Effect.logInfo("orchestration-v2.claude-model-downgrade-check-skipped", {
        side: check.skipped.side,
        kind: check.skipped.kind,
      });
    }
    return check.downgrade
      ? refuse(context, live, claudeModelDowngradeFailure({ requested, ran: reported }))
      : Effect.void;
  };

  /**
   * Whether the organization's restriction of the live model (`from`, run as `to`) is refused: `to`
   * is a downgrade, or the model policy does not allow it. The turn then settles failed and the
   * thread keeps its model; the adapter follows the restriction only on `false`.
   */
  const refuses = Effect.fn("ClaudeModelDowngrade.refuses")(function* (
    context: C,
    live: LiveLike,
    from: string,
    to: string,
    settings: Option.Option<ServerSettings.ServerSettingsService["Service"]>,
  ) {
    const { modelSelection } = context.input;
    const check = claudeModelDowngradeCheck(
      catalog(),
      [modelSelection.model, live.selection.apiModelId],
      to,
    );
    const downgrade = "downgrade" in check && check.downgrade;
    const policy = downgrade
      ? undefined
      : yield* modelSwitchRefusal(settings, "claudeAgent", Effect.undefined, {
          ...modelSelection,
          model: to,
        });
    if (!downgrade && policy === undefined) return false;
    refusedProcesses.add(live);
    yield* refuse(
      context,
      live,
      claudeModelRestrictionFailure({ requested: from, effective: to, policy }),
    );
    return true;
  });

  /**
   * The turn's settlement: a downgraded turn never completes, and a refused one that would
   * complete is blocked. A cancelled turn and a user Stop keep their outcome.
   */
  const settle = <
    T extends {
      readonly context: C;
      readonly status: TurnStatus;
      readonly failure?: OrchestrationV2ProviderFailure;
    },
  >(
    requested: T,
  ): T => {
    if (requested.status === "cancelled") return requested;
    // A user Stop keeps its outcome; only a turn this guard stopped settles failed.
    if (requested.status === "interrupted" && !stopped.has(requested.context)) return requested;
    const refusal = refused.get(requested.context);
    const failure =
      downgraded.get(requested.context) ??
      (requested.status === "completed" && refusal !== undefined
        ? claudeModelRefusalFailure(refusal)
        : undefined);
    return failure === undefined ? requested : { ...requested, status: "failed", failure };
  };

  return { observe, refuses, settle };
});
