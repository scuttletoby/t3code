/**
 * Fork (issue 2101): a successful read of the agent's own MCP server list (Codex's `config/read` at
 * thread start) drops that instance's agent-config startup failures for servers it no longer lists.
 */
import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import type * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import type * as Effect from "effect/Effect";

/** For `Effect.tap` after a successful read of the agent's own server list. */
export const dropUnlisted =
  (sessions: McpProviderSessions.McpProviderSessions["Service"], instanceId: ProviderInstanceId) =>
  (listed: { readonly all: ReadonlyArray<string> }): Effect.Effect<void> =>
    sessions.clearStartupFailures(
      (failure) =>
        failure.instanceId === instanceId &&
        failure.definedBy === "agent" &&
        !listed.all.includes(failure.name),
    );
