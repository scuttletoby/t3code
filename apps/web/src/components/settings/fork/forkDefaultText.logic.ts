/**
 * Fork: the "Default: …" end of every Fork settings row's help, read from the code's defaults
 * (`DEFAULT_SERVER_SETTINGS` and the contract constants built the same way), so the help cannot name
 * another default than the one a new machine gets. forkDefaultText.logic.test.ts fails on a row that
 * writes its default by hand.
 */
import {
  DEFAULT_SERVER_SETTINGS,
  DEFAULT_USAGE_PACING_INSTANCE_SETTINGS,
} from "@t3tools/contracts";

import { HANDOFF_MODE_OPTIONS, handoffRolesLabel } from "./handoffSettings.logic";
import { MODEL_POLICY_MODE_OPTIONS } from "./modelPolicySettings.logic";
import { PLACEMENT_MODE_OPTIONS } from "./placementSettings.logic";
import {
  formatExemptLabels,
  formatLowerEffort,
  USAGE_PACING_GATE_OPTIONS,
} from "./usagePacingSettings.logic";

const D = DEFAULT_SERVER_SETTINGS;
const onOff = (on: boolean) => (on ? "on" : "off");
const textOrEmpty = (text: string) => (text === "" ? "empty" : text);
const labelOf = (
  options: ReadonlyArray<{ readonly value: string; readonly label: string }>,
  value: string,
) => options.find((option) => option.value === value)?.label ?? value;
const pacingAccount = DEFAULT_USAGE_PACING_INSTANCE_SETTINGS;

export const FORK_DEFAULT_TEXT = {
  automaticUpdates: onOff(D.automaticUpdates),
  automaticUpdatesQuietCommand: textOrEmpty(D.automaticUpdatesQuietCommand),
  updateCommand: textOrEmpty(D.updateCommand),
  usagePacingGate: labelOf(USAGE_PACING_GATE_OPTIONS, D.usagePacingGate),
  usagePacingLowerEffort: textOrEmpty(formatLowerEffort(D.usagePacingLowerEffort)),
  usagePacingExemptLenses: onOff(D.usagePacingExempt.lenses),
  usagePacingExemptLabels: textOrEmpty(formatExemptLabels(D.usagePacingExempt.issueLabels)),
  usagePacingAccount: `${pacingAccount.reservePercent}% kept, ${
    pacingAccount.burnFirst ? "use this account first" : "no account first"
  }`,
  accountFailover: onOff(D.accountFailover),
  accountOrder: textOrEmpty(D.accountOrder.join(", ")),
  // No entry: every thread follows the order.
  accountThreadRules: Object.keys(D.accountThreadRules).length === 0 ? "none" : "set",
  proactiveDelegation: onOff(D.proactiveDelegation),
  waitFor: onOff(D.waitFor.enabled),
  agentSlots: onOff(D.agentSlots.enabled),
  // No account named: every account's limit is 0, no limit.
  agentSlotsPerAccount: Object.keys(D.agentSlots.maxPerAccount).length === 0 ? "0" : "set",
  modelPolicy: labelOf(MODEL_POLICY_MODE_OPTIONS, D.modelPolicy.mode),
  placement: labelOf(PLACEMENT_MODE_OPTIONS, D.placement.mode),
  handoff: labelOf(HANDOFF_MODE_OPTIONS, D.handoff.mode),
  handoffRoles: handoffRolesLabel(D.handoff.roles ?? "inherit"),
  handoffInstructions: textOrEmpty(D.handoff.instructions),
  reviewRules: "preset" in D.reviewRules ? String(D.reviewRules.preset) : "off",
  playtest: onOff(D.playtest.enabled),
  assistant: onOff(D.assistant.enabled),
  stopFinishedChildren: onOff(D.stopFinishedChildren.enabled),
  autoUnlinkFinishedPullRequests: onOff(D.autoUnlinkFinishedPullRequests),
  armedSweep: D.armedSweep.mode,
  mcpProfile: D.mcpProfile,
  mcpSubagentProfile: D.mcpSubagentProfile,
  mcpThreadProfiles: Object.keys(D.mcpThreadProfiles).length === 0 ? "none" : "set",
  hostTools:
    Object.keys(D.hostTools.computers).length === 0 && D.hostTools.projects.length === 0
      ? "every computer on, no project allowed"
      : "set",
} as const;

export type ForkDefaultTextKey = keyof typeof FORK_DEFAULT_TEXT;

/** `Default: off.`, for the setting's row help. */
export const defaultIs = (key: ForkDefaultTextKey) => `Default: ${FORK_DEFAULT_TEXT[key]}.`;
