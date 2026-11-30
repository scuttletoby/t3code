/**
 * Fork: the "Waiting on you" page's list of what waits on the owner on a
 * machine: each connected machine's signed-out provider, with the step and a button to its
 * provider settings. needsYou.logic.ts decides the rows.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { useNavigate } from "@tanstack/react-router";
import { KeyRoundIcon } from "lucide-react";

import { Button } from "~/components/ui/button";

import type { NeedsYouView } from "./needsYou.logic";

export function NeedsYouOnMachines({ view }: { readonly view: NeedsYouView }) {
  const navigate = useNavigate();
  if (view.signedOut.length === 0 && view.unread.length === 0) return null;
  return (
    <section aria-label="Needs you on a machine" className="flex flex-col gap-1">
      {view.signedOut.length > 0 ? (
        <h2 className="px-3 text-xs font-medium text-muted-foreground">Needs you on a machine</h2>
      ) : null}
      {view.signedOut.map((row) => (
        <div
          key={`${row.environmentId}\u0000${row.instanceId}`}
          className="flex items-start gap-3 rounded-md px-3 py-2 hover:bg-accent/40"
        >
          <KeyRoundIcon className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          <div className="flex min-w-0 flex-1 flex-col gap-0.5">
            <p className="text-sm">
              {row.providerName} is signed out on {row.machineLabel}
            </p>
            <p className="text-xs text-muted-foreground">
              {row.step}
              {row.detail ? ` ${row.detail}` : null}
            </p>
          </div>
          <Button
            size="sm"
            variant="outline"
            onClick={() =>
              void navigate({
                to: "/settings/providers",
                search: { environmentId: row.environmentId, instanceId: row.instanceId },
              })
            }
          >
            Provider settings
          </Button>
        </div>
      ))}
      {view.unread.length > 0 ? (
        <p className="px-3 py-1 text-xs text-muted-foreground">
          Not connected now, so their sign-ins were not read: {view.unread.join(", ")}.
        </p>
      ) : null}
    </section>
  );
}
