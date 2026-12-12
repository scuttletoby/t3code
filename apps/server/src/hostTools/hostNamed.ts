// @effect-diagnostics nodeBuiltinImport:off - the thin real process runner at the end starts commands with node:child_process.
// @effect-diagnostics globalTimers:off - that runner sits outside any Effect runtime: its kill timer is cleared on exit, its pipe grace is unref-ed.
// Fork only (host tools, issue 885, design docs/fork/host-tools.md §9 and §9.1): named commands, stage 1. The core of
// `host_named` (no tool wiring yet). A person at the computer writes its named commands in its own file; an agent
// asks for one by name and gets its exit and the tail of its output. It never passes a program, an argument, a folder
// or a variable: those come from the file only, so a named command is exactly what the person wrote.
//
// The file (`host-tools/named-commands.json`, beside the read policy in the computer's T3 state folder; a person at
// the computer writes it, no tool does) is one object, name to command:
//
//   { "deploy-site": { "program": "/usr/bin/make", "args": ["deploy"], "cwd": "/home/me/site",
//                      "timeoutSeconds": 300, "env": { "DEPLOY_TOKEN": "..." }, "description": "..." } }
//
// Fail closed, as the read policy: a file that cannot be read, is not one object, has an unknown key, a name or path
// that does not fit, or a bad value refuses every name, with the reason. No file means named commands are off there.
//
// How it runs (stage 1, before the guard service and the agent account of design §3): as the user T3 runs as on the
// computer, with no shell (`shell: false`), in the command's own folder, killed with its process group at its timeout.
// It gets only a short list of variables from T3's environment (`HOST_NAMED_BASE_ENV`: the path, home, locale, temp
// folders and the SSH agent; never T3's own settings or provider keys) plus the command's own `env`. Its output
// (stdout and stderr as they came) is cut to the last 64 KB at a line start, and token shapes and every value of the
// command's own `env` are redacted from it. Frozen copies (§4.3 rule 4) need the guard's protected folder: a later part.
import * as NodeChildProcess from "node:child_process";

import type { HostPlatform } from "./hostPath.ts";

/** §9: `host_run`'s output limit, the same for named commands. */
export const HOST_NAMED_OUTPUT_BYTES = 64 * 1024;
const DEFAULT_TIMEOUT_SECONDS = 60;
const MAX_TIMEOUT_SECONDS = 60 * 60;
/** An `env` value shorter than this is not redacted from the output (it would blank ordinary words). */
const REDACT_MIN_CHARS = 8;

/**
 * The variables a named command gets from T3's environment; everything else there (T3's own settings, provider keys)
 * stays out. A command that needs more names it in its own `env`. Windows names are matched without case.
 */
const HOST_NAMED_BASE_ENV: ReadonlyArray<string> = [
  "PATH",
  "HOME",
  "USER",
  "LOGNAME",
  "SHELL",
  "LANG",
  "LC_ALL",
  "LC_CTYPE",
  "TZ",
  "TMPDIR",
  "SSH_AUTH_SOCK",
  // Windows: what programs expect to find there.
  "SystemRoot",
  "SystemDrive",
  "windir",
  "ComSpec",
  "PATHEXT",
  "USERNAME",
  "USERPROFILE",
  "HOMEDRIVE",
  "HOMEPATH",
  "APPDATA",
  "LOCALAPPDATA",
  "ProgramData",
  "ProgramFiles",
  "TEMP",
  "TMP",
];

export interface HostNamedCommand {
  readonly program: string;
  readonly args: ReadonlyArray<string>;
  readonly cwd: string;
  readonly timeoutMs: number;
  readonly env: Readonly<Record<string, string>>;
  readonly description: string | undefined;
}

export type HostNamedCommandsRead =
  | { readonly ok: true; readonly commands: ReadonlyMap<string, HostNamedCommand> }
  | { readonly ok: false; readonly reason: string };

/** What the runner starts: everything comes from the file and the base environment, nothing from the caller. */
export interface HostNamedSpawn {
  readonly program: string;
  readonly args: ReadonlyArray<string>;
  readonly cwd: string;
  readonly env: Readonly<Record<string, string>>;
  readonly timeoutMs: number;
  /** Keep at most this many of the last output bytes. */
  readonly tailBytes: number;
}

export interface HostNamedExit {
  readonly exitCode: number | null;
  readonly signal: string | null;
  readonly timedOut: boolean;
  /** The last output bytes, stdout and stderr as they came. */
  readonly tail: Uint8Array;
  /** All output bytes, so the core knows whether the tail was cut. */
  readonly totalBytes: number;
}

export interface HostNamedDeps {
  readonly platform: HostPlatform;
  /** The file's text; `undefined` when there is no file. Any other read error throws. */
  readonly readCommands: () => Promise<string | undefined>;
  /** T3's own environment; only `HOST_NAMED_BASE_ENV` reaches the command. */
  readonly env: Readonly<Record<string, string | undefined>>;
  /** Starts the command; rejects when it cannot start (a missing program or folder). */
  readonly run: (spawn: HostNamedSpawn) => Promise<HostNamedExit>;
}

export type HostNamedResult =
  | {
      readonly ok: true;
      readonly name: string;
      readonly exitCode: number | null;
      readonly signal: string | null;
      readonly timedOut: boolean;
      readonly output: string;
      /** The output was longer than 64 KB: `output` is its end, from a line start. */
      readonly outputCut: boolean;
    }
  | {
      readonly ok: false;
      /** off: no file. policy: the file cannot be used. unknown: no such name. start: it did not start. */
      readonly kind: "off" | "policy" | "unknown" | "start";
      readonly reason: string;
    };

const NAME = /^[a-z0-9][a-z0-9._-]{0,63}$/u;
const ENV_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/u;
const ENTRY_KEYS = new Set(["program", "args", "cwd", "timeoutSeconds", "env", "description"]);

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const isAbsoluteOn = (platform: HostPlatform, path: string): boolean =>
  platform === "win32"
    ? // A drive path or a UNC share; `\x` alone is relative to the current drive.
      /^[A-Za-z]:[\\/]/u.test(path) || /^\\\\[^\\/]+[\\/][^\\/]+/u.test(path)
    : path.startsWith("/");

const isText = (value: unknown): value is string =>
  typeof value === "string" && value.length > 0 && !value.includes("\0");

function readEntry(
  platform: HostPlatform,
  name: string,
  entry: unknown,
): HostNamedCommand | string {
  if (!isRecord(entry)) return `"${name}" is not an object`;
  for (const key of Object.keys(entry)) {
    if (!ENTRY_KEYS.has(key)) return `"${name}" has an unknown key "${key}"`;
  }
  const { program, args = [], cwd, timeoutSeconds = DEFAULT_TIMEOUT_SECONDS, env = {} } = entry;
  if (!isText(program) || !isAbsoluteOn(platform, program)) {
    return `"${name}": program must be an absolute path`;
  }
  // Node starts a .bat or .cmd file only through a shell, which named commands never use.
  if (platform === "win32" && /\.(?:bat|cmd)$/iu.test(program)) {
    return `"${name}": a .bat or .cmd file needs cmd.exe: name cmd.exe as the program with "/d", "/c" and the file`;
  }
  if (
    !Array.isArray(args) ||
    !args.every((arg) => typeof arg === "string" && !arg.includes("\0"))
  ) {
    return `"${name}": args must be a list of strings`;
  }
  if (!isText(cwd) || !isAbsoluteOn(platform, cwd)) {
    return `"${name}": cwd must be an absolute path`;
  }
  if (
    typeof timeoutSeconds !== "number" ||
    !Number.isInteger(timeoutSeconds) ||
    timeoutSeconds < 1 ||
    timeoutSeconds > MAX_TIMEOUT_SECONDS
  ) {
    return `"${name}": timeoutSeconds must be a whole number from 1 to ${MAX_TIMEOUT_SECONDS}`;
  }
  if (!isRecord(env)) return `"${name}": env must be an object`;
  for (const [key, value] of Object.entries(env)) {
    if (!ENV_NAME.test(key) || typeof value !== "string" || value.includes("\0")) {
      return `"${name}": env "${key}" must be a variable name with a string value`;
    }
  }
  const description = entry.description;
  if (description !== undefined && typeof description !== "string") {
    return `"${name}": description must be a string`;
  }
  return {
    program,
    args: args as ReadonlyArray<string>,
    cwd,
    timeoutMs: timeoutSeconds * 1000,
    env: env as Record<string, string>,
    description,
  };
}

/** The file's text as named commands, or why it cannot be used (then every name is refused). */
export function parseHostNamedCommands(
  platform: HostPlatform,
  text: string,
): HostNamedCommandsRead {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return { ok: false, reason: "it is not JSON" };
  }
  if (!isRecord(value)) return { ok: false, reason: "it is not one object of named commands" };
  const commands = new Map<string, HostNamedCommand>();
  for (const [name, entry] of Object.entries(value)) {
    if (!NAME.test(name)) {
      return {
        ok: false,
        reason: `"${name}" is not a name (a-z, 0-9, ".", "_", "-", at most 64)`,
      };
    }
    const command = readEntry(platform, name, entry);
    if (typeof command === "string") return { ok: false, reason: command };
    commands.set(name, command);
  }
  return { ok: true, commands };
}

function baseEnv(
  platform: HostPlatform,
  env: Readonly<Record<string, string | undefined>>,
): Record<string, string> {
  const wanted = new Map(
    HOST_NAMED_BASE_ENV.map((name) => [platform === "win32" ? name.toUpperCase() : name, name]),
  );
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(env)) {
    if (value === undefined) continue;
    if (wanted.has(platform === "win32" ? key.toUpperCase() : key)) out[key] = value;
  }
  return out;
}

const escapeRegExp = (value: string) => value.replaceAll(/[.*+?^${}()|[\]\\]/gu, "\\$&");

/** Token shapes (design §4.3 rule 2): provider and forge keys, JWTs, bearer values, a URL's user part, private keys. */
const TOKEN_SHAPES: ReadonlyArray<RegExp> = [
  /\b(?:sk-|sk_live_|pk_live_|rk_live_|gh[pousr]_|github_pat_|glpat-|xox[abprs]-|xapp-|npm_|hf_|AIza|AKIA|ASIA)[A-Za-z0-9_-]{8,}/gu,
  /\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/gu,
  /\b(Bearer\s+)[A-Za-z0-9._~+/-]{16,}=*/giu,
  /\b([a-z][a-z0-9+.-]*:\/\/)[^\s/@]+@/giu,
  // A block cut by the end of the output is redacted to the end.
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)/gu,
];

/** The output the agent sees: from a line start when cut (no half token or character), redacted. */
export function hostNamedOutput(
  tail: Uint8Array,
  totalBytes: number,
  secrets: ReadonlyArray<string>,
): { readonly output: string; readonly outputCut: boolean } {
  const outputCut = totalBytes > tail.length;
  let text = new TextDecoder().decode(tail);
  if (outputCut) {
    const lineStart = text.indexOf("\n");
    text = lineStart < 0 ? "" : text.slice(lineStart + 1);
  }
  for (const shape of TOKEN_SHAPES) {
    text = text.replace(shape, (_match, keep?: string) =>
      typeof keep === "string" ? `${keep}[redacted]` : "[redacted]",
    );
  }
  // Longest first, so a value that holds another is not left half shown.
  const values = [...new Set(secrets.filter((value) => value.length >= REDACT_MIN_CHARS))].sort(
    (a, b) => b.length - a.length,
  );
  for (const value of values)
    text = text.replace(new RegExp(escapeRegExp(value), "gu"), "[redacted]");
  return { output: text, outputCut };
}

/** Runs one named command from the computer's file. The caller gives only the name. */
export async function hostNamedRun(name: string, deps: HostNamedDeps): Promise<HostNamedResult> {
  let text: string | undefined;
  try {
    text = await deps.readCommands();
  } catch (error) {
    return {
      ok: false,
      kind: "policy",
      reason: `named commands file cannot be read: ${String(error)}`,
    };
  }
  if (text === undefined) {
    return { ok: false, kind: "off", reason: "this computer has no named commands file" };
  }
  const read = parseHostNamedCommands(deps.platform, text);
  if (!read.ok) {
    return { ok: false, kind: "policy", reason: `named commands file: ${read.reason}` };
  }
  const command = read.commands.get(name);
  if (command === undefined) {
    const names = [...read.commands.keys()];
    return {
      ok: false,
      kind: "unknown",
      reason: `no named command "${name}"; this computer has ${names.length === 0 ? "none" : names.join(", ")}`,
    };
  }
  let exit: HostNamedExit;
  try {
    exit = await deps.run({
      program: command.program,
      args: command.args,
      cwd: command.cwd,
      env: { ...baseEnv(deps.platform, deps.env), ...command.env },
      timeoutMs: command.timeoutMs,
      tailBytes: HOST_NAMED_OUTPUT_BYTES,
    });
  } catch (error) {
    return {
      ok: false,
      kind: "start",
      reason: `"${name}" did not start: ${error instanceof Error ? error.message : String(error)}`,
    };
  }
  return {
    ok: true,
    name,
    exitCode: exit.exitCode,
    signal: exit.signal,
    timedOut: exit.timedOut,
    ...hostNamedOutput(exit.tail, exit.totalBytes, Object.values(command.env)),
  };
}

/** After the process ended, how long its pipes may stay open (a child it left holding them) before they are closed. */
const PIPE_GRACE_MS = 1000;

/**
 * The real runner: no shell, its own process group on Linux and macOS, so the timeout kills what it started too (on
 * Windows only the process itself for now). Output is kept as a ring of the last `tailBytes`.
 */
export function makeNodeHostNamedRunner(platform: HostPlatform): HostNamedDeps["run"] {
  return (spawn) =>
    new Promise((resolve, reject) => {
      const child = NodeChildProcess.spawn(spawn.program, [...spawn.args], {
        cwd: spawn.cwd,
        env: spawn.env,
        shell: false,
        windowsHide: true,
        detached: platform !== "win32",
        stdio: ["ignore", "pipe", "pipe"],
      });
      const chunks: Uint8Array[] = [];
      let kept = 0;
      let totalBytes = 0;
      const keep = (chunk: Uint8Array) => {
        totalBytes += chunk.length;
        chunks.push(chunk);
        kept += chunk.length;
        while (chunks.length > 1 && kept - chunks[0]!.length >= spawn.tailBytes) {
          kept -= chunks.shift()!.length;
        }
      };
      child.stdout.on("data", keep);
      child.stderr.on("data", keep);
      let timedOut = false;
      const kill = () => {
        try {
          if (platform !== "win32" && child.pid !== undefined) process.kill(-child.pid, "SIGKILL");
          else child.kill("SIGKILL");
        } catch {
          child.kill("SIGKILL");
        }
      };
      const timer = setTimeout(() => {
        timedOut = true;
        kill();
      }, spawn.timeoutMs);
      let settled = false;
      const finish = (exitCode: number | null, signal: NodeJS.Signals | null) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        const all = Buffer.concat(chunks);
        resolve({
          exitCode,
          signal,
          timedOut,
          tail: all.subarray(Math.max(0, all.length - spawn.tailBytes)),
          totalBytes,
        });
      };
      child.once("error", (error) => {
        if (child.pid !== undefined) return;
        settled = true;
        clearTimeout(timer);
        reject(error);
      });
      child.once("close", finish);
      child.once("exit", (exitCode, signal) => {
        setTimeout(() => {
          child.stdout.destroy();
          child.stderr.destroy();
          finish(exitCode, signal);
        }, PIPE_GRACE_MS).unref();
      });
    });
}
