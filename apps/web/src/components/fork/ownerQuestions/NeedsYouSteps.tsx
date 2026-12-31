/**
 * Fork: the "Waiting on you" page's steps only a person at a machine can take (an OS dialog, say),
 * recorded by agents with `needs_you_step`. Each row says "Needs you at <machine>", the step, and
 * has Done; needsYouSteps.logic.ts decides the rows.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId } from "@t3tools/contracts";
import { useNavigate } from "@tanstack/react-router";
import { MonitorSmartphoneIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "~/components/ui/button";
import {
  useConnectedEnvironmentIds,
  useEnvironments,
  usePrimaryEnvironmentId,
} from "~/state/environments";
import { buildThreadRouteParams } from "~/threadRoutes";

import { watchStepSource } from "../ownerViews/ownerViewsApi";
import { ownerViewCache } from "../ownerViews/ownerViewCache.logic";
import { markNeedsYouStepDone, readNeedsYouSteps } from "./needsYouStepsApi";
import { doneNotSaved, type NeedsYouStepsView, needsYouStepsView } from "./needsYouSteps.logic";
import { StepInstructions } from "./StepInstructions";
import { NEEDS_YOU_ROW, NEEDS_YOU_ROW_TEXT } from "./needsYouRow";

/** How often the page reads the steps again while it is open. */
const READ_EVERY_MS = 30_000;
const steps = ownerViewCache(readNeedsYouSteps, watchStepSource);

/** The primary machine's steps as the page shows them, a Done for one, and a read now. */
export function useNeedsYouSteps(): {
  /** The machine whose steps these are; `null` while no machine is connected. */
  readonly environmentId: EnvironmentId | null;
  readonly view: NeedsYouStepsView;
  readonly done: (id: string) => Promise<void>;
  readonly refresh: () => void;
  readonly pressing: ReadonlySet<string>;
  readonly doneError: string | null;
} {
  const primaryId = usePrimaryEnvironmentId();
  const { environments } = useEnvironments();
  // A read before the connection is up fails, and would show as a problem until the next one.
  const connected = useConnectedEnvironmentIds().includes(primaryId as EnvironmentId);
  const machine =
    environments.find((environment) => environment.environmentId === primaryId)?.label ??
    "this app's machine";
  const source = connected ? primaryId : null;
  const answers = steps.useRows(source ? [source] : [], READ_EVERY_MS);
  const answer = source ? answers.get(source) : primaryId ? null : undefined;
  const [pressing, setPressing] = useState<ReadonlySet<string>>(() => new Set());
  const [doneError, setDoneError] = useState<string | null>(null);
  const [lastSource, setLastSource] = useState(source);
  if (lastSource !== source) {
    setLastSource(source);
    setPressing(new Set());
    setDoneError(null);
  }
  const read = () => {
    if (primaryId && connected) void steps.refresh(primaryId);
  };

  const stopPressing = (id: string) =>
    setPressing((current) => {
      const next = new Set(current);
      next.delete(id);
      return next;
    });

  const done = async (id: string) => {
    if (!source) return;
    const connection = steps.connection(source);
    if (!connection) return;
    setDoneError(null);
    setPressing((current) => new Set(current).add(id));
    const notSaved = await markNeedsYouStepDone(source, id).then(doneNotSaved, (error: unknown) =>
      error instanceof Error ? error.message : String(error),
    );
    // A reply from a previous connection cannot change even a same-id replacement.
    if (steps.connection(source) !== connection) return;
    if (notSaved === null) {
      steps.saved(source, (current) =>
        current?.state === "read"
          ? { ...current, steps: current.steps.filter((step) => step.id !== id) }
          : current,
      );
    } else {
      setDoneError(notSaved);
      read();
    }
    stopPressing(id);
  };

  return {
    environmentId: primaryId,
    view: needsYouStepsView(
      // Rows read before the connection dropped may be stale; before the first read, nothing is known.
      answer === undefined ? { type: "loading" } : { type: "loaded", answer },
      machine,
    ),
    done,
    refresh: read,
    pressing,
    doneError,
  };
}

export function NeedsYouSteps({ steps }: { readonly steps: ReturnType<typeof useNeedsYouSteps> }) {
  const { environmentId, view, done, pressing, doneError } = steps;
  const navigate = useNavigate();
  if (view.rows.length === 0 && view.problem === null) return null;
  return (
    <section aria-label="Steps that need you at a machine" className="flex flex-col gap-1">
      {view.rows.length > 0 ? (
        <h2 className="px-3 text-xs font-medium text-muted-foreground">Needs you at a machine</h2>
      ) : null}
      {view.rows.map((row) => (
        <div key={row.id} className={NEEDS_YOU_ROW}>
          <MonitorSmartphoneIcon className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          <div className={`${NEEDS_YOU_ROW_TEXT} gap-0.5`}>
            <p className="text-sm font-medium wrap-anywhere">{row.step}</p>
            <p className="text-xs text-muted-foreground">{row.title}</p>
            <StepInstructions link={row.link} code={row.code} />
            {row.detail ? <p className="text-xs text-muted-foreground">{row.detail}</p> : null}
          </div>
          <div className="flex shrink-0 flex-wrap justify-end gap-1.5">
            {environmentId === null ? null : (
              <Button
                size="sm"
                variant="outline"
                onClick={() =>
                  void navigate({
                    to: "/$environmentId/$threadId",
                    params: buildThreadRouteParams({ environmentId, threadId: row.threadId }),
                  })
                }
              >
                Open its thread
              </Button>
            )}
            <Button
              size="sm"
              variant="outline"
              disabled={pressing.has(row.id)}
              onClick={() => void done(row.id)}
            >
              Done
            </Button>
          </div>
        </div>
      ))}
      {view.problem ? (
        <p className="px-3 py-1 text-xs text-muted-foreground">{view.problem}</p>
      ) : null}
      {doneError ? (
        <p className="px-3 py-1 text-xs text-muted-foreground">Done was not saved: {doneError}</p>
      ) : null}
    </section>
  );
}
