/** Fork: the look of a phone on which nobody picked one. */
import { DEFAULT_APPEARANCE } from "@t3tools/contracts/settings";

import type { Preferences } from "../../persistence/mobile-preferences";

/** A color theme saved without a mode is from before this default and followed the phone. */
export function withDefaultLook(stored: Preferences): Preferences {
  const picked = stored.themeMode ?? stored.themeId ?? stored.lightThemeId ?? stored.darkThemeId;
  return picked === undefined ? { ...stored, themeMode: DEFAULT_APPEARANCE } : stored;
}
