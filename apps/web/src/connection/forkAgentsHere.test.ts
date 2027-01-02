import { DESKTOP_APP_LABEL } from "@t3tools/contracts";
import { expect, it } from "vite-plus/test";

import { clientPresentationMetadata } from "./clientMetadata";

const identity = { userAgent: "Mozilla/5.0 Chrome/140.0", platform: "Win32", maxTouchPoints: 0 };
const metadata = (desktop: boolean) =>
  clientPresentationMetadata({
    appVersion: "1.0.0",
    hosted: false,
    identity,
    desktopBridge: desktop ? { getClientPlatform: () => "win32" } : undefined,
  });

it("the desktop app says agents run in its account, and a browser says nothing", () => {
  // A computer with a protected project knows an older desktop app by this name.
  expect(metadata(true)).toMatchObject({
    label: DESKTOP_APP_LABEL,
    surface: "desktop",
    agents: "yes",
  });
  expect(metadata(false)).not.toHaveProperty("agents");
});
