import { PI_FOLDER_CHOICES, PI_FOLDER_NOTICE } from "@t3tools/client-runtime/contract-labels";
import { useGT, useMessages } from "gt-react";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "../ui/select";
import { SettingsRow } from "./settingsLayout";
import { useSearchableSetting } from "./settingsSearch";
import {
  useScopedSettings,
  useScopedSettingsMixed,
  useUpdateScopedSettings,
} from "./useScopedSettings";

export function PiFolderLimitRow() {
  const searchableSetting = useSearchableSetting();
  const gt = useGT();
  const m = useMessages();
  const settings = useScopedSettings();
  const updateSettings = useUpdateScopedSettings();
  const mixedFolderLimit = useScopedSettingsMixed(["piFolderLimit"]);
  return (
    <SettingsRow
      serverScoped
      settingKeys={["piFolderLimit"]}
      mixed={mixedFolderLimit}
      {...searchableSetting("pi-folder-limit")}
      description={
        <>
          {m(PI_FOLDER_NOTICE)} {m(PI_FOLDER_CHOICES[1].description)}
        </>
      }
      control={
        <Select
          value={mixedFolderLimit ? null : settings.piFolderLimit}
          onValueChange={(value) => {
            if (value === "anywhere" || value === "ask") updateSettings({ piFolderLimit: value });
          }}
        >
          <SelectTrigger size="sm" aria-label={gt`Pi folder limit`}>
            <SelectValue>
              {mixedFolderLimit
                ? gt({ context: "values differ across targets" })`Mixed`
                : m(
                    PI_FOLDER_CHOICES.find((choice) => choice.value === settings.piFolderLimit)
                      ?.title ?? PI_FOLDER_CHOICES[0].title,
                  )}
            </SelectValue>
          </SelectTrigger>
          <SelectPopup align="end" alignItemWithTrigger={false}>
            {PI_FOLDER_CHOICES.map((choice) => (
              <SelectItem
                key={choice.value}
                value={choice.value}
                disabled={choice.value === "only"}
              >
                <div className="grid max-w-72 gap-0.5">
                  <span className="font-medium">{m(choice.title)}</span>
                  <span className="text-xs leading-4 text-muted-foreground">
                    {m(choice.description)}
                  </span>
                </div>
              </SelectItem>
            ))}
          </SelectPopup>
        </Select>
      }
    />
  );
}
