import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import {
  defaultInstanceIdForDriver,
  ProviderDriverKind,
  ProviderInstanceId,
  type ServerProvider,
  type ServerProviderAuth,
  type ServerProviderUsageLimits,
  type ServerProviderUsageWindow,
} from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Path from "effect/Path";
import * as PlatformError from "effect/PlatformError";
import * as PubSub from "effect/PubSub";
import * as Queue from "effect/Queue";
import * as Stream from "effect/Stream";
import { TestClock } from "effect/testing";

import { ServerConfig } from "../config.ts";
import { ProviderRegistry } from "../provider/ProviderRegistry.ts";
import * as UsageReadingsHistory from "./UsageReadingsHistory.ts";
import {
  historyFileName,
  accountOf,
  DEFAULT_RETENTION_MS,
  type HistoryReading,
  make,
  shouldRecord,
  type UsageReading,
} from "./UsageReadingsHistory.ts";

const CLAUDE = ProviderDriverKind.make("claudeAgent");
const CODEX = ProviderDriverKind.make("codex");
const ANTIGRAVITY = ProviderDriverKind.make("antigravity");
const INSTANCE = defaultInstanceIdForDriver(CLAUDE);
const SECOND = ProviderInstanceId.make("claude_second");
const NOW_MS = Date.parse("2026-11-13T12:00:00.000Z");

const at = (offsetMs: number) => DateTime.formatIso(DateTime.makeUnsafe(NOW_MS + offsetMs));
const MINUTE = 60 * 1000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const RESET = "2026-11-20T13:00:00.000Z";

const weekly = (usedPercent: number, extra?: Partial<ServerProviderUsageWindow>) => ({
  id: "seven_day",
  kind: "weekly" as const,
  label: "Weekly",
  usedPercent,
  resetsAt: RESET,
  ...extra,
});

const limits = (
  checkedAt: string,
  weeklyPercent: number,
  overrides?: Partial<ServerProviderUsageLimits>,
): ServerProviderUsageLimits => ({
  checkedAt,
  windows: [weekly(weeklyPercent)],
  ...overrides,
});

const provider = (
  usageLimits: ServerProviderUsageLimits | undefined,
  instanceId: ProviderInstanceId = INSTANCE,
  extra?: { readonly auth?: Partial<ServerProviderAuth>; readonly driver?: ProviderDriverKind },
): ServerProvider => ({
  instanceId,
  driver: extra?.driver ?? CLAUDE,
  enabled: true,
  installed: true,
  version: "1.0.0",
  status: "ready",
  auth: { status: "authenticated", ...extra?.auth },
  checkedAt: usageLimits?.checkedAt ?? at(0),
  models: [],
  slashCommands: [],
  skills: [],
  ...(usageLimits === undefined ? {} : { usageLimits }),
});

const reading = (
  checkedAt: string,
  weeklyPercent: number,
  extra?: Partial<UsageReading>,
): UsageReading => ({
  checkedAt,
  windows: limits(checkedAt, weeklyPercent).windows,
  ...extra,
});

const percents = (readings: ReadonlyArray<UsageReading>) =>
  readings.map((entry) => entry.windows[0]?.usedPercent);

const segments = (readings: ReadonlyArray<HistoryReading>) =>
  readings.map((entry) => entry.segment);

const historyDirectory = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const root = yield* fs.makeTempDirectoryScoped({ prefix: "usage-readings-" });
  return path.join(root, "usage-readings");
});

/** Writes a history file the way an earlier run left it. */
const seedHistory = (directory: string, instanceId: ProviderInstanceId, lines: string) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    yield* fs.makeDirectory(directory, { recursive: true });
    const file = path.join(directory, historyFileName(instanceId));
    yield* fs.writeFileString(file, lines);
    return file;
  });

const jsonLines = (readings: ReadonlyArray<UsageReading>) =>
  readings.map((entry) => `${JSON.stringify(entry)}\n`).join("");

const fileLines = (file: string) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    return (yield* fs.readFileString(file)).split("\n").filter(Boolean);
  });

/** The real file system, except that reads of `unreadable` fail as if access were denied. */
const failingReadsOf = (unreadable: string, denied: () => boolean = () => true) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const faulty: FileSystem.FileSystem = {
      ...fs,
      readFileString: (filePath, encoding) =>
        filePath === unreadable && denied()
          ? Effect.fail(
              PlatformError.systemError({
                _tag: "PermissionDenied",
                module: "FileSystem",
                method: "readFileString",
                pathOrDescriptor: filePath,
              }),
            )
          : fs.readFileString(filePath, encoding),
    };
    return faulty;
  });

/**
 * A volume as on Windows: names that differ only by case are one entry, and a device name before
 * the first dot is no file.
 */
const windowsVolume = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const entry = (filePath: string) =>
    Effect.gen(function* () {
      const name = path.basename(filePath);
      if (/^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(name)) return yield* diskFull(filePath);
      const names = yield* fs
        .readDirectory(path.dirname(filePath))
        .pipe(Effect.orElseSucceed((): Array<string> => []));
      const found = names.find((other) => other.toLowerCase() === name.toLowerCase());
      return path.join(path.dirname(filePath), found ?? name);
    });
  const volume: FileSystem.FileSystem = {
    ...fs,
    exists: (filePath) => entry(filePath).pipe(Effect.flatMap(fs.exists)),
    readFileString: (filePath, encoding) =>
      entry(filePath).pipe(Effect.flatMap((file) => fs.readFileString(file, encoding))),
    writeFileString: (filePath, data, writeOptions) =>
      entry(filePath).pipe(Effect.flatMap((file) => fs.writeFileString(file, data, writeOptions))),
    remove: (filePath, removeOptions) =>
      entry(filePath).pipe(Effect.flatMap((file) => fs.remove(file, removeOptions))),
    rename: (from, to) =>
      Effect.all([entry(from), entry(to)]).pipe(
        Effect.flatMap(([source, target]) => fs.rename(source, target)),
      ),
  };
  return volume;
});

/** Collects warning and info messages logged by the effect it is provided to. */
const logCollector = () => {
  const warnings: Array<string> = [];
  const infos: Array<string> = [];
  const logger = Logger.make(({ logLevel, message }) => {
    const text = String(Array.isArray(message) ? message[0] : message);
    if (logLevel === "Warn") warnings.push(text);
    if (logLevel === "Info") infos.push(text);
  });
  return { warnings, infos, layer: Logger.layer([logger], { mergeWithExisting: false }) };
};

const diskFull = (filePath: string) =>
  PlatformError.systemError({
    _tag: "Unknown",
    module: "FileSystem",
    method: "writeFileString",
    description: "disk full",
    pathOrDescriptor: filePath,
  });

it.layer(NodeServices.layer)("UsageReadingsHistory", (it) => {
  it("records a reading only when the meter moved, an account changed or the heartbeat is due", () => {
    const first = reading(at(0), 40);
    assert.isTrue(shouldRecord(undefined, first));
    assert.isFalse(shouldRecord(first, reading(at(MINUTE), 40)));
    assert.isFalse(shouldRecord(first, reading(at(MINUTE), 40.04)));
    assert.isTrue(shouldRecord(first, reading(at(MINUTE), 41)));
    assert.isTrue(shouldRecord(first, reading(at(30 * MINUTE), 40)));
    assert.isTrue(shouldRecord(first, reading(at(MINUTE), 40, { account: "other" })));
    // The same account, now reported by the instance itself instead of borrowed.
    const borrowed = reading(at(0), 40, { account: "a", borrowed: true });
    assert.isTrue(shouldRecord(borrowed, reading(at(MINUTE), 40, { account: "a" })));
    assert.isTrue(shouldRecord(first, { ...reading(at(MINUTE), 40), windows: [] }));
    // The same probe republished, or an older one arriving late, is not history.
    assert.isFalse(shouldRecord(first, reading(at(0), 55)));
    assert.isFalse(shouldRecord(first, reading(at(-MINUTE), 55)));
    // A full read is recorded even when nothing moved: it confirms every window it returned.
    // An unchanged full read is recorded only after a known partial one.
    assert.isFalse(shouldRecord(first, reading(at(MINUTE), 40, { full: true })));
    assert.isTrue(shouldRecord(first, reading(at(MINUTE), 40, { full: true }), undefined, true));
    assert.isFalse(shouldRecord(first, reading(at(0), 40, { full: true })));
  });

  it("records a move of at least 0.1 point, in either direction, and nothing smaller", () => {
    const from = (percent: number) => reading(at(0), percent);
    const to = (percent: number) => reading(at(MINUTE), percent);
    // 40.04 and 40.06 sit on either side of a 0.1 rounding edge but are 0.02 apart.
    assert.isFalse(shouldRecord(from(40.04), to(40.06)));
    assert.isFalse(shouldRecord(from(40), to(40.09)));
    assert.isTrue(shouldRecord(from(40), to(40.1)));
    assert.isTrue(shouldRecord(from(40), to(39.9)));
    assert.isTrue(shouldRecord(from(0.2), to(0.3)));
  });

  it("records a moved reset, a changed availability and a changed window length", () => {
    const first = reading(at(0), 40);
    const next = (window: Partial<ServerProviderUsageWindow>) => ({
      checkedAt: at(MINUTE),
      windows: [weekly(40, window)],
    });
    assert.isTrue(shouldRecord(first, next({ resetsAt: "2026-11-20T14:00:00.000Z" })));
    assert.isFalse(shouldRecord(first, next({ resetsAt: "2026-11-20T13:00:00.400Z" })));
    assert.isTrue(shouldRecord(first, next({ windowDurationMins: 10_080 })));
    assert.isTrue(shouldRecord(first, reading(at(MINUTE), 40, { unavailable: "probeFailed" })));
    // A reset that disappears or appears, a window of another kind, a window under another id.
    const noReset = (checkedAt: string): UsageReading => ({
      checkedAt,
      windows: [{ id: "seven_day", kind: "weekly", label: "Weekly", usedPercent: 40 }],
    });
    assert.isTrue(shouldRecord(first, noReset(at(MINUTE))));
    assert.isTrue(shouldRecord(noReset(at(0)), reading(at(MINUTE), 40)));
    assert.isTrue(shouldRecord(first, next({ kind: "session" })));
    assert.isTrue(shouldRecord(first, next({ id: "seven_day_opus" })));
  });

  it("compares windows by id, whatever order they arrive in", () => {
    const session = { id: "five_hour", kind: "session" as const, label: "5h", usedPercent: 10 };
    const first: UsageReading = { checkedAt: at(0), windows: [weekly(40), session] };
    const swapped: UsageReading = { checkedAt: at(MINUTE), windows: [session, weekly(40)] };
    assert.isFalse(shouldRecord(first, swapped));
  });

  it.effect("appends changed readings per instance and skips providers without limits", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const history = yield* make({ directory });

      yield* history.record([provider(limits(at(0), 40)), provider(undefined, SECOND)]);
      yield* history.record([provider(limits(at(0), 40))]);
      // A new usage stamp with no provider check (not a full read) and no move is not history.
      yield* history.record([{ ...provider(limits(at(MINUTE), 40)), checkedAt: at(0) }]);
      yield* history.record([provider(limits(at(2 * MINUTE), 42))]);

      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40, 42]);
      assert.deepStrictEqual(yield* history.readings(SECOND), []);
      assert.deepStrictEqual(
        percents(yield* history.readings(INSTANCE, { sinceMs: NOW_MS + MINUTE })),
        [42],
      );
      const fs = yield* FileSystem.FileSystem;
      assert.deepStrictEqual(yield* fs.readDirectory(directory), [historyFileName(INSTANCE)]);
    }),
  );

  it.effect("marks a reading full only when a provider check brought new limits", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + HOUR);
      const directory = yield* historyDirectory;
      const history = yield* make({ directory });
      const checked = (providerAt: string, usage: ServerProviderUsageLimits): ServerProvider => ({
        ...provider(usage),
        checkedAt: providerAt,
      });

      // First sight after start: nothing to compare with, so not known to be full.
      yield* history.record([checked(at(0), limits(at(0), 40))]);
      // A streamed update: the usage stamp moves, the provider check does not.
      yield* history.record([checked(at(0), limits(at(MINUTE), 41))]);
      // A provider check with new limits, nothing moved: full, and recorded after the partial one.
      yield* history.record([checked(at(2 * MINUTE), limits(at(2 * MINUTE), 41))]);
      // A provider check that kept the published limits (same usage stamp): nothing new.
      yield* history.record([checked(at(3 * MINUTE), limits(at(2 * MINUTE), 41))]);
      // A provider check whose usage read failed: not full.
      yield* history.record([
        checked(
          at(4 * MINUTE),
          limits(at(4 * MINUTE), 41, { unavailable: { reason: "probeFailed" } }),
        ),
      ]);
      // A provider check after a streamed update in between: full again.
      yield* history.record([checked(at(4 * MINUTE), limits(at(5 * MINUTE), 43))]);
      yield* history.record([checked(at(6 * MINUTE), limits(at(6 * MINUTE), 44))]);
      // Full after full with nothing moved adds only time: left to the heartbeat.
      yield* history.record([checked(at(7 * MINUTE), limits(at(7 * MINUTE), 44))]);
      // A streamed update is recorded (partial); a smaller streamed move after it is not.
      yield* history.record([checked(at(7 * MINUTE), limits(at(8 * MINUTE), 45))]);
      yield* history.record([checked(at(7 * MINUTE), limits(at(9 * MINUTE), 45.05))]);
      // Then a provider check that failed and kept those published limits: only the provider
      // stamp moved. Not full, so it neither confirms every window nor gets recorded.
      yield* history.record([checked(at(10 * MINUTE), limits(at(9 * MINUTE), 45.05))]);

      const served = yield* history.readings(INSTANCE);
      assert.deepStrictEqual(
        served.map((entry) => [entry.checkedAt, entry.full === true]),
        [
          [at(0), false],
          [at(MINUTE), false],
          [at(2 * MINUTE), true],
          [at(4 * MINUTE), false],
          [at(5 * MINUTE), false],
          [at(6 * MINUTE), true],
          [at(8 * MINUTE), false],
        ],
      );
    }),
  );

  it.effect("an older update replayed after a newer read at start is never a full read", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + HOUR);
      const directory = yield* historyDirectory;
      const checked = (providerAt: string, usage: ServerProviderUsageLimits): ServerProvider => ({
        ...provider(usage),
        checkedAt: providerAt,
      });
      const before = yield* make({ directory });
      yield* before.record([checked(at(0), limits(at(0), 40))]);

      // After a restart a streamed update (45%) and then a provider check (40%) are published
      // between subscribe and read. The read returns the check: nothing new over the 40% on disk.
      const after = yield* make({ directory });
      yield* after.record([checked(at(3 * MINUTE), limits(at(3 * MINUTE), 40))]);
      // The drain replays the older streamed update: history, but not a full read.
      yield* after.record([checked(at(0), limits(at(2 * MINUTE), 45))]);
      // A streamed update after the check is not full either: the replay did not take the stamps back.
      yield* after.record([checked(at(3 * MINUTE), limits(at(4 * MINUTE), 46))]);
      // The next provider check is full.
      yield* after.record([checked(at(5 * MINUTE), limits(at(5 * MINUTE), 46))]);
      // The clock steps back a day: the stamps seen before are now ahead of it, so they cannot
      // mark what follows as a replay. A check after the step is a full read, as before.
      yield* TestClock.setTime(NOW_MS - DAY);
      yield* after.record([checked(at(-DAY), limits(at(-DAY), 46))]);
      yield* after.record([checked(at(-DAY), limits(at(-DAY + MINUTE), 47))]);
      yield* after.record([checked(at(-DAY + 2 * MINUTE), limits(at(-DAY + 2 * MINUTE), 47))]);

      yield* TestClock.setTime(NOW_MS + HOUR);
      const served = yield* after.readings(INSTANCE);
      assert.deepStrictEqual(
        served.map((entry) => [entry.checkedAt, entry.full === true]),
        [
          [at(0), false],
          [at(2 * MINUTE), false],
          [at(4 * MINUTE), false],
          [at(5 * MINUTE), true],
          [at(-DAY), true],
          [at(-DAY + MINUTE), false],
          [at(-DAY + 2 * MINUTE), true],
        ],
      );
    }),
  );

  it.effect("a check with a newer provider stamp but an older usage stamp keeps both newest", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + HOUR);
      const directory = yield* historyDirectory;
      const history = yield* make({ directory });
      const checked = (providerAt: string, usage: ServerProviderUsageLimits): ServerProvider => ({
        ...provider(usage),
        checkedAt: providerAt,
      });
      const failed = { unavailable: { reason: "probeFailed" as const } };

      // A failed probe at 12:00.
      yield* history.record([checked(at(0), limits(at(0), 40, failed))]);
      // A check starts at 12:01; while its probe runs, a streamed update at 12:02 merges into the
      // failed limits (they stay failed, the provider stamp stays 12:00).
      yield* history.record([checked(at(0), limits(at(2 * MINUTE), 45, failed))]);
      // The check returns with the probe it took at 12:01: provider stamp newer, usage stamp older.
      yield* history.record([checked(at(MINUTE), limits(at(MINUTE), 50))]);
      // The next streamed update moves only the usage stamp: not a full read.
      yield* history.record([checked(at(MINUTE), limits(at(3 * MINUTE), 55))]);
      // A provider check after it is full.
      yield* history.record([checked(at(4 * MINUTE), limits(at(4 * MINUTE), 56))]);

      const served = yield* history.readings(INSTANCE);
      assert.deepStrictEqual(
        served.map((entry) => [entry.checkedAt, entry.full === true]),
        [
          [at(0), false],
          [at(2 * MINUTE), false],
          [at(3 * MINUTE), false],
          [at(4 * MINUTE), true],
        ],
      );
    }),
  );

  it.effect("a replay with only an older usage stamp keeps the newest usage stamp", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + HOUR);
      const directory = yield* historyDirectory;
      const checked = (providerAt: string, usage: ServerProviderUsageLimits): ServerProvider => ({
        ...provider(usage),
        checkedAt: providerAt,
      });
      const before = yield* make({ directory });
      yield* before.record([checked(at(0), limits(at(0), 40))]);

      // Check S1 (12:01, 45%), then a streamed update S2 (12:01/12:02, 40%). After a restart the
      // read returns S2 (nothing new over the 40% on disk) and the drain replays S1.
      const after = yield* make({ directory });
      yield* after.record([checked(at(MINUTE), limits(at(2 * MINUTE), 40))]);
      yield* after.record([checked(at(MINUTE), limits(at(MINUTE), 45))]);
      // A check that kept the published limits (S2's): only the provider stamp moved, not full.
      yield* after.record([checked(at(3 * MINUTE), limits(at(2 * MINUTE), 40))]);

      const served = yield* after.readings(INSTANCE);
      assert.deepStrictEqual(
        served.map((entry) => [entry.checkedAt, entry.full === true]),
        [
          [at(0), false],
          [at(MINUTE), false],
          [at(2 * MINUTE), false],
        ],
      );
    }),
  );

  it.effect("a replay with only an older provider stamp keeps the newest provider stamp", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + HOUR);
      const directory = yield* historyDirectory;
      const checked = (providerAt: string, usage: ServerProviderUsageLimits): ServerProvider => ({
        ...provider(usage),
        checkedAt: providerAt,
      });
      const before = yield* make({ directory });
      yield* before.record([checked(at(0), limits(at(0), 40))]);

      // Check S1 (12:01, 45%), then a check S2 at 12:02 that kept S1's limits. After a restart the
      // read returns S2 and the drain replays S1.
      const after = yield* make({ directory });
      yield* after.record([checked(at(2 * MINUTE), limits(at(MINUTE), 45))]);
      yield* after.record([checked(at(MINUTE), limits(at(MINUTE), 45))]);
      // A streamed update: only the usage stamp moved, not full.
      yield* after.record([checked(at(2 * MINUTE), limits(at(3 * MINUTE), 46))]);

      const served = yield* after.readings(INSTANCE);
      assert.deepStrictEqual(
        served.map((entry) => [entry.checkedAt, entry.full === true]),
        [
          [at(0), false],
          [at(MINUTE), false],
          [at(3 * MINUTE), false],
        ],
      );
    }),
  );

  it.effect("a check whose usage stamp is older than one seen is never a full read", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + HOUR);
      const directory = yield* historyDirectory;
      const checked = (providerAt: string, usage: ServerProviderUsageLimits): ServerProvider => ({
        ...provider(usage),
        checkedAt: providerAt,
      });
      const before = yield* make({ directory });
      yield* before.record([checked(at(0), limits(at(0), 40))]);

      // After a restart the read returns a streamed update (12:02, nothing new over the 40% on
      // disk). Then a check started at 12:01 returns the probe it took then: a newer provider
      // stamp, an older usage stamp. Its limits are older than ones already seen: not full.
      const after = yield* make({ directory });
      yield* after.record([checked(at(0), limits(at(2 * MINUTE), 40))]);
      yield* after.record([checked(at(MINUTE), limits(at(MINUTE), 50))]);

      const served = yield* after.readings(INSTANCE);
      assert.deepStrictEqual(
        served.map((entry) => [entry.checkedAt, entry.full === true]),
        [
          [at(0), false],
          [at(MINUTE), false],
        ],
      );
    }),
  );

  it.effect("an update whose provider stamp is older than one seen is never a full read", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + HOUR);
      const directory = yield* historyDirectory;
      const checked = (providerAt: string, usage: ServerProviderUsageLimits): ServerProvider => ({
        ...provider(usage),
        checkedAt: providerAt,
      });
      const before = yield* make({ directory });
      yield* before.record([checked(at(0), limits(at(0), 40))]);

      // A check starts at 12:01 and probes at 12:02; a streamed update at 12:03 still carries the
      // 12:00 check's provider stamp. After a restart the read returns the check (nothing new over
      // disk) and the drain replays the streamed update: a newer usage stamp, an older provider
      // stamp. It is history, but not a full read.
      const after = yield* make({ directory });
      yield* after.record([checked(at(MINUTE), limits(at(2 * MINUTE), 40))]);
      yield* after.record([checked(at(0), limits(at(3 * MINUTE), 45))]);

      const served = yield* after.readings(INSTANCE);
      assert.deepStrictEqual(
        served.map((entry) => [entry.checkedAt, entry.full === true]),
        [
          [at(0), false],
          [at(3 * MINUTE), false],
        ],
      );
    }),
  );

  it.effect("a last-seen stamp up to 5 minutes ahead of the clock still orders updates", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const history = yield* make({ directory });
      const checked = (
        instanceId: ProviderInstanceId,
        providerAt: string,
        usage: ServerProviderUsageLimits,
      ): ServerProvider => ({ ...provider(usage, instanceId), checkedAt: providerAt });
      const inside = 5 * MINUTE - 1000;
      const outside = 5 * MINUTE + 1000;

      // Just inside the tolerance: a check stamped 4:59 ahead of the clock is still the newest.
      // An older update after it is a replay, so the streamed update after that is not full.
      yield* history.record([checked(INSTANCE, at(inside), limits(at(inside), 40))]);
      yield* history.record([checked(INSTANCE, at(0), limits(at(0), 45))]);
      yield* history.record([checked(INSTANCE, at(inside), limits(at(6 * MINUTE), 46))]);
      // Just outside: a check stamped 5:01 ahead says nothing about order (the clock stepped
      // back), so the check after it is a full read.
      yield* history.record([checked(SECOND, at(outside), limits(at(outside), 40))]);
      yield* history.record([checked(SECOND, at(0), limits(at(0), 45))]);

      yield* TestClock.setTime(NOW_MS + HOUR);
      const servedOf = (instanceId: ProviderInstanceId) =>
        history
          .readings(instanceId)
          .pipe(
            Effect.map((served) => served.map((entry) => [entry.checkedAt, entry.full === true])),
          );
      assert.deepStrictEqual(yield* servedOf(INSTANCE), [
        [at(inside), false],
        [at(6 * MINUTE), false],
      ]);
      assert.deepStrictEqual(yield* servedOf(SECOND), [
        [at(outside), false],
        [at(0), true],
      ]);
    }),
  );

  it.effect("a restart continues the history without repeating its last reading", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const before = yield* make({ directory });
      yield* before.record([provider(limits(at(0), 40))]);

      // No compaction first: the history must still find its last reading on disk.
      const after = yield* make({ directory });
      yield* after.record([provider(limits(at(0), 40))]);
      yield* after.record([provider(limits(at(MINUTE), 40))]);
      yield* after.record([provider(limits(at(2 * MINUTE), 43))]);

      assert.deepStrictEqual(percents(yield* after.readings(INSTANCE)), [40, 43]);
    }),
  );

  it.effect("keeps a reading from a clock that was ahead and starts a segment after it", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + 2 * MINUTE);
      const directory = yield* historyDirectory;
      // Appended in this order: the clock jumped two days ahead for one reading, then was corrected.
      const file = yield* seedHistory(
        directory,
        INSTANCE,
        jsonLines([reading(at(0), 40), reading(at(2 * DAY), 90), reading(at(MINUTE), 45)]),
      );
      const history = yield* make({ directory });
      yield* history.compact;
      yield* history.compact;
      // Not served while ahead of the clock, but never deleted.
      const now = yield* history.readings(INSTANCE);
      assert.deepStrictEqual(percents(now), [40, 45]);
      assert.deepStrictEqual(segments(now), [0, 1]);
      assert.strictEqual((yield* fileLines(file)).length, 3);

      // Once the clock passes its stamp it is served, in append order, before the break.
      yield* TestClock.setTime(NOW_MS + 3 * DAY);
      const later = yield* make({ directory });
      yield* later.compact;
      const all = yield* later.readings(INSTANCE);
      assert.deepStrictEqual(percents(all), [40, 90, 45]);
      assert.deepStrictEqual(segments(all), [0, 0, 1]);
      assert.strictEqual((yield* fileLines(file)).length, 3);
    }),
  );

  it.effect("one reading from a clock years behind, then a restart, keeps the whole history", () =>
    Effect.gen(function* () {
      const directory = yield* historyDirectory;
      // Ten days of hourly readings from a correct clock.
      const days = Array.from({ length: 10 * 24 }, (_, hour) =>
        reading(at(-10 * DAY + hour * HOUR), hour % 100),
      );
      const file = yield* seedHistory(directory, INSTANCE, jsonLines(days));
      // The device starts with its clock years behind and records one reading.
      const behindMs = Date.parse("2001-01-01T00:00:00.000Z");
      yield* TestClock.setTime(behindMs);
      const behind = yield* make({ directory });
      yield* behind.compact;
      yield* behind.record([
        provider(limits(DateTime.formatIso(DateTime.makeUnsafe(behindMs)), 55)),
      ]);
      assert.deepStrictEqual(percents(yield* behind.readings(INSTANCE)), [55]);
      assert.strictEqual((yield* fileLines(file)).length, days.length + 1);

      // Restart with the clock right: compaction keeps every real reading; the 2001 one is old.
      yield* TestClock.setTime(NOW_MS);
      const restarted = yield* make({ directory });
      yield* restarted.compact;
      const served = yield* restarted.readings(INSTANCE);
      assert.deepStrictEqual(percents(served), percents(days));
      assert.strictEqual((yield* fileLines(file)).length, days.length);
      assert.deepStrictEqual(new Set(segments(served)), new Set([0]));
    }),
  );

  it.effect("compaction of a file with backwards stamps thins each segment on its own", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const start = -3 * DAY;
      // One reading a minute for an hour, three days ago; then the clock was set back an hour
      // and the same hour was read again. Both hours are older than `thinAfterMs`.
      const hour = (percent: number) =>
        Array.from({ length: 60 }, (_, minute) => reading(at(start + minute * MINUTE), percent));
      const file = yield* seedHistory(
        directory,
        INSTANCE,
        jsonLines([...hour(40), ...hour(50), reading(at(-MINUTE), 60)]),
      );
      const history = yield* make({ directory, thinAfterMs: DAY, thinIntervalMs: 15 * MINUTE });
      yield* history.compact;

      const kept = yield* history.readings(INSTANCE);
      const minutes = kept.map(
        (entry) => (Date.parse(entry.checkedAt) - (NOW_MS + start)) / MINUTE,
      );
      // Minutes 0, 15, 30 and 45 of each pass, plus minute 59 just before the break; the recent
      // reading stays.
      assert.deepStrictEqual(minutes.slice(0, 9), [0, 15, 30, 45, 59, 0, 15, 30, 45]);
      assert.deepStrictEqual(percents(kept), [40, 40, 40, 40, 40, 50, 50, 50, 50, 60]);
      assert.deepStrictEqual(segments(kept), [0, 0, 0, 0, 0, 1, 1, 1, 1, 1]);
      assert.strictEqual((yield* fileLines(file)).length, 10);
    }),
  );

  it.effect(
    "thinning keeps a clock step back of any size, also one shorter than the interval",
    () =>
      Effect.gen(function* () {
        yield* TestClock.setTime(NOW_MS);
        const start = -3 * DAY;
        for (const stepMinutes of [1, 5, 14, 15, 60]) {
          const directory = yield* historyDirectory;
          // One reading a minute for an hour, three days ago; then the clock steps back
          // `stepMinutes` behind the last reading and another hour is read. Both hours are older
          // than `thinAfterMs`; the recent reading sets the age base.
          const pass = (fromMinute: number, percent: number) =>
            Array.from({ length: 60 }, (_, minute) =>
              reading(at(start + (fromMinute + minute) * MINUTE), percent),
            );
          const file = yield* seedHistory(
            directory,
            INSTANCE,
            jsonLines([...pass(0, 40), ...pass(59 - stepMinutes, 50), reading(at(-MINUTE), 60)]),
          );
          const history = yield* make({ directory, thinAfterMs: DAY, thinIntervalMs: 15 * MINUTE });
          assert.deepStrictEqual(
            new Set(segments(yield* history.readings(INSTANCE))),
            new Set([0, 1]),
          );
          yield* history.compact;

          const kept = yield* history.readings(INSTANCE);
          const minutes = kept.map(
            (entry) => (Date.parse(entry.checkedAt) - (NOW_MS + start)) / MINUTE,
          );
          // The last reading before the step and the first after it both stay, so the break does.
          // Thinned: at most 5 of each hour, plus the recent reading.
          assert.isAtMost(kept.length, 11, `step of ${stepMinutes} min`);
          const breakAt = segments(kept).indexOf(1);
          assert.isAbove(breakAt, 0, `step of ${stepMinutes} min`);
          assert.deepStrictEqual(
            minutes.slice(breakAt - 1, breakAt + 1),
            [59, 59 - stepMinutes],
            `step of ${stepMinutes} min`,
          );
          assert.deepStrictEqual(
            percents(kept).slice(breakAt - 1, breakAt + 1),
            [40, 50],
            `step of ${stepMinutes} min`,
          );
          // Run again: a second compaction keeps the same lines.
          const once = yield* fileLines(file);
          yield* history.compact;
          assert.deepStrictEqual(yield* fileLines(file), once, `step of ${stepMinutes} min`);
        }
      }),
  );

  it.effect("thinning keeps the first reading after a break that follows a recent stamp", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const start = -3 * DAY;
      const minute = (n: number, percent: number) => reading(at(start + n * MINUTE), percent);
      // Three days ago: minutes 0-40, then one reading from a clock three days ahead (so it looks
      // recent and is not thinned), then the clock is put right and minutes 41-44 are read.
      const old = Array.from({ length: 41 }, (_, n) => minute(n, 40));
      const after = Array.from({ length: 4 }, (_, n) => minute(41 + n, 50));
      yield* seedHistory(
        directory,
        INSTANCE,
        jsonLines([...old, reading(at(-MINUTE), 45), ...after]),
      );
      const history = yield* make({ directory, thinAfterMs: DAY, thinIntervalMs: 15 * MINUTE });
      yield* history.compact;

      // Minutes 0, 15 and 30, the ahead reading, then minute 41: within the interval of minute
      // 30, but it starts a segment, so it stays.
      const kept = yield* history.readings(INSTANCE);
      assert.deepStrictEqual(percents(kept), [40, 40, 40, 45, 50]);
      assert.deepStrictEqual(segments(kept), [0, 0, 0, 0, 1]);
    }),
  );

  it.effect("thinning keeps a break whose reading before the step fell to retention", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const start = -31 * DAY;
      const minutes = (from: number, percent: number) =>
        Array.from({ length: 30 }, (_, n) => reading(at(start + (from + n) * MINUTE), percent));
      // A reading a minute for 30 minutes at day -31; then the clock steps back to day -36 (older
      // than retention, so that reading goes), then readings resume 20 minutes before the first
      // pass. The new pass starts before the last reading kept, so thinning starts again there.
      const file = yield* seedHistory(
        directory,
        INSTANCE,
        jsonLines([
          ...minutes(0, 40),
          reading(at(-36 * DAY), 45),
          ...minutes(-20, 50),
          reading(at(-MINUTE), 60),
        ]),
      );
      const history = yield* make({
        directory,
        retentionMs: 35 * DAY,
        thinAfterMs: DAY,
        thinIntervalMs: 15 * MINUTE,
      });
      yield* history.compact;

      // Minutes 0 and 15 and the last reading (29) before the step, then minutes -20 and -5 of
      // the new pass, and the recent reading. The break between 29 and -20 stays.
      const kept = yield* history.readings(INSTANCE);
      assert.deepStrictEqual(
        kept.map((entry) => (Date.parse(entry.checkedAt) - (NOW_MS + start)) / MINUTE).slice(0, 5),
        [0, 15, 29, -20, -5],
      );
      assert.deepStrictEqual(percents(kept), [40, 40, 40, 50, 50, 60]);
      assert.deepStrictEqual(segments(kept), [0, 0, 0, 1, 1, 1]);
      // Run again: a second compaction keeps the same lines.
      const once = yield* fileLines(file);
      yield* history.compact;
      assert.deepStrictEqual(yield* fileLines(file), once);
    }),
  );

  it.effect(
    "keeps readings ahead of a clock that is behind and serves them once it is put right",
    () =>
      Effect.gen(function* () {
        yield* TestClock.setTime(NOW_MS);
        const directory = yield* historyDirectory;
        // Real readings; the clock is now a day behind them and nothing was appended since.
        const file = yield* seedHistory(
          directory,
          INSTANCE,
          jsonLines([reading(at(DAY), 40), reading(at(DAY + MINUTE), 41)]),
        );
        const history = yield* make({ directory });
        yield* history.compact;
        yield* history.compact;
        assert.deepStrictEqual(yield* history.readings(INSTANCE), []);
        assert.strictEqual((yield* fileLines(file)).length, 2);

        // The clock is put right: the readings are served again.
        yield* TestClock.setTime(NOW_MS + DAY + 2 * MINUTE);
        const restarted = yield* make({ directory });
        assert.deepStrictEqual(percents(yield* restarted.readings(INSTANCE)), [40, 41]);
      }),
  );

  it.effect("drops a line torn by a crash and keeps appending after it", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const file = yield* seedHistory(
        directory,
        INSTANCE,
        `${JSON.stringify(reading(at(0), 40))}\n{"checkedAt":"2026-11-13T12:0`,
      );

      const history = yield* make({ directory });
      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40]);
      yield* history.compact;
      yield* history.record([provider(limits(at(MINUTE), 45))]);

      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40, 45]);
      assert.strictEqual((yield* fileLines(file)).length, 2);
    }),
  );

  it.effect("a torn last line does not swallow the next reading, without a compaction", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      yield* seedHistory(
        directory,
        INSTANCE,
        `${JSON.stringify(reading(at(0), 40))}\n{"checkedAt":"2026-11-13T12:0`,
      );

      const history = yield* make({ directory });
      yield* history.record([provider(limits(at(MINUTE), 45))]);
      // A fresh process reads the file, so this checks what is on disk.
      const restarted = yield* make({ directory });
      assert.deepStrictEqual(percents(yield* restarted.readings(INSTANCE)), [40, 45]);
    }),
  );

  it.effect("retention drops old readings and removes a history with none left", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const directory = yield* historyDirectory;
      const old = at(-DEFAULT_RETENTION_MS - HOUR);
      yield* seedHistory(
        directory,
        INSTANCE,
        jsonLines([reading(old, 10), reading(at(-MINUTE), 60)]),
      );
      yield* seedHistory(directory, SECOND, jsonLines([reading(old, 99)]));
      yield* fs.writeFileString(path.join(directory, "notes.txt"), "not a history\n");
      yield* fs.writeFileString(path.join(directory, "Not An Id.jsonl"), "{}\n");

      const history = yield* make({ directory });
      yield* history.compact;

      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [60]);
      assert.deepStrictEqual(yield* history.readings(SECOND), []);
      assert.deepStrictEqual((yield* fs.readDirectory(directory)).toSorted(), [
        "Not An Id.jsonl",
        historyFileName(INSTANCE),
        "notes.txt",
      ]);
    }),
  );

  it.effect("a clock far ahead at start does not age the history out", () =>
    Effect.gen(function* () {
      const directory = yield* historyDirectory;
      const file = yield* seedHistory(
        directory,
        INSTANCE,
        jsonLines([reading(at(-HOUR), 40), reading(at(0), 41)]),
      );
      yield* TestClock.setTime(NOW_MS + 100 * DAY);
      const history = yield* make({ directory });
      yield* history.compact;
      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40, 41]);
      assert.strictEqual((yield* fileLines(file)).length, 2);
    }),
  );

  it.effect(
    "one reading ahead of the clock does not age out a history the server was off for",
    () =>
      Effect.gen(function* () {
        yield* TestClock.setTime(NOW_MS);
        const directory = yield* historyDirectory;
        // The server was off: the newest real reading is 41 days old, older than retention. One
        // reading is stamped a year ahead (a clock that was wrong when it was taken).
        const old = Array.from({ length: 10 }, (_, day) => reading(at(-(50 - day) * DAY), day));
        const file = yield* seedHistory(
          directory,
          INSTANCE,
          jsonLines([...old, reading(at(365 * DAY), 99)]),
        );
        // Start compaction: ages count from the newest reading the clock has reached, not from the
        // one ahead of it.
        const history = yield* make({ directory });
        yield* history.compact;
        assert.strictEqual((yield* fileLines(file)).length, old.length + 1);
        assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), percents(old));
      }),
  );

  it.effect("a clock that was ahead for one append does not age the history out later", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + 10 * MINUTE);
      const directory = yield* historyDirectory;
      const history = yield* make({ directory, appendsBetweenCompactions: 5 });
      for (let step = 0; step < 3; step++) {
        yield* history.record([provider(limits(at(step * MINUTE), 40 + step))]);
      }
      // The clock jumps a year ahead for one append, then is put right.
      yield* TestClock.setTime(NOW_MS + 365 * DAY);
      yield* history.record([provider(limits(at(365 * DAY), 90))]);
      yield* TestClock.setTime(NOW_MS + 10 * MINUTE);
      // The fifth append runs the in-run compaction: ages count from now, not from the year-ahead
      // reading, so nothing ages out.
      yield* history.record([provider(limits(at(3 * MINUTE), 45))]);

      const path = yield* Path.Path;
      assert.strictEqual(
        (yield* fileLines(path.join(directory, historyFileName(INSTANCE)))).length,
        5,
      );
      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40, 41, 42, 45]);
    }),
  );

  it.effect("a reading stamped ahead of the clock does not block recording", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      // Written while the clock was two days ahead, then the clock was corrected.
      const file = yield* seedHistory(
        directory,
        INSTANCE,
        jsonLines([reading(at(-10 * MINUTE), 40), reading(at(2 * DAY), 90)]),
      );
      const history = yield* make({ directory });
      yield* history.compact;
      // Not served while ahead of the clock, but kept: the clock may be the one that is wrong.
      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40]);
      assert.strictEqual((yield* fileLines(file)).length, 2);
      yield* history.record([provider(limits(at(MINUTE), 45))]);
      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40, 45]);
      assert.deepStrictEqual(segments(yield* history.readings(INSTANCE)), [0, 1]);
      // Nothing is deleted for the clock disagreement.
      yield* history.compact;
      assert.strictEqual((yield* fileLines(file)).length, 3);

      // The clock steps back while running: every reading is now ahead of it.
      yield* TestClock.setTime(NOW_MS - DAY);
      yield* history.record([provider(limits(at(-DAY + MINUTE), 30))]);
      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [30]);
      assert.deepStrictEqual(segments(yield* history.readings(INSTANCE)), [2]);
      assert.strictEqual((yield* fileLines(file)).length, 4);
    }),
  );

  it.effect("an unreadable history survives start-up compaction and is not reported empty", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const contents = jsonLines([reading(at(-MINUTE), 40)]);
      const file = yield* seedHistory(directory, INSTANCE, contents);
      const fs = yield* failingReadsOf(file);

      const history = yield* make({ directory }).pipe(
        Effect.provideService(FileSystem.FileSystem, fs),
      );
      yield* history.compact;
      yield* history.record([provider(limits(at(0), 45))]);

      const real = yield* FileSystem.FileSystem;
      assert.strictEqual(yield* real.readFileString(file), contents);
      const read = yield* Effect.flip(history.readings(INSTANCE));
      assert.strictEqual(read._tag, "UsageHistoryUnreadable");
    }),
  );

  it.effect("logs a failing history once per instance until it works again", () => {
    const logs = logCollector();
    return Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const file = yield* seedHistory(directory, INSTANCE, jsonLines([reading(at(-MINUTE), 40)]));
      let denied = true;
      let appendsFail = false;
      const readsDenied = yield* failingReadsOf(file, () => denied);
      const fs: FileSystem.FileSystem = {
        ...readsDenied,
        writeFileString: (filePath, data, writeOptions) =>
          appendsFail && writeOptions?.flag === "a"
            ? Effect.fail(diskFull(filePath))
            : readsDenied.writeFileString(filePath, data, writeOptions),
      };
      const history = yield* make({ directory }).pipe(
        Effect.provideService(FileSystem.FileSystem, fs),
      );
      yield* history.compact;
      for (let step = 0; step < 3; step++) {
        yield* history.record([provider(limits(at(step * MINUTE), 45 + step))]);
      }
      assert.strictEqual(logs.warnings.length, 1);

      // The file can be read again: that is a real read, even with nothing new to write.
      denied = false;
      yield* history.record([provider(limits(at(-MINUTE), 40))]);
      assert.strictEqual(logs.infos.length, 1);
      yield* history.record([provider(limits(at(3 * MINUTE), 50))]);
      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40, 50]);
      assert.strictEqual(logs.infos.length, 1);

      // Appends fail as on a full disk: one warning for the run of failures, not one per update.
      appendsFail = true;
      for (let step = 4; step < 7; step++) {
        yield* history.record([provider(limits(at(step * MINUTE), 50 + step))]);
      }
      assert.strictEqual(logs.warnings.length, 2);
    }).pipe(Effect.provide(logs.layer));
  });

  it.effect("logs that recording works again only after a real write", () => {
    const logs = logCollector();
    return Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + 10 * MINUTE);
      const directory = yield* historyDirectory;
      let appendsFail = false;
      const real = yield* FileSystem.FileSystem;
      const fs: FileSystem.FileSystem = {
        ...real,
        writeFileString: (filePath, data, writeOptions) =>
          appendsFail && writeOptions?.flag === "a"
            ? Effect.fail(diskFull(filePath))
            : real.writeFileString(filePath, data, writeOptions),
      };
      const history = yield* make({ directory }).pipe(
        Effect.provideService(FileSystem.FileSystem, fs),
      );
      yield* history.record([provider(limits(at(0), 40))]);
      // The disk fills. The meter moves away and back: back at 40 there is nothing to write.
      appendsFail = true;
      for (let step = 1; step <= 6; step++) {
        yield* history.record([provider(limits(at(step * MINUTE), step % 2 === 1 ? 45 : 40))]);
      }
      assert.strictEqual(logs.warnings.length, 1);
      assert.strictEqual(logs.infos.length, 0);

      appendsFail = false;
      yield* history.record([provider(limits(at(7 * MINUTE), 45))]);
      assert.deepStrictEqual(logs.infos, ["usage readings: recording works again"]);
      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40, 45]);
    }).pipe(Effect.provide(logs.layer));
  });

  it.effect("keeps lines that no longer decode, and skips them one by one", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      // A window kind this build does not know, as a newer T3 version could write.
      const newer = JSON.stringify({
        checkedAt: at(-MINUTE),
        windows: [{ ...weekly(45), kind: "fortnightly" }],
      });
      const file = yield* seedHistory(
        directory,
        INSTANCE,
        `${JSON.stringify(reading(at(-2 * MINUTE), 40))}\n${newer}\n${JSON.stringify(reading(at(0), 50))}\n`,
      );
      const onlyNewer = yield* seedHistory(directory, SECOND, `${newer}\n`);

      const history = yield* make({ directory });
      yield* history.compact;

      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40, 50]);
      assert.include(yield* fileLines(file), newer);
      assert.deepStrictEqual(yield* fileLines(onlyNewer), [newer]);
    }),
  );

  it.effect("compacts every few appends and holds the per-instance cap", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + 10 * MINUTE);
      const directory = yield* historyDirectory;
      const history = yield* make({
        directory,
        appendsBetweenCompactions: 3,
        maxReadingsPerInstance: 4,
      });
      for (let step = 0; step < 10; step++) {
        yield* history.record([provider(limits(at(step * MINUTE), step))]);
      }
      const path = yield* Path.Path;
      // Compactions after appends 3, 6 and 9 each cut to 4; append 10 adds one.
      assert.strictEqual(
        (yield* fileLines(path.join(directory, historyFileName(INSTANCE)))).length,
        5,
      );
      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [5, 6, 7, 8, 9]);
    }),
  );

  it.effect("thins old readings to one per interval but keeps every reset", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const start = -3 * DAY;
      // One reading a minute for an hour, three days ago, with a reset at minute 37.
      const old = Array.from({ length: 60 }, (_, minute): UsageReading => ({
        checkedAt: at(start + minute * MINUTE),
        windows: [minute < 37 ? weekly(minute) : weekly(minute - 37, { resetsAt: at(4 * DAY) })],
      }));
      const recent = [reading(at(-2 * MINUTE), 70), reading(at(-MINUTE), 71)];
      yield* seedHistory(directory, INSTANCE, jsonLines([...old, ...recent]));

      const history = yield* make({ directory, thinAfterMs: DAY, thinIntervalMs: 15 * MINUTE });
      yield* history.compact;

      const kept = (yield* history.readings(INSTANCE)).map(
        (entry) => (Date.parse(entry.checkedAt) - (NOW_MS + start)) / MINUTE,
      );
      // Minutes 0, 15, 30, the reset (37) and 52; the last two minutes are recent and all kept.
      assert.deepStrictEqual(kept.slice(0, 5), [0, 15, 30, 37, 52]);
      assert.strictEqual(kept.length, 7);
    }),
  );

  it.effect("records the account, hashed, for each kind of provider identity", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const history = yield* make({ directory });
      const codex = ProviderInstanceId.make("codex_work");
      const antigravity = ProviderInstanceId.make("antigravity_main");
      const anonymous = ProviderInstanceId.make("claude_anonymous");
      const claudeAt = (offset: number, email: string) =>
        provider(limits(at(offset), 40), INSTANCE, { auth: { email } });
      const codexAt = (offset: number, workspaceId: string) =>
        provider(limits(at(offset), 40), codex, {
          driver: CODEX,
          auth: { email: "person@example.com", workspaceId },
        });
      const antigravityAt = (offset: number, credentialFingerprint: string) =>
        provider(limits(at(offset), 40, { credentialFingerprint }), antigravity, {
          driver: ANTIGRAVITY,
        });

      yield* history.record([
        claudeAt(0, "person@example.com"),
        codexAt(0, "workspace-a"),
        antigravityAt(0, "fingerprint-a"),
        provider(limits(at(0), 40), anonymous),
      ]);
      // Same meters, another account: a new reading in a new series.
      yield* history.record([
        claudeAt(MINUTE, "other@example.com"),
        codexAt(MINUTE, "workspace-b"),
        antigravityAt(MINUTE, "fingerprint-b"),
        provider(limits(at(MINUTE), 40), anonymous),
      ]);

      const accounts = (readings: ReadonlyArray<UsageReading>) =>
        readings.map((entry) => entry.account);
      const claude = accounts(yield* history.readings(INSTANCE));
      const codexAccounts = accounts(yield* history.readings(codex));
      const antigravityAccounts = accounts(yield* history.readings(antigravity));
      for (const series of [claude, codexAccounts, antigravityAccounts]) {
        assert.strictEqual(series.length, 2);
        assert.isString(series[0]);
        assert.isString(series[1]);
        assert.notStrictEqual(series[0], series[1]);
      }
      assert.deepStrictEqual(accounts(yield* history.readings(anonymous)), [undefined]);
      assert.strictEqual(claude[1], accountOf(claudeAt(0, "Other@Example.com ")));

      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      for (const name of yield* fs.readDirectory(directory)) {
        const contents = yield* fs.readFileString(path.join(directory, name));
        assert.notInclude(contents, "example.com");
        assert.notInclude(contents, "workspace-");
      }
    }),
  );

  it.effect("groups two instances on one account into one series", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const history = yield* make({ directory });
      const on = (instanceId: ProviderInstanceId, offset: number, percent: number, email: string) =>
        provider(limits(at(offset), percent), instanceId, { auth: { email } });

      yield* history.record([on(INSTANCE, 0, 40, "shared@example.com")]);
      yield* history.record([on(SECOND, MINUTE, 41, "shared@example.com")]);
      yield* history.record([on(INSTANCE, 2 * MINUTE, 42, "elsewhere@example.com")]);

      const shared = accountOf(on(INSTANCE, 0, 40, "shared@example.com"));
      assert.isDefined(shared);
      const series = yield* history.readingsOfAccount(shared!);
      assert.deepStrictEqual(
        series.map((entry) => [entry.instanceId, entry.reading.windows[0]?.usedPercent]),
        [
          [INSTANCE, 40],
          [SECOND, 41],
        ],
      );
    }),
  );

  it.effect("serves loaded readings from memory, without reading the file again", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      yield* seedHistory(directory, INSTANCE, jsonLines([reading(at(-MINUTE), 40)]));
      const fs = yield* FileSystem.FileSystem;
      let fileReads = 0;
      const counting: FileSystem.FileSystem = {
        ...fs,
        readFileString: (filePath, encoding) => {
          fileReads++;
          return fs.readFileString(filePath, encoding);
        },
      };
      const history = yield* make({ directory }).pipe(
        Effect.provideService(FileSystem.FileSystem, counting),
      );
      yield* history.compact;
      yield* history.record([provider(limits(at(0), 45))]);
      const readsAfterStart = fileReads;
      for (let call = 0; call < 3; call++) {
        assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40, 45]);
      }
      assert.strictEqual(fileReads, readsAfterStart);
    }),
  );

  it.effect("a reading torn by a failed append in a running server does not swallow the next", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const real = yield* FileSystem.FileSystem;
      let tearNextAppend = false;
      const fs: FileSystem.FileSystem = {
        ...real,
        writeFileString: (filePath, data, writeOptions) => {
          if (!tearNextAppend || writeOptions?.flag !== "a") {
            return real.writeFileString(filePath, data, writeOptions);
          }
          tearNextAppend = false;
          // Half the line lands, then the disk is full.
          return real
            .writeFileString(filePath, data.slice(0, data.length / 2), writeOptions)
            .pipe(Effect.andThen(Effect.fail(diskFull(filePath))));
        },
      };
      const history = yield* make({ directory }).pipe(
        Effect.provideService(FileSystem.FileSystem, fs),
      );
      yield* history.record([provider(limits(at(0), 40))]);
      tearNextAppend = true;
      yield* history.record([provider(limits(at(MINUTE), 45))]);
      yield* history.record([provider(limits(at(2 * MINUTE), 50))]);

      const restarted = yield* make({ directory });
      assert.deepStrictEqual(percents(yield* restarted.readings(INSTANCE)), [40, 50]);
    }),
  );

  it.effect("removes a temp folder left by a crash during compaction and keeps the history", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const directory = yield* historyDirectory;
      yield* seedHistory(directory, INSTANCE, jsonLines([reading(at(-MINUTE), 40)]));
      // What writeFileStringAtomically leaves when killed before its rename, in older versions and now.
      for (const name of [`${INSTANCE}.jsonl.Ab12Cd`, "t3-write-Ab12Cd"]) {
        yield* fs.makeDirectory(path.join(directory, name));
        yield* fs.writeFileString(path.join(directory, name, "contents.tmp"), '{"checkedAt":');
      }
      // Not a leftover: a file of that shape is left alone.
      yield* fs.writeFileString(path.join(directory, `${SECOND}.jsonl.note`), "keep\n");

      const history = yield* make({ directory });
      yield* history.compact;

      assert.deepStrictEqual((yield* fs.readDirectory(directory)).toSorted(), [
        `${SECOND}.jsonl.note`,
        historyFileName(INSTANCE),
      ]);
      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40]);
    }),
  );

  it.effect("reads each history file once, and a read does not wait behind a write", () =>
    TestClock.withLive(
      Effect.gen(function* () {
        const directory = yield* historyDirectory;
        const real = yield* FileSystem.FileSystem;
        let fileReads = 0;
        const writeStarted = yield* Deferred.make<void>();
        const releaseWrite = yield* Deferred.make<void>();
        let holdNextAppend = false;
        const fs: FileSystem.FileSystem = {
          ...real,
          readFileString: (filePath, encoding) => {
            fileReads++;
            return real.readFileString(filePath, encoding);
          },
          writeFileString: (filePath, data, writeOptions) => {
            if (!holdNextAppend || writeOptions?.flag !== "a") {
              return real.writeFileString(filePath, data, writeOptions);
            }
            holdNextAppend = false;
            return Deferred.succeed(writeStarted, undefined).pipe(
              Effect.andThen(Deferred.await(releaseWrite)),
              Effect.andThen(real.writeFileString(filePath, data, writeOptions)),
            );
          },
        };
        const history = yield* make({ directory }).pipe(
          Effect.provideService(FileSystem.FileSystem, fs),
        );
        const nowMs = yield* Clock.currentTimeMillis;
        const stamp = (offsetMs: number) =>
          DateTime.formatIso(DateTime.makeUnsafe(nowMs + offsetMs));
        for (let step = 0; step < 5; step++) {
          yield* history.record([provider(limits(stamp(step * MINUTE - HOUR), 40 + step))]);
        }
        // One read when the instance was first seen, none for each later snapshot.
        assert.strictEqual(fileReads, 1);

        holdNextAppend = true;
        const writing = yield* Effect.forkChild(
          history.record([provider(limits(stamp(-MINUTE), 50))]),
        );
        yield* Deferred.await(writeStarted).pipe(Effect.timeout("5 seconds"));
        // The write holds the lock; a read of a loaded history is served at once.
        const during = yield* history.readings(INSTANCE).pipe(Effect.timeout("2 seconds"));
        assert.deepStrictEqual(percents(during), [40, 41, 42, 43, 44]);
        yield* Deferred.succeed(releaseWrite, undefined);
        yield* Fiber.join(writing);
        assert.deepStrictEqual(
          percents(yield* history.readings(INSTANCE)),
          [40, 41, 42, 43, 44, 50],
        );
        assert.strictEqual(fileReads, 1);
      }),
    ),
  );

  it.effect("a probe that reports less of the account keeps the known account", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const history = yield* make({ directory });
      const codex = ProviderInstanceId.make("codex_work");
      const second = ProviderInstanceId.make("codex_second");
      const email = "person@example.com";
      const full = { email, workspaceId: "workspace-a" };
      const codexAt = (
        offset: number,
        percent: number,
        auth: Partial<ServerProviderAuth>,
        instanceId: ProviderInstanceId = codex,
        overrides?: Partial<ServerProviderUsageLimits>,
      ) => provider(limits(at(offset), percent, overrides), instanceId, { driver: CODEX, auth });

      yield* history.record([codexAt(0, 40, full)]);
      // The rate-limit read failed, so no workspace id came with the email.
      yield* history.record([
        codexAt(MINUTE, 40, { email }, codex, {
          windows: [],
          unavailable: { reason: "probeFailed" },
        }),
      ]);
      yield* history.record([codexAt(2 * MINUTE, 41, full)]);
      // The auth probe failed too: no identity at all.
      yield* history.record([codexAt(3 * MINUTE, 42, {})]);
      // Another instance on the same login that reports no workspace joins the same account.
      yield* history.record([
        codexAt(4 * MINUTE, 43, full),
        codexAt(4 * MINUTE, 10, { email }, second),
      ]);

      const known = accountOf(codexAt(0, 40, full));
      const accounts = (readings: ReadonlyArray<UsageReading>) =>
        readings.map((entry) => entry.account);
      assert.deepStrictEqual(accounts(yield* history.readings(codex)), Array(5).fill(known));
      assert.deepStrictEqual(accounts(yield* history.readings(second)), [known]);
      assert.strictEqual((yield* history.readingsOfAccount(known!)).length, 6);

      // Another login on the instance is still another account.
      yield* history.record([codexAt(5 * MINUTE, 43, { email: "other@example.com" })]);
      const swapped = (yield* history.readings(codex)).at(-1)?.account;
      assert.isString(swapped);
      assert.notStrictEqual(swapped, known);
    }),
  );

  it.effect("a borrowed workspace is never carried as the instance's own account", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS + 10 * MINUTE);
      const directory = yield* historyDirectory;
      const history = yield* make({ directory });
      const team = ProviderInstanceId.make("codex_team");
      const personal = ProviderInstanceId.make("codex_personal");
      const email = "person@example.com";
      const codexAt = (
        instanceId: ProviderInstanceId,
        offset: number,
        percent: number,
        auth: Partial<ServerProviderAuth>,
      ) => provider(limits(at(offset), percent), instanceId, { driver: CODEX, auth });
      const teamAuth = { email, workspaceId: "workspace-team" };

      // The personal instance reports no workspace while the team one is there: grouped with it.
      yield* history.record([codexAt(team, 0, 70, teamAuth), codexAt(personal, 0, 20, { email })]);
      // The team instance leaves; the personal one still reports no workspace, then nothing.
      yield* history.record([codexAt(personal, MINUTE, 21, { email })]);
      yield* history.record([codexAt(personal, 2 * MINUTE, 22, {})]);
      // Then its own workspace is known.
      const personalAuth = { email, workspaceId: "workspace-personal" };
      yield* history.record([codexAt(personal, 3 * MINUTE, 23, personalAuth)]);

      const teamAccount = accountOf(codexAt(team, 0, 70, teamAuth));
      const base = accountOf(codexAt(personal, 0, 20, { email }));
      const own = accountOf(codexAt(personal, 0, 20, personalAuth));
      const accounts = (readings: ReadonlyArray<UsageReading>) =>
        readings.map((entry) => [entry.account, entry.borrowed]);
      assert.deepStrictEqual(accounts(yield* history.readings(personal)), [
        [teamAccount, true],
        [base, undefined],
        [base, undefined],
        [own, undefined],
      ]);
      assert.deepStrictEqual(
        (yield* history.readingsOfAccount(teamAccount!)).map((entry) => entry.instanceId),
        [team, personal],
      );

      // After a restart the borrowed account is still not the last known one.
      const restarted = yield* make({ directory });
      yield* restarted.record([codexAt(team, 4 * MINUTE, 71, teamAuth)]);
      const fresh = ProviderInstanceId.make("codex_fresh");
      yield* restarted.record([
        codexAt(fresh, 5 * MINUTE, 5, { email }),
        codexAt(team, 5 * MINUTE, 71, teamAuth),
      ]);
      yield* restarted.record([codexAt(fresh, 6 * MINUTE, 6, {})]);
      assert.deepStrictEqual(accounts(yield* restarted.readings(fresh)), [
        [teamAccount, true],
        [undefined, undefined],
      ]);
    }),
  );

  it.effect("two workspaces of one login never merge", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const history = yield* make({ directory });
      const first = ProviderInstanceId.make("codex_first");
      const second = ProviderInstanceId.make("codex_second");
      const third = ProviderInstanceId.make("codex_third");
      const fourth = ProviderInstanceId.make("codex_fourth");
      const email = "person@example.com";
      const codexAt = (
        instanceId: ProviderInstanceId,
        offset: number,
        auth: Partial<ServerProviderAuth>,
      ) => provider(limits(at(offset), 30), instanceId, { driver: CODEX, auth });
      const one = { email, workspaceId: "workspace-one" };
      const two = { email, workspaceId: "workspace-two" };

      // Two workspaces of the login in one snapshot: one with no workspace borrows neither.
      yield* history.record([
        codexAt(first, 0, one),
        codexAt(second, 0, two),
        codexAt(third, 0, { email }),
        codexAt(fourth, 0, two),
      ]);
      // One workspace in the snapshot: an instance whose own workspace is another keeps its own.
      yield* history.record([codexAt(first, MINUTE, one), codexAt(fourth, MINUTE, { email })]);

      const accounts = (readings: ReadonlyArray<UsageReading>) =>
        readings.map((entry) => entry.account);
      const accountTwo = accountOf(codexAt(second, 0, two));
      assert.deepStrictEqual(accounts(yield* history.readings(third)), [
        accountOf(codexAt(third, 0, { email })),
      ]);
      assert.deepStrictEqual(accounts(yield* history.readings(fourth)), [accountTwo]);
      assert.deepStrictEqual(
        (yield* history.readingsOfAccount(accountOf(codexAt(first, 0, one))!)).map(
          (entry) => entry.instanceId,
        ),
        [first],
      );
    }),
  );

  it.effect("keeps case-only twins and device names apart on a volume that ignores case", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const volume = yield* windowsVolume;
      const ids = ["work", "WORK", "aux", "AUX"].map((id) => ProviderInstanceId.make(id));
      // Every start records, compacts and reads back; the last one only reads.
      for (let start = 0; start < 3; start++) {
        const history = yield* make({ directory, instanceIds: Effect.succeed(ids) }).pipe(
          Effect.provideService(FileSystem.FileSystem, volume),
        );
        yield* history.compact;
        if (start < 2) {
          yield* history.record(
            ids.map((id, index) => provider(limits(at(start * MINUTE), 10 * index + start), id)),
          );
          yield* history.compact;
        }
        const last = Math.min(start, 1);
        for (const [index, id] of ids.entries()) {
          assert.deepStrictEqual(
            percents(yield* history.readings(id)),
            [10 * index, 10 * index + 1].slice(0, last + 1),
          );
        }
      }
    }),
  );

  it.effect("takes over files of older versions once, also after a stop half-way", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const directory = yield* historyDirectory;
      const old = (id: string) => path.join(directory, `${id}.jsonl`);
      const volume = yield* windowsVolume;
      const start = (fileSystem: FileSystem.FileSystem) =>
        make({ directory, instanceIds: Effect.succeed([INSTANCE]) }).pipe(
          Effect.provideService(FileSystem.FileSystem, fileSystem),
        );
      yield* fs.makeDirectory(directory, { recursive: true });
      yield* fs.writeFileString(old(INSTANCE), jsonLines([reading(at(-3 * MINUTE), 40)]));

      // A reader that comes before compaction takes the file over too.
      const first = yield* start(volume);
      assert.deepStrictEqual(percents(yield* first.readings(INSTANCE)), [40]);
      yield* first.record([provider(limits(at(-2 * MINUTE), 41))]);

      // An older version ran again and wrote its own file; then joining it stops before the remove.
      yield* fs.writeFileString(old(INSTANCE), jsonLines([reading(at(-MINUTE), 42)]));
      const stopped = yield* start({
        ...volume,
        remove: (filePath, removeOptions) =>
          filePath === old(INSTANCE)
            ? Effect.fail(diskFull(filePath))
            : volume.remove(filePath, removeOptions),
      });
      const refused = yield* Effect.flip(stopped.readings(INSTANCE));
      assert.strictEqual(refused._tag, "UsageHistoryUnreadable");

      for (let again = 0; again < 2; again++) {
        const history = yield* start(volume);
        yield* history.compact;
        assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [40, 41, 42]);
      }
      assert.deepStrictEqual(yield* fs.readDirectory(directory), [historyFileName(INSTANCE)]);
    }),
  );

  it.effect("sets aside an old file two instances shared, and splits none that were apart", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const upper = ProviderInstanceId.make("WORK");
      const lower = ProviderInstanceId.make("work");
      const mixed = jsonLines([reading(at(-3 * MINUTE), 70), reading(at(-2 * MINUTE), 10)]);

      const shared = yield* historyDirectory;
      const volume = yield* windowsVolume;
      yield* fs.makeDirectory(shared, { recursive: true });
      // The second time an older version ran again, and the instance that named the file is gone.
      for (const [old, aside, ids] of [
        ["work.jsonl", "work.shared.jsonl", [upper, lower]],
        ["WORK.jsonl", "WORK.shared-2.jsonl", [lower]],
      ] as const) {
        yield* fs.writeFileString(path.join(shared, old), mixed);
        const history = yield* make({ directory: shared, instanceIds: Effect.succeed(ids) }).pipe(
          Effect.provideService(FileSystem.FileSystem, volume),
        );
        yield* history.compact;
        assert.deepStrictEqual(yield* history.readings(upper), []);
        assert.deepStrictEqual(yield* history.readings(lower), []);
        assert.strictEqual(yield* fs.readFileString(path.join(shared, aside)), mixed);
      }
      assert.strictEqual((yield* fs.readDirectory(shared)).length, 2);

      // On a volume that tells case apart each old file has one owner.
      const apart = yield* historyDirectory;
      yield* fs.makeDirectory(apart, { recursive: true });
      yield* fs.writeFileString(
        path.join(apart, "WORK.jsonl"),
        jsonLines([reading(at(-MINUTE), 70)]),
      );
      yield* fs.writeFileString(
        path.join(apart, "work.jsonl"),
        jsonLines([reading(at(-MINUTE), 10)]),
      );
      const history = yield* make({
        directory: apart,
        instanceIds: Effect.succeed([upper, lower]),
      });
      yield* history.compact;
      assert.deepStrictEqual(percents(yield* history.readings(upper)), [70]);
      assert.deepStrictEqual(percents(yield* history.readings(lower)), [10]);
    }),
  );

  it.effect("starts from a missing directory", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(NOW_MS);
      const directory = yield* historyDirectory;
      const history = yield* make({ directory });
      assert.deepStrictEqual(yield* history.readings(INSTANCE), []);
      yield* history.compact;
      yield* history.record([provider(limits(at(0), 5))]);
      assert.deepStrictEqual(percents(yield* history.readings(INSTANCE)), [5]);
    }),
  );

  it.effect(
    "the server layer records the start snapshot, an update published while it reads (once), and later changes, past a failed append",
    () =>
      TestClock.withLive(
        Effect.gen(function* () {
          const fs = yield* FileSystem.FileSystem;
          const path = yield* Path.Path;
          const baseDir = yield* fs.realPath(
            yield* fs.makeTempDirectoryScoped({ prefix: "usage-readings-layer-" }),
          );
          const changes = yield* PubSub.unbounded<ReadonlyArray<ServerProvider>>();
          // Milestones: every successful append, and the one append that fails as on a full disk.
          const appended = yield* Queue.unbounded<string>();
          const start = [provider(limits(at(0), 40))];
          const update = [provider(limits(at(MINUTE), 45))];
          const appendFailed = yield* Deferred.make<void>();
          let failNextAppend = false;
          const faultyFs: FileSystem.FileSystem = {
            ...fs,
            writeFileString: (filePath, data, writeOptions) => {
              if (writeOptions?.flag !== "a") {
                return fs.writeFileString(filePath, data, writeOptions);
              }
              if (!failNextAppend) {
                return fs
                  .writeFileString(filePath, data, writeOptions)
                  .pipe(Effect.tap(() => Queue.offer(appended, data)));
              }
              failNextAppend = false;
              return Deferred.succeed(appendFailed, undefined).pipe(
                Effect.andThen(
                  Effect.fail(
                    PlatformError.systemError({
                      _tag: "Unknown",
                      module: "FileSystem",
                      method: "writeFileString",
                      description: "disk full",
                      pathOrDescriptor: filePath,
                    }),
                  ),
                ),
              );
            },
          };
          const dependencies = Layer.mergeAll(
            Layer.mock(ProviderRegistry)({
              // Right after the start-up read, the registry publishes that same snapshot, then an
              // update twice: the update lands between the read and a subscription made after it.
              getProviders: Effect.succeed(start).pipe(
                Effect.tap(() => PubSub.publishAll(changes, [start, update, update])),
              ),
              streamChanges: Stream.fromPubSub(changes),
              subscribeChanges: PubSub.subscribe(changes).pipe(Effect.map(Stream.fromSubscription)),
            }),
            Layer.succeed(FileSystem.FileSystem, faultyFs),
          );
          const milestone = <A, E>(effect: Effect.Effect<A, E>) =>
            effect.pipe(Effect.timeout("5 seconds"));

          yield* Effect.gen(function* () {
            yield* UsageReadingsHistory.UsageReadingsHistory;
            // Start-up records the providers it finds, then the update published while it read.
            yield* milestone(Queue.take(appended));
            yield* milestone(Queue.take(appended));
            // A failed append is logged; the subscription keeps running. The repeats seen before
            // this update appended nothing, so this is the append that fails.
            failNextAppend = true;
            yield* PubSub.publish(changes, [provider(limits(at(2 * MINUTE), 50))]);
            yield* milestone(Deferred.await(appendFailed));
            yield* PubSub.publish(changes, [provider(limits(at(3 * MINUTE), 55))]);
            yield* milestone(Queue.take(appended));
          }).pipe(
            Effect.provide(
              UsageReadingsHistory.layer.pipe(
                Layer.provide(dependencies),
                Layer.provide(ServerConfig.layerTest(baseDir, baseDir)),
              ),
            ),
          );

          const { stateDir } = yield* ServerConfig.pipe(
            Effect.provide(ServerConfig.layerTest(baseDir, baseDir)),
          );
          const directory = path.join(stateDir, "usage-readings");
          const recorded = (yield* fileLines(path.join(directory, historyFileName(INSTANCE)))).map(
            (line) => JSON.parse(line) as UsageReading,
          );
          assert.deepStrictEqual(percents(recorded), [40, 45, 55]);
        }),
      ),
  );
});
