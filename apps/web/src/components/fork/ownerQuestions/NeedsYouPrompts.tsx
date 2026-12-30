/** Open requests from connected machines. Each answer goes to the machine that asked. */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId, PromptIndex } from "@t3tools/contracts";
import { useNavigate } from "@tanstack/react-router";
import { KeyRoundIcon, ShieldQuestionIcon, HandIcon } from "lucide-react";

import { Button } from "~/components/ui/button";
import {
  useEnvironments,
  usePrimaryEnvironmentId,
  useConnectedEnvironmentIds,
} from "~/state/environments";
import { buildThreadRouteParams } from "~/threadRoutes";

import { watchOwnerMachines } from "../ownerViews/ownerViewsApi";
import { ownerViewCache } from "../ownerViews/ownerViewCache.logic";
import { PromptMirrorAnswer } from "../promptMirror/PromptMirrorAnswer";
import { answerHere } from "../promptMirror/promptMirrorAnswer.logic";
import { readPromptIndex } from "../promptMirror/promptMirrorApi";
import { promptIndexShownWhere, promptMirrorEntryTitle } from "../promptMirror/promptMirrorItems";
import { combinePrompts } from "./needsYou.logic";
import { StepInstructions } from "./StepInstructions";
import { NEEDS_YOU_ROW, NEEDS_YOU_ROW_TEXT } from "./needsYouRow";

const EMPTY = { entries: [], loading: true } as const;

const prompts = ownerViewCache(async (environmentId, { signal }) => {
  const result = await readPromptIndex({ environmentId, signal });
  return result.type === "read" ? result.index : null;
}, watchOwnerMachines);

export function refreshPromptIndex(ids: ReadonlyArray<EnvironmentId>) {
  for (const id of ids) void prompts.refresh(id);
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
              label: environments.find((e) => e.environmentId === id)?.label ?? "another machine",
              index,
            },
          ];
    }),
  );
  return { ...index, loading: ids.some((id) => !rows.has(id)) };
}

export function NeedsYouPrompts({ index }: { readonly index: PromptIndex }) {
  const navigate = useNavigate();
  const connected = useConnectedEnvironmentIds();
  const primary = usePrimaryEnvironmentId();
  const shown = index.entries.filter(
    ({ entry }) =>
      !(entry.kind === "step" && entry.machine === null) &&
      (!entry.machine || connected.includes(entry.machine.environmentId)),
  );
  if ((shown.length === 0 && !index.unavailable) || primary === null) return null;
  return (
    <section aria-label="Prompts waiting in threads" className="flex flex-col gap-1">
      <h2 className="px-3 text-xs font-medium text-muted-foreground">Prompts waiting in threads</h2>
      {index.unavailable ? (
        <p className="px-3 text-xs text-muted-foreground">
          Some requests can’t be checked or answered right now.
        </p>
      ) : null}
      {shown.map((row) => {
        const { entry, reading } = row;
        const answer = answerHere(
          entry,
          { environmentId: primary, threadId: entry.childThreadId },
          connected,
        );
        const secret = entry.kind === "secret" || entry.kind === "pairing";
        const Icon = entry.kind === "step" ? HandIcon : secret ? KeyRoundIcon : ShieldQuestionIcon;
        return (
          <div
            key={`${entry.machine?.environmentId ?? ""}\u0000${entry.childThreadId}\u0000${entry.promptId ?? ""}`}
            className={NEEDS_YOU_ROW}
          >
            <Icon className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
            <div className={`${NEEDS_YOU_ROW_TEXT} gap-1`}>
              <p className="text-sm">
                {entry.kind === "step" ? entry.label : promptMirrorEntryTitle(entry)}
              </p>
              {entry.kind === "step" ? (
                <StepInstructions link={entry.link} code={entry.code} />
              ) : null}
              {entry.why ? <p className="text-xs text-muted-foreground">{entry.why}</p> : null}
              <p className="text-xs text-muted-foreground">{promptIndexShownWhere(row)}</p>
              {answer === null ? null : <PromptMirrorAnswer answer={answer} />}
            </div>
            {reading === null || reading.title === null ? null : (
              <Button
                size="sm"
                variant="outline"
                onClick={() =>
                  void navigate({
                    to: "/$environmentId/$threadId",
                    params: buildThreadRouteParams({
                      environmentId: reading.environmentId,
                      threadId: reading.threadId,
                    }),
                  })
                }
              >
                Open thread
              </Button>
            )}
          </div>
        );
      })}
    </section>
  );
}
