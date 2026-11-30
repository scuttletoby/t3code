/**
 * Fork (prompt mirror): the prompt mirror's cards as composer banners in the parent thread. Each
 * prompt is answered in its task's own thread, on the machine that asked; a secret or link card the
 * owner can answer from this app also holds that thread's own card. A banner shows the
 * task, the machine, the kind and its label (an approval's kind, a card's label), never a value.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { MirrorEntry, MirrorKind, MirrorUnknownReason } from "@t3tools/contracts";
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
      : "Answer it in the task's own thread on that machine.",
  };
}

/** The banners for a parent's cards, oldest first as the server lists them; none for no cards. */
export function promptMirrorItems(
  entries: ReadonlyArray<MirrorEntry>,
  answerCard: PromptMirrorAnswerCard = NO_ANSWER,
): ReadonlyArray<ComposerBannerStackItem> {
  const shown = entries
    .slice(0, PROMPT_MIRROR_CARDS_SHOWN)
    .map((entry) => entryItem(entry, answerCard));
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
