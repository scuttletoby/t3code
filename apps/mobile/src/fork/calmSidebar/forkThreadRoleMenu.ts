/**
 * Fork (fork issue 3308): the Role entry of a thread's own menus on the phone, the list row's long
 * press and the thread title's. Its rules are the web's (client-runtime threadRolesMenu.ts).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import type { MenuAction } from "@react-native-menu/menu";
import {
  isAtomCommandInterrupted,
  runAtomCommand,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import {
  createThreadRoleMenu,
  isThreadRoleMenuId,
  ROLES_CHANGED_TEXT,
  type ThreadRoleMenuState,
  threadRoleMenuItems,
} from "@t3tools/client-runtime/state/thread-roles";
import {
  AuthSettingsWriteScope,
  type ContextMenuItem,
  type EnvironmentId,
  type ScopedThreadRef,
  type ThreadId,
} from "@t3tools/contracts";
import { Atom } from "effect/reactivity";
import { useMemo } from "react";

import type { AppBarMenuItem } from "../../components/ui/AppBar.types";
import * as Dialog from "../../components/ui/Dialog";
import { appBarMenuItemsFromActions } from "../../components/ui/menuActionItems";
import { appAtomRegistry } from "../../state/atom-registry";
import { environmentProjects } from "../../state/projects";
import { serverEnvironment } from "../../state/server";
import { environmentSession, sessionHasScope } from "../../state/session";
import { environmentThreadShells } from "../../state/threads";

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

const refOf = (thread: RoleThread): ScopedThreadRef => ({
  environmentId: thread.environmentId,
  threadId: thread.id,
});

const NO_STATE = Atom.make<ThreadRoleMenuState | undefined>(undefined);

function menuAction(item: ContextMenuItem): MenuAction {
  return {
    id: item.id,
    title: item.label,
    ...(item.icon === undefined ? {} : { image: "person.badge.plus" }),
    ...(item.detail === undefined ? {} : { subtitle: item.detail }),
    ...(item.checked === undefined ? {} : { state: item.checked ? "on" : "off" }),
    ...(item.disabled || item.destructive
      ? { attributes: { disabled: item.disabled, destructive: item.destructive } }
      : {}),
    ...(item.children === undefined ? {} : { subactions: item.children.map(menuAction) }),
  };
}

/** The Role entry for a menu of `thread`; none while there is no thread. */
export function useForkRoleMenuActions(thread: RoleThread | undefined): MenuAction[] {
  const state = useAtomValue(thread === undefined ? NO_STATE : roleMenu.stateAtom(refOf(thread)));
  return useMemo(() => threadRoleMenuItems(state).map(menuAction), [state]);
}

/** The same entry for the thread title's menu. */
export function useForkRoleTitleItems(thread: RoleThread | undefined): AppBarMenuItem[] {
  const actions = useForkRoleMenuActions(thread);
  return thread === undefined
    ? []
    : appBarMenuItemsFromActions(actions, (id) => void runIfForkRolePick(thread, id));
}

/** Saves a Role pick and answers true; any other menu id answers false (the caller's own). */
export function runIfForkRolePick(thread: RoleThread, id: string): boolean {
  if (!isThreadRoleMenuId(id)) return false;
  const ref = refOf(thread);
  const patch = roleMenu.patchNow(appAtomRegistry, ref, id);
  if (patch === null) {
    Dialog.alert("Role not saved", ROLES_CHANGED_TEXT);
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
    Dialog.alert(
      "Role not saved",
      error instanceof Error ? error.message : "The server refused it.",
    );
  });
  return true;
}
