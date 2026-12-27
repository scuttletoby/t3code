/**
 * Fork (owner questions): the switch `ownerQuestionsPage`, saved on this device. On, the Issues
 * entry opens "Waiting on you" (components/fork/ownerQuestions); off, upstream's Issues page.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { DEFAULT_OWNER_QUESTION_RULE, ownerQuestionRuleText } from "@t3tools/contracts/settings";

import { updateClientSettings, useClientSettings } from "../../../hooks/useSettings";
import { Switch } from "../../ui/switch";
import { SettingsRow } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";

export function OwnerQuestionsRow() {
  const searchableSetting = useSearchableSetting();
  const enabled = useClientSettings((settings) => settings.ownerQuestionsPage);
  return (
    <SettingsRow
      {...searchableSetting("owner-questions-page")}
      devicePreference
      description={`On: Issues opens Waiting on you, with every question, sign-in and step your agents need from you. Off: it opens the normal list of issues. ${ownerQuestionRuleText(DEFAULT_OWNER_QUESTION_RULE)} This device only.`}
      control={
        <Switch
          checked={enabled}
          onCheckedChange={(checked) => void updateClientSettings({ ownerQuestionsPage: checked })}
          aria-label="Issues opens Waiting on you"
        />
      }
    />
  );
}
