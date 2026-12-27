/**
 * Fork (assistant, issue 1598): keeps the one shown assistant synced on this device, and names the
 * home on servers that name none yet, once it is clear (`assistantHomeView`). A server that then
 * names another home retires its own assistant (archived, not deleted). Writes only where this
 * device may change settings; a failed write is tried again on the next change.
 */
import { useAtomMount, useAtomValue } from "@effect/atom-react";
import { runAtomCommand } from "@t3tools/client-runtime/state/runtime";
import { AuthSettingsWriteScope } from "@t3tools/contracts/auth";
import { useEffect } from "react";

import { appAtomRegistry } from "../../../rpc/atomRegistry";
import { serverEnvironment } from "../../../state/server";
import { readEnvironmentScope } from "../../../state/session";
import { forkAssistantHomeAtom, forkAssistantKeepSyncedAtom } from "./threadRolesAtom";

/** `environment:home` pairs already written (or being written) this session. */
const named = new Set<string>();

export function useAssistantHomeSync(): void {
  useAtomMount(forkAssistantKeepSyncedAtom);
  const { home, toName } = useAtomValue(forkAssistantHomeAtom);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- Fork: a settings write to servers, not React state; runs once per server and home.
  useEffect(() => {
    if (home === null) return;
    for (const environmentId of toName) {
      const key = `${environmentId}:${home}`;
      if (named.has(key) || !readEnvironmentScope(environmentId, AuthSettingsWriteScope)) continue;
      named.add(key);
      void runAtomCommand(
        appAtomRegistry,
        serverEnvironment.updateSettings,
        { environmentId, input: { patch: { assistant: { home } } } },
        { reportFailure: false },
      ).then((result) => {
        if (result._tag === "Failure") named.delete(key);
      });
    }
  }, [home, toName]);
}
