/**
 * Fork (model policy, issue 876): an orchestrator names its effort, never the provider's default.
 * A thread always names a model (`ModelSelection.model` is required), so only the effort can be
 * left out. Read by `t3_thread_roles` and at each orchestrator turn start (orchestratorEffortNotice.ts).
 * Docs: docs/fork/model-policy.md.
 */
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import { type ServerProvider } from "@t3tools/contracts/server";
import { modelPolicyPickEfforts } from "@t3tools/contracts/settings";

import { pickOfSelection, selectionHasEffortControl } from "./modelPolicyCheck.ts";

/**
 * Why `selection` leaves its effort to the provider, or `null`: read as the policy reads a pick,
 * but a model's ultracode default and a driver's no-effort choice (Claude's `default`, OpenCode's
 * no variant) are no named effort. A model with no effort to pick here, or an instance this machine
 * does not list, is not reported.
 */
export function orchestratorEffortProblem(
  providers: ReadonlyArray<ServerProvider>,
  selection: Pick<ModelSelection, "instanceId" | "model" | "options">,
): string | null {
  if (!selectionHasEffortControl(providers, selection)) return null;
  const pick = pickOfSelection(providers, selection, true);
  if (modelPolicyPickEfforts({ ...pick, options: selection.options }).length > 0) return null;
  return `no effort set: model ${selection.model} runs at its provider's default effort. An orchestrator names its effort; a person picks one in this thread's model picker.`;
}
