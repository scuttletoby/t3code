/**
 * Fork (prompt mirror): the mirror's cards as composer banners, never a value. Questions and
 * approvals upstream already shows answerable here are left to it; a card answerable from this app
 * holds the asking thread's own card (a task's secret or link card, any prompt index card).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type {
  MirrorEntry,
  MirrorKind,
  MirrorUnknownReason,
  PromptIndex,
} from "@t3tools/contracts/settings";
import {
  CircleHelpIcon,
  HandIcon,
  KeyRoundIcon,
  ShieldQuestionIcon,
  WifiOffIcon,
} from "lucide-react";
import type { ReactNode } from "react";

import { ComposerBanner } from "../../chat/ComposerBanner";
import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";

/**
 * Cards shown one by one; the rest are counted in one more card, so the composer stays in view.
 * Steps are not counted here: they share one block of their own.
 */
export const PROMPT_MIRROR_CARDS_SHOWN = 3;

const KIND_TEXT: Record<MirrorKind, string> = {
  question: "a question",
  approval: "an approval",
  secret: "a secret",
  pairing: "a pairing code",
  step: "a step by you",
};

const UNKNOWN_TEXT: Record<MirrorUnknownReason, string> = {
  unlinked: "its machine is no longer linked",
  unreachable: "its machine cannot be reached now",
  older: "its machine runs an older build that does not report prompts",
  refused: "its machine refused the read",
  unreadable: "its thread could not be read",
};

/** A task's card names the task; an index card (no task) names the asking thread. */
const taskName = (entry: MirrorEntry): string =>
  entry.taskId === null
    ? entry.task === null
      ? "A thread"
      : `Thread “${entry.task}”`
    : entry.task === null
      ? "A delegated task"
      : `Task “${entry.task}”`;

const machineName = (entry: MirrorEntry): string =>
  entry.machine === null ? "this machine" : entry.machine.label;

const entryKey = (entry: MirrorEntry): string =>
  `${entry.taskId ?? `${entry.machine?.environmentId ?? ""}:${entry.childThreadId}`}:${entry.promptId ?? entry.status}:${entry.kind ?? entry.reason ?? ""}`;

/** The card's one line: who waits on what, where. */
export function promptMirrorEntryTitle(entry: MirrorEntry): string {
  if (entry.status === "unknown" || entry.kind === null) {
    return `${taskName(entry)} on ${machineName(entry)}: what it waits on is not known`;
  }
  const label = entry.label === null ? "" : `: ${entry.label}`;
  return `${taskName(entry)} on ${machineName(entry)} waits on ${KIND_TEXT[entry.kind]}${label}`;
}

/** An offline machine's last card: it cannot be answered until that machine answers again. */
const OFFLINE_TEXT =
  "Machine offline, cannot be answered now. This was open when it last answered; the card goes or updates once it is back.";

/** Where a "Waiting on you" row's prompt shows, as its second line. */
export function promptIndexShownWhere(row: PromptIndex["entries"][number]): string {
  if (row.entry.status === "offline") return OFFLINE_TEXT;
  if (row.reading === null) {
    return "No thread shows it: its chain broke and there is no orchestrator or assistant thread to fall back to. Answer it here or in its own thread.";
  }
  return row.reading.title === null
    ? "Shown in the thread that reads for it, on another machine."
    : `Shown in “${row.reading.title}”.`;
}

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
  const own = entry.taskId === null ? "its own thread" : "the task's own thread";
  if (entry.machine === null || connected.has(entry.machine.environmentId)) {
    return `Answer it in ${own} on that machine.`;
  }
  const machine = entry.machine.label;
  return `This app is not connected to ${machine}, so it is answered there, in ${own}. Connect ${machine} to this app to answer it here.`;
}

/** A secret or link card answered here: the task's own card, and this app's name for its machine. */
export interface PromptMirrorAnswerHere {
  readonly card: ReactNode;
  /** The machine the card is bound to, as this app names it (the value goes there). */
  readonly machine: ReactNode;
}

/** The asking thread's own card for a card answered here; `null`: it is answered there. */
export type PromptMirrorAnswerCard = (entry: MirrorEntry) => PromptMirrorAnswerHere | null;

const NO_ANSWER: PromptMirrorAnswerCard = () => null;

function entryItem(
  entry: MirrorEntry,
  connected: ReadonlySet<EnvironmentId>,
  answerCard: PromptMirrorAnswerCard,
): ComposerBannerStackItem {
  const id = `fork-prompt-mirror:${entryKey(entry)}`;
  const title = promptMirrorEntryTitle(entry);
  // `isNotKnown`, written out so `entry.kind` narrows below.
  if (entry.status === "unknown" || entry.kind === null) {
    return {
      id,
      variant: "warning",
      icon: <CircleHelpIcon />,
      title,
      description: `Not known because ${UNKNOWN_TEXT[entry.reason ?? "unreadable"]}. It may be waiting on you; look in its thread.`,
    };
  }
  if (entry.status === "offline") {
    return { id, variant: "warning", icon: <WifiOffIcon />, title, description: OFFLINE_TEXT };
  }
  const secret = entry.kind === "secret" || entry.kind === "pairing";
  const own = entry.taskId === null ? "its own thread" : "the task's own thread";
  // A task's question or approval is upstream's to answer (its child cards), never asked here.
  const answer = secret || entry.taskId === null ? answerCard(entry) : null;
  if (answer !== null) {
    return {
      id,
      variant: "warning",
      icon: secret ? <KeyRoundIcon /> : <ShieldQuestionIcon />,
      title,
      description: secret ? (
        <>
          Only you can answer it, here or in {own}. It goes from this app straight to{" "}
          {answer.machine}, never through the agents. Never paste the value in chat.
        </>
      ) : entry.kind === "approval" ? (
        <>
          Answer it here or in {own}. It goes from this app straight to {answer.machine}; no agent
          is woken for it.
        </>
      ) : (
        <>
          It is answered in {own}, on {answer.machine}.
        </>
      ),
      children: answer.card,
    };
  }
  return {
    id,
    variant: "warning",
    icon: secret ? <KeyRoundIcon /> : <ShieldQuestionIcon />,
    title,
    description: secret
      ? `Only you can answer it, in ${own} on that machine. Never paste the value in chat.`
      : answerWhere(entry, connected),
  };
}

const isStep = (entry: MirrorEntry): boolean => entry.kind === "step" && entry.status !== "unknown";

/** Who recorded a step, and what is done with it from here. */
function stepSource(entry: MirrorEntry, answer: PromptMirrorAnswerHere | null): ReactNode {
  const by = entry.task === null ? "a thread" : `“${entry.task}”`;
  if (entry.status === "offline")
    return `Recorded by ${by} on ${machineName(entry)}. ${OFFLINE_TEXT}`;
  if (answer === null) {
    return `Recorded by ${by} on ${machineName(entry)}. Only a person there can do it; mark it done on that machine's Waiting on you page.`;
  }
  return (
    <>
      Recorded by {by} on {answer.machine}. Only a person there can do it.
    </>
  );
}

/**
 * Every step in one low block that scrolls, each whole with its reason (issue 2434), as the guard
 * requests are (issue 2404): a long step is read here, not behind a hover.
 */
function stepsItem(
  steps: ReadonlyArray<MirrorEntry>,
  answerCard: PromptMirrorAnswerCard,
): ComposerBannerStackItem {
  return {
    id: "fork-prompt-mirror:steps",
    variant: "warning",
    icon: <HandIcon />,
    title:
      steps.length === 1 ? "A step only you can take" : `${steps.length} steps only you can take`,
    children: (
      <ComposerBanner.Scroll className="max-h-[min(9rem,25dvh)]">
        <ul aria-label="Steps only you can take" className="flex flex-col gap-2 ps-8 sm:ps-7">
          {steps.map((entry) => {
            const answer = answerCard(entry);
            return (
              <li key={entryKey(entry)} className="flex min-w-0 flex-col gap-0.5 text-xs">
                <p className="font-medium break-words text-foreground">{entry.label}</p>
                {entry.why ? (
                  <p className="break-words text-muted-foreground">{entry.why}</p>
                ) : null}
                <p className="text-muted-foreground">{stepSource(entry, answer)}</p>
                {answer === null ? null : answer.card}
              </li>
            );
          })}
        </ul>
      </ComposerBanner.Scroll>
    ),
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
  const steps = entries.filter(isStep);
  const prompts = steps.length === 0 ? entries : entries.filter((entry) => !isStep(entry));
  const shown = prompts
    .slice(0, PROMPT_MIRROR_CARDS_SHOWN)
    .map((entry) => entryItem(entry, connected, answerCard));
  const rest = prompts.slice(PROMPT_MIRROR_CARDS_SHOWN);
  const block = steps.length === 0 ? [] : [stepsItem(steps, answerCard)];
  if (rest.length === 0) return block.length === 0 ? shown : [...shown, ...block];
  return [
    ...shown,
    {
      id: "fork-prompt-mirror:more",
      variant: "warning",
      icon: <CircleHelpIcon />,
      title: moreTitle(
        rest.filter((entry) => !isNotKnown(entry)).length,
        rest.filter(isNotKnown).length,
        rest.some((entry) => entry.taskId === null),
      ),
      description: "Each is answered in its own thread.",
    },
    ...block,
  ];
}

/** The count card's text: prompts known to wait, and tasks whose prompts are not known, apart. */
function moreTitle(waiting: number, notKnown: number, threads: boolean): string {
  const prompts = `${waiting} more ${waiting === 1 ? "prompt waits" : "prompts wait"} in delegated tasks${threads ? " and other threads" : ""}`;
  const tasks = `${notKnown} more ${notKnown === 1 ? "task" : "tasks"} may be waiting (not known)`;
  if (notKnown === 0) return prompts;
  if (waiting === 0)
    return `${notKnown} more delegated ${notKnown === 1 ? "task" : "tasks"} may be waiting (not known)`;
  return `${prompts}, and ${tasks}`;
}
