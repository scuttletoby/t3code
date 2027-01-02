/**
 * Fork (assistant, issue 1598): from what a client knows of each server, which one assistant to
 * show and which `assistant.home` to name where. A server whose home is elsewhere keeps none
 * (apps/server/src/fork/assistantKeep.ts). Docs: docs/fork/assistant.md.
 */
import type { EnvironmentId } from "@t3tools/contracts";

/** What a client knows of one server. */
export interface AssistantHomeServer {
  readonly environmentId: EnvironmentId;
  /** `assistant.enabled`; `null`: its settings are not loaded yet. */
  readonly enabled: boolean | null;
  /** `assistant.home`; `null`: none named. */
  readonly home: string | null;
  /** Its `threadRoles.assistant` names a thread able to hold the role. */
  readonly hasAssistant: boolean;
  /** The environment descriptor's `alwaysOn` (undefined until two days of uptime history). */
  readonly alwaysOn: boolean | undefined;
}

export interface AssistantHomeView {
  /** The server whose assistant the sidebar shows; `null`: none. */
  readonly shown: EnvironmentId | null;
  /** The home every server should name; `null`: not clear (nothing is named for it). */
  readonly home: EnvironmentId | null;
  /** On servers that name no home: the client names `home` there (only when it is clear). */
  readonly toName: ReadonlyArray<EnvironmentId>;
  /** Servers name different homes: the person picks one in Settings. */
  readonly conflict: boolean;
}

const byId = (a: AssistantHomeServer, b: AssistantHomeServer) =>
  a.environmentId < b.environmentId ? -1 : a.environmentId > b.environmentId ? 1 : 0;

/** The always-on servers first, then the smallest id: the same order on every device. */
const steadyFirst = (a: AssistantHomeServer, b: AssistantHomeServer) =>
  Number(b.alwaysOn === true) - Number(a.alwaysOn === true) || byId(a, b);

/**
 * The home: the one most servers name (a tie: always-on, then the smallest id); with none named, the
 * only always-on server among two or more; otherwise none, so each keeps its own. A server whose
 * settings are not loaded has no say, and its assistant is shown only while no other is.
 */
export function assistantHomeView(servers: ReadonlyArray<AssistantHomeServer>): AssistantHomeView {
  const on = servers.filter((server) => server.enabled === true);
  const votes = new Map<string, number>();
  for (const server of on) {
    if (server.home !== null) votes.set(server.home, (votes.get(server.home) ?? 0) + 1);
  }
  const known = new Map(servers.map((server) => [server.environmentId as string, server]));
  let home: EnvironmentId | null = null;
  if (votes.size > 0) {
    const named = [...votes.keys()].sort((a, b) => {
      const vote = votes.get(b)! - votes.get(a)!;
      if (vote !== 0) return vote;
      const steady =
        Number(known.get(b)?.alwaysOn === true) - Number(known.get(a)?.alwaysOn === true);
      return steady !== 0 ? steady : a < b ? -1 : a > b ? 1 : 0;
    });
    home = named[0] as EnvironmentId;
  } else {
    const steady = on.filter((server) => server.alwaysOn === true);
    if (on.length >= 2 && steady.length === 1) home = steady[0]!.environmentId;
  }
  const conflict = votes.size > 1;
  // A server whose home is elsewhere is a device: its own (if not retired yet) is never shown.
  const candidates = servers
    .filter(
      (server) =>
        server.enabled !== false &&
        server.hasAssistant &&
        (server.home === null || server.home === server.environmentId),
    )
    .sort((a, b) => Number(a.enabled === null) - Number(b.enabled === null) || steadyFirst(a, b));
  const shown =
    candidates.find((server) => server.environmentId === home)?.environmentId ??
    candidates[0]?.environmentId ??
    null;
  const toName =
    home === null || conflict
      ? []
      : on.flatMap((server) => (server.home === null ? [server.environmentId] : []));
  return { shown, home, toName, conflict };
}
