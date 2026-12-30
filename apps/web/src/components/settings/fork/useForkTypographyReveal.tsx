import * as Schema from "effect/Schema";
import { type ReactNode, useEffect, useState } from "react";
import { TYPOGRAPHY_ADVANCED_STORAGE_KEY } from "../../../appearanceFonts";
import { writeLocalStorageValue } from "../../../hooks/useLocalStorage";
import { AdvancedSettings } from "../AdvancedSettings";
import { SettingsSection } from "../settingsLayout";
import { isAdvancedTypographyTarget } from "../settingsSearch";
import { useScopedSettings } from "../useScopedSettings";

interface SeparateFontSnapshot {
  readonly fontFamilyComposer: string;
  readonly fontSizePrompt: number;
  readonly fontFamilyTerminal: string;
  readonly fontSizeTerminal: number;
}

function sameSnapshot(a: SeparateFontSnapshot, b: SeparateFontSnapshot): boolean {
  return (
    a.fontFamilyComposer === b.fontFamilyComposer &&
    a.fontSizePrompt === b.fontSizePrompt &&
    a.fontFamilyTerminal === b.fontFamilyTerminal &&
    a.fontSizeTerminal === b.fontSizeTerminal
  );
}

/**
 * Keeps advanced typography rows mounted after a search jump (`#prompt-font`, `#terminal-font`)
 * without persisting `Separate fonts` to localStorage until the user actually edits one of them.
 */
export function useForkTypographyReveal(
  advanced: boolean,
  setAdvanced: (next: boolean) => void,
  searchTargetId: string | null,
) {
  const settings = useScopedSettings();
  const current: SeparateFontSnapshot = {
    fontFamilyComposer: settings.fontFamilyComposer,
    fontSizePrompt: settings.fontSizePrompt,
    fontFamilyTerminal: settings.fontFamilyTerminal,
    fontSizeTerminal: settings.fontSizeTerminal,
  };
  const targetsAdvancedRow = searchTargetId !== null && isAdvancedTypographyTarget(searchTargetId);
  const [revealedSnapshot, setRevealedSnapshot] = useState<SeparateFontSnapshot | null>(null);
  const [wasTargetingAdvanced, setWasTargetingAdvanced] = useState(false);

  if (wasTargetingAdvanced !== targetsAdvancedRow) {
    setWasTargetingAdvanced(targetsAdvancedRow);
    if (targetsAdvancedRow && !advanced) {
      setRevealedSnapshot(current);
    }
  }
  if (advanced && revealedSnapshot !== null) {
    setRevealedSnapshot(null);
  }

  const editedWhileRevealed =
    !advanced && revealedSnapshot !== null && !sameSnapshot(revealedSnapshot, current);

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- persists Separate fonts to localStorage only after the user edits a revealed prompt/terminal font
  useEffect(() => {
    if (!editedWhileRevealed) return;
    writeLocalStorageValue(TYPOGRAPHY_ADVANCED_STORAGE_KEY, true, false, Schema.Boolean);
  }, [editedWhileRevealed]);

  return {
    active: !advanced && revealedSnapshot !== null,
    onSeparateFontsChange: (next: boolean) => {
      setRevealedSnapshot(null);
      setAdvanced(next);
    },
    render: (
      title: string,
      fonts: ReactNode,
      wordWrap: ReactNode,
      separateFonts: ReactNode,
      fontSmoothing: ReactNode,
      advancedTargetIds: ReadonlyArray<string>,
    ) => (
      <SettingsSection id="typography" title={title}>
        {fonts}
        {wordWrap}
        <AdvancedSettings targetIds={advancedTargetIds}>
          {separateFonts}
          {fontSmoothing}
        </AdvancedSettings>
      </SettingsSection>
    ),
  };
}
