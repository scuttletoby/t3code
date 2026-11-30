/**
 * Fork: the "Waiting on you" page's steps only a person at a machine can take (an OS dialog, say),
 * recorded by agents with `needs_you_step`. Each row says "Needs you at <machine>", the step, and
 * has Done; needsYouSteps.logic.ts decides the rows.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { MonitorSmartphoneIcon } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "~/components/ui/button";
import { useEnvironments, usePrimaryEnvironmentId } from "~/state/environments";

import { markNeedsYouStepDone, readNeedsYouSteps } from "./needsYouStepsApi";
import {
  type NeedsYouStepsLoad,
  type NeedsYouStepsView,
  needsYouStepsView,
} from "./needsYouSteps.logic";

/** How often the page reads the steps again while it is open. */
const READ_EVERY_MS = 30_000;

/** The primary machine's steps as the page shows them, and a Done for one. */
export function useNeedsYouSteps(): {
  readonly view: NeedsYouStepsView;
  readonly done: (id: string) => Promise<void>;
  readonly pressing: ReadonlySet<string>;
  readonly doneError: string | null;
} {
  const primaryId = usePrimaryEnvironmentId();
  const { environments } = useEnvironments();
  const machine =
    environments.find((environment) => environment.environmentId === primaryId)?.label ??
    "this app's machine";
  const [load, setLoad] = useState<NeedsYouStepsLoad>({ type: "loading" });
  const [doneHere, setDoneHere] = useState<ReadonlySet<string>>(() => new Set());
  const [pressing, setPressing] = useState<ReadonlySet<string>>(() => new Set());
  const [doneError, setDoneError] = useState<string | null>(null);

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- reads the server's open steps when the page opens and every 30 s while it is open
  useEffect(() => {
    if (primaryId === null) return;
    const controller = new AbortController();
    const read = () => {
      void readNeedsYouSteps({ signal: controller.signal }).then((answer) => {
        if (controller.signal.aborted) return;
        setLoad({ type: "loaded", answer });
        // A fresh read is the truth: nothing pressed before it needs hiding any more.
        setDoneHere(new Set());
      });
    };
    read();
    const timer = window.setInterval(read, READ_EVERY_MS);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [primaryId]);

  const stopPressing = (id: string) =>
    setPressing((current) => {
      const next = new Set(current);
      next.delete(id);
      return next;
    });

  const done = async (id: string) => {
    setDoneError(null);
    setPressing((current) => new Set(current).add(id));
    // done, already and unknown all mean the step no longer waits; unreadable shows on the read.
    const saved = await markNeedsYouStepDone(id).then(
      () => true,
      (error: unknown) => {
        setDoneError(error instanceof Error ? error.message : String(error));
        return false;
      },
    );
    if (saved) setDoneHere((current) => new Set(current).add(id));
    stopPressing(id);
    // Read again at once: the rows then show what the server holds.
    const answer = await readNeedsYouSteps();
    setLoad({ type: "loaded", answer });
    setDoneHere(new Set());
  };

  return { view: needsYouStepsView(load, machine, doneHere), done, pressing, doneError };
}

export function NeedsYouSteps({ steps }: { readonly steps: ReturnType<typeof useNeedsYouSteps> }) {
  const { view, done, pressing, doneError } = steps;
  if (view.rows.length === 0 && view.problem === null) return null;
  return (
    <section aria-label="Steps that need you at a machine" className="flex flex-col gap-1">
      {view.rows.length > 0 ? (
        <h2 className="px-3 text-xs font-medium text-muted-foreground">Needs you at a machine</h2>
      ) : null}
      {view.rows.map((row) => (
        <div
          key={row.id}
          className="flex items-start gap-3 rounded-md px-3 py-2 hover:bg-accent/40"
        >
          <MonitorSmartphoneIcon className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          <div className="flex min-w-0 flex-1 flex-col gap-0.5">
            <p className="text-sm">{row.title}</p>
            <p className="text-sm break-words">{row.step}</p>
            {row.detail ? <p className="text-xs text-muted-foreground">{row.detail}</p> : null}
          </div>
          <Button
            size="sm"
            variant="outline"
            disabled={pressing.has(row.id)}
            onClick={() => void done(row.id)}
          >
            Done
          </Button>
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
