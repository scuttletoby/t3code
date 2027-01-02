import { pickSettingField, type SettingField } from "../scopedSettings";
/* oxlint-disable t3code/no-untranslated-copy -- English layout until the matching subject labels are translated. */
import {
  DEFAULT_CLIENT_SETTINGS,
  DEFAULT_SERVER_SETTINGS,
  type ClientSettings,
  type ServerSettings,
} from "@t3tools/contracts";
import { useLocale, useGT } from "gt-react";
import type { ReactNode } from "react";
import { useClientSettings, updateClientSettings } from "../../../hooks/useSettings";
import { useOptionalSettingsScope } from "../SettingsScopeContext";

// These switches and the notification picker don't supply a reset action of their own.
const deviceRows: Readonly<Record<string, keyof ClientSettings>> = {
  "thread-notifications": "notificationMode",
  "notifications-only-when-needed": "notificationsOnlyWhenNeeded",
  "in-app-notifications": "inAppNotificationsEnabled",
  "host-request-notifications": "hostRequestNotificationsEnabled",
  "owner-questions-page": "ownerQuestionsPage",
  "desktop-updates-daily": "desktopUpdatesOncePerDay",
  "environment-identification": "environmentIdentificationMode",
};
// Their own reset goes to upstream's default, which is not the fork's.
const replacedResets = new Set<string | undefined>(["environment-identification"]);

function useDeviceReset(id: string | undefined) {
  const key = id && Object.hasOwn(deviceRows, id) ? deviceRows[id] : undefined;
  const changed = useClientSettings(
    (settings) => key && settings[key] !== DEFAULT_CLIENT_SETTINGS[key],
  );
  if (!key || !changed) return null;
  const value = DEFAULT_CLIENT_SETTINGS[key];
  return { value, reset: () => void updateClientSettings({ [key]: value }) };
}

export function ScopeLabel({
  device,
  everywhere = false,
}: {
  device?: boolean;
  everywhere?: boolean;
}) {
  const context = useOptionalSettingsScope();
  const locale = useLocale();
  if (!context || locale !== "en") return null;
  const { scope, connectedEnvironments } = context;
  const label = everywhere
    ? "Everywhere"
    : device || (device === undefined && context.deviceOnly)
      ? "This device"
      : scope.kind === "all" && connectedEnvironments.length === 1
        ? connectedEnvironments[0]?.label
        : scope.label;
  return (
    <span className="self-center text-xs font-normal text-muted-foreground wrap-anywhere">
      {label}
    </span>
  );
}

function defaultText(value: unknown) {
  if (typeof value === "boolean") return value ? "On" : "Off";
  if (value === "off") return "Off";
  if (value === "approval-required") return "Supervised";
  if (
    typeof value === "number" ||
    (typeof value === "string" && value.length > 0 && value.length < 36)
  )
    return String(value);
  return null;
}

const defaultsById: Readonly<Record<string, keyof ClientSettings>> = {
  "archive-confirmation": "confirmThreadArchive",
  "assistant-look": "assistantChatView",
  "calm-sidebar": "calmSidebarEnabled",
  "chat-width": "chatWidth",
  "composer-context": "persistComposerContextStrip",
  "composer-rich-text": "composerRichTextEnabled",
  "default-diff-file-state": "diffFilesCollapsed",
  "delete-confirmation": "confirmThreadDelete",
  "diff-color-scheme": "diffColorScheme",
  "diff-layout": "diffLayout",
  "effort-display": "effortDisplay",
  "follow-up-behavior": "followUpBehavior",
  "font-smoothing": "fontSmoothing",
  "hide-whitespace-changes": "diffIgnoreWhitespace",
  "html-preview-width": "htmlPreviewWidth",
  language: "language",
  "math-rendering": "mathRenderingEnabled",
  "open-threads-at-last-user-message": "openThreadsAtLastUserMessage",
  "proactive-panels": "proactivePanelsEnabled",
  "project-grouping": "sidebarProjectGroupingMode",
  "project-order": "sidebarProjectSortOrder",
  "quit-confirmation": "confirmQuit",
  "screen-reader-announcements": "screenReaderAnnouncements",
  "screen-reader-window-title": "screenReaderWindowTitle",
  "send-shortcut": "sendShortcut",
  "setting-appearance-contrast": "appearanceContrast",
  "setting-glass-opacity": "glassOpacity",
  "shared-panel-width": "sharedPanelWidth",
  "side-thread-open-target": "sideThreadOpenTarget",
  "skills-in-slash-menu": "showSkillsInSlashMenu",
  "terminal-close-confirmation": "confirmTerminalClose",
  "time-format": "timestampFormat",
  "tool-call-visibility": "toolCallVisibility",
  "unpin-confirmation": "confirmThreadUnpin",
  "usage-limits-show-used": "usageLimitsShowUsed",
  "word-wrap": "wordWrap",
  "working-shelf": "sidebarWorkingShelfEnabled",
};

function resetDescription(
  id: string | undefined,
  keys: readonly (keyof ServerSettings)[],
  field: SettingField | undefined,
  override: boolean,
  value: unknown,
) {
  if (override) return "Own value";
  const key = id && Object.hasOwn(defaultsById, id) ? defaultsById[id] : undefined;
  const standard =
    keys.length === 1 && keys[0]
      ? pickSettingField(DEFAULT_SERVER_SETTINGS[keys[0]], field)
      : key
        ? DEFAULT_CLIENT_SETTINGS[key]
        : value;
  const label = defaultText(standard);
  return label === null ? "Changed" : `Changed · Default: ${label}`;
}

export function ResetLabel({ tooltip }: { tooltip: string | undefined }) {
  return (
    <span className="hidden" data-reset-label="">
      {tooltip ?? "Put back"}
    </span>
  );
}

export function useRowReset(
  id: string | undefined,
  keys: readonly (keyof ServerSettings)[],
  field: SettingField | undefined,
  override: boolean,
) {
  const gt = useGT();
  const device = useDeviceReset(id);
  const english = useLocale() === "en";
  return {
    ownAction: (action: ReactNode) => (replacedResets.has(id) ? null : action),
    button: device && { ariaLabel: gt`Reset to default`, onClick: device.reset },
    summary: english && (
      <span
        data-reset-summary=""
        className="inline-flex items-center gap-1.5 text-xs text-muted-foreground"
      >
        <span className="size-1.5 rounded-full bg-primary" aria-hidden />
        {resetDescription(id, keys, field, override, device?.value)}
      </span>
    ),
  };
}
