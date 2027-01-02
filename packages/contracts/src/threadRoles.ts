/**
 * Fork (calm sidebar): which thread holds a role, as a person-only settings pointer (one orchestrator
 * per project). A pointer can outlive its thread: readers check the thread and treat a failing one
 * as "no role". Docs: docs/fork/README.md, `server.threadRoles`. The rule that checks a thread is
 * threadRolesRule.ts (it reads orchestrationV2.ts, which this settings module may not import).
 */
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as SchemaTransformation from "effect/SchemaTransformation";

import { ProjectId, ThreadId } from "./baseSchemas.ts";

/**
 * The role pointers: the assistant thread, one orchestrator per project, and (fork issue 1533) each
 * sub-orchestrator's orchestrator, absent in a file that never set one. Each field has its default
 * (the writer saves sparse). A key not known here (a newer server's role) is kept, so a save never
 * drops it; the type stays closed to catch misspellings.
 */
const ThreadRolesFields = Schema.Struct({
  assistant: Schema.NullOr(ThreadId).pipe(Schema.withDecodingDefault(Effect.succeed(null))),
  orchestrators: Schema.Record(ProjectId, ThreadId).pipe(
    Schema.withDecodingDefault(Effect.succeed({})),
  ),
  subOrchestrators: Schema.optionalKey(Schema.Record(ThreadId, ThreadId)),
  /**
   * `gardeners` (fork issue 1548): a gardener thread to its project's orchestrator thread, one per
   * project; absent in a file that never set one.
   */
  gardeners: Schema.optionalKey(Schema.Record(ThreadId, ThreadId)),
});
export const ThreadRoles: Schema.Codec<
  typeof ThreadRolesFields.Type,
  typeof ThreadRolesFields.Encoded
> = Schema.StructWithRest(ThreadRolesFields, [Schema.Record(Schema.String, Schema.Unknown)]);
export type ThreadRoles = typeof ThreadRoles.Type;

/** No roles: upstream's behaviour, and what an old settings file reads as. */
export const EMPTY_THREAD_ROLES: ThreadRoles = { assistant: null, orchestrators: {} };

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** A text a thread or project id may be: non-blank, without outer spaces. */
const isIdText = (value: unknown): value is string =>
  typeof value === "string" && value.length > 0 && value.trim() === value;

/**
 * The settings file's `threadRoles`, read leniently like `hiddenThreadTags`: a bad entry drops
 * alone, so a hand edit never resets the other settings. Not an object (or missing): no roles. A bad
 * `assistant` reads as none; an orchestrator entry whose key or value is not an id is dropped. Any
 * other key is kept as written (a newer server's role, see {@link ThreadRoles}).
 */
function readThreadRoles(raw: unknown): {
  readonly assistant: string | null;
  readonly orchestrators: { readonly [projectId: string]: string };
  readonly subOrchestrators?: { readonly [threadId: string]: string };
  readonly gardeners?: { readonly [threadId: string]: string };
} {
  if (!isRecord(raw)) return { assistant: null, orchestrators: {} };
  const idPairs = (value: unknown) =>
    Object.fromEntries(
      Object.entries(isRecord(value) ? value : {}).filter(
        (entry): entry is [string, string] => isIdText(entry[0]) && isIdText(entry[1]),
      ),
    );
  const known = new Set(["assistant", "orchestrators", "subOrchestrators", "gardeners"]);
  return {
    ...Object.fromEntries(Object.entries(raw).filter(([key]) => !known.has(key))),
    assistant: isIdText(raw.assistant) ? raw.assistant : null,
    orchestrators: idPairs(raw.orchestrators),
    ...(isRecord(raw.subOrchestrators) ? { subOrchestrators: idPairs(raw.subOrchestrators) } : {}),
    ...(isRecord(raw.gardeners) ? { gardeners: idPairs(raw.gardeners) } : {}),
  };
}

/**
 * The orchestrator `threadId` works under as a sub-orchestrator, or `null`: its mark counts while the
 * thread it names is some project's orchestrator (of any project, fork issue 3308) and the marked
 * thread is not one itself. The one rule; the caller checks that the threads are there.
 */
export function subOrchestratorLead(
  roles: {
    readonly orchestrators: { readonly [projectId: string]: string };
    readonly subOrchestrators?: { readonly [threadId: string]: string };
  },
  threadId: string,
): string | null {
  const marks = roles.subOrchestrators;
  const lead = marks !== undefined && Object.hasOwn(marks, threadId) ? marks[threadId]! : null;
  const orchestrators = Object.values(roles.orchestrators);
  return lead !== null && orchestrators.includes(lead) && !orchestrators.includes(threadId)
    ? lead
    : null;
}

/** {@link ThreadRoles} as the settings file holds it: read by {@link readThreadRoles}. */
export const ThreadRolesFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    ThreadRoles,
    SchemaTransformation.transform({
      decode: (raw: unknown): typeof ThreadRoles.Encoded => readThreadRoles(raw),
      encode: (roles: typeof ThreadRoles.Encoded): unknown => roles,
    }),
  ),
  Schema.withDecodingDefault(Effect.succeed(EMPTY_THREAD_ROLES)),
);

/**
 * A save's change to the roles. A field left out keeps its value. `assistant: null` removes the
 * assistant; an orchestrator entry is set or (`null`) removed on its own, so two people changing
 * different projects at once keep both (a sub-orchestrator entry the same way). Strict: a bad id is refused. The server also refuses a
 * pointer to a thread that cannot hold the role (fork/threadRoleTargets.ts).
 */
export const ThreadRolesPatch = Schema.Struct({
  assistant: Schema.optionalKey(Schema.NullOr(ThreadId)),
  orchestrators: Schema.optionalKey(Schema.Record(ProjectId, Schema.NullOr(ThreadId))),
  /** A sub-orchestrator thread to its orchestrator thread, set or (`null`) removed on its own. */
  subOrchestrators: Schema.optionalKey(Schema.Record(ThreadId, Schema.NullOr(ThreadId))),
  /** A gardener thread to its orchestrator thread, set or (`null`) removed on its own. */
  gardeners: Schema.optionalKey(Schema.Record(ThreadId, Schema.NullOr(ThreadId))),
});
export type ThreadRolesPatch = typeof ThreadRolesPatch.Type;
