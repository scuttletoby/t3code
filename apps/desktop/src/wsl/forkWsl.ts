import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as PlatformError from "effect/PlatformError";
import * as Stream from "effect/Stream";
import { readPin, rebuild, type ForkWslPin } from "../../../../scripts/lib/fork-wsl-stream.ts";
import type { WslRuntimeArchive } from "./DesktopWslEnvironment.ts";

export type { ForkWslPin };

function advice(pin: ForkWslPin) {
  return `Allow ${Math.ceil(pin.disk / 1048576)} MiB free in WSL and on its Windows drive per cold start. Retry or repair the Windows installation.`;
}

function manifestPin(text: string): unknown {
  return JSON.parse(text).forkWsl;
}

export const resolveForkWsl = Effect.fn("resolveForkWsl")(function* (
  env: {
    isPackaged: boolean;
    appPath: string;
    appVersion: string;
    runtimeInfo: { appArch: string };
    path: { join: (...parts: string[]) => string; basename: (p: string) => string };
  },
  windowsPath: string,
  hash: string | null,
) {
  if (!env.isPackaged || env.path.basename(env.appPath) !== "app.asar") return;
  const system = yield* FileSystem.FileSystem;
  const file = env.path.join(env.appPath, "package.json");
  return yield* system.readFileString(file).pipe(
    Effect.flatMap((text) =>
      Effect.try({
        try: () => {
          const forkWsl = manifestPin(text);
          if (forkWsl === "absent" || forkWsl === "full") return;
          const split = readPin(forkWsl, env.appVersion, env.runtimeInfo.appArch);
          if (split.sha256 !== hash)
            throw new Error(
              `Missing or incorrect ${windowsPath} or its .sha256 file. ${advice(split)}`,
            );
          return { windowsPath, sha256: hash, runtimeId: "sha256-" + hash, split };
        },
        catch: (cause) => String(cause),
      }),
    ),
    Effect.catch((error) =>
      Effect.succeed({
        _tag: "Failed",
        fatal: true,
        reason: `Cannot verify WSL metadata in ${file}. Repair the Windows installation. ${String(error)}`,
      } as const),
    ),
  );
});

export function forkSource(
  archive: WslRuntimeArchive,
  full: Stream.Stream<Uint8Array, PlatformError.PlatformError>,
) {
  const { split, windowsPath } = archive;
  if (!split) return { stream: full, verified: () => true };
  let verified = false;
  async function* bytes(pin: ForkWslPin) {
    yield* rebuild(windowsPath, pin);
    verified = true;
  }
  const stream = Stream.fromAsyncIterable(bytes(split), (cause) =>
    PlatformError.systemError({
      _tag: "InvalidData",
      module: "FileSystem",
      method: "read",
      pathOrDescriptor: windowsPath,
      description: String(cause),
      cause,
    }),
  );
  return { stream, verified: () => verified };
}

export function forkFailure(
  pin: ForkWslPin,
  failure: { ok: false; reason: string; timedOut?: boolean },
) {
  return { ...failure, reason: `wsl-runtime.tar.gz: ${failure.reason} ${advice(pin)}` };
}

export function forkCopyArgs(distro: readonly string[], file: string, pin: ForkWslPin) {
  return [
    ...distro,
    "--exec",
    "sh",
    "-ec",
    [
      'available=$(df -Pk "$(dirname "$1")" | awk \'END {print $4}\')',
      'if [ "$available" -lt "$2" ]; then echo "WSL has $available KiB free, need $2 KiB" >&2; exit 1; fi',
      'dd of="$1.part" bs=65536 conv=fsync status=none',
      'mv -T -- "$1.part" "$1"',
    ].join("\n"),
    "wsl-copy",
    file,
    String(Math.ceil(pin.disk / 1024)),
  ];
}

export function forkPreflight(result: Effect.Success<ReturnType<typeof resolveForkWsl>>) {
  if (!result) return {};
  return "_tag" in result ? { splitFailure: result } : { runtimeArchive: result };
}

// Check the cached executable before --version and reuse the hash in the installer's marker check.
export const cachedEntryDigest = [
  '  if [ "$1" = "$runtime_root" ] && [ -n "${verified_digest:-}" ]; then',
  '    echo "$verified_digest"',
  "    return",
  "  fi",
];
export const verifyBeforeRun = [
  "  verified_digest=",
  '  [ -f "$ready_marker" ] || return 1',
  '  verified_digest=$(runtime_server_entry_digest "$runtime_root") || return 1',
  '  [ -n "$verified_digest" ] && [ "$verified_digest" = "$(cat "$ready_marker")" ] || return 1',
];
