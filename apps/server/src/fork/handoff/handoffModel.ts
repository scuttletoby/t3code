/**
 * Fork (handoff HO6, issue 877): the model policy decides a handoff's new session model. Inside the
 * rows it is kept; `enforce` first drops an option it cannot check (keeping the model), else
 * replaces one outside them with the first row on the same instance.
 * Docs: docs/fork/handoff.md ("The new session's model").
 */
import {
  checkModelPolicyPick,
  modelPolicyCostWarning,
  type ModelPolicy,
  modelPolicyAliasTargets,
  modelPolicyDriverEffortId,
  modelPolicyPickEfforts,
  type ModelPolicyRow,
  modelPolicyStance,
  modelPolicyUncheckedOptionIds,
  type ModelSelection,
  type ServerProvider,
} from "@t3tools/contracts";

import { pickOfSelection } from "../modelPolicyCheck.ts";

export interface HandoffModelPlan {
  /** The new session's model: the one given, or the policy's choice. */
  readonly selection: ModelSelection;
  /** For the handoff message and the log: why the model changed or stays outside the rows. */
  readonly note?: string;
  /** The policy replaced the model given. */
  readonly switched: boolean;
}

const ULTRACODE = "ultracode";

/** "high, ultracode", or "none": a selection's effort as the policy reads it. */
const effortOf = (providers: ReadonlyArray<ServerProvider>, selection: ModelSelection) => {
  const efforts = modelPolicyPickEfforts(pickOfSelection(providers, selection, true));
  return efforts.length === 0 ? "none" : efforts.join(", ");
};

/** "claude-opus-5-5 effort high", as the note names a selection. */
const described = (providers: ReadonlyArray<ServerProvider>, selection: ModelSelection) => {
  const effort = effortOf(providers, selection);
  return `${selection.model} ${effort === "none" ? "with no effort" : `effort ${effort}`}`;
};

/** The selection without these options (none left: no options field). */
const withoutOptions = (
  selection: ModelSelection,
  dropped: ReadonlySet<string>,
): ModelSelection => {
  const { options, ...rest } = selection;
  const left = (options ?? []).filter((option) => !dropped.has(option.id));
  return left.length === 0 ? rest : { ...rest, options: left };
};

/** The instance lists the model (its slug, or an alias as the pickers accept it). */
const listsModel = (provider: ServerProvider, model: string) =>
  provider.models.some(
    (candidate) =>
      candidate.slug === model ||
      candidate.aliases?.some((alias) => alias.toLowerCase() === model.toLowerCase()) === true,
  );

/** The ids a model is known by on the instance: its own, and what an alias names. */
const namesOf = (provider: ServerProvider, model: string) =>
  new Set([model, ...modelPolicyAliasTargets([provider.models], model)]);

/**
 * The selections a row can run as on the instance, most likely first; each is checked against the
 * rows before it is used. The same model keeps its other options (`current` has the ones the policy
 * cannot check dropped already); another model gets only its effort (another model's options may
 * not apply to it).
 */
function candidatesOf(
  providers: ReadonlyArray<ServerProvider>,
  provider: ServerProvider,
  current: ModelSelection,
  row: ModelPolicyRow,
  sameModel: boolean,
): ReadonlyArray<ModelSelection> {
  const base = { instanceId: current.instanceId, model: row.model };
  if (row.efforts === undefined) {
    return [sameModel ? { ...current, model: row.model } : base];
  }
  const effort = row.defaultEffort ?? row.efforts[0];
  const effortId =
    modelPolicyDriverEffortId(provider.driver) ??
    pickOfSelection(providers, base, true).effortOptionIds?.[0];
  if (effortId === undefined) return [];
  const kept = sameModel
    ? (current.options ?? []).filter((option) => option.id !== effortId && option.id !== ULTRACODE)
    : [];
  const withOptions = (options: ModelSelection["options"]): ModelSelection => ({
    ...base,
    options: [...kept, ...(options ?? [])],
  });
  // `ultracode` is xhigh with the ultracode option on; any other effort may need it off, when the
  // model turns it on by default.
  return effort === ULTRACODE
    ? [
        withOptions([
          { id: effortId, value: "xhigh" },
          { id: ULTRACODE, value: true },
        ]),
      ]
    : [
        withOptions([{ id: effortId, value: effort }]),
        withOptions([
          { id: effortId, value: effort },
          { id: ULTRACODE, value: false },
        ]),
      ];
}

/**
 * The model policy has a say in the new session's model: it is set and not `off`. When it has none,
 * the handoff reads no providers (a server without a policy never touches the registry).
 */
export const handoffModelPolicyOn = (policy: ModelPolicy | undefined): policy is ModelPolicy =>
  policy !== undefined && modelPolicyStance(policy).mode !== "off";

/** The model a handoff's new session runs on, by the model policy. */
export function handoffModelPlan(input: {
  readonly policy: ModelPolicy | undefined;
  readonly providers: ReadonlyArray<ServerProvider>;
  /** The new session's model before the policy: the account order's, the setting's or the thread's. */
  readonly selection: ModelSelection;
}): HandoffModelPlan {
  const { providers, selection } = input;
  const kept = (note?: string): HandoffModelPlan => ({
    selection,
    switched: false,
    ...(note === undefined ? {} : { note }),
  });
  if (!handoffModelPolicyOn(input.policy)) return kept();
  const stance = modelPolicyStance(input.policy);
  if (stance.mode === "off") return kept();
  if (stance.unreadable) {
    return kept(
      `the model policy cannot be read, so it picks no model; this session stays on ${described(providers, selection)}.`,
    );
  }
  const pick = pickOfSelection(providers, selection, true);
  if (stance.mode === "advise" && input.policy.costAdviceOnly)
    return kept(modelPolicyCostWarning(pick));
  const verdict = checkModelPolicyPick(stance.allow, pick);
  if (verdict.inside) return kept();
  const outside = `${described(providers, selection)} is outside the allowed models (${verdict.why})`;
  if (stance.mode === "advise") {
    return kept(`${outside}; the policy only advises, so this session stays on it.`);
  }
  const provider = providers.find((one) => one.instanceId === selection.instanceId);
  const rows =
    provider === undefined
      ? []
      : stance.allow.filter(
          (row) => row.driver === provider.driver && listsModel(provider, row.model),
        );
  const names = provider === undefined ? new Set<string>() : namesOf(provider, selection.model);
  const same = (row: ModelPolicyRow) =>
    provider !== undefined && [...namesOf(provider, row.model)].some((name) => names.has(name));
  // Outside only by an option the policy cannot check: the same model without it comes first.
  const droppedIds = modelPolicyUncheckedOptionIds(pickOfSelection(providers, selection, true));
  const checkable = withoutOptions(selection, new Set(droppedIds));
  const dropped =
    droppedIds.length === 0
      ? ""
      : `, dropped ${droppedIds.join(", ")}: the policy cannot check ${droppedIds.length === 1 ? "it" : "them"}`;
  const inside = (candidate: ModelSelection) =>
    checkModelPolicyPick(stance.allow, pickOfSelection(providers, candidate, true)).inside;
  if (provider !== undefined && droppedIds.length > 0 && inside(checkable)) {
    return {
      selection: checkable,
      switched: true,
      note: `${outside}, so this session kept ${selection.model}${dropped}.`,
    };
  }
  const ordered = [...rows.filter(same), ...rows.filter((row) => !same(row))];
  for (const row of ordered) {
    for (const candidate of candidatesOf(providers, provider!, checkable, row, same(row))) {
      if (!inside(candidate)) continue;
      if (same(row)) {
        const from = effortOf(providers, selection);
        const to = effortOf(providers, candidate);
        const effort = from === to ? "" : `, effort ${from} -> ${to}`;
        return {
          selection: candidate,
          switched: true,
          note: `${outside}, so this session kept ${candidate.model}${effort}${dropped}.`,
        };
      }
      return {
        selection: candidate,
        switched: true,
        note: `${outside}, so this session runs on ${described(providers, candidate)}, the first allowed model on ${selection.instanceId}.`,
      };
    }
  }
  return kept(
    `${outside}, and no allowed model runs on ${selection.instanceId}, so this session stays on it.`,
  );
}
