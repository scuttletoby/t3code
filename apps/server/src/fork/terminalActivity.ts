import * as Effect from "effect/Effect";
import * as SubscriptionRef from "effect/SubscriptionRef";

import type * as TerminalManager from "../terminal/Manager.ts";

/** The activity probe only needs a count. Update decisions and command lifetimes
 * use the terminal manager directly, before metadata can be coalesced. */
export const trackTerminalCommands = Effect.fn("cloud.auto_update.trackTerminalCommands")(
  function* (terminals: Pick<TerminalManager.TerminalManager["Service"], "subscribeMetadata">) {
    const running = yield* SubscriptionRef.make(new Set<string>());
    const terminalKey = (terminal: { readonly threadId: string; readonly terminalId: string }) =>
      `${terminal.threadId}\u0000${terminal.terminalId}`;
    const unsubscribe = yield* terminals.subscribeMetadata((event) =>
      SubscriptionRef.update(running, (current) => {
        const next = event.type === "snapshot" ? new Set<string>() : new Set(current);
        if (event.type === "remove") next.delete(terminalKey(event));
        else {
          for (const terminal of event.type === "snapshot" ? event.terminals : [event.terminal]) {
            const key = terminalKey(terminal);
            if (!terminal.hasRunningSubprocess) next.delete(key);
            else next.add(key);
          }
        }
        return next;
      }),
    );
    yield* Effect.addFinalizer(() => Effect.sync(unsubscribe));
    return running;
  },
);
