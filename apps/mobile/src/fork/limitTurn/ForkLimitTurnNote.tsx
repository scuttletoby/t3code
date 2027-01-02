/** Fork (issue 3169): under the usage limit card, the account a thread waits for after the reset. */
import { limitTurnFromMs, limitTurnText } from "@t3tools/client-runtime/fork/limit-turn";
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import type { ServerConfig } from "@t3tools/contracts";

import { AppText as Text } from "../../components/ui/AppText";
import { useDeadlinePassed } from "../../lib/clock";

export function ForkLimitTurnNote({
  screen: { selectedThread: thread, serverConfig },
}: {
  readonly screen: {
    readonly selectedThread: EnvironmentThreadShell;
    readonly serverConfig: Pick<ServerConfig, "providers"> | null;
  };
}) {
  if (!useDeadlinePassed(limitTurnFromMs(thread))) return null;
  return (
    <Text className="mx-6 mb-2 text-sm text-foreground-muted">
      {`${limitTurnText(thread, serverConfig?.providers)}.`}
    </Text>
  );
}
