import type { ProtectedDevice, ProtectedDeviceAnswer } from "@t3tools/contracts";
import { deviceRefused, sendReason } from "@t3tools/shared/forkProtected";
import { protectedReasonCopy, protectedWordCopy } from "@t3tools/shared/forkProtectedCopy";
import { useMessages } from "gt-react";
import { useState } from "react";

import {
  AlertDialog,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogPopup,
  AlertDialogTitle,
} from "../../ui/alert-dialog";
import { Button } from "../../ui/button";
import { useProtectedReading } from "./useProtectedReading";

const ANSWERS = ["no", "own-network", "allow"] as const;

/** The devices of this person. Each one needs its own click, and a computer with agents gets none. */
export function ProtectedDevices({
  devices,
  answers,
  onAnswer,
}: {
  readonly devices: ReadonlyArray<ProtectedDevice>;
  readonly answers: ReadonlyMap<string, ProtectedDeviceAnswer>;
  readonly onAnswer: (deviceId: string, answer: ProtectedDeviceAnswer) => void;
}) {
  const m = useMessages();
  const read = useProtectedReading(0);
  const [asked, setAsked] = useState<ProtectedDevice | undefined>(undefined);
  return (
    <>
      <ul className="divide-y divide-border rounded-lg border border-border">
        {devices.map((device) => {
          const refused = deviceRefused(device);
          const answer = answers.get(device.id);
          return (
            <li key={device.id} className="flex items-center justify-between gap-3 px-3 py-2.5">
              <div className="min-w-0">
                <p className="wrap-anywhere text-sm text-foreground">{device.name}</p>
                {refused ? (
                  <p className="text-xs text-muted-foreground">
                    {protectedReasonCopy(sendReason({ key: "device-with-agents" }), m, read)}
                  </p>
                ) : device.kind === "browser" ? (
                  <p className="text-xs text-muted-foreground">
                    {protectedWordCopy("browser-agents", m)}
                  </p>
                ) : null}
              </div>
              {refused ? null : (
                <Button size="xs" variant="outline" onClick={() => setAsked(device)}>
                  {protectedWordCopy(answer === undefined ? "button-allow" : `chosen-${answer}`, m)}
                </Button>
              )}
            </li>
          );
        })}
      </ul>
      <AlertDialog
        open={asked !== undefined}
        onOpenChange={(open) => {
          if (!open) setAsked(undefined);
        }}
      >
        {asked === undefined ? null : (
          <AlertDialogPopup>
            <AlertDialogHeader>
              <AlertDialogTitle>{protectedWordCopy("ask-device", m)}</AlertDialogTitle>
              <AlertDialogDescription>
                {protectedWordCopy("ask-device-about", m)}
              </AlertDialogDescription>
              <p className="wrap-anywhere text-sm font-medium text-foreground">{asked.name}</p>
            </AlertDialogHeader>
            <AlertDialogFooter>
              {ANSWERS.map((answer) => (
                <Button
                  key={answer}
                  variant={answer === "allow" ? "default" : "outline"}
                  onClick={() => {
                    onAnswer(asked.id, answer);
                    setAsked(undefined);
                  }}
                >
                  {protectedWordCopy(`button-${answer}`, m)}
                </Button>
              ))}
            </AlertDialogFooter>
          </AlertDialogPopup>
        )}
      </AlertDialog>
    </>
  );
}
