/**
 * Fork (dynamic slots D5): each agent kind's last run peaks, with when each run ended (a cost counts
 * the last 24 hours), in the state folder's `agent-peaks.json`, so learned costs survive a restart. A missing or undecodable file holds no runs; a failed read or
 * write is logged and the gate goes on from memory. A file this server could not read, or a newer
 * server's (found at load or at any later write), is never written over.
 */
import type { CapacityRule } from "@t3tools/shared/capacityRule";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import {
  type AgentPeaks,
  decodeAgentPeaks,
  encodeAgentPeaks,
  isNewerAgentPeaksFile,
} from "@t3tools/shared/slotObserve";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import * as ServerConfig from "../config.ts";

/** The file's name in the server's state folder. */
export const AGENT_PEAKS_FILE = "agent-peaks.json";

export class AgentPeaksFile extends Context.Service<
  AgentPeaksFile,
  {
    /** The peaks kept on disk for `rule`'s agent kinds; none when there is no file to read. */
    readonly load: (rule: CapacityRule) => Effect.Effect<AgentPeaks>;
    /**
     * Keeps `peaks` on disk (atomically), never over a file `load` or this read-again could not
     * read or found newer: that one is left alone from then on (logged once). `false`: the write
     * failed (logged, never raised), so the caller tries again later; `true`: written or left alone.
     */
    readonly save: (peaks: AgentPeaks) => Effect.Effect<boolean>;
  }
>()("t3/slots/AgentPeaksFile") {}

const make = Effect.gen(function* () {
  const config = yield* ServerConfig.ServerConfig;
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const platform = yield* HostProcess.Platform;
  const filePath = path.join(config.stateDir, AGENT_PEAKS_FILE);
  /** The file is not this server's to write: `load` could not read it, or a newer server's. */
  let leftAlone = false;
  const newerFound = Effect.sync(() => {
    leftAlone = true;
  }).pipe(
    Effect.andThen(
      Effect.logWarning(
        "agent slots: the learned agent costs were kept by a newer server; start costs, and the file is left as it is",
        { filePath },
      ),
    ),
  );

  /** The file could not be read: it is left as it is from now on, and learned costs stay in memory. */
  const unreadable = (cause: unknown, costs = "") =>
    Effect.sync(() => {
      leftAlone = true;
    }).pipe(
      Effect.andThen(
        Effect.logWarning(
          `agent slots: the learned agent costs could not be read; ${costs}the file is left as it is`,
          { filePath, cause },
        ),
      ),
    );

  const load = Effect.fn("AgentPeaksFile.load")(
    function* (rule: CapacityRule) {
      if (!(yield* fs.exists(filePath))) return {};
      const read = decodeAgentPeaks(rule, yield* fs.readFileString(filePath));
      if (read.newer) yield* newerFound;
      return read.peaks;
    },
    // A file that could not be read (EACCES, EIO) may hold runs this server never saw: not written.
    Effect.catchCause((cause) =>
      unreadable(cause, "start costs, and ").pipe(Effect.as<AgentPeaks>({})),
    ),
  );

  const save = Effect.fn("AgentPeaksFile.save")(
    function* (peaks: AgentPeaks) {
      if (leftAlone) return true;
      // A newer server may have written the file since `load`, or since the last write. A file that
      // can no longer be read (mode changed, EIO) is left as at `load`: memory only, logged once.
      const newer = yield* fs.exists(filePath).pipe(
        Effect.flatMap((exists) => (exists ? fs.readFileString(filePath) : Effect.succeed(""))),
        Effect.map(isNewerAgentPeaksFile),
        Effect.catchCause((cause) => unreadable(cause).pipe(Effect.as(null))),
      );
      if (newer === null) return true;
      if (newer) {
        yield* newerFound;
        return true;
      }
      yield* writeFileStringAtomically({ filePath, contents: encodeAgentPeaks(peaks) });
      return true;
    },
    Effect.provideService(FileSystem.FileSystem, fs),
    Effect.provideService(Path.Path, path),
    Effect.provideService(HostProcess.Platform, platform),
    Effect.catchCause((cause) =>
      Effect.logWarning("agent slots: the learned agent costs could not be kept on disk", {
        filePath,
        cause,
      }).pipe(Effect.as(false)),
    ),
  );

  return { load, save };
});

/** The file in the server's state folder (`ServerConfig.stateDir`). */
export const layer = Layer.effect(AgentPeaksFile, make);
