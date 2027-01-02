/**
 * Fork: the key of this server's private token listener (CodexManagedTokenBroker.ts), new at each
 * start. T3 hands it to its own token helper, which sends nothing to a listener without it.
 */
import { newPipeKey } from "@t3tools/shared/desktopAppControl";

export const tokenPipeKey = newPipeKey();
