import type { ThreadId } from "@t3tools/contracts";
import { resolveProjectSettings } from "@t3tools/shared/projectSettings";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import { projectStopped } from "../fork/piLimitRecord.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { WorkspaceFolders } from "../workspace/WorkspaceFolders.ts";
import { ProjectStoreV2 } from "./ProjectStore.ts";
import { ProjectionStoreV2 } from "./ProjectionStore.ts";

// Resolve the thread that owns the call, including after a fork. A worktree
// stands in for its checkout, just as it does in RuntimePolicy.
export const makePiFolderPolicy = Effect.gen(function* () {
  const projection = yield* ProjectionStoreV2;
  const server = yield* Effect.serviceOption(ServerSettingsService);
  const projects = yield* Effect.serviceOption(ProjectStoreV2);
  const workspaces = yield* Effect.serviceOption(WorkspaceFolders);
  return (threadId: ThreadId) =>
    Effect.gen(function* () {
      if (Option.isNone(server)) return;
      const service = server.value;
      const permissions = service.permissionSettings
        ? yield* service.permissionSettings
        : { settings: yield* service.getSettings, t3Folders: [], t3Files: [] };
      if ("stopped" in permissions)
        return { limit: "only" as const, roots: [], stopped: permissions.stopped };
      const { settings, t3Folders, t3Files } = permissions;
      if (
        settings.piFolderLimit === "anywhere" &&
        !Object.values(settings.projectSettingsOverrides).some(
          (entry) => entry.piFolderLimit !== undefined,
        )
      )
        return { limit: settings.piFolderLimit, roots: [] };
      const thread = yield* projection.getThread(threadId);
      const limit = resolveProjectSettings(settings, thread.projectId).settings.piFolderLimit;
      if (limit === "only" && settings.projectSettingsOverrides[thread.projectId]?.piFolderLimit) {
        // Without a title it still stops, by the id.
        const project = Option.isNone(projects)
          ? Option.none()
          : yield* projects.value.get(thread.projectId).pipe(Effect.orElseSucceed(Option.none));
        const title = Option.isNone(project) ? thread.projectId : project.value.title;
        return { limit, roots: [], stopped: projectStopped(title) };
      }
      if (limit !== "ask") return { limit, roots: [] };
      if (Option.isNone(projects) || Option.isNone(workspaces)) return;
      const project = yield* projects.value.get(thread.projectId);
      if (Option.isNone(project)) return;
      const workspace = yield* workspaces.value.forThread(thread);
      return {
        limit,
        roots: [thread.worktreePath ?? project.value.workspaceRoot, ...workspace.extraRoots],
        t3Folders,
        t3Files,
      };
    }).pipe(Effect.orElseSucceed(() => undefined));
});
