/**
 * Fork (dynamic slots D5): each agent kind's last run peaks in the state folder's `agent-peaks.json`,
 * so learned costs survive a restart. A missing or undecodable file holds no runs; a failed read or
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
     * Keeps `peaks` on disk (written atomically). The file is read again first: a newer server's
     * file is left as it is, from then on. Nothing is written after `load` could not read the file
     * or found a newer one. `false`: the read or write failed (logged, never raised), so the caller
     * tries again later; `true`: written, or left alone on purpose.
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

  const load = Effect.fn("AgentPeaksFile.load")(
    function* (rule: CapacityRule) {
      if (!(yield* fs.exists(filePath))) return {};
      const read = decodeAgentPeaks(rule, yield* fs.readFileString(filePath));
      if (read.newer) yield* newerFound;
      return read.peaks;
    },
    // A file that could not be read (EACCES, EIO) may hold runs this server never saw: not written.
    Effect.catchCause((cause) =>
      Effect.sync(() => {
        leftAlone = true;
      }).pipe(
        Effect.andThen(
          Effect.logWarning(
            "agent slots: the learned agent costs could not be read; start costs, and the file is left as it is",
            { filePath, cause },
          ),
        ),
        Effect.as<AgentPeaks>({}),
      ),
    ),
  );

  const save = Effect.fn("AgentPeaksFile.save")(
    function* (peaks: AgentPeaks) {
      if (leftAlone) return true;
      // A newer server may have written the file since `load`, or since the last write.
      if (
        (yield* fs.exists(filePath)) &&
        isNewerAgentPeaksFile(yield* fs.readFileString(filePath))
      ) {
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
