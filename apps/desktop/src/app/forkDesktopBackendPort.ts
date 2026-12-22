// Fork: the desktop backend keeps the port it last served on, so links other environments
// made to it stay reachable after a restart. Upstream scans from 3773 on every start, so anything
// holding 3773 at that moment (WSL's localhost relay, say) moves it.
import * as NetService from "@t3tools/shared/Net";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";

import * as DesktopEnvironment from "./DesktopEnvironment.ts";
import * as DesktopObservability from "./DesktopObservability.ts";

const STORED_PORT_FILE = "fork-desktop-backend-port.json";
// The hosts upstream's scan probes: a stored port is reused only where the scan would take it.
const PROBE_HOSTS = ["127.0.0.1", "0.0.0.0", "::"] as const;

const StoredPort = Schema.fromJsonString(
  Schema.Struct({ port: Schema.Int.check(Schema.isBetween({ minimum: 1, maximum: 65_535 })) }),
);
const decodeStoredPort = Schema.decodeUnknownOption(StoredPort);
const encodeStoredPort = Schema.encodeEffect(StoredPort);

const { logInfo, logWarning } = DesktopObservability.makeComponentLogger("desktop-bootstrap");

const storedPortPath = Effect.gen(function* () {
  const path = yield* Path.Path;
  const environment = yield* DesktopEnvironment.DesktopEnvironment;
  return path.join(environment.stateDir, STORED_PORT_FILE);
});

/** The port this app last served on, when it is free on every host the scan probes. */
export const storedSelection = Effect.fn("ForkDesktopBackendPort.storedSelection")(function* () {
  const fileSystem = yield* FileSystem.FileSystem;
  const text = yield* fileSystem
    .readFileString(yield* storedPortPath)
    .pipe(Effect.orElseSucceed(() => ""));
  const stored = decodeStoredPort(text);
  if (Option.isNone(stored)) return Option.none();

  const { port } = stored.value;
  const net = yield* NetService.NetService;
  for (const host of PROBE_HOSTS) {
    if (!(yield* net.canListenOnHost(port, host))) {
      yield* logWarning("backend port this app last served on is taken; scanning for another", {
        port,
        host,
      });
      return Option.none();
    }
  }
  yield* logInfo("reusing the backend port this app last served on", { port });
  return Option.some({ port, selectedByScan: false } as const);
});

/** Remembers the port the scan chose. A failed write only costs the next start its reuse. */
export const remember = Effect.fn("ForkDesktopBackendPort.remember")(function* (port: number) {
  const fileSystem = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const target = yield* storedPortPath;
  const temporary = `${target}.${process.pid}.tmp`;
  yield* Effect.gen(function* () {
    yield* fileSystem.makeDirectory(path.dirname(target), { recursive: true });
    yield* fileSystem.writeFileString(temporary, `${yield* encodeStoredPort({ port })}\n`);
    yield* fileSystem.rename(temporary, target);
  }).pipe(
    Effect.catch((cause) =>
      logWarning("could not remember the backend port", { port, cause: String(cause) }),
    ),
  );
});
