/**
 * Fork (calm sidebar): the phone's list of one server's `threadRoles` (Settings → General → Calm
 * view), a row per pointer, marked when its thread cannot hold the role now, with Remove. Roles are
 * given in a thread's menu (Role; forkThreadRoleMenu.ts). List rules: client-runtime threadRoles.ts,
 * shared with the web Settings list.
 */
import {
  removeRolePatch,
  roleEntryText,
  type RoleListThread,
  roleListEntries,
} from "@t3tools/client-runtime/state/thread-roles";
import type { ServerSettingsPatch, ThreadRoles } from "@t3tools/contracts";

export interface RoleSettingsRow {
  readonly key: string;
  readonly label: string;
  /** The holder's title. */
  readonly value: string;
  /** Why the holder gives no role now; `null`: it does. */
  readonly problem: string | null;
  /** The patch that removes it; `null` for the assistant T3 keeps (the server refuses it). */
  readonly remove: ServerSettingsPatch | null;
}

/** The rows of one server's roles; empty while its settings are not loaded or predate roles. */
export function roleSettingsRows(input: {
  readonly roles: ThreadRoles | null | undefined;
  readonly assistantKept: boolean;
  readonly threads: ReadonlyArray<RoleListThread>;
  readonly projects: ReadonlyArray<{ readonly id: string; readonly title: string }>;
}): ReadonlyArray<RoleSettingsRow> {
  const projectTitle = (projectId: string) =>
    input.projects.find((project) => project.id === projectId)?.title ?? null;
  return roleListEntries(input.roles, input.threads).map((entry) => {
    const text = roleEntryText(entry, projectTitle);
    return {
      key: entry.key,
      label: text.role,
      value: text.thread,
      problem: text.problem,
      remove: input.assistantKept && entry.role === "assistant" ? null : removeRolePatch(entry),
    };
  });
}
