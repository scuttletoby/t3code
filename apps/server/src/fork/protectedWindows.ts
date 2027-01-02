/**
 * Fork: the Windows system part of protected projects, for a PC and for a server without a window.
 * All of it is one PowerShell program (protectedWindows/program.ps1), which also runs by itself
 * in an administrator's PowerShell. This file only starts it and reads its one line of JSON.
 */
import { managedPolicyPath } from "@t3tools/shared/managedPolicyFile";
import * as Digest from "effect/crypto/Digest";
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";

import * as ProcessRunner from "../processRunner.ts";
import type { ProtectedPart, ProtectedPartRefusal, ProtectedPartWanted } from "./protectedPart.ts";

type Action = "setup" | "check" | "repair" | "stop" | "allow" | "undo";

const OWN_FOLDER = "C:\\Program Files\\T3Code\\protected";
const POWERSHELL = "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe";
/** The exit code of the outer window when the person says no to Windows' question. */
const DECLINED = 223;

const Refusal = Schema.Struct({
  closed: Schema.Literal(false),
  reason: Schema.optionalKey(
    Schema.Struct({
      key: Schema.String,
      blanks: Schema.optionalKey(Schema.Record(Schema.String, Schema.String)),
    }),
  ),
  notPossible: Schema.optionalKey(Schema.String),
  error: Schema.optionalKey(Schema.String),
  detail: Schema.optionalKey(Schema.String),
});
const Closed = Schema.Struct({
  closed: Schema.Literal(true),
  window: Schema.Boolean,
  drives: Schema.Record(Schema.String, Schema.String),
  freeTime: Schema.Literals(["ready", "stopped"]),
});
const answers = {
  check: Schema.Union([Closed, Refusal]),
  setup: Schema.Union([
    Schema.Struct({ done: Schema.Literal(true), check: Closed }),
    Schema.Struct({
      done: Schema.Literal(false),
      questions: Schema.Struct({
        links: Schema.Array(Schema.Struct({ link: Schema.String, target: Schema.String })),
        oldCopies: Schema.Number,
      }),
    }),
    Refusal,
  ]),
  stop: Schema.Union([Schema.Struct({ stopped: Schema.Literal(true) }), Refusal]),
  undo: Schema.Union([
    Schema.Struct({
      undone: Schema.Literal(true),
      left: Schema.Array(Schema.String),
      atNextStart: Schema.Boolean,
    }),
    Refusal,
  ]),
};
const State = Schema.fromJsonString(Schema.Struct({ phase: Schema.String }));

const broken = (error: string): ProtectedPartRefusal => ({ closed: false, error });

const utf16 = (text: string) => Buffer.from(text, "utf16le").toString("base64");
const utf8 = (text: string) => Buffer.from(text, "utf8").toString("base64");

/**
 * What runs as administrator: it reads the program once, compares it with what T3 wrote, and runs
 * those very letters. Between the question and the start nobody can put another program there.
 */
export const administratorText = (input: {
  readonly file: string;
  readonly sha256: string;
  readonly action: Action;
  readonly wanted: string;
  readonly reply: string;
}) =>
  [
    "$ErrorActionPreference='Stop'",
    `$b=[IO.File]::ReadAllBytes([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('${utf8(input.file)}')))`,
    "$h=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($b)).Replace('-','').ToLower()",
    `if($h -ne '${input.sha256}'){exit 9}`,
    "$global:T3Program=[Text.Encoding]::UTF8.GetString($b)",
    `$w=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('${utf8(input.wanted)}'))`,
    `& ([scriptblock]::Create($global:T3Program)) -Action ${input.action} -InputText $w -Reply ${input.reply}`,
  ].join(";");

/** Windows' own question, once. The inner text comes in a variable: it is longer than this line. */
const ASK = [
  `try{$p=Start-Process -FilePath '${POWERSHELL}' -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-EncodedCommand',$env:T3_PROTECTED_TEXT}`,
  `catch{if($_.Exception.InnerException.NativeErrorCode -eq 1223 -or $_.Exception.NativeErrorCode -eq 1223){exit ${DECLINED}};throw}`,
  "exit $p.ExitCode",
].join("");

/**
 * `folder`: a private folder of T3 where the program is written before it starts. `program`: the text
 * of protectedWindows/program.ps1, from the source or from the bundle; the part that first calls this
 * puts it in the bundle.
 */
export const makeWindowsPart = Effect.fn("protectedWindows.make")(function* (input: {
  readonly folder: string;
  readonly program: string;
}) {
  const { folder, program } = input;
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const digester = yield* Digest.Digest;
  const random = yield* SecureRandom.SecureRandom;
  const runner = yield* ProcessRunner.ProcessRunner;

  const hex = (bytes: Uint8Array) => Buffer.from(bytes).toString("hex");
  // Written at each use: an older T3, or a stopped write, may have left another text there.
  const place = Effect.gen(function* () {
    const bytes = new TextEncoder().encode(program);
    const sha256 = hex(yield* digester.digest(Digest.sha256, bytes));
    const file = path.join(folder, `protected-${sha256.slice(0, 16)}.ps1`);
    const there = yield* fs.readFile(file).pipe(Effect.option);
    if (
      Option.isNone(there) ||
      hex(yield* digester.digest(Digest.sha256, there.value)) !== sha256
    ) {
      yield* fs.makeDirectory(folder, { recursive: true });
      const next = `${file}.${hex(yield* random.randomBytes(8))}.tmp`;
      yield* fs.writeFile(next, bytes);
      yield* fs.rename(next, file);
    }
    return { file, sha256 };
  });

  const read = <A>(schema: Schema.Decoder<A>, text: string) =>
    Schema.decodeEffect(Schema.fromJsonString(schema))(text.trim().split(/\r?\n/).at(-1) ?? "");

  // The person's own side: no administrator, no question.
  const ask = Effect.fn("protectedWindows.ask")(
    function* <A>(action: Action, schema: Schema.Decoder<A>) {
      const { file } = yield* place;
      const out = yield* runner.run({
        command: POWERSHELL,
        args: [
          ..."-NoProfile -NonInteractive -ExecutionPolicy Bypass -File".split(" "),
          file,
          "-Action",
          action,
        ],
        timeout: "5 minutes",
      });
      return yield* read(schema, out.stdout);
    },
    Effect.catch((error) => Effect.succeed(broken(String(error)))),
  );

  const asAdministrator = Effect.fn("protectedWindows.asAdministrator")(
    function* <A>(
      action: Action,
      schema: Schema.Decoder<A>,
      wanted: string,
      silent: Readonly<Record<number, A>> = {},
    ) {
      const { file, sha256 } = yield* place;
      const reply = hex(yield* random.randomBytes(16));
      const text = administratorText({ file, sha256, action, wanted, reply });
      const out = yield* runner.run({
        command: POWERSHELL,
        args: ["-NoProfile", "-NonInteractive", "-Command", ASK],
        env: { ...process.env, T3_PROTECTED_TEXT: utf16(text) },
        timeout: "60 minutes",
      });
      if (out.code === DECLINED) return { closed: false, declined: true } as const;
      const known = out.code === null ? undefined : silent[out.code];
      if (known !== undefined) return known;
      return yield* read(schema, yield* fs.readFileString(`${OWN_FOLDER}\\reply-${reply}.json`));
    },
    Effect.catch((error) => Effect.succeed(broken(String(error)))),
  );

  return {
    recordPath: managedPolicyPath("win32"),
    state: fs.exists(`${OWN_FOLDER}\\state.json`).pipe(
      Effect.flatMap((there) =>
        there
          ? fs.readFileString(`${OWN_FOLDER}\\state.json`).pipe(
              Effect.flatMap(Schema.decodeUnknownEffect(State)),
              Effect.map(({ phase }) =>
                phase === "done" ? ("set-up" as const) : ("unfinished" as const),
              ),
              // A damaged state is not a finished one; one that may not be read is not ours to judge.
              Effect.catchTags({ SchemaError: () => Effect.succeed("unfinished" as const) }),
            )
          : Effect.succeed("none" as const),
      ),
      Effect.orElseSucceed(() => "unknown" as const),
    ),
    setup: (wanted: ProtectedPartWanted) =>
      asAdministrator("setup", answers.setup, JSON.stringify(wanted)),
    check: ask("check", answers.check),
    repair: ask("repair", answers.check),
    stop: ask("stop", answers.stop),
    allow: ask("allow", answers.check),
    // A finished undo takes its own folder away, so its exit code is the answer.
    undo: asAdministrator("undo", answers.undo, "{}", {
      0: { undone: true, left: [], atNextStart: false },
      5: { undone: true, left: [], atNextStart: true },
    }),
  } satisfies ProtectedPart;
});
