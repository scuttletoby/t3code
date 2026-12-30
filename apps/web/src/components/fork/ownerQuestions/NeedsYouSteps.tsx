/**
 * Fork: the "Waiting on you" page's steps only a person at a machine can take (an OS dialog, say),
 * recorded by agents with `needs_you_step`. Each row says "Needs you at <machine>", the step, and
 * has Done; needsYouSteps.logic.ts decides the rows.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId } from "@t3tools/contracts";
import { useNavigate } from "@tanstack/react-router";
import { MonitorSmartphoneIcon } from "lucide-react";
import { useEffect, useEffectEvent, useRef, useState } from "react";

import { Button } from "~/components/ui/button";
import {
  useConnectedEnvironmentIds,
  useEnvironments,
  usePrimaryEnvironmentId,
} from "~/state/environments";
import { buildThreadRouteParams } from "~/threadRoutes";

import { markNeedsYouStepDone, readNeedsYouSteps } from "./needsYouStepsApi";
import {
  doneNotSaved,
  initialNeedsYouStepsState,
  type NeedsYouStepsState,
  type NeedsYouStepsView,
  needsYouStepsView,
  stepDoneSaved,
  stepsReadArrived,
} from "./needsYouSteps.logic";
import { StepInstructions } from "./StepInstructions";
import { NEEDS_YOU_ROW, NEEDS_YOU_ROW_TEXT } from "./needsYouRow";

/** How often the page reads the steps again while it is open. */
const READ_EVERY_MS = 30_000;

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
  const [state, setState] = useState<NeedsYouStepsState>(initialNeedsYouStepsState);
  const [pressing, setPressing] = useState<ReadonlySet<string>>(() => new Set());
  const [doneError, setDoneError] = useState<string | null>(null);
  // A step ID belongs to one machine. Drop its rows and actions before rendering another
  // machine, including the same machine after a disconnect.
  const source = connected ? primaryId : null;
  const [lastSource, setLastSource] = useState(source);
  if (lastSource !== source) {
    setLastSource(source);
    setState(initialNeedsYouStepsState);
    setPressing(new Set());
    setDoneError(null);
  }
  // Reads and Dones take tickets from one counter (needsYouSteps.logic.ts), so a late read cannot
  // undo a Done; every read stops when the page closes.
  const tickets = useRef(0);
  const reads = useRef<AbortController | null>(null);

  const read = () => {
    const signal = reads.current?.signal;
    if (signal === undefined || signal.aborted) return;
    const ticket = ++tickets.current;
    if (primaryId === null) return;
    void readNeedsYouSteps(primaryId, { signal }).then((answer) => {
      if (signal.aborted) return;
      setState((current) => stepsReadArrived(current, ticket, answer));
    });
  };
  const readNow = useEffectEvent(read);

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- reads the server's open steps once it is connected and every 30 s while the page is open
  useEffect(() => {
    if (primaryId === null || !connected) return;
    const controller = new AbortController();
    reads.current = controller;
    readNow();
    const timer = window.setInterval(readNow, READ_EVERY_MS);
    return () => {
      controller.abort();
      reads.current = null;
      window.clearInterval(timer);
    };
  }, [primaryId, connected]);

  const stopPressing = (id: string) =>
    setPressing((current) => {
      const next = new Set(current);
      next.delete(id);
      return next;
    });

  const done = async (id: string) => {
    const signal = reads.current?.signal;
    if (!source || !signal || signal.aborted) return;
    setDoneError(null);
    setPressing((current) => new Set(current).add(id));
    const notSaved = await markNeedsYouStepDone(source, id).then(doneNotSaved, (error: unknown) =>
      error instanceof Error ? error.message : String(error),
    );
    // The write belongs to the old connection even if this machine is back already.
    if (signal.aborted) return;
    if (notSaved === null) {
      const ticket = ++tickets.current;
      setState((current) => stepDoneSaved(current, id, ticket));
    } else {
      setDoneError(notSaved);
    }
    stopPressing(id);
    // Read again at once: the rows then show what the server holds.
    read();
  };

  return {
    environmentId: primaryId,
    view: needsYouStepsView(
      // Rows read before the connection dropped may be stale; before the first read, nothing is known.
      connected || primaryId === null ? state.load : { type: "loaded", answer: null },
      machine,
      new Set(state.doneHere.keys()),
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
