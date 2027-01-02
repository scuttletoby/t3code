/**
 * Fork (calm sidebar): the Role entry's reads and saves over the app's settings and threads. It
 * installs itself into threadRoleMenu.ts when loaded (useForkCalmSidebar imports it, so the app
 * loads it with the sidebar), which keeps the thread menu hook's import free of the app graph.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { thrownErrorMessage } from "@t3tools/client-runtime/errors";
import {
  isAtomCommandInterrupted,
  runAtomCommand,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import {
  ROLES_CHANGED_TEXT,
  type ThreadRoleMenuId,
  type ThreadRoleMenuState,
  threadRoleMenuState,
  threadRolePatch,
} from "@t3tools/client-runtime/state/thread-roles";
import {
  AuthSettingsWriteScope,
  type ProjectId,
  type ScopedThreadRef,
  type ThreadId,
} from "@t3tools/contracts";

import { mSource } from "gt-react";
import { appAtomRegistry } from "../../../rpc/atomRegistry";
import { readProject, readThreadShell } from "../../../state/entities";
import { serverEnvironment } from "../../../state/server";
import { readEnvironmentScope } from "../../../state/session";
import { stackedThreadToast, toastManager } from "../../ui/toast";
import { installThreadRoleMenuRuntime } from "./threadRoleMenu";

const readSettings = (threadRef: ScopedThreadRef) =>
  appAtomRegistry.get(serverEnvironment.settingsValueAtom(threadRef.environmentId));

const threadOf = (threadRef: ScopedThreadRef) => (threadId: string) =>
  readThreadShell({ environmentId: threadRef.environmentId, threadId: threadId as ThreadId });

/** The "Role" entry's state for the thread menu, or none. */
function readThreadRoleMenuState(threadRef: ScopedThreadRef): ThreadRoleMenuState | undefined {
  return threadRoleMenuState({
    thread: readThreadShell(threadRef),
    settings: readSettings(threadRef),
    canWriteSettings: readEnvironmentScope(threadRef.environmentId, AuthSettingsWriteScope),
    threadOf: threadOf(threadRef),
    projectOf: (projectId) =>
      readProject({ environmentId: threadRef.environmentId, projectId: projectId as ProjectId }),
  });
}

const roleNotSaved = (description: string) =>
  toastManager.add(stackedThreadToast({ type: "error", title: "Role not saved", description }));

/** Runs a "Role" pick (the caller has checked the id). */
function runThreadRoleMenuAction(threadRef: ScopedThreadRef, id: ThreadRoleMenuId): void {
  const thread = readThreadShell(threadRef);
  const roles = readSettings(threadRef)?.threadRoles;
  if (thread === null || roles == null) return;
  const patch = threadRolePatch(id, thread, roles, threadOf(threadRef));
  if (patch === null) {
    roleNotSaved(ROLES_CHANGED_TEXT);
    return;
  }
  void runAtomCommand(
    appAtomRegistry,
    serverEnvironment.updateSettings,
    { environmentId: threadRef.environmentId, input: { patch } },
    { reportFailure: false },
  ).then((result) => {
    if (result._tag !== "Failure" || isAtomCommandInterrupted(result)) return;
    roleNotSaved(
      thrownErrorMessage(squashAtomCommandFailure(result), mSource) ?? "The server refused it.",
    );
  });
}

installThreadRoleMenuRuntime({ read: readThreadRoleMenuState, run: runThreadRoleMenuAction });
