import type { ProtectedOutcome } from "@t3tools/contracts";
import { protectedWordCopy } from "@t3tools/shared/forkProtectedCopy";
import { T, useGT, useMessages } from "gt-react";
import { useState } from "react";

import {
  AlertDialog,
  AlertDialogClose,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogPopup,
  AlertDialogTitle,
} from "../../ui/alert-dialog";
import { Button } from "../../ui/button";
import { Spinner } from "../../ui/spinner";

/** Asks before the protection goes, and once more when files of Free time would go with it. */
export function UndoProtectionDialog({
  machine,
  undo,
  onClose,
}: {
  readonly machine: string | undefined;
  readonly undo: (deleteFreeTimeFiles: boolean) => Promise<ProtectedOutcome | undefined>;
  readonly onClose: () => void;
}) {
  return (
    <AlertDialog
      open={machine !== undefined}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      {machine === undefined ? null : (
        <UndoProtectionPopup machine={machine} undo={undo} onClose={onClose} />
      )}
    </AlertDialog>
  );
}

function UndoProtectionPopup({
  machine,
  undo,
  onClose,
}: {
  readonly machine: string;
  readonly undo: (deleteFreeTimeFiles: boolean) => Promise<ProtectedOutcome | undefined>;
  readonly onClose: () => void;
}) {
  const gt = useGT();
  const m = useMessages();
  const [busy, setBusy] = useState(false);
  const [files, setFiles] = useState<{ count: number; folder: string } | undefined>(undefined);
  const confirm = async () => {
    setBusy(true);
    const outcome = await undo(files !== undefined);
    setBusy(false);
    if (outcome?.result === "undo-questions") {
      setFiles({ count: outcome.freeTimeFiles, folder: outcome.folder });
    } else onClose();
  };
  return (
    <AlertDialogPopup>
      <AlertDialogHeader>
        <AlertDialogTitle>{gt`Take the protection off ${{ machine }}?`}</AlertDialogTitle>
        <AlertDialogDescription>{protectedWordCopy("undo-about", m)}</AlertDialogDescription>
        {files === undefined ? null : (
          <p className="wrap-anywhere text-sm font-medium text-foreground" role="alert">
            {protectedWordCopy("undo-files", m, {
              count: String(files.count),
              folder: files.folder,
            })}
          </p>
        )}
      </AlertDialogHeader>
      <AlertDialogFooter>
        <AlertDialogClose disabled={busy} render={<Button variant="outline" disabled={busy} />}>
          <T>Cancel</T>
        </AlertDialogClose>
        <Button variant="destructive" disabled={busy} onClick={() => void confirm()}>
          {busy ? <Spinner size="sm" /> : null}
          {files === undefined
            ? protectedWordCopy("button-undo", m)
            : gt`Undo and delete the files`}
        </Button>
      </AlertDialogFooter>
    </AlertDialogPopup>
  );
}
