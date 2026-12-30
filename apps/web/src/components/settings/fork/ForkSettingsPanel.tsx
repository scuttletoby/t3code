/**
 * Fork: the Settings page "Fork" (/settings/fork), grouped into a few scannable sections with
 * rarely changed settings and tuning folded under one collapsed "Advanced" section. A project
 * screen shows only the settings a project may override.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { DEFAULT_SERVER_SETTINGS } from "@t3tools/contracts/settings";
import { ChevronRightIcon, CircleAlertIcon } from "lucide-react";
import { type ReactNode, useState } from "react";

import { cn } from "~/lib/utils";
import { Collapsible, CollapsiblePanel, CollapsibleTrigger } from "../../ui/collapsible";
import { ReviewRulesRow } from "../ReviewRulesSettings";
import { SettingsGroup } from "../SettingsGroup";
import { useSettingsScope } from "../SettingsScopeContext";
import {
  SettingsPageContainer,
  SettingsRow,
  SettingsSection,
  useSettingsSearchTargetId,
} from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";
import {
  AgentSlotsAdvancedRows,
  AgentSlotsPrimaryRow,
  WaitChecksSettingsSection,
  WaitForAdvancedRows,
  WaitForPrimaryRow,
} from "../WaitsAndSlotsSettings";
import { AGENT_SLOTS_NUMBER_FIELDS, WAIT_FOR_NUMBER_FIELDS } from "../waitsAndSlotsSettings.logic";
import { ArmedSweepSettings } from "./ArmedSweepSettings";
import { AssistantLookRow } from "./AssistantLookSettings";
import { AssistantRows } from "./AssistantSettings";
import { CalmSidebarRow, ThreadRolesRow } from "./CalmSidebarSettings";
import { forkFeatureStatuses } from "./forkStatus.logic";
import { DesktopUpdatesDailyRow } from "./DesktopUpdatesDailyRow";
import { HandoffAdvancedRows, HandoffPrimaryRows } from "./HandoffSettings";
import { handoffSourceProblem } from "./handoffSettings.logic";
import { HostToolsSettings } from "./HostToolsSettings";
import { hostToolsUnreadableText } from "./hostToolsSettings.logic";
import { McpProfileSettings } from "./McpProfileSettings";
import { ModelPolicySettings } from "./ModelPolicySettings";
import { unreadableModelPolicyText } from "./modelPolicySettings.logic";
import { OwnerQuestionsRow } from "./OwnerQuestionsSettings";
import { MachineDrainRow } from "./MachineDrainSettings";
import { PlacementSettings } from "./PlacementSettings";
import { unreadablePlacementText } from "./placementSettings.logic";
import { PlaytestSettings } from "./PlaytestSettings";
import { StopFinishedChildrenSettings } from "./StopFinishedChildrenSettings";
import {
  AutomaticUpdatesQuietCommandRow,
  AutomaticUpdatesRow,
  UpdateCommandRow,
} from "./UpdatesSettings";
import {
  AccountOrderProjectRow,
  UsagePacingAdvancedRows,
  UsagePacingPrimaryRows,
} from "./UsagePacingSettings";
import { ProactiveDelegationRow } from "./ProactiveDelegationRow";
import { FinishedPullRequestsRow } from "./FinishedPullRequestsRow";
import { UsageLimitsSettingsSection } from "./UsageLimitsSettings";

const PROJECT_ADVANCED_TARGET_IDS: ReadonlyArray<string> = [
  "mcp-profiles",
  "mcp-profile-default",
  "mcp-subagent-profile",
  "wait-checks",
  "handoff-threads",
  "handoff-size",
  "handoff-idle",
  "handoff-source",
  "handoff-instructions",
  "playtest",
  "playtest-steps",
  "playtest-renew-minutes",
  "playtest-idle-minutes",
  "playtest-max-hours",
  "placement-needs",
];

const SERVER_ADVANCED_TARGET_IDS: ReadonlyArray<string> = [
  ...PROJECT_ADVANCED_TARGET_IDS,
  "usage-pacing",
  "usage-pacing-account-thread-rules",
  "usage-pacing-lower-effort",
  "usage-pacing-exempt-lenses",
  "usage-pacing-exempt-labels",
  ...AGENT_SLOTS_NUMBER_FIELDS.map((field) => `agentSlots-${field.key}`),
  ...WAIT_FOR_NUMBER_FIELDS.map((field) => `waitFor-${field.key}`),
  "stop-finished-children",
  "stop-finished-children-grace",
  "armed-sweep",
  "armed-sweep-scope",
  "armed-sweep-interval",
  "armed-sweep-stall",
  "armed-sweep-rerun-grace",
  "armed-sweep-cap",
  "model-policy",
  "model-policy-allow",
  "model-policy-picks",
  "mcp-thread-picks",
  "host-tools",
  "host-tools-computers",
  "host-tools-projects",
  "placement",
  "placement-labels",
  "placement-facts-command",
  "placement-never",
  "placement-weights",
  "thread-roles",
  "automatic-updates-quiet-command",
  "update-command",
];

export function ForkSettingsPanel() {
  const { connectedEnvironments, scope, targets } = useSettingsScope();
  const isProjectScope = scope.kind === "project" || scope.kind === "checkout";
  if (connectedEnvironments.length === 0) {
    return (
      <SettingsPageContainer>
        <SettingsSection id="fork-status-section" title="Fork">
          <SettingsRow
            title="No server connected"
            description="Fork settings live on a server. Connect one to see and change them."
          />
        </SettingsSection>
      </SettingsPageContainer>
    );
  }

  const advancedProblems = collectAdvancedProblems(targets, isProjectScope);

  if (isProjectScope) {
    return (
      <SettingsPageContainer>
        <ForkStatusSection />
        <SettingsSection id="fork-project-section" title="Project overrides">
          <AccountOrderProjectRow />
          <HandoffPrimaryRows isProjectScope />
          <ReviewRulesRow isProjectScope compactDetails />
        </SettingsSection>
        <ForkAdvancedSection
          summary="Tool profiles, custom wait checks, playtests, placement needs & handoff tuning"
          targetIds={PROJECT_ADVANCED_TARGET_IDS}
          problems={advancedProblems}
        >
          <McpProfileSettings isProjectScope />
          <WaitChecksSettingsSection />
          <SettingsSection id="handoff-advanced-section" title="Handoff overrides & tuning">
            <HandoffAdvancedRows isProjectScope />
          </SettingsSection>
          <PlaytestSettings isProjectScope />
          <PlacementSettings isProjectScope />
        </ForkAdvancedSection>
      </SettingsPageContainer>
    );
  }

  return (
    <SettingsPageContainer>
      <ForkStatusSection />
      <SettingsSection id="fork-agents-section" title="Agents & capacity">
        <ProactiveDelegationRow />
        <UsagePacingPrimaryRows />
        <AgentSlotsPrimaryRow />
        <WaitForPrimaryRow />
        <MachineDrainRow />
      </SettingsSection>
      <SettingsSection id="fork-workflow-section" title="Threads, reviews & updates">
        <HandoffPrimaryRows isProjectScope={false} />
        <ReviewRulesRow isProjectScope={false} compactDetails />
        <AssistantRows />
        <DesktopUpdatesDailyRow />
        <AutomaticUpdatesRow />
      </SettingsSection>
      <SettingsSection id="fork-interface-section" title="Interface">
        <OwnerQuestionsRow />
        <CalmSidebarRow />
        <FinishedPullRequestsRow />
        <AssistantLookRow />
      </SettingsSection>
      <UsageLimitsSettingsSection />
      <ForkAdvancedSection
        summary="Models, tool profiles, host tools, placement, playtests, reserves, waits, armed PR sweep & tuning"
        targetIds={SERVER_ADVANCED_TARGET_IDS}
        problems={advancedProblems}
      >
        <ModelPolicySettings />
        <McpProfileSettings isProjectScope={false} />
        <HostToolsSettings />
        <SettingsSection id="usage-pacing-advanced-section" title="Plan usage reserves & tuning">
          <UsagePacingAdvancedRows />
        </SettingsSection>
        <SettingsSection id="agent-slots-advanced-section" title="Agent slot limits & tuning">
          <AgentSlotsAdvancedRows />
        </SettingsSection>
        <StopFinishedChildrenSettings />
        <PlacementSettings isProjectScope={false} />
        <SettingsSection id="wait-for-advanced-section" title="Agent wait tuning">
          <WaitForAdvancedRows />
        </SettingsSection>
        <WaitChecksSettingsSection />
        <ArmedSweepSettings />
        <SettingsSection id="handoff-advanced-section" title="Handoff overrides & tuning">
          <HandoffAdvancedRows isProjectScope={false} />
        </SettingsSection>
        <SettingsSection id="thread-roles-section" title="Thread roles">
          <ThreadRolesRow />
        </SettingsSection>
        <PlaytestSettings isProjectScope={false} />
        <SettingsSection id="updates-advanced-section" title="Automatic updates">
          <AutomaticUpdatesQuietCommandRow />
          <UpdateCommandRow />
        </SettingsSection>
      </ForkAdvancedSection>
    </SettingsPageContainer>
  );
}

function collectAdvancedProblems(
  targets: ReturnType<typeof useSettingsScope>["targets"],
  isProjectScope: boolean,
): ReadonlyArray<string> {
  const problems: Array<string> = [];
  const first = targets[0]?.settings;
  if (first === undefined) return problems;
  if (!isProjectScope && unreadableModelPolicyText(first.modelPolicy) !== null) {
    problems.push(
      "The stored model policy cannot be read and fails closed (Enforce, none allowed).",
    );
  }
  if (!isProjectScope && hostToolsUnreadableText(first.hostTools) !== null) {
    problems.push(
      "The stored host tools value cannot be read (every computer reads as off, no project allowed).",
    );
  }
  if (!isProjectScope && unreadablePlacementText(first.placement) !== null) {
    problems.push("The stored placement cannot be read (it reads as Off).");
  }
  const handoffProblem = handoffSourceProblem(first.handoff.source, first.handoff.command);
  if (handoffProblem !== null) problems.push(handoffProblem);
  return problems;
}

function ForkStatusSection() {
  const searchableSetting = useSearchableSetting();
  const { targets } = useSettingsScope();
  const statuses = forkFeatureStatuses(
    targets.length > 0 ? targets : [{ projectId: null, settings: DEFAULT_SERVER_SETTINGS }],
  );
  return (
    <SettingsSection id="fork-status-section" title="Overview">
      <SettingsRow
        {...searchableSetting("fork-status")}
        description="What this version adds to T3 Code, and what is on now (also when only one project or thread uses it). The defaults suit one person on one computer: you do not have to change anything here."
      >
        <ul className="grid gap-x-8 gap-y-1 pb-2 text-xs sm:grid-cols-2">
          {statuses.map((status) => (
            <li key={status.key} className="flex justify-between gap-2">
              <span className="text-muted-foreground">{status.label}</span>
              <span className={status.on ? "font-medium text-foreground" : "text-muted-foreground"}>
                {status.detail}
              </span>
            </li>
          ))}
        </ul>
      </SettingsRow>
    </SettingsSection>
  );
}

function ForkAdvancedSection({
  summary,
  targetIds,
  problems,
  children,
}: {
  readonly summary: string;
  readonly targetIds: ReadonlyArray<string>;
  readonly problems: ReadonlyArray<string>;
  readonly children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const searchTargetId = useSettingsSearchTargetId();
  const [seenSearchTargetId, setSeenSearchTargetId] = useState<string | null>(null);
  if (seenSearchTargetId !== searchTargetId) {
    setSeenSearchTargetId(searchTargetId);
    if (searchTargetId !== null && targetIds.includes(searchTargetId)) setOpen(true);
  }

  return (
    <section id="fork-advanced-section" className="outline-none">
      <Collapsible open={open} onOpenChange={setOpen}>
        <SettingsGroup divided={false}>
          <CollapsibleTrigger className="flex min-h-11 w-full items-center gap-2 rounded-xl px-3 py-2 text-left outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring sm:px-4">
            <ChevronRightIcon
              aria-hidden
              className={cn(
                "size-4 shrink-0 text-muted-foreground transition-transform duration-150 motion-reduce:transition-none",
                open && "rotate-90",
              )}
            />
            <span className="shrink-0 text-sm font-medium">Advanced</span>
            <span className="min-w-0 truncate text-xs text-muted-foreground">{summary}</span>
          </CollapsibleTrigger>
          {problems.length > 0 ? (
            <div
              role="status"
              className="grid gap-1 border-t border-border/50 px-3 py-2 text-xs text-warning-foreground sm:px-4"
            >
              {problems.map((problem) => (
                <p key={problem} className="flex items-start gap-1.5">
                  <CircleAlertIcon aria-hidden className="mt-px size-3.5 shrink-0" />
                  <span>Under Advanced: {problem}</span>
                </p>
              ))}
            </div>
          ) : null}
        </SettingsGroup>
        <CollapsiblePanel>
          <div className="mt-6 flex flex-col gap-6">{children}</div>
        </CollapsiblePanel>
      </Collapsible>
    </section>
  );
}
