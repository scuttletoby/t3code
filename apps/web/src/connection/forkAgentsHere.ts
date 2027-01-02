import type { ClientAgents } from "@t3tools/contracts";

/**
 * Fork: whether agents run in this desktop app's account, as it tells a computer with a protected
 * project. "Yes" until Free time can move them to an account of their own: nothing else proves it.
 */
export const agentsInThisAccount = (): ClientAgents => "yes";
