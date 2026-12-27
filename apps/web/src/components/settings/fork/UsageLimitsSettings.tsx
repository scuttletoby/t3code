/**
 * Fork (usage limits display settings, fork issue 2748): UI rows in Settings > Fork for
 * `hiddenUsageWindows` and `usagePlanLabels`.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { type ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { DEFAULT_SERVER_SETTINGS } from "@t3tools/contracts/settings";
import { XIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "../../ui/button";
import { Checkbox } from "../../ui/checkbox";
import { Input } from "../../ui/input";
import { useSettingsScope } from "../SettingsScopeContext";
import { SettingResetButton, SettingsSection } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";
import { useScopedSettings, useUpdateScopedSettings } from "../useScopedSettings";
import { targetsDiffer } from "../waitsAndSlotsSettings.logic";
import { ForkRow, useSelectedProviders } from "./ForkRow";
import { accountsInUse } from "./forkAccountsInUse.logic";
import {
  addHiddenUsageWindowPattern,
  discoverUsageWindows,
  isDiscoveredWindowHidden,
  planLabelPatchForChange,
  removeHiddenUsageWindowPattern,
  toggleHiddenUsageWindow,
  usagePlanLabelRows,
} from "./usageLimitsSettings.logic";

const MIXED = "The selected environments have different values. Select one environment to edit it.";

export function UsageLimitsSettingsSection() {
  return (
    <SettingsSection id="fork-usage-limits-section" title="Usage · Limits">
      <HiddenUsageWindowsRow />
      <UsagePlanLabelsRow />
    </SettingsSection>
  );
}

function HiddenUsageWindowsRow() {
  const searchableSetting = useSearchableSetting();
  const updateSettings = useUpdateScopedSettings();
  const hidden = useScopedSettings((settings) => settings.hiddenUsageWindows);
  const { targets } = useSettingsScope();
  const providers = useSelectedProviders();
  const mixed = targetsDiffer(targets, (settings) => settings.hiddenUsageWindows);
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);

  const discovered = discoverUsageWindows(providers);

  const handleAdd = () => {
    const result = addHiddenUsageWindowPattern(hidden, draft);
    if (!result.ok) {
      setError(result.error);
      return;
    }
    setError(null);
    setDraft("");
    void updateSettings({ hiddenUsageWindows: [...result.next] });
  };

  return (
    <ForkRow
      serverScoped
      {...searchableSetting("usage-limits-hidden-windows")}
      settingKeys={["hiddenUsageWindows"]}
      lockPaths={["hiddenUsageWindows"]}
      mixed={mixed}
      description={
        mixed
          ? MIXED
          : "Hide limits you do not need on the Usage · Limits page: untick one your provider reports, or type its name or the start of it."
      }
      resetAction={
        !mixed && hidden.length > 0 ? (
          <SettingResetButton
            ariaLabel="Reset hidden usage windows to default"
            onClick={() =>
              void updateSettings({
                hiddenUsageWindows: [...DEFAULT_SERVER_SETTINGS.hiddenUsageWindows],
              })
            }
          />
        ) : null
      }
    >
      {mixed ? null : (
        <div className="flex flex-col gap-3 pb-2">
          {discovered.length > 0 ? (
            <div className="flex flex-col gap-1.5">
              <span className="text-xs font-medium text-muted-foreground">
                Reported windows (uncheck to hide)
              </span>
              <div className="grid gap-1.5 sm:grid-cols-2">
                {discovered.map((window) => {
                  const isHidden = isDiscoveredWindowHidden(window, hidden);
                  return (
                    <label
                      key={window.key}
                      className="flex cursor-pointer items-center gap-2 rounded-md border border-border/60 px-2.5 py-1.5 text-xs"
                    >
                      <Checkbox
                        checked={!isHidden}
                        aria-label={`Show ${window.driverLabel} ${window.displayLabel}`}
                        onCheckedChange={(checked) => {
                          const next = toggleHiddenUsageWindow(hidden, window, !checked);
                          void updateSettings({ hiddenUsageWindows: [...next] });
                        }}
                      />
                      <span className="truncate font-medium text-foreground">
                        {window.driverLabel}
                      </span>
                      <span className="truncate text-muted-foreground">{window.displayLabel}</span>
                    </label>
                  );
                })}
              </div>
            </div>
          ) : null}

          <div className="flex flex-col gap-1.5">
            <div className="flex items-center gap-2">
              <Input
                value={draft}
                onChange={(event) => {
                  setDraft(event.target.value);
                  if (error) setError(null);
                }}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    event.preventDefault();
                    handleAdd();
                  }
                }}
                placeholder="Name of a limit, such as Claude & GPT (shared)"
                aria-label="Hide usage window pattern"
                size="compact"
              />
              <Button type="button" size="xs" variant="outline" onClick={handleAdd}>
                Hide
              </Button>
            </div>
            {error ? <p className="text-xs text-destructive">{error}</p> : null}
          </div>

          {hidden.length > 0 ? (
            <div className="flex flex-wrap gap-1.5" data-testid="hidden-usage-windows-list">
              {hidden.map((entry) => (
                <span
                  key={entry}
                  className="inline-flex items-center gap-1 rounded-md border border-border/70 bg-muted/50 px-2 py-0.5 text-xs text-foreground"
                >
                  <span>{entry}</span>
                  <button
                    type="button"
                    aria-label={`Unhide ${entry}`}
                    className="inline-flex text-muted-foreground hover:text-foreground"
                    onClick={() =>
                      void updateSettings({
                        hiddenUsageWindows: [...removeHiddenUsageWindowPattern(hidden, entry)],
                      })
                    }
                  >
                    <XIcon className="size-3" />
                  </button>
                </span>
              ))}
            </div>
          ) : null}
        </div>
      )}
    </ForkRow>
  );
}

function UsagePlanLabelsRow() {
  const searchableSetting = useSearchableSetting();
  const updateSettings = useUpdateScopedSettings();
  const overrides = useScopedSettings((settings) => settings.usagePlanLabels);
  const { targets } = useSettingsScope();
  const providers = useSelectedProviders();
  const mixed = targetsDiffer(targets, (settings) => settings.usagePlanLabels);
  const [drafts, setDrafts] = useState<Readonly<Record<string, string>>>({});

  const { rows, note } = accountsInUse(
    usagePlanLabelRows(providers, overrides),
    providers,
    (row) => row.override !== "",
  );
  const hasAnyOverride = Object.keys(overrides).length > 0;

  const commit = (instanceId: ProviderInstanceId, value: string) => {
    const trimmed = value.trim();
    const saved = overrides[instanceId] ?? "";
    setDrafts((current) => {
      if (!(instanceId in current)) return current;
      const next = { ...current };
      delete next[instanceId];
      return next;
    });
    if (trimmed === saved) return;
    void updateSettings({ usagePlanLabels: planLabelPatchForChange(instanceId, trimmed) });
  };

  return (
    <ForkRow
      serverScoped
      {...searchableSetting("usage-limits-plan-labels")}
      settingKeys={["usagePlanLabels"]}
      lockPaths={["usagePlanLabels"]}
      mixed={mixed}
      description={
        mixed
          ? MIXED
          : "The name of your plan (such as Pro or Max 20x), shown on Usage · Limits when the provider does not report it. Optional."
      }
      resetAction={
        !mixed && hasAnyOverride ? (
          <SettingResetButton
            ariaLabel="Reset usage plan labels to default"
            onClick={() => void updateSettings({ usagePlanLabels: {} })}
          />
        ) : null
      }
    >
      {mixed ? null : rows.length === 0 ? (
        <p className="pb-2 text-xs text-muted-foreground">
          {note ?? "No provider instances configured."}
        </p>
      ) : (
        <div className="flex flex-col gap-2 pb-2" data-testid="usage-plan-labels-list">
          {rows.map((row) => {
            const draft = drafts[row.instanceId] ?? row.override;
            return (
              <div
                key={row.instanceId}
                className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 px-2.5 py-1.5 text-xs"
              >
                <div className="flex min-w-0 flex-col">
                  <span className="truncate font-medium text-foreground">{row.displayName}</span>
                  <span className="truncate text-muted-foreground">
                    {row.driverLabel} ·{" "}
                    {row.detectedPlan ? `Detected: ${row.detectedPlan}` : "No plan reported"}
                  </span>
                </div>
                <Input
                  value={draft}
                  placeholder={row.detectedPlan ?? "e.g. Pro"}
                  aria-label={`Plan label for ${row.displayName}`}
                  size="compact"
                  className="w-36"
                  onChange={(event) =>
                    setDrafts((current) => ({
                      ...current,
                      [row.instanceId]: event.target.value,
                    }))
                  }
                  onBlur={() => commit(row.instanceId, draft)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") {
                      event.preventDefault();
                      commit(row.instanceId, draft);
                    }
                  }}
                />
              </div>
            );
          })}
        </div>
      )}
    </ForkRow>
  );
}
