/**
 * Fork (calm sidebar): the calm view's switch on the phone's General settings page. Per device,
 * kept in the fork's own store (calmHomeStore.ts); upstream's mobile preferences are untouched.
 * Below it, each connected server's thread roles (ForkThreadRolesSettings.tsx).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { View } from "react-native";

import { AppText as Text } from "../../components/ui/AppText";
import { SettingsSection } from "../../features/settings/components/SettingsSection";
import { SettingsSwitchRow } from "../../features/settings/components/SettingsSwitchRow";
import { useCalmHomeSwitch } from "./calmHomeDeviceStore";
import { CALM_HOME_ENABLED_KEY } from "./calmHomeStore";
import { ForkThreadRolesSettings } from "./ForkThreadRolesSettings";

export function ForkCalmHomeSettings() {
  const [enabled, setEnabled] = useCalmHomeSwitch(CALM_HOME_ENABLED_KEY);
  return (
    <View className="gap-3">
      <SettingsSection title="Calm view">
        <SettingsSwitchRow
          icon="line.3.horizontal.decrease.circle"
          label="Calm view"
          value={enabled}
          onValueChange={setEnabled}
        />
      </SettingsSection>
      <Text className="px-2 text-sm text-foreground-muted">
        Show the assistant and project orchestrator threads on top and fold the other threads into
        one group. Search shows every thread. This switch is for this device only.
      </Text>
      <ForkThreadRolesSettings />
    </View>
  );
}
