/**
 * Fork (issue 2828): a machine asked to update that already runs the newest build there is for its
 * system. Its server says so as a refusal (an older app knows no other answer); an app that knows
 * this file shows a normal result and offers no update until the machine finds a newer build.
 */
import * as Schema from "effect/Schema";

import { ServerSelfUpdateError, type ServerSelfUpdateResult } from "./server.ts";

/** `fork.ownerRead`'s "newestBuild" view, there once the machine has given that answer. */
export const NewestBuildRead = Schema.Struct({
  /** What the machine's desktop app found at its last check, which it repeats every hour. */
  nothingNewer: Schema.Boolean,
});
export type NewestBuildRead = typeof NewestBuildRead.Type;

const isServerSelfUpdateError = Schema.is(ServerSelfUpdateError);

/** The version a machine with nothing newer runs; null for any other failure. */
export function nothingNewerVersion(error: unknown): string | null {
  return isServerSelfUpdateError(error)
    ? // The words of DesktopAppUpdate.ts; newestSystemBuild.test.ts holds the server to them.
      (/^The T3 Code desktop app on this machine is already up to date on (.+)\.$/.exec(
        error.reason,
      )?.[1] ?? null)
    : null;
}

/** An update that ended with nothing to install. Made by the client, never sent. */
export interface NothingNewerResult extends ServerSelfUpdateResult {
  readonly nothingNewer: true;
}

/** An update's result, as each client's command types it. */
type UpdateResult = { readonly targetVersion: string };

export const isNothingNewer = (result: UpdateResult): result is NothingNewerResult =>
  "nothingNewer" in result && result.nothingNewer === true;

/** What every client says then. */
export const nothingNewerText = (result: UpdateResult): string =>
  `Already on the newest version there is for this machine (${result.targetVersion}).`;

/** Whether an update must not be offered. The client marks the config it holds; never sent. */
export const runsNewestBuild = (
  config: { readonly environment: object } | null | undefined,
): boolean =>
  config != null &&
  "runsNewestBuild" in config.environment &&
  config.environment.runsNewestBuild === true;

export const markRunsNewestBuild = <C extends { readonly environment: object }>(config: C): C => ({
  ...config,
  environment: { ...config.environment, runsNewestBuild: true },
});

/** On a phone: says so and takes the release off the screen; false for any other result. */
export function showNothingNewer(
  result: UpdateResult,
  setNotice: (notice: string) => void,
  clearRelease: () => void,
): boolean {
  if (!isNothingNewer(result)) return false;
  setNotice(nothingNewerText(result));
  clearRelease();
  return true;
}
