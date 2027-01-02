/**
 * Fork: Free time on an always-on host, with a system in place of the real one: who may start what
 * and when, for how long, and by whose word. The same rules on Windows, Mac and Linux.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import {
  EnvironmentId,
  FREE_TIME_OF,
  PROTECTED_CHECK_VERSION,
  PROTECTED_RECORD_ORGANIZATION,
  type ProtectedHostKind,
  type ProtectedReason,
  protectedReasonText,
  type ProtectedSide,
  ProviderDriverKind,
  ProviderInstanceId,
} from "@t3tools/contracts";
import { resolvePackageManagedProviderMaintenance } from "@t3tools/provider-core/server/maintenanceResolver";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { hostKeyThumbprint } from "@t3tools/shared/hostRequest";
import { managedPolicyPath } from "@t3tools/shared/managedPolicyFile";
import * as RelayClient from "@t3tools/shared/relayClient";
import * as ConfigProvider from "effect/ConfigProvider";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Option from "effect/Option";
import * as Queue from "effect/Queue";
import * as Ref from "effect/Ref";
import * as Schema from "effect/Schema";
import * as Scope from "effect/Scope";
import * as Stream from "effect/Stream";
import * as SubscriptionRef from "effect/SubscriptionRef";
import { HttpClient } from "effect/http";
import { ChildProcessSpawner } from "effect/process";
import { TestClock } from "effect/testing";

import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as EnvironmentKeys from "../cloud/environmentKeys.ts";
import { resolveRootCliCommand } from "../cli/invocation.ts";
import * as CliService from "../cli/service.ts";
import * as ServerConfig from "../config.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as PreviewBrowserHost from "../preview/PreviewBrowserHost.ts";
import * as ProviderAuthService from "../provider/ProviderAuthService.ts";
import * as ProviderInstanceRegistry from "../provider/ProviderInstanceRegistry.ts";
import {
  connectFreeTime,
  type FreeTimePart,
  keep,
  keepOnce,
  makeControl,
  stopLeftOver,
} from "./freeTimeKeeper.ts";
import {
  makeDesk,
  noRootStep,
  signInByCode,
  startValueOf,
  TAILSCALE_OPERATOR,
  workKeyOf,
} from "./freeTimePass.ts";
import { answerAsk, inConfig } from "./freeTimeSide.ts";
import { Ask, signOrder } from "./freeTimeTalk.ts";
import { startRefusal } from "./protectedGate.ts";
import { withProtectedRecord } from "./protectedPolicy.ts";
import { protectedRecordOf, type ProtectedRecord } from "./protectedRecord.ts";
import { protectedText } from "./protectedText.ts";
import { type ProtectedSystem, ProtectedSystemForTests } from "./protectedSystem.ts";

const WORK = EnvironmentId.make("env-work");
const FREE = EnvironmentId.make("env-free");
const OPEN: ProtectedReason = { key: "file-open", blanks: { file: "a.txt" } };

/** One T3's own key, folder and name. */
const t3 = (environmentId: EnvironmentId) =>
  Layer.build(
    Layer.mergeAll(
      EnvironmentKeys.layer.pipe(
        Layer.provideMerge(
          ServerSecretStore.layer.pipe(
            Layer.provide(ServerConfig.layerTest(process.cwd(), { prefix: "t3-free-time-test-" })),
          ),
        ),
      ),
      Layer.succeed(ServerEnvironment.ServerEnvironmentIdentity, {
        getEnvironmentId: Effect.succeed(environmentId),
      }),
      Layer.succeed(
        HttpClient.HttpClient,
        HttpClient.make(() => Effect.die("nothing is sent")),
      ),
      Layer.succeed(RelayClient.RelayClient, {
        resolve: Effect.die("not asked"),
      } as unknown as RelayClient.RelayClient["Service"]),
    ).pipe(Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))),
  );
type T3 = Effect.Success<ReturnType<typeof t3>>;
const keyOf = (one: T3) => Context.get(one, EnvironmentKeys.EnvironmentSigningKey);

const decodeAsk = Schema.decodeSync(Schema.fromJsonString(Ask));

/** A computer: a system in place of the real one, Work, and the T3 of Free time while it runs. */
const computer = Effect.gen(function* () {
  const work = yield* t3(WORK);
  const free = yield* t3(FREE);
  const workKey = workKeyOf(startValueOf(keyOf(work).publicKey))!;
  const log: Array<string> = [];
  /** One for each round of Work that is over, so that a test waits for it and not for a time. */
  const rounds = yield* Queue.unbounded<void>();
  const now = {
    open: undefined as ProtectedReason | undefined,
    repairs: false,
    stops: true,
    starts: true,
    /** In place of the system's own answer: one that never comes, or a fault. */
    test: undefined as Effect.Effect<never> | undefined,
    repair: undefined as Effect.Effect<never> | undefined,
    start: undefined as Effect.Effect<never> | undefined,
    stop: undefined as Effect.Effect<never> | undefined,
    /** Free time's T3, from its start to its stop. */
    desk: undefined as ReturnType<typeof makeDesk> | undefined,
    free,
  };
  const step = <A>(name: "test" | "repair" | "start" | "stop", answer: () => A) =>
    Effect.suspend((): Effect.Effect<A> => {
      log.push(name);
      return now[name] ?? Effect.sync(answer);
    });
  const part: FreeTimePart = {
    repair: step("repair", () => {
      if (now.repairs) now.open = undefined;
      return { closed: false as const };
    }),
    start: step("start", () => {
      if (!now.starts) return false;
      now.desk ??= makeDesk(workKey);
      return true;
    }),
    stop: step("stop", () => {
      if (!now.stops) return { closed: false as const };
      now.desk = undefined;
      return { stopped: true as const };
    }),
    ask: (question) =>
      now.desk === undefined
        ? Effect.undefined
        : answerAsk(now.desk, decodeAsk(question)).pipe(
            Effect.map((answer) => JSON.stringify(answer)),
            Effect.provideContext(now.free),
          ),
    changed: Effect.andThen(Queue.offer(rounds, undefined), Effect.never),
  };
  const control = yield* makeControl(
    part,
    step("test", () => now.open),
  );
  const refusal = Effect.suspend(() => now.desk?.refusal ?? Effect.succeed("not running"));
  const round = keepOnce(control).pipe(Effect.provideContext(work));
  return { work, free, control, log, now, part, refusal, round, rounds, workKey };
});

describe("the order", () => {
  it.effect("tests first, then starts, then gives the pass", () =>
    Effect.gen(function* () {
      const { control, log, refusal, round } = yield* computer;
      assert.strictEqual(yield* refusal, "not running");
      assert.strictEqual(yield* round, "10 minutes");
      assert.deepStrictEqual(log, ["test", "start"]);
      assert.isUndefined(yield* refusal);
      assert.deepStrictEqual(yield* Ref.get(control.state), { state: "running" });

      // Again: it runs already, so it is only tested and gets a new pass.
      yield* round;
      assert.deepStrictEqual(log, ["test", "start", "test"]);
    }),
  );

  it.effect("starts nothing over an open folder, and stops what runs", () =>
    Effect.gen(function* () {
      const { control, log, now, refusal, round } = yield* computer;
      now.open = OPEN;
      assert.strictEqual(yield* round, "1 minute");
      assert.deepStrictEqual(log, ["test", "repair", "test", "stop"]);

      now.open = undefined;
      yield* round;
      assert.isUndefined(yield* refusal);
      now.open = OPEN;
      yield* round;
      assert.strictEqual(yield* refusal, "not running");
      assert.deepStrictEqual(yield* Ref.get(control.state), { state: "stopped", reason: OPEN });

      // A stop the system did not confirm is never shown as one.
      now.stops = false;
      yield* round;
      assert.strictEqual((yield* Ref.get(control.state)).state, "stop-not-confirmed");
    }),
  );

  it.effect("goes on after a repair that closed the folder", () =>
    Effect.gen(function* () {
      const { log, now, refusal, round } = yield* computer;
      now.open = OPEN;
      now.repairs = true;
      yield* round;
      assert.deepStrictEqual(log, ["test", "repair", "test", "start"]);
      assert.isUndefined(yield* refusal);
    }),
  );

  const noAnswers = [
    { what: "never answers", answer: Effect.never },
    { what: "ends with a fault", answer: Effect.die("broken") },
  ];
  it.effect.each(noAnswers)("takes a test that $what for a bad one", ({ answer }) =>
    Effect.gen(function* () {
      const { control, log, now, refusal, round } = yield* computer;
      yield* round;
      now.test = answer;
      const ends = yield* Effect.forkChild(round);
      yield* TestClock.adjust("1 minute");
      assert.strictEqual(yield* Fiber.join(ends), "1 minute");
      assert.deepStrictEqual(log, ["test", "start", "test", "stop"]);
      assert.strictEqual(yield* refusal, "not running");
      assert.deepStrictEqual(yield* Ref.get(control.state), {
        state: "stopped",
        reason: { key: "test-not-finished" },
      });
      // The next good test lets it run again.
      now.test = undefined;
      assert.strictEqual(yield* round, "10 minutes");
      assert.isUndefined(yield* refusal);
    }),
  );

  it.effect.each(noAnswers)(
    "does not wait for a repair, a start or a stop that $what",
    ({ answer }) =>
      Effect.gen(function* () {
        const { control, log, now, round } = yield* computer;
        now.start = answer;
        const started = yield* Effect.forkChild(round);
        yield* TestClock.adjust("1 minute");
        assert.strictEqual(yield* Fiber.join(started), "1 minute");
        assert.strictEqual((yield* Ref.get(control.state)).state, "waiting");

        log.length = 0;
        now.open = OPEN;
        now.repair = answer;
        now.stop = answer;
        const stopped = yield* Effect.forkChild(round);
        yield* TestClock.adjust("1 minute");
        yield* TestClock.adjust("1 minute");
        assert.strictEqual(yield* Fiber.join(stopped), "1 minute");
        assert.deepStrictEqual(log, ["test", "repair", "test", "stop"]);
        assert.deepStrictEqual(yield* Ref.get(control.state), {
          state: "stop-not-confirmed",
          reason: OPEN,
        });
      }),
  );

  it.effect("goes on testing when nobody can say any more that a file arrived", () =>
    Effect.gen(function* () {
      const { log, part, rounds, work } = yield* computer;
      const control = yield* makeControl(
        {
          ...part,
          changed: Effect.andThen(Queue.offer(rounds, undefined), Effect.die("broken")),
        },
        Effect.undefined,
      );
      const scope = yield* Scope.make();
      yield* keep(control).pipe(Effect.provideContext(work), Effect.forkIn(scope));
      yield* Queue.take(rounds);
      yield* TestClock.adjust("1 minute");
      yield* Queue.take(rounds);
      yield* Scope.close(scope, Exit.void);
      assert.deepStrictEqual(log, ["start", "stop"]);
    }),
  );

  it.effect("starts nothing after the stop at Work's end", () =>
    Effect.gen(function* () {
      const { control, log, now, work } = yield* computer;
      const testing = yield* Queue.unbounded<void>();
      now.test = Effect.andThen(Queue.offer(testing, undefined), Effect.never);
      const scope = yield* Scope.make();
      yield* keep(control).pipe(
        Effect.provideContext(work),
        Effect.onExit(() => Effect.sync(() => log.push("the keeper's end"))),
        Effect.forkIn(scope),
      );
      yield* Queue.take(testing);
      now.stop = Effect.never;
      const closed = yield* Effect.forkChild(Scope.close(scope, Exit.void));
      yield* TestClock.adjust("1 minute");
      yield* Fiber.join(closed);
      // It waited for the keeper first, and the stop that never answers holds nothing up.
      assert.deepStrictEqual(log, ["test", "stop", "the keeper's end"]);
      assert.strictEqual((yield* Ref.get(control.state)).state, "stop-not-confirmed");
    }),
  );

  it.effect("goes on stopping what an earlier Work left, and says it once", () =>
    Effect.gen(function* () {
      const { log, now, part } = yield* computer;
      const said: Array<unknown> = [];
      const listener = Logger.make(({ message }) => {
        said.push(message);
      });
      now.stops = false;
      const ends = yield* stopLeftOver(part).pipe(
        Effect.provide(Logger.layer([listener])),
        Effect.forkChild,
      );
      yield* TestClock.adjust("30 minutes");
      assert.strictEqual(log.length, 31);
      now.stop = Effect.die("broken");
      yield* TestClock.adjust("1 minute");
      now.stop = Effect.never;
      yield* TestClock.adjust("1 minute");
      assert.strictEqual(said.length, 1);
      now.stop = undefined;
      now.stops = true;
      yield* TestClock.adjust("2 minutes");
      yield* Fiber.join(ends);
      assert.strictEqual(log.length, 34);
    }),
  );

  it.effect("renews the pass for as long as Work runs, and ends with Free time stopped", () =>
    Effect.gen(function* () {
      const { control, log, now, refusal, rounds, work } = yield* computer;
      const scope = yield* Scope.make();
      yield* keep(control).pipe(Effect.provideContext(work), Effect.forkIn(scope));
      yield* Queue.take(rounds);
      for (let round = 0; round < 6; round += 1) {
        assert.isUndefined(yield* refusal);
        yield* TestClock.adjust("9 minutes");
        assert.isUndefined(yield* refusal);
        yield* TestClock.adjust("1 minute");
        yield* Queue.take(rounds);
      }
      assert.isUndefined(yield* refusal);
      assert.strictEqual(log.filter((step) => step === "start").length, 1);
      assert.notInclude(log, "stop");
      yield* Scope.close(scope, Exit.void);
      assert.strictEqual(log.at(-1), "stop");
      assert.isUndefined(now.desk);
    }),
  );
});

describe("the pass", () => {
  it.effect("runs out after 15 minutes without a new test", () =>
    Effect.gen(function* () {
      const { refusal, round } = yield* computer;
      yield* round;
      yield* TestClock.adjust("14 minutes");
      assert.isUndefined(yield* refusal);
      yield* TestClock.adjust("1 minute");
      assert.match((yield* refusal)!, /for 15 minutes/);
      yield* round;
      assert.isUndefined(yield* refusal);
    }),
  );

  it.effect("fits only the T3 that asked for it, and only for 15 minutes", () =>
    Effect.gen(function* () {
      const { workKey } = yield* computer;
      const desk = makeDesk(workKey);
      const question = yield* desk.question;
      assert.match((yield* desk.refusal)!, /first has to test/);
      // Free time was started again: what the earlier one asked is worth nothing.
      assert.isFalse(yield* makeDesk(workKey).pass(question));
      assert.isFalse(yield* desk.pass(question.replace(/^\d+/u, "99999999")));
      assert.isFalse(yield* desk.pass(""));
      yield* TestClock.adjust("15 minutes");
      assert.isFalse(yield* desk.pass(question));
      assert.isDefined(yield* desk.refusal);
    }),
  );

  it.effect("is over when the computer's clock was set back", () =>
    Effect.gen(function* () {
      const { workKey } = yield* computer;
      const desk = makeDesk(workKey);
      yield* TestClock.setTime(3_600_000);
      assert.isTrue(yield* desk.pass(yield* desk.question));
      assert.isUndefined(yield* desk.refusal);
      yield* TestClock.setTime(1_800_000);
      assert.isDefined(yield* desk.refusal);
    }),
  );

  it.effect("comes only from Work's key", () =>
    Effect.gen(function* () {
      const { free, work, workKey } = yield* computer;
      const desk = makeDesk(workKey);
      const passWith = (one: T3) =>
        Effect.gen(function* () {
          const order = yield* signOrder(keyOf(one), {
            do: "pass",
            question: yield* desk.question,
          });
          return yield* answerAsk(desk, { ask: "order", order });
        }).pipe(Effect.provideContext(free));
      // An agent of Free time has Free time's own key.
      assert.property(yield* passWith(free), "refused");
      assert.isDefined(yield* desk.refusal);
      assert.deepStrictEqual(yield* passWith(work), { done: "pass" });
      assert.isUndefined(yield* desk.refusal);
    }),
  );
});

describe("which one is Free time", () => {
  it.effect("is what Work saw answer there, with its key, also after Work starts again", () =>
    Effect.gen(function* () {
      const { control, free, now, part, round, work } = yield* computer;
      yield* round;
      const entry = { environmentId: FREE, key: hostKeyThumbprint(keyOf(free).publicKey)! };
      const side = {
        side: "work" as const,
        key: hostKeyThumbprint(keyOf(work).publicKey)!,
        freeTime: [entry],
      };
      assert.deepStrictEqual(yield* SubscriptionRef.get(control.side), side);

      // Work started again, and the folder is open: Free time does not run, and still has its name.
      now.open = OPEN;
      const again = yield* makeControl(part, Effect.succeed(OPEN));
      const scope = yield* Scope.make();
      yield* keep(again).pipe(Effect.provideContext(work), Effect.forkIn(scope));
      const told = yield* SubscriptionRef.changes(again.side).pipe(
        Stream.filter((value) => value !== undefined),
        Stream.runHead,
      );
      assert.deepStrictEqual(Option.getOrUndefined(told), side);
      yield* Scope.close(scope, Exit.void);

      // The account was made again: the new T3 comes first, the old one keeps its name.
      const other = yield* t3(EnvironmentId.make("env-free-2"));
      now.open = undefined;
      now.free = other;
      yield* round;
      const after = yield* SubscriptionRef.get(control.side);
      assert.deepStrictEqual(
        after?.side === "work" ? after.freeTime.map(({ environmentId }) => environmentId) : [],
        [EnvironmentId.make("env-free-2"), FREE],
      );
    }),
  );

  const list = (one: T3) => {
    const store = Context.get(one, ServerSecretStore.ServerSecretStore);
    return {
      read: store
        .get("free-time-entries")
        .pipe(Effect.map(Option.map((bytes) => new TextDecoder().decode(bytes)))),
      write: (text: string) => store.set("free-time-entries", new TextEncoder().encode(text)),
    };
  };
  const named = (side: ProtectedSide | undefined): Array<string> =>
    side?.side === "work" ? side.freeTime.map(({ environmentId }) => environmentId) : [];

  it.effect("stays Free time, however many others it shows afterwards", () =>
    Effect.gen(function* () {
      const { control, free, now, refusal, round, work, workKey } = yield* computer;
      // The person approves this one.
      const ask = connectFreeTime(control, "me@example.test").pipe(Effect.provideContext(work));
      yield* round;
      yield* ask;
      for (let other = 1; other <= 8; other += 1) {
        now.desk = makeDesk(workKey);
        now.free = yield* t3(EnvironmentId.make(`env-other-${other}`));
        yield* round;
      }
      assert.include(named(yield* SubscriptionRef.get(control.side)), FREE);

      // There is no room for the last one: no pass, no link, and the reason.
      const full = { key: "free-time-list-full", blanks: { count: "8" } } as const;
      assert.match((yield* refusal)!, /first has to test/);
      assert.deepStrictEqual(yield* Ref.get(control.state), { state: "waiting", reason: full });
      assert.deepStrictEqual(yield* ask, { refused: protectedReasonText(full) });
      assert.notInclude(named(yield* SubscriptionRef.get(control.side)), "env-other-8");

      // One that is known may still work, and no name was lost for it.
      now.free = free;
      yield* round;
      assert.isUndefined(yield* refusal);
      const kept = Option.getOrThrow(yield* list(work).read);
      assert.strictEqual(JSON.parse(kept).length, 8);
    }),
  );

  it.effect("keeps its entry when another key comes with its name, or two come at once", () =>
    Effect.gen(function* () {
      const { control, now, part, round, work, workKey } = yield* computer;
      yield* round;
      now.free = yield* t3(FREE);
      yield* round;
      const others = [
        yield* t3(EnvironmentId.make("env-a")),
        yield* t3(EnvironmentId.make("env-b")),
      ];
      const desk = makeDesk(workKey);
      yield* Effect.forEach(
        others,
        (other) => {
          const ask = (question: string) =>
            answerAsk(desk, decodeAsk(question)).pipe(
              Effect.map((answer) => JSON.stringify(answer)),
              Effect.provideContext(other),
            );
          return connectFreeTime({ ...control, part: { ...part, ask } }, "me@example.test");
        },
        { concurrency: 2 },
      ).pipe(Effect.provideContext(work));
      assert.sameMembers(named(yield* SubscriptionRef.get(control.side)), [
        "env-a",
        "env-b",
        FREE,
        FREE,
      ]);
    }),
  );

  it.effect("is never lost because the list could not be read", () =>
    Effect.gen(function* () {
      const { control, now, part, refusal, round, work } = yield* computer;
      yield* round;
      const good = Option.getOrThrow(yield* list(work).read);
      for (const broken of ["", good.slice(0, -4)]) {
        yield* list(work).write(broken);
        now.desk = undefined;
        const again = yield* makeControl(part, Effect.undefined);
        assert.strictEqual(yield* keepOnce(again).pipe(Effect.provideContext(work)), "1 minute");
        assert.deepStrictEqual(yield* Ref.get(again.state), {
          state: "waiting",
          reason: { key: "free-time-list-unreadable" },
        });
        assert.isDefined(yield* refusal);
        assert.strictEqual(Option.getOrThrow(yield* list(work).read), broken);
        // It can be read again: nothing is lost, and it works.
        yield* list(work).write(good);
        now.free = yield* t3(EnvironmentId.make("env-new"));
        yield* keepOnce(again).pipe(Effect.provideContext(work));
        assert.deepStrictEqual(named(yield* SubscriptionRef.get(again.side)), ["env-new", FREE]);
        assert.isUndefined(yield* refusal);
      }
      assert.deepStrictEqual(named(yield* SubscriptionRef.get(control.side)), [FREE]);
    }),
  );

  it.effect("is never Work itself, whatever the T3 there says", () =>
    Effect.gen(function* () {
      const { control, now, refusal, round, workKey } = yield* computer;
      now.free = yield* t3(WORK);
      now.desk = makeDesk(workKey);
      now.starts = false;
      assert.strictEqual(yield* round, "1 minute");
      assert.isUndefined(yield* SubscriptionRef.get(control.side));
      assert.isDefined(yield* refusal);
    }),
  );
});

describe("the link of Free time", () => {
  it.effect("is asked for only by Work", () =>
    Effect.gen(function* () {
      const { control, now, round, free, work, workKey } = yield* computer;
      // Not running: there is nobody to ask.
      const ask = connectFreeTime(control, "me@example.test").pipe(Effect.provideContext(work));
      assert.isUndefined(yield* ask);
      yield* round;
      // This build has no T3 Connect; the order itself was accepted.
      assert.deepStrictEqual(yield* ask, { refused: "T3 Connect is unavailable in this build." });

      const desk = (now.desk = makeDesk(workKey));
      const order = yield* signOrder(keyOf(free), {
        do: "connect",
        question: yield* desk.question,
        address: "other@example.test",
      });
      const answer = yield* answerAsk(desk, { ask: "order", order }).pipe(
        Effect.provideContext(free),
      );
      assert.deepStrictEqual(answer, { refused: "This order is not from Work, or too old." });
    }),
  );
});

const HOSTS = [
  { platform: "win32", kind: "windows-pc", folder: "C:\\work\\App" },
  { platform: "win32", kind: "windows-server", folder: "D:\\work\\App" },
  { platform: "darwin", kind: "mac", folder: "/Users/me/app" },
  { platform: "linux", kind: "linux", folder: "/home/me/app" },
] as const satisfies ReadonlyArray<{
  readonly platform: NodeJS.Platform;
  readonly kind: ProtectedHostKind;
  readonly folder: string;
}>;

describe.each(HOSTS)("a T3 that was started as Free time on $kind", (host) => {
  const recordAt = (options: {
    readonly account?: string;
    readonly allPowerful?: boolean;
    readonly recorded?: boolean;
    /** Linux: whether the system said that this account may not ask for the record. */
    readonly keptBack?: boolean;
    readonly unfinished?: boolean;
    readonly value?: string;
  }) =>
    Effect.gen(function* () {
      const { workKey } = yield* computer;
      const linux = host.kind === "linux";
      const record = {
        version: 1 as const,
        checkVersion: PROTECTED_CHECK_VERSION,
        host: host.kind,
        accounts: { person: "person", freeTime: "free" },
        projects: [
          {
            folder: { path: host.folder, number: { volume: "1", file: "2" } },
            account: {
              instanceId: ProviderInstanceId.make("codex"),
              driver: ProviderDriverKind.make("codex"),
            },
          },
        ] as const,
      };
      const system: ProtectedSystem = {
        kind: host.kind,
        recordPath: managedPolicyPath(host.platform),
        askRecord: linux ? Effect.undefined : undefined,
        recordKeptBack: linux ? Effect.succeed(options.keptBack ?? true) : undefined,
        refusal: Effect.undefined,
        identityProvenBy: undefined,
        version: Effect.undefined,
        account: Effect.succeed({
          number: options.account ?? "free",
          allPowerful: options.allPowerful ?? false,
        }),
        folderNumber: () => Effect.undefined,
        check: undefined,
      };
      const policy = yield* ManagedPolicy.fromDocument(
        managedPolicyPath(host.platform),
        options.recorded === false
          ? undefined
          : {
              schemaVersion: 1,
              organization: PROTECTED_RECORD_ORGANIZATION,
              protectedProjects: options.unfinished
                ? { version: 1, setup: "unfinished" }
                : linux
                  ? { version: 1 }
                  : record,
            },
      );
      const judged = yield* withProtectedRecord(policy, host.platform).pipe(
        Effect.provideService(ProtectedSystemForTests, system),
        Effect.provide(
          Layer.mergeAll(
            NodeServices.layer,
            ConfigProvider.layer(
              ConfigProvider.fromUnknown({
                [FREE_TIME_OF]: options.value ?? startValueOf(workKey.publicKey),
              }),
            ),
            FileSystem.layerNoop({}),
          ),
        ),
      );
      return protectedRecordOf(judged);
    });
  const mayStart = (record: ProtectedRecord) =>
    startRefusal({ protectedProjects: record }, host.folder);

  it.effect("starts anything, but only with a pass", () =>
    Effect.gen(function* () {
      const record = yield* recordAt({});
      if (record.kind !== "free-time") return assert.fail(JSON.stringify(record));
      // A text by a model, such as a title, is a start too: until the pass one is made without it.
      const text = protectedText(
        { serverSettings: { protectedProjects: record } } as Parameters<typeof protectedText>[0],
        "generateThreadTitle",
        { instanceId: ProviderInstanceId.make("codex"), model: "any" },
        null,
        () => Effect.succeed("plain"),
      );
      assert.deepStrictEqual(yield* text, { text: "plain" });
      assert.match((yield* mayStart(record))!, /first has to test/);
      assert.isTrue(yield* record.desk.pass(yield* record.desk.question));
      assert.isUndefined(yield* mayStart(record));
      assert.isUndefined(yield* text);
      assert.isUndefined(yield* startRefusal({ protectedProjects: record }, undefined));
    }),
  );

  it.effect("starts nothing where it cannot be Free time", () =>
    Effect.gen(function* () {
      const cases = {
        "no record": { recorded: false },
        "no key": { value: "nonsense" },
        "an administrator": { allPowerful: true },
        // In the person's own account the word would open the gate for every project.
        "the person's account": { account: "person", keptBack: false },
        "a setup that was cut off": { unfinished: true },
      };
      for (const [name, options] of Object.entries(cases)) {
        assert.strictEqual((yield* recordAt(options)).kind, "unreadable", name);
      }
    }),
  );
});

describe("the T3 of Free time", () => {
  const asFreeTime = Effect.provide(
    ConfigProvider.layer(ConfigProvider.fromUnknown({ [FREE_TIME_OF]: "a-key" })),
  );
  const asBefore = Effect.provide(ConfigProvider.layer(ConfigProvider.fromUnknown({})));

  it.effect("signs in by code only; every other T3 as the device asks", () =>
    Effect.gen(function* () {
      const page = { callbackMode: "server" as const };
      assert.deepStrictEqual(yield* signInByCode(page).pipe(asFreeTime), {
        callbackMode: "client",
      });
      assert.deepStrictEqual(yield* signInByCode({}).pipe(asFreeTime), { callbackMode: "client" });
      assert.strictEqual(yield* signInByCode(page).pipe(asBefore), page);
      assert.deepStrictEqual(yield* signInByCode({}).pipe(asBefore), {});
    }),
  );

  it.effect("a device that asks for the sign-in page on this computer gets the code", () =>
    Effect.gen(function* () {
      const modes: Array<string | undefined> = [];
      const registry = {
        listInstances: Effect.succeed([]),
        getInstance: () =>
          Effect.succeed({
            auth: {
              start: (...[, , , , mode]: ReadonlyArray<string | undefined>) =>
                Effect.sync(() => {
                  modes.push(mode);
                  return { flowId: "flow" };
                }),
            },
            snapshot: { getSnapshot: Effect.succeed({ auth: { status: "unauthenticated" } }) },
          }),
      } as unknown as ProviderInstanceRegistry.ProviderInstanceRegistry["Service"];
      const service = yield* ProviderAuthService.makeWithRelease(() => Effect.void).pipe(
        Effect.provideService(ProviderInstanceRegistry.ProviderInstanceRegistry, registry),
        Effect.provideService(ProjectionStore.ProjectionStoreV2, {} as never),
      );
      for (const name of ["claudeAgent", "codex"]) {
        const input = {
          instanceId: ProviderInstanceId.make(name),
          callbackMode: "server" as const,
        };
        yield* service.start(input, "device").pipe(asFreeTime);
        yield* service.start(input, "device").pipe(asBefore);
      }
      assert.deepStrictEqual(modes, ["client", "server", "client", "server"]);
    }),
  );

  it.effect(
    "sends the person to their own T3 for the browser's setup, with no command for root",
    () =>
      Effect.gen(function* () {
        const output = "chrome: error while loading shared libraries: libnss3.so: cannot open";
        const host = Effect.provide(
          Layer.mergeAll(
            Layer.succeed(HostProcess.Platform, "linux"),
            Layer.succeed(HostProcess.UserId, 1000),
            Layer.succeed(HostProcess.ExecutablePath, "/usr/bin/node"),
            Layer.succeed(ChildProcessSpawner.ChildProcessSpawner, {
              string: () => Effect.succeed(`${output}\n\tlibnss3.so => not found\n`),
            } as unknown as ChildProcessSpawner.ChildProcessSpawner["Service"]),
          ).pipe(Layer.provideMerge(NodeServices.layer)),
        );
        const command = resolveRootCliCommand("browser setup", ["--base-dir", "/home/free/.t3"]);
        assert.strictEqual(yield* command.pipe(host, asFreeTime), "t3 browser setup");
        assert.match(yield* command.pipe(host, asBefore), /^sudo /);
        for (const failure of [PreviewBrowserHost.NO_SANDBOX_SIGNATURE, output]) {
          const diagnosed = PreviewBrowserHost.diagnoseLaunchFailure({
            executable: "/chrome",
            output: failure,
            setupCommand: "sudo t3 browser setup",
          }).pipe(host);
          assert.match((yield* diagnosed.pipe(asBefore))!.message, /sudo t3 browser setup/);
          const said = (yield* diagnosed.pipe(asFreeTime))!.message;
          assert.match(said, /from your own T3/);
          assert.notInclude(said, "sudo");
        }
      }),
  );

  it.effect("offers no update that needs root", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const prefix = yield* fs.realPath(yield* fs.makeTempDirectoryScoped());
      yield* fs.makeDirectory(`${prefix}/bin`);
      const command = `${prefix}/bin/codex`;
      const port = `#!/bin/sh\necho "${command} is provided by: codex"\n`;
      yield* fs.writeFileString(`${prefix}/bin/port`, port, { mode: 0o755 });
      const update = resolvePackageManagedProviderMaintenance(
        {
          provider: ProviderDriverKind.make("codex"),
          npmPackageName: "@openai/codex",
          nativeUpdate: null,
        },
        {
          binaryPath: "codex",
          resolvedCommandPath: command,
          realCommandPath: command,
          env: {},
          platform: "darwin",
        },
      );
      const inFreeTime = { [FREE_TIME_OF]: "a-key" };
      assert.strictEqual((yield* update).manualCommand, "sudo port upgrade codex");
      const offered = yield* update.pipe(
        Effect.provideService(HostProcess.Environment, inFreeTime),
      );
      assert.isUndefined(offered.manualCommand);
      assert.isNull(offered.update);
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("says who has to do a step as root, and names no command for it", () =>
    Effect.gen(function* () {
      const offers = Effect.fail({ _tag: "Offers", message: "Run `sudo t3`" }).pipe(
        noRootStep("Offers", TAILSCALE_OPERATOR),
        Effect.flip,
      );
      assert.match((yield* offers.pipe(asFreeTime)).message, /from your own T3/);
      assert.notInclude((yield* offers.pipe(asFreeTime)).message, "sudo");
      assert.strictEqual((yield* offers.pipe(asBefore))._tag, "Offers");
    }),
  );

  it.effect("sets up no start of its own", () =>
    Effect.gen(function* () {
      const error = yield* CliService.reconcileService().pipe(asFreeTime, Effect.flip);
      assert.match(error.message, /Work starts it/);
    }).pipe(
      // It refuses before it asks for anything.
      Effect.provideContext(
        Context.empty() as Context.Context<
          Effect.Services<ReturnType<typeof CliService.reconcileService>>
        >,
      ),
    ),
  );

  it.effect("without a protected project nothing is said to a device", () =>
    Effect.gen(function* () {
      assert.deepStrictEqual(yield* inConfig({}), {});
      assert.deepStrictEqual(
        yield* inConfig({ protectedProjects: { kind: "unreadable", reason: "damaged" } }),
        {},
      );
    }),
  );
});
