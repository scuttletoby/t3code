/**
 * Fork (account failover, fork issue 881): the "Account rule" entry's reads and saves over the
 * app's settings and threads. It installs itself into threadAccountRuleMenu.ts when loaded (the
 * calm sidebar's hook imports it, so the app loads it with the sidebar), which keeps the thread
 * menu hook's import free of the app graph.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { thrownErrorMessage } from "@t3tools/client-runtime/errors";
import {
  isAtomCommandInterrupted,
  runAtomCommand,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import { AuthSettingsWriteScope } from "@t3tools/contracts/auth";
import { type ScopedThreadRef } from "@t3tools/contracts/environment";

import { mSource } from "gt-react";
import { appAtomRegistry } from "../../../rpc/atomRegistry";
import { readThreadShell } from "../../../state/entities";
import { serverEnvironment } from "../../../state/server";
import { readEnvironmentScope } from "../../../state/session";
import { stackedThreadToast, toastManager } from "../../ui/toast";
import {
  type AccountRuleMenuId,
  type AccountRuleMenuState,
  accountRuleMenuPatch,
  accountRuleMenuState,
} from "./threadAccountRuleMenu.logic";
import { installAccountRuleMenuRuntime } from "./threadAccountRuleMenu";

const readRules = (threadRef: ScopedThreadRef) =>
  appAtomRegistry.get(serverEnvironment.settingsValueAtom(threadRef.environmentId))
    ?.accountThreadRules;

function readAccountRuleMenuState(threadRef: ScopedThreadRef): AccountRuleMenuState | undefined {
  return accountRuleMenuState({
    thread: readThreadShell(threadRef),
    rules: readRules(threadRef),
    canWriteSettings: readEnvironmentScope(threadRef.environmentId, AuthSettingsWriteScope),
  });
}

/** Runs an "Account rule" pick (the caller has checked the id). */
function runAccountRuleMenuAction(threadRef: ScopedThreadRef, id: AccountRuleMenuId): void {
  const rules = readRules(threadRef);
  if (rules == null) return;
  const patch = accountRuleMenuPatch(id, threadRef.threadId, rules);
  if (patch === null) return;
  void runAtomCommand(
    appAtomRegistry,
    serverEnvironment.updateSettings,
    { environmentId: threadRef.environmentId, input: { patch } },
    { reportFailure: false },
  ).then((result) => {
    if (result._tag !== "Failure" || isAtomCommandInterrupted(result)) return;
    toastManager.add(
      stackedThreadToast({
        type: "error",
        title: "Account rule not saved",
        description:
          thrownErrorMessage(squashAtomCommandFailure(result), mSource) ?? "The server refused it.",
      }),
    );
  });
}

installAccountRuleMenuRuntime({ read: readAccountRuleMenuState, run: runAccountRuleMenuAction });
