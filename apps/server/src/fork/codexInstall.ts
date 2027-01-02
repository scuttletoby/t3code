import * as Effect from "effect/Effect";
import { probeCodexCliVersion } from "../provider/CodexProvider.ts";
import * as Spawner from "effect/process/ChildProcessSpawner";

type Failure<E> = (driver: "codex", operation: string, detail: string) => E;

export function verify<E>(
  executablePath: string,
  environment: NodeJS.ProcessEnv,
  cwd: string,
  spawner: Spawner.ChildProcessSpawner["Service"],
  fail: Failure<E>,
) {
  return probeCodexCliVersion({ binaryPath: executablePath, environment, cwd }).pipe(
    Effect.provideService(Spawner.ChildProcessSpawner, spawner),
    Effect.flatMap((version) =>
      version === null
        ? Effect.fail(
            fail(
              "codex",
              "verify",
              "Codex did not return a valid version. Check the executable on the server.",
            ),
          )
        : Effect.succeed({ executablePath, version }),
    ),
  );
}

export function checkDownload<E>(
  driver: string,
  platform: NodeJS.Platform,
  customCommand: unknown,
  fail: Failure<E>,
) {
  return (code: number) => {
    if (driver !== "codex" || platform === "win32" || customCommand) return Effect.void;
    if (code === 127)
      return Effect.fail(
        fail(
          "codex",
          "install",
          "Codex setup needs curl and sh on the server. Install them and try again.",
        ),
      );
    if (code === 69)
      return Effect.fail(
        fail(
          "codex",
          "install",
          "Could not download the Codex installer. Check the server’s network connection and try again.",
        ),
      );
    return Effect.void;
  };
}
