import { PI_FOLDER_CHOICES, PI_FOLDER_NOTICE } from "@t3tools/client-runtime/contract-labels";
import type { ServerSettings, ServerSettingsPatch } from "@t3tools/contracts";
import { useGT, useMessages } from "gt-react-native";
import { ListChoiceRow as SettingsChoiceRow } from "../../components/ui/ListChoiceRow";
import { SettingsSection } from "./components/SettingsSection";

export function PiFolderLimitSection({
  selected,
  managed,
  disabled,
  write,
}: {
  selected: ServerSettings["piFolderLimit"] | null;
  managed: string | undefined;
  disabled: boolean;
  write: (patch: ServerSettingsPatch) => void;
}) {
  const m = useMessages();
  const gt = useGT();
  return (
    <SettingsSection
      title={selected === null ? gt`Pi folder limit · Mixed` : gt`Pi folder limit`}
      footer={managed ?? m(PI_FOLDER_NOTICE)}
    >
      {PI_FOLDER_CHOICES.map((choice, index) => (
        <SettingsChoiceRow
          key={choice.value}
          label={m(choice.title)}
          description={m(choice.description)}
          selected={selected === choice.value}
          separated={index > 0}
          disabled={disabled || choice.value === "only"}
          onPress={() => write({ piFolderLimit: choice.value })}
        />
      ))}
    </SettingsSection>
  );
}
