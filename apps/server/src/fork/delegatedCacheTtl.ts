/**
 * Fork: a task delegated from a linked machine is a root thread with `delegatedFrom`, so
 * upstream gave it the main-conversation cache TTL. One seam line after the query's options sets
 * CLAUDE_CODE_PROMPT_CACHE_TTL from subagentPromptCacheTtl, as for a local child; explicit env wins.
 */
import {
  isDelegatedAppThread,
  type OrchestrationV2AppThread,
} from "@t3tools/contracts/orchestrationV2";
import * as Effect from "effect/Effect";

const PROMPT_CACHE_TTL_ENV = "CLAUDE_CODE_PROMPT_CACHE_TTL";

interface DelegatedTurn {
  readonly appThread: Pick<OrchestrationV2AppThread, "lineage" | "delegatedFrom">;
  readonly runtimePolicy: { readonly cwd?: string | null | undefined };
}

/** True for a thread upstream leaves out: delegated, but not a local subagent child. */
const isRemoteDelegate = (appThread: DelegatedTurn["appThread"]): boolean =>
  appThread.lineage.relationshipToParent !== "subagent" && isDelegatedAppThread(appThread);

export const follow = Effect.fn("DelegatedCacheTtl.follow")(function* <E, R>(
  options: { env?: NodeJS.ProcessEnv | undefined },
  turn: DelegatedTurn,
  resolveSubagentPromptCacheTtl: (
    cwd: string | null,
  ) => Effect.Effect<"5m" | "1h" | undefined, E, R>,
) {
  if (!isRemoteDelegate(turn.appThread)) return;
  const env = options.env ?? process.env;
  if (env[PROMPT_CACHE_TTL_ENV] !== undefined) return;
  const ttl = yield* resolveSubagentPromptCacheTtl(turn.runtimePolicy.cwd ?? null);
  if (ttl === undefined) return;
  options.env = { ...env, [PROMPT_CACHE_TTL_ENV]: ttl };
});
