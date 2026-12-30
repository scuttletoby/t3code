// Fork: desktop update offer pacing (`desktopUpdatesOncePerDay`, a client setting). A person's own
// "Check for updates" always checks. Off by default on new installs; when on, automatic
// checks offer at most one update in 24 hours.
import {
  ClientSettingsSchema,
  type ClientSettings,
  type DesktopUpdateState,
} from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

import * as DesktopEnvironment from "../app/DesktopEnvironment.ts";
import * as DesktopObservability from "../app/DesktopObservability.ts";
import * as DesktopClientSettings from "../settings/DesktopClientSettings.ts";

const PACE_FILE = "fork-desktop-update-pace.json";
const ONE_DAY = Duration.toMillis("24 hours");

const Pace = Schema.Struct({
  /** The build last offered and when; `null` before the first offer. */
  lastOffer: Schema.NullOr(Schema.Struct({ version: Schema.String, at: Schema.Finite })),
});
type Pace = typeof Pace.Type;
const PaceJson = Schema.fromJsonString(Pace);
const decodePace = Schema.decodeUnknownOption(PaceJson);
const encodePace = Schema.encodeEffect(PaceJson);
const defaultClientSettings: ClientSettings = Schema.decodeSync(ClientSettingsSchema)({});

const { logWarning } = DesktopObservability.makeComponentLogger("desktop-updater");

const offeredVersion = (state: DesktopUpdateState) =>
  state.status === "available" || state.status === "manual" || state.status === "downloaded"
    ? (state.downloadedVersion ?? state.availableVersion)
    : null;

export const make = Effect.gen(function* () {
  const fileSystem = yield* FileSystem.FileSystem;
  const environment = yield* DesktopEnvironment.DesktopEnvironment;
  // Only the app's own layer has it; without it every build is offered, as upstream does.
  const clientSettings = yield* Effect.serviceOption(DesktopClientSettings.DesktopClientSettings);
  const pacePath = environment.path.join(environment.stateDir, PACE_FILE);

  const write = (next: Pace) => {
    const temporary = `${pacePath}.${process.pid}.tmp`;
    return Effect.gen(function* () {
      yield* fileSystem.makeDirectory(environment.stateDir, { recursive: true });
      yield* fileSystem.writeFileString(temporary, `${yield* encodePace(next)}\n`);
      yield* fileSystem.rename(temporary, pacePath);
    }).pipe(
      Effect.catch((cause) =>
        logWarning("could not save when the last update was offered", { cause: String(cause) }),
      ),
    );
  };

  let pace: Pace = { lastOffer: null };
  if (Option.isSome(clientSettings)) {
    const text = yield* fileSystem.readFileString(pacePath).pipe(Effect.option);
    if (Option.isSome(text)) {
      pace = Option.getOrElse(decodePace(text.value), () => pace);
    } else {
      yield* write(pace);
    }
  }

  const oncePerDay = Option.match(clientSettings, {
    onNone: () => Effect.succeed(false),
    onSome: (settings) =>
      settings.get.pipe(
        Effect.map(
          Option.match({
            onNone: () => defaultClientSettings.desktopUpdatesOncePerDay,
            onSome: (s) => s.desktopUpdatesOncePerDay,
          }),
        ),
        // Settings that cannot be read never hold an update back.
        Effect.orElseSucceed(() => false),
      ),
  });

  /** Remembers a build the app shows now, once. */
  const noteOffer = Effect.fn("desktop.updates.forkPace.noteOffer")(function* (
    state: DesktopUpdateState,
  ) {
    const version = offeredVersion(state);
    if (Option.isNone(clientSettings) || version === null || version === pace.lastOffer?.version) {
      return;
    }
    pace = { lastOffer: { version, at: yield* Clock.currentTimeMillis } };
    yield* write(pace);
  });

  /**
   * True when an automatic check must wait for the day to pass. Nothing else is lost: the updater
   * itself waits a day before it retries a failed background download.
   */
  const holds = Effect.fn("desktop.updates.forkPace.holds")(function* (state: DesktopUpdateState) {
    yield* noteOffer(state);
    if (pace.lastOffer === null || !(yield* oncePerDay)) return false;
    const age = (yield* Clock.currentTimeMillis) - pace.lastOffer.at;
    // A clock set back reads as a negative age: check, rather than wait for it to catch up.
    return age >= 0 && age < ONE_DAY;
  });

  return { holds, noteOffer } as const;
});
