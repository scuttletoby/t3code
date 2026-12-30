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

export function FinishedPullRequestsRow() {
  const searchableSetting = useSearchableSetting();
  const updateSettings = useUpdateScopedSettings();
  const { targets } = useSettingsScope();
  const current = useScopedSettings((settings) => settings.autoUnlinkFinishedPullRequests);
  const mixed = targetsDiffer(targets, (settings) => settings.autoUnlinkFinishedPullRequests);
  const initial = DEFAULT_SERVER_SETTINGS.autoUnlinkFinishedPullRequests;
  return (
    <ForkRow
      serverScoped
      {...searchableSetting("unlink-finished-pull-requests")}
      description={`Remove merged and closed pull requests after any final watch notification arrives. Turn this off to keep future links as history. ${defaultIs("autoUnlinkFinishedPullRequests")}`}
      settingKeys={["autoUnlinkFinishedPullRequests"]}
      lockPaths={["autoUnlinkFinishedPullRequests"]}
      mixed={mixed}
      resetAction={
        !mixed && current !== initial ? (
          <SettingResetButton
            ariaLabel="Reset removal of finished PRs to default"
            onClick={() => updateSettings({ autoUnlinkFinishedPullRequests: initial })}
          />
        ) : null
      }
      control={
        <Switch
          mixed={mixed}
          checked={!mixed && current}
          onCheckedChange={(checked) =>
            updateSettings({ autoUnlinkFinishedPullRequests: Boolean(checked) })
          }
          aria-label="Remove finished PRs from threads"
        />
      }
    />
  );
}
