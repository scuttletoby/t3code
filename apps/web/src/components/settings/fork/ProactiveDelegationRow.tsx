/* oxlint-disable t3code/no-untranslated-copy -- The Fork settings page uses English copy. */
import { DEFAULT_SERVER_SETTINGS } from "@t3tools/contracts/settings";

import { Switch } from "../../ui/switch";
import { useSettingsScope } from "../SettingsScopeContext";
import { SettingResetButton } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";
import { useScopedSettings, useUpdateScopedSettings } from "../useScopedSettings";
import { targetsDiffer } from "../waitsAndSlotsSettings.logic";
import { ForkRow } from "./ForkRow";
import { defaultIs } from "./forkDefaultText.logic";

export function ProactiveDelegationRow() {
  const searchableSetting = useSearchableSetting();
  const updateSettings = useUpdateScopedSettings();
  const { targets } = useSettingsScope();
  const current = useScopedSettings((settings) => settings.proactiveDelegation);
  const mixed = targetsDiffer(targets, (settings) => settings.proactiveDelegation);
  const initial = DEFAULT_SERVER_SETTINGS.proactiveDelegation;
  return (
    <ForkRow
      serverScoped
      {...searchableSetting("proactive-delegation")}
      description={`When off, T3 tells agents to work alone unless you ask for help from another agent. When on, T3 suggests a separate reviewer. Applies to new sessions. Assistant and orchestrator roles can always delegate. ${defaultIs("proactiveDelegation")}`}
      settingKeys={["proactiveDelegation"]}
      lockPaths={["proactiveDelegation"]}
      mixed={mixed}
      resetAction={
        !mixed && current !== initial ? (
          <SettingResetButton
            ariaLabel="Reset delegation to default"
            onClick={() => updateSettings({ proactiveDelegation: initial })}
          />
        ) : null
      }
      control={
        <Switch
          mixed={mixed}
          checked={!mixed && current}
          onCheckedChange={(checked) => updateSettings({ proactiveDelegation: Boolean(checked) })}
          aria-label="Let agents delegate without asking"
        />
      }
    />
  );
}
