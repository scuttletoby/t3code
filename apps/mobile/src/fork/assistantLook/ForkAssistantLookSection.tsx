/**
 * Fork (assistant texting look): the switch on the phone's Appearance settings page. Per device,
 * kept in the fork's own store (assistantLookStore.ts); upstream's mobile preferences are untouched.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { View } from "react-native";

import { AppText as Text } from "../../components/ui/AppText";
import { SettingsSection } from "../../features/settings/components/SettingsSection";
import { SettingsSwitchRow } from "../../features/settings/components/SettingsSwitchRow";
import { useAssistantChatView } from "./assistantLookDeviceStore";

export function ForkAssistantLookSection() {
  const [enabled, setEnabled] = useAssistantChatView();
  return (
    <View className="gap-3">
      <SettingsSection title="Assistant chat view">
        <SettingsSwitchRow
          icon="bubble.left.and.bubble.right"
          label="Assistant chat view"
          value={enabled}
          onValueChange={setEnabled}
        />
      </SettingsSection>
      <Text className="px-2 text-sm text-foreground-muted">
        Show the assistant's thread as a text chat: its replies in bubbles on the left with a small
        face. In the calm view, the assistant's row on the home list becomes a card that says when
        it has a new reply or waits on you. Other threads are unchanged. This switch is for this
        device only.
      </Text>
    </View>
  );
}
