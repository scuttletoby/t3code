/**
 * Fork (calm sidebar): the phone's list of one server's `threadRoles` (Settings → General → Calm
 * view). Each role is a row: the thread that holds it (marked when it cannot hold it now) and a menu
 * of the threads that would hold it, plus Remove. The phone has no thread-menu Role entry, so roles
 * are made here. List rules: client-runtime threadRoles.ts, shared with the web Settings list.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  removeRolePatch,
  roleCandidates,
  roleEntryText,
  type RoleListThread,
  type RoleSlot,
  roleSlots,
  roleTitle,
  setRolePatch,
} from "@t3tools/client-runtime/state/thread-roles";
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { type ServerSettingsPatch, type ThreadRoles } from "@t3tools/contracts/settings";

const PICK_PREFIX = "fork-role-pick:";
const REMOVE = "fork-role-remove";
const NONE = "fork-role-none";

/** One menu entry, in the shape of `@react-native-menu/menu`'s actions. */
export interface RoleMenuAction {
  readonly id: string;
  readonly title: string;
  readonly attributes?: { readonly destructive?: true; readonly disabled?: true };
}

export interface RoleSettingsRow {
  readonly slot: RoleSlot;
  readonly label: string;
  /** The holder's title, or "None". */
  readonly value: string;
  /** Why the holder gives no role now; `null`: it does, or no thread holds it. */
  readonly problem: string | null;
  readonly actions: ReadonlyArray<RoleMenuAction>;
}

/** The rows of one server's roles; empty while its settings are not loaded or predate roles. */
export function roleSettingsRows(input: {
  readonly roles: ThreadRoles | null | undefined;
  readonly threads: ReadonlyArray<RoleListThread>;
  readonly projects: ReadonlyArray<{
    readonly id: string;
    readonly title: string;
    readonly archivedAt?: string | null;
    readonly isScratch?: boolean;
  }>;
}): ReadonlyArray<RoleSettingsRow> {
  const projectTitle = (projectId: string) =>
    input.projects.find((project) => project.id === projectId)?.title ?? null;
  return roleSlots(input.roles, input.threads, input.projects).map((slot) => {
    const text = slot.entry === null ? null : roleEntryText(slot.entry, projectTitle);
    const picks: RoleMenuAction[] = roleCandidates(slot, input.threads).map((thread) => ({
      id: `${PICK_PREFIX}${thread.id}`,
      title: thread.title,
    }));
    return {
      slot,
      label: roleTitle(slot.role, slot.projectId, projectTitle),
      value: text?.thread ?? "None",
      problem: text?.problem ?? null,
      actions: [
        ...(picks.length > 0 || slot.entry !== null
          ? picks
          : [{ id: NONE, title: "No thread can hold this role", attributes: { disabled: true } }]),
        ...(slot.entry === null
          ? []
          : [{ id: REMOVE, title: "Remove role", attributes: { destructive: true } }]),
      ] as ReadonlyArray<RoleMenuAction>,
    };
  });
}

/** The settings patch of one menu pick, or `null` for an entry that saves nothing. */
export function rolePickPatch(slot: RoleSlot, actionId: string): ServerSettingsPatch | null {
  if (actionId === REMOVE) return slot.entry === null ? null : removeRolePatch(slot);
  if (!actionId.startsWith(PICK_PREFIX)) return null;
  const threadId = actionId.slice(PICK_PREFIX.length);
  return threadId.length === 0 ? null : setRolePatch(slot, ThreadId.make(threadId));
}
