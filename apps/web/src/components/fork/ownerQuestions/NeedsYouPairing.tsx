/**
 * Fork: the "Waiting on you" page's pairing rows. Reads the connection presentations the app holds
 * and each connected machine's link list (asked once when the page opens; listing probes every
 * link). pairing.logic.ts decides the rows.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { connectionErrorText } from "@t3tools/client-runtime/connection";
import { useNavigate } from "@tanstack/react-router";
import * as DateTime from "effect/DateTime";
import { LinkIcon, MonitorSmartphoneIcon } from "lucide-react";

import { Button } from "~/components/ui/button";
import { useNowMinute } from "~/hooks/useNowMinute";
import { environmentIdsKey } from "~/state/environmentAtomList";
import { useEnvironments } from "~/state/environments";
import { peerLinkListsAtom, usePeerLinkHosts } from "~/state/peerLinks";

import { type PairingHost, type PairingView, pairingWaits } from "./pairing.logic";

export function usePairingWaits(): PairingView {
  const { environments } = useEnvironments();
  const hosts = usePeerLinkHosts();
  const lists = useAtomValue(
    peerLinkListsAtom(environmentIdsKey(hosts.map((host) => host.environmentId))),
  );
  const nowMinute = useNowMinute();
  return pairingWaits({
    machines: environments.map((environment) => ({
      environmentId: environment.environmentId,
      label: environment.label,
      enabled: environment.entry.enabled,
      phase: environment.connection.phase,
      awaitingApproval: environment.connection.awaitingApproval === true,
      detail: connectionErrorText(environment.connection),
    })),
    hosts: hosts.map((host, index): PairingHost => {
      const list = lists[index];
      return {
        environmentId: host.environmentId,
        label: host.label,
        links:
          list?._tag === "Success"
            ? list.value.links
            : list?._tag === "Failure"
              ? "failed"
              : "loading",
      };
    }),
    now: DateTime.makeUnsafe(nowMinute),
  });
}

function ConnectionsButton() {
  const navigate = useNavigate();
  return (
    <Button
      size="sm"
      variant="outline"
      onClick={() => void navigate({ to: "/settings/connections" })}
    >
      Connections
    </Button>
  );
}

export function NeedsYouPairing({ view }: { readonly view: PairingView }) {
  if (view.count === 0 && view.unreadHosts.length === 0) return null;
  return (
    <section aria-label="Pairing that needs you" className="flex flex-col gap-1">
      {view.count > 0 ? (
        <h2 className="px-3 text-xs font-medium text-muted-foreground">Pairing that needs you</h2>
      ) : null}
      {view.approvals.map((row) => (
        <div
          key={`approval\u0000${row.environmentId}`}
          className="flex items-start gap-3 rounded-md px-3 py-2 hover:bg-accent/40"
        >
          <MonitorSmartphoneIcon className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          <div className="flex min-w-0 flex-1 flex-col gap-0.5">
            <p className="text-sm">This device waits for approval on {row.machineLabel}</p>
            <p className="text-xs text-muted-foreground">
              {row.step}
              {row.detail ? ` ${row.detail}` : null}
            </p>
          </div>
          <ConnectionsButton />
        </div>
      ))}
      {view.links.map((row) => (
        <div
          key={`link\u0000${row.hostEnvironmentId}\u0000${row.linkedEnvironmentId}`}
          className="flex items-start gap-3 rounded-md px-3 py-2 hover:bg-accent/40"
        >
          <LinkIcon
            className={`mt-0.5 size-4 shrink-0 ${row.expiresInDays === null ? "text-destructive" : "text-warning"}`}
            aria-hidden
          />
          <div className="flex min-w-0 flex-1 flex-col gap-0.5">
            <p className="text-sm">{row.title}</p>
            <p className="text-xs text-muted-foreground">{row.step}</p>
          </div>
          <ConnectionsButton />
        </div>
      ))}
      {view.unreadHosts.length > 0 ? (
        <p className="px-3 py-1 text-xs text-muted-foreground">
          Could not read the machine links of {view.unreadHosts.join(", ")}.
        </p>
      ) : null}
    </section>
  );
}
