/**
 * Fork: the "Waiting on you" page's pairing rows. Reads the connection presentations the app holds
 * and each connected machine's link list (asked once when the page opens; listing probes every
 * link). pairing.logic.ts decides the rows.
 */
import { useAtomValue } from "@effect/atom-react";
import { connectionErrorText } from "@t3tools/client-runtime/connection";
import { useNavigate } from "@tanstack/react-router";
import * as DateTime from "effect/DateTime";
import { part, plural, T, useGT } from "gt-react";
import { LinkIcon, MonitorSmartphoneIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "~/components/ui/button";
import { useNowMinute } from "~/hooks/useNowMinute";
import { environmentIdsKey } from "~/state/environmentAtomList";
import { useEnvironments } from "~/state/environments";
import { peerLinkListsAtom, usePeerLinkHosts } from "~/state/peerLinks";

import {
  type ApprovalWait,
  type LastPeerLinks,
  type LinkWait,
  type PairingView,
  pairingHosts,
  pairingWaits,
} from "./pairing.logic";
import type { WaitingPlace } from "./waitingList.logic";
import { WaitingRow } from "./WaitingRow";

export function usePairingWaits(): PairingView {
  const { environments } = useEnvironments();
  const hosts = usePeerLinkHosts();
  const lists = useAtomValue(
    peerLinkListsAtom(environmentIdsKey(hosts.map((host) => host.environmentId))),
  );
  const nowMinute = useNowMinute();
  const [lastLinks, setLastLinks] = useState<LastPeerLinks>(() => new Map());
  const paired = pairingHosts(hosts, lists, lastLinks);
  if (paired.last !== lastLinks) setLastLinks(paired.last);
  return pairingWaits({
    machines: environments.map((environment) => ({
      environmentId: environment.environmentId,
      label: environment.label,
      enabled: environment.entry.enabled,
      phase: environment.connection.phase,
      awaitingApproval: environment.connection.awaitingApproval === true,
      detail: connectionErrorText(environment.connection),
    })),
    hosts: paired.hosts,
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
      <T>Connections</T>
    </Button>
  );
}

export function DeviceRow({
  place,
  row,
}: {
  readonly place: WaitingPlace;
  readonly row: ApprovalWait;
}) {
  const gt = useGT();
  const machine = row.machineLabel;
  return (
    <WaitingRow
      place={place}
      icon={MonitorSmartphoneIcon}
      title={gt`Approve this device on ${{ machine }}`}
      project={gt`All projects`}
      until={gt`Until then this device cannot use ${{ machine }}`}
      button={<ConnectionsButton />}
    >
      {row.detail ? <p className="text-xs text-muted-foreground">{row.detail}</p> : null}
      <p className="text-xs text-muted-foreground">
        {gt`It is in ${{ machine }}’s Settings → Connections, or on another device signed in to it.`}
      </p>
    </WaitingRow>
  );
}

export function LinkRow({ place, row }: { readonly place: WaitingPlace; readonly row: LinkWait }) {
  const gt = useGT();
  const { hostLabel: host, linkedLabel: linked, expiresInDays: count } = row;
  return (
    <WaitingRow
      place={place}
      icon={LinkIcon}
      title={gt`Link ${{ linked }} to ${{ host }} again`}
      project={gt`All projects`}
      until={
        count === null
          ? gt`Until then agents on ${{ host }} cannot work on ${{ linked }}`
          : gt`${plural(
              { count },
              {
                one: part`The link ends in ${{ count }} day`,
                other: part`The link ends in ${{ count }} days`,
              },
            )}`
      }
      button={<ConnectionsButton />}
    />
  );
}
