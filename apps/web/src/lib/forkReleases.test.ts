import { afterEach, expect, it, vi } from "vite-plus/test";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

it.each([
  ["fork-owner/t3code", "https://github.com/fork-owner/t3code/releases/latest"],
  ["scuttletoby/t3code", "https://github.com/scuttletoby/t3code/blob/main/docs/fork/download.md"],
  ["pingdotgg/t3code", "https://t3.codes/download"],
  ["", "https://t3.codes/download"],
])("keeps all manual downloads on the build's releases (%s)", async (repository, latest) => {
  vi.stubGlobal("__T3CODE_RELEASE_REPOSITORY__", repository);
  const { desktopDownloadPage } = await import("@t3tools/shared/cliRelease");
  const { DESKTOP_DOWNLOAD_URL } = await import("~/branding");
  const { pointAtForkDownload } = await import("./forkReleases");
  const nightly = latest.startsWith("https://github.com/") ? latest : `${latest}?channel=nightly`;
  expect(desktopDownloadPage("latest")).toBe(latest);
  expect(desktopDownloadPage("nightly")).toBe(nightly);
  expect(DESKTOP_DOWNLOAD_URL).toBe(latest);

  const download = { href: "https://t3.codes/download?channel=nightly" };
  const report = { href: "https://github.com/pingdotgg/t3code/issues/new" };
  const page = { querySelectorAll: () => [download, report] } as unknown as HTMLElement;
  pointAtForkDownload(page);
  expect(download.href).toBe(nightly);
  expect(report.href).toBe("https://github.com/pingdotgg/t3code/issues/new");
});
