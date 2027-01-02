import assignedRows from "./rows.json";
import type { SettingsPath, SettingsSearchItem } from "../../settingsSearch";

// URLs are also understood by older clients. A hash identifies the entry row when
// the same legacy page supplies more than one subject.
export const subjects = {
  start: ["", "Start", "/settings/general", ""],
  look: ["You", "Look & language", "/settings/appearance", ""],
  alerts: ["You", "Notifications", "/settings/general", "thread-notifications"],
  chat: ["You", "Chat & typing", "/settings/chat", ""],
  voice: ["You", "Voice", "/settings/voice", ""],
  keys: ["You", "Keyboard shortcuts", "/settings/keybindings", ""],
  archive: ["You", "Archived threads", "/settings/archived", ""],
  accounts: ["Agents", "AI accounts & models", "/settings/providers", ""],
  agents: ["Agents", "How agents work", "/settings/threads", ""],
  limits: ["Agents", "Usage & limits", "/settings/fork", "usage-pacing-gate"],
  tools: ["Agents", "Tools & browser", "/settings/browser", ""],
  schedule: ["Agents", "Scheduled tasks", "/settings/scheduled-tasks", ""],
  projects: ["Code", "Projects", "/settings/projects", ""],
  git: ["Code", "Git & pull requests", "/settings/source-control", ""],
  machines: ["Computers", "Computers & phones", "/settings/connections", ""],
  upkeep: ["Computers", "Updates & storage", "/settings/maintenance", ""],
  help: ["Computers", "About & help", "/settings/about", ""],
} as const satisfies Record<string, readonly [string, string, SettingsPath, string]>;

export type Subject = keyof typeof subjects;
export const subjectIds = Object.keys(subjects) as Subject[];
export type Source = "general" | "threads" | "fork" | "maintenance" | "labs" | "about";

const pages: Record<SettingsPath | "/settings/open-source-licenses", Subject> = {
  "/settings/general": "start",
  "/settings/appearance": "look",
  "/settings/chat": "chat",
  "/settings/voice": "voice",
  "/settings/keybindings": "keys",
  "/settings/archived": "archive",
  "/settings/providers": "accounts",
  "/settings/threads": "agents",
  "/settings/browser": "tools",
  "/settings/tools": "tools",
  "/settings/snap-shot": "tools",
  "/settings/devices": "tools",
  "/settings/scheduled-tasks": "schedule",
  "/settings/projects": "projects",
  "/settings/source-control": "git",
  "/settings/worktrees": "git",
  "/settings/diffs": "git",
  "/settings/connections": "machines",
  "/settings/access": "machines",
  "/settings/secrets": "machines",
  "/settings/maintenance": "upkeep",
  "/settings/about": "help",
  "/settings/fork": "help",
  "/settings/labs": "help",
  "/settings/diagnostics": "help",
  "/settings/open-source-licenses": "help",
};

// Keep dynamic and unnamed rows with their enclosing block. Only split blocks
// whose children have independent anchors. Unknown rows stay on the owning page.
const blocks: Record<Source, Partial<Record<Subject, readonly string[]>>> = {
  about: { help: ["about", "legal"], upkeep: ["about"] },
  general: {
    alerts: ["notifications"],
    look: ["display", "sidebar"],
    chat: ["confirmations"],
    limits: ["display"],
  },
  threads: {
    agents: ["project-defaults", "snooze", "auto-settle", "text-generation"],
    accounts: ["project-defaults", "text-generation"],
    projects: ["new-projects"],
    limits: ["usage-limits"],
  },
  maintenance: {
    upkeep: ["updates", "background", "storage-cleanup", "storage-artifacts"],
    help: ["diagnostics-section"],
    accounts: ["updates"],
  },
  fork: {
    agents: [
      "fork-project-section",
      "fork-agents-section",
      "fork-workflow-section",
      "fork-interface-section",
      "agent-slots-advanced-section",
      "wait-for-advanced-section",
      "wait-checks-section",
      "armed-sweep-section",
      "model-policy-section",
      "handoff-advanced-section",
      "stop-finished-children-section",
      "thread-roles-section",
    ],
    limits: [
      "fork-agents-section",
      "fork-project-section",
      "usage-pacing-advanced-section",
      "fork-usage-limits-section",
    ],
    machines: ["fork-agents-section", "placement-section"],
    tools: ["mcp-profiles-section", "host-tools-section"],
    upkeep: ["fork-workflow-section", "updates-advanced-section"],
    projects: ["playtest-section"],
    look: ["fork-interface-section"],
    git: ["fork-interface-section"],
    help: ["fork-status-section"],
  },
  labs: { help: ["beta"], machines: ["beta"], schedule: ["beta"], tools: ["beta"], git: ["beta"] },
};

const rows: Record<Source, Partial<Record<Subject, readonly string[]>>> = assignedRows;

const fallback: Record<Source, Subject> = {
  about: "help",
  general: "look",
  threads: "agents",
  fork: "agents",
  maintenance: "upkeep",
  labs: "help",
};

function assigned(source: Source, id: string) {
  if (source === "fork" && /^(agentSlots-|waitFor-|agent-slots-account-)/.test(id)) return "agents";
  if (source === "fork" && id.startsWith("usage-pacing-account-")) return "limits";
  return (
    subjectIds.find((key) => rows[source][key]?.includes(id)) ??
    subjectIds.find((key) => blocks[source][key]?.includes(id))
  );
}

export function subjectFor(path: string, hash: string): Subject | null {
  path = path.replace(/\/+$/, "");
  if (!Object.hasOwn(pages, path)) return null;
  const source = path.slice("/settings/".length);
  const id = hash.replace(/^#/, "");
  return id && Object.hasOwn(rows, source)
    ? (assigned(source as Source, id) ?? fallback[source as Source])
    : pages[path as keyof typeof pages];
}

/** The subject a search result opens: the same lookup the menu makes for the address it goes to. */
export function resultSubject(item: Pick<SettingsSearchItem, "id" | "targetId" | "to">) {
  return subjectFor(item.to, item.targetId ?? item.id);
}

export type Selection = { subject: Subject; source: Source; block?: string | undefined };

function primaryBlockSubject(source: Source, block: string) {
  const preferred = fallback[source];
  return blocks[source][preferred]?.includes(block)
    ? preferred
    : (subjectIds.find((key) => blocks[source][key]?.includes(block)) ?? preferred);
}

export function showBlock({ subject, source }: Selection, id = "") {
  if (subject === "start")
    return source === "general" ? id === "display" : id === "project-defaults";
  const known = subjectIds.some((key) => blocks[source][key]?.includes(id));
  return known ? blocks[source][subject]?.includes(id) : subject === fallback[source];
}

export function showRow({ subject, source, block = "" }: Selection, id = "") {
  if (subject === "start") return ["language", "default-model", "default-permissions"].includes(id);
  // Unnamed controls follow their block exactly once. New anchors stay visible
  // even when added inside a section that moved away from its old page.
  const owner = assigned(source, id);
  if (!owner && primaryBlockSubject(source, block) === subject) return id ? "new" : true;
  return owner === subject;
}

export function unknownAnchor(path: string, hash: string) {
  const source = path.split("/")[2] as Source;
  return hash && Object.hasOwn(rows, source) && !assigned(source, hash);
}
