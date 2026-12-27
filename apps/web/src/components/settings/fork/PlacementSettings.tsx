/**
 * Fork (placement P9): Settings for `placement` (per machine, so one selected environment at a time)
 * and `placementNeeds` (a project screen shows only these). Person-only: no agent tool writes either.
 * Guide: docs/fork/placement.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import {
  DEFAULT_PLACEMENT_SETTINGS,
  DEFAULT_SERVER_SETTINGS,
  type PlacementMode,
  type PlacementSettings as PlacementValue,
  type PlacementSettingsPatch,
  type PlacementWeight,
} from "@t3tools/contracts/settings";

import * as Equal from "effect/Equal";
import { useState } from "react";

import { useLinkedEnvironments } from "../../../state/peerLinks";
import { Button } from "../../ui/button";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "../../ui/select";
import { useSettingsScope } from "../SettingsScopeContext";
import { SettingResetButton, SettingsSection, useSettingsSearchTargetId } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";
import {
  useClearScopedSettings,
  useScopedSettingSource,
  useScopedSettings,
  useScopedSettingsMixed,
  useUpdateScopedSettings,
} from "../useScopedSettings";
import { CommitTextField } from "./CommitTextField";
import { ForkAdvanced, ForkRow, OptionLines } from "./ForkRow";
import { defaultIs } from "./forkDefaultText.logic";
import {
  isDefaultPlacement,
  parseFactsCommand,
  parsePlacementLabels,
  parsePlacementNever,
  PLACEMENT_MODE_OPTIONS,
  PLACEMENT_WEIGHT_OPTIONS,
  placementLabelsText,
  placementNeedsView,
  placementNeverText,
  placementSavePatch,
  placementWeightRows,
  unreadablePlacementText,
  placementWeightPatch,
} from "./placementSettings.logic";

const TITLE = "Where delegated work runs";
const { mode, labels, factsCommand, never, weights } = DEFAULT_PLACEMENT_SETTINGS;
const DEFAULT_PLACEMENT_FIELDS = { mode, labels, factsCommand, never, weights };
const GUIDE_URL = "https://github.com/scuttletoby/t3code/blob/main/docs/fork/placement.md";
const ADVANCED_IDS = ["placement-never", "placement-weights"];
const DETAIL_IDS = [
  ...ADVANCED_IDS,
  "placement-labels",
  "placement-facts-command",
  "placement-needs",
];

export function PlacementSettings({ isProjectScope }: { readonly isProjectScope: boolean }) {
  const searchableSetting = useSearchableSetting();
  const searchTargetId = useSettingsSearchTargetId();
  const { targets } = useSettingsScope();
  const target = targets.length === 1 ? targets[0]! : null;
  const linked = useLinkedEnvironments((target?.environmentId ?? null) as EnvironmentId | null);
  const [asked, setAsked] = useState(false);
  // A computer that others link to is not told so here, hence the button.
  const nothingToPlace =
    !isProjectScope &&
    target !== null &&
    linked.size === 0 &&
    unreadablePlacementText(target.settings.placement) === null &&
    isDefaultPlacement(target.settings.placement) &&
    Equal.equals(target.settings.placementNeeds, DEFAULT_SERVER_SETTINGS.placementNeeds);
  if (nothingToPlace && !asked && !DETAIL_IDS.includes(searchTargetId ?? "")) {
    return (
      <SettingsSection id="placement-section" title={TITLE}>
        <ForkRow
          serverScoped
          {...searchableSetting("placement")}
          lockPaths={["placement"]}
          description="For two or more computers: rules that pick which one runs a sub-agent's work. This computer has no other one linked, so its work runs here. Link one in Settings → Environments."
          control={
            <Button size="sm" variant="outline" onClick={() => setAsked(true)}>
              Show anyway
            </Button>
          }
        />
      </SettingsSection>
    );
  }
  return (
    <SettingsSection id="placement-section" title={TITLE}>
      {isProjectScope ? null : <MachineRowsForScope />}
      <NeedsRow isProjectScope={isProjectScope} />
    </SettingsSection>
  );
}

/**
 * {@link MachineRows} keyed by the one selected environment, so a route change to another machine
 * remounts it: a text box's typed draft (kept while it has focus) can never save to the new machine.
 */
function MachineRowsForScope() {
  const { targets } = useSettingsScope();
  const key = targets.length === 1 ? `one:${targets[0]!.environmentId}` : "several";
  return <MachineRows key={key} />;
}

function MachineRows() {
  const searchableSetting = useSearchableSetting();
  const updateSettings = useUpdateScopedSettings();
  const { targets, connectedEnvironments } = useSettingsScope();
  const target = targets.length === 1 ? targets[0]! : null;
  const environmentId = (target?.environmentId ?? null) as EnvironmentId | null;
  const linked = useLinkedEnvironments(environmentId);
  const common = {
    serverScoped: true,
    settingKeys: ["placement"],
    lockPaths: ["placement"],
  } as const;
  if (target === null) {
    return (
      <ForkRow
        {...common}
        {...searchableSetting("placement")}
        mixed
        description="Placement is set per machine: its labels and facts command describe that machine. Select one environment to see it."
      />
    );
  }
  const shown: PlacementValue = target.settings.placement;
  const os =
    connectedEnvironments.find((environment) => environment.environmentId === environmentId)
      ?.serverConfig?.environment.platform.os ?? null;
  const unreadableText = unreadablePlacementText(shown);
  const save = (change: PlacementSettingsPatch, revert?: () => void) =>
    updateSettings(
      { placement: placementSavePatch(shown, change) },
      revert ? { onFailed: revert } : undefined,
    );
  const option = PLACEMENT_MODE_OPTIONS.find((candidate) => candidate.value === shown.mode);
  const weightRows = placementWeightRows(shown.weights, linked);

  return (
    <>
      <ForkRow
        {...common}
        {...searchableSetting("placement")}
        description={
          <OptionLines
            lead="Whether rules pick which of your linked computers runs a sub-agent's work, from each one's free memory and cores, agent slots, labels and its command's answer."
            options={PLACEMENT_MODE_OPTIONS}
            selected={shown.mode}
            tail={
              <>
                The labels and the command below are what other computers read about this one.{" "}
                {defaultIs("placement")}{" "}
                <a href={GUIDE_URL} target="_blank" rel="noreferrer" className="underline">
                  Guide
                </a>
              </>
            }
          />
        }
        resetAction={
          isDefaultPlacement(shown) ? null : (
            <SettingResetButton
              ariaLabel="Reset placement to default"
              onClick={() => save({ ...DEFAULT_PLACEMENT_FIELDS })}
            />
          )
        }
        control={
          <Select
            value={shown.mode}
            onValueChange={(next) => {
              if (next === null || (next === shown.mode && unreadableText === null)) return;
              save({ mode: next as PlacementMode });
            }}
          >
            <SelectTrigger size="sm" className="w-full sm:w-36" aria-label="Placement mode">
              <SelectValue>{option?.label ?? shown.mode}</SelectValue>
            </SelectTrigger>
            <SelectPopup align="end" alignItemWithTrigger={false}>
              {PLACEMENT_MODE_OPTIONS.map((candidate) => (
                <SelectItem hideIndicator key={candidate.value} value={candidate.value}>
                  {candidate.label}
                </SelectItem>
              ))}
            </SelectPopup>
          </Select>
        }
      >
        {unreadableText !== null ? (
          <div role="alert" className="pb-2 text-xs text-destructive-foreground">
            The settings file&apos;s placement cannot be read ({shown.problem}), so it reads as Off.
            It is kept as written until you save here; any change below replaces it, starting from
            the defaults.
            <code className="mt-1 block break-all text-muted-foreground">{unreadableText}</code>
          </div>
        ) : null}
      </ForkRow>
      <ForkRow
        {...searchableSetting("placement-labels")}
        lockPaths={["placement"]}
        description="What this computer has, as single words (such as gpu or windows), separated by commas or spaces. A project that needs a label only runs on a computer that has it."
        control={
          <CommitTextField
            ariaLabel="Placement labels"
            placeholder="gpu, windows"
            value={placementLabelsText(shown.labels)}
            onCommit={(text, revert) => {
              const result = parsePlacementLabels(text);
              if ("error" in result) return result.error;
              save({ labels: result.labels }, revert);
              return null;
            }}
          />
        }
      />
      <ForkRow
        {...searchableSetting("placement-facts-command")}
        lockPaths={["placement"]}
        description="The full path of one program on this machine, run with no arguments and no shell (on Windows, an .exe). Exit 0: free for work, each line it prints one more label. Any other exit, or no answer within 5 seconds: not available, with the reason. One answer serves 15 seconds. The guide links examples for Linux, macOS and Windows. Empty: only the slots decide."
        control={
          <CommitTextField
            ariaLabel="Facts command"
            placeholder={os === "windows" ? "C:\\t3-placement\\facts.exe" : "/path/to/facts.sh"}
            value={shown.factsCommand}
            onCommit={(text, revert) => {
              const result = parseFactsCommand(text, os);
              if ("error" in result) return result.error;
              save({ factsCommand: result.factsCommand }, revert);
              return null;
            }}
          />
        }
      />
      <ForkAdvanced targetIds={ADVANCED_IDS}>
        <ForkRow
          {...searchableSetting("placement-never")}
          lockPaths={["placement"]}
          description="Label groups that must never meet on one machine, one group per line (ci-runner, owner-logins). A machine with every label of a group gets no work this machine places."
          control={
            <CommitTextField
              multiline
              ariaLabel="Never groups"
              placeholder="ci-runner, owner-logins"
              value={placementNeverText(shown.never)}
              onCommit={(text, revert) => {
                const result = parsePlacementNever(text);
                if ("error" in result) return result.error;
                save({ never: result.never }, revert);
                return null;
              }}
            />
          }
        />
        <ForkRow
          {...searchableSetting("placement-weights")}
          lockPaths={["placement"]}
          description={
            weightRows.length === 0
              ? "How much work each linked machine gets from here. No machine is linked to this one."
              : "How much work each linked machine gets from here. Normal is the default; Manual only means placement never picks it, though an agent can still name it."
          }
        >
          {weightRows.length === 0 ? null : (
            <ul className="grid gap-1 pb-2 text-xs" aria-label="Machine weights">
              {weightRows.map((row) => (
                <li
                  key={row.id}
                  data-testid={`placement-weight-${row.id}`}
                  className="flex items-center justify-between gap-2"
                >
                  <span className="min-w-0 break-all">
                    {row.name ?? (
                      <>
                        <code>{row.id}</code>
                        <span className="ms-2 text-muted-foreground">(not linked now)</span>
                      </>
                    )}
                  </span>
                  {row.name === null ? (
                    <Button
                      size="compact"
                      variant="outline"
                      aria-label={`Remove the weight of ${row.id}`}
                      onClick={() => save({ weights: placementWeightPatch(row.id, null) })}
                    >
                      Remove
                    </Button>
                  ) : (
                    <Select
                      value={row.weight}
                      onValueChange={(next) => {
                        if (next === null || next === row.weight) return;
                        save({ weights: placementWeightPatch(row.id, next as PlacementWeight) });
                      }}
                    >
                      <SelectTrigger
                        size="sm"
                        className="w-36"
                        aria-label={`Weight of ${row.name}`}
                      >
                        <SelectValue>
                          {PLACEMENT_WEIGHT_OPTIONS.find((w) => w.value === row.weight)?.label}
                        </SelectValue>
                      </SelectTrigger>
                      <SelectPopup align="end" alignItemWithTrigger={false}>
                        {PLACEMENT_WEIGHT_OPTIONS.map((candidate) => (
                          <SelectItem hideIndicator key={candidate.value} value={candidate.value}>
                            {candidate.label}
                          </SelectItem>
                        ))}
                      </SelectPopup>
                    </Select>
                  )}
                </li>
              ))}
            </ul>
          )}
        </ForkRow>
      </ForkAdvanced>
    </>
  );
}

function NeedsRow({ isProjectScope }: { readonly isProjectScope: boolean }) {
  const searchableSetting = useSearchableSetting();
  const updateSettings = useUpdateScopedSettings();
  const clearScopedSettings = useClearScopedSettings();
  const source = useScopedSettingSource(["placementNeeds"]);
  const mixed = useScopedSettingsMixed(["placementNeeds"]) || source === "mixed";
  const needs = useScopedSettings((settings) => settings.placementNeeds);
  const common = {
    serverScoped: true,
    ...searchableSetting("placement-needs"),
    settingKeys: ["placementNeeds"],
    lockPaths: ["placementNeeds"],
  } as const;
  if (mixed) {
    return (
      <ForkRow
        {...common}
        mixed
        description="The selected environments or projects need different labels. Select one to edit them."
      />
    );
  }
  const view = placementNeedsView(needs);
  const scopeNote = isProjectScope
    ? source === "project"
      ? " This project's own needs replace the environment's."
      : " A change here gives this project its own needs."
    : " A project can set its own.";
  return (
    <ForkRow
      {...common}
      onResetOverride={() => clearScopedSettings(["placementNeeds"])}
      description={`Labels a machine must have to take this work (gpu, cuda), separated by commas or spaces. Empty: any machine fits.${scopeNote}`}
      control={
        <CommitTextField
          ariaLabel="Labels the work needs"
          placeholder="gpu"
          value={view.problem === null ? view.text : ""}
          onCommit={(text, revert) => {
            const result = parsePlacementLabels(text);
            if ("error" in result) return result.error;
            updateSettings({ placementNeeds: result.labels }, { onFailed: revert });
            return null;
          }}
        />
      }
    >
      {view.problem !== null ? (
        <div role="alert" className="pb-2 text-xs text-destructive-foreground">
          These needs cannot be read ({view.problem}), so this work goes to no machine. Saving
          labels here replaces them.
          <code className="mt-1 block break-all text-muted-foreground">{view.text}</code>
        </div>
      ) : null}
    </ForkRow>
  );
}
