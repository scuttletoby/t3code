/**
 * Fork: where the wall around a protected project was measured, and by which run. Not on this list
 * means "Not protected on this machine", also for a newer version of a system that is on it. Being on
 * it offers nothing by itself: the system part, its check and the signed-in tests come on top.
 */
import type { ProtectedHostKind, ProtectedReason } from "@t3tools/contracts";

import type { HostVersion, ProtectedCheckPassed, ProtectedWall } from "./protectedSystem.ts";

export interface ProvenHost {
  readonly kind: ProtectedHostKind;
  /** As the system names itself (`ProtectedSystem.version`). */
  readonly system: string;
  readonly version: string;
  readonly processor: string;
  /** What has to keep Free time out there: where the account alone leaked, it is not enough. */
  readonly wall: ProtectedWall;
  /** With somebody at a window of the computer, without, or both. */
  readonly window: ReadonlyArray<"with" | "without">;
  readonly drives: ReadonlyArray<string>;
  /** Provider drivers that did real work inside the wall there. */
  readonly providers: ReadonlyArray<string>;
  /** The runs that proved exactly this entry. A test fails for an entry without one. */
  readonly provenBy: ReadonlyArray<string>;
}

const RUN = "https://github.com/scuttletoby/t3code/actions/runs";

/**
 * Held too, but not listed: Server 2022, Debian, Fedora, Arch, AlmaLinux, openSUSE and Ubuntu 22.04,
 * where no agent was run inside the wall. Nothing was measured with a person at the window.
 */
export const PROVEN_HOSTS: ReadonlyArray<ProvenHost> = [
  {
    kind: "windows-server",
    system: "Windows Server 2025 Datacenter",
    version: "10.0.26100",
    processor: "x64",
    window: ["without"],
    wall: "account",
    drives: ["NTFS", "ReFS"],
    providers: ["claudeAgent", "codex"],
    provenBy: [`${RUN}/53234587757`, `${RUN}/53233226414`, `${RUN}/53233908070`],
  },
  {
    kind: "windows-pc",
    system: "Windows 11 Enterprise",
    version: "10.0.26200",
    processor: "arm64",
    window: ["without"],
    wall: "account",
    drives: ["NTFS", "ReFS"],
    providers: ["claudeAgent", "codex"],
    provenBy: [`${RUN}/53234587757`, `${RUN}/53233226414`],
  },
  ...["15.8.3", "26.7.3"].map((version): ProvenHost => ({
    kind: "mac",
    system: "macOS",
    version,
    processor: "arm64",
    window: ["without"],
    wall: "account",
    drives: ["APFS"],
    providers: ["claudeAgent", "codex"],
    provenBy: [`${RUN}/53239960710`, `${RUN}/53234866651`],
  })),
  ...["24.04", "26.04"].map((version): ProvenHost => ({
    kind: "linux",
    system: "Ubuntu",
    version,
    processor: "x64",
    window: ["without"],
    wall: "account and unit",
    drives: ["ext4"],
    providers: ["claudeAgent", "codex"],
    provenBy: [`${RUN}/53242284268`, `${RUN}/53239030762`],
  })),
];

/** As a person says it, after "on". */
const PROCESSOR_NAMES: Readonly<Record<string, string>> = {
  x64: "an Intel or AMD processor",
  arm64: "an ARM processor",
};
const PROVIDER_NAMES: Readonly<Record<string, string>> = { claudeAgent: "Claude", codex: "Codex" };
const named = (providers: ReadonlyArray<string>) =>
  providers.map((driver) => PROVIDER_NAMES[driver] ?? driver).join(" or ");

/** The entries for this system and version, or why there is none. Asked once, at the start. */
export const provenHost = (
  proven: ReadonlyArray<ProvenHost>,
  kind: ProtectedHostKind,
  host: HostVersion,
): ReadonlyArray<ProvenHost> | ProtectedReason => {
  const system = proven.filter((entry) => entry.kind === kind && entry.system === host.system);
  if (system.length === 0) return { key: "system-not-proven", blanks: { system: host.system } };
  const sameProcessor = system.filter((entry) => entry.processor === host.processor);
  if (sameProcessor.length === 0) {
    const processor = PROCESSOR_NAMES[host.processor] ?? host.processor;
    return { key: "system-not-proven", blanks: { system: `${host.system} with ${processor}` } };
  }
  // A system that is always the newest (Arch) names no version: nobody can tell what was tested.
  if (host.version === undefined) {
    return {
      key: "system-not-proven",
      blanks: { system: `${host.system}, which names no version,` },
    };
  }
  const version = sameProcessor.filter((entry) => entry.version === host.version);
  return version.length > 0
    ? version
    : {
        key: "version-not-proven",
        blanks: {
          system: `${host.system} ${host.version}`,
          tested: sameProcessor.map((entry) => entry.version).join(", "),
        },
      };
};

/** Why this project's drive, wall, window or provider is not proven there. Asked before every start. */
export const unprovenUse = (
  entries: ReadonlyArray<ProvenHost>,
  use: { readonly check: ProtectedCheckPassed; readonly folder: string; readonly driver: string },
): ProtectedReason | undefined => {
  const window = use.check.window ? "with" : "without";
  const sameWindow = entries.filter((entry) => entry.window.includes(window));
  const [first] = entries;
  if (sameWindow.length === 0) {
    const where = use.check.window ? "with somebody signed in at it" : "without a window";
    return { key: "system-not-proven", blanks: { system: `${first?.system ?? "this"} ${where}` } };
  }
  const held = sameWindow.filter((entry) => entry.wall === use.check.wall);
  if (held.length === 0) {
    return { key: "wall-missing", blanks: { system: first?.system ?? "this system" } };
  }
  const format = use.check.drives.get(use.folder);
  const sameDrive = held.filter((entry) => format !== undefined && entry.drives.includes(format));
  if (sameDrive.length === 0) {
    const formats = [...new Set(held.flatMap((entry) => entry.drives))].join(" or ");
    return {
      key: "drive-cannot-hold",
      blanks: { drive: use.folder, format: format ?? "unknown", formats },
    };
  }
  return sameDrive.some((entry) => entry.providers.includes(use.driver))
    ? undefined
    : {
        key: "provider-not-proven",
        blanks: {
          provider: PROVIDER_NAMES[use.driver] ?? use.driver,
          providers: named([...new Set(sameDrive.flatMap((entry) => entry.providers))]),
        },
      };
};
