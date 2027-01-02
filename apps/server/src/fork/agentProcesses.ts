import type { AgentProcess, AgentScopeShape } from "@t3tools/shared/AgentScope";
import * as Clock from "effect/Clock";

// Providers already register their roots for macOS pressure attribution. Keep the same
// per-launch lifetime on Linux and Windows, including providers without a dedicated scope.
export function agentProcesses(): NonNullable<AgentScopeShape["processes"]> {
  const roots = new Map<number, AgentProcess>();
  return {
    roots,
    register(pid, agent, threadId) {
      const entry = {
        agent,
        threadId,
        registeredAt: Clock.Clock.defaultValue().currentTimeMillisUnsafe(),
      };
      roots.set(pid, entry);
      return () => {
        if (roots.get(pid) === entry) roots.delete(pid);
      };
    },
  };
}
