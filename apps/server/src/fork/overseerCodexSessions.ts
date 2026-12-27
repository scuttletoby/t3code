/**
 * Fork (issue 1510, S4): the root Codex threads T3 loaded, by Codex thread id, for the overseer
 * threads file (overseerProviders.ts). Its own module, with no service imports, so the Codex
 * profile wrapper can record a session without importing the provider registry.
 */
import type { ThreadId } from "@t3tools/contracts/baseSchemas";

import { MAX_T3_TOOL_SETS } from "./mcpT3ToolSets.ts";

/** Codex thread id to T3 thread id, for each root Codex thread T3 loaded (bounded). */
export const codexSessions = new Map<string, ThreadId>();

/**
 * Records a root Codex thread T3 loaded for `threadId` (codexMcpProfile.ts). A Codex sub-agent's
 * own thread is never recorded, so the guard leaves sub-agents alone.
 */
export const noteCodexSession = (codexThreadId: string, threadId: ThreadId) => {
  codexSessions.delete(codexThreadId);
  codexSessions.set(codexThreadId, threadId);
  for (const oldest of codexSessions.keys()) {
    if (codexSessions.size <= MAX_T3_TOOL_SETS) break;
    codexSessions.delete(oldest);
  }
};
