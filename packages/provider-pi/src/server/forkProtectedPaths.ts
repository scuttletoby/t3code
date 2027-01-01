const LOADED_BY_AGENTS =
  "Agents load settings, hooks, skills or servers from here, and some of them start programs.";
const MCP_SERVERS = "Agents start the MCP servers named in this file.";
export const GIT_SETTINGS =
  "Git reads its settings from this file, they can name commands, and T3 runs Git by itself.";
export const GIT_HOOKS = "Git can run the hooks in this folder, and T3 runs Git by itself.";

/**
 * The one list of project files that T3, Pi or another agent T3 starts runs by itself. Writing one asks.
 * A key matches at any depth, with all below it. Build and instruction files are left out on purpose.
 */
export const RUN_LATER: Readonly<Record<string, string>> = {
  // T3 itself: checkpoints, status and commits run Git; worktrees run the setup scripts.
  ".git": "Git runs commands from here, and T3 runs Git by itself.",
  HEAD: "Git can take a folder with this file for a repository and run commands from its settings.",
  ".gitconfig": "A project's Git settings often include this file, and T3 runs Git by itself.",
  ".husky": GIT_HOOKS,
  ".githooks": GIT_HOOKS,
  "t3.json": "T3 runs the scripts in this file by itself.",
  // Pi: extensions, packages, skills and mcp.json.
  ".pi": "Pi runs this file at its next start, or takes commands from it.",
  // The other agents.
  ".agents": LOADED_BY_AGENTS,
  ".agent": LOADED_BY_AGENTS,
  ".claude": LOADED_BY_AGENTS,
  ".claude.json": LOADED_BY_AGENTS,
  ".claude-plugin": LOADED_BY_AGENTS,
  ".codex": LOADED_BY_AGENTS,
  ".cursor": LOADED_BY_AGENTS,
  ".gemini": LOADED_BY_AGENTS,
  ".kiro": LOADED_BY_AGENTS,
  ".kimi": LOADED_BY_AGENTS,
  ".grok": LOADED_BY_AGENTS,
  ".fx": LOADED_BY_AGENTS,
  ".opencode": LOADED_BY_AGENTS,
  "opencode.json": LOADED_BY_AGENTS,
  "opencode.jsonc": LOADED_BY_AGENTS,
  ".github/hooks": LOADED_BY_AGENTS,
  ".github/copilot": LOADED_BY_AGENTS,
  ".mcp.json": MCP_SERVERS,
  ".vscode/mcp.json": MCP_SERVERS,
};

/** Never case-sensitive, and without the spellings some file systems treat as the same name. */
export const foldPath = (path: string) =>
  path
    .normalize("NFKD")
    .replace(/\p{Cf}/gu, "")
    .toUpperCase()
    .toLowerCase();

const places = Object.entries(RUN_LATER).map(
  ([place, reason]) => ["/" + foldPath(place) + "/", reason] as const,
);

/** Why writing `path` asks, if something runs it later. `path` is relative to its project folder. */
export function runLaterReason(path: string, sep: string) {
  const parts = "/" + foldPath(path).split(sep).join("/") + "/";
  return places.find(([place]) => parts.includes(place))?.[1];
}
