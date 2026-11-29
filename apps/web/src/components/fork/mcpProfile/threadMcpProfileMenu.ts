/**
 * Fork (MCP profiles, fork issue 875): the sidebar thread menu's MCP profile entry. One awaited
 * read fills the entry's state as the menu opens; one call runs a click on it. The entry shows the
 * profile the server applies, from the server's `fork.mcpProfileFacts`; when they are not read in
 * time, or cannot be (an older server), the profile shows as unknown, never as a wider one.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { thrownErrorMessage } from "@t3tools/client-runtime/errors";
import {
  isAtomCommandInterrupted,
  runAtomCommand,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import { AuthSettingsWriteScope, type ScopedThreadRef } from "@t3tools/contracts";

import { m } from "../../../i18n/messages";
import { appAtomRegistry } from "../../../rpc/atomRegistry";
import { readThreadShells } from "../../../state/entities";
import { serverEnvironment } from "../../../state/server";
import { readEnvironmentScope } from "../../../state/session";
import { stackedThreadToast, toastManager } from "../../ui/toast";
import { readMcpProfileFacts } from "./mcpProfileFactsAtom";
import {
  type McpProfileMenuState,
  isMcpProfileMenuAction,
  mcpProfileFactsThreadIds,
  mcpProfileMenuPatch,
  mcpProfileMenuState,
} from "./threadMcpProfile.logic";

/** How long the menu waits for the server's facts before it opens with the profile unknown. */
export const MCP_PROFILE_MENU_READ_TIMEOUT_MS = 300;

const readSettings = (threadRef: ScopedThreadRef) =>
  appAtomRegistry.get(serverEnvironment.settingsValueAtom(threadRef.environmentId));

/** The entry's state, or none while the thread's server settings have not loaded. */
export async function readMcpProfileMenuState(
  threadRef: ScopedThreadRef,
): Promise<McpProfileMenuState | undefined> {
  if (readSettings(threadRef) == null) return undefined;
  const shells = readThreadShells().filter(
    (shell) => shell.environmentId === threadRef.environmentId,
  );
  const facts = await readMcpProfileFacts(
    threadRef.environmentId,
    mcpProfileFactsThreadIds([threadRef.threadId], shells),
    MCP_PROFILE_MENU_READ_TIMEOUT_MS,
  );
  const settings = readSettings(threadRef);
  if (settings == null) return undefined;
  return mcpProfileMenuState(
    settings,
    threadRef.threadId,
    shells,
    facts,
    readEnvironmentScope(threadRef.environmentId, AuthSettingsWriteScope),
  );
}

/** Saves a pick (or its clear) and answers true; any other menu id answers false (the caller's). */
export function runIfMcpProfileMenuAction(threadRef: ScopedThreadRef, id: string): boolean {
  if (!isMcpProfileMenuAction(id)) return false;
  const settings = readSettings(threadRef);
  const patch =
    settings == null
      ? null
      : mcpProfileMenuPatch(settings.mcpThreadProfiles, threadRef.threadId, id);
  if (patch === null) return true;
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
        title: "MCP profile not saved",
        description:
          thrownErrorMessage(squashAtomCommandFailure(result), m) ?? "The server refused it.",
      }),
    );
  });
  return true;
}
