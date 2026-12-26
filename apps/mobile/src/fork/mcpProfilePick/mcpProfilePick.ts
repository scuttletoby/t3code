/**
 * Fork (MCP profiles, fork issue 879): the thread's model picker shows each model of a provider
 * that cannot run the thread's MCP profile as unavailable, with the reason as its subtitle (two
 * lines in features/threads/ThreadSettingsSheet.tsx, .github/fork-seams.json). The rule and the
 * profile are the web's (client-runtime's mcp-profile-pick, contracts' driver rule).
 */
import { useAtomValue } from "@effect/atom-react";
import {
  type McpProfilePick,
  createMcpProfilePickAtoms,
  mcpProfilePickReasonFor,
} from "@t3tools/client-runtime/fork/mcp-profile-pick";

import { connectionAtomRuntime } from "../../connection/runtime";
import { type ModelOption, type ProviderGroup, groupByProvider } from "../../lib/modelOptions";
import { serverEnvironment } from "../../state/server";
import { environmentThreadShells } from "../../state/threads";

const { pickAtom } = createMcpProfilePickAtoms(connectionAtomRuntime, {
  settingsValueAtom: serverEnvironment.settingsValueAtom,
  threadShellAtom: environmentThreadShells.threadShellAtom,
});

/** The profile of the thread with this scoped key, or null when it is not known here. */
export const useThreadProfile = (threadKey: string): McpProfilePick | null =>
  useAtomValue(pickAtom(threadKey));

/** The models marked, or the same options when none is refused. */
export function markRefused(
  options: ReadonlyArray<ModelOption>,
  pick: McpProfilePick | null,
): ReadonlyArray<ModelOption> {
  if (pick === null) return options;
  let refused = false;
  const marked = options.map((option) => {
    const reason = mcpProfilePickReasonFor(pick, option.providerDriver);
    if (reason === null) return option;
    refused = true;
    return { ...option, isUnavailable: true, subtitle: reason };
  });
  return refused ? marked : options;
}

/** The sheet's groups, after upstream's own prop: none when no provider is refused. */
export function groupsProps(
  options: ReadonlyArray<ModelOption>,
  pick: McpProfilePick | null,
): { readonly providerGroups?: ReadonlyArray<ProviderGroup> } {
  const marked = markRefused(options, pick);
  return marked === options ? {} : { providerGroups: groupByProvider(marked) };
}
