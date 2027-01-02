// oxlint-disable effecttsgo/node-builtin-import -- a folder number on Windows needs all 64 bits, which Effect's stat rounds.
/**
 * Fork: what a protected project needs from the system it runs on, one answer per system behind one
 * shape: where the admin-only record lives, which folder this is whatever its name, which account T3
 * runs in, and (from the system part, built later) whether the folder is closed right now. An answer
 * nobody proved is not used: the machine then says "Not protected on this machine".
 */
import * as NodeFS from "node:fs";
import * as NodeNet from "node:net";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import type {
  ProtectedFolderNumber,
  ProtectedHostKind,
  ProtectedProjectsRecord,
  ProtectedReason,
} from "@t3tools/contracts";
import { managedPolicyPath } from "@t3tools/shared/managedPolicyFile";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import { ChildProcess, ChildProcessSpawner } from "effect/process";

import type { FreeTimePart } from "./freeTimeKeeper.ts";

export type ProtectedWall = "account" | "account and unit";

/** What only the system part can measure, as it was at this check. */
export interface ProtectedCheckPassed {
  readonly closed: true;
  /** Somebody is signed in at a window of this computer. */
  readonly window: boolean;
  /** What keeps Free time out: its account alone, or also the locked system unit it runs in. */
  readonly wall: ProtectedWall;
  /** The file system of each protected folder's drive, by the folder's path in the record. */
  readonly drives: ReadonlyMap<string, string>;
}
export type ProtectedCheck =
  | ProtectedCheckPassed
  | { readonly closed: false; readonly reason: ProtectedReason };

export interface HostVersion {
  readonly system: string;
  /** Undefined: the system names none (Arch). It then counts as tested nowhere. */
  readonly version: string | undefined;
  /** As Node names it: `x64`, `arm64`. */
  readonly processor: string;
}

export interface ProtectedSystem {
  readonly kind: ProtectedHostKind;
  /** The only policy file a record counts in: administrators write it, every account can read it. */
  readonly recordPath: string;
  /**
   * Where that file names no folder: asks the system part for the record, as text. Undefined: no
   * answer, and the record counts as unreadable.
   */
  readonly askRecord: Effect.Effect<string | undefined> | undefined;
  /**
   * Set where `askRecord` is: the system says that this account may not ask, which tells Free time's
   * account from the person's. No part there, no answer and a fault all mean false.
   */
  readonly recordKeptBack?: Effect.Effect<boolean> | undefined;
  /** Why this system can never be protected, whatever gets built. */
  readonly refusal: Effect.Effect<ProtectedReason | undefined>;
  /** The run that proved `account` and `folderNumber` on this system. Without one they are not used. */
  readonly identityProvenBy: string | undefined;
  /** The system's own name and version, and its processor, as the proven list holds them. */
  readonly version: Effect.Effect<HostVersion | undefined>;
  /** The number of the account T3 runs in, and whether it can change the record itself. */
  readonly account: Effect.Effect<
    { readonly number: string; readonly allPowerful: boolean } | undefined
  >;
  readonly folderNumber: (path: string) => Effect.Effect<ProtectedFolderNumber | undefined>;
  /** One fresh look at the system's own rights. Undefined until this system's part is built. */
  readonly check: ((record: ProtectedProjectsRecord) => Effect.Effect<ProtectedCheck>) | undefined;
  /** How Work starts, asks and stops Free time. Comes with this system's part. */
  readonly freeTime?: FreeTimePart | undefined;
}

/** What a person calls each kind. */
export const KIND_NAMES: Readonly<Record<ProtectedHostKind, string>> = {
  "windows-pc": "a Windows PC",
  "windows-server": "Windows Server",
  mac: "a Mac",
  linux: "Linux",
  wsl: "WSL",
};

/** Folder and account numbers, read by this file on Windows, Windows Server and Ubuntu. */
const IDENTITY_RUN = "https://github.com/scuttletoby/t3code/actions/runs/53242116446";

/** On macOS 26; the same file gave the same answers on macOS 15 in run 53245054502. */
const IDENTITY_MAC_RUN = "https://github.com/scuttletoby/t3code/actions/runs/53244606160";

/** Where the Linux part answers. Only root can put something in /run. */
const LINUX_DOOR = "/run/t3code-protect.sock";
const LONGEST_RECORD = 1024 * 1024;
const OLDEST_MACOS = 15;
const OLDEST_SYSTEMD = 247;

type Spawner = ChildProcessSpawner.ChildProcessSpawner["Service"];

/**
 * A system program's output, by its full path: an earlier PATH entry must not answer. Nothing is
 * asked before the answer is needed, so never without a record.
 */
const ask = (spawner: Spawner, command: string, args: ReadonlyArray<string>) =>
  Effect.suspend(() =>
    spawner.string(ChildProcess.make(command, args, { stdin: "ignore", stderr: "ignore" })),
  ).pipe(
    Effect.timeout("10 seconds"),
    Effect.orElseSucceed(() => ""),
  );

const attempt = <A>(read: () => A): Effect.Effect<A | undefined> =>
  Effect.try({ try: read, catch: () => undefined }).pipe(Effect.orElseSucceed(() => undefined));

const statOf = (path: string) => attempt(() => NodeFS.statSync(path, { bigint: true }));
const textOf = (path: string) => attempt(() => NodeFS.readFileSync(path, "utf8"));

const decodeAnswer = Schema.decodeUnknownOption(
  Schema.fromJsonString(Schema.Struct({ record: Schema.Unknown })),
);

/** One word to the Linux part and its answer, or why there is none. */
const askLinuxPart = (door: string) =>
  Effect.callback<{ readonly text: string } | { readonly notAllowed: boolean }>((resume) => {
    const socket = NodeNet.createConnection(door);
    let text = "";
    socket.setEncoding("utf8");
    socket.on("connect", () => socket.write("record\n"));
    socket.on("data", (part: string) => {
      text += part;
      if (text.length > LONGEST_RECORD) socket.destroy(new Error("too long"));
    });
    socket.on("error", (error: NodeJS.ErrnoException) =>
      resume(
        Effect.succeed({ notAllowed: error.syscall === "connect" && error.code === "EACCES" }),
      ),
    );
    socket.on("end", () => resume(Effect.succeed({ text })));
    return Effect.sync(() => socket.destroy());
  }).pipe(
    Effect.timeoutOption("10 seconds"),
    Effect.map(Option.getOrElse(() => ({ notAllowed: false }))),
  );

/**
 * The record as the Linux part hands it out: the file itself is root's alone. One word, one line of
 * JSON back. Anything else, also no record at all, is no answer.
 */
export const askLinuxRecord = (door: string): Effect.Effect<string | undefined> =>
  askLinuxPart(door).pipe(
    Effect.map((answer) => {
      const found = decodeAnswer("text" in answer ? answer.text : undefined);
      return Option.isSome(found) && found.value.record
        ? JSON.stringify(found.value.record)
        : undefined;
    }),
  );

/** The door is there, and its owner is another account: the one the projects are protected for. */
export const linuxRecordKeptBack = (door: string): Effect.Effect<boolean> =>
  askLinuxPart(door).pipe(Effect.map((answer) => "notAllowed" in answer && answer.notAllowed));

const posixAccount = attempt(() => {
  const id = process.geteuid?.();
  return id === undefined ? undefined : { number: String(id), allPowerful: id === 0 };
});

const windows = (spawner: Spawner, processor: string): ProtectedSystem => {
  // "Windows Server 2025 Datacenter", "Windows 11 Pro".
  const system = NodeOS.version();
  return {
    kind: /\bserver\b/i.test(system) ? "windows-server" : "windows-pc",
    recordPath: managedPolicyPath("win32"),
    askRecord: undefined,
    refusal: Effect.undefined,
    identityProvenBy: IDENTITY_RUN,
    version: Effect.succeed({ system, version: NodeOS.release(), processor }),
    account: ask(spawner, "C:\\Windows\\System32\\whoami.exe", ["/user", "/fo", "csv", "/nh"]).pipe(
      Effect.map((answer) => {
        const sid = /"(S-1-[\d-]+)"\s*$/.exec(answer)?.[1];
        // ...-500 is the built-in Administrator, S-1-5-18 the system itself.
        return sid === undefined
          ? undefined
          : { number: sid, allPowerful: /-500$/.test(sid) || sid === "S-1-5-18" };
      }),
    ),
    folderNumber: (path) =>
      statOf(path).pipe(
        Effect.map((stat) =>
          stat === undefined || stat.ino === 0n
            ? undefined
            : {
                // Node reports 32 or 64 bits of the volume's number, by version; these are in both.
                volume: BigInt.asUintN(32, stat.dev).toString(16).padStart(8, "0"),
                file: BigInt.asUintN(64, stat.ino).toString(16).padStart(16, "0"),
              },
        ),
      ),
    check: undefined,
  };
};

/** Free time's T3 is not built for Intel Macs, and macOS before 15 was never attacked. */
export const macRefusal = (version: HostVersion | undefined): ProtectedReason | undefined => {
  if (version === undefined) return undefined;
  if (version.processor !== "arm64") {
    return { key: "processor-refused", blanks: { computer: "a Mac with an Intel chip" } };
  }
  return Number.parseInt(version.version ?? "", 10) >= OLDEST_MACOS
    ? undefined
    : { key: "system-too-old", blanks: { system: `macOS ${OLDEST_MACOS}` } };
};

const macVersion = (spawner: Spawner, processor: string) =>
  ask(spawner, "/usr/bin/sw_vers", ["-productVersion"]).pipe(
    Effect.map((version) =>
      version.trim() === "" ? undefined : { system: "macOS", version: version.trim(), processor },
    ),
  );

const mac = (spawner: Spawner, processor: string): ProtectedSystem => ({
  kind: "mac",
  recordPath: managedPolicyPath("darwin"),
  askRecord: undefined,
  refusal: Effect.map(macVersion(spawner, processor), macRefusal),
  identityProvenBy: IDENTITY_MAC_RUN,
  version: macVersion(spawner, processor),
  account: posixAccount,
  // A drive's device number changes when it is mounted again; its own id does not.
  folderNumber: Effect.fnUntraced(function* (path) {
    const stat = yield* statOf(path);
    if (stat === undefined) return undefined;
    const device = (yield* ask(spawner, "/usr/bin/stat", ["-f", "%Sd", path])).trim();
    if (!/^disk[\ds]+$/.test(device)) return undefined;
    const info = yield* ask(spawner, "/usr/sbin/diskutil", ["info", "-plist", device]);
    const volume = /<key>VolumeUUID<\/key>\s*<string>([0-9A-Fa-f-]+)<\/string>/.exec(info)?.[1];
    return volume === undefined ? undefined : { volume, file: stat.ino.toString() };
  }),
  check: undefined,
});

/** `8:17` as stat reports it: Linux packs both parts into one number. */
const deviceName = (dev: bigint) => {
  const major = ((dev >> 8n) & 0xfffn) | ((dev >> 32n) & ~0xfffn);
  const minor = (dev & 0xffn) | ((dev >> 12n) & ~0xffn);
  return `${major}:${minor}`;
};

/** Where one number means one folder on the whole drive. */
const LINUX_ONE_NUMBER = new Set(["ext2", "ext3", "ext4", "xfs"]);

const BTRFS = 0x9123683en;
/** Where a Linux keeps its own Python, which the Linux part needs too. */
const PYTHONS = ["/usr/bin/python3", "/usr/libexec/platform-python"];

/**
 * On btrfs each subvolume and each snapshot numbers its files from the start again, so its own number
 * belongs to the folder's: the kernel makes it from the drive's id and the subvolume's. Node does not
 * hand it out, and `stat` prints its halves in another order. Python gives it as the Linux part does.
 */
const btrfsVolume = Effect.fnUntraced(function* (spawner: Spawner, path: string) {
  const print = "import os, sys; print('fsid-%x' % os.statvfs(sys.argv[1]).f_fsid)";
  const python = PYTHONS.find((file) => NodeFS.existsSync(file));
  if (python === undefined) return undefined;
  const answer = (yield* ask(spawner, python, ["-I", "-S", "-c", print, path])).trim();
  return /^fsid-(?!0$)[0-9a-f]+$/.test(answer) ? answer : undefined;
});

/** The system's name and version from the text of /etc/os-release. */
export const linuxVersion = (release: string, processor: string): HostVersion | undefined => {
  const field = (name: string) =>
    new RegExp(`^${name}="?([^"\\n]*)"?$`, "m").exec(release)?.[1]?.trim() || undefined;
  const system = field("NAME");
  return system === undefined ? undefined : { system, version: field("VERSION_ID"), processor };
};

/** WSL's accounts share Windows' screen. Elsewhere only a system unit of newer systemd holds. */
export const linuxRefusal = (host: {
  readonly kind: "linux" | "wsl";
  readonly processor: string;
  /** The first line of `systemctl --version`, empty without systemd. */
  readonly systemd: string;
}): ProtectedReason | undefined => {
  if (host.kind === "wsl") return { key: "wsl-refused" };
  if (host.processor !== "x64") {
    return { key: "processor-refused", blanks: { computer: `Linux on ${host.processor}` } };
  }
  return Number(/^systemd (\d+)/.exec(host.systemd)?.[1] ?? 0) >= OLDEST_SYSTEMD
    ? undefined
    : { key: "systemd-missing", blanks: { version: String(OLDEST_SYSTEMD) } };
};

const linux = (spawner: Spawner, processor: string, kind: "linux" | "wsl"): ProtectedSystem => ({
  kind,
  recordPath: managedPolicyPath("linux"),
  askRecord: askLinuxRecord(LINUX_DOOR),
  recordKeptBack: linuxRecordKeptBack(LINUX_DOOR),
  refusal: ask(spawner, "/usr/bin/systemctl", ["--version"]).pipe(
    Effect.map((systemd) => linuxRefusal({ kind, processor, systemd })),
  ),
  identityProvenBy: kind === "linux" ? IDENTITY_RUN : undefined,
  version: textOf("/etc/os-release").pipe(
    Effect.map((text) => linuxVersion(text ?? "", processor)),
  ),
  account: posixAccount,
  folderNumber: Effect.fnUntraced(function* (path) {
    const stat = yield* statOf(path);
    // A new folder can get the number of a deleted one, but not its moment of birth.
    if (stat === undefined || stat.birthtimeNs <= 0n) return undefined;
    const file = `${stat.ino}-${stat.birthtimeNs}`;
    const drive = yield* attempt(() => NodeFS.statfsSync(path, { bigint: true }).type);
    if (drive !== undefined && BigInt.asUintN(32, drive) === BTRFS) {
      const volume = yield* btrfsVolume(spawner, path);
      return volume === undefined ? undefined : { volume, file };
    }
    const mounts = yield* textOf("/proc/self/mountinfo");
    if (mounts === undefined) return undefined;
    const device = deviceName(stat.dev);
    const mount = mounts.split("\n").find((line) => line.split(" ")[2] === device);
    const type = mount?.split(" - ")[1]?.split(" ")[0];
    if (type === undefined || !LINUX_ONE_NUMBER.has(type)) return undefined;
    const volume = yield* attempt(() => {
      // The mount's own source can be a name that is no file, like /dev/root.
      const drive = NodePath.basename(NodeFS.realpathSync(`/sys/dev/block/${device}`));
      const folder = "/dev/disk/by-uuid";
      return NodeFS.readdirSync(folder).find(
        (id) => NodePath.basename(NodeFS.realpathSync(`${folder}/${id}`)) === drive,
      );
    });
    return volume === undefined ? undefined : { volume, file };
  }),
  check: undefined,
});

/** The kernel says WSL also where a service lacks WSL's own variables. */
export const isWsl = Effect.map(textOf("/proc/sys/kernel/osrelease"), (release) =>
  (release ?? "").toLowerCase().includes("microsoft"),
);

/** The system T3 runs on, or undefined for one nobody has written an answer for. */
export const hostSystem = Effect.fn("ProtectedSystem.hostSystem")(function* (
  platform: NodeJS.Platform,
): Effect.fn.Return<ProtectedSystem | undefined, never, ChildProcessSpawner.ChildProcessSpawner> {
  const spawner = yield* ChildProcessSpawner.ChildProcessSpawner;
  const processor = yield* HostProcess.Architecture;
  switch (platform) {
    case "win32":
      return windows(spawner, processor);
    case "darwin":
      return mac(spawner, processor);
    case "linux":
      return linux(spawner, processor, (yield* isWsl) ? "wsl" : "linux");
    default:
      return undefined;
  }
});

/** A system in place of the real one, for tests only. */
export const ProtectedSystemForTests = Context.Reference<ProtectedSystem | undefined>(
  "t3/fork/protectedSystem/ProtectedSystemForTests",
  { defaultValue: () => undefined },
);
