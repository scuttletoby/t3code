// oxlint-disable effecttsgo/node-builtin-import -- the thin real process runner at the end starts commands with node:child_process.
// oxlint-disable effecttsgo/global-timers -- that runner sits outside any Effect runtime: its kill timer is cleared on exit, its pipe grace is unref-ed.
// Fork only (host tools, issue 885, design docs/fork/host-tools.md §9 and §9.1): named commands, stage 1. The core of
// `host_named` (no tool wiring yet). A person at the computer writes its named commands in its own file; an agent
// asks for one by name and gets its exit and the tail of its output. It never passes a program, an argument, a folder
// or a variable: those come from the file only, so a named command is exactly what the person wrote. That holds only as
// far as the computer guards the file and what it runs: until the guard service (design §3) an agent that runs there as
// the same user can edit both (a `make` command also runs whatever the folder's Makefile says).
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
// computer, with no shell (`shell: false`), in the command's own folder, killed at its timeout with what it started.
// The timeout does not reach a process that left the command's group (`setsid`), nor one still running after the
// command itself ended: that may be a service it was meant to start. T3 keeps the time, so when T3 stops mid-run nothing
// enforces the timeout any more: the command dies at its next output (its pipe is closed) or, if silent, runs on.
// It gets only a short list of variables from T3's environment (`HOST_NAMED_BASE_ENV`: the path, home, locale, temp
// folders and the SSH agent; never T3's own settings or provider keys) plus the command's own `env`. Its output
// (stdout and stderr as they came) is cut to the last 64 KB at a line start, and token shapes and every value of the
// command's own `env` (8 characters or more, as written or percent-encoded) are redacted from it; a value the command
// changes in another way, or prints in UTF-16, is not found. Frozen copies (§4.3 rule 4) need the guard's protected
// folder: a later part.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";

import { windowsSystem32Path } from "@t3tools/shared/windowsSystem";

import type { HostPlatform } from "./hostPath.ts";
import { type RedactSpan, redactSpans, tokenSpans } from "./hostRedact.ts";

/** §9: `host_run`'s output limit, the same for named commands. */
export const HOST_NAMED_OUTPUT_BYTES = 64 * 1024;
/** What is read for redaction: as much again before the part shown, so a secret the cut falls inside is still seen. */
export const HOST_NAMED_TAIL_BYTES = 2 * HOST_NAMED_OUTPUT_BYTES;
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
  /** `exitCode` and `signal` both null: the timeout's kill did not end it in time, so it may still run. */
  readonly exitCode: number | null;
  readonly signal: string | null;
  readonly timedOut: boolean;
  /** The last output bytes, stdout and stderr as they came. */
  readonly tail: Uint8Array;
  /** All output bytes, so the core knows whether the output is cut. */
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

/** The command's variables: its own, and the base ones it does not name itself (on Windows in any case). */
function commandEnv(
  platform: HostPlatform,
  env: Readonly<Record<string, string | undefined>>,
  own: Readonly<Record<string, string>>,
): Record<string, string> {
  const fold = (name: string) => (platform === "win32" ? name.toUpperCase() : name);
  const wanted = new Set(HOST_NAMED_BASE_ENV.map(fold));
  for (const name of Object.keys(own)) wanted.delete(fold(name));
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(env)) {
    if (value !== undefined && wanted.has(fold(key))) out[key] = value;
  }
  return { ...out, ...own };
}

const escapeRegExp = (value: string) => value.replaceAll(/[.*+?^${}()|[\]\\]/gu, "\\$&");

/** Where the text holds one of the values, as written (with either line end) or percent-encoded. */
function valueSpans(text: string, secrets: ReadonlyArray<string>): ReadonlyArray<RedactSpan> {
  const spans: RedactSpan[] = [];
  const forms = secrets.flatMap((secret) => {
    const value = secret.trim();
    return value.length < REDACT_MIN_CHARS ? [] : [value, encodeURIComponent(value.toWellFormed())];
  });
  for (const value of new Set(forms)) {
    const pattern = value.split(/\r?\n/u).map(escapeRegExp).join("\\r?\\n");
    for (const match of text.matchAll(new RegExp(pattern, "gu"))) {
      spans.push({ start: match.index, end: match.index + match[0].length });
    }
    // The output can stop inside a value (a kill): then its start is the end of the text.
    for (let length = value.length - 1; length >= REDACT_MIN_CHARS; length--) {
      if (!text.endsWith(value.slice(0, length))) continue;
      spans.push({ start: text.length - length, end: text.length });
      break;
    }
  }
  return spans;
}

/**
 * The output the agent sees: its last 64 KB, from a line start when cut (no half token or character), redacted. Values
 * and token shapes are both looked for in the raw text, the part before the cut included, so neither one's replacement
 * can hide the rest of the other.
 */
export function hostNamedOutput(
  tail: Uint8Array,
  totalBytes: number,
  secrets: ReadonlyArray<string>,
): { readonly output: string; readonly outputCut: boolean } {
  const outputCut = totalBytes > HOST_NAMED_OUTPUT_BYTES;
  let shownFrom = 0;
  if (outputCut) {
    const newline = tail.indexOf(0x0a, Math.max(0, tail.length - HOST_NAMED_OUTPUT_BYTES - 1));
    if (newline < 0 || newline === tail.length - 1) {
      return { output: "[the last line is longer than 64 KB: left out]\n", outputCut };
    }
    shownFrom = newline + 1;
  }
  const decoder = new TextDecoder();
  const before = decoder.decode(tail.subarray(0, shownFrom));
  const text = before + decoder.decode(tail.subarray(shownFrom));
  const spans = [...valueSpans(text, secrets), ...tokenSpans(text).spans];
  return { output: redactSpans(text, spans, before.length), outputCut };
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
      env: commandEnv(deps.platform, deps.env, command.env),
      timeoutMs: command.timeoutMs,
      tailBytes: HOST_NAMED_TAIL_BYTES,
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

/** How long to wait for the pipes to close after the process ended (a child can hold them), and for a kill to work. */
const END_GRACE_MS = 1000;

/**
 * Kills the command and what it started: its process group, on Windows its process tree. Best effort, and it never
 * throws: what the OS refuses to kill, the runner stops waiting for.
 */
function killTree(
  platform: HostPlatform,
  child: NodeChildProcess.ChildProcess,
  spawnChild: typeof NodeChildProcess.spawn,
): void {
  const killChild = () => {
    try {
      child.kill("SIGKILL");
    } catch {}
  };
  if (child.pid === undefined) return;
  try {
    if (platform !== "win32") {
      process.kill(-child.pid, "SIGKILL");
      return;
    }
    spawnChild(
      windowsSystem32Path(process.env, "taskkill.exe"),
      ["/PID", String(child.pid), "/T", "/F"],
      { stdio: "ignore", windowsHide: true },
    )
      .on("error", killChild)
      .on("exit", (code) => {
        if (code !== 0) killChild();
      });
  } catch {
    killChild();
  }
}

/**
 * The real runner: no shell, its own process group on Linux and macOS. The raw output chunks are kept as a ring of the
 * last `tailBytes` and joined at the end, so a secret split over two chunks is whole again before it is redacted.
 */
export function makeNodeHostNamedRunner(
  platform: HostPlatform,
  spawnChild: typeof NodeChildProcess.spawn = NodeChildProcess.spawn,
): HostNamedDeps["run"] {
  return (spawn) =>
    new Promise((resolve, reject) => {
      const child = spawnChild(spawn.program, [...spawn.args], {
        cwd: spawn.cwd,
        env: spawn.env,
        shell: false,
        windowsHide: true,
        detached: platform !== "win32",
        stdio: ["ignore", "pipe", "pipe"],
      });
      // First of all: without a listener this event ends T3. It also reports a refused kill, which the grace handles.
      child.on("error", (error: NodeJS.ErrnoException) => {
        if (child.pid !== undefined) return;
        // Node reports a missing folder as a missing program.
        const noFolder = error.code === "ENOENT" && !NodeFS.existsSync(spawn.cwd);
        reject(noFolder ? new Error(`its folder ${spawn.cwd} does not exist`) : error);
      });
      // Not started: the error event follows. Out of file handles, the child has no pipes either.
      if (child.pid === undefined) return;
      const chunks: Uint8Array[] = [];
      let kept = 0;
      let totalBytes = 0;
      for (const pipe of [child.stdout, child.stderr]) {
        pipe.on("error", () => {});
        pipe.on("data", (chunk: Uint8Array) => {
          totalBytes += chunk.length;
          chunks.push(chunk);
          kept += chunk.length;
          while (chunks.length > 1 && kept - chunks[0]!.length >= spawn.tailBytes) {
            kept -= chunks.shift()!.length;
          }
        });
      }
      let timedOut = false;
      const finish = () => {
        const all = Buffer.concat(chunks);
        resolve({
          exitCode: child.exitCode,
          signal: child.signalCode,
          timedOut,
          tail: all.subarray(Math.max(0, all.length - spawn.tailBytes)),
          totalBytes,
        });
      };
      const finishSoon = () => {
        setTimeout(() => {
          child.stdout.destroy();
          child.stderr.destroy();
          finish();
        }, END_GRACE_MS).unref();
      };
      const timer = setTimeout(() => {
        timedOut = true;
        killTree(platform, child, spawnChild);
        finishSoon();
      }, spawn.timeoutMs);
      child.once("exit", () => {
        clearTimeout(timer);
        finishSoon();
      });
      child.once("close", finish);
    });
}
