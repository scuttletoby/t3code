/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
/**
 * Fork (issue 3169): after its account's reset, a thread that resumes by itself waits for its turn on
 * that account (server.limitResumesPerAccount). Read from the thread alone, so it holds after a restart.
 */
import type { ServerProvider } from "@t3tools/contracts";

import type { EnvironmentThreadShell } from "../state/models.ts";
import { threadLimitNoticeResetAt } from "../state/threadExecution.ts";

/** From when on (epoch ms) the thread waits for its turn; `null`: it does not resume by itself. */
export function limitTurnFromMs(thread: EnvironmentThreadShell | null | undefined): number | null {
  const runId = thread?.latestRun?.runId;
  const recovery = thread?.limitRecovery;
  if (
    thread == null ||
    runId === undefined ||
    thread.runtime?.status !== "failed" ||
    thread.runtime.lastErrorClass !== "usage_limit" ||
    thread.settledOverride === "settled" ||
    recovery?.runId !== runId ||
    !recovery.autoResume
  )
    return null;
  const resetAt = Date.parse(recovery.resetAt);
  // A retry of a resume the provider refused has its own note and time.
  if (!Number.isFinite(resetAt) || recovery.resetAt !== threadLimitNoticeResetAt(thread, resetAt))
    return null;
  return Math.max(resetAt, thread.snoozedUntil ? Date.parse(thread.snoozedUntil) : 0);
}

/** What the waiting thread says: `Waiting for its turn on Codex 1`. */
export function limitTurnText(
  thread: Pick<EnvironmentThreadShell, "modelSelection">,
  providers: ReadonlyArray<Pick<ServerProvider, "instanceId" | "displayName">> | null | undefined,
): string {
  const { instanceId } = thread.modelSelection;
  const name = providers?.find((provider) => provider.instanceId === instanceId)?.displayName;
  return `Waiting for its turn on ${name ?? instanceId}`;
}
