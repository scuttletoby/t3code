/**
 * Fork (MCP profiles): the composer's model picker shows a provider that cannot run
 * the thread's MCP profile as not available, with the reason, through upstream's own
 * `getModelDisabledReason` (three lines in chat/useComposerSelection.ts, .github/fork-seams.json).
 */
import { useAtomValue } from "@effect/atom-react";
import { scopedThreadKey, scopeThreadRef } from "@t3tools/client-runtime/environment";
import {
  createMcpProfilePickAtoms,
  mcpProfilePickReasonFor,
} from "@t3tools/client-runtime/fork/mcp-profile-pick";
import type { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import type { ServerProvider } from "@t3tools/contracts/server";
import * as Atom from "effect/reactivity/Atom";

import { connectionAtomRuntime } from "../../../connection/runtime";
import { serverEnvironment } from "../../../state/server";
import { environmentThreadShells } from "../../../state/threads";

const { pickAtom } = createMcpProfilePickAtoms(connectionAtomRuntime, {
  settingsValueAtom: serverEnvironment.settingsValueAtom,
  threadShellAtom: environmentThreadShells.threadShellAtom,
});

const NO_PICK_ATOM = Atom.make(null).pipe(Atom.withLabel("fork-mcp-profile-pick:none"));

type ModelDisabledReason = (instanceId: ProviderInstanceId, model: string) => string | null;

/**
 * Upstream's reason first, then the profile's. With no profile known here (a draft, or not read
 * yet), upstream's own function, so the picker is upstream's.
 */
export function useReason(
  thread: { readonly environmentId: EnvironmentId; readonly id: ThreadId } | undefined,
  providers: ReadonlyArray<Pick<ServerProvider, "instanceId" | "driver">>,
  upstream: ModelDisabledReason,
): ModelDisabledReason {
  const pick = useAtomValue(
    thread === undefined
      ? NO_PICK_ATOM
      : pickAtom(scopedThreadKey(scopeThreadRef(thread.environmentId, thread.id))),
  );
  if (pick === null) return upstream;
  return (instanceId, model) =>
    upstream(instanceId, model) ??
    mcpProfilePickReasonFor(
      pick,
      providers.find((provider) => provider.instanceId === instanceId)?.driver,
    );
}

/** The selection hook's result field, after upstream's own: the same function when unchanged. */
export const reasonProps = (
  reason: ModelDisabledReason,
): { readonly getModelDisabledReason?: ModelDisabledReason } => ({
  getModelDisabledReason: reason,
});
