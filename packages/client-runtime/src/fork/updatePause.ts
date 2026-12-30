/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
/**
 * Fork (issue 886 S14): a machine's update pause for the clients: the live value, the call that ends
 * it, and what a person reads. The machine pushes it, so nothing here asks on a timer.
 */
import { type OrchestrationV2Run } from "@t3tools/contracts/orchestrationV2";
import {
  type EndUpdatePauseAnswer,
  FORK_END_UPDATE_PAUSE_METHOD,
  FORK_UPDATE_PAUSE_METHOD,
  type UpdatePause,
} from "@t3tools/contracts/rpc";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Queue from "effect/Queue";
import * as Stream from "effect/Stream";
import type * as Atom from "effect/reactivity/Atom";

import type * as EnvironmentRegistry from "../connection/registry.ts";
import { subscribe } from "../rpc/client.ts";
import {
  createEnvironmentRpcCommand,
  createEnvironmentSubscriptionAtomFamily,
} from "../state/runtime.ts";

export function createUpdatePauseAtoms<R, E>(
  runtime: Atom.AtomRuntime<EnvironmentRegistry.EnvironmentRegistry | R, E>,
) {
  return {
    pause: createEnvironmentSubscriptionAtomFamily(runtime, {
      label: "environment-data:fork:update-pause",
      // A server without the call (older, or rolled back to one) ends the stream with a defect: then
      // nothing is known to be paused, and the next connection asks again.
      subscribe: (input: Record<string, never>) =>
        Stream.unwrap(
          Effect.gen(function* () {
            const unknown = yield* Queue.unbounded<null>();
            return Stream.merge(
              subscribe(FORK_UPDATE_PAUSE_METHOD, input, {
                onDefect: () => Effect.asVoid(Queue.offer(unknown, null)),
              }),
              Stream.fromQueue(unknown),
            );
          }),
        ),
    }),
    end: createEnvironmentRpcCommand(runtime, {
      label: "environment-data:fork:end-update-pause",
      tag: FORK_END_UPDATE_PAUSE_METHOD,
    }),
  };
}

interface UpdatePauseNotice {
  readonly title: string;
  readonly lines: ReadonlyArray<string>;
  /** Whether "Not now" can still be pressed. */
  readonly canEnd: boolean;
}

/** `restarting`: the machine is away right after it said it was about to restart. */
export function updatePauseNotice(input: {
  readonly pause: UpdatePause;
  readonly machine: string;
  readonly restarting: boolean;
  readonly messageWaits: boolean;
}): UpdatePauseNotice {
  const { pause, machine } = input;
  const message = input.messageWaits
    ? ["Your message is saved. It goes out by itself after the update."]
    : [];
  if (input.restarting || pause.phase === "stopping") {
    return {
      title: `${machine} is restarting for an update`,
      lines: [
        "It is too late to stop the update now. Agents go on by themselves in about a minute.",
        ...message,
      ],
      canEnd: false,
    };
  }
  if (pause.phase === "finishing") {
    return {
      title: `${machine} is finishing an update`,
      lines: [
        "It is checking that all is well. Agents go on by themselves right after.",
        ...message,
      ],
      canEnd: false,
    };
  }
  const [first, ...more] = pause.waitingFor;
  return {
    title: `${machine} is installing an update`,
    lines: [
      "Agents wait and go on by themselves after it, usually in about a minute.",
      ...(first === undefined
        ? []
        : [`Waiting for: ${first.title}${more.length === 0 ? "" : ` and ${more.length} more`}`]),
      ...message,
    ],
    canEnd: true,
  };
}

/** Whether a message sent since the pause began has not started yet. */
export const messageWaitsForUpdate = (
  runs: ReadonlyArray<Pick<OrchestrationV2Run, "status" | "requestedAt">>,
  pause: UpdatePause,
): boolean =>
  runs.some(
    (run) =>
      (run.status === "preparing" || run.status === "starting" || run.status === "queued") &&
      DateTime.isGreaterThanOrEqualTo(run.requestedAt, DateTime.makeUnsafe(pause.raisedAt)),
  );

/** What to tell the person who pressed "Not now"; null when the banner going says enough. */
export function endUpdatePauseResult(
  answer: EndUpdatePauseAnswer,
): { readonly type: "success" | "info" | "error"; readonly title: string } | null {
  switch (answer.state) {
    case "ended":
      return {
        type: "success",
        title: "Agents work on. Automatic updates wait an hour before they try again.",
      };
    case "none":
      return null;
    case "tooLate":
      return { type: "info", title: "Too late to stop the update: T3 is already restarting." };
    case "refused":
      return { type: "error", title: `The update could not be stopped: ${answer.reason}` };
  }
}
