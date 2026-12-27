/**
 * Fork: how often the desktop app offers an update (`desktopUpdatesOncePerDay`, this device only).
 * apps/desktop/src/updates/forkUpdatePace.ts reads it. Shown in the desktop app alone: a browser
 * gets no app updates.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { isElectron } from "../../../env";
import { updateClientSettings, useClientSettings } from "../../../hooks/useSettings";
import { Switch } from "../../ui/switch";
import { SettingsRow } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";

export function DesktopUpdatesDailyRow() {
  const searchableSetting = useSearchableSetting();
  const oncePerDay = useClientSettings((settings) => settings.desktopUpdatesOncePerDay);
  if (!isElectron) return null;
  return (
    <SettingsRow
      {...searchableSetting("desktop-updates-daily")}
      devicePreference
      description="On: this app offers you at most one update in 24 hours. Off: it offers every new release, which can be many a day. Check for Updates always looks at once. You choose when to install."
      control={
        <Switch
          checked={oncePerDay}
          onCheckedChange={(checked) =>
            void updateClientSettings({ desktopUpdatesOncePerDay: Boolean(checked) })
          }
          aria-label="Offer app updates once a day"
        />
      }
    />
  );
}
