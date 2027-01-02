/** Fork (fork issue 3308): the Role entry (threadRolesMenu.ts) over an app's own atoms, for the phone apps. */
import type {
  EnvironmentId,
  ProjectId,
  ScopedProjectRef,
  ScopedThreadRef,
  ServerSettingsPatch,
  ThreadId,
} from "@t3tools/contracts";
import { Atom, type AtomRegistry } from "effect/reactivity";

import { parseScopedThreadKey, scopedThreadKey } from "../environment/scoped.ts";
import {
  type RoleMenuThread,
  type ThreadRoleMenuId,
  type ThreadRoleMenuState,
  threadRoleMenuState,
  threadRolePatch,
} from "./threadRolesMenu.ts";

type Settings = NonNullable<Parameters<typeof threadRoleMenuState>[0]["settings"]>;

export function createThreadRoleMenu(input: {
  readonly settingsValueAtom: (environmentId: EnvironmentId) => Atom.Atom<Settings | null>;
  readonly threadShellAtom: (
    ref: ScopedThreadRef,
  ) => Atom.Atom<(RoleMenuThread & { readonly title: string }) | null>;
  readonly projectAtom: (
    ref: ScopedProjectRef,
  ) => Atom.Atom<{ readonly title: string; readonly isScratch?: boolean } | null>;
  readonly canWriteSettings: (get: Atom.AtomContext, environmentId: EnvironmentId) => boolean;
}) {
  const stateFamily = Atom.family((key: string) => {
    const ref = parseScopedThreadKey(key);
    let previous: ThreadRoleMenuState | undefined;
    let previousText = "";
    return Atom.make((get): ThreadRoleMenuState | undefined => {
      if (ref === null) return undefined;
      const { environmentId } = ref;
      const next = threadRoleMenuState({
        thread: get(input.threadShellAtom(ref)),
        settings: get(input.settingsValueAtom(environmentId)),
        canWriteSettings: input.canWriteSettings(get, environmentId),
        threadOf: (threadId) =>
          get(input.threadShellAtom({ environmentId, threadId: threadId as ThreadId })),
        projectOf: (projectId) =>
          get(input.projectAtom({ environmentId, projectId: projectId as ProjectId })),
      });
      // The same value while it is equal: a list row reads this, and shells change on every token.
      const text = JSON.stringify(next) ?? "";
      if (text !== previousText) {
        previous = next;
        previousText = text;
      }
      return previous;
    }).pipe(Atom.withLabel(`fork-thread-role-menu:${key}`));
  });
  return {
    stateAtom: (ref: ScopedThreadRef) => stateFamily(scopedThreadKey(ref)),
    /** The patch of one pick from the roles as they are now; `null`: it means nothing any more. */
    patchNow: (
      registry: AtomRegistry.AtomRegistry,
      ref: ScopedThreadRef,
      pick: ThreadRoleMenuId,
    ): ServerSettingsPatch | null => {
      const thread = registry.get(input.threadShellAtom(ref));
      const roles = registry.get(input.settingsValueAtom(ref.environmentId))?.threadRoles;
      if (thread === null || roles == null) return null;
      return threadRolePatch(pick, thread, roles, (threadId) =>
        registry.get(
          input.threadShellAtom({
            environmentId: ref.environmentId,
            threadId: threadId as ThreadId,
          }),
        ),
      );
    },
  };
}
