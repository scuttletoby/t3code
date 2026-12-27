/**
 * Fork: what choosing Nightly shows. The fork has one update track, and upstream's switch would offer
 * stock T3 Code's Nightly, then look for it among the fork's releases and stop updating the app.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { forkDownloadUrl } from "../../../lib/forkReleases";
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

/** Whether this build has only the fork's own track. */
export const forkHasOneTrack = forkDownloadUrl() !== null;

export function ForkOneTrackDialog({ onClose }: { readonly onClose: () => void }) {
  return (
    <AlertDialog open onOpenChange={(open) => !open && onClose()}>
      <AlertDialogPopup>
        <AlertDialogHeader>
          <AlertDialogTitle>This build has one update track</AlertDialogTitle>
          <AlertDialogDescription>
            You already get every new version of this fork on it. Nightly belongs to stock T3 Code,
            so nothing was changed.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogClose render={<Button variant="outline" />}>Close</AlertDialogClose>
        </AlertDialogFooter>
      </AlertDialogPopup>
    </AlertDialog>
  );
}
