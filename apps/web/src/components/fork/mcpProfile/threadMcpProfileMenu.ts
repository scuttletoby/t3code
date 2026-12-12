/**
 * Fork (MCP profiles, fork issue 875): the sidebar thread menu's MCP profile entry, and the host
 * tools' Outside input item drawn after it (issue 885). The entry shows the profile the server
 * applies (`fork.mcpProfileFacts`); facts not read in time show it as unknown, never wider.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { thrownErrorMessage } from "@t3tools/client-runtime/errors";
import {
  isAtomCommandInterrupted,
  runAtomCommand,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import {
  AuthSettingsWriteScope,
  type ScopedThreadRef,
  type ServerSettingsPatch,
} from "@t3tools/contracts";

import { m } from "../../../i18n/messages";
import { appAtomRegistry } from "../../../rpc/atomRegistry";
import { readThreadShells } from "../../../state/entities";
import { serverEnvironment } from "../../../state/server";
import { readEnvironmentScope } from "../../../state/session";
import { stackedThreadToast, toastManager } from "../../ui/toast";
import {
  isOutsideInputMenuAction,
  outsideInputMenuPatch,
  outsideInputMenuState,
} from "../hostTools/outsideInputMenu.logic";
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
  const canWrite = readEnvironmentScope(threadRef.environmentId, AuthSettingsWriteScope);
  return {
    ...mcpProfileMenuState(settings, threadRef.threadId, shells, facts, canWrite),
    outsideInput: outsideInputMenuState(settings, threadRef.threadId, shells, canWrite),
  };
}

type SettingsValue = NonNullable<ReturnType<typeof readSettings>>;

/** Sends `patchOf`'s save (none for null) and shows `failed` with the server's reason on a refusal. */
function save(
  threadRef: ScopedThreadRef,
  failed: string,
  patchOf: (settings: SettingsValue) => ServerSettingsPatch | null,
): void {
  const settings = readSettings(threadRef);
  const patch = settings == null ? null : patchOf(settings);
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
        title: failed,
        description:
          thrownErrorMessage(squashAtomCommandFailure(result), m) ?? "The server refused it.",
      }),
    );
  });
}

/**
 * Saves a pick (or its clear), or the thread's own outside input mark (or its removal), and
 * answers true; any other menu id answers false (the caller's).
 */
export function runIfMcpProfileMenuAction(threadRef: ScopedThreadRef, id: string): boolean {
  if (isOutsideInputMenuAction(id)) {
    save(threadRef, "Outside input mark not saved", (settings) =>
      outsideInputMenuPatch(settings.hostToolsOutsideInput, threadRef.threadId),
    );
    return true;
  }
  if (!isMcpProfileMenuAction(id)) return false;
  save(threadRef, "MCP profile not saved", (settings) =>
    mcpProfileMenuPatch(settings.mcpThreadProfiles, threadRef.threadId, id),
  );
  return true;
}
