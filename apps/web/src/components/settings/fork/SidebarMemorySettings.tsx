/**
 * Fork (sidebar Memory section): the switch `sidebarMemoryEnabled` (this device only, off by
 * default), the same one the sidebar's right-click menu flips; here for touch screens, which have
 * no right-click. Docs: docs/fork/settings/client.sidebarMemoryEnabled.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { DEFAULT_CLIENT_SETTINGS } from "@t3tools/contracts/settings";

import { updateClientSettings, useClientSettings } from "../../../hooks/useSettings";
import { Switch } from "../../ui/switch";
import { SettingResetButton, SettingsRow } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";

export function SidebarMemoryRow() {
  const searchableSetting = useSearchableSetting();
  const enabled = useClientSettings((settings) => settings.sidebarMemoryEnabled);
  return (
    <SettingsRow
      {...searchableSetting("sidebar-memory")}
      devicePreference
      description="On: the foot of the sidebar shows memory used on each machine and in total. Off (default): as usual. Right-click the sidebar to switch it too. This device only."
      resetAction={
        enabled !== DEFAULT_CLIENT_SETTINGS.sidebarMemoryEnabled ? (
          <SettingResetButton
            ariaLabel="Reset sidebar memory to default"
            onClick={() =>
              void updateClientSettings({
                sidebarMemoryEnabled: DEFAULT_CLIENT_SETTINGS.sidebarMemoryEnabled,
              })
            }
          />
        ) : null
      }
      control={
        <Switch
          checked={enabled}
          onCheckedChange={(checked) =>
            void updateClientSettings({ sidebarMemoryEnabled: Boolean(checked) })
          }
          aria-label="Sidebar memory"
        />
      }
    />
  );
}
