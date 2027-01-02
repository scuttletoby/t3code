// oxlint-disable effecttsgo/node-builtin-import -- Plain path work on a settings file that may not fit the schema.
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import { expandHomePath } from "@t3tools/provider-core/server/pathExpansion";

/** The variables that move an agent's folder, and the folder of settings in it. */
const MOVES: Readonly<Record<string, ReadonlyArray<string>>> = {
  CLAUDE_CONFIG_DIR: [""],
  CODEX_HOME: [""],
  COPILOT_HOME: [""],
  CURSOR_CONFIG_DIR: [""],
  GEMINI_HOME: [""],
  GROK_HOME: [""],
  KIMI_CODE_HOME: [""],
  OPENCODE_CONFIG_DIR: [""],
  XDG_CONFIG_HOME: ["opencode"],
};
/** With a home folder of its own, an account has every agent's usual folder in there. */
const IN_HOME = [
  ".agents",
  ".claude",
  ".claude.json",
  ".codex",
  ".config/opencode",
  ".copilot",
  ".cursor",
  ".gemini",
  ".grok",
  ".kimi",
  ".kiro",
  ".opencode",
];

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  value !== null && typeof value === "object" && !Array.isArray(value);
const entries = (value: unknown) => (isRecord(value) ? Object.values(value) : []);

/**
 * The folders where the agent accounts in the settings file keep their settings, hooks and skills.
 * Read from the file's own words: a wrong value elsewhere must not leave an account out. Also of
 * accounts that are off, as one can be switched on later. A value that is saved as a secret is not
 * in the file.
 */
export function accountFolders(file: unknown, home = NodeOS.homedir()): ReadonlyArray<string> {
  if (!isRecord(file)) return [];
  const folders = new Set<string>();
  const add = (folder: unknown, inside: ReadonlyArray<string>) => {
    if (typeof folder !== "string" || !folder.trim()) return;
    const root = NodePath.resolve(expandHomePath(folder.trim(), home));
    for (const name of inside) folders.add(NodePath.join(root, name));
  };
  // Before the instances, each agent had one block of its own.
  const configs = entries(file.providers);
  for (const instance of entries(file.providerInstances)) {
    if (!isRecord(instance)) continue;
    configs.push(instance.config);
    for (const variable of Array.isArray(instance.environment) ? instance.environment : []) {
      if (!isRecord(variable) || typeof variable.name !== "string") continue;
      // Windows reads names without regard to case.
      const name = variable.name.toUpperCase();
      const inside = name === "HOME" || name === "USERPROFILE" ? IN_HOME : MOVES[name];
      if (inside !== undefined) add(variable.value, inside);
    }
  }
  for (const config of configs) {
    if (!isRecord(config)) continue;
    add(config.homePath, [""]);
    add(config.shadowHomePath, [""]);
  }
  return [...folders];
}
