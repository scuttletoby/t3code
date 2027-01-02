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

import * as ServerConfig from "../config.ts";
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

/** The server's own layer, with a state folder of its own. */
const serverKit = KitFacts.layer.pipe(
  Layer.provide(ServerConfig.layerTest(process.cwd(), { prefix: "t3-kit-facts-state-" })),
  Layer.provide(NodeServices.layer),
);

const realRunner = ProcessRunner.layer.pipe(Layer.provide(NodeServices.layer));
const askReal = (path: string) => KitFacts.askKit(path, UID, ASK).pipe(Effect.provide(realRunner));

it.effect(
  "Windows has a tier of its own and no kit; a system whose kit is missing keeps none",
  () =>
    Effect.gen(function* () {
      const readOn = (platform: NodeJS.Platform) =>
        KitFacts.KitFacts.use((kit) =>
          Effect.all({ reading: kit.reading(["agent-writer"]), answer: kit.ask(ASK) }),
        ).pipe(Effect.provide(serverKit), Effect.provideService(HostProcess.Platform, platform));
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
          Effect.provide(serverKit),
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

    it.live(
      "books held slots as the kit's own reservations, and asks for one from its folder",
      () =>
        Effect.gen(function* () {
          const dir = scratch();
          const path = kitIn(dir, `printf '{"v":1,"free":true,"at":"%s"}' "$now"`);
          const reserveDir = NodePath.join(dir, "config", "reserve.d");
          const stateDir = NodePath.join(dir, "state");
          const files = () => (NodeFS.existsSync(reserveDir) ? NodeFS.readdirSync(reserveDir) : []);
          const lines = () =>
            files().flatMap((name) =>
              NodeFS.readFileSync(NodePath.join(reserveDir, name), "utf8")
                .split("\n")
                .filter((line) => line !== "" && !line.startsWith("#")),
            );
          const askedFrom = () => NodeFS.readFileSync(NodePath.join(dir, "cwd"), "utf8").trim();
          const untilMs = Date.parse("2027-01-02T09:16:09.424Z");
          const withKit = <A, E>(
            heavy: string,
            state: string,
            body: (kit: KitFacts.KitFacts["Service"]) => Effect.Effect<A, E>,
          ) =>
            KitFacts.KitFacts.use(body).pipe(
              Effect.provide(
                KitFacts.layerAt(heavy, UID, { reserveDir, stateDir: state }).pipe(
                  Layer.provide(realRunner),
                ),
              ),
            );
          // No kit: nobody would read them, so nothing is written.
          const missing = NodePath.join(dir, "none", "heavy");
          assert.isFalse(
            yield* withKit(missing, stateDir, (kit) =>
              kit.book!([{ holder: "a", mb: 1, untilMs }]),
            ),
          );
          assert.deepStrictEqual(files(), []);
          yield* withKit(path, stateDir, (kit) =>
            Effect.gen(function* () {
              // Another server of this user keeps its own.
              NodeFS.mkdirSync(reserveDir, { recursive: true });
              NodeFS.writeFileSync(NodePath.join(reserveDir, "other.conf"), "");
              assert.isTrue(
                yield* kit.book!([
                  { holder: "a", mb: 3071.2, untilMs },
                  { holder: "a", mb: 3072, untilMs: untilMs - 1_000 },
                  { holder: "b", mb: 3072, untilMs },
                ]),
              );
              const [first, wake, second] = lines().map((line) => line.split(" "));
              assert.deepStrictEqual(
                [first![0], first![2], wake![2]],
                ["3072", "until=2027-01-02T09:16:09.424Z", "until=2027-01-02T09:16:08.424Z"],
              );
              assert.strictEqual(wake![1], first![1]);
              assert.notStrictEqual(second![1], first![1]);
              // The holder's own ask is made where the kit does not hold its booking back.
              yield* kit.ask({ ...ASK, bookedFor: "a" });
              assert.strictEqual(askedFrom(), first![1]);
              yield* kit.ask(ASK);
              assert.strictEqual(askedFrom(), "/");
              // Written whole each time: what is not named is gone, its folder too.
              assert.isTrue(yield* kit.book!([{ holder: "b", mb: 3072, untilMs }]));
              assert.deepStrictEqual(lines(), [second!.join(" ")]);
              assert.isFalse(NodeFS.existsSync(first![1]!));
              yield* kit.ask({ ...ASK, bookedFor: "a" });
              assert.strictEqual(askedFrom(), "/");
              assert.isTrue(yield* kit.book!([]));
              assert.isTrue(yield* kit.book!([]));
              assert.deepStrictEqual(files(), ["other.conf"]);
            }),
          );
          // A path the kit's line cannot hold is not booked, never written wrong.
          assert.isFalse(
            yield* withKit(path, NodePath.join(dir, "a b"), (kit) =>
              kit.book!([{ holder: "a", mb: 1, untilMs }]),
            ),
          );
          assert.deepStrictEqual(files(), ["other.conf"]);
        }),
    );

    it.live("busy on the budget alone says what is free beside the start, in both forms", () =>
      Effect.gen(function* () {
        const spare = (reason: string, level: string, accepts: string, form: KitFacts.KitForm) => {
          const path = kitIn(
            scratch(),
            `printf '{"v":1,"free":false,"at":"%s","reason":"${reason}","level":"${level}","accepts":[${accepts}],"memory":{"freeMb":2999}}' "$now"; exit 75`,
          );
          return KitFacts.askKit(
            path,
            UID,
            {
              kind: "agent-writer",
              mb: 3072,
              pending: [{ kind: "agent-writer", count: 1, mb: 3072 }],
            },
            form,
          ).pipe(
            Effect.map((answer) => (answer.type === "busy" ? answer.spareMb : answer.type)),
            Effect.provide(realRunner),
          );
        };
        const budget = "agent-writer: budget (2999 MB free, 3072 MB needed, level ok)";
        // By kind the kit owes the pending start already; in one sum it is part of the ask.
        assert.strictEqual(yield* spare(budget, "ok", '"pending"', { pending: true }), 2999);
        assert.strictEqual(yield* spare(budget, "ok", "", { pending: false }), 2999 - 3072);
        assert.isUndefined(yield* spare(budget, "elevated", "", { pending: false }));
        assert.isUndefined(yield* spare("agent-writer: ceiling (x)", "ok", "", { pending: false }));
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
          spareMb: 901,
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
