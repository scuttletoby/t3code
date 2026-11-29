/**
 * Fork (model policy, issue 876): an orchestrator names its effort, never the provider's default.
 * A thread always names a model (`ModelSelection.model` is required), so only the effort can be
 * left out. Read by `t3_thread_roles`. Docs: docs/fork/model-policy.md.
 */
import {
  type ModelSelection,
  type ServerProvider,
  modelPolicyPickEfforts,
} from "@t3tools/contracts";

import { pickOfSelection } from "./modelPolicyCheck.ts";

/**
 * Why `selection` leaves its effort to the provider, or `null`: read as the policy reads a pick,
 * but a model's ultracode default is no named effort. A model with no effort control here, or an
 * instance this machine does not list, is not reported.
 */
export function orchestratorEffortProblem(
  providers: ReadonlyArray<ServerProvider>,
  selection: Pick<ModelSelection, "instanceId" | "model" | "options">,
): string | null {
  const pick = pickOfSelection(providers, selection, true);
  if ((pick.effortOptionIds ?? []).length === 0) return null;
  if (modelPolicyPickEfforts({ ...pick, options: selection.options }).length > 0) return null;
  return `no effort set: model ${selection.model} runs at its provider's default effort. An orchestrator names its effort; a person picks one in this thread's model picker.`;
}
