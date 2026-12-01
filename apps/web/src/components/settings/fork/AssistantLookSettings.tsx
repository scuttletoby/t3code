/**
 * Fork (assistant texting look): the switch `assistantChatView` (this device only, on
 * by default) that draws the assistant's thread as texting. Only the thread holding the assistant
 * role changes. Docs: docs/fork/README.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { DEFAULT_CLIENT_SETTINGS } from "@t3tools/contracts";

import { updateClientSettings, useClientSettings } from "../../../hooks/useSettings";
import { Switch } from "../../ui/switch";
import { SettingResetButton, SettingsRow, SettingsSection } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";

export function AssistantLookRow() {
  const searchableSetting = useSearchableSetting();
  const enabled = useClientSettings((settings) => settings.assistantChatView);
  return (
    <SettingsRow
      {...searchableSetting("assistant-look")}
      devicePreference
      description="On (default): the assistant's thread looks like texting, with bubbles on the left and a small face. Off: as usual. This device only."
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

export function AssistantLookSettings() {
  return (
    <SettingsSection id="assistant-look-section" title="Assistant chat view">
      <AssistantLookRow />
    </SettingsSection>
  );
}
