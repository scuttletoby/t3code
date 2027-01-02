// oxlint-disable effecttsgo/node-builtin-import -- a folder number on Windows needs all 64 bits, which Effect's stat rounds.
/**
 * Fork: what a protected project needs from the system it runs on, one answer per system behind one
 * shape: where the admin-only record lives, which folder this is whatever its name, which account T3
 * runs in, and (from the system part, built later) whether the folder is closed right now. An answer
 * nobody proved is not used: the machine then says "Not protected on this machine".
 */
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import type {
  ProtectedFolderNumber,
  ProtectedHostKind,
  ProtectedProjectsRecord,
  ProtectedReason,
} from "@t3tools/contracts";
import { managedPolicyPath } from "@t3tools/shared/managedPolicyFile";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import { ChildProcess, ChildProcessSpawner } from "effect/process";

/** What only the system part can measure, as it was at this check. */
export interface ProtectedCheckPassed {
  readonly closed: true;
  /** Somebody is signed in at a window of this computer. */
  readonly window: boolean;
  /** The file system of each protected folder's drive, by the folder's path in the record. */
  readonly drives: ReadonlyMap<string, string>;
}
export type ProtectedCheck =
  | ProtectedCheckPassed
  | { readonly closed: false; readonly reason: ProtectedReason };

export interface ProtectedSystem {
  readonly kind: ProtectedHostKind;
  /** The only place a record counts: administrators write it, everybody reads it. */
  readonly recordPath: string;
  /** The run that proved `account` and `folderNumber` on this system. Without one they are not used. */
  readonly identityProvenBy: string | undefined;
  /** The system's own name and version, as the proven list holds them. */
  readonly version: Effect.Effect<
    { readonly system: string; readonly version: string } | undefined
  >;
  /** The number of the account T3 runs in, and whether it can change the record itself. */
  readonly account: Effect.Effect<
    { readonly number: string; readonly allPowerful: boolean } | undefined
  >;
  readonly folderNumber: (path: string) => Effect.Effect<ProtectedFolderNumber | undefined>;
  /** One fresh look at the system's own rights. Undefined until this system's part is built. */
  readonly check: ((record: ProtectedProjectsRecord) => Effect.Effect<ProtectedCheck>) | undefined;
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

type Spawner = ChildProcessSpawner.ChildProcessSpawner["Service"];

/** A system program's output, by its full path: an earlier PATH entry must not answer. */
const ask = (spawner: Spawner, command: string, args: ReadonlyArray<string>) =>
  spawner.string(ChildProcess.make(command, args, { stdin: "ignore", stderr: "ignore" })).pipe(
    Effect.timeout("10 seconds"),
    Effect.orElseSucceed(() => ""),
  );

const attempt = <A>(read: () => A): Effect.Effect<A | undefined> =>
  Effect.try({ try: read, catch: () => undefined }).pipe(Effect.orElseSucceed(() => undefined));

const statOf = (path: string) => attempt(() => NodeFS.statSync(path, { bigint: true }));
const textOf = (path: string) => attempt(() => NodeFS.readFileSync(path, "utf8"));

const posixAccount = attempt(() => {
  const id = process.geteuid?.();
  return id === undefined ? undefined : { number: String(id), allPowerful: id === 0 };
});

const windows = (spawner: Spawner): ProtectedSystem => {
  // "Windows Server 2025 Datacenter", "Windows 11 Pro".
  const system = NodeOS.version();
  return {
    kind: /\bserver\b/i.test(system) ? "windows-server" : "windows-pc",
    recordPath: managedPolicyPath("win32"),
    identityProvenBy: IDENTITY_RUN,
    version: Effect.succeed({ system, version: NodeOS.release() }),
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

const mac = (spawner: Spawner): ProtectedSystem => ({
  kind: "mac",
  recordPath: managedPolicyPath("darwin"),
  identityProvenBy: undefined,
  version: ask(spawner, "/usr/bin/sw_vers", ["-productVersion"]).pipe(
    Effect.map((version) =>
      version.trim() === "" ? undefined : { system: "macOS", version: version.trim() },
    ),
  ),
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

/** Where one number means one folder. On btrfs each subvolume starts again at the same number. */
const LINUX_ONE_NUMBER = new Set(["ext2", "ext3", "ext4", "xfs"]);

const linux = (kind: "linux" | "wsl"): ProtectedSystem => ({
  kind,
  recordPath: managedPolicyPath("linux"),
  identityProvenBy: kind === "linux" ? IDENTITY_RUN : undefined,
  version: textOf("/etc/os-release").pipe(
    Effect.map((text) => {
      const field = (name: string) =>
        new RegExp(`^${name}="?([^"\\n]*)"?$`, "m").exec(text ?? "")?.[1];
      const system = field("NAME");
      const version = field("VERSION_ID");
      return system && version ? { system, version } : undefined;
    }),
  ),
  account: posixAccount,
  folderNumber: Effect.fnUntraced(function* (path) {
    const stat = yield* statOf(path);
    const mounts = yield* textOf("/proc/self/mountinfo");
    if (stat === undefined || mounts === undefined) return undefined;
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
    if (volume === undefined || stat.birthtimeNs <= 0n) return undefined;
    // A new folder can get the number of a deleted one, but not its moment of birth.
    return { volume, file: `${stat.ino}-${stat.birthtimeNs}` };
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
  switch (platform) {
    case "win32":
      return windows(spawner);
    case "darwin":
      return mac(spawner);
    case "linux":
      return linux((yield* isWsl) ? "wsl" : "linux");
    default:
      return undefined;
  }
});

/** A system in place of the real one, for tests only. */
export const ProtectedSystemForTests = Context.Reference<ProtectedSystem | undefined>(
  "t3/fork/protectedSystem/ProtectedSystemForTests",
  { defaultValue: () => undefined },
);
