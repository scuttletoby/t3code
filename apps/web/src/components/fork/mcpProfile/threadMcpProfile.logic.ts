/**
 * Fork: a thread's MCP profile as the thread menu shows it, and the owner's pick there: the
 * resolver's own result over the thread's lineage here and the server's `fork.mcpProfileFacts`
 * (starters' picks, assistant's marks). A pick writes `mcpThreadProfiles[threadId]` alone.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  type ContextMenuItem,
  type ForkMcpProfileFactsAnswer,
  MCP_PROFILE_MAX_LINEAGE,
  type McpProfileResolution,
  type McpProfileSet,
  type McpProfileSettings,
  type OrchestrationV2ThreadShell,
  type ServerSettings,
  isDelegatedAppThread,
  isWithinMcpProfile,
  readCarried,
  resolveMcpProfile,
} from "@t3tools/contracts";

import {
  MCP_PICK_APPLIES_NOTE,
  describeMcpProfileSet,
  effectiveMcpProfileText,
  mcpProfileChoices,
  threadPickPatch,
} from "../../settings/fork/mcpProfileSettings.logic";
import {
  type OutsideInputMenuId,
  type OutsideInputMenuState,
  outsideInputMenuItems,
} from "../hostTools/outsideInputMenu.logic";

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

/** The thread and its parents among `shells`, as the resolver reads them; a missing parent ends it. */
function lineageOf(
  self: McpProfileShell,
  byId: ReadonlyMap<string, McpProfileShell>,
): { readonly lineage: ReadonlyArray<McpProfileShell>; readonly parentMissing: boolean } {
  const lineage: Array<McpProfileShell> = [self];
  let parentId: string | null = self.lineage.parentThreadId;
  // One past the limit, or a repeat, is kept so the resolver refuses it.
  while (parentId !== null && lineage.length <= MCP_PROFILE_MAX_LINEAGE) {
    const repeated = lineage.find((entry) => entry.id === parentId);
    const parent = repeated ?? byId.get(parentId);
    if (parent === undefined) return { lineage, parentMissing: true };
    lineage.push(parent);
    parentId = repeated === undefined ? parent.lineage.parentThreadId : null;
  }
  return { lineage, parentMissing: false };
}

/**
 * The thread ids to ask `fork.mcpProfileFacts` about for these threads: each one's lineage among
 * `shells`, as {@link threadMcpProfile} and {@link threadPickEffect} read it, each id once.
 */
export function mcpProfileFactsThreadIds(
  threadIds: ReadonlyArray<string>,
  shells: ReadonlyArray<McpProfileShell>,
): ReadonlyArray<string> {
  const byId = new Map(shells.map((shell) => [shell.id as string, shell]));
  const ids = new Set<string>();
  for (const threadId of threadIds) {
    const self = byId.get(threadId);
    if (self === undefined) continue;
    for (const entry of lineageOf(self, byId).lineage) ids.add(entry.id);
  }
  return [...ids].toSorted();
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
  shells: ReadonlyArray<McpProfileShell>,
  facts: McpProfileFacts,
): ThreadMcpProfile {
  const byId = new Map(shells.map((shell) => [shell.id as string, shell]));
  const self = byId.get(threadId);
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
  const { lineage, parentMissing } = lineageOf(self, byId);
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

/** What a pick of `name` gives the thread, and whether that is more than its parent has. */
export interface ThreadPickEffect {
  /** One line: the set the thread gets with the pick, or why the pick cannot apply. */
  readonly text: string;
  /**
   * The pick keeps something the thread's parent (or the machine that delegated it) does not: a
   * pick is never cut down to the parent's, so the thread gets more than it would without it.
   */
  readonly widerThanParent: boolean;
  /**
   * The parent's limit cannot be worked out here (its facts are late or unknown, or it is not
   * loaded), and the pick keeps something, so it may be more than the parent has.
   */
  readonly mayBeWiderThanParent: boolean;
}

/** A pick that keeps nothing: within any parent's set. */
const KEEPS_NOTHING: McpProfileSet = { servers: [], t3Tools: [], builtinTools: "none" };

/** The mark a pick's label gets, the same in the thread menu and Settings; null for none. */
export const threadPickMark = (effect: ThreadPickEffect): string | null =>
  effect.widerThanParent
    ? "wider than its parent's"
    : effect.mayBeWiderThanParent
      ? "may be wider than its parent's"
      : null;

/** The limit the thread has without a pick of its own, or why this client cannot tell. */
function parentLimit(
  settings: McpProfileSettingsForThread,
  self: McpProfileShell,
  shells: ReadonlyArray<McpProfileShell>,
  facts: McpProfileFacts,
):
  | { readonly kind: "none" }
  | { readonly kind: "set"; readonly name: string; readonly profile: McpProfileSet }
  | { readonly kind: "unknown"; readonly why: string } {
  const parentId = self.lineage.parentThreadId;
  if (parentId === null) {
    const carried = self.delegatedFrom?.mcpProfile ?? undefined;
    if (carried === undefined) return { kind: "none" };
    const sent = readCarried(carried);
    return sent.ok
      ? {
          kind: "set",
          name: `${sent.name} (sent by the machine that delegated it)`,
          profile: sent.profile,
        }
      : { kind: "unknown", why: "the profile the delegating machine sent cannot be read here" };
  }
  const parent = threadMcpProfile(settings, parentId, shells, facts);
  if (parent._tag === "Resolved") {
    return { kind: "set", name: `the parent's ${parent.name}`, profile: parent.profile };
  }
  return {
    kind: "unknown",
    why:
      parent._tag === "Unknown"
        ? "its parent's profile cannot be worked out here"
        : "its parent's profile cannot apply",
  };
}

/**
 * The real effect of picking `name` for `threadId`: a pick is final, never cut down to the parent's
 * (the resolver's rule), so a pick wider than a limited child's parent widens that child. Says so.
 */
export function threadPickEffect(
  settings: McpProfileSettingsForThread,
  threadId: string,
  name: string,
  shells: ReadonlyArray<McpProfileShell>,
  facts: McpProfileFacts,
): ThreadPickEffect {
  // The pick is final, so the thread alone decides; its lineage plays no part.
  const picked = resolveMcpProfile(
    { ...settings, mcpThreadProfiles: { ...settings.mcpThreadProfiles, [threadId]: name } },
    [{ threadId, delegated: false }],
  );
  if (picked._tag === "CannotApply") {
    return {
      text: `With this pick the thread cannot start: ${picked.message}`,
      widerThanParent: false,
      mayBeWiderThanParent: false,
    };
  }
  const gets = `With this pick the thread gets ${describeMcpProfileSet(picked.profile)}.`;
  const within = { text: gets, widerThanParent: false, mayBeWiderThanParent: false };
  const mayBeWiderThanParent = !isWithinMcpProfile(picked.profile, KEEPS_NOTHING);
  const self = shells.find((shell) => shell.id === threadId);
  if (self === undefined) {
    return {
      text: `${gets} This thread is not loaded here, so whether that is more than its parent has cannot be told; a pick is never cut down to the parent's.`,
      widerThanParent: false,
      mayBeWiderThanParent,
    };
  }
  const limit = parentLimit(settings, self, shells, facts);
  if (limit.kind === "none") return within;
  if (limit.kind === "unknown") {
    return {
      text: `${gets} Whether that is more than its parent has cannot be told (${limit.why}); a pick is never cut down to the parent's.`,
      widerThanParent: false,
      mayBeWiderThanParent,
    };
  }
  if (isWithinMcpProfile(picked.profile, limit.profile)) return within;
  return {
    text: `${gets} That is more than ${limit.name} (${describeMcpProfileSet(limit.profile)}): a pick is never cut down to the parent's, so this thread gets the wider set.`,
    widerThanParent: true,
    mayBeWiderThanParent: false,
  };
}

/** Said of a thread in the assistant's lineage, which gets the owner rule whatever its profile. */
const MCP_ASSISTANT_OWNER_RULE_NOTE =
  "The assistant's owner rule applies: it acts only on what the owner asks.";

/** One line on the thread's profile. */
export const threadMcpProfileText = (profile: ThreadMcpProfile): string =>
  profile._tag === "Unknown"
    ? profile.message
    : profile._tag === "Refused"
      ? `Cannot apply: ${profile.message}`
      : profile._tag === "Resolved" && profile.assistantLineage
        ? `${effectiveMcpProfileText(profile)}. ${MCP_ASSISTANT_OWNER_RULE_NOTE}`
        : effectiveMcpProfileText(profile);

const MCP_PROFILE_MENU = "mcp-profile";
const MCP_PROFILE_MENU_CLEAR = "mcp-profile:clear";
const PICK_PREFIX = "mcp-profile:pick:";

type McpProfileOwnMenuId =
  | typeof MCP_PROFILE_MENU
  | typeof MCP_PROFILE_MENU_CLEAR
  | `${typeof PICK_PREFIX}${string}`;

/** The ids of this entry and of the outside input item drawn after it. */
export type McpProfileMenuId = McpProfileOwnMenuId | OutsideInputMenuId;

/** What the thread menu needs to show the entry. */
export interface McpProfileMenuState {
  readonly threadId: string;
  readonly profile: ThreadMcpProfile;
  /** The owner's pick for this thread, or null (a blank pick is ignored, as the resolver does). */
  readonly pick: string | null;
  /** settings.json has a blank pick for this thread (a hand edit): ignored, and clearable. */
  readonly blankPick: boolean;
  /** Each profile the owner may pick, with what that pick gives the thread ({@link threadPickEffect}). */
  readonly choices: ReadonlyArray<{ readonly name: string; readonly effect: ThreadPickEffect }>;
  /** False for a client that may not change settings: the entry then only shows the profile. */
  readonly canWrite: boolean;
  /**
   * The host tools' "Outside input" item (issue 885), drawn after this entry: both decide which
   * tools the thread's agents get, and this entry's menu lines carry it.
   */
  readonly outsideInput?: OutsideInputMenuState | undefined;
}

export function mcpProfileMenuState(
  settings: McpProfileSettingsForThread,
  threadId: string,
  shells: ReadonlyArray<McpProfileShell>,
  facts: McpProfileFacts,
  canWrite: boolean,
): McpProfileMenuState {
  const stored = Object.hasOwn(settings.mcpThreadProfiles, threadId)
    ? settings.mcpThreadProfiles[threadId]
    : undefined;
  const pick = stored?.trim() || null;
  return {
    threadId,
    profile: threadMcpProfile(settings, threadId, shells, facts),
    pick,
    blankPick: stored !== undefined && pick === null,
    // Only a client that may write gets picks, so only it works out what each would give.
    choices: canWrite
      ? mcpProfileChoices(settings).map((name) => ({
          name,
          effect: threadPickEffect(settings, threadId, name, shells, facts),
        }))
      : [],
    canWrite,
  };
}

const shortName = (profile: ThreadMcpProfile) =>
  profile._tag === "Resolved"
    ? profile.narrowedByParent
      ? `${profile.name}, cut down to the parent's`
      : profile.name
    : profile._tag === "CannotApply" || profile._tag === "Refused"
      ? "cannot apply"
      : "unknown";

/** The thread menu's entry: the effective profile, and the owner's pick when the client may write. */
export function mcpProfileMenuItems(
  state: McpProfileMenuState | undefined,
): ReadonlyArray<ContextMenuItem<McpProfileMenuId>> {
  if (state === undefined) return [];
  return [...mcpProfileEntry(state), ...outsideInputMenuItems(state.outsideInput)];
}

function mcpProfileEntry(
  state: McpProfileMenuState,
): ReadonlyArray<ContextMenuItem<McpProfileOwnMenuId>> {
  const entry = {
    id: MCP_PROFILE_MENU,
    label: `MCP profile: ${shortName(state.profile)}`,
    detail: threadMcpProfileText(state.profile),
    icon: "settings",
  } as const;
  if (!state.canWrite) return [{ ...entry, disabled: true }];
  return [
    {
      ...entry,
      children: [
        // A pick is final, never cut down to the parent's: one wider than the parent's, or that
        // may be when the parent's limit cannot be worked out, says so before the click, as
        // Settings does.
        ...state.choices.map(({ name, effect }) => {
          const mark = threadPickMark(effect);
          return {
            id: `${PICK_PREFIX}${name}` as const,
            label: mark === null ? name : `${name} (${mark})`,
            detail: effect.text,
            ...(effect.widerThanParent ? { destructive: true } : {}),
            checked: state.pick === name,
          };
        }),
        {
          id: MCP_PROFILE_MENU_CLEAR,
          label: "Clear this thread's pick",
          detail: state.blankPick
            ? `Its pick in settings.json is blank, so it is ignored. ${MCP_PICK_APPLIES_NOTE}`
            : MCP_PICK_APPLIES_NOTE,
          disabled: state.pick === null && !state.blankPick,
          separatorBefore: true,
        },
      ],
    },
  ];
}

/** True for an id of this entry (the outside input item's is not one). */
export const isMcpProfileMenuAction = (id: string): id is McpProfileOwnMenuId =>
  id === MCP_PROFILE_MENU || id === MCP_PROFILE_MENU_CLEAR || id.startsWith(PICK_PREFIX);

/** The settings patch a click on the entry sends, or null for none (the entry itself, or no change). */
export function mcpProfileMenuPatch(
  picks: Readonly<Record<string, string>>,
  threadId: string,
  action: McpProfileOwnMenuId,
) {
  if (action === MCP_PROFILE_MENU_CLEAR) return threadPickPatch(picks, threadId, null);
  if (action.startsWith(PICK_PREFIX)) {
    return threadPickPatch(picks, threadId, action.slice(PICK_PREFIX.length));
  }
  return null;
}
