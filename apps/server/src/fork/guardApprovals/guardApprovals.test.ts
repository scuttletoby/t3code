// oxlint-disable effecttsgo/node-builtin-import -- the test writes request files the way a guard hook would.
// Issue 1824: a command an agent guard refused, approved once by a person's tap. The request is
// listed under its top orchestrator thread; a tap writes one decision and wakes one thread; bad
// files are named, never a crash or an empty list.
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";

import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import type * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import type * as Path from "effect/Path";

import * as ServerConfig from "../../config.ts";
import {
  declinedText,
  decideGuardApproval,
  type GuardApprovalsWorld,
  type GuardThread,
  listGuardApprovals,
} from "./guardApprovals.ts";
import { DECISION_VALID_MS, makeGuardApprovalsStore } from "./guardApprovalsStore.ts";

const withConfig = <A, E>(
  effect: Effect.Effect<A, E, ServerConfig.ServerConfig | FileSystem.FileSystem | Path.Path>,
) =>
  effect.pipe(
    Effect.provide(
      ServerConfig.layerTest(process.cwd(), { prefix: "t3-guard-approvals-" }).pipe(
        Layer.provideMerge(NodeServices.layer),
      ),
    ),
  );

const NOW = 1_800_000_000_000;
const SHA = "a".repeat(64);
const COMMAND = "git push origin HEAD";

const request = (id: string, threadId: string | null, extra: Record<string, unknown> = {}) => ({
  version: 1,
  id,
  guard: "actions-disable-guard",
  threadId,
  command: COMMAND,
  commandSha256: SHA,
  cwd: "/work/repo",
  reason: "disables a workflow",
  createdAt: NOW - 1000,
  ...extra,
});

const writeRequest = (dir: string, name: string, body: unknown) => {
  NodeFS.mkdirSync(NodePath.join(dir, "requests"), { recursive: true });
  NodeFS.writeFileSync(
    NodePath.join(dir, "requests", name),
    typeof body === "string" ? body : JSON.stringify(body),
  );
};

/** Threads by id (a missing one is not there; `gone`: archived or deleted), and the wakes sent. */
const fakeWorld = (
  threads: Record<string, GuardThread & { readonly gone?: boolean }>,
): GuardApprovalsWorld & {
  readonly sent: Array<{ threadId: string; requestId: string; text: string }>;
} => {
  const sent: Array<{ threadId: string; requestId: string; text: string }> = [];
  return {
    sent,
    textMax: 1500,
    shell: (threadId) => Effect.succeed(threads[threadId] ?? null),
    notify: (threadId, requestId, text) =>
      Effect.sync(() => {
        const thread = threads[threadId];
        if (thread === undefined || thread.gone === true) return "gone" as const;
        sent.push({ threadId, requestId, text });
        return "sent" as const;
      }),
  };
};

const TREE = {
  root: { title: "Root", parentThreadId: null },
  child: { title: "Child", parentThreadId: "root" },
  grandchild: { title: "Grandchild", parentThreadId: "child" },
};

it.effect("a grandchild's request is listed under its root thread", () =>
  withConfig(
    Effect.gen(function* () {
      const store = yield* makeGuardApprovalsStore;
      writeRequest(store.dir!, "aaaaaaaaaaaaaaaa.json", request("aaaaaaaaaaaaaaaa", "grandchild"));
      const list = yield* listGuardApprovals(store, fakeWorld(TREE), NOW);
      assert.strictEqual(list.state, "read");
      if (list.state !== "read") return;
      assert.deepStrictEqual(
        list.approvals.map((each) => [each.threadTitle, each.topThreadId, each.topThreadTitle]),
        [["Grandchild", "root", "Root"]],
      );
    }),
  ),
);

it.effect("approve writes one decision and wakes the requester once; a second tap is already", () =>
  withConfig(
    Effect.gen(function* () {
      const store = yield* makeGuardApprovalsStore;
      const id = "bbbbbbbbbbbbbbbb";
      writeRequest(store.dir!, `${id}.json`, request(id, "child"));
      const world = fakeWorld(TREE);
      const first = yield* decideGuardApproval(store, world, { id, decision: "approve" }, NOW);
      assert.deepStrictEqual(first, {
        state: "decided",
        decision: "approved",
        wake: { type: "woken", threadId: "child", top: false, held: false },
      });
      const file = NodePath.join(store.dir!, "decisions", `${id}.json`);
      assert.deepStrictEqual(JSON.parse(NodeFS.readFileSync(file, "utf8")), {
        version: 1,
        id,
        decision: "approved",
        commandSha256: SHA,
        cwd: "/work/repo",
        // ISO 8601 in UTC, as the guard reads them.
        decidedAt: DateTime.formatIso(DateTime.makeUnsafe(NOW)),
        until: DateTime.formatIso(DateTime.makeUnsafe(NOW + DECISION_VALID_MS)),
      });
      assert.strictEqual(NodeFS.statSync(file).mode & 0o777, 0o600);
      assert.strictEqual(world.sent.length, 1);
      assert.strictEqual(world.sent[0]!.requestId, `guard-approval:${id}`);
      assert.include(
        world.sent[0]!.text,
        `[guard approval ${id}] The owner approved this command once.`,
      );
      assert.include(world.sent[0]!.text, `\n\`\`\`\n${COMMAND}\n\`\`\``);

      const second = yield* decideGuardApproval(store, world, { id, decision: "decline" }, NOW + 5);
      assert.deepStrictEqual(second, {
        state: "already",
        decision: "approved",
        wake: { type: "earlier" },
      });
      assert.strictEqual(world.sent.length, 1);
      // Decided: no longer listed.
      const list = yield* listGuardApprovals(store, world, NOW + 5);
      assert.deepStrictEqual(list.state === "read" ? list.approvals : null, []);
    }),
  ),
);

it.effect("the requester gone: its top thread is woken", () =>
  withConfig(
    Effect.gen(function* () {
      const store = yield* makeGuardApprovalsStore;
      const id = "cccccccccccccccc";
      writeRequest(store.dir!, `${id}.json`, request(id, "grandchild"));
      const world = fakeWorld({ ...TREE, grandchild: { ...TREE.grandchild, gone: true } });
      const answer = yield* decideGuardApproval(store, world, { id, decision: "approve" }, NOW);
      assert.deepStrictEqual(answer.state === "decided" ? answer.wake : null, {
        type: "woken",
        threadId: "root",
        top: true,
        held: false,
      });
      assert.deepStrictEqual(
        world.sent.map((each) => each.threadId),
        ["root"],
      );
    }),
  ),
);

it.effect("decline wakes with the decline text", () =>
  withConfig(
    Effect.gen(function* () {
      const store = yield* makeGuardApprovalsStore;
      const id = "dddddddddddddddd";
      writeRequest(store.dir!, `${id}.json`, request(id, "child"));
      const world = fakeWorld(TREE);
      const answer = yield* decideGuardApproval(store, world, { id, decision: "decline" }, NOW);
      assert.strictEqual(answer.state, "decided");
      assert.deepStrictEqual(world.sent, [
        {
          threadId: "child",
          requestId: `guard-approval:${id}`,
          text: declinedText(id),
        },
      ]);
      assert.strictEqual(
        declinedText(id),
        `[guard approval ${id}] The owner declined: do not run it.`,
      );
    }),
  ),
);

it.effect("bad and foreign files are skipped and named; good ones are still listed", () =>
  withConfig(
    Effect.gen(function* () {
      const store = yield* makeGuardApprovalsStore;
      const dir = store.dir!;
      writeRequest(dir, "eeeeeeeeeeeeeeee.json", request("eeeeeeeeeeeeeeee", "root"));
      // A session with no T3 thread: listed on the page, under no thread.
      writeRequest(
        dir,
        "kkkkkkkkkkkkkkkk.json",
        request("kkkkkkkkkkkkkkkk", null, { createdAt: NOW - 2000 }),
      );
      writeRequest(dir, "ffffffffffffffff.json", '{"version":1,"id":"ffff');
      writeRequest(
        dir,
        "gggggggggggggggg.json",
        request("gggggggggggggggg", "root", { version: 2 }),
      );
      writeRequest(dir, "hhhhhhhhhhhhhhhh.json", request("iiiiiiiiiiiiiiii", "root"));
      writeRequest(dir, "notes.txt", "hello");
      // A guard's write still in flight: not read, not named.
      writeRequest(dir, ".jjjjjjjjjjjjjjjj.json.tmp", "{");
      const list = yield* listGuardApprovals(store, fakeWorld(TREE), NOW);
      assert.strictEqual(list.state, "read");
      if (list.state !== "read") return;
      assert.deepStrictEqual(
        list.approvals.map((each) => [each.id, each.topThreadId]),
        [
          ["eeeeeeeeeeeeeeee", "root"],
          ["kkkkkkkkkkkkkkkk", null],
        ],
      );
      assert.deepStrictEqual(list.skipped.map((each) => each.file).toSorted(), [
        "ffffffffffffffff.json",
        "gggggggggggggggg.json",
        "hhhhhhhhhhhhhhhh.json",
        "notes.txt",
      ]);
      // A skipped file cannot be decided.
      const answer = yield* decideGuardApproval(
        store,
        fakeWorld(TREE),
        { id: "gggggggggggggggg", decision: "approve" },
        NOW,
      );
      assert.deepStrictEqual(answer, { state: "unknown" });
    }),
  ),
);
