/**
 * Fork (assistant texting look): whether a thread holds the assistant role now, by client-runtime's
 * role rule (the one the web's calm sidebar and texting look read). A pointer to a missing,
 * archived or child thread counts as no role. Built from atoms passed in, so a test can feed it.
 */
import { parseScopedThreadKey } from "@t3tools/client-runtime/environment";
import {
  type ResolvedThreadRoles,
  type ThreadRoleCandidate,
  threadRole,
} from "@t3tools/client-runtime/state/thread-roles";
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import * as Atom from "effect/reactivity/Atom";

/**
 * A boolean per scoped thread key, so the feed re-renders only when the answer changes, not on
 * every thread or role update. A key that does not parse, or a thread with no shell yet, is false.
 */
export function createIsAssistantThreadAtom(input: {
  readonly threadShellAtom: (ref: ScopedThreadRef) => Atom.Atom<ThreadRoleCandidate | null>;
  readonly rolesAtom: Atom.Atom<ReadonlyMap<EnvironmentId, ResolvedThreadRoles>>;
}): (threadKey: string) => Atom.Atom<boolean> {
  return Atom.family((threadKey: string) =>
    Atom.make((get) => {
      const ref = parseScopedThreadKey(threadKey);
      if (ref === null) return false;
      const thread = get(input.threadShellAtom(ref));
      if (thread === null) return false;
      return threadRole(thread, get(input.rolesAtom).get(ref.environmentId)) === "assistant";
    }),
  );
}
