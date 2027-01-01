import { PI_FOLDER_CHOICES, PI_FOLDER_NOTICE } from "@t3tools/client-runtime/contract-labels";
import type { ServerSettings, ServerSettingsPatch } from "@t3tools/contracts";
import { msg } from "gt-i18n";
import { useMessages } from "../../i18n/messages.ts";
import { GroupedSection } from "../../ui/Grouped.tsx";
import { ChoiceRow } from "./controls.tsx";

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
  return (
    <GroupedSection
      title={selected === null ? m(msg("Pi folder limit · Mixed")) : m(msg("Pi folder limit"))}
      footer={managed ?? m(PI_FOLDER_NOTICE)}
    >
      {PI_FOLDER_CHOICES.map((option) => (
        <ChoiceRow
          key={option.value}
          title={m(option.title)}
          description={m(option.description)}
          selected={selected === option.value}
          disabled={disabled || option.value === "only"}
          onPress={() => write({ piFolderLimit: option.value })}
        />
      ))}
    </GroupedSection>
  );
}
