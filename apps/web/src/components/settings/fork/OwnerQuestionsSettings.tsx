/**
 * Fork (owner questions): the switch `ownerQuestionsPage`, saved on this device. On, the Issues
 * entry opens "Waiting on you" (components/fork/ownerQuestions); off, upstream's Issues page.
 */
import { useGT } from "gt-react";

import { updateClientSettings, useClientSettings } from "../../../hooks/useSettings";
import { Switch } from "../../ui/switch";
import { SettingsRow } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";

export function OwnerQuestionsRow() {
  const gt = useGT();
  const searchableSetting = useSearchableSetting();
  const enabled = useClientSettings((settings) => settings.ownerQuestionsPage);
  return (
    <SettingsRow
      {...searchableSetting("owner-questions-page")}
      devicePreference
      description={gt`Open Issues on this device to see questions, sign-ins and other steps that need your attention. Turn this off to open the full issue list instead.`}
      control={
        <Switch
          checked={enabled}
          onCheckedChange={(checked) => void updateClientSettings({ ownerQuestionsPage: checked })}
          aria-label={searchableSetting("owner-questions-page").title}
        />
      }
    />
  );
}
