/**
 * Fork: what the relay and a phone's lock screen learn about work on a computer with a protected
 * project: that there is some, and its state. The names are taken out where the threads are read,
 * so nothing behind it can send one.
 */
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import type { AgentAwarenessSource } from "../relay/AgentAwarenessRelay.ts";
import * as ServerSettings from "../serverSettings.ts";
import { protectedRecordOf } from "./protectedRecord.ts";

const PROJECT = "Work";
const THREAD = "A task";
/** The relay refuses an empty model name. */
const MODEL = "Agent";

/** `source` with no name in it while there is a record; otherwise undefined. */
export const withoutNames = Effect.fn("ProtectedPush.withoutNames")(function* (
  source: AgentAwarenessSource,
) {
  const settings = yield* ServerSettings.ServerSettingsService;
  if (protectedRecordOf(settings).kind === "none") return undefined;
  const { threads, projects } = source;
  return {
    threads: {
      streamReactorEvents: threads.streamReactorEvents,
      getAgentAwarenessSnapshot: (...input) =>
        threads.getAgentAwarenessSnapshot(...input).pipe(
          Effect.map((snapshot) => ({
            ...snapshot,
            threads: snapshot.threads.map((thread) => ({
              ...thread,
              title: THREAD,
              modelSelection: { ...thread.modelSelection, model: MODEL },
            })),
          })),
        ),
    },
    projects: {
      getById: (id) =>
        projects
          .getById(id)
          .pipe(Effect.map(Option.map((project) => ({ ...project, title: PROJECT })))),
      snapshot: projects.snapshot.pipe(
        Effect.map((snapshot) => ({
          ...snapshot,
          projects: snapshot.projects.map((project) => ({ ...project, title: PROJECT })),
        })),
      ),
    },
  } satisfies AgentAwarenessSource;
});
