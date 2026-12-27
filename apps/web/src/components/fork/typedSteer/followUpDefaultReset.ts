/**
 * Fork (issue 2931): the default was Queue once, and a browser saves its whole settings object, so an
 * old one still holds it. Switch it to Steer once. The marker has its own key, which an older client
 * that rewrites the settings cannot drop; "started" repeats a reset that stopped half-way.
 */
import type { ClientSettings, ClientSettingsPatch } from "@t3tools/contracts/settings";

import { ensureLocalApi } from "~/localApi";

export const FOLLOW_UP_RESET_KEY = "t3code:fork:follow-up-default-reset:v1";

type Marker = "started" | "done";

function readMarker(): string | null | undefined {
  try {
    return window.localStorage.getItem(FOLLOW_UP_RESET_KEY);
  } catch {
    return undefined; // Unreadable storage: nothing is known, so nothing changes.
  }
}

function writeMarker(marker: Marker): boolean {
  try {
    window.localStorage.setItem(FOLLOW_UP_RESET_KEY, marker);
    return true;
  } catch {
    return false;
  }
}

/** Runs once the saved settings were read; `saved` is null on a new install. */
export async function resetOldDefault(
  saved: ClientSettings | null,
  persist: (patch: ClientSettingsPatch) => Promise<void>,
): Promise<void> {
  const marker = readMarker();
  if (marker === undefined || marker === "done") return;
  if (saved?.followUpBehavior !== "queue") {
    writeMarker("done");
    return;
  }
  // Without a marker that stays, every start would undo the person's pick, so leave it alone.
  if (!writeMarker("started")) return;
  await persist({ followUpBehavior: "steer" });
  // A failed save is only logged, so read it back: "done" is for a reset that reached storage.
  const stored = await ensureLocalApi()
    .persistence.getClientSettings()
    .catch(() => null);
  if (stored?.followUpBehavior === "steer") writeMarker("done");
}

/** Called before each settings change is saved. */
export function noteFollowUpPick(patch: ClientSettingsPatch): void {
  if (patch.followUpBehavior === "queue") writeMarker("done");
}
