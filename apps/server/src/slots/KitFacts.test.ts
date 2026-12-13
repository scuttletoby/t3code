// oxlint-disable effecttsgo/node-builtin-import -- real scratch folders, modes and links for the real-program tests.
/**
 * Fork (dynamic slots D8): how does the slot gate ask the host kit? Questions: is a missing kit "absent"
 * (the gate's own rule, as before)? Is `heavy facts` asked for the start's kind and size, from `/`?
 * Are free, busy and a broken answer judged as free/v1 says? Is a kit whose folder others may
 * change never run? Is a kit that hangs or prints too much "unavailable", never free?
 */
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as ProcessRunner from "../processRunner.ts";
import * as KitFacts from "./KitFacts.ts";

const UID = process.getuid?.() ?? 0;
const ASK = { kind: "agent-writer", mb: 1536.4 } as const;

const scratch = () =>
  NodeFS.realpathSync(NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "t3-kit-facts-")));

/** A fake kit release: `<dir>/current/bin/heavy` running `body`; it notes its args and cwd. */
const kitIn = (dir: string, body: string) => {
  const bin = NodePath.join(dir, "current", "bin");
  NodeFS.mkdirSync(bin, { recursive: true, mode: 0o755 });
  const path = NodePath.join(bin, "heavy");
  NodeFS.writeFileSync(
    path,
    `#!/bin/sh\necho "$@" > "${dir}/asked"\npwd > "${dir}/cwd"\nnow=$(date -u +%Y-%m-%dT%H:%M:%SZ)\n${body}\n`,
    { mode: 0o755 },
  );
  return path;
};

const realRunner = ProcessRunner.layer.pipe(Layer.provide(NodeServices.layer));
const askReal = (path: string) => KitFacts.askKit(path, UID, ASK).pipe(Effect.provide(realRunner));

// quarantine: #1838 the host kit is a Linux program: the server asks it there only (KitFacts.layer),
// and Windows has neither the owners and modes these tests set nor `#!/bin/sh` programs.
describe.skipIf(HostProcess.Platform.defaultValue() === "win32")(
  "KitFacts: the host kit's heavy facts",
  () => {
    it.live("no kit installed: absent, nothing run", () =>
      Effect.gen(function* () {
        const dir = scratch();
        const path = NodePath.join(dir, "current", "bin", "heavy");
        const answer = yield* askReal(path);
        assert.deepStrictEqual(answer, { type: "absent" });
        const costs = yield* KitFacts.readKitCosts(path, UID, ["agent-writer"]).pipe(
          Effect.provide(realRunner),
        );
        assert.deepStrictEqual(costs, {});
      }),
    );

    it.live(
      "learned costs: each kind's memory.costMb, busy or free; a bad or missing one left out",
      () =>
        Effect.gen(function* () {
          const dir = scratch();
          const path = kitIn(
            dir,
            [
              `case "$3" in`,
              `  agent-writer) printf '{"v":1,"free":false,"at":"%s","memory":{"costMb":2048}}' "$now"; exit 75 ;;`,
              `  agent-light) printf '{"v":1,"free":true,"at":"%s","memory":{"costMb":384.5}}' "$now" ;;`,
              `  *) printf '{"v":1,"free":true,"at":"%s"}' "$now" ;;`,
              `esac`,
            ].join("\n"),
          );
          const costs = yield* KitFacts.readKitCosts(path, UID, [
            "agent-writer",
            "agent-light",
            "agent-other",
          ]).pipe(Effect.provide(realRunner));
          assert.deepStrictEqual(costs, { "agent-writer": 2048 });
        }),
    );

    it.live("asks for the start's kind and size, from /, and a free answer is free", () =>
      Effect.gen(function* () {
        const dir = scratch();
        const path = kitIn(
          dir,
          `printf '{"v":1,"free":true,"at":"%s","fits":{"agent-writer":2}}' "$now"`,
        );
        const answer = yield* askReal(path);
        assert.deepStrictEqual(answer, { type: "free" });
        assert.strictEqual(
          NodeFS.readFileSync(NodePath.join(dir, "asked"), "utf8").trim(),
          "facts --kind agent-writer --mb 1537",
        );
        assert.strictEqual(NodeFS.readFileSync(NodePath.join(dir, "cwd"), "utf8").trim(), "/");
      }),
    );

    it.live("busy: the kit's reason", () =>
      Effect.gen(function* () {
        const dir = scratch();
        const path = kitIn(
          dir,
          `printf '{"v":1,"free":false,"reason":"agent-writer: budget (900 MB free)","at":"%s"}' "$now"\nexit 75`,
        );
        const answer = yield* askReal(path);
        assert.deepStrictEqual(answer, {
          type: "busy",
          reason: "agent-writer: budget (900 MB free)",
        });
      }),
    );

    it.live("a failed run is unavailable, with what it said", () =>
      Effect.gen(function* () {
        const dir = scratch();
        const path = kitIn(dir, `echo "heavy: facts: KeyError: 'kinds'" >&2\nexit 1`);
        const answer = yield* askReal(path);
        assert.strictEqual(answer.type, "unavailable");
        if (answer.type === "unavailable") {
          assert.include(answer.reason, "exit 1");
          assert.include(answer.reason, "KeyError");
        }
      }),
    );

    it.live("busy and free must match the exit code: else unavailable", () =>
      Effect.gen(function* () {
        const dir = scratch();
        const path = kitIn(dir, `printf '{"v":1,"free":true,"at":"%s"}' "$now"\nexit 75`);
        const answer = yield* askReal(path);
        assert.strictEqual(answer.type, "unavailable");
      }),
    );

    it.live("locate, for the work panel: missing, present or unsafe, and nothing is run", () =>
      Effect.gen(function* () {
        const dir = scratch();
        const missing = NodePath.join(dir, "current", "bin", "heavy");
        assert.deepStrictEqual(yield* KitFacts.locateKit(missing, UID), {
          type: "absent",
          path: missing,
        });
        const path = kitIn(dir, `printf '{"v":1,"free":true,"at":"%s"}' "$now"`);
        assert.deepStrictEqual(yield* KitFacts.locateKit(path, UID), { type: "present", path });
        NodeFS.chmodSync(NodePath.join(dir, "current"), 0o777);
        const unsafe = yield* KitFacts.locateKit(path, UID);
        assert.strictEqual(unsafe.type, "unsafe");
        if (unsafe.type === "unsafe") {
          assert.strictEqual(unsafe.path, path);
          assert.include(unsafe.reason, "may be changed by others");
        }
        // Finding it never runs it (the fake kit notes each run in `asked`).
        assert.isFalse(NodeFS.existsSync(NodePath.join(dir, "asked")));
      }),
    );

    it.live("a folder others may change: never run", () =>
      Effect.gen(function* () {
        const dir = scratch();
        const path = kitIn(dir, `printf '{"v":1,"free":true,"at":"%s"}' "$now"`);
        NodeFS.chmodSync(NodePath.join(dir, "current"), 0o777);
        const answer = yield* askReal(path);
        assert.strictEqual(answer.type, "unavailable");
        if (answer.type === "unavailable")
          assert.include(answer.reason, "may be changed by others");
        assert.isFalse(NodeFS.existsSync(NodePath.join(dir, "asked")));
      }),
    );

    it.live("a file others may change, or one that is not executable: never run", () =>
      Effect.gen(function* () {
        const dir = scratch();
        const path = kitIn(dir, `printf '{"v":1,"free":true,"at":"%s"}' "$now"`);
        NodeFS.chmodSync(path, 0o777);
        const writable = yield* askReal(path);
        NodeFS.chmodSync(path, 0o644);
        const plain = yield* askReal(path);
        assert.strictEqual(writable.type, "unavailable");
        assert.strictEqual(plain.type, "unavailable");
        if (plain.type === "unavailable") assert.include(plain.reason, "not an executable file");
        assert.isFalse(NodeFS.existsSync(NodePath.join(dir, "asked")));
      }),
    );

    it.live("a link (the installer's `current`) is followed and its target judged and run", () =>
      Effect.gen(function* () {
        const dir = scratch();
        const real = kitIn(
          NodePath.join(dir, "release-1"),
          `printf '{"v":1,"free":true,"at":"%s"}' "$now"`,
        );
        NodeFS.symlinkSync(
          NodePath.join(dir, "release-1", "current"),
          NodePath.join(dir, "current"),
        );
        const answer = yield* askReal(NodePath.join(dir, "current", "bin", "heavy"));
        assert.deepStrictEqual(answer, { type: "free" });
        assert.isTrue(NodeFS.existsSync(real));
        NodeFS.chmodSync(NodePath.join(dir, "release-1"), 0o777);
        const opened = yield* askReal(NodePath.join(dir, "current", "bin", "heavy"));
        assert.strictEqual(opened.type, "unavailable");
      }),
    );

    describe("answers that never count as free", () => {
      const dir = scratch();
      const path = kitIn(dir, "exit 0");
      const runnerSaying = (output: Partial<ProcessRunner.ProcessRunOutput>) =>
        Layer.mock(ProcessRunner.ProcessRunner)({
          run: () =>
            Effect.succeed({
              stdout: "",
              stderr: "",
              code: 0,
              timedOut: false,
              stdoutTruncated: false,
              stderrTruncated: false,
              stdoutInvalidUtf8: false,
              stderrInvalidUtf8: false,
              ...output,
            } as ProcessRunner.ProcessRunOutput),
        });

      it.effect.each([
        ["no answer in time", { timedOut: true, code: null }, "did not answer within 5 seconds"],
        ["more than 4096 bytes", { stdoutTruncated: true }, "more than 4096 bytes"],
        ["output that is not UTF-8", { stdoutInvalidUtf8: true }, "not JSON"],
        ["nothing on stdout", {}, "not JSON"],
      ] as const)("%s", ([, output, said]) =>
        Effect.gen(function* () {
          const answer = yield* KitFacts.askKit(path, UID, ASK).pipe(
            Effect.provide(runnerSaying(output)),
          );
          assert.strictEqual(answer.type, "unavailable");
          if (answer.type === "unavailable") assert.include(answer.reason, said);
        }),
      );
    });
  },
);
