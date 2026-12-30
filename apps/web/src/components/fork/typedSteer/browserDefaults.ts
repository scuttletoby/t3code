import { ClientSettingsSchema } from "@t3tools/contracts/settings";
import * as Schema from "effect/Schema";

export const FOLLOW_UP_RESET_KEY = "t3code:fork:follow-up-default-reset:v1";
export const CLIENT_DEFAULTS_3249_KEY = "t3code:fork:client-defaults-3249:v1";
const decode = Schema.decodeUnknownOption(ClientSettingsSchema);

/** Run before hydration so initial renders and the first save both see the previous choices. */
export function preserveBrowserDefaults(key: string) {
  try {
    const storage = window.localStorage;
    if (storage.getItem(CLIENT_DEFAULTS_3249_KEY) === "done") return;
    const raw = storage.getItem(key);
    // A previous launch wrote a follow-up marker even if no preferences were saved.
    if (raw !== null || storage.getItem(FOLLOW_UP_RESET_KEY) !== null) {
      const saved: unknown = raw === null ? {} : JSON.parse(raw);
      if (decode(saved)._tag === "None" || !saved || typeof saved !== "object") return;
      const pinned = {
        notificationMode: "off",
        inAppNotificationsEnabled: false,
        notificationsOnlyWhenNeeded: false,
        calmSidebarEnabled: false,
        desktopUpdatesOncePerDay: true,
        ...saved,
      };
      if (Object.keys(pinned).length !== Object.keys(saved).length) {
        storage.setItem(key, JSON.stringify(pinned));
      }
    }
    storage.setItem(CLIENT_DEFAULTS_3249_KEY, "done");
  } catch {
    // Let the browser settings reader report malformed or inaccessible storage and retry later.
  }
}
