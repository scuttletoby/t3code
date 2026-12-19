/**
 * Fork: an added Codex instance with no home of its own gets its own shadow home, so each instance
 * keeps its own auth.json; the driver and the instance's terminals follow the same rule. Upstream
 * files hold one-line hooks only (seam entries under docs/fork/seams/).
 */
import { type CodexSettings, ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Path from "effect/Path";

import * as ServerConfig from "../config.ts";
import {
  type CodexHomeLayout,
  materializeCodexShadowHome,
  resolveCodexHomeLayout,
} from "../provider/Drivers/CodexHomeLayout.ts";
import { ProviderDriverError } from "../provider/Errors.ts";

const DRIVER_KIND = ProviderDriverKind.make("codex");

const WINDOWS_SYMLINK_NOTE =
  "Keeping this provider's Codex sign-in separate needs symbolic links: on Windows, turn on Developer Mode.";

interface CodexInstance {
  readonly instanceId: ProviderInstanceId;
  readonly config: CodexSettings;
  readonly environment: ReadonlyArray<{ readonly name: string }> | undefined;
}

/**
 * The shadow home an added instance gets: `<stateDir>/providers/codex/<id>/shadow`, the folder
 * upstream's managed accounts use. None for the default `codex` instance, nor for one that names a
 * home (home path, shadow home path, or CODEX_HOME in its own environment).
 */
function instanceShadowHomePath(
  instance: CodexInstance,
  stateDir: string,
  path: Path.Path,
): string | undefined {
  const { config } = instance;
  if (instance.instanceId === "codex") return undefined;
  if (config.homePath.trim() || config.shadowHomePath.trim()) return undefined;
  const ownsHome = (instance.environment ?? []).some(
    (variable) => variable.name.toUpperCase() === "CODEX_HOME",
  );
  return ownsHome
    ? undefined
    : path.join(stateDir, "providers", "codex", instance.instanceId, "shadow");
}

/** The error text, with the Developer Mode hint when Windows refused a symbolic link. */
function shadowHomeErrorText(error: { readonly message: string }): string {
  const symlink =
    "_tag" in error &&
    error._tag === "CodexShadowHomeFileSystemError" &&
    "operation" in error &&
    error.operation === "symlink";
  return symlink ? `${error.message} ${WINDOWS_SYMLINK_NOTE}` : error.message;
}

// Shadow homes `config` set up, by path: every later materialize of one (the driver's and the
// adapter's, each from its own layout) keeps the files Codex wrote there.
const keptShadowHomes = new Set<string>();

/**
 * The Codex settings an instance runs with, from upstream's inherited home settings. An added
 * instance gets a shadow home linked to the shared one; when linking fails (no symlinks, or a
 * shared directory it already owns) that folder runs as a private home, sign-in still apart.
 */
export const config = Effect.fn("ForkCodexHome.config")(function* (
  inheritedHome: CodexSettings,
  instanceId: ProviderInstanceId,
  instanceConfig: CodexSettings,
  environment: ReadonlyArray<{ readonly name: string }> | undefined,
) {
  const { stateDir } = yield* ServerConfig.ServerConfig;
  const instance = { instanceId, config: instanceConfig, environment };
  const shadowHomePath = instanceShadowHomePath(instance, stateDir, yield* Path.Path);
  if (shadowHomePath === undefined) return inheritedHome;
  const shadowConfig = { ...inheritedHome, shadowHomePath };
  const shadowLayout = yield* resolveCodexHomeLayout(shadowConfig);
  const privateHome = shadowLayout.effectiveHomePath;
  if (privateHome === undefined) return inheritedHome;
  const usePrivateHome = <E extends { readonly message: string }>(cause: E) =>
    Effect.logWarning("Codex shared state is not linked; using a private Codex home.", {
      instanceId,
      cause: cause.message,
    }).pipe(Effect.as({ ...inheritedHome, homePath: privateHome, shadowHomePath: "" }));
  keptShadowHomes.add(privateHome);
  return yield* materializeCodexShadowHome(shadowLayout, true).pipe(
    Effect.as<CodexSettings>(shadowConfig),
    Effect.catchTags({
      CodexShadowHomeFileSystemError: (cause) =>
        cause.operation === "symlink" ? usePrivateHome(cause) : Effect.fail(cause),
      CodexShadowHomeEntryConflictError: usePrivateHome,
    }),
    Effect.mapError(
      (cause) =>
        new ProviderDriverError({
          driver: DRIVER_KIND,
          instanceId,
          detail: shadowHomeErrorText(cause),
          cause,
        }),
    ),
  );
});

/** For upstream's own materialize calls: a shadow home `config` set up keeps its local entries. */
export const keepsLocalEntries = (homeLayout: CodexHomeLayout): boolean =>
  homeLayout.mode === "authOverlay" &&
  homeLayout.effectiveHomePath !== undefined &&
  keptShadowHomes.has(homeLayout.effectiveHomePath);

/** As managed accounts do, so settings can warn when two instances share one auth.json. */
export const runtimePaths = (homeLayout: CodexHomeLayout) => ({
  runtimePaths: {
    homePath: homeLayout.sharedHomePath,
    shadowHomePath:
      homeLayout.mode === "authOverlay" ? (homeLayout.effectiveHomePath ?? null) : null,
  },
});

/**
 * The Codex settings a terminal of the instance runs with (upstream's decode as `config`), with an
 * added instance's shadow home filled in as `layout` does, so the terminal's CODEX_HOME is the
 * driver's. Without a state folder (callers that pass none) the settings stay as decoded.
 */
export function withCodexShadowHome(
  input: {
    readonly rawProviderInstanceId: string;
    readonly stateDir?: string;
    readonly path: Path.Path;
  },
  instance: { readonly environment?: ReadonlyArray<{ readonly name: string }> | undefined },
  config: Option.Option<CodexSettings>,
): Option.Option<CodexSettings> {
  if (Option.isNone(config) || input.stateDir === undefined) return config;
  const shadowHomePath = instanceShadowHomePath(
    {
      instanceId: ProviderInstanceId.make(input.rawProviderInstanceId),
      config: config.value,
      environment: instance.environment,
    },
    input.stateDir,
    input.path,
  );
  return shadowHomePath === undefined ? config : Option.some({ ...config.value, shadowHomePath });
}

/**
 * Name the real reason a managed Codex check failed when it is a Codex home problem (for example a
 * shadow home Windows refused to link). Other errors keep the plain text, so received data in an
 * error message never reaches clients.
 */
export function codexCheckFailureMessage(cause: unknown): string {
  const plain = "Could not check Codex right now. Retry, or reconnect in provider settings.";
  let current: unknown = cause;
  for (let depth = 0; depth < 3 && current instanceof Error; depth += 1) {
    const tag = "_tag" in current ? String(current._tag) : "";
    if (tag.startsWith("CodexShadowHome")) {
      const reason = shadowHomeErrorText(current).trim();
      if (!reason) return plain;
      const shown = reason.length > 300 ? `${reason.slice(0, 297)}...` : reason;
      const sentence = /[.!?]$/.test(shown) ? shown : `${shown}.`;
      return `Could not check Codex right now: ${sentence} Retry, or reconnect in provider settings.`;
    }
    current = current.cause;
  }
  return plain;
}
