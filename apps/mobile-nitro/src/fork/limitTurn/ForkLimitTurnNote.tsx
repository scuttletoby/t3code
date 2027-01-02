/** Fork (issue 3169): in the usage limit card, the account a thread waits for after the reset. */
import { useAtomValue } from "@effect/atom-react";
import { limitTurnFromMs, limitTurnText } from "@t3tools/client-runtime/fork/limit-turn";
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import { Text } from "nitro-ui-renderer";

import { serverEnvironment } from "../../state/server.ts";
import { useDeadlinePassed } from "../../state/threadList.ts";
import { useTheme } from "../../ui/theme.ts";

export function ForkLimitTurnNote({ thread }: { readonly thread: EnvironmentThreadShell }) {
  const theme = useTheme();
  const providers = useAtomValue(serverEnvironment.providersValueAtom(thread.environmentId));
  if (!useDeadlinePassed(limitTurnFromMs(thread))) return null;
  return (
    <Text fontSize={14} color={theme.muted}>
      {`${limitTurnText(thread, providers)}.`}
    </Text>
  );
}
