/**
 * Fork (issue 2828): a machine that already runs the newest build there is for its system. Its update
 * ends in a plain line, not an error, and the release check then finds nothing for it to install.
 */
import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { runsNewestBuild, showNothingNewer as show } from "@t3tools/contracts/rpc";
import { type ServerSelfUpdateResult } from "@t3tools/contracts/server";
import * as Atom from "effect/reactivity/Atom";

import { appAtomRegistry } from "../../state/atom-registry";
import { serverEnvironment } from "../../state/server";

export const runsNewestBuildNow = (environmentId: EnvironmentId): boolean =>
  runsNewestBuild(appAtomRegistry.get(serverEnvironment.configValueAtom(environmentId)));

export const showNothingNewer = (
  result: Pick<ServerSelfUpdateResult, "targetVersion">,
  setNotice: (notice: string) => void,
  checkRelease: (reset: typeof Atom.Reset) => unknown,
): boolean => show(result, setNotice, () => void checkRelease(Atom.Reset));
