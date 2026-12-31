/**
 * Fork (issue 884): Drain and Undrain for the one selected machine. A drained machine takes no new
 * work (placement sends it elsewhere) and says when every thread is at a safe point, so it may go.
 * Guide: docs/fork/README.md, "Machine drain route".
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId } from "@t3tools/contracts";
import { useEffect, useState } from "react";

import { useLinkedEnvironments } from "../../../state/peerLinks";
import { pressMachineDrain, readMachineDrain } from "../../fork/machineDrain/machineDrainApi";
import {
  type MachineDrainRead,
  machineDrainPressText,
  machineDrainRowView,
} from "../../fork/machineDrain/machineDrain.logic";
import { Button } from "../../ui/button";
import { toastManager } from "../../ui/toast";
import { useSettingsScope } from "../SettingsScopeContext";
import { useIncludeRow } from "./subjects/selection";
import { SettingsRow } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";

const READ_EVERY_MS = 10_000;
const LEAD =
  "Stop new work on this computer before you shut it down or need it for yourself. New work waits here or goes to a linked computer until you press Undrain. Sleep does this by itself and waking ends it; a drain from here stays.";

export function MachineDrainRow() {
  const searchableSetting = useSearchableSetting();
  const { targets } = useSettingsScope();
  if (!useIncludeRow("machine-drain")) return null;
  const environmentId = targets.length === 1 ? (targets[0]!.environmentId as EnvironmentId) : null;
  if (environmentId === null) {
    return (
      <SettingsRow
        {...searchableSetting("machine-drain")}
        description={`${LEAD} Select one environment to drain it.`}
      />
    );
  }
  return <MachineDrainControls key={environmentId} environmentId={environmentId} />;
}

function MachineDrainControls({ environmentId }: { readonly environmentId: EnvironmentId }) {
  const searchableSetting = useSearchableSetting();
  const linked = useLinkedEnvironments(environmentId);
  const [read, setRead] = useState<MachineDrainRead>(undefined);
  const [pressing, setPressing] = useState(false);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- reads the machine's drain when shown and every 10 s while shown, so the row says when its threads reach a safe point
  useEffect(() => {
    const reading = new AbortController();
    const readNow = () => {
      void readMachineDrain(environmentId, { signal: reading.signal }).then((answer) => {
        if (!reading.signal.aborted) setRead(answer);
      });
    };
    readNow();
    const timer = window.setInterval(readNow, READ_EVERY_MS);
    return () => {
      reading.abort();
      window.clearInterval(timer);
    };
  }, [environmentId]);

  const view = machineDrainRowView(read, linked.size);
  if (view === null) return null;
  const press = async (act: "drain" | "undrain") => {
    setPressing(true);
    const notice = await pressMachineDrain(environmentId, act).then(
      (answer) => machineDrainPressText(answer),
      (error) => `Not sent: ${error instanceof Error ? error.message : String(error)}`,
    );
    if (notice !== null) toastManager.add({ type: "info", title: notice });
    setRead(await readMachineDrain(environmentId));
    setPressing(false);
  };

  return (
    <SettingsRow
      {...searchableSetting("machine-drain")}
      description={`${LEAD} ${view.text}`}
      control={
        view.press === null ? null : (
          <Button
            size="sm"
            variant="outline"
            disabled={pressing}
            onClick={() => void press(view.press!)}
          >
            {view.press === "drain" ? "Drain" : "Undrain"}
          </Button>
        )
      }
    />
  );
}
