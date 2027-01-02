// Set at build time from T3CODE_DESKTOP_UPDATE_REPOSITORY (scripts/lib/release-repository.ts), the
// desktop updater's setting, so a fork's builds list and download only the fork's releases.
declare const __T3CODE_RELEASE_REPOSITORY__: string | undefined;
const UPSTREAM_RELEASE_REPOSITORY = "pingdotgg/t3code";

/** The repository releases come from: the build's setting, or upstream when it has none. */
export function resolveCliReleaseRepository(configured: string | undefined): string {
  return configured?.trim() || UPSTREAM_RELEASE_REPOSITORY;
}

export const CLI_RELEASE_REPOSITORY = resolveCliReleaseRepository(
  typeof __T3CODE_RELEASE_REPOSITORY__ === "undefined" ? undefined : __T3CODE_RELEASE_REPOSITORY__,
);

export const isForkRelease = CLI_RELEASE_REPOSITORY !== UPSTREAM_RELEASE_REPOSITORY;

// The startup error page also needs this before the rest of the app can load.
export const forkDownloadUrl = downloadPageFor(CLI_RELEASE_REPOSITORY);

function downloadPageFor(repository: string): string | null {
  if (repository === UPSTREAM_RELEASE_REPOSITORY) return null;
  // The download guide links to this repository's installers. Other forks have their own builds.
  if (repository.toLowerCase() === "scuttletoby/t3code") {
    return `https://github.com/${repository}/blob/main/docs/fork/download.md`;
  }
  return `https://github.com/${repository}/releases/latest`;
}
