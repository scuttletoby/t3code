import { DEFAULT_CLIENT_SETTINGS, type ClientSettings } from "@t3tools/contracts";
import type { ComponentType } from "react";
import { SettingsScopeContext, useSettingsScope } from "../SettingsScopeContext";
import { resolveSettingsScope } from "../settingsScope";
import { RestoreTarget } from "./subjects/RestoreTarget";

const extras = {
  calmSidebarEnabled: "Calm sidebar",
  ownerQuestionsPage: "Issues opens Waiting on you",
  assistantChatView: "Assistant chat view",
  desktopUpdatesOncePerDay: "Daily desktop updates",
} as const;

export function changedDeviceExtras(settings: ClientSettings) {
  return (Object.keys(extras) as Array<keyof typeof extras>)
    .filter((key) => settings[key] !== DEFAULT_CLIENT_SETTINGS[key])
    .map((key) => extras[key]);
}

export const deviceExtraDefaults = Object.fromEntries(
  Object.keys(extras).map((key) => [key, DEFAULT_CLIENT_SETTINGS[key as keyof typeof extras]]),
);

// The upstream restore compares and submits a mixed list. Give both operations the same
// empty set of computers, regardless of which project or computer the URL retains.
export const deviceOnlyScope = {
  scope: resolveSettingsScope({}, [], []),
  deviceOnly: true,
  environments: [],
  connectedEnvironments: [],
  environment: null,
  targets: [],
  target: null,
};

export function onDevice<Props extends object>(Component: ComponentType<Props>) {
  return function DeviceRestoreScope(props: Props) {
    const current = useSettingsScope();
    return (
      <SettingsScopeContext value={{ ...current, ...deviceOnlyScope }}>
        <RestoreTarget>
          <Component {...props} />
        </RestoreTarget>
      </SettingsScopeContext>
    );
  };
}
