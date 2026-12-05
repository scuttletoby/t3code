/**
 * Fork: a Claude run never finishes on another model than it asked for.
 *
 * Claude Code retries a request its safeguards refused on a fallback model and keeps the
 * session there (`switchModelsOnFlag`, on by default). T3 asks Claude Code not to, and the
 * adapter fails the run when a downgrade still happens or a refusal ends the turn.
 */
import type { OrchestrationV2ProviderFailure } from "@t3tools/contracts";
import { makeProviderFailure } from "@t3tools/provider-core/server/failure";

import {
  type ClaudeModelCatalog,
  resolveClaudeCatalogModel,
} from "../provider/ClaudeModelCatalog.ts";

/** Flag settings beat the host user's settings.json, so this holds whatever they say. */
export const CLAUDE_NO_MODEL_SWITCH_SETTINGS = { switchModelsOnFlag: false } as const;

/** Claude Code's switch that turns the refusal fallback off whatever the settings say. */
export const CLAUDE_NO_REFUSAL_FALLBACK_ENV = {
  CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK: "1",
} as const;

export const MODEL_DOWNGRADE_REFUSED_CODE = "model_downgrade_refused";
export const MODEL_REFUSED_CODE = "model_refused";

/** Where `<synthetic>` (CLI notices) and unknown ids land: no comparable model. */
function catalogSlug(catalog: ClaudeModelCatalog, model: string): string | undefined {
  // `[1m]` and other context-window suffixes name the same model.
  const unsuffixed = model.replace(/\[[^\]]*\]$/, "").trim();
  if (unsuffixed.length === 0 || unsuffixed === "<synthetic>") return undefined;
  const entry =
    resolveClaudeCatalogModel(catalog, unsuffixed) ??
    // Claude reports dated ids, such as `claude-opus-4-5-20251101`.
    resolveClaudeCatalogModel(catalog, unsuffixed.replace(/-\d{8}$/, ""));
  // A custom model can borrow an alias's name; only first-party models compare.
  return entry === undefined || entry.model.isCustom === true ? undefined : entry.model.slug;
}

/**
 * Whether Claude reported running a first-party model T3 never asked for: neither the turn's
 * model nor the one T3 last set on the live process (a live switch that failed keeps the old
 * one). Aliases resolve through the catalog; a model T3 cannot place (a gateway or backend id,
 * a custom model) is never called a downgrade.
 */
export function isClaudeModelDowngrade(
  catalog: ClaudeModelCatalog,
  askedFor: ReadonlyArray<string>,
  reported: string,
): boolean {
  const reportedSlug = catalogSlug(catalog, reported);
  if (reportedSlug === undefined) return false;
  const askedSlugs = askedFor.map((model) => catalogSlug(catalog, model));
  return (
    askedSlugs.length > 0 &&
    askedSlugs.every((slug) => slug !== undefined) &&
    !askedSlugs.includes(reportedSlug)
  );
}

const categoryNote = (category: string | null | undefined) =>
  category === null || category === undefined || category.length === 0
    ? ""
    : ` (safeguard category: ${category})`;

export function claudeModelDowngradeFailure(input: {
  readonly requested: string;
  readonly ran: string;
  readonly category?: string | null | undefined;
}): OrchestrationV2ProviderFailure {
  return makeProviderFailure({
    class: "provider_error",
    code: MODEL_DOWNGRADE_REFUSED_CODE,
    retryable: false,
    message:
      `Refused: model downgrade. Claude switched from ${input.requested} to ${input.ran}` +
      `${categoryNote(input.category)}, so this run stopped instead of finishing on another model. ` +
      "Send it again, rephrase it, or pick another model or provider on purpose.",
  });
}

export function claudeModelRefusalFailure(input: {
  readonly model: string;
  readonly category?: string | null | undefined;
}): OrchestrationV2ProviderFailure {
  return makeProviderFailure({
    class: "provider_error",
    code: MODEL_REFUSED_CODE,
    retryable: false,
    message:
      `Refused: Claude's safeguards declined this request on ${input.model}` +
      `${categoryNote(input.category)}. The run is blocked, not completed. ` +
      "Rephrase it, or pick another model or provider on purpose.",
  });
}
