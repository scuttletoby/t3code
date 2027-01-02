/**
 * Fork (issue 3377): the steps a thread's work waits on a person for (`needs_you_step`), as the phone
 * clients show them above the composer: what to do, which thread asks, and since when.
 */
import {
  type EnvironmentId,
  FORK_OWNER_ACT_METHOD,
  FORK_OWNER_READ_METHOD,
  type ForkOwnerReadAnswer,
  type ScopedThreadRef,
  type ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import { AsyncResult, Atom } from "effect/reactivity";
import { msg, type mSource } from "gt-i18n";

import type * as EnvironmentRegistry from "../connection/registry.ts";
import {
  createEnvironmentRpcCommand,
  createEnvironmentRpcQueryAtomFamily,
} from "../state/runtime.ts";

const READ_EVERY_MS = 30_000;

export interface StepCard {
  readonly id: string;
  /** The machine that keeps the step: Done goes there. */
  readonly environmentId: EnvironmentId;
  readonly step: string;
  readonly why: string | undefined;
  /** Opened as it is, so only an HTTPS link without credentials is one. */
  readonly link: string | undefined;
  readonly code: string | undefined;
  readonly thread: string | null;
  /** The other machine's name; null for the thread's own. */
  readonly machine: string | null;
  /** How long it has waited; null from a server that does not say. */
  readonly waitedMs: number | null;
}

const safeLink = (link: string | undefined) => {
  if (link === undefined || !URL.canParse(link)) return undefined;
  const url = new URL(link);
  return url.protocol === "https:" && !url.username && !url.password ? url.href : undefined;
};

export function stepCards(
  answer: ForkOwnerReadAnswer | null,
  thread: ScopedThreadRef,
  now: number,
): ReadonlyArray<StepCard> {
  if (answer?.view !== "mirror" || answer.mirror.threadId !== thread.threadId) return [];
  return answer.mirror.entries.flatMap((entry) =>
    entry.kind !== "step" || entry.status !== "open" || entry.promptId === null
      ? []
      : [
          {
            id: entry.promptId,
            environmentId: entry.machine?.environmentId ?? thread.environmentId,
            step: entry.label ?? "",
            why: entry.why,
            link: safeLink(entry.link),
            code: entry.code,
            thread: entry.task,
            machine: entry.machine?.label ?? null,
            waitedMs: entry.since === undefined ? null : Math.max(0, now - entry.since),
          },
        ],
  );
}

/** "Asked by Fix login on build box · waiting 5 min". */
export function stepCardFrom(
  { thread, machine, waitedMs }: Pick<StepCard, "thread" | "machine" | "waitedMs">,
  resolve: typeof mSource,
): string {
  const who =
    thread === null
      ? machine
      : machine === null
        ? resolve(msg`Asked by ${{ thread }}`)
        : resolve(msg`Asked by ${{ thread }} on ${{ machine }}`);
  return [who, waitedMs === null ? null : waited(waitedMs, resolve)]
    .filter((part) => part !== null)
    .join(" · ");
}

function waited(ms: number, resolve: typeof mSource) {
  const minutes = Math.max(1, Math.floor(ms / 60_000));
  if (minutes < 60) return resolve(msg`waiting ${{ count: minutes }} min`);
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return resolve(msg`waiting ${{ count: hours }} h`);
  const days = Math.floor(hours / 24);
  return days === 1 ? resolve(msg("waiting 1 day")) : resolve(msg`waiting ${{ count: days }} days`);
}

export const stepCardLabels = (resolve: typeof mSource) => ({
  done: resolve(msg("Mark done")),
  copy: resolve(msg("Copy")),
  openLink: resolve(msg("Open link")),
  failed: resolve(msg("Not saved. Try again.")),
});

/** A phone client's read of a thread's steps and its Done, over its own connections. */
export function createStepCardAtoms<R, ER>(
  runtime: Atom.AtomRuntime<EnvironmentRegistry.EnvironmentRegistry | R, ER>,
) {
  const read = createEnvironmentRpcQueryAtomFamily(runtime, {
    label: "environment-data:fork:step-cards",
    tag: FORK_OWNER_READ_METHOD,
    refreshIntervalMs: READ_EVERY_MS,
  });
  const readAtom = (thread: ScopedThreadRef) =>
    read({
      environmentId: thread.environmentId,
      input: { view: "mirror", threadId: thread.threadId },
    });
  // Read again every 30 s while shown, so how long a step waited moves along with it.
  const cards = Atom.family((environmentId: EnvironmentId) =>
    Atom.family((threadId: ThreadId) => {
      const thread = { environmentId, threadId };
      return Atom.make((get) =>
        stepCards(
          AsyncResult.getOrElse(get(readAtom(thread)), () => null),
          thread,
          DateTime.toEpochMillis(DateTime.nowUnsafe()),
        ),
      );
    }),
  );
  return {
    readAtom,
    cardsAtom: (thread: ScopedThreadRef) => cards(thread.environmentId)(thread.threadId),
    act: createEnvironmentRpcCommand(runtime, {
      label: "environment-data:fork:step-done",
      tag: FORK_OWNER_ACT_METHOD,
    }),
  };
}
