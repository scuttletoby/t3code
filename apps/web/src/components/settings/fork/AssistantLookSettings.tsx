/**
 * Fork (assistant texting look): the switch `assistantChatView` (this device only, on
 * by default). The thread keeps upstream's DOM when off.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { DEFAULT_CLIENT_SETTINGS } from "@t3tools/contracts/settings";

import { updateClientSettings, useClientSettings } from "../../../hooks/useSettings";
import { Switch } from "../../ui/switch";
import { SettingResetButton, SettingsRow } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";

export function AssistantLookRow() {
  const searchableSetting = useSearchableSetting();
  const enabled = useClientSettings((settings) => settings.assistantChatView);
  return (
    <SettingsRow
      {...searchableSetting("assistant-look")}
      devicePreference
      description="On (default): the assistant's own page feels like texting, with neutral chat bubbles, its face, and compact folded tool activity. Off: as usual. This device only."
      resetAction={
        enabled !== DEFAULT_CLIENT_SETTINGS.assistantChatView ? (
          <SettingResetButton
            ariaLabel="Reset assistant chat view to default"
            onClick={() =>
              void updateClientSettings({
                assistantChatView: DEFAULT_CLIENT_SETTINGS.assistantChatView,
              })
            }
          />
        ) : null
      }
      control={
        <Switch
          checked={enabled}
          onCheckedChange={(checked) =>
            void updateClientSettings({ assistantChatView: Boolean(checked) })
          }
          aria-label="Assistant chat view"
        />
      }
    />
  );
}
