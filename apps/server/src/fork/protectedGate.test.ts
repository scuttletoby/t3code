/**
 * Fork: the record of protected projects as every system reads it, and the gate in front of what T3
 * starts. That nothing starts beside the gate is workAdmission.startPaths.test.ts.
 */
import * as NodeNet from "node:net";

import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import {
  type ManagedPolicyDocument,
  PROTECTED_CHECK_VERSION,
  PROTECTED_REASONS,
  PROTECTED_RECORD_ORGANIZATION,
  ProjectId,
  type ProtectedHostKind,
  type ProtectedProjectsRecord,
  protectedReasonText,
  ProviderDriverKind,
  ProviderInstanceId,
  ScheduledTaskUpsertInput,
} from "@t3tools/contracts";
import { managedPolicyPath, readManagedPolicyFile } from "@t3tools/shared/managedPolicyFile";
import { PtyAdapter } from "@t3tools/shared/PtyAdapter";
import * as ByteSize from "effect/ByteSize";
import * as Deferred from "effect/Deferred";
import * as Option from "effect/Option";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as PlatformError from "effect/PlatformError";
import * as Ref from "effect/Ref";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";
import * as SqlClient from "effect/sql/SqlClient";
import * as TestClock from "effect/testing/TestClock";

import { makeScheduledTaskServiceLayer } from "../../testkit/ScheduledTaskHarness.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ScheduledTaskService from "../scheduledTasks/ScheduledTaskService.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as ProtectedGate from "./protectedGate.ts";
import { windowsPolicyInWsl, withProtectedRecord } from "./protectedPolicy.ts";
import { PROVEN_HOSTS, provenHost, type ProvenHost } from "./protectedProven.ts";
import { type ProtectedRecord, protectedRecordOf } from "./protectedRecord.ts";
import { recordOfPicks, settingsWithRecord } from "./protectedRecord.testkit.ts";
import {
  type ProtectedCheck,
  askLinuxRecord,
  linuxRefusal,
  linuxVersion,
  macRefusal,
  type ProtectedSystem,
  ProtectedSystemForTests,
} from "./protectedSystem.ts";

const decodeTask = Schema.decodeEffect(ScheduledTaskUpsertInput);
const APP = ProjectId.make("app");
const GAME = ProjectId.make("game");
const PICKED = ProviderInstanceId.make("codex");
const NUMBER = { volume: "drive-1", file: "42" };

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
type Host = (typeof HOSTS)[number];

const provenOn = (host: Host): ProvenHost => ({
  kind: host.kind,
  system: "Tested OS",
  version: "1.0",
  processor: "x64",
  wall: "account",
  window: ["without"],
  drives: ["good"],
  providers: ["codex"],
  provenBy: ["https://github.com/example/actions/runs/1"],
});

const recordOn = (host: Host): ProtectedProjectsRecord => ({
  version: 1,
  checkVersion: PROTECTED_CHECK_VERSION,
  host: host.kind,
  accounts: { person: "person", freeTime: "free" },
  projects: [
    {
      folder: { path: host.folder, number: NUMBER },
      account: { instanceId: PICKED, driver: ProviderDriverKind.make("codex") },
    },
  ],
});

/** Exactly what the Linux part writes, and what every part writes first. */
const NOTICE = { version: 1 } as const;
const UNFINISHED = { version: 1, setup: "unfinished" } as const;

/** One machine, and what this case changes about it. */
interface Machine {
  readonly record?: Partial<ProtectedProjectsRecord>;
  readonly document?: Partial<ManagedPolicyDocument>;
  readonly system?: Partial<ProtectedSystem>;
  readonly check?: ProtectedCheck;
  /** The folders that exist, and the number each has now. */
  readonly folders?: Readonly<Record<string, typeof NUMBER>>;
  readonly proven?: ReadonlyArray<ProvenHost>;
  readonly source?: string;
  /** What the Linux part answers when it is asked for the record. */
  readonly recordText?: string;
}

const readOn = (host: Host, machine: Machine = {}) => {
  const folders = machine.folders ?? { [host.folder]: NUMBER };
  const system: ProtectedSystem = {
    kind: host.kind,
    recordPath: managedPolicyPath(host.platform),
    askRecord:
      host.kind === "linux"
        ? Effect.sync(() => machine.recordText ?? JSON.stringify(record))
        : undefined,
    refusal: Effect.undefined,
    identityProvenBy: "https://github.com/example/actions/runs/2",
    version: Effect.succeed({ system: "Tested OS", version: "1.0", processor: "x64" }),
    account: Effect.succeed({ number: "person", allPowerful: false }),
    folderNumber: (path) => Effect.succeed(folders[path]),
    check: () =>
      Effect.succeed(
        machine.check ?? {
          closed: true,
          window: false,
          wall: "account",
          drives: new Map([[host.folder, "good"]]),
        },
      ),
    ...machine.system,
  };
  const record = { ...recordOn(host), ...machine.record };
  return ManagedPolicy.fromDocument(machine.source ?? managedPolicyPath(host.platform), {
    schemaVersion: 1,
    organization: PROTECTED_RECORD_ORGANIZATION,
    protectedProjects: host.kind === "linux" ? NOTICE : record,
    ...machine.document,
  }).pipe(
    Effect.flatMap((policy) =>
      withProtectedRecord(policy, host.platform, machine.proven ?? [provenOn(host)]),
    ),
    Effect.map(protectedRecordOf),
    Effect.provideService(ProtectedSystemForTests, system),
    Effect.provide(
      Layer.mergeAll(
        NodeServices.layer,
        FileSystem.layerNoop({
          readFileString: (path) => Effect.fail(notFound(path)),
          realPath: (path) =>
            folders[path] === undefined ? Effect.fail(notFound(path)) : Effect.succeed(path),
        }),
      ),
    ),
  );
};

const notFound = (path: string) =>
  PlatformError.systemError({
    _tag: "NotFound",
    module: "FileSystem",
    method: "readFile",
    pathOrDescriptor: path,
  });

/** Why the project in the record's folder, or `folder`, does not start; undefined when it does. */
const refusalOf = (record: ProtectedRecord, folder: string) =>
  Effect.gen(function* () {
    if (record.kind === "none") return undefined;
    if (record.kind === "free-time") return yield* record.desk.refusal;
    if (record.kind === "unreadable") return record.reason;
    yield* record.usesProjects({
      folderOf: (id) => Effect.succeed(id === APP ? folder : null),
      ownersAt: (at) => Effect.succeed(at === folder ? [APP] : []),
    });
    const byProject = yield* record.protectionOf(APP);
    const byFolder = yield* record.protectionAt(folder);
    assert.deepStrictEqual(byFolder, byProject);
    return byProject.kind === "refused" ? byProject.reason : undefined;
  });

describe.each(HOSTS)("the record on $kind", (host) => {
  it.effect("lets the protected project start on its picked account, and nothing else", () =>
    Effect.gen(function* () {
      const record = yield* readOn(host, {
        folders: { [host.folder]: NUMBER, other: { volume: "drive-1", file: "7" } },
      });
      assert.strictEqual(record.kind, "recorded");
      if (record.kind !== "recorded") return;
      // Before T3 can read its projects, it cannot place one.
      assert.strictEqual((yield* record.protectionOf(APP)).kind, "refused");
      assert.strictEqual((yield* record.protectionAt(host.folder)).kind, "refused");
      assert.isUndefined(yield* refusalOf(record, host.folder));
      const protection = yield* record.protectionOf(APP);
      assert.strictEqual(protection.kind === "protected" && protection.account.instanceId, PICKED);
      assert.strictEqual((yield* record.protectionOf(GAME)).kind, "refused");
      assert.strictEqual((yield* record.protectionAt("elsewhere")).kind, "refused");
      assert.match(
        (yield* refusalOf(record, "other")) ?? "",
        /^Only protected projects start here/,
      );
      // A folder both a protected and another project have.
      yield* record.usesProjects({
        folderOf: (id) => Effect.succeed(id === APP ? host.folder : "other"),
        ownersAt: () => Effect.succeed([APP, GAME]),
      });
      assert.strictEqual((yield* record.protectionAt(host.folder)).kind, "refused");
      // The list of projects cannot be read.
      yield* record.usesProjects({
        folderOf: () => Effect.undefined,
        ownersAt: () => Effect.undefined,
      });
      assert.strictEqual((yield* record.protectionOf(APP)).kind, "refused");
      assert.strictEqual((yield* record.protectionAt(host.folder)).kind, "refused");
    }),
  );

  const moved = `${host.folder}-moved`;
  it.effect.each<{ readonly state: string; readonly machine: Machine; readonly says: string }>([
    {
      state: "the system part is not built",
      machine: { system: { check: undefined } },
      says: "T3 cannot protect projects on",
    },
    {
      state: "nobody proved how it names folders and accounts",
      machine: { system: { identityProvenBy: undefined } },
      says: "T3 cannot protect projects on",
    },
    {
      state: "the system is not on the proven list",
      machine: { proven: [] },
      says: "T3 has not been tested on Tested OS yet.",
    },
    {
      state: "the system's version is newer than the tested one",
      machine: {
        system: {
          version: Effect.succeed({ system: "Tested OS", version: "1.1", processor: "x64" }),
        },
      },
      says: "This computer now runs Tested OS 1.1. T3 has only been tested up to 1.0.",
    },
    {
      state: "the system does not say what it is",
      machine: { system: { version: Effect.undefined } },
      says: "T3 has not been tested on",
    },
    {
      state: "somebody is at its window, which was not tested",
      machine: {
        check: {
          closed: true,
          window: true,
          wall: "account",
          drives: new Map([[host.folder, "good"]]),
        },
      },
      says: "T3 has not been tested on Tested OS with somebody signed in at it yet.",
    },
    {
      state: "its processor was not tested",
      machine: {
        system: {
          version: Effect.succeed({ system: "Tested OS", version: "1.0", processor: "arm64" }),
        },
      },
      says: "T3 has not been tested on Tested OS with an ARM processor yet.",
    },
    {
      state: "the account alone keeps Free time out where the unit has to as well",
      machine: { proven: [{ ...provenOn(host), wall: "account and unit" }] },
      says: "On Tested OS T3 also needs its locked service.",
    },
    {
      state: "the kind can never be protected",
      machine: { system: { refusal: Effect.succeed({ key: "wsl-refused" }) } },
      says: "T3 cannot protect projects inside WSL.",
    },
    {
      state: "the drive cannot keep others out",
      machine: {
        check: {
          closed: true,
          window: false,
          wall: "account",
          drives: new Map([[host.folder, "exFAT"]]),
        },
      },
      says: "(exFAT) cannot keep other accounts out",
    },
    {
      state: "the drive is not known",
      machine: { check: { closed: true, window: false, wall: "account", drives: new Map() } },
      says: "(unknown) cannot keep other accounts out",
    },
    {
      state: "the picked provider was not tested there",
      machine: { proven: [{ ...provenOn(host), providers: ["claudeAgent"] }] },
      says: "T3 has not been tested with Codex on a protected project. Pick Claude.",
    },
    {
      state: "the check finds it open",
      machine: {
        check: { closed: false, reason: { key: "file-open", blanks: { file: "a.txt" } } },
      },
      says: "Free time can read a.txt.",
    },
    {
      state: "T3 runs in another account",
      machine: { system: { account: Effect.succeed({ number: "free", allPowerful: false }) } },
      says: "T3 runs in another account",
    },
    {
      state: "T3's account is not known",
      machine: { system: { account: Effect.undefined } },
      says: "T3 runs in another account",
    },
    {
      state: "T3's account can change the record",
      machine: { system: { account: Effect.succeed({ number: "person", allPowerful: true }) } },
      says: "T3 runs as the built-in Administrator.",
    },
    {
      state: "the record is another computer's",
      machine: { record: { host: "wsl" } },
      says: "made for another kind of computer",
    },
    {
      state: "another check wrote it",
      machine: { record: { checkVersion: PROTECTED_CHECK_VERSION + 1 } },
      says: "set up by another version of T3",
    },
    {
      state: "a company has a policy there",
      machine: { document: { organization: "Example Corp" } },
      says: "Example Corp manages T3 on this computer.",
    },
    {
      state: "the file also holds other policy",
      machine: { document: { limits: { telemetry: false } } },
      says: "manages T3 on this computer.",
    },
    {
      state: "it comes from another place than the admin-only file",
      machine: { source: "somewhere else" },
      says: "T3 cannot read the record",
    },
    {
      state: "it names one folder twice",
      machine: {
        record: { projects: [recordOn(host).projects[0], recordOn(host).projects[0]] },
      },
      says: "T3 cannot read the record",
    },
    {
      state: "the folder is missing",
      machine: { folders: {} },
      says: "T3 cannot find the protected folder",
    },
    {
      state: "another folder is in its place",
      machine: { folders: { [host.folder]: { volume: "drive-1", file: "43" } } },
      says: "was moved or replaced",
    },
    {
      state: "the same number is on another drive",
      machine: { folders: { [host.folder]: { volume: "drive-2", file: "42" } } },
      says: "was moved or replaced",
    },
    {
      state: "the folder's number cannot be read",
      machine: { system: { folderNumber: () => Effect.undefined } },
      says: "was moved or replaced",
    },
  ])("refuses, with the reason, when $state", ({ machine, says }) =>
    Effect.gen(function* () {
      const reason = yield* refusalOf(yield* readOn(host, machine), host.folder);
      assert.match(reason ?? "", /^Not protected on this machine\. .* No agents start on this/);
      assert.include(reason, says);
    }),
  );

  it.effect("refuses the folder where it was moved to", () =>
    Effect.gen(function* () {
      const record = yield* readOn(host, { folders: { [moved]: NUMBER } });
      assert.include(yield* refusalOf(record, moved), "was moved or replaced");
    }),
  );

  it.effect("looks again before every start", () =>
    Effect.gen(function* () {
      let closed = true;
      const record = yield* readOn(host, {
        system: {
          check: () =>
            Effect.sync((): ProtectedCheck =>
              closed
                ? {
                    closed,
                    window: false,
                    wall: "account",
                    drives: new Map([[host.folder, "good"]]),
                  }
                : { closed: false, reason: { key: "stop-not-confirmed" } },
            ),
        },
      });
      assert.isUndefined(yield* refusalOf(record, host.folder));
      closed = false;
      assert.include(yield* refusalOf(record, host.folder), "T3 could not stop Free time.");
    }),
  );
});

describe("the record's file", () => {
  const read = (text: string) =>
    readManagedPolicyFile("/policy.json").pipe(
      Effect.provide(
        FileSystem.layerNoop({
          exists: () => Effect.succeed(true),
          readFileString: () => Effect.succeed(text),
        }),
      ),
    );
  const document = (record: unknown) =>
    JSON.stringify({
      schemaVersion: 1,
      organization: PROTECTED_RECORD_ORGANIZATION,
      protectedProjects: record,
    });
  const good = recordOn(HOSTS[3]);

  it.effect("is read as it was written", () =>
    Effect.gen(function* () {
      assert.deepStrictEqual((yield* read(document(good)))?.protectedProjects, good);
    }),
  );

  it.effect.each([
    { state: "a newer version", text: document({ ...good, version: 2 }) },
    { state: "a key this T3 does not know", text: document({ ...good, extra: true }) },
    { state: "no project", text: document({ ...good, projects: [] }) },
    { state: "nothing in it", text: document(null) },
    { state: "half of its text", text: document(good).slice(0, 200) },
    { state: "no text", text: "" },
  ])("stops T3 from starting with $state", ({ text }) =>
    Effect.gen(function* () {
      const error = yield* Effect.flip(read(text));
      assert.strictEqual(error._tag, "ManagedPolicyFileError");
    }),
  );

  it.effect(
    "on Linux the system part hands it out, and the policy everybody reads names no folder",
    () =>
      Effect.gen(function* () {
        const [, , , host] = HOSTS;
        for (const machine of [
          { document: { protectedProjects: recordOn(host) } },
          { recordText: "" },
          { recordText: JSON.stringify(recordOn(host)).slice(0, 100) },
          { recordText: JSON.stringify({ ...recordOn(host), version: 2 }) },
          { recordText: JSON.stringify({ ...recordOn(host), extra: true }) },
          { system: { askRecord: Effect.undefined } },
        ] satisfies ReadonlyArray<Machine>) {
          const reason = yield* refusalOf(yield* readOn(host, machine), host.folder);
          assert.include(reason, "T3 cannot read the record", JSON.stringify(machine));
        }
        const onWindows = yield* readOn(HOSTS[0], { document: { protectedProjects: NOTICE } });
        assert.include(yield* refusalOf(onWindows, HOSTS[0].folder), "T3 cannot read the record");
      }),
  );

  it.effect("names the two short forms, and nothing else beside the version", () =>
    Effect.gen(function* () {
      for (const key of [NOTICE, UNFINISHED])
        assert.deepStrictEqual((yield* read(document(key)))?.protectedProjects, key);
      for (const key of [
        { version: 2 },
        { version: 1, setup: "done" },
        { ...good, setup: "unfinished" },
      ])
        assert.strictEqual(
          (yield* Effect.flip(read(document(key))))._tag,
          "ManagedPolicyFileError",
        );
    }),
  );

  it.effect.each(HOSTS)("refuses on $kind while a setup is not finished", (host) =>
    Effect.gen(function* () {
      const record = yield* readOn(host, { document: { protectedProjects: UNFINISHED } });
      assert.deepStrictEqual(record.kind === "unreadable" ? record.because : record.kind, {
        key: "setup-not-finished",
      });
    }),
  );

  it.live("is asked of the Linux part over its socket, and no good answer is no record", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const folder = yield* fs.makeTempDirectoryScoped({ prefix: "t3-door-" });
      const asked: Array<string> = [];
      let answer = "";
      const door = `${folder}/door`;
      assert.isUndefined(yield* askLinuxRecord(door));
      const server = NodeNet.createServer((socket) => {
        socket.once("data", (word) => {
          asked.push(word.toString());
          socket.end(answer);
        });
      });
      yield* Effect.acquireRelease(
        Effect.promise(() => new Promise<void>((done) => server.listen(door, done))),
        () => Effect.promise(() => new Promise((done) => server.close(done))),
      );
      for (const wrong of [
        "",
        "{",
        '{"record": null}\n',
        '{"closed": false, "reason": {"key": "record-unreadable"}}\n',
      ]) {
        answer = wrong;
        assert.isUndefined(yield* askLinuxRecord(door), wrong);
      }
      answer = `${JSON.stringify({ record: good })}\n`;
      assert.deepStrictEqual(JSON.parse((yield* askLinuxRecord(door)) ?? ""), good);
      assert.strictEqual(asked.at(-1), "record\n");
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("counts as unreadable in a policy that was built without judging it", () =>
    Effect.gen(function* () {
      const policy = yield* ManagedPolicy.fromDocument("/policy.json", {
        schemaVersion: 1,
        organization: PROTECTED_RECORD_ORGANIZATION,
        protectedProjects: good,
      });
      assert.strictEqual(protectedRecordOf(policy).kind, "unreadable");
    }),
  );

  it.effect("without it the policy is handed on as it is, and no program is asked", () =>
    Effect.gen(function* () {
      const policy = yield* ManagedPolicy.fromDocument("/policy.json", undefined);
      const asked: Array<unknown> = [];
      const spawner = ChildProcessSpawner.make((command) => {
        asked.push(command);
        return Effect.die("not used");
      });
      for (const platform of ["win32", "darwin", "linux"] as const) {
        const same = yield* withProtectedRecord(policy, platform).pipe(
          Effect.provideService(ChildProcessSpawner.ChildProcessSpawner, spawner),
        );
        assert.strictEqual(same, policy);
      }
      assert.deepStrictEqual(asked, []);
      assert.strictEqual(protectedRecordOf(policy).kind, "none");
    }).pipe(Effect.provide(NodeServices.layer)),
  );

  it.effect("no real system is protected yet: none has its part, and each says so", () =>
    Effect.gen(function* () {
      for (const host of HOSTS) {
        const policy = yield* ManagedPolicy.fromDocument(managedPolicyPath(host.platform), {
          schemaVersion: 1,
          organization: PROTECTED_RECORD_ORGANIZATION,
          protectedProjects: recordOn(host),
        });
        const record = protectedRecordOf(yield* withProtectedRecord(policy, host.platform));
        assert.strictEqual(record.kind, "unreadable", host.kind);
      }
    }).pipe(Effect.provide(NodeServices.layer)),
  );
});

describe("WSL", () => {
  const withWindows = (
    files: Readonly<Record<string, string>>,
    mount = "440 48 0:70 / /win/c rw,noatime - 9p drvfs rw,aname=drvfs;path=C:\\;symlinkroot=/win/",
  ) =>
    FileSystem.layerNoop({
      readFileString: (path) =>
        path === "/proc/self/mountinfo"
          ? Effect.succeed(`22 1 8:32 / / rw - ext4 /dev/sdc rw\n${mount}`)
          : files[path] === undefined
            ? Effect.fail(notFound(path))
            : Effect.succeed(files[path]),
    });
  const wsl = { kind: "wsl" } as ProtectedSystem;
  const readIn = (layer: Layer.Layer<FileSystem.FileSystem>) =>
    ManagedPolicy.fromDocument("/etc/t3code/policy.json", undefined).pipe(
      Effect.flatMap((policy) => withProtectedRecord(policy, "linux")),
      Effect.map(protectedRecordOf),
      Effect.provideService(ProtectedSystemForTests, wsl),
      Effect.provide(Layer.mergeAll(NodeServices.layer, layer)),
    );
  const path = "/win/c/Program Files/T3Code/policy.json";

  it.effect("starts nothing while Windows has a protected project, in any version", () =>
    Effect.gen(function* () {
      assert.strictEqual(yield* windowsPolicyInWsl().pipe(Effect.provide(withWindows({}))), path);
      const newer = yield* readIn(withWindows({ [path]: '{"protectedProjects":{"version":9}}' }));
      assert.strictEqual(newer.kind, "unreadable");
      assert.include(newer.kind === "unreadable" ? newer.reason : "", "Windows has a protected");
    }),
  );

  it.effect("says so when Windows' setup was not finished", () =>
    Effect.gen(function* () {
      const text = JSON.stringify({ protectedProjects: UNFINISHED });
      const record = yield* readIn(withWindows({ [path]: text }));
      assert.include(record.kind === "unreadable" ? record.reason : "", "Setup was not finished");
    }),
  );

  it.effect("is as before when Windows has none", () =>
    Effect.gen(function* () {
      assert.strictEqual((yield* readIn(withWindows({}))).kind, "none");
      assert.strictEqual(
        (yield* readIn(withWindows({ [path]: '{"organization":"Example Corp"}' }))).kind,
        "none",
      );
    }),
  );
});

describe("the proven list", () => {
  it("names the run that proved each entry", () => {
    for (const entry of PROVEN_HOSTS) {
      assert.isNotEmpty(entry.provenBy, `${entry.system} ${entry.version}`);
      for (const run of entry.provenBy) {
        assert.match(run, /^https:\/\/github\.com\/[\w-]+\/[\w-]+\/actions\/runs\/\d+$/);
      }
      for (const part of [entry.window, entry.drives, entry.providers]) assert.isNotEmpty(part);
    }
  });

  it("a Linux that names no version is never proven, and one that names itself is called by name", () => {
    const arch = linuxVersion('NAME="Arch Linux"\nID=arch\nBUILD_ID=rolling\n', "x64");
    assert.deepStrictEqual(arch, { system: "Arch Linux", version: undefined, processor: "x64" });
    const listed = { ...provenOn(HOSTS[3]), system: "Arch Linux" };
    for (const [list, text] of [
      [PROVEN_HOSTS, "T3 has not been tested on Arch Linux yet."],
      // Even on the list it would stay refused: nobody can tell what was tested.
      [[listed], "T3 has not been tested on Arch Linux, which names no version, yet."],
      [
        [{ ...listed, version: "" }],
        "T3 has not been tested on Arch Linux, which names no version, yet.",
      ],
    ] as const) {
      const answer = provenHost(list, "linux", arch!);
      assert.strictEqual("key" in answer ? protectedReasonText(answer) : "proven", text);
    }
    assert.isUndefined(linuxVersion("", "x64"));
    assert.strictEqual(linuxVersion('NAME="Fedora Linux"\nVERSION_ID=44\n', "x64")?.version, "44");
  });

  it("refuses for good what cannot hold, each with its sentence", () => {
    const sentence = (reason: ReturnType<typeof linuxRefusal>) =>
      reason === undefined ? undefined : protectedReasonText(reason);
    const linux = { kind: "linux", processor: "x64", systemd: "systemd 247 (247.3-7)" } as const;
    assert.isUndefined(linuxRefusal(linux));
    assert.include(sentence(linuxRefusal({ ...linux, kind: "wsl" })), "inside WSL");
    assert.include(sentence(linuxRefusal({ ...linux, processor: "arm64" })), "Linux on arm64");
    for (const systemd of ["systemd 246 (246)", "", "OpenRC"]) {
      assert.include(sentence(linuxRefusal({ ...linux, systemd })), "systemd 247 or newer");
    }
    const mac = { system: "macOS", version: "15.0", processor: "arm64" };
    assert.isUndefined(macRefusal(mac));
    assert.include(sentence(macRefusal({ ...mac, version: "14.8" })), "only from macOS 15 on");
    assert.include(sentence(macRefusal({ ...mac, processor: "x64" })), "Intel chip");
  });

  it("has a sentence for every reason, without a blank left open or a promise", () => {
    for (const [key, { text }] of Object.entries(PROTECTED_REASONS)) {
      const names = [...text.matchAll(/\{(\w+)\}/g)].map((match) => match[1]!);
      const filled = protectedReasonText({
        key,
        blanks: Object.fromEntries(names.map((name) => [name, "X"])),
      } as never);
      assert.notMatch(filled, /[{}]/, key);
      assert.notMatch(filled, /certified|secure|nobody/i, key);
    }
  });
});

const settingsOf = (record: ProtectedRecord | undefined) =>
  record === undefined
    ? ServerSettings.layerTest()
    : settingsWithRecord(ServerSettings.layerTest(), record);

describe("the gate", () => {
  const spawned: Array<string> = [];
  const pty = Layer.succeed(
    PtyAdapter,
    PtyAdapter.of({
      spawn: (input) =>
        Effect.sync(() => {
          spawned.push(input.cwd);
          return {} as never;
        }),
    }),
  );
  const open = (record: ProtectedRecord | undefined, cwd: string) =>
    Effect.gen(function* () {
      spawned.length = 0;
      const adapter = yield* PtyAdapter;
      const result = yield* Effect.result(
        adapter.spawn({ shell: "sh", cwd, cols: 80, rows: 24, env: {} }),
      );
      return { result, spawned: [...spawned] };
    }).pipe(Effect.provide(ProtectedGate.gatedPty.pipe(Layer.provide([pty, settingsOf(record)]))));
  const record = recordOfPicks({ app: "codex" }, { "/app": "app", "/game": "game" });

  it.effect("opens a terminal only in a protected project", () =>
    Effect.gen(function* () {
      assert.deepStrictEqual((yield* open(record, "/app")).spawned, ["/app"]);
      for (const [refusing, folder] of [
        [record, "/game"],
        [record, "/nowhere"],
        [{ kind: "unreadable", reason: "damaged" }, "/app"],
      ] as const) {
        const { result, spawned: ran } = yield* open(refusing, folder);
        assert.deepStrictEqual(ran, []);
        assert.strictEqual(result._tag, "Failure");
      }
    }),
  );

  it.effect("is not there without a record: the terminals get upstream's own adapter", () =>
    Effect.gen(function* () {
      const own = PtyAdapter.of({ spawn: () => Effect.die("not used") });
      const gated = yield* PtyAdapter.pipe(
        Effect.provide(
          ProtectedGate.gatedPty.pipe(
            Layer.provide([Layer.succeed(PtyAdapter, own), settingsOf(undefined)]),
          ),
        ),
      );
      assert.strictEqual(gated, own);
      const settings = {};
      assert.isUndefined(yield* ProtectedGate.startRefusal(settings, "/game"));
      assert.isUndefined(yield* ProtectedGate.startRefusal(settings, undefined));
      assert.isUndefined(yield* ProtectedGate.projectStartRefusal(settings, GAME));
    }),
  );

  it.effect(
    "a schedule runs no gate script while the record of protected projects cannot be used",
    () =>
      Effect.gen(function* () {
        yield* TestClock.setTime(Date.parse("2026-11-01T08:00:00.000Z"));
        const ran = yield* Ref.make(0);
        const layer = makeScheduledTaskServiceLayer({
          decorateLaunch: (real) => ({
            ...real,
            launch: () =>
              Ref.update(ran, (n) => n + 1).pipe(Effect.andThen(Effect.die("launched"))),
            isNonGitProject: () => Effect.succeed(false),
          }),
          processRunner: {
            run: () =>
              Ref.update(ran, (n) => n + 1).pipe(
                // "Not now": the task then waits for its next time, as it does when refused.
                Effect.as({
                  stdout: "",
                  stderr: "",
                  code: ChildProcessSpawner.ExitCode(1),
                  timedOut: false,
                  stdoutTruncated: false,
                  stderrTruncated: false,
                  stdoutInvalidUtf8: false,
                  stderrInvalidUtf8: false,
                }),
              ),
          },
          policy: { schemaVersion: 1, organization: "Example", protectedProjects: {} as never },
        });
        yield* Effect.gen(function* () {
          const service = yield* ScheduledTaskService.ScheduledTaskService;
          const { task } = yield* service.upsert(
            yield* decodeTask({
              commandId: "gate",
              title: "Review",
              prompt: "Review the open pull requests.",
              enabled: true,
              projectId: "gate",
              modelSelection: { instanceId: "codex", model: "gpt-5.4" },
              runtimeMode: "full-access",
              interactionMode: "default",
              gateScript: "test -f ready",
              workspaceStrategy: { type: "existing_worktree", worktreePath: "/repo" },
              schedule: { type: "interval", everyMs: 60_000 },
            }),
          );
          yield* TestClock.adjust("66 seconds");
          yield* service.subscribeList().pipe(
            Stream.filter(({ tasks }) => tasks[0]?.nextRunAt !== task.nextRunAt),
            Stream.runHead,
          );
          assert.strictEqual(yield* Ref.get(ran), 0);
        }).pipe(Effect.provide(layer));
      }),
  );

  it.effect(
    "places a folder by the closest project, added folder or worktree in the database",
    () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const sql = yield* SqlClient.SqlClient;
        const base = yield* fs.realPath(yield* fs.makeTempDirectoryScoped());
        for (const folder of [
          "app/game/src",
          "app/src",
          "docs",
          "trees/app",
          "trees/game",
          "out",
        ]) {
          yield* fs.makeDirectory(`${base}/${folder}`, { recursive: true });
        }
        yield* fs.symlink(`${base}/app/game`, `${base}/app/link`);
        const time = "2026-01-01T00:00:00.000Z";
        for (const [id, folder] of [
          ["app", "app"],
          ["game", "app/game"],
        ] as const) {
          yield* sql`INSERT INTO projection_projects ${sql.insert({
            project_id: id,
            title: id,
            workspace_root: `${base}/${folder}`,
            scripts_json: "[]",
            tracked_folders_json: JSON.stringify([{ name: "docs", path: `${base}/docs` }]),
            created_at: time,
            updated_at: time,
          })}`;
          yield* sql`INSERT INTO orchestration_v2_projection_threads ${sql.insert({
            thread_id: id,
            project_id: id,
            title: id,
            default_provider: "codex",
            runtime_mode: "full-access",
            interaction_mode: "default",
            created_at: time,
            updated_at: time,
            payload_json: JSON.stringify({ worktreePath: `${base}/trees/${id}` }),
          })}`;
        }
        const host = { ...HOSTS[2], folder: `${base}/app` } as unknown as Host;
        const system: ProtectedSystem = {
          kind: "mac",
          recordPath: managedPolicyPath("darwin"),
          askRecord: undefined,
          refusal: Effect.undefined,
          identityProvenBy: "https://github.com/example/actions/runs/2",
          version: Effect.succeed({ system: "Tested OS", version: "1.0", processor: "x64" }),
          account: Effect.succeed({ number: "person", allPowerful: false }),
          folderNumber: (path) =>
            Effect.succeed(path === host.folder ? NUMBER : { volume: "drive-1", file: path }),
          check: () =>
            Effect.succeed({
              closed: true,
              window: false,
              wall: "account",
              drives: new Map([[host.folder, "good"]]),
            }),
        };
        const policy = yield* ManagedPolicy.fromDocument(managedPolicyPath("darwin"), {
          schemaVersion: 1,
          organization: PROTECTED_RECORD_ORGANIZATION,
          protectedProjects: recordOn(host),
        }).pipe(
          Effect.flatMap((loaded) => withProtectedRecord(loaded, "darwin", [provenOn(host)])),
          Effect.provideService(ProtectedSystemForTests, system),
        );
        const settings = { protectedProjects: protectedRecordOf(policy) };
        const refused = (folder: string) =>
          ProtectedGate.startRefusal(settings, `${base}/${folder}`).pipe(
            Effect.map((reason) => reason !== undefined),
          );
        assert.isTrue(yield* refused("app"), "before the database can be read");
        yield* Layer.build(ProtectedGate.layerProjects).pipe(
          Effect.provideService(ServerSettings.ServerSettingsService, settings as never),
        );
        for (const [folder, no] of [
          ["app", false],
          ["app/src", false],
          ["trees/app", false],
          ["app/game", true],
          ["app/game/src", true],
          ["app/link", true],
          ["trees/game", true],
          // Both projects have it.
          ["docs", true],
          ["out", true],
        ] as const) {
          assert.strictEqual(yield* refused(folder), no, folder);
        }
        yield* sql`UPDATE projection_projects SET deleted_at = ${time} WHERE project_id = 'app'`;
        assert.isTrue(yield* refused("app"), "a deleted project");
        assert.isTrue(yield* refused("trees/app"), "a deleted project's worktree");
      }).pipe(
        Effect.scoped,
        Effect.provide(SqlitePersistence.layerMemory.pipe(Layer.provideMerge(NodeServices.layer))),
      ),
  );
});

describe("protection switched on, changed or taken away while T3 runs", () => {
  const record = (extra = "") => `{"protectedProjects":{"version":1${extra}}}`;
  const unfinished = record(',"setup":"unfinished"');
  it.effect.each([
    { change: "begun, and not finished", before: undefined, after: unfinished, stops: false },
    { change: "finished", before: unfinished, after: record(), stops: true },
    { change: "begun again over a record", before: record(), after: unfinished, stops: true },
    { change: "undone to the end", before: unfinished, after: undefined, stops: true },
    { change: "switched on", before: undefined, after: record(), stops: true },
    { change: "switched on beside a policy", before: "{}", after: record(), stops: true },
    { change: "changed", before: record(), after: record(',"host":"mac"'), stops: true },
    { change: "taken away", before: record(), after: undefined, stops: true },
    { change: "damaged", before: record(), after: record().slice(0, -4), stops: true },
    { change: "untouched, in another policy's change", before: "{}", after: "{ }", stops: false },
    { change: "written again the same", before: record(), after: ` ${record()}`, stops: false },
  ])("$change: T3 stops = $stops", ({ before, after, stops }) =>
    Effect.gen(function* () {
      let text = before;
      const stopped = yield* Deferred.make<void>();
      yield* ProtectedGate.watchRecord(
        {
          path: "policy",
          loaded:
            before === undefined || before === "{}"
              ? "none"
              : before === unfinished
                ? "unfinished"
                : "recorded",
        },
        Deferred.succeed(stopped, undefined),
      ).pipe(
        Effect.provide(
          FileSystem.layerNoop({
            readFileString: (path) =>
              Effect.suspend(() =>
                text === undefined ? Effect.fail(notFound(path)) : Effect.succeed(text),
              ),
          }),
        ),
        Effect.forkScoped,
      );
      yield* TestClock.adjust("10 seconds");
      assert.isFalse(yield* Deferred.isDone(stopped), "before the change");
      text = after;
      yield* TestClock.adjust("10 seconds");
      assert.strictEqual(yield* Deferred.isDone(stopped), stops);
    }).pipe(Effect.scoped),
  );

  const NO_STAT: FileSystem.File.Info = {
    type: "File",
    mtime: Option.none(),
    atime: Option.none(),
    birthtime: Option.none(),
    dev: 0n,
    ino: Option.none(),
    mode: 0o644,
    nlink: Option.none(),
    uid: Option.none(),
    gid: Option.none(),
    rdev: Option.none(),
    size: ByteSize.bytes(0),
    blksize: Option.none(),
    blocks: Option.none(),
  };

  it.effect(
    "on Linux also when the same notice was written again: it speaks of another record",
    () =>
      Effect.gen(function* () {
        let written = 1n;
        const stopped = yield* Deferred.make<void>();
        yield* ProtectedGate.watchRecord(
          { path: "policy", loaded: "recorded", recordElsewhere: true },
          Deferred.succeed(stopped, undefined),
        ).pipe(
          Effect.provide(
            FileSystem.layerNoop({
              readFileString: () => Effect.succeed(record()),
              stat: () =>
                Effect.sync(() => ({
                  ...NO_STAT,
                  ino: Option.some(written),
                })),
            }),
          ),
          Effect.forkScoped,
        );
        yield* TestClock.adjust("10 seconds");
        assert.isFalse(yield* Deferred.isDone(stopped), "before the change");
        written = 2n;
        yield* TestClock.adjust("10 seconds");
        assert.isTrue(yield* Deferred.isDone(stopped));
      }).pipe(Effect.scoped),
  );
});
