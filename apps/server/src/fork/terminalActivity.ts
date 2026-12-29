import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as SubscriptionRef from "effect/SubscriptionRef";

import type * as TerminalManager from "../terminal/Manager.ts";

export interface RunningCommand {
  readonly threadId: string;
  readonly since: DateTime.Utc;
}

/** Track each command from the first busy sample until its terminal stops or disappears. */
export const trackTerminalCommands = Effect.fn("cloud.auto_update.trackTerminalCommands")(
  function* (terminals: Pick<TerminalManager.TerminalManager["Service"], "subscribeMetadata">) {
    const running = yield* SubscriptionRef.make(new Map<string, RunningCommand>());
    const terminalKey = (terminal: { readonly threadId: string; readonly terminalId: string }) =>
      `${terminal.threadId}\u0000${terminal.terminalId}`;
    const unsubscribe = yield* terminals.subscribeMetadata((event) =>
      DateTime.now.pipe(
        Effect.flatMap((now) =>
          SubscriptionRef.update(running, (current) => {
            const next =
              event.type === "snapshot" ? new Map<string, RunningCommand>() : new Map(current);
            if (event.type === "remove") next.delete(terminalKey(event));
            else {
              for (const terminal of event.type === "snapshot"
                ? event.terminals
                : [event.terminal]) {
                const key = terminalKey(terminal);
                if (!terminal.hasRunningSubprocess) next.delete(key);
                else next.set(key, current.get(key) ?? { threadId: terminal.threadId, since: now });
              }
            }
            return next;
          }),
        ),
      ),
    );
    yield* Effect.addFinalizer(() => Effect.sync(unsubscribe));
    return running;
  },
);
