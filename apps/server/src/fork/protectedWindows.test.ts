/**
 * Fork: what T3 makes of the Windows program's answers. The program itself is tested on real Windows
 * machines (.github/workflows/fork-protected-windows.yml); here only the start and the reading.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";

import * as ProcessRunner from "../processRunner.ts";
import type { ProtectedPartClosed, ProtectedPartRefusal } from "./protectedPart.ts";
import { administratorText, makeWindowsPart } from "./protectedWindows.ts";

const closed: ProtectedPartClosed = {
  closed: true,
  window: false,
  drives: { "C:\\app": "NTFS" },
  freeTime: "ready",
};

const answering = (stdout: string, code: number, seen: Array<ProcessRunner.ProcessRunInput> = []) =>
  Layer.succeed(ProcessRunner.ProcessRunner, {
    run: (input) =>
      Effect.sync(() => {
        seen.push(input);
        return {
          stdout,
          stderr: "step check",
          code,
          timedOut: false,
          stdoutTruncated: false,
          stderrTruncated: false,
        } as unknown as ProcessRunner.ProcessRunOutput;
      }),
  });

const withPart = <A>(
  runner: Layer.Layer<ProcessRunner.ProcessRunner>,
  use: (
    part: Effect.Success<ReturnType<typeof makeWindowsPart>>,
    folder: string,
  ) => Effect.Effect<A>,
) =>
  Effect.gen(function* () {
    const folder = yield* (yield* FileSystem.FileSystem).makeTempDirectoryScoped();
    return yield* use(yield* makeWindowsPart({ folder, program: "the program" }), folder);
  }).pipe(
    Effect.scoped,
    Effect.provide(Layer.mergeAll(runner, NodeServices.layer, NodeCrypto.layer)),
    Effect.orDie,
  );

it.effect("only a whole, clean answer counts as closed", () =>
  Effect.gen(function* () {
    const check = (stdout: string, code = 0) =>
      withPart(answering(stdout, code), (part) => part.check);
    assert.deepStrictEqual(yield* check(`a warning\r\n${JSON.stringify(closed)}\r\n`), closed);
    const open: ProtectedPartRefusal = {
      closed: false,
      reason: { key: "file-open", blanks: { file: "C:\\app\\a.txt" } },
    };
    assert.deepStrictEqual(yield* check(JSON.stringify(open), 1), open);
    for (const text of ["", "{", '{"closed":true}', JSON.stringify({ ...closed, closed: "yes" })]) {
      assert.isFalse((yield* check(text)).closed);
    }
  }),
);

it.effect("a no to Windows' question, and an undo that could not put all back, are not done", () =>
  Effect.gen(function* () {
    assert.deepStrictEqual(yield* withPart(answering("", 223), (part) => part.undo), {
      closed: false,
      declined: true,
    });
    for (const [code, atNextStart] of [
      [0, false],
      [5, true],
    ] as const) {
      assert.deepStrictEqual(yield* withPart(answering("", code), (part) => part.undo), {
        undone: true,
        left: [],
        atNextStart,
      });
    }
    const left = yield* withPart(answering("", 4), (part) => part.undo);
    assert.notProperty(left, "undone");
  }),
);

it.effect(
  "the administrator's window runs only the program T3 wrote, and an older file is replaced",
  () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const seen: Array<ProcessRunner.ProcessRunInput> = [];
      yield* withPart(answering(JSON.stringify(closed), 0, seen), (part, folder) =>
        Effect.gen(function* () {
          yield* part.check;
          const file = seen[0]!.args[seen[0]!.args.indexOf("-File") + 1]!;
          assert.isTrue(file.startsWith(folder));
          const written = yield* fs.readFileString(file);
          yield* fs.writeFileString(file, "somebody else's");
          yield* part.check;
          assert.strictEqual(yield* fs.readFileString(file), written);
        }).pipe(Effect.orDie),
      );
      const text = administratorText({
        file: "C:\\T3's folder\\p.ps1",
        sha256: "ab",
        action: "setup",
        wanted: '{"path":"C:\\\\日本\'s"}',
        reply: "00",
      });
      assert.include(text, "-ne 'ab'){exit 9}");
      // What a person typed never stands in the text as it is, so it cannot end a quote.
      assert.notInclude(text, "'s");
      assert.include(text, Buffer.from('{"path":"C:\\\\日本\'s"}').toString("base64"));
    }).pipe(Effect.provide(NodeServices.layer)),
);
