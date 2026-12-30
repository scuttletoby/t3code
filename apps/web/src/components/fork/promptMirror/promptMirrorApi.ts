/**
 * Fork (prompt mirror): the web app's prompt mirror read, from the machine that holds the thread
 * (fork issue 2269: any connected machine, over its `fork.ownerRead`), and the prompt index, from
 * this app's own server (the primary environment), which reads its linked machines.
 */
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import type { PromptIndex, PromptMirror } from "@t3tools/contracts/settings";

import { readPrimaryEnvironmentId } from "../../../state/environments";
import { readOwnerView } from "../ownerViews/ownerViewsApi";

export type PromptMirrorRead =
  /**
   * Not read: the machine is not connected or went offline, its server is older than the call or
   * cannot read the thread now (read again later).
   */
  { readonly type: "failed" } | { readonly type: "read"; readonly mirror: PromptMirror };

export async function readPromptMirror(
  threadRef: ScopedThreadRef,
  options: { readonly signal?: AbortSignal } = {},
): Promise<PromptMirrorRead> {
  const answer = await readOwnerView(
    threadRef.environmentId,
    { view: "mirror", threadId: threadRef.threadId },
    options,
  );
  if (answer === null || answer === "not_run" || answer.mirror.threadId !== threadRef.threadId)
    return { type: "failed" };
  return { type: "read", mirror: answer.mirror };
}

export type PromptIndexRead =
  /** An older server, a refused or failed call, or no primary environment known yet. */
  { readonly type: "failed" } | { readonly type: "read"; readonly index: PromptIndex };

export async function readPromptIndex(
  options: { readonly signal?: AbortSignal; readonly environmentId?: EnvironmentId } = {},
): Promise<PromptIndexRead> {
  const primary = options.environmentId ?? readPrimaryEnvironmentId();
  if (primary === null) return { type: "failed" };
  const answer = await readOwnerView(primary, { view: "index" }, options);
  return answer === null || answer === "not_run"
    ? { type: "failed" }
    : { type: "read", index: answer.index };
}
