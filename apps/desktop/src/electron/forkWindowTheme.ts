// Fork: the desktop windows' theme before the page reports it. The pick lives in the page's storage, which
// the main process cannot read, so the last reported theme is kept in a file and used for the next start's first
// window. A first start has no pick and gets the default look. An install from before this file follows the system
// once, as it did.
import { DEFAULT_APPEARANCE, DesktopThemeSchema } from "@t3tools/contracts";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";

import * as DesktopEnvironment from "../app/DesktopEnvironment.ts";
import { hasEarlierDesktopRun } from "../settings/forkClientDefaults.ts";
import * as ElectronTheme from "./ElectronTheme.ts";

export const WINDOW_THEME_FILE = "fork-window-theme";
const decodeTheme = Schema.decodeUnknownOption(DesktopThemeSchema);

/** Wraps upstream's ElectronTheme: same service, started from the remembered theme. */
export const make = Effect.gen(function* () {
  const inner = yield* ElectronTheme.ElectronTheme;
  const environment = yield* DesktopEnvironment.DesktopEnvironment;
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const filePath = path.join(environment.stateDir, WINDOW_THEME_FILE);

  const text = yield* fs.readFileString(filePath).pipe(Effect.option);
  let remembered = Option.getOrNull(Option.flatMap(text, (value) => decodeTheme(value.trim())));
  const first =
    remembered ??
    (Option.isSome(text) || (yield* hasEarlierDesktopRun) ? "system" : DEFAULT_APPEARANCE);
  yield* inner.setSource(first).pipe(Effect.ignore);

  return ElectronTheme.ElectronTheme.of({
    ...inner,
    setSource: Effect.fn("ForkWindowTheme.setSource")(function* (theme) {
      yield* inner.setSource(theme);
      if (remembered === theme) return;
      yield* writeFileStringAtomically({ filePath, contents: `${theme}\n` }).pipe(
        Effect.provideService(FileSystem.FileSystem, fs),
        Effect.provideService(Path.Path, path),
        Effect.andThen(Effect.sync(() => (remembered = theme))),
        Effect.catch((error) =>
          Effect.logWarning("Could not remember the window theme", { errorTag: error._tag }),
        ),
      );
    }),
  });
});

export const layer = Layer.effect(ElectronTheme.ElectronTheme, make).pipe(
  Layer.provide(ElectronTheme.layer),
);
