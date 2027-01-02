import type { ProtectedOutcome } from "@t3tools/contracts";
import {
  type ProtectedButton,
  protectedButtons,
  protectedLine,
  type ProtectedMachineSeen,
} from "@t3tools/shared/forkProtected";
import { protectedWordCopy } from "@t3tools/shared/forkProtectedCopy";
import { useMessages } from "gt-react";
import { useState } from "react";

import { useNowSecond } from "../../../hooks/useNowSecond";
import { ITEM_ROW_CLASSNAME, ITEM_ROW_INNER_CLASSNAME } from "../../settings/itemRows";
import { SettingsSection } from "../../settings/settingsLayout";
import { Button } from "../../ui/button";
import { OutcomeText } from "./OutcomeText";
import { ProtectedLineIcon, ProtectedLineText } from "./ProtectedLineText";
import { UndoProtectionDialog } from "./UndoProtectionDialog";

export interface ProtectedMachineRow extends ProtectedMachineSeen {
  readonly id: string;
}

/** Undefined: the machine never said how it ended. */
export type ProtectedAct<Input extends ReadonlyArray<unknown>> = (
  ...input: Input
) => Promise<ProtectedOutcome | undefined>;

/**
 * One project, one line for each machine. The shield belongs to a machine's line; several copies
 * together only ever say on how many of them it is protected.
 */
export function ProtectedMachines({
  title,
  machines,
  setUp,
  repair,
  test,
  undo,
}: {
  readonly title: string;
  readonly machines: ReadonlyArray<ProtectedMachineRow>;
  /** Opens the questions: for a first setup and for one that was not finished. */
  readonly setUp: (machineId: string) => void;
  readonly repair: ProtectedAct<[machineId: string]>;
  readonly test: ProtectedAct<[machineId: string]>;
  readonly undo: ProtectedAct<[machineId: string, deleteFreeTimeFiles: boolean]>;
}) {
  const m = useMessages();
  const now = useNowSecond();
  const [running, setRunning] = useState<ReadonlySet<string>>(new Set());
  const [ended, setEnded] = useState<ReadonlyMap<string, ProtectedOutcome | undefined>>(new Map());
  const [undoing, setUndoing] = useState<string | undefined>(undefined);

  const run = async (id: string, act: () => Promise<ProtectedOutcome | undefined>) => {
    setRunning((ids) => new Set([...ids, id]));
    setEnded((all) => new Map([...all].filter(([one]) => one !== id)));
    const outcome = await act().catch(() => undefined);
    setRunning((ids) => new Set([...ids].filter((one) => one !== id)));
    // "Done" needs no words: the machine's own line says what is true now. Undo asks in its dialog.
    if (outcome?.result !== "done" && outcome?.result !== "undo-questions")
      setEnded((all) => new Map([...all, [id, outcome]]));
    return outcome;
  };
  const press = (id: string, button: ProtectedButton) => {
    switch (button) {
      case "protect-here":
      case "finish":
        return setUp(id);
      case "undo":
        return setUndoing(id);
      case "repair":
        return void run(id, () => repair(id));
      case "test-again":
        return void run(id, () => test(id));
    }
  };

  const lines = machines.map((machine) => ({
    machine,
    line: protectedLine(
      { ...machine, running: machine.running === true || running.has(machine.id) },
      now,
    ),
  }));
  const safe = lines.filter(({ line }) => line.state === "protected");
  const undoingMachine = machines.find(({ id }) => id === undoing);

  return (
    <SettingsSection title={title}>
      {lines.map(({ machine, line }) => (
        <div key={machine.id} className={ITEM_ROW_CLASSNAME}>
          <div className={ITEM_ROW_INNER_CLASSNAME}>
            <div className="flex min-w-0 flex-1 gap-2.5">
              <span className="flex h-5 shrink-0 items-center">
                <ProtectedLineIcon line={line} />
              </span>
              <div className="min-w-0 space-y-1">
                <p className="wrap-anywhere text-sm font-medium text-foreground">
                  {machine.machine}
                </p>
                <p className="wrap-anywhere text-xs text-muted-foreground" aria-live="polite">
                  <ProtectedLineText
                    machine={machine.machine}
                    line={line}
                    protectedOn={safe[0]?.machine.machine}
                    now={now}
                  />
                </p>
                {ended.has(machine.id) ? (
                  <p className="wrap-anywhere text-xs text-foreground" role="status">
                    <OutcomeText outcome={ended.get(machine.id)} now={now} />
                  </p>
                ) : null}
              </div>
            </div>
            <div className="flex shrink-0 flex-wrap items-center gap-2 ps-6.5 sm:ps-0">
              {protectedButtons(line).map((button, index) => (
                <Button
                  key={button}
                  size="xs"
                  variant={index === 0 && line.state !== "protected" ? "outline" : "ghost"}
                  onClick={() => press(machine.id, button)}
                >
                  {protectedWordCopy(`button-${button}`, m)}
                </Button>
              ))}
            </div>
          </div>
        </div>
      ))}
      {machines.length > 1 ? (
        <p className="px-3 py-2.5 text-xs text-muted-foreground sm:px-4">
          {protectedWordCopy("on-machines", m, {
            count: String(safe.length),
            total: String(machines.length),
          })}
        </p>
      ) : null}
      <UndoProtectionDialog
        machine={undoingMachine?.machine}
        undo={(deleteFreeTimeFiles) =>
          undoingMachine === undefined
            ? Promise.resolve(undefined)
            : run(undoingMachine.id, () => undo(undoingMachine.id, deleteFreeTimeFiles))
        }
        onClose={() => setUndoing(undefined)}
      />
    </SettingsSection>
  );
}
