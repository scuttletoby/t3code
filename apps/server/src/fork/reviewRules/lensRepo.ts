/**
 * Fork: the repo the lens tools act on (also the armed sweep's and pacing labels'): the remote, or the
 * project's `reviewRulesRepo` without one. Both naming different repos: none, so a remote an agent adds
 * later never turns the lenses away from the person's choice. Never a tool argument or tracked folder.
 */
import { isReviewRulesRepo } from "@t3tools/contracts/settings";

export type LensRepo =
  | { readonly kind: "remote"; readonly repo: string }
  | { readonly kind: "setting"; readonly repo: string }
  | { readonly kind: "none" }
  /** The project names `setting`, but its workspace remote is another repo. */
  | { readonly kind: "disagree"; readonly setting: string; readonly remote: string }
  /** The project's `reviewRulesRepo` is not `owner/name` (a hand edit; a save refuses it). */
  | { readonly kind: "bad"; readonly setting: string };

/** A lookup that found no repo, with the project it is for (the refusal names its setting). */
export interface NoLensRepo {
  readonly found: Exclude<LensRepo, { readonly repo: string }>;
  readonly projectId: string;
}

/**
 * `remote`: `owner/name` of the workspace's GitHub remote, or null. `setting`: the project's own
 * `reviewRulesRepo` as the settings file holds it (kept as written, so it is checked here).
 */
export function lensRepoOf(remote: string | null, setting: string | null | undefined): LensRepo {
  if (setting == null) return remote === null ? { kind: "none" } : { kind: "remote", repo: remote };
  if (!isReviewRulesRepo(setting)) return { kind: "bad", setting };
  if (remote === null) return { kind: "setting", repo: setting };
  // GitHub names are not case-sensitive; the remote is a checkout of it, so it reads as before.
  return setting.toLowerCase() === remote.toLowerCase()
    ? { kind: "remote", repo: remote }
    : { kind: "disagree", setting, remote };
}

export const lensRepoValue = (found: LensRepo): string | null =>
  found.kind === "remote" || found.kind === "setting" ? found.repo : null;

export const noLensRepoOf = (found: LensRepo, projectId: string): NoLensRepo | undefined =>
  found.kind === "remote" || found.kind === "setting" ? undefined : { found, projectId };

/** The server log's line for a setting the lookup cannot use (none: nothing is wrong with it). */
export const lensRepoWarning = ({ found, projectId }: NoLensRepo): string | null => {
  if (found.kind === "none") return null;
  const why =
    found.kind === "bad"
      ? `${JSON.stringify(found.setting)} is not owner/name`
      : `names ${found.setting}, but its workspace remote is ${found.remote}`;
  return `review rules: project ${projectId}'s projectSettingsOverrides.${projectId}.reviewRulesRepo ${why}: the lens tools refuse for this project; its review rules are unchanged`;
};

/**
 * The repo the armed sweep files a project's armed pull requests under (for its fallback thread): its
 * remote's, as before, even when the repo it names differs (the sweep only reads and wakes; the lens
 * tools refuse to arm more there); with no remote, the repo it names, so a pull request armed through
 * the setting still finds its project once no thread links it.
 */
export const sweptRepoOf = (remote: string | null, setting: string | null | undefined) =>
  remote ?? lensRepoValue(lensRepoOf(null, setting));

/** Why a lens tool has no repo, and what the person changes. Without `noRepo`: none is named. */
export const noLensRepoMessage = (
  tool: "lens_start" | "lens_report" | "lens_arm",
  verb: string,
  noRepo?: NoLensRepo,
): string => {
  const key = `projectSettingsOverrides.${noRepo?.projectId ?? "<project id>"}.reviewRulesRepo`;
  const found = noRepo?.found ?? { kind: "none" };
  switch (found.kind) {
    case "disagree":
      return (
        `${tool} refuses: this thread's project names ${found.setting} (${key}), but its workspace's ` +
        `GitHub remote is ${found.remote}, and the lens tools pick neither. The person fixes it: remove ` +
        `the workspace's remote, or change ${key} to ${found.remote} or remove it`
      );
    case "bad":
      return (
        `this thread's project has no GitHub repository ${tool} can ${verb}: its ${key} is ` +
        `${JSON.stringify(found.setting)}, which is not a GitHub repository as owner/name. The person ` +
        `fixes it in the settings file`
      );
    case "none":
      return (
        `this thread's project has no GitHub repository ${tool} can ${verb}: its workspace has no GitHub ` +
        `remote, and the project names none. The person can set one in the settings file: ${key} = "owner/name"`
      );
  }
};
