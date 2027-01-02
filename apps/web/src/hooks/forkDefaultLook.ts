/** Fork: the look of a browser in which nobody picked one. index.html's boot script mirrors it. */
import { DEFAULT_APPEARANCE } from "@t3tools/contracts/settings";

import {
  THEME_APPEARANCE_MODE_STORAGE_KEY,
  THEME_FOLLOW_SYSTEM_STORAGE_KEY,
  THEME_HALVES_STORAGE_KEY,
} from "../themePalette";

export { DEFAULT_APPEARANCE };

const LOOK_KEYS = [
  "t3code:theme",
  THEME_APPEARANCE_MODE_STORAGE_KEY,
  THEME_FOLLOW_SYSTEM_STORAGE_KEY,
  THEME_HALVES_STORAGE_KEY,
];

/**
 * Every pick, "system" too, leaves one of the keys, so none of them means never picked. Storage that
 * cannot be read holds no pick either.
 */
export function neverPickedLook(): boolean {
  try {
    return LOOK_KEYS.every((key) => window.localStorage.getItem(key) === null);
  } catch {
    return true;
  }
}

/**
 * Upstream's restore list names any mode but "system" as changed (`followSystem`). Here another mode is the default,
 * so that entry goes and a mode that is not the default is named `appearance`.
 */
export function nameAppearanceChange(
  labels: string[],
  followSystem: string,
  appearance: string,
  mode: string,
) {
  const index = labels.indexOf(followSystem);
  if (index !== -1) labels.splice(index, 1);
  if (mode !== DEFAULT_APPEARANCE) labels.unshift(appearance);
}
