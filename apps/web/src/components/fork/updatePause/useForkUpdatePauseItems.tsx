/**
 * Fork (issue 886 S14): the banner above the composer while the open thread's machine pauses its
 * agents for an update. The machine pushes the pause, and the banner goes with it. Over the restart
 * the last word stands until the machine is back and says what is true then.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import {
  createUpdatePauseAtoms,
  endUpdatePauseResult,
  messageWaitsForUpdate,
  updatePauseNotice,
} from "@t3tools/client-runtime/fork/update-pause";
import { squashAtomCommandFailure } from "@t3tools/client-runtime/state/runtime";
import { AuthEnvironmentMaintainScope } from "@t3tools/contracts/auth";
import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { type ScopedThreadRef } from "@t3tools/contracts/environment";
import { type UpdatePause } from "@t3tools/contracts/rpc";
import { HourglassIcon } from "lucide-react";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import * as Atom from "effect/reactivity/Atom";

import { connectionAtomRuntime } from "../../../connection/runtime";
import { useEnvironmentStateHeldFor } from "../../../hooks/useEnvironmentDisconnectDelay";
import { useQuietThreadProjection } from "../../../state/entities";
import { useEnvironmentConnected, useEnvironmentLabel } from "../../../state/environments";
import { useEnvironmentScope } from "../../../state/session";
import { useAtomCommand } from "../../../state/use-atom-command";
import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";
import { Button } from "../../ui/button";
import { toastManager } from "../../ui/toast";

const updatePauseAtoms = createUpdatePauseAtoms(connectionAtomRuntime);

/** A machine away longer than this did not just restart: its "reconnecting" banner says the rest. */
const RESTART_SHOWN_MS = 5 * 60_000;

const NONE: ReadonlyArray<ComposerBannerStackItem> = [];
const NO_PAUSE_ATOM = Atom.make(AsyncResult.success<UpdatePause | null>(null));

/** The machine's update pause, and whether it is away for the restart that pause announced. */
export function useUpdatePause(environmentId: EnvironmentId | null): {
  readonly pause: UpdatePause;
  readonly restarting: boolean;
} | null {
  const pause = useAtomValue(
    environmentId === null ? NO_PAUSE_ATOM : updatePauseAtoms.pause({ environmentId, input: {} }),
    (result) => (AsyncResult.isSuccess(result) ? result.value : null),
  );
  const connected = useEnvironmentConnected(environmentId);
  const awayTooLong = useEnvironmentStateHeldFor(
    pause === null || connected ? null : environmentId,
    RESTART_SHOWN_MS,
  );
  if (pause === null || (!connected && (pause.phase === "pausing" || awayTooLong))) return null;
  return { pause, restarting: !connected };
}

export function useForkUpdatePauseItems(
  threadRef: ScopedThreadRef | null,
): ReadonlyArray<ComposerBannerStackItem> {
  const environmentId = threadRef?.environmentId ?? null;
  const shown = useUpdatePause(environmentId);
  const machine = useEnvironmentLabel(environmentId);
  const canManage = useEnvironmentScope(environmentId, AuthEnvironmentMaintainScope);
  const runs = useQuietThreadProjection(shown === null ? null : threadRef)?.projection.runs;
  const endPause = useAtomCommand(updatePauseAtoms.end, { reportFailure: false });
  if (shown === null || environmentId === null) return NONE;
  const { pause, restarting } = shown;
  const notice = updatePauseNotice({
    pause,
    machine: machine ?? "This machine",
    restarting,
    messageWaits: runs !== undefined && messageWaitsForUpdate(runs, pause),
  });
  const notNow = async () => {
    const result = await endPause({ environmentId, input: { raisedAt: pause.raisedAt } });
    if (result._tag === "Success") {
      const said = endUpdatePauseResult(result.value);
      if (said !== null) toastManager.add(said);
      return;
    }
    const cause = squashAtomCommandFailure(result);
    toastManager.add({
      type: "error",
      title: "The update could not be stopped",
      ...(cause instanceof Error && cause.message !== "" ? { description: cause.message } : {}),
    });
  };
  return [
    {
      id: "fork-update-pause",
      variant: "info",
      group: "environment",
      icon: <HourglassIcon />,
      title: notice.title,
      children: (
        <div
          role="status"
          className="grid gap-0.5 ms-1 ps-(--composer-banner-icon-column) pe-2 pb-1 text-muted-foreground wrap-anywhere"
        >
          {notice.lines.map((line) => (
            <p key={line}>{line}</p>
          ))}
        </div>
      ),
      ...(canManage
        ? {
            actions: (
              <Button
                size="xs"
                variant="ghost"
                disabled={!notice.canEnd}
                onClick={() => void notNow()}
              >
                Not now
              </Button>
            ),
          }
        : {}),
    },
  ];
}
