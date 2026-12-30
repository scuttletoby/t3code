// Fork: where this build's downloads are. The startup error page uses it before anything else has
// loaded, so it imports nothing.
const UPSTREAM_REPOSITORY = "pingdotgg/t3code";
const UPSTREAM_DOWNLOAD_PAGE = "https://t3.codes/download";

/** This fork's download page; `null` in a build that gets upstream's releases. */
export function forkDownloadUrl(
  repository: string | undefined = import.meta.env.T3CODE_DESKTOP_UPDATE_REPOSITORY,
): string | null {
  const name = repository?.trim();
  // The download guide links to this repository's installers. Other forks have their own builds.
  if (name?.toLowerCase() === "scuttletoby/t3code") {
    return `https://github.com/${name}/blob/main/docs/fork/download.md`;
  }
  return name && name !== UPSTREAM_REPOSITORY ? `https://github.com/${name}/releases/latest` : null;
}

/** Points the page's link to stock T3 Code's download at this fork's, which can open the same data. */
export function pointAtForkDownload(page: HTMLElement, url: string | null = forkDownloadUrl()) {
  if (url === null) return;
  for (const link of page.querySelectorAll<HTMLAnchorElement>("a")) {
    if (link.href.startsWith(UPSTREAM_DOWNLOAD_PAGE)) link.href = url;
  }
}
