/**
 * Fork (host tools, issue 885): host_read, host_stat and host_list are listed and callable only for a thread whose
 * project `hostTools.projects` names (none by default), so no other agent pays for them. A call with no thread (a
 * linked machine's, at the computer) is not asked here: the computer checks it (hostReadTools.ts).
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import type { ThreadId } from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as SqlClient from "effect/sql/SqlClient";

import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ServerSettingsService from "../serverSettings.ts";

export const HOST_TOOLS_OFF = (tool: string) =>
  `T3 refused "${tool}": host tools are off for this thread's project (Settings → Fork → Host tools). Ask the user to turn them on; nothing else changes.`;

/** How long one thread's answer is reused: a list request asks once per tool. */
export const REUSE_MS = 5_000;
const MAX_THREADS = 1024;
/** Each thread's last answer; `tool_search` reads it (no answer yet: hidden). */
const answers = new Map<string, { readonly on: boolean; readonly until: number }>();

/** `tool_search`'s filter for the host tools: only once a check found the thread's project allowed. */
export const hostToolsSearchable = (threadId: string): boolean =>
  answers.get(threadId)?.on === true;

/** The check of one thread: its project is in `hostTools.projects`. Unreadable settings or thread: off. */
export const makeHostToolsOn = Effect.gen(function* () {
  const settingsService = yield* Effect.serviceOption(ServerSettingsService.ServerSettingsService);
  const sql = yield* Effect.serviceOption(SqlClient.SqlClient);
  const store = Option.isSome(sql)
    ? yield* ProjectionStore.ProjectionStoreV2.pipe(
        // Upstream's store layer needs a Digest; this read builds its own store.
        Effect.provide(ProjectionStore.layer.pipe(Layer.provide(NodeCrypto.layerDigest))),
        Effect.provideService(SqlClient.SqlClient, sql.value),
      )
    : undefined;
  return Effect.fnUntraced(function* (threadId: ThreadId) {
    const now = yield* Clock.currentTimeMillis;
    const recent = answers.get(threadId);
    if (recent !== undefined && recent.until > now) return recent.on;
    let on = false;
    if (store !== undefined && Option.isSome(settingsService)) {
      const thread = yield* store.findThread(threadId).pipe(Effect.orElseSucceed(() => null));
      const settings = yield* settingsService.value.getSettings.pipe(Effect.option);
      if (thread !== null && Option.isSome(settings)) {
        const hostTools = settings.value.hostTools;
        on =
          !Object.hasOwn(hostTools, "unreadable") && hostTools.projects.includes(thread.projectId);
      }
    }
    answers.delete(threadId);
    answers.set(threadId, { on, until: now + REUSE_MS });
    for (const oldest of answers.keys()) {
      if (answers.size <= MAX_THREADS) break;
      answers.delete(oldest);
    }
    return on;
  });
});

export const __testing = { clear: () => answers.clear() };
