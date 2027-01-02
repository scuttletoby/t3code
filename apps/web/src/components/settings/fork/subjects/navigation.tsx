/* oxlint-disable t3code/no-untranslated-copy -- English subjects only. Other languages retain the translated navigation. */
import { useOptionalSettingsScope } from "../../SettingsScopeContext";
import { useLocale } from "gt-react";
import { useLocation, useNavigate } from "@tanstack/react-router";
import {
  ArchiveIcon,
  BellIcon,
  BotIcon,
  CalendarClockIcon,
  FolderIcon,
  GaugeIcon,
  GitBranchIcon,
  HomeIcon,
  InfoIcon,
  KeyboardIcon,
  MessageSquareIcon,
  MicIcon,
  MonitorSmartphoneIcon,
  PaletteIcon,
  RefreshCwIcon,
  SlidersHorizontalIcon,
  WrenchIcon,
  XIcon,
} from "lucide-react";
import { useState } from "react";
import { cn } from "../../../../lib/utils";
import { SidebarMenu, SidebarMenuButton, SidebarMenuItem } from "../../../ui/sidebar";
import { handleSettingsSectionKeyDown } from "../../settingsSectionNavigation";
import type { SettingsPath, SettingsSearchItem } from "../../settingsSearch";
import {
  useHasMcpGatewayEnvironment,
  useHasSecretProvidersEnvironment,
} from "../../useAvailableSettingsSearchItems";
import { resultSubject, subjectFor, subjectIds, subjects, type Subject } from "./places";

const icons = {
  start: HomeIcon,
  look: PaletteIcon,
  alerts: BellIcon,
  chat: MessageSquareIcon,
  voice: MicIcon,
  keys: KeyboardIcon,
  archive: ArchiveIcon,
  accounts: BotIcon,
  agents: SlidersHorizontalIcon,
  limits: GaugeIcon,
  tools: WrenchIcon,
  schedule: CalendarClockIcon,
  projects: FolderIcon,
  git: GitBranchIcon,
  machines: MonitorSmartphoneIcon,
  upkeep: RefreshCwIcon,
  help: InfoIcon,
};

export function useSubject(pathname?: string) {
  const locale = useLocale();
  const scope = useOptionalSettingsScope();
  const path = useLocation({ select: (location) => location.pathname });
  const hash = useLocation({ select: (location) => location.hash });
  return scope && locale === "en"
    ? subjectFor(pathname ?? path, pathname && pathname !== path ? "" : hash)
    : null;
}

// A cleared hash would select another subject. Consume focus once, retaining the
// shareable old address for reload, history navigation and other computers.
export function useSubjectTarget(hash: string) {
  const subject = useSubject();
  const key = useLocation({ select: (location) => location.state.__TSR_key });
  const split = useLocation({
    select: (location) => subjectFor(location.pathname, "") !== subject,
  });
  const token = key + ":" + hash;
  const [handled, mark] = useState("");
  return {
    handled: subject && hash && handled === token,
    consume: () => {
      if (!subject || !split) return false;
      mark(token);
      return true;
    },
  };
}

export function BrowseSubjects({ open }: { open: () => void }) {
  return (
    <SidebarMenuItem data-browse-subjects>
      <button
        type="button"
        className="flex h-9 items-center gap-1 rounded-md px-2 text-sm font-medium hover:bg-accent md:hidden"
        onClick={open}
      >
        Subjects
      </button>
    </SidebarMenuItem>
  );
}

export function SubjectList({ active, close }: { active: Subject; close: () => void }) {
  const navigate = useNavigate();
  return (
    <div
      className="flex flex-col gap-3"
      onKeyDown={(event) => {
        handleSettingsSectionKeyDown(event);
        if (event.defaultPrevented) event.stopPropagation();
      }}
    >
      <button
        type="button"
        aria-label="Close subject list"
        className="absolute end-2 top-2 grid size-8 place-items-center rounded-md bg-sidebar hover:bg-accent md:hidden"
        onClick={close}
      >
        <XIcon className="size-4" />
      </button>
      {["", "You", "Agents", "Code", "Computers"].map((group) => (
        <div key={group} role="group" aria-label={group || "Settings"}>
          {group && (
            <h3 className="px-2 pt-1 pb-1 text-xs font-medium text-sidebar-muted-foreground">
              {group}
            </h3>
          )}
          <SidebarMenu>
            {subjectIds
              .filter((id) => subjects[id][0] === group)
              .map((id) => {
                const [, label, to, hash] = subjects[id];
                const Icon = icons[id];
                return (
                  <SidebarMenuItem key={id}>
                    <SidebarMenuButton
                      data-settings-section={to}
                      aria-current={active === id ? "page" : undefined}
                      isActive={active === id}
                      className="max-md:h-11"
                      onClick={() => {
                        close();
                        void navigate({
                          to,
                          hash,
                          hashScrollIntoView: false,
                          state: { settingsTargetHighlight: false },
                        });
                      }}
                    >
                      <Icon />
                      <span>{label}</span>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                );
              })}
          </SidebarMenu>
        </div>
      ))}
    </div>
  );
}

type Destination = readonly [string, SettingsPath, string?];
const related: Partial<Record<Subject, readonly Destination[]>> = {
  accounts: [
    ["Accounts", "/settings/providers"],
    ["Models & updates", "/settings/threads", "default-model"],
  ],
  tools: [
    ["Browser", "/settings/browser"],
    ["Tools", "/settings/tools"],
    ["Device access", "/settings/devices"],
    ["Snapshots", "/settings/snap-shot"],
    ["Tool profiles", "/settings/fork", "mcp-profiles"],
    ["Early features", "/settings/labs", "mcp-gateway-beta"],
  ],
  schedule: [
    ["Tasks", "/settings/scheduled-tasks"],
    ["Early features", "/settings/labs", "workflows-beta"],
  ],
  projects: [
    ["Projects", "/settings/projects"],
    ["Folders & playtests", "/settings/threads", "add-project-starts-in"],
  ],
  git: [
    ["Git & issues", "/settings/source-control"],
    ["Diffs", "/settings/diffs"],
    ["Worktrees", "/settings/worktrees"],
    ["Issue preferences", "/settings/fork", "owner-questions-page"],
    ["Early features", "/settings/labs", "worktree-fast-checkout"],
  ],
  machines: [
    ["Computers", "/settings/connections"],
    ["Sharing", "/settings/access"],
    ["Placement", "/settings/fork", "placement"],
    ["Secrets", "/settings/secrets"],
    ["Early features", "/settings/labs", "guest-links"],
  ],
  help: [
    ["About", "/settings/about"],
    ["Diagnostics", "/settings/diagnostics"],
    ["Early features", "/settings/labs"],
    ["Restore defaults", "/settings/general", "restore-defaults"],
  ],
};

export function SubjectLinks({ pathname }: { pathname: string }) {
  const subject = useSubject(pathname);
  const links = subject && related[subject];
  const navigate = useNavigate();
  const tools = useHasMcpGatewayEnvironment();
  const secrets = useHasSecretProvidersEnvironment();
  if (!links) return null;
  return (
    <nav
      aria-label="In this subject"
      className="flex shrink-0 flex-wrap gap-1 border-b bg-muted/20 px-4 py-2"
    >
      {links.map(([label, to, hash]) => {
        if ((!tools && to === "/settings/tools") || (!secrets && to === "/settings/secrets"))
          return null;
        const current =
          to === pathname ||
          (subject === "accounts" &&
            to === "/settings/threads" &&
            pathname === "/settings/maintenance") ||
          (subject === "projects" && to === "/settings/threads" && pathname === "/settings/fork") ||
          (subject === "help" &&
            to === "/settings/about" &&
            (pathname === "/settings/fork" || pathname === "/settings/maintenance"));
        return (
          <button
            key={to}
            type="button"
            aria-current={current ? "page" : undefined}
            className={cn(
              "rounded-md px-2.5 py-1.5 text-xs font-medium hover:bg-accent",
              current ? "bg-accent text-foreground" : "text-muted-foreground",
            )}
            onClick={() =>
              void navigate({
                to,
                hash: hash ?? "",
                hashScrollIntoView: false,
                state: { settingsTargetHighlight: false },
              })
            }
          >
            {label}
          </button>
        );
      })}
    </nav>
  );
}

export function retainSubjectHash(path: string, hash: string) {
  return subjectFor(path, hash) !== subjectFor(path, "") ? { hash } : {};
}

/** A search result's subject name and icon as the menu shows them; null where the menu lists pages. */
export function useResultSubject() {
  const english = useLocale() === "en";
  return (item: SettingsSearchItem) => {
    const subject = english ? resultSubject(item) : null;
    return subject && { name: subjects[subject][1], Icon: icons[subject] };
  };
}

/** What replaces the old page's icon and name on a row in the settings search. */
export function useResultRow() {
  const subjectOf = useResultSubject();
  return (item: SettingsSearchItem) => {
    const subject = subjectOf(item);
    return (
      subject && {
        icon: <subject.Icon className="size-4 shrink-0 text-(--sidebar-icon-color)" />,
        description: (
          <span className="truncate text-2xs text-sidebar-muted-foreground/75">{subject.name}</span>
        ),
      }
    );
  };
}

export function SubjectTitle({ subject }: { subject: Subject }) {
  return (
    <h1 className="min-w-0 truncate text-sm font-medium">
      {subject === "start" ? "Settings" : subjects[subject][1]}
    </h1>
  );
}
