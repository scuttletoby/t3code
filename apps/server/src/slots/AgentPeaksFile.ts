/**
 * Fork (dynamic slots D5): the slot gate keeps each agent kind's last run peaks in the state folder's
 * `agent-peaks.json`, so learned agent costs survive a restart. A missing or undecodable file holds
 * no runs (the start costs); a failed read or write is logged and the gate goes on from memory.
 */
import type { CapacityRule } from "@t3tools/shared/capacityRule";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import { type AgentPeaks, decodeAgentPeaks, encodeAgentPeaks } from "@t3tools/shared/slotObserve";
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
    /** Keeps `peaks` on disk (written atomically); a failed write is logged, never raised. */
    readonly save: (peaks: AgentPeaks) => Effect.Effect<void>;
  }
>()("t3/slots/AgentPeaksFile") {}

const make = Effect.gen(function* () {
  const config = yield* ServerConfig.ServerConfig;
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const platform = yield* HostProcess.Platform;
  const filePath = path.join(config.stateDir, AGENT_PEAKS_FILE);

  const load = Effect.fn("AgentPeaksFile.load")(
    function* (rule: CapacityRule) {
      if (!(yield* fs.exists(filePath))) return {};
      return decodeAgentPeaks(rule, yield* fs.readFileString(filePath));
    },
    Effect.catchCause((cause) =>
      Effect.logWarning("agent slots: the learned agent costs could not be read; start costs", {
        filePath,
        cause,
      }).pipe(Effect.as<AgentPeaks>({})),
    ),
  );

  const save = (peaks: AgentPeaks) =>
    writeFileStringAtomically({ filePath, contents: encodeAgentPeaks(peaks) }).pipe(
      Effect.provideService(FileSystem.FileSystem, fs),
      Effect.provideService(Path.Path, path),
      Effect.provideService(HostProcess.Platform, platform),
      Effect.catchCause((cause) =>
        Effect.logWarning("agent slots: the learned agent costs could not be kept on disk", {
          filePath,
          cause,
        }),
      ),
    );

  return { load, save };
});

/** The file in the server's state folder (`ServerConfig.stateDir`). */
export const layer = Layer.effect(AgentPeaksFile, make);
