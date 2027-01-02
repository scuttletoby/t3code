/** Open requests from connected machines. Each answer goes to the machine that asked. */
import type { EnvironmentId, MirrorEntry, PromptIndex } from "@t3tools/contracts";
import { T, useGT, Var } from "gt-react";
import { CircleHelpIcon, KeyRoundIcon, LinkIcon, ShieldAlertIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "~/components/ui/button";
import {
  useEnvironments,
  usePrimaryEnvironmentId,
  useConnectedEnvironmentIds,
} from "~/state/environments";

import { watchOwnerMachines } from "../ownerViews/ownerViewsApi";
import { ownerViewCache } from "../ownerViews/ownerViewCache.logic";
import { PromptMirrorAnswer } from "../promptMirror/PromptMirrorAnswer";
import type { AnswerKind } from "../promptMirror/promptMirrorAnswer.logic";
import { readPromptIndex } from "../promptMirror/promptMirrorApi";
import { combinePrompts } from "./needsYou.logic";
import { StepRow } from "./NeedsYouSteps";
import type { WaitingPlace } from "./waitingList.logic";
import { RowLink, useOpenThread, WaitingRow } from "./WaitingRow";

const EMPTY = { entries: [], loading: true } as const;

const prompts = ownerViewCache(async (environmentId, { signal }) => {
  const result = await readPromptIndex({ environmentId, signal });
  return result.type === "read" ? result.index : null;
}, watchOwnerMachines);

export function refreshPromptIndex(ids: ReadonlyArray<EnvironmentId>) {
  for (const id of ids) void prompts.refresh(id);
}

/** A step done here leaves before its machine is read again. */
function promptLeft(environmentId: EnvironmentId, promptId: string) {
  prompts.saved(environmentId, (index) => ({
    ...index,
    entries: index.entries.filter(({ entry }) => entry.promptId !== promptId),
  }));
}

export function usePromptIndexRows(interval = 15000): PromptIndex & { readonly loading: boolean } {
  const primary = usePrimaryEnvironmentId();
  const ids = useConnectedEnvironmentIds();
  const { environments } = useEnvironments();
  const rows = prompts.useRows(primary ? ids : [], interval);
  if (!primary) return EMPTY;
  const index = combinePrompts(
    primary,
    ids.flatMap((id) => {
      const index = rows.get(id);
      return index === undefined
        ? []
        : [
            {
              id,
              label: environments.find((e) => e.environmentId === id)?.label ?? id,
              index,
            },
          ];
    }),
  );
  return { ...index, loading: ids.some((id) => !rows.has(id)) };
}

/** A prompt as the list holds it: open, on a machine this app is connected to. */
export interface WaitingPrompt {
  readonly environmentId: EnvironmentId;
  readonly entry: MirrorEntry;
  readonly kind: AnswerKind;
  readonly promptId: string;
}

const ICONS = {
  question: CircleHelpIcon,
  approval: ShieldAlertIcon,
  secret: KeyRoundIcon,
  pairing: LinkIcon,
};

export function PromptRow({
  place,
  prompt: { environmentId, entry, kind, promptId },
}: {
  readonly place: WaitingPlace;
  readonly prompt: WaitingPrompt;
}) {
  const gt = useGT();
  const openThread = useOpenThread();
  const [opened, setOpened] = useState(false);
  const threadRef = { environmentId, threadId: entry.childThreadId };
  const thread = entry.task ?? gt`a thread`;
  if (kind === "step") {
    return (
      <StepRow
        place={place}
        step={{
          environmentId,
          id: promptId,
          threadId: entry.childThreadId,
          threadTitle: entry.task,
          project: entry.project,
          step: entry.label ?? gt`A step only you can take`,
          why: entry.why ?? "",
          ...(entry.link === undefined ? {} : { link: entry.link }),
          ...(entry.code === undefined ? {} : { code: entry.code }),
        }}
        onDone={promptLeft}
      />
    );
  }
  const label = entry.label ?? "";
  const title =
    kind === "question"
      ? gt`Answer the question in “${{ thread }}”`
      : kind === "approval"
        ? gt`Approve or decline a request in “${{ thread }}”`
        : kind === "secret"
          ? gt`Give “${{ label }}” to “${{ thread }}”`
          : gt`Give “${{ thread }}” a pairing code for “${{ label }}”`;
  return (
    <WaitingRow
      place={place}
      icon={ICONS[kind]}
      title={title}
      project={entry.project}
      until={
        kind === "question" ? (
          gt`Until then that thread is stopped`
        ) : (
          <T>
            Until then{" "}
            <Var>
              <RowLink onClick={() => openThread(threadRef)}>{thread}</RowLink>
            </Var>{" "}
            is stopped
          </T>
        )
      }
      button={
        kind === "question" ? (
          <Button size="sm" variant="outline" onClick={() => openThread(threadRef)}>
            <T>Open thread</T>
          </Button>
        ) : (
          <Button
            size="sm"
            variant="outline"
            aria-expanded={opened}
            onClick={() => setOpened((current) => !current)}
          >
            {opened ? (
              <T>Hide</T>
            ) : kind === "approval" ? (
              <T context="verb, opens a request to read it">Review</T>
            ) : (
              <T context="verb, opens the box for an answer">Answer</T>
            )}
          </Button>
        )
      }
    >
      {opened ? (
        <div className="mt-1.5">
          <PromptMirrorAnswer answer={{ threadRef, kind, promptId }} />
        </div>
      ) : null}
    </WaitingRow>
  );
}
