import { piExtensionDefine } from "../../packages/provider-pi/src/server/forkExtensionText.ts";
import { releaseRepositoryDefine } from "./release-repository.ts";

/** Everything the fork puts in the server's bundle through the build's `define`. */
export const forkServerDefine = (): Record<string, string> => ({
  ...releaseRepositoryDefine(),
  ...piExtensionDefine(),
});
