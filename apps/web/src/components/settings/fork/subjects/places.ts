import type { SettingsPath } from "../../settingsSearch";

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
export type Source = "general" | "threads" | "fork" | "maintenance" | "labs";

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

const rows: Record<Source, Partial<Record<Subject, readonly string[]>>> = {
  general: {
    alerts: [
      "thread-notifications",
      "notifications-only-when-needed",
      "host-request-notifications",
      "in-app-notifications",
    ],
    chat: [
      "unpin-confirmation",
      "archive-confirmation",
      "delete-confirmation",
      "terminal-close-confirmation",
      "quit-confirmation",
    ],
    look: [
      "language",
      "time-format",
      "working-shelf",
      "project-order",
      "project-grouping",
      "navigation-entries",
    ],
    limits: ["usage-limits-show-used"],
  },
  threads: {
    accounts: [
      "default-model",
      "fallback-model",
      "text-generation-model",
      "prompt-suggestions",
      "text-generators",
    ],
    projects: ["add-project-starts-in", "ghq-clone-layout"],
    limits: ["auto-resume-limited-threads", "snooze-limited-threads"],
  },
  maintenance: {
    accounts: ["provider-update-checks"],
    help: ["diagnostics", "agent-feedback"],
  },
  fork: {
    limits: [
      "usage-pacing-gate",
      "usage-pacing",
      "usage-pacing-account-order",
      "usage-pacing-exempt-lenses",
      "usage-pacing-exempt-labels",
      "usage-pacing-account-thread-rules",
      "usage-pacing-lower-effort",
      "usage-limits-hidden-windows",
      "usage-limits-plan-labels",
    ],
    look: ["calm-sidebar"],
    git: ["owner-questions-page"],
    tools: [
      "host-tools",
      "host-tools-projects",
      "host-tools-computers",
      "mcp-profiles",
      "mcp-profile-default",
      "mcp-thread-picks",
      "mcp-subagent-profile",
    ],
    projects: [
      "playtest",
      "playtest-steps",
      "playtest-renew-minutes",
      "playtest-idle-minutes",
      "playtest-max-hours",
    ],
    machines: [
      "machine-drain",
      "placement",
      "placement-needs",
      "placement-labels",
      "placement-facts-command",
      "placement-never",
      "placement-weights",
    ],
    upkeep: [
      "automatic-updates",
      "desktop-updates-daily",
      "automatic-updates-quiet-command",
      "update-command",
    ],
    help: ["fork-status"],
  },
  labs: {
    schedule: ["workflows-beta", "workflow-skipped-runs"],
    machines: ["guest-links"],
    git: ["worktree-fast-checkout"],
    tools: ["mcp-gateway-beta", "simlock-hosts"],
  },
};

const fallback: Record<Source, Subject> = {
  general: "look",
  threads: "agents",
  fork: "agents",
  maintenance: "upkeep",
  labs: "help",
};

function owner(source: Source, id: string) {
  if (source === "fork" && id.startsWith("usage-pacing-account-")) return "limits";
  return (
    subjectIds.find((key) => rows[source][key]?.includes(id)) ??
    subjectIds.find((key) => blocks[source][key]?.includes(id)) ??
    fallback[source]
  );
}

export function subjectFor(path: string, hash: string): Subject | null {
  if (!Object.hasOwn(pages, path)) return null;
  const source = path.slice("/settings/".length);
  const id = hash.replace(/^#/, "");
  return id && Object.hasOwn(rows, source)
    ? owner(source as Source, id)
    : pages[path as keyof typeof pages];
}

export type Selection = { subject: Subject; source: Source };
export function showBlock({ subject, source }: Selection, id = "") {
  if (subject === "start")
    return source === "general" ? id === "display" : id === "project-defaults";
  const known = subjectIds.some((key) => blocks[source][key]?.includes(id));
  return known ? blocks[source][subject]?.includes(id) : subject === fallback[source];
}

export function showRow({ subject, source }: Selection, id = "") {
  if (subject === "start") return ["language", "default-model", "default-permissions"].includes(id);
  if (!id) return true;
  return owner(source, id) === subject;
}
