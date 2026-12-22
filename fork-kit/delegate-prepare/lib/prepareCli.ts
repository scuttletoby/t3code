// oxlint-disable effecttsgo/node-builtin-import -- a plain node script, outside the Effect runtime.
/**
 * `t3-prepare` (bin/t3-prepare). Summary on stdout, progress on stderr. Exit 0 prepared or no
 * config, 1 failed, 2 bad arguments. docs/fork/delegate-prepare.md.
 */
import * as NodePath from "node:path";

import { type PrepareOptions, runPrepare } from "./delegatePrepare.ts";

export interface PrepareArgs {
  readonly options: PrepareOptions;
  readonly json: boolean;
}

/** Throws on a bad argument (the CLI's exit 2). `--paths` takes every argument up to the next flag. */
export function parsePrepareArgs(argv: ReadonlyArray<string>, cwd: string): PrepareArgs {
  let dir = cwd;
  let clone: string | undefined;
  let branch: string | undefined;
  let base: string | undefined;
  let json = false;
  const paths: Array<string> = [];
  for (let index = 0; index < argv.length; index++) {
    const arg = argv[index]!;
    const value = () => {
      const next = argv[++index];
      if (next === undefined || next.startsWith("--")) throw new Error(`${arg} needs a value`);
      return next;
    };
    if (arg === "--dir") dir = NodePath.resolve(cwd, value());
    else if (arg === "--clone") clone = value();
    else if (arg === "--branch") branch = value();
    else if (arg === "--base") base = value();
    else if (arg === "--json") json = true;
    else if (arg === "--paths") {
      while (argv[index + 1] !== undefined && !argv[index + 1]!.startsWith("--")) {
        paths.push(argv[++index]!);
      }
    } else throw new Error(`unknown argument ${arg}`);
  }
  return {
    json,
    options: {
      dir,
      paths,
      ...(clone === undefined ? {} : { clone }),
      ...(branch === undefined ? {} : { branch }),
      ...(base === undefined ? {} : { base }),
    },
  };
}

export const USAGE =
  "t3-prepare [--dir <checkout>] [--clone <url>] [--branch <name>] [--base <ref>] [--json] [--paths <file>...]\n";

/** The command: its exit code. */
export async function main(argv: ReadonlyArray<string>, cwd: string): Promise<number> {
  if (argv.includes("--help")) {
    process.stdout.write(USAGE);
    return 0;
  }
  let args: PrepareArgs;
  try {
    args = parsePrepareArgs(argv, cwd);
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n${USAGE}`);
    return 2;
  }
  const outcome = await runPrepare({
    ...args.options,
    stopOnSignals: true,
    log: (text) => process.stderr.write(text),
  });
  process.stdout.write(args.json ? `${JSON.stringify(outcome.result, null, 2)}\n` : outcome.text);
  return outcome.exitCode;
}
