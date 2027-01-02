/** Fork: a "Waiting on you" row for a provider a connected machine reports as signed out. */
import { useNavigate } from "@tanstack/react-router";
import { T, useGT } from "gt-react";
import { KeyRoundIcon } from "lucide-react";

import { Button } from "~/components/ui/button";

import type { SignedOutProvider } from "./needsYou.logic";
import type { WaitingPlace } from "./waitingList.logic";
import { WaitingRow } from "./WaitingRow";

export function SignInRow({
  place,
  row,
}: {
  readonly place: WaitingPlace;
  readonly row: SignedOutProvider;
}) {
  const gt = useGT();
  const navigate = useNavigate();
  const { providerName: provider, machineLabel: machine } = row;
  return (
    <WaitingRow
      place={place}
      icon={KeyRoundIcon}
      title={gt`Sign in to ${{ provider }} on ${{ machine }}`}
      project={gt`All projects`}
      until={gt`Until then no ${{ provider }} work runs on ${{ machine }}`}
      button={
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
          <T>Sign in</T>
        </Button>
      }
    />
  );
}
