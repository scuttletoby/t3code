/**
 * Fork: the repo lens_start, lens_report and lens_arm act on (one lookup): the workspace's GitHub
 * remote, else the project's own review rules `repo`, else none. Never the server-wide value, a tool
 * argument or a tracked folder's remote (an agent can add one), so no thread can aim lenses elsewhere.
 */
import type { ReviewRules } from "@t3tools/contracts";

/** Where the repo came from: the workspace remote, the project's setting, or nowhere. */
export type LensRepoSource = "remote" | "setting" | "none";

export interface LensRepo {
  readonly repo: string | null;
  readonly source: LensRepoSource;
  /** The project's setting names another repo than its remote (the remote is used). */
  readonly ignoredSetting: string | null;
}

/**
 * `remote`: `owner/name` of the workspace's GitHub remote, or null. `projectRules`: the project's
 * own review rules (null: the project has none and uses the server's). The value is checked on
 * save and on read (reviewRules.ts), so an invalid one never reaches here: it reads as off.
 */
export function lensRepoOf(
  remote: string | null,
  projectRules: ReviewRules | null | undefined,
): LensRepo {
  const setting =
    projectRules != null && !("unreadable" in projectRules) ? (projectRules.repo ?? null) : null;
  if (remote !== null) {
    // A remote wins: existing projects act as before, and a setting cannot turn a project's lenses
    // away from its own repo. A disagreeing setting is stale; it is logged, not used.
    const ignoredSetting =
      setting !== null && setting.toLowerCase() !== remote.toLowerCase() ? setting : null;
    return { repo: remote, source: "remote", ignoredSetting };
  }
  if (setting !== null) return { repo: setting, source: "setting", ignoredSetting: null };
  return { repo: null, source: "none", ignoredSetting: null };
}

/** Why a lens tool has no repo, and how the person names one. */
export const noLensRepoMessage = (tool: "lens_start" | "lens_report" | "lens_arm", verb: string) =>
  `this thread's project has no GitHub repository ${tool} can ${verb}: its workspace has no GitHub remote, ` +
  `and the project's own review rules name no "repo". The person can set one in the settings file: ` +
  `projectSettingsOverrides.<project id>.reviewRules.repo = "owner/name" (a server-wide value is not used)`;
