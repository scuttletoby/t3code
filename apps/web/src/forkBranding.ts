// Hosted setup and shared prompt links both import their download from ~/branding.
import { forkDownloadUrl } from "@t3tools/shared/forkReleases";
import { DESKTOP_DOWNLOAD_URL as stockDownloadUrl } from "./branding";

export * from "./branding";
export const DESKTOP_DOWNLOAD_URL = forkDownloadUrl ?? stockDownloadUrl;
