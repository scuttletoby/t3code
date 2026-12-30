// Fork: this fork publishes one update track. Its builds read as Stable and it has no Nightly feed, so
// an app that inherits a saved Nightly choice (stock T3 Code Nightly shares the settings file) found no
// update ever again. A fork build reads its own track instead. The saved choice stays in the file, so
// going back to stock Nightly keeps it.
import { CLI_RELEASES_PAGE_URL, desktopUpdateChannelOf } from "@t3tools/shared/cliRelease";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as DesktopEnvironment from "../app/DesktopEnvironment.ts";
import type * as ElectronShell from "../electron/ElectronShell.ts";
import * as DesktopAppSettings from "../settings/DesktopAppSettings.ts";

const UPSTREAM_RELEASES_PAGE_URL = "https://github.com/pingdotgg/t3code/releases";

const isForkBuild = CLI_RELEASES_PAGE_URL !== UPSTREAM_RELEASES_PAGE_URL;

const downloadPage =
  CLI_RELEASES_PAGE_URL.toLowerCase() === "https://github.com/scuttletoby/t3code/releases"
    ? "https://github.com/scuttletoby/t3code/blob/main/docs/fork/download.md"
    : CLI_RELEASES_PAGE_URL;

/** Opens this fork's download page; `false`, and nothing opened, in a build with upstream's releases. */
export const openReleases = (shell: Pick<ElectronShell.ElectronShell["Service"], "openExternal">) =>
  isForkBuild ? shell.openExternal(downloadPage).pipe(Effect.as(true)) : Effect.succeed(false);

/** Upstream's settings service, read with this build's own update track on a fork build. */
export const layer = Layer.effect(
  DesktopAppSettings.DesktopAppSettings,
  Effect.gen(function* () {
    const settings = yield* DesktopAppSettings.DesktopAppSettings;
    if (!isForkBuild) return settings;
    const { appVersion } = yield* DesktopEnvironment.DesktopEnvironment;
    const updateChannel = desktopUpdateChannelOf(appVersion);
    return DesktopAppSettings.DesktopAppSettings.of({
      ...settings,
      get: Effect.map(settings.get, (saved) => ({ ...saved, updateChannel })),
    });
  }),
).pipe(Layer.provide(DesktopAppSettings.layer));
