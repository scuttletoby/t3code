// Fork: Settings > Connections > the map's "Add environment" for a machine known only through a
// link (logic: addLinkedEnvironment.logic.ts). Upstream's files hold only the seam lines that
// call this (docs/fork/seams/apps/web/src/components/settings/).
import { connectLinkedEnvironment } from "@t3tools/client-runtime/linked-thread";
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { useGT } from "gt-react";
import { PlusIcon } from "lucide-react";
import { useState } from "react";

import { connectPairing, reachesEnvironment } from "~/connection/onboarding";
import type { AddEnvironmentPrefill } from "~/state/linkedThreadView";
import { peerLinkEnvironment } from "~/state/peerLinks";
import { useAtomCommand } from "~/state/use-atom-command";
import { Button } from "../../ui/button";
import { Spinner } from "../../ui/spinner";
import {
  type Added,
  addLinkedEnvironment,
  type LinkedEnvironmentTarget,
} from "./addLinkedEnvironment.logic";

export { type Added, pairingVia, type Via } from "./addLinkedEnvironment.logic";

/** Upstream's "Add environment" button, disabled with a spinner while the add runs. */
export function AddLinkedEnvironmentButton({ onAdd }: { readonly onAdd: () => Added }) {
  const gt = useGT();
  const [adding, setAdding] = useState(false);
  return (
    <Button
      size="xs"
      variant="outline"
      disabled={adding}
      onClick={() => {
        setAdding(true);
        void Promise.resolve(onAdd()).finally(() => setAdding(false));
      }}
    >
      {adding ? <Spinner size="sm" /> : <PlusIcon className="size-3" />}
      {gt`Add environment`}
    </Button>
  );
}

/**
 * Pairs this client with `environmentId` in one step: the linking environment `viaEnvironmentId`
 * asks it over the link for a sign-in for this client, which is saved like any pairing. Upstream's
 * useConnectLinkedEnvironment (state/linkedThreadView.ts) does the same for a linked thread.
 */
function usePairThroughLink() {
  const quiet = { reportFailure: false, reportDefect: false } as const;
  const requestPairing = useAtomCommand(peerLinkEnvironment.pairClient, quiet);
  const reaches = useAtomCommand(reachesEnvironment, quiet);
  const pair = useAtomCommand(connectPairing, quiet);
  return (target: AddEnvironmentPrefill, viaEnvironmentId: EnvironmentId) =>
    connectLinkedEnvironment({
      label: target.label,
      requestPairing: async () => {
        const result = await requestPairing({
          environmentId: viaEnvironmentId,
          input: { environmentId: target.environmentId },
        });
        return result._tag === "Success" ? result.value : null;
      },
      reaches: async (host) => {
        const result = await reaches({ host, environmentId: target.environmentId });
        return result._tag === "Success" && result.value;
      },
      pair: async ({ host, pairingCode }) => {
        const result = await pair({
          host,
          pairingCode,
          expectedEnvironmentId: target.environmentId,
        });
        return result._tag === "Success";
      },
    });
}

/**
 * Connections' add for the map: in one step through a link where one can, else upstream's
 * pairing-code dialog (`openAddEnvironment`), which then says why the step failed.
 */
export function useAddThroughLink(
  openAddEnvironment: (target: AddEnvironmentPrefill) => void,
  setError: (message: string | null) => void,
) {
  const gt = useGT();
  const pairThroughLink = usePairThroughLink();
  return (target: LinkedEnvironmentTarget) =>
    addLinkedEnvironment(
      target,
      (viaEnvironmentId) => pairThroughLink(target, viaEnvironmentId),
      (prefill, failure) => {
        openAddEnvironment(prefill);
        if (failure === null) return;
        setError(
          failure.type === "unreachable"
            ? gt`${{ label: failure.label }} is not reachable from this device`
            : gt`${{ label: failure.label }} needs a pairing code`,
        );
      },
    );
}
