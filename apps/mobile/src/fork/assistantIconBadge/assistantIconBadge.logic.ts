/**
 * Fork (assistant icon badge): the app-icon count is 1 while the assistant role's thread has the
 * assistant card's badge (calmHome.logic.ts), else 0. Pure rules over atoms and a backend passed
 * in; installForkAssistantIconBadge.ts wires the phone's own. Docs: docs/fork/README.md.
 */
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import { type ResolvedThreadRoles, threadRole } from "@t3tools/client-runtime/state/thread-roles";
import type { EnvironmentId, ScopedThreadRef } from "@t3tools/contracts";
import { Atom } from "effect/reactivity";

import { assistantCardBadge } from "../calmSidebar/calmHome.logic";

/** The count the icon should show, or null: no thread holds the assistant role, so leave it. */
export type AssistantIconCount = 0 | 1 | null;

/**
 * Over every connected server's assistant: null while none points at a thread that can hold the
 * role (missing, archived or a child thread counts as none), else 1 when any has the card's badge.
 */
export function createAssistantIconCountAtom(input: {
  readonly threadShellAtom: (ref: ScopedThreadRef) => Atom.Atom<EnvironmentThreadShell | null>;
  readonly rolesAtom: Atom.Atom<ReadonlyMap<EnvironmentId, ResolvedThreadRoles>>;
}): Atom.Atom<AssistantIconCount> {
  return Atom.make((get): AssistantIconCount => {
    let count: AssistantIconCount = null;
    for (const [environmentId, roles] of get(input.rolesAtom)) {
      if (roles.assistant === null) continue;
      const thread = get(input.threadShellAtom({ environmentId, threadId: roles.assistant }));
      if (thread === null || threadRole(thread, roles) !== "assistant") continue;
      if (assistantCardBadge(thread) !== null) return 1;
      count = 0;
    }
    return count;
  });
}

/**
 * Notifications may show a badge: on iOS the person allowed badges for the app, on Android
 * notifications are allowed (the launcher draws the count, if it draws one). Anything else: no.
 */
export function permissionsAllowBadge(
  platform: string,
  permissions: {
    readonly granted: boolean;
    readonly ios?: { readonly allowsBadge?: boolean | null } | undefined;
  },
): boolean {
  if (platform === "ios") return permissions.ios?.allowsBadge === true;
  if (platform === "android") return permissions.granted;
  return false;
}

/** The marker's key in the fork's own key-value store: the icon shows a count this code set. */
export const ASSISTANT_ICON_BADGE_SET_KEY = "t3code-fork.assistant-icon-badge-set";

export interface AssistantIconBadgeBackend {
  readonly mayShowBadge: () => Promise<boolean>;
  readonly setCount: (count: number) => Promise<unknown>;
  /** Whether a count this code set still shows (kept across reloads and app restarts). */
  readonly readSet: () => boolean;
  readonly writeSet: (set: boolean) => void;
  readonly warn: (message: string, cause: unknown) => void;
}

export interface AssistantIconBadge {
  /** The count wanted now, or null to leave the icon alone (a count it set is still cleared). */
  readonly update: (wanted: AssistantIconCount) => void;
  /** Applies the last wanted count again: the person may have changed notification settings. */
  readonly refresh: () => void;
  readonly dispose: () => void;
  /** Resolves once no write is in flight (for tests). */
  readonly idle: () => Promise<void>;
}

/**
 * Writes the icon only when its answer changes: 1 once while wanted and allowed; 0 only to clear a
 * count it set itself (wanted 0, no role, switch off, or badges no longer allowed). It never writes
 * 0 over an icon it did not set. Writes run one at a time against the latest wanted count.
 */
export function createAssistantIconBadge(backend: AssistantIconBadgeBackend): AssistantIconBadge {
  // Undefined until the first update, so the first one always runs (it clears a marker left set).
  let wanted: AssistantIconCount | undefined;
  let set = readSet();
  let disposed = false;
  let dirty = false;
  let running: Promise<void> | null = null;

  function readSet(): boolean {
    try {
      return backend.readSet();
    } catch (cause) {
      backend.warn(
        "[fork assistant-icon-badge] could not read the marker; reading it as unset",
        cause,
      );
      return false;
    }
  }

  function writeSet(value: boolean) {
    set = value;
    try {
      backend.writeSet(value);
    } catch (cause) {
      backend.warn("[fork assistant-icon-badge] could not save the marker", cause);
    }
  }

  async function step(): Promise<void> {
    const target = wanted;
    if (target === undefined) return;
    if (target === 1) {
      const allowed = await backend.mayShowBadge().catch((cause: unknown) => {
        backend.warn("[fork assistant-icon-badge] could not read notification permissions", cause);
        return false;
      });
      if (disposed || wanted !== target) return;
      if (allowed && !set) {
        await backend.setCount(1);
        writeSet(true);
      } else if (!allowed && set) {
        await backend.setCount(0);
        writeSet(false);
      }
      return;
    }
    if (!set) return;
    await backend.setCount(0);
    writeSet(false);
  }

  async function drain(): Promise<void> {
    for (;;) {
      if (!dirty || disposed) break;
      dirty = false;
      try {
        await step();
      } catch (cause) {
        backend.warn("[fork assistant-icon-badge] could not set the icon count", cause);
      }
    }
    running = null;
  }

  function schedule() {
    if (disposed) return;
    dirty = true;
    running ??= drain();
  }

  return {
    update: (next) => {
      if (next === wanted) return;
      wanted = next;
      schedule();
    },
    refresh: schedule,
    dispose: () => {
      disposed = true;
    },
    idle: async () => {
      for (let current = running; current !== null; current = running) await current;
    },
  };
}
