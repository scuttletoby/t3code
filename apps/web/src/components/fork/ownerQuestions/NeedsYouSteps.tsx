/**
 * Fork: "Waiting on you" rows for steps only a person at a machine can take (an OS dialog, say),
 * recorded by agents with `needs_you_step` here or on a linked machine.
 */
import type { EnvironmentId, NeedsYouStep } from "@t3tools/contracts";
import { T, useGT, Var } from "gt-react";
import { HandIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "~/components/ui/button";
import {
  useConnectedEnvironmentIds,
  useEnvironment,
  usePrimaryEnvironmentId,
} from "~/state/environments";

import { watchStepSource } from "../ownerViews/ownerViewsApi";
import { ownerViewCache } from "../ownerViews/ownerViewCache.logic";
import { markNeedsYouStepDone, readNeedsYouSteps } from "./needsYouStepsApi";
import { doneSaved, type NeedsYouStepsView, needsYouStepsView } from "./needsYouSteps.logic";
import { StepInstructions } from "./StepInstructions";
import type { WaitingPlace } from "./waitingList.logic";
import { RowLink, useOpenThread, WaitingRow } from "./WaitingRow";

/** How often the steps are read again while they show. */
const READ_EVERY_MS = 30_000;
const steps = ownerViewCache(readNeedsYouSteps, watchStepSource);

export const refreshNeedsYouSteps = (id: EnvironmentId) => void steps.refresh(id);

/** A step done here leaves at once, on the connection it was read over. */
function stepLeft(environmentId: EnvironmentId, id: string) {
  steps.saved(environmentId, (current) =>
    current.state === "read"
      ? { ...current, steps: current.steps.filter((step) => step.id !== id) }
      : current,
  );
}

/** The steps of this app's own machine. */
export function useNeedsYouSteps(): NeedsYouStepsView & {
  readonly environmentId: EnvironmentId | null;
} {
  const environmentId = usePrimaryEnvironmentId();
  // A read before the connection is up fails, and would show as a problem until the next one.
  const connected = useConnectedEnvironmentIds().includes(environmentId as EnvironmentId);
  const source = connected ? environmentId : null;
  const answers = steps.useRows(source ? [source] : [], READ_EVERY_MS);
  return {
    environmentId,
    ...needsYouStepsView(source ? answers.get(source) : environmentId ? null : undefined),
  };
}

export interface StepToDo extends Pick<NeedsYouStep, "id" | "step" | "link" | "code" | "why"> {
  readonly environmentId: EnvironmentId;
  readonly threadId: NeedsYouStep["threadId"];
  readonly threadTitle: string | null;
  readonly project?: string | undefined;
}

export function StepRow({
  place,
  step,
  onDone,
}: {
  readonly place: WaitingPlace;
  readonly step: StepToDo;
  /** Takes a saved step off the list it came from; this app's own steps when left out. */
  readonly onDone?: (environmentId: EnvironmentId, id: string) => void;
}) {
  const gt = useGT();
  const openThread = useOpenThread();
  const { environmentId, id, threadId } = step;
  const machine = useEnvironment(environmentId)?.label.trim();
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const done = async () => {
    setSaving(true);
    setProblem(null);
    const failed = await markNeedsYouStepDone(environmentId, id).then(
      (answer) =>
        doneSaved(answer) ? null : gt`That machine could not read or write its list of steps.`,
      (error: unknown) => (error instanceof Error ? error.message : String(error)),
    );
    setSaving(false);
    setProblem(failed);
    if (failed === null) (onDone ?? stepLeft)(environmentId, id);
    else if (!onDone) refreshNeedsYouSteps(environmentId);
  };
  return (
    <WaitingRow
      place={place}
      icon={HandIcon}
      title={machine ? gt`On ${{ machine }}: ${{ step: step.step }}` : step.step}
      project={step.project}
      until={
        step.threadTitle === null ? null : (
          <T>
            Until then{" "}
            <Var>
              <RowLink onClick={() => openThread({ environmentId, threadId })}>
                {step.threadTitle}
              </RowLink>
            </Var>{" "}
            waits
          </T>
        )
      }
      button={
        <Button size="sm" variant="outline" disabled={saving} onClick={() => void done()}>
          <T context="button: a person did this step">Done</T>
        </Button>
      }
    >
      {step.why ? <p className="text-xs text-muted-foreground wrap-anywhere">{step.why}</p> : null}
      <StepInstructions link={step.link} code={step.code} />
      {problem ? (
        <p role="alert" className="text-xs text-destructive">
          {gt`Not saved: ${{ problem }}`}
        </p>
      ) : null}
    </WaitingRow>
  );
}
