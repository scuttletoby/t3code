/**
 * Fork (issue 2828): what the app says when an update found nothing newer for its machine. A normal
 * result, so callers count the machine as done; upstream's toast would say its app relaunched.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this fork add-on is English only; upstream's translation catalogs hold no fork keys. */
import { nothingNewerText, type ServerSelfUpdateResult } from "@t3tools/contracts";

import type { ServerUpdateOutcome, ServerUpdateTarget } from "../../ServerUpdateAction";
import { toastManager } from "../../ui/toast";

export { isNothingNewer } from "@t3tools/contracts";

export type NothingNewerOutcome = ServerUpdateOutcome & { readonly nothingNewer: true };

export function sayNothingNewer(
  target: Pick<ServerUpdateTarget, "serverLabel">,
  result: ServerSelfUpdateResult,
  quiet: boolean,
): NothingNewerOutcome {
  if (!quiet) {
    toastManager.add({
      type: "info",
      title: `${target.serverLabel} is up to date`,
      description: nothingNewerText(result),
    });
  }
  return { status: "updated", nothingNewer: true };
}
