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

it.effect(
  "Windows has a tier of its own and no kit; a system whose kit is missing keeps none",
  () =>
    Effect.gen(function* () {
      const readOn = (platform: NodeJS.Platform) =>
        KitFacts.KitFacts.use((kit) =>
          Effect.all({ reading: kit.reading(["agent-writer"]), answer: kit.ask(ASK) }),
        ).pipe(
          Effect.provide(KitFacts.layer.pipe(Layer.provide(NodeServices.layer))),
          Effect.provideService(HostProcess.Platform, platform),
        );
      assert.deepStrictEqual(yield* readOn("win32"), {
        reading: { costs: {}, tier: "windows" },
        answer: { type: "absent" },
      });
      assert.strictEqual((yield* readOn("freebsd")).reading.tier, "none");
    }),
);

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
        const reading = yield* KitFacts.readKit(path, UID, ["agent-writer"]).pipe(
          Effect.provide(realRunner),
        );
        assert.deepStrictEqual(reading, { costs: {}, tier: "none" });
      }),
    );

    it.live("macOS: this user's own kit under its home is read; none there is tier none", () =>
      Effect.gen(function* () {
        const home = scratch();
        const reading = KitFacts.KitFacts.use((kit) => kit.reading(["agent-writer"])).pipe(
          Effect.provide(KitFacts.layer.pipe(Layer.provide(NodeServices.layer))),
          Effect.provideService(HostProcess.Platform, "darwin"),
          Effect.provideService(HostProcess.HomeDirectory, home),
        );
        assert.deepStrictEqual(yield* reading, { costs: {}, tier: "none" });
        kitIn(
          NodePath.join(home, ".local", "libexec", "heavy"),
          `printf '{"v":1,"free":true,"at":"%s","tier":"macos"}' "$now"`,
        );
        assert.strictEqual((yield* reading).tier, "macos");
      }),
    );

    it.live(
      "learned costs: each kind's memory.costMb, busy or free, a bad or missing one left out; the tier an answer names",
      () =>
        Effect.gen(function* () {
          const dir = scratch();
          const path = kitIn(
            dir,
            [
              `case "$3" in`,
              `  agent-writer) printf '{"v":1,"free":false,"at":"%s","tier":"basic","memory":{"costMb":2048}}' "$now"; exit 75 ;;`,
              `  agent-light) printf '{"v":1,"free":true,"at":"%s","memory":{"costMb":384.5}}' "$now" ;;`,
              `  *) printf '{"v":1,"free":true,"at":"%s"}' "$now" ;;`,
              `esac`,
            ].join("\n"),
          );
          const reading = yield* KitFacts.readKit(path, UID, [
            "agent-writer",
            "agent-light",
            "agent-other",
          ]).pipe(Effect.provide(realRunner));
          assert.deepStrictEqual(reading, { costs: { "agent-writer": 2048 }, tier: "basic" });
        }),
    );

    it.live(
      "a cold start price from the kit is omitted so it never replaces a cost T3 has learned",
      () =>
        Effect.gen(function* () {
          const dir = scratch();
          // New kit with costLearned: false is omitted; costLearned: true is kept even at startMb.
          const newKit = kitIn(
            dir,
            [
              `case "$3" in`,
              `  agent-writer) printf '{"v":1,"free":true,"at":"%s","tier":"full","memory":{"costMb":768,"costLearned":false}}' "$now" ;;`,
              `  agent-light) printf '{"v":1,"free":true,"at":"%s","tier":"full","memory":{"costMb":384,"costLearned":true}}' "$now" ;;`,
              `esac`,
            ].join("\n"),
          );
          const fromNew = yield* KitFacts.readKit(newKit, UID, [
            "agent-writer",
            "agent-light",
          ]).pipe(Effect.provide(realRunner));
          assert.deepStrictEqual(fromNew, { costs: { "agent-light": 384 }, tier: "full" });
          // Old kit without costLearned: startMb (cold start) is omitted, a different learned cost is kept.
          const oldKit = kitIn(
            dir,
            [
              `case "$3" in`,
              `  agent-writer) printf '{"v":1,"free":true,"at":"%s","tier":"full","memory":{"costMb":768}}' "$now" ;;`,
              `  agent-light) printf '{"v":1,"free":true,"at":"%s","tier":"full","memory":{"costMb":256}}' "$now" ;;`,
              `esac`,
            ].join("\n"),
          );
          const fromOld = yield* KitFacts.readKit(oldKit, UID, [
            "agent-writer",
            "agent-light",
          ]).pipe(Effect.provide(realRunner));
          assert.deepStrictEqual(fromOld, { costs: { "agent-light": 256 }, tier: "full" });
        }),
    );

    it.live("what all agents grow together is read only from a kit that decides by it", () =>
      Effect.gen(function* () {
        const dir = scratch();
        const points = `[{"agents":6,"mb":2100},{"agents":11,"mb":3400}]`;
        const read: Array<unknown> = [];
        for (const growth of [
          `{"mode":"real","byAgents":${points}}`,
          `{"mode":"real","byAgents":[{"agents":1,"mb":0}]}`,
          `{"mode":"shadow","byAgents":${points}}`,
          `{"mode":"real","byAgents":null}`,
          `{"mode":"real","byAgents":[{"agents":6,"mb":2100},{"agents":11,"mb":2000}]}`,
          `{"mode":"real","byAgents":[null]}`,
          `null`, // as an older kit, which has no such key
          `{"mode":"real","byAgents":${points},"byStarting":[{"agents":2,"mb":4000}]}`,
          `{"mode":"real","byAgents":${points},"byStarting":null}`,
          `{"mode":"real","byAgents":null,"byStarting":[{"agents":2,"mb":4000}]}`,
        ]) {
          const path = kitIn(
            dir,
            `printf '{"v":1,"free":true,"at":"%s","tier":"full","agentGrowth":${growth}}' "$now"`,
          );
          const reading = yield* KitFacts.readKit(path, UID, ["agent-writer"]).pipe(
            Effect.provide(realRunner),
          );
          const { agentGrowth, startGrowth } = reading;
          read.push([agentGrowth, startGrowth]);
        }
        const all = [
          { agents: 6, mb: 2100 },
          { agents: 11, mb: 3400 },
        ];
        assert.deepStrictEqual(read, [
          [all, undefined],
          [[{ agents: 1, mb: 0 }], undefined],
          ...Array.from({ length: 5 }, () => [undefined, undefined]),
          [all, [{ agents: 2, mb: 4000 }]],
          [all, undefined],
          [undefined, undefined],
        ]);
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
        assert.deepStrictEqual(answer, { type: "free", fits: 2 });
        assert.strictEqual(
          NodeFS.readFileSync(NodePath.join(dir, "asked"), "utf8").trim(),
          "facts --kind agent-writer --mb 1537 --fresh",
        );
        assert.strictEqual(NodeFS.readFileSync(NodePath.join(dir, "cwd"), "utf8").trim(), "/");
      }),
    );

    it.live(
      "pending starts by kind once the kit says it accepts them; their sum in --mb before, and again at once when an older kit refuses them",
      () =>
        Effect.gen(function* () {
          const dir = scratch();
          const calls = NodePath.join(dir, "calls");
          // A new kit: every answer says it accepts --pending.
          const newKit = `echo "$@" >> "${calls}"\nprintf '{"v":1,"free":true,"at":"%s","accepts":["pending"]}' "$now"`;
          // A kit before it: --pending is an option it does not know (usage, exit 2).
          const oldKit = [
            `echo "$@" >> "${calls}"`,
            `case "$*" in *--pending*) echo 'usage: heavy facts [--kind KIND [--step KEY]] [--mb MB] [--fresh]' >&2; exit 2 ;; esac`,
            `printf '{"v":1,"free":true,"at":"%s"}' "$now"`,
          ].join("\n");
          const path = kitIn(dir, newKit);
          const ask = {
            kind: "agent-writer",
            mb: 1664,
            pending: [
              { kind: "agent-writer", count: 2, mb: 1664 },
              { kind: "agent-light", count: 1, mb: 512 },
              { kind: "agent-light-gone", count: 0, mb: 512 },
            ],
          };
          const form: KitFacts.KitForm = { pending: false };
          const askWith = KitFacts.askKit(path, UID, ask, form).pipe(Effect.provide(realRunner));
          const answers = [yield* askWith, yield* askWith];
          kitIn(dir, oldKit); // an older kit put back
          answers.push(yield* askWith, yield* askWith);
          // A new kit again: its costs reading teaches the form before any ask.
          kitIn(dir, newKit);
          yield* KitFacts.readKit(path, UID, ["agent-writer"], form).pipe(
            Effect.provide(realRunner),
          );
          assert.isTrue(form.pending);
          answers.push(yield* askWith);
          assert.deepStrictEqual(
            answers.map((answer) => answer.type),
            ["free", "free", "free", "free", "free"],
          );
          const summed = "facts --kind agent-writer --mb 5504 --fresh"; // 1664 + 2 x 1664 + 512
          const byKind =
            "facts --kind agent-writer --mb 1664 --pending agent-writer=2,agent-light=1 --fresh";
          assert.deepStrictEqual(NodeFS.readFileSync(calls, "utf8").trim().split("\n"), [
            summed, // the form is not known yet: the form every kit reads
            byKind, // its answer said it accepts them
            byKind, // the older kit refuses them: asked again at once, by sum
            summed,
            summed, // no longer tried on that kit
            "facts --kind agent-writer",
            byKind,
          ]);
        }),
    );

    it.live("busy: the kit's reason and its numbers; an older kit's missing ones are null", () =>
      Effect.gen(function* () {
        const dir = scratch();
        const path = kitIn(
          dir,
          `printf '{"v":1,"free":false,"reason":"agent-writer: budget (900 MB free)","at":"%s","level":"ok","memory":{"availableMb":15485,"marginMb":3194,"owedMb":9145,"holdMb":0,"costMb":1664,"freeMb":900.6},"queue":{"running":2,"waiting":1}}' "$now"\nexit 75`,
        );
        const answer = yield* askReal(path);
        assert.deepStrictEqual(answer, {
          type: "busy",
          reason: "agent-writer: budget (900 MB free)",
          said: {
            detail: "agent-writer: budget (900 MB free)",
            availableMb: 15_485,
            marginMb: 3194,
            owedMb: 9145,
            holdMb: 0,
            costMb: 1664,
            freeMb: 901,
            level: "ok",
            jobs: 2,
            waiting: 1,
            // Not in this answer (as from an older kit): null, never a guess.
            agents: null,
          },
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
