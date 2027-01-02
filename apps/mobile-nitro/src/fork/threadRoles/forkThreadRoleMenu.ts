/**
 * Fork (fork issue 3308): the Role entry of a thread row's menu. Its rules are the other clients'
 * (client-runtime threadRolesMenu.ts).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  isAtomCommandInterrupted,
  runAtomCommand,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import {
  createThreadRoleMenu,
  isThreadRoleMenuId,
  ROLES_CHANGED_TEXT,
  threadRoleMenuItems,
} from "@t3tools/client-runtime/state/thread-roles";
import {
  AuthSettingsWriteScope,
  type ContextMenuItem,
  type EnvironmentId,
  type ThreadId,
} from "@t3tools/contracts";

import { appAtomRegistry } from "../../state/registry.ts";
import { environmentSession, serverEnvironment, sessionHasScope } from "../../state/server.ts";
import { environmentProjects, environmentThreadShells } from "../../state/threads.ts";
import type { MenuEntry } from "../../ui/ContextMenu.tsx";
import { alert } from "../../ui/uikit.ts";

const roleMenu = createThreadRoleMenu({
  settingsValueAtom: serverEnvironment.settingsValueAtom,
  threadShellAtom: environmentThreadShells.threadShellAtom,
  projectAtom: environmentProjects.projectAtom,
  canWriteSettings: (get, environmentId) =>
    sessionHasScope(
      get(environmentSession.sessionStateAtom(environmentId)),
      AuthSettingsWriteScope,
    ),
});

interface RoleThread {
  readonly environmentId: EnvironmentId;
  readonly id: ThreadId;
}

const refOf = (thread: RoleThread) => ({
  environmentId: thread.environmentId,
  threadId: thread.id,
});

function menuEntry(item: ContextMenuItem): MenuEntry {
  return {
    id: item.id,
    title: item.label,
    ...(item.icon === undefined ? {} : { systemImage: "person.badge.plus" }),
    ...(item.detail === undefined ? {} : { subtitle: item.detail }),
    ...(item.checked === undefined ? {} : { on: item.checked }),
    ...(item.disabled === undefined ? {} : { disabled: item.disabled }),
    ...(item.destructive === undefined ? {} : { destructive: item.destructive }),
    ...(item.children === undefined ? {} : { children: item.children.map(menuEntry) }),
  };
}

/** Puts the Role entry after Rename in a row's menu, or at its end. */
export function addForkRoleEntry(menu: MenuEntry[], thread: RoleThread): void {
  const items = threadRoleMenuItems(appAtomRegistry.get(roleMenu.stateAtom(refOf(thread))));
  const rename = menu.findIndex((entry) => entry.id === "rename");
  menu.splice(rename === -1 ? menu.length : rename + 1, 0, ...items.map(menuEntry));
}

/** Saves a Role pick and answers true; any other menu id answers false (the caller's own). */
export function runIfForkRolePick(thread: RoleThread, id: string): boolean {
  if (!isThreadRoleMenuId(id)) return false;
  const ref = refOf(thread);
  const patch = roleMenu.patchNow(appAtomRegistry, ref, id);
  if (patch === null) {
    alert("Role not saved", ROLES_CHANGED_TEXT);
    return true;
  }
  void runAtomCommand(
    appAtomRegistry,
    serverEnvironment.updateSettings,
    { environmentId: ref.environmentId, input: { patch } },
    { reportFailure: false },
  ).then((result) => {
    if (result._tag !== "Failure" || isAtomCommandInterrupted(result)) return;
    const error = squashAtomCommandFailure(result);
    alert("Role not saved", error instanceof Error ? error.message : "The server refused it.");
  });
  return true;
}
