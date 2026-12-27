/**
 * Fork (issue 884): a machine's drain over its `fork.ownerRead` / `fork.ownerAct` (fork issue 2269),
 * so the app drains whichever connected machine is selected, not only its own server.
 */
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";

import { actOwnerView, readOwnerView } from "../ownerViews/ownerViewsApi";
import type { MachineDrainRead } from "./machineDrain.logic";

export async function readMachineDrain(
  environmentId: EnvironmentId,
  options: { readonly signal?: AbortSignal } = {},
): Promise<Exclude<MachineDrainRead, undefined>> {
  const answer = await readOwnerView(environmentId, { view: "machineDrain" }, options);
  return answer === null || answer === "not_run" ? answer : answer.status;
}

/** Rejects with what to show when the machine did not take it. */
export async function pressMachineDrain(environmentId: EnvironmentId, act: "drain" | "undrain") {
  const answer = await actOwnerView(environmentId, { act });
  if (answer.act !== "drain" && answer.act !== "undrain") {
    throw new Error("The machine's answer could not be read.");
  }
  return answer;
}
