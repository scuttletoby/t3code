/**
 * Fork: a thread's MCP profile as a client works it out from the threads it has and the server's
 * `fork.mcpProfileFacts` answer (starters' picks, assistant's marks), as the server does. The web's
 * thread menu and the web and phone model pickers read it (fork issue 879).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  type OrchestrationV2ThreadShell,
  isDelegatedAppThread,
} from "@t3tools/contracts/orchestrationV2";
import {
  type ForkMcpProfileFactsAnswer,
  MCP_PROFILE_MAX_LINEAGE,
  type McpProfileResolution,
  type McpProfileSettings,
  type ServerSettings,
  resolveMcpProfile,
} from "@t3tools/contracts/settings";

/** What the resolver needs of a thread shell (the client's shells hold `null` for no delegation). */
export type McpProfileShell = Pick<OrchestrationV2ThreadShell, "id" | "projectId" | "lineage"> & {
  readonly delegatedFrom?: OrchestrationV2ThreadShell["delegatedFrom"] | null;
};

export type McpProfileSettingsForThread = McpProfileSettings &
  Pick<ServerSettings, "projectSettingsOverrides">;

/**
 * The thread's profile, or why this client cannot work it out (`Unknown`), or the server's refusal
 * of it for a record only the server reads (`Refused`).
 */
export type ThreadMcpProfile =
  | McpProfileResolution
  | { readonly _tag: "Unknown"; readonly message: string }
  | { readonly _tag: "Refused"; readonly message: string };

/** The server's `fork.mcpProfileFacts` answer for a lineage, or why this client has none. */
export type McpProfileFacts =
  | { readonly _tag: "Answered"; readonly answer: ForkMcpProfileFactsAnswer }
  | { readonly _tag: "Unknown"; readonly message: string };

/** A thread among the ones this client has, by id; undefined when it does not have it. */
export type McpProfileShellLookup = (threadId: string) => McpProfileShell | undefined;

const lookupOf = (shells: ReadonlyArray<McpProfileShell>): McpProfileShellLookup => {
  const byId = new Map(shells.map((shell) => [shell.id as string, shell]));
  return (threadId) => byId.get(threadId);
};

/** The thread and its parents, as the resolver reads them; a missing parent ends it. */
function lineageOf(
  self: McpProfileShell,
  find: McpProfileShellLookup,
): { readonly lineage: ReadonlyArray<McpProfileShell>; readonly parentMissing: boolean } {
  const lineage: Array<McpProfileShell> = [self];
  let parentId: string | null = self.lineage.parentThreadId;
  // One past the limit, or a repeat, is kept so the resolver refuses it.
  while (parentId !== null && lineage.length <= MCP_PROFILE_MAX_LINEAGE) {
    const repeated = lineage.find((entry) => entry.id === parentId);
    const parent = repeated ?? find(parentId);
    if (parent === undefined) return { lineage, parentMissing: true };
    lineage.push(parent);
    parentId = repeated === undefined ? parent.lineage.parentThreadId : null;
  }
  return { lineage, parentMissing: false };
}

/**
 * The thread ids to ask `fork.mcpProfileFacts` about for these threads: each one's lineage among
 * `shells`, as {@link threadMcpProfile} reads it, each id once.
 */
export function mcpProfileFactsThreadIds(
  threadIds: ReadonlyArray<string>,
  shells: ReadonlyArray<McpProfileShell> | McpProfileShellLookup,
): ReadonlyArray<string> {
  const find = typeof shells === "function" ? shells : lookupOf(shells);
  const ids = new Set<string>();
  for (const threadId of threadIds) {
    const self = find(threadId);
    if (self === undefined) continue;
    for (const entry of lineageOf(self, find).lineage) ids.add(entry.id);
  }
  return [...ids].sort();
}

/**
 * The thread's profile from its lineage among `shells` (one environment's threads) and the
 * server's `facts`, as the server works it out: an unreadable record of the server's refuses as
 * the server does; a parent this client does not have refuses unless the owner picked a profile
 * for the thread itself, as the server refuses a parent it cannot read.
 */
export function threadMcpProfile(
  settings: McpProfileSettingsForThread,
  threadId: string,
  shells: ReadonlyArray<McpProfileShell> | McpProfileShellLookup,
  facts: McpProfileFacts,
): ThreadMcpProfile {
  const find = typeof shells === "function" ? shells : lookupOf(shells);
  const self = find(threadId);
  if (self === undefined) return { _tag: "Unknown", message: "This thread has not loaded yet." };
  if (facts._tag === "Unknown") return facts;
  const { starterPicks, assistantMarks } = facts.answer;
  // The server reads its marks before anything else: a list it cannot read refuses every thread.
  if (assistantMarks.state === "unknown") {
    return { _tag: "Refused", message: assistantMarks.reason ?? "" };
  }
  const marked = new Set<string>(assistantMarks.threadIds ?? []);
  const picks = new Map<string, string>(
    (starterPicks.picks ?? []).map((pick) => [pick.threadId, pick.profile]),
  );
  const { lineage, parentMissing } = lineageOf(self, find);
  const top = lineage[lineage.length - 1]!;
  const carried = parentMissing ? undefined : (top.delegatedFrom?.mcpProfile ?? undefined);
  const resolved = resolveMcpProfile(
    settings,
    lineage.map((shell) => {
      const project = settings.projectSettingsOverrides[shell.projectId];
      const starterPick = picks.get(shell.id);
      return {
        threadId: shell.id,
        delegated: isDelegatedAppThread({
          lineage: shell.lineage,
          ...(shell.delegatedFrom == null ? {} : { delegatedFrom: shell.delegatedFrom }),
        }),
        project: {
          mcpProfile: project?.mcpProfile,
          mcpSubagentProfile: project?.mcpSubagentProfile,
        },
        ...(marked.has(shell.id) ? { assistantMarked: true } : {}),
        ...(starterPick === undefined ? {} : { starterPick }),
      };
    }),
    carried,
  );
  // A pick record the server cannot read may narrow a thread of the lineage: it refuses, never
  // widens; only the owner's pick for the thread itself stands.
  if (
    starterPicks.state === "unknown" &&
    resolved._tag === "Resolved" &&
    resolved.source !== "thread-pick"
  ) {
    return { _tag: "Refused", message: starterPicks.reason ?? "" };
  }
  if (parentMissing && resolved._tag === "Resolved" && resolved.source !== "thread-pick") {
    return {
      _tag: "Unknown",
      message:
        "Its parent thread is not loaded here, so its profile cannot be worked out; the server refuses it if it cannot read that thread either.",
    };
  }
  return resolved;
}
