// @effect-diagnostics nodeBuiltinImport:off - real scratch files, laid out as the slot filler writes them.
// Fork (work panel): the slot filler's queue for the fleet activity view. Each test names the
// question it answers.
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import { assert, describe, it } from "@effect/vitest";
import { ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import {
  expandFillerPath,
  MAX_SLOT_QUEUE_ITEMS,
  readSlotQueue,
  slotQueueFromFiles,
} from "./slotQueue.ts";

describe("slotQueueFromFiles", () => {
  it("lists queue items with the filler's reason and parent, and only backlog items it has a line for", () => {
    const queue = slotQueueFromFiles({
      defaultParent: "thread-lead",
      notesAt: 7,
      notes: {
        "item/lens-1.json": "waiting lens-1: PR #1 fork-ci-result not green on abc1234",
        "item/bad.json": "refused bad.json: needs a brief; kept",
        "backlog/bl-a.json": "waiting backlog/bl-a.json: repeats every 90 min, next after 10:00",
        "inflight/x": "asking again for x",
      },
      queue: [
        { name: "lens-1.json", body: { id: "lens-1", parentThreadId: "thread-sub" } },
        { name: "bad.json", body: {} },
        { name: "fresh.json", body: { id: "fresh" } },
        { name: "broken.json", body: undefined },
      ],
      backlog: [
        { name: "bl-a.json", body: {} },
        { name: "bl-not-due.json", body: {} },
      ],
    });
    assert.deepStrictEqual(queue, {
      notesAt: 7,
      more: 0,
      items: [
        {
          id: "lens-1",
          source: "queue",
          parentThreadId: ThreadId.make("thread-sub"),
          why: "PR #1 fork-ci-result not green on abc1234",
        },
        {
          id: "bad",
          source: "queue",
          parentThreadId: ThreadId.make("thread-lead"),
          why: "refused bad.json: needs a brief; kept",
        },
        // No line yet: it starts on the next run.
        { id: "fresh", source: "queue", parentThreadId: ThreadId.make("thread-lead"), why: null },
        {
          id: "bl-a",
          source: "backlog",
          parentThreadId: ThreadId.make("thread-lead"),
          why: "repeats every 90 min, next after 10:00",
        },
      ],
    });
    const many = slotQueueFromFiles({
      defaultParent: null,
      notes: null,
      notesAt: null,
      queue: Array.from({ length: MAX_SLOT_QUEUE_ITEMS + 3 }, (_, i) => ({
        name: `q${i}.json`,
        body: {},
      })),
      backlog: [],
    });
    assert.deepStrictEqual([many.items.length, many.more], [MAX_SLOT_QUEUE_ITEMS, 3]);
  });

  it("expands ~ and $VAR in the filler's paths as the filler does", () => {
    const env = { STATE: "/srv/state" };
    assert.strictEqual(expandFillerPath("~/q", env, "/h"), "/h/q");
    assert.strictEqual(expandFillerPath("${STATE}/x/$STATE", env, "/h"), "/srv/state/x//srv/state");
    assert.strictEqual(expandFillerPath("$NOPE/x", env, "/h"), "$NOPE/x");
  });
});

describe("readSlotQueue", () => {
  it.effect("reads the filler's files; no config, or one without folders, is no queue", () =>
    Effect.gen(function* () {
      const root = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "slot-queue-"));
      const env = { SLOT_FILLER_CONFIG: NodePath.join(root, "config.json") };
      assert.strictEqual(yield* readSlotQueue(env, root), undefined);
      NodeFS.writeFileSync(env.SLOT_FILLER_CONFIG, JSON.stringify({ queueDir: "~/q" }));
      assert.strictEqual(yield* readSlotQueue(env, root), undefined);

      NodeFS.writeFileSync(
        env.SLOT_FILLER_CONFIG,
        JSON.stringify({ queueDir: "~/q", stateDir: "~/state", parentThreadId: "thread-lead" }),
      );
      // Folders not made yet (a filler that never ran): an empty queue, not an error.
      assert.deepStrictEqual(yield* readSlotQueue(env, root), {
        notesAt: null,
        items: [],
        more: 0,
      });
      NodeFS.mkdirSync(NodePath.join(root, "q", "started"), { recursive: true });
      NodeFS.mkdirSync(NodePath.join(root, "state"));
      NodeFS.writeFileSync(NodePath.join(root, "q", "w-1.json"), "{}");
      NodeFS.writeFileSync(NodePath.join(root, "q", "half.json.tmp-9"), "{");
      NodeFS.writeFileSync(NodePath.join(root, "q", "started", "w-0.json"), "{}");
      NodeFS.writeFileSync(
        NodePath.join(root, "state", "notes.json"),
        JSON.stringify({ "item/w-1.json": "waiting w-1: no machine has room" }),
      );
      const queue = yield* readSlotQueue(env, root);
      assert.deepStrictEqual(queue?.items, [
        {
          id: "w-1",
          source: "queue",
          parentThreadId: ThreadId.make("thread-lead"),
          why: "no machine has room",
        },
      ]);
      assert.isNumber(queue?.notesAt);
      NodeFS.rmSync(root, { recursive: true, force: true });
    }),
  );

  it.effect("reads a linked item as the filler does (a link to a folder is no item)", () =>
    Effect.gen(function* () {
      const root = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "slot-queue-"));
      const env = { SLOT_FILLER_CONFIG: NodePath.join(root, "config.json") };
      NodeFS.writeFileSync(
        env.SLOT_FILLER_CONFIG,
        JSON.stringify({ queueDir: "~/q", stateDir: "~/s" }),
      );
      NodeFS.mkdirSync(NodePath.join(root, "q"));
      NodeFS.mkdirSync(NodePath.join(root, "briefs", "dir.json"), { recursive: true });
      NodeFS.writeFileSync(NodePath.join(root, "briefs", "w-9.json"), "{}");
      NodeFS.symlinkSync(
        NodePath.join(root, "briefs", "w-9.json"),
        NodePath.join(root, "q", "w-9.json"),
      );
      NodeFS.symlinkSync(
        NodePath.join(root, "briefs", "dir.json"),
        NodePath.join(root, "q", "dir.json"),
      );
      const queue = yield* readSlotQueue(env, root);
      assert.deepStrictEqual(
        queue?.items.map((item) => item.id),
        ["w-9"],
      );
      NodeFS.rmSync(root, { recursive: true, force: true });
    }),
  );

  it.effect("reads at most the capped files and sizes, and says what it left out", () =>
    Effect.gen(function* () {
      const root = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "slot-queue-"));
      const env = { SLOT_FILLER_CONFIG: NodePath.join(root, "config.json") };
      NodeFS.writeFileSync(
        env.SLOT_FILLER_CONFIG,
        JSON.stringify({ queueDir: "~/q", stateDir: "~/s" }),
      );
      NodeFS.mkdirSync(NodePath.join(root, "q"));
      NodeFS.mkdirSync(NodePath.join(root, "s"));
      NodeFS.writeFileSync(NodePath.join(root, "q", "a.json"), "{}");
      NodeFS.writeFileSync(
        NodePath.join(root, "q", "b.json"),
        JSON.stringify({ pad: "x".repeat(2048) }),
      );
      NodeFS.writeFileSync(NodePath.join(root, "q", "c.json"), "{}");
      NodeFS.writeFileSync(NodePath.join(root, "q", "d.json"), "{}");
      NodeFS.writeFileSync(
        NodePath.join(root, "s", "notes.json"),
        JSON.stringify({ "item/a.json": "x".repeat(2048) }),
      );
      const limits = { files: 3, itemBytes: 1024, notesBytes: 1024 };
      const queue = yield* readSlotQueue(env, root, limits);
      assert.deepStrictEqual(
        queue?.items.map((item) => [item.id, item.why]),
        [
          ["a", null],
          ["c", null],
        ],
      );
      assert.strictEqual(
        queue?.note,
        "1 item file not read (over 3 in a folder). 1 item file over 1 KB left out. The filler's notes are over 1 KB: no reasons shown.",
      );
      // Under every cap: no note.
      assert.isUndefined((yield* readSlotQueue(env, root))?.note);
      NodeFS.rmSync(root, { recursive: true, force: true });
    }),
  );
});
