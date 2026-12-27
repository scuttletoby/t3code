/**
 * Fork: a machine's needs-you steps and their Done, over that machine's `fork.ownerRead` /
 * `fork.ownerAct` (fork issue 2269), so a step is marked done on the machine that keeps it.
 */
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type { NeedsYouStepDoneAnswer, NeedsYouSteps } from "@t3tools/contracts/settings";

import { actOwnerView, readOwnerView } from "../ownerViews/ownerViewsApi";

/** `null`: not read (offline, an older server, or refused). */
export async function readNeedsYouSteps(
  environmentId: EnvironmentId,
  options: { readonly signal?: AbortSignal } = {},
): Promise<NeedsYouSteps | null> {
  const answer = await readOwnerView(environmentId, { view: "steps" }, options);
  return answer === null || answer === "not_run" ? null : answer.steps;
}

/** Rejects with what to show when the machine did not take it. */
export async function markNeedsYouStepDone(
  environmentId: EnvironmentId,
  id: string,
): Promise<NeedsYouStepDoneAnswer> {
  const answer = await actOwnerView(environmentId, { act: "stepDone", id });
  if (answer.act !== "stepDone") throw new Error("The machine's answer could not be read.");
  return answer.answer;
}
