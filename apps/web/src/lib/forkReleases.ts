import { forkDownloadUrl } from "@t3tools/shared/forkReleases";

const UPSTREAM_DOWNLOAD_PAGE = "https://t3.codes/download";

/** Points the page's link to stock T3 Code's download at this fork's, which can open the same data. */
export function pointAtForkDownload(page: HTMLElement) {
  if (forkDownloadUrl === null) return;
  for (const link of page.querySelectorAll<HTMLAnchorElement>("a")) {
    if (link.href.startsWith(UPSTREAM_DOWNLOAD_PAGE)) link.href = forkDownloadUrl;
  }
}
