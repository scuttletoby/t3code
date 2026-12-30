/**
 * Fork (prompt mirror): the mirror's cards as composer banners, never a value. Questions and
 * approvals upstream already shows answerable here are left to it; a card answerable from this app
 * holds the asking thread's own card (a task's secret or link card, any prompt index card).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type {
  EnvironmentId,
  MirrorEntry,
  MirrorKind,
  PromptIndex,
  ThreadId,
} from "@t3tools/contracts";
import {
  CircleHelpIcon,
  HandIcon,
  ChevronDownIcon,
  KeyRoundIcon,
  ShieldQuestionIcon,
} from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "../../ui/button";
import { stepMachineTitle } from "../ownerQuestions/needsYouSteps.logic";
import { StepInstructions } from "../ownerQuestions/StepInstructions";
import { ComposerBanner } from "../../chat/ComposerBanner";
import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";

/**
 * Cards shown one by one; the rest are counted in one more card, so the composer stays in view.
 * Steps have their own compact rows.
 */
export const PROMPT_MIRROR_CARDS_SHOWN = 3;

const KIND_TEXT: Record<MirrorKind, string> = {
  question: "a question",
  approval: "an approval",
  secret: "a secret",
  pairing: "a pairing code",
  step: "a step by you",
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

export const promptStepTitle = (entry: MirrorEntry) => stepMachineTitle(machineName(entry));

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
    return "No thread shows it above the composer. Answer it here or in its own thread.";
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
  const secret = entry.kind === "secret" || entry.kind === "pairing";
  const own = entry.taskId === null ? "its own thread" : "the task's own thread";
  const answer = answerCard(entry);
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

interface StepControls {
  readonly expanded: string | null;
  readonly toggle: (id: string) => void;
  readonly later: (entry: MirrorEntry) => void;
}

function stepItem(
  entry: MirrorEntry,
  answerCard: PromptMirrorAnswerCard,
  controls?: StepControls,
): ComposerBannerStackItem {
  const id = entryKey(entry);
  const expanded = controls?.expanded === id;
  const answer = expanded ? answerCard(entry) : null;
  return {
    id: `fork-prompt-mirror:${id}`,
    variant: "warning",
    icon: <HandIcon />,
    title: (
      <button
        type="button"
        aria-expanded={expanded}
        className="flex max-w-full cursor-pointer items-center gap-1"
        onClick={() => controls?.toggle(id)}
      >
        <span className={expanded ? "text-left whitespace-normal wrap-anywhere" : "truncate"}>
          {entry.label}
        </span>
        <ChevronDownIcon className={expanded ? "size-3 shrink-0 rotate-180" : "size-3 shrink-0"} />
      </button>
    ),
    actions: (
      <Button type="button" variant="ghost" size="xs" onClick={() => controls?.later(entry)}>
        Not now
      </Button>
    ),
    children: expanded ? (
      <ComposerBanner.Scroll className="max-h-[min(18rem,40dvh)]">
        <div className="flex min-w-0 flex-col gap-2 ps-7 pe-2 text-xs wrap-anywhere">
          {entry.why ? <p>{entry.why}</p> : null}
          <StepInstructions link={entry.link} code={entry.code} />
          <p className="text-muted-foreground">
            {entry.task ? `From ${entry.task} · ` : null}
            {machineName(entry)}
          </p>
          {answer?.card}
        </div>
      </ComposerBanner.Scroll>
    ) : null,
  };
}

export function promptMirrorItems(
  entries: ReadonlyArray<MirrorEntry>,
  connected: ReadonlySet<EnvironmentId>,
  answerCard: PromptMirrorAnswerCard = NO_ANSWER,
  controls?: StepControls,
): ReadonlyArray<ComposerBannerStackItem> {
  // Older servers also send unanswerable entries.
  const open = entries.filter((entry) => entry.status === "open" && entry.kind !== null);
  const steps = open.filter((entry) => entry.kind === "step");
  const prompts = open.filter((entry) => entry.kind !== "step");
  const shown = prompts
    .slice(0, PROMPT_MIRROR_CARDS_SHOWN)
    .map((entry) => entryItem(entry, connected, answerCard));
  const rest = prompts.slice(PROMPT_MIRROR_CARDS_SHOWN);
  if (rest.length)
    shown.push({
      id: "fork-prompt-mirror:more",
      variant: "warning",
      icon: <CircleHelpIcon />,
      title: `${rest.length} more ${rest.length === 1 ? "prompt waits" : "prompts wait"} in delegated tasks${rest.some((entry) => entry.taskId === null) ? " and other threads" : ""}`,
      description: "See Waiting on you.",
    });
  return [...shown, ...steps.map((entry) => stepItem(entry, answerCard, controls))];
}
