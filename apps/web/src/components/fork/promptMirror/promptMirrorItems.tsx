/**
 * Fork (prompt mirror): the mirror's cards as composer banners in the parent thread, never a value.
 * A question or approval that upstream already shows answerable here (a task on a machine this app
 * is connected to now) is left to upstream's card; the mirror covers the rest. A secret or link card
 * the owner can answer from this app also holds the task's own card.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type {
  EnvironmentId,
  MirrorEntry,
  MirrorKind,
  MirrorUnknownReason,
  ThreadId,
} from "@t3tools/contracts";
import { CircleHelpIcon, KeyRoundIcon, ShieldQuestionIcon } from "lucide-react";
import type { ReactNode } from "react";

import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";

/** Cards shown one by one; the rest are counted in one more card, so the composer stays in view. */
export const PROMPT_MIRROR_CARDS_SHOWN = 3;

const KIND_TEXT: Record<MirrorKind, string> = {
  question: "a question",
  approval: "an approval",
  secret: "a secret",
  pairing: "a pairing code",
};

const UNKNOWN_TEXT: Record<MirrorUnknownReason, string> = {
  unlinked: "its machine is no longer linked",
  unreachable: "its machine cannot be reached now",
  older: "its machine runs an older build that does not report prompts",
  refused: "its machine refused the read",
  unreadable: "its thread could not be read",
};

const taskName = (entry: MirrorEntry): string =>
  entry.task === null ? "A delegated task" : `Task “${entry.task}”`;

const machineName = (entry: MirrorEntry): string =>
  entry.machine === null ? "this machine" : entry.machine.label;

const entryKey = (entry: MirrorEntry): string =>
  `${entry.taskId}:${entry.promptId ?? entry.status}:${entry.kind ?? entry.reason ?? ""}`;

/** A task whose prompts could not be read: it may be waiting on nothing. */
export const isNotKnown = (entry: MirrorEntry): boolean =>
  entry.status === "unknown" || entry.kind === null;

/** A thread as upstream's child cards name it: its environment and its id. */
export interface ShownChild {
  readonly environmentId: EnvironmentId;
  readonly id: ThreadId;
}

const childKey = (environmentId: string, threadId: string): string =>
  `${environmentId}\u0000${threadId}`;

/** What upstream shows answerable in this parent now. */
export interface UpstreamShows {
  /**
   * Upstream's children asking this parent. Upstream builds them from every machine's last thread
   * list, a machine this app is not connected to (dropped, or cached at start-up) included.
   */
  readonly children: ReadonlyArray<ShownChild>;
  /** The environments this app is connected to now: only there are upstream's cards answerable. */
  readonly connected: ReadonlySet<EnvironmentId>;
  /**
   * Upstream hides its "Subagent waiting" banner: the parent itself waits on the owner, or a run
   * stop is unresponsive. Its child approval cards still show; a child's question shows nowhere.
   */
  readonly childQuestionsHidden: boolean;
}

/**
 * Drops the open questions and approvals upstream answers here: its children asking this parent, on
 * machines this app is connected to (a question only while upstream's banner shows). Secrets,
 * pairing codes and cards that are not known always stay: upstream shows none of them here.
 */
export function entriesNotShownHere(
  entries: ReadonlyArray<MirrorEntry>,
  parentEnvironmentId: EnvironmentId,
  upstream: UpstreamShows,
): ReadonlyArray<MirrorEntry> {
  const keys = new Set(
    upstream.children
      .filter((child) => upstream.connected.has(child.environmentId))
      .map((child) => childKey(child.environmentId, child.id)),
  );
  if (keys.size === 0) return entries;
  const kept = entries.filter(
    (entry) =>
      isNotKnown(entry) ||
      !(
        entry.kind === "approval" ||
        (entry.kind === "question" && !upstream.childQuestionsHidden)
      ) ||
      !keys.has(childKey(entry.machine?.environmentId ?? parentEnvironmentId, entry.childThreadId)),
  );
  return kept.length === entries.length ? entries : kept;
}

/** Where a question or approval is answered, as the card's description. */
function answerWhere(entry: MirrorEntry, connected: ReadonlySet<EnvironmentId>): string {
  if (entry.machine === null || connected.has(entry.machine.environmentId)) {
    return "Answer it in the task's own thread on that machine.";
  }
  const machine = entry.machine.label;
  return `This app is not connected to ${machine}, so it is answered there, in the task's own thread. Connect ${machine} to this app to answer it here.`;
}

/** A secret or link card answered here: the task's own card, and this app's name for its machine. */
export interface PromptMirrorAnswerHere {
  readonly card: ReactNode;
  /** The machine the card is bound to, as this app names it (the value goes there). */
  readonly machine: ReactNode;
}

/** The task's own card for a secret or link card answered here; `null`: it is answered there. */
export type PromptMirrorAnswerCard = (entry: MirrorEntry) => PromptMirrorAnswerHere | null;

const NO_ANSWER: PromptMirrorAnswerCard = () => null;

function entryItem(
  entry: MirrorEntry,
  connected: ReadonlySet<EnvironmentId>,
  answerCard: PromptMirrorAnswerCard,
): ComposerBannerStackItem {
  const id = `fork-prompt-mirror:${entryKey(entry)}`;
  // `isNotKnown`, written out so `entry.kind` narrows below.
  if (entry.status === "unknown" || entry.kind === null) {
    return {
      id,
      variant: "warning",
      icon: <CircleHelpIcon />,
      title: `${taskName(entry)} on ${machineName(entry)}: what it waits on is not known`,
      description: `Not known because ${UNKNOWN_TEXT[entry.reason ?? "unreadable"]}. It may be waiting on you; look in its thread.`,
    };
  }
  const label = entry.label === null ? "" : `: ${entry.label}`;
  const secret = entry.kind === "secret" || entry.kind === "pairing";
  const answer = secret ? answerCard(entry) : null;
  if (answer !== null) {
    return {
      id,
      variant: "warning",
      icon: <KeyRoundIcon />,
      title: `${taskName(entry)} on ${machineName(entry)} waits on ${KIND_TEXT[entry.kind]}${label}`,
      description: (
        <>
          Only you can answer it, here or in the task's own thread. It goes from this app straight
          to {answer.machine}, never through the agents. Never paste the value in chat.
        </>
      ),
      children: answer.card,
    };
  }
  return {
    id,
    variant: "warning",
    icon: secret ? <KeyRoundIcon /> : <ShieldQuestionIcon />,
    title: `${taskName(entry)} on ${machineName(entry)} waits on ${KIND_TEXT[entry.kind]}${label}`,
    description: secret
      ? "Only you can answer it, in the task's own thread on that machine. Never paste the value in chat."
      : answerWhere(entry, connected),
  };
}

/**
 * The banners for a parent's cards, oldest first as the server lists them; none for no cards.
 * `connected`: the environments this app is connected to now, where it could answer a prompt.
 */
export function promptMirrorItems(
  entries: ReadonlyArray<MirrorEntry>,
  connected: ReadonlySet<EnvironmentId>,
  answerCard: PromptMirrorAnswerCard = NO_ANSWER,
): ReadonlyArray<ComposerBannerStackItem> {
  const shown = entries
    .slice(0, PROMPT_MIRROR_CARDS_SHOWN)
    .map((entry) => entryItem(entry, connected, answerCard));
  const rest = entries.slice(PROMPT_MIRROR_CARDS_SHOWN);
  if (rest.length === 0) return shown;
  return [
    ...shown,
    {
      id: "fork-prompt-mirror:more",
      variant: "warning",
      icon: <CircleHelpIcon />,
      title: moreTitle(
        rest.filter((entry) => !isNotKnown(entry)).length,
        rest.filter(isNotKnown).length,
      ),
      description: "Each is answered in its task's own thread.",
    },
  ];
}

/** The count card's text: prompts known to wait, and tasks whose prompts are not known, apart. */
function moreTitle(waiting: number, notKnown: number): string {
  const prompts = `${waiting} more ${waiting === 1 ? "prompt waits" : "prompts wait"} in delegated tasks`;
  const tasks = `${notKnown} more ${notKnown === 1 ? "task" : "tasks"} may be waiting (not known)`;
  if (notKnown === 0) return prompts;
  if (waiting === 0)
    return `${notKnown} more delegated ${notKnown === 1 ? "task" : "tasks"} may be waiting (not known)`;
  return `${prompts}, and ${tasks}`;
}
