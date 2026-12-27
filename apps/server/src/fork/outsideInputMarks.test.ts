/**
 * Fork (issue 885, host tools): a thread marked outside input keeps the read host tools at most in
 * what it starts. A launched thread carries the mark on itself (or the launch is refused), a child
 * of an unreadable thread counts as marked while any thread is, and a deleted thread's mark moves
 * to its live children before it is removed.
 */
import { describe, expect, it } from "@effect/vitest";
import { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  HOST_TOOLS_OUTSIDE_INPUT_ALL,
  HOST_TOOLS_OUTSIDE_INPUT_MAX,
  hostToolsAccess,
  ServerSettings as ServerSettingsSchema,
  ServerSettingsError,
} from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Layer from "effect/Layer";
import * as Schema from "effect/Schema";

import * as ServerSettings from "../serverSettings.ts";
import type { FindThread, LineageThread } from "./claudeMcpProfile.ts";
import {
  makeOutsideInputCarry,
  makeOutsideInputClearer,
  outsideInputCause,
  outsideInputLineage,
} from "./outsideInputMarks.ts";

const PROJECT = ProjectId.make("project:a");
type Settings = Parameters<typeof ServerSettings.layerTest>[0];

const thread = (id: string, parent: string | null, deletedAt: string | null = null) =>
  ({
    id: ThreadId.make(id),
    projectId: PROJECT,
    lineage: {
      parentThreadId: parent === null ? null : ThreadId.make(parent),
      relationshipToParent: parent === null ? null : "subagent",
      rootThreadId: ThreadId.make(id),
    },
    deletedAt,
  }) as unknown as LineageThread;

/** A store of `threads`; any other id is not there. */
const storeOf =
  (...threads: ReadonlyArray<LineageThread>): FindThread =>
  (id) =>
    Effect.succeed(threads.find((candidate) => candidate.id === id) ?? null);

const ROOT = thread("thread:root", null);
const CHILD = thread("thread:child", "thread:root");
const GRANDCHILD = thread("thread:grandchild", "thread:child");
const STORE = storeOf(ROOT, CHILD, GRANDCHILD);

const decodeSettings = Schema.decodeUnknownSync(ServerSettingsSchema);
const writeAccess = (marks: unknown, threads: ReadonlyArray<string>, complete: boolean) =>
  hostToolsAccess(decodeSettings({ hostTools: { projects: [PROJECT] } }).hostTools, {
    environmentId: "env-pc",
    projectId: PROJECT,
    now: Date.parse("2026-11-29T12:00:00Z"),
    tool: "write",
    lineage: { threads, complete },
    outsideInput: decodeSettings({ hostToolsOutsideInput: marks }).hostToolsOutsideInput,
  });

describe("outsideInputLineage", () => {
  it.effect("reads a thread's ids up to its top thread", () =>
    Effect.gen(function* () {
      expect(yield* outsideInputLineage(ROOT, STORE)).toEqual({
        threads: ["thread:root"],
        complete: true,
      });
      expect(yield* outsideInputLineage(GRANDCHILD, STORE)).toEqual({
        threads: ["thread:grandchild", "thread:child", "thread:root"],
        complete: true,
      });
    }),
  );

  it.effect("stops at a parent that is gone, unreadable or repeats: not complete", () =>
    Effect.gen(function* () {
      // Gone from the store.
      expect(yield* outsideInputLineage(GRANDCHILD, storeOf(GRANDCHILD))).toEqual({
        threads: ["thread:grandchild", "thread:child"],
        complete: false,
      });
      // No store to read it from.
      expect(yield* outsideInputLineage(CHILD, undefined)).toEqual({
        threads: ["thread:child", "thread:root"],
        complete: false,
      });
      const loopA = thread("thread:a", "thread:b");
      const loopB = thread("thread:b", "thread:a");
      const looped = yield* outsideInputLineage(loopA, storeOf(loopA, loopB));
      expect(looped.complete).toBe(false);
    }),
  );

  it.effect("reads through a deleted parent the store still has, up to its top thread", () =>
    Effect.gen(function* () {
      const deletedChild = thread("thread:child", "thread:root", "2026-11-29T10:00:00Z");
      const lineage = yield* outsideInputLineage(GRANDCHILD, storeOf(ROOT, deletedChild));
      expect(lineage).toEqual({
        threads: ["thread:grandchild", "thread:child", "thread:root"],
        complete: true,
      });
      // Nothing marked: the deleted parent counts as unmarked, so a write goes.
      expect(writeAccess({}, lineage.threads, lineage.complete)).toEqual({ ok: true });
      // A mark above the deleted parent still reaches the child.
      expect(writeAccess({ "thread:root": true }, lineage.threads, true)).toMatchObject({
        ok: false,
        thread: "thread:root",
      });
      // The deleted parent's own mark, while it is not moved yet, reaches it too.
      expect(writeAccess({ "thread:child": true }, lineage.threads, true)).toMatchObject({
        ok: false,
        thread: "thread:child",
      });
    }),
  );
});

describe("outsideInputCause", () => {
  it("names a mark of the lineage's own, or the thread it stops at; * alone is not carried", () => {
    const lineage = { threads: ["thread:child", "thread:root"], complete: true };
    expect(outsideInputCause({ "thread:root": true }, lineage)).toEqual({
      marked: "thread:root",
    });
    expect(outsideInputCause({}, lineage)).toBeUndefined();
    expect(outsideInputCause({ [HOST_TOOLS_OUTSIDE_INPUT_ALL]: true }, lineage)).toBeUndefined();
    // An unreadable thread counts while some thread is marked; with none marked, nothing can be.
    expect(outsideInputCause({ "thread:other": true }, { ...lineage, complete: false })).toEqual({
      unread: "thread:root",
    });
    expect(outsideInputCause({}, { ...lineage, complete: false })).toBeUndefined();
    // `everyThread` (a start `*` does not reach) counts `*` as the mark.
    expect(
      outsideInputCause({ [HOST_TOOLS_OUTSIDE_INPUT_ALL]: true }, lineage, { everyThread: true }),
    ).toEqual({ marked: HOST_TOOLS_OUTSIDE_INPUT_ALL });
    expect(outsideInputCause({}, lineage, { everyThread: true })).toBeUndefined();
    // Inherited names are not marks; an own `__proto__` key is.
    const proto = { threads: ["__proto__"], complete: true };
    expect(outsideInputCause({}, proto)).toBeUndefined();
    expect(
      outsideInputCause(JSON.parse('{"__proto__": true}') as Record<string, true>, proto),
    ).toEqual({ marked: "__proto__" });
  });
});

/** The carry over `STORE` with these settings; `marks` reads the settings after the calls. */
const withCarry = <A, E>(
  settings: Settings,
  use: (carry: Effect.Success<ReturnType<typeof makeOutsideInputCarry>>) => Effect.Effect<A, E>,
) =>
  Effect.gen(function* () {
    const service = yield* ServerSettings.ServerSettingsService;
    const carry = yield* makeOutsideInputCarry(STORE);
    const exit = yield* Effect.exit(use(carry));
    const marks = (yield* service.getSettings).hostToolsOutsideInput;
    return { exit, marks };
  }).pipe(Effect.provide(ServerSettings.layerTest(settings)));

const NEW = ThreadId.make("thread:new");

const failure = (exit: Exit.Exit<unknown, unknown>) =>
  Exit.isFailure(exit) ? JSON.stringify(exit.cause) : undefined;

describe("makeOutsideInputCarry", () => {
  it.effect("marks a thread a marked lineage launches, before it starts", () =>
    Effect.gen(function* () {
      const marked = { hostToolsOutsideInput: { "thread:root": true } } as Settings;
      for (const launcher of [ROOT, GRANDCHILD]) {
        const { exit, marks } = yield* withCarry(marked, (carry) =>
          carry.carry(launcher, NEW, "the new thread"),
        );
        expect(Exit.isSuccess(exit)).toBe(true);
        expect(marks).toEqual({ "thread:root": true, "thread:new": true });
        // The launched top-level thread may not write, though it has no parent.
        expect(writeAccess(marks, [NEW], true)).toMatchObject({ ok: false, thread: NEW });
      }
    }),
  );

  it.effect("runs again: a second carry for the same thread changes nothing", () =>
    Effect.gen(function* () {
      const settings = { hostToolsOutsideInput: { "thread:root": true } } as Settings;
      const { exit, marks } = yield* withCarry(settings, (carry) =>
        Effect.andThen(
          carry.carry(ROOT, NEW, "the new thread"),
          carry.carry(ROOT, NEW, "the new thread"),
        ),
      );
      expect(Exit.isSuccess(exit)).toBe(true);
      expect(marks).toEqual({ "thread:root": true, "thread:new": true });
    }),
  );

  it.effect("marks a thread launched by a thread whose parent is gone, while any is marked", () =>
    Effect.gen(function* () {
      const orphan = thread("thread:orphan", "thread:gone");
      const other = { hostToolsOutsideInput: { "thread:other": true } } as Settings;
      const marked = yield* withCarry(other, (carry) => carry.carry(orphan, NEW, "the new thread"));
      expect(Exit.isSuccess(marked.exit)).toBe(true);
      expect(marked.marks).toEqual({ "thread:other": true, "thread:new": true });
      // No thread marked at all (the default): nothing to carry, nothing saved.
      const none = yield* withCarry({}, (carry) => carry.carry(orphan, NEW, "the new thread"));
      expect(Exit.isSuccess(none.exit)).toBe(true);
      expect(none.marks).toEqual({});
    }),
  );

  it.effect("with nothing marked, a child of a deleted thread starts anywhere, marks nothing", () =>
    Effect.gen(function* () {
      // The thread above was deleted (not marked, or its mark moved to this child).
      const deletedRoot = thread("thread:root", null, "2026-11-29T10:00:00Z");
      const carryOver = (settings: Settings) =>
        Effect.provide(
          Effect.gen(function* () {
            const service = yield* ServerSettings.ServerSettingsService;
            const carry = yield* makeOutsideInputCarry(storeOf(deletedRoot, CHILD));
            const exit = yield* Effect.exit(
              Effect.andThen(
                // What `delegate_task` to another machine asks before it sends anything.
                carry.refuse(CHILD, "a task delegated to another machine", "Delegate it here."),
                carry.carry(CHILD, NEW, "the new thread"),
              ),
            );
            return { exit, marks: (yield* service.getSettings).hostToolsOutsideInput };
          }),
          ServerSettings.layerTest(settings),
        );
      for (const settings of [{}, { hostToolsOutsideInput: { "thread:other": true } }]) {
        const { exit, marks } = yield* carryOver(settings as Settings);
        expect(Exit.isSuccess(exit)).toBe(true);
        expect(marks).toEqual((settings as Settings)?.hostToolsOutsideInput ?? {});
      }
      // A mark on the deleted thread, not moved yet, still counts.
      const pending = yield* carryOver({
        hostToolsOutsideInput: { "thread:root": true },
      } as Settings);
      expect(failure(pending.exit)).toContain(
        "started under thread thread:root, which is marked outside input, and a task delegated to another machine would not carry the mark",
      );
    }),
  );

  it.effect("marks nothing for an unmarked lineage, or one under * alone", () =>
    Effect.gen(function* () {
      for (const settings of [
        {},
        { hostToolsOutsideInput: { "thread:other": true } },
        { hostToolsOutsideInput: { [HOST_TOOLS_OUTSIDE_INPUT_ALL]: true } },
      ] as ReadonlyArray<Settings>) {
        const before = settings?.hostToolsOutsideInput ?? {};
        const { exit, marks } = yield* withCarry(settings, (carry) =>
          carry.carry(GRANDCHILD, NEW, "the new thread"),
        );
        expect(Exit.isSuccess(exit)).toBe(true);
        expect(marks).toEqual(before);
      }
    }),
  );

  it.effect("refuses the launch when the mark cannot be saved: past the most marks", () =>
    Effect.gen(function* () {
      const full = Object.fromEntries(
        Array.from({ length: HOST_TOOLS_OUTSIDE_INPUT_MAX }, (_, i) => [`thread:${i}`, true]),
      );
      const settings = {
        hostToolsOutsideInput: { ...full, "thread:root": true },
      } as unknown as Settings;
      const { exit, marks } = yield* withCarry(settings, (carry) =>
        carry.carry(ROOT, NEW, "the new thread"),
      );
      expect(failure(exit)).toContain("could not be marked outside input too");
      expect(failure(exit)).toContain("hostToolsOutsideInput would hold 502 entries");
      expect(Object.hasOwn(marks, NEW)).toBe(false);
    }),
  );

  it.effect("refuses a launch from a marked lineage whose new thread has no id yet", () =>
    Effect.gen(function* () {
      const settings = { hostToolsOutsideInput: { "thread:root": true } } as Settings;
      const { exit } = yield* withCarry(settings, (carry) =>
        carry.carry(CHILD, undefined, "the new thread"),
      );
      expect(failure(exit)).toContain("capability_denied");
      expect(failure(exit)).toContain("started under thread thread:root");
    }),
  );

  it.effect("refuses a start that cannot carry the mark; lets an unmarked one go", () =>
    Effect.gen(function* () {
      const settings = { hostToolsOutsideInput: { "thread:child": true } } as Settings;
      const marked = yield* withCarry(settings, (carry) =>
        carry.refuse(GRANDCHILD, "a scheduled run", "Bind the task to this thread."),
      );
      expect(failure(marked.exit)).toContain(
        "This thread was started under thread thread:child, which is marked outside input, and a scheduled run would not carry the mark",
      );
      const unmarked = yield* withCarry({}, (carry) =>
        carry.refuse(GRANDCHILD, "a scheduled run", "Bind the task to this thread."),
      );
      expect(Exit.isSuccess(unmarked.exit)).toBe(true);
    }),
  );

  it.effect("* refuses a start it does not reach, though it is not carried", () =>
    Effect.gen(function* () {
      const settings = {
        hostToolsOutsideInput: { [HOST_TOOLS_OUTSIDE_INPUT_ALL]: true },
      } as Settings;
      const { exit, marks } = yield* withCarry(settings, (carry) =>
        carry.refuse(GRANDCHILD, "a thread started on another machine", "Start it here."),
      );
      expect(failure(exit)).toContain(
        "Every thread is marked outside input in Settings, and a thread started on another machine would not carry the mark",
      );
      expect(marks).toEqual({ [HOST_TOOLS_OUTSIDE_INPUT_ALL]: true });
    }),
  );

  it.effect("refuses, never takes as unmarked, when the settings cannot be read", () =>
    Effect.gen(function* () {
      const exit = yield* Effect.exit(
        Effect.flatMap(makeOutsideInputCarry(STORE), (carry) =>
          carry.carry(ROOT, NEW, "the new thread"),
        ).pipe(
          Effect.provide(
            Layer.mock(ServerSettings.ServerSettingsService)({
              getSettings: Effect.fail(
                new ServerSettingsError({ settingsPath: "settings.json", operation: "read-file" }),
              ),
            }),
          ),
        ),
      );
      expect(failure(exit)).toContain("cannot be checked");
    }),
  );
});

describe("makeOutsideInputClearer", () => {
  const DELETED = "2026-11-29T10:00:00Z";
  const shells: Record<string, { readonly deletedAt: string | null } | null> = {
    "thread:live": { deletedAt: null },
    "thread:deleted": { deletedAt: DELETED },
    "thread:deleted-child": { deletedAt: DELETED },
    "thread:deleted-alone": { deletedAt: DELETED },
  };
  /** Threads by parent: `thread:deleted` started a live child, a fork and a deleted child. */
  const children: Record<
    string,
    ReadonlyArray<{ readonly id: string; readonly deleted: boolean }>
  > = {
    "thread:deleted": [
      { id: "thread:kid", deleted: false },
      { id: "thread:fork", deleted: false },
      { id: "thread:deleted-child", deleted: true },
    ],
    "thread:deleted-child": [{ id: "thread:grandkid", deleted: false }],
    "thread:grandkid": [{ id: "thread:great", deleted: false }],
    // Read as a loop: seen once.
    "thread:fork": [{ id: "thread:deleted", deleted: true }],
  };
  const withClearer = <A, E>(
    marks: Record<string, true>,
    use: (
      clearer: ReturnType<typeof makeOutsideInputClearer<never, string>>,
    ) => Effect.Effect<A, E>,
    options: { readonly childrenFail?: boolean } = {},
  ) =>
    Effect.gen(function* () {
      const settings = yield* ServerSettings.ServerSettingsService;
      const clearer = makeOutsideInputClearer({
        settings,
        readShell: (id) => Effect.succeed(shells[id] ?? null),
        readChildren: (id) =>
          options.childrenFail === true
            ? Effect.fail("the store is busy")
            : Effect.succeed(children[id] ?? []),
      });
      yield* use(clearer);
      return (yield* settings.getSettings).hostToolsOutsideInput;
    }).pipe(Effect.provide(ServerSettings.layerTest({ hostToolsOutsideInput: marks } as Settings)));

  it.effect("removes a deleted thread's mark on its event, and keeps the others", () =>
    Effect.gen(function* () {
      const marks = yield* withClearer(
        { "thread:a": true, "thread:b": true, [HOST_TOOLS_OUTSIDE_INPUT_ALL]: true },
        (clearer) =>
          Effect.gen(function* () {
            yield* clearer.onEvent({ type: "thread.deleted", threadId: ThreadId.make("thread:a") });
            // Again (a replayed event), another kind of event, an unmarked thread: no change.
            yield* clearer.onEvent({ type: "thread.deleted", threadId: ThreadId.make("thread:a") });
            yield* clearer.onEvent({
              type: "thread.archived",
              threadId: ThreadId.make("thread:b"),
            });
            yield* clearer.onEvent({ type: "thread.deleted", threadId: ThreadId.make("thread:c") });
            yield* clearer.onEvent({
              type: "thread.deleted",
              threadId: ThreadId.make(HOST_TOOLS_OUTSIDE_INPUT_ALL),
            });
          }),
      );
      expect(marks).toEqual({ "thread:b": true, [HOST_TOOLS_OUTSIDE_INPUT_ALL]: true });
    }),
  );

  it.effect("at start moves the marks of threads already deleted, not of unknown ones", () =>
    Effect.gen(function* () {
      const marks = yield* withClearer(
        { "thread:live": true, "thread:deleted": true, "thread:not-made-yet": true },
        (clearer) => clearer.sweep,
      );
      // A thread the store does not have may be one a launch marked before making it.
      expect(marks).toEqual({
        "thread:live": true,
        "thread:not-made-yet": true,
        "thread:kid": true,
        "thread:fork": true,
        "thread:grandkid": true,
      });
    }),
  );

  it.effect("a deleted thread's mark moves to its nearest live children, in one save", () =>
    Effect.gen(function* () {
      const marks = yield* withClearer({ "thread:deleted": true }, (clearer) =>
        clearer.onEvent({ type: "thread.deleted", threadId: ThreadId.make("thread:deleted") }),
      );
      // Through the deleted child to its live one; a live child's own children reach it there.
      expect(marks).toEqual({ "thread:kid": true, "thread:fork": true, "thread:grandkid": true });
    }),
  );

  it.effect("keeps the mark when the children cannot be read, or the save is refused", () =>
    Effect.gen(function* () {
      const unread = yield* withClearer(
        { "thread:deleted": true },
        (clearer) =>
          clearer.onEvent({ type: "thread.deleted", threadId: ThreadId.make("thread:deleted") }),
        { childrenFail: true },
      );
      expect(unread).toEqual({ "thread:deleted": true });
      // Moving to three children would go past the most marks: nothing is moved or removed.
      const full: Record<string, true> = Object.fromEntries(
        Array.from({ length: HOST_TOOLS_OUTSIDE_INPUT_MAX - 1 }, (_, i) => [`thread:${i}`, true]),
      );
      const refused = yield* withClearer({ ...full, "thread:deleted": true }, (clearer) =>
        clearer.onEvent({ type: "thread.deleted", threadId: ThreadId.make("thread:deleted") }),
      );
      expect(refused).toEqual({ ...full, "thread:deleted": true });
    }),
  );

  it.effect("frees room under the most marks, so a new launch can be marked", () =>
    Effect.gen(function* () {
      const full: Record<string, true> = Object.fromEntries(
        Array.from({ length: HOST_TOOLS_OUTSIDE_INPUT_MAX - 1 }, (_, i) => [`thread:${i}`, true]),
      );
      // A deleted thread with no children.
      const marks = yield* withClearer(
        { ...full, "thread:deleted-alone": true },
        (clearer) => clearer.sweep,
      );
      expect(Object.keys(marks)).toHaveLength(HOST_TOOLS_OUTSIDE_INPUT_MAX - 1);
    }),
  );
});
