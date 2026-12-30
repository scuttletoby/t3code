import { expect, it } from "vite-plus/test";

import { forkDownloadUrl, pointAtForkDownload } from "./forkReleases";

it("a fork build that cannot start links to the fork's download and leaves other links alone", () => {
  const download = { href: "https://t3.codes/download?channel=nightly" };
  const report = { href: "https://github.com/pingdotgg/t3code/issues/new" };
  const page = { querySelectorAll: () => [download, report] } as unknown as HTMLElement;

  pointAtForkDownload(page, forkDownloadUrl("pingdotgg/t3code"));
  expect(download.href).toBe("https://t3.codes/download?channel=nightly");

  expect(forkDownloadUrl("scuttletoby/t3code")).toBe(
    "https://github.com/scuttletoby/t3code/blob/main/docs/fork/download.md",
  );
  pointAtForkDownload(page, forkDownloadUrl("fork-owner/t3code"));
  expect(download.href).toBe("https://github.com/fork-owner/t3code/releases/latest");
  expect(report.href).toBe("https://github.com/pingdotgg/t3code/issues/new");
});
