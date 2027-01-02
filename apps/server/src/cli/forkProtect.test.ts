import { describe, expect, it } from "@effect/vitest";
import {
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  type ProtectedAnswers,
  type ProtectedMachineReport,
  type ProtectedPlan,
} from "@t3tools/contracts";
import { sendReason } from "@t3tools/shared/forkProtected";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as Cause from "effect/Cause";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Queue from "effect/Queue";
import * as Terminal from "effect/Terminal";
import * as TestConsole from "effect/testing/TestConsole";
import { Command } from "effect/cli";

import { ProtectedHost, protectedOutcomeOf } from "../fork/protectedHost.ts";
import { protectCommand } from "./forkProtect.ts";

const secret = ProjectId.make("secret");
const plan: ProtectedPlan = {
  machine: "Office server",
  host: "windows-server",
  setup: "command",
  project: { id: secret, title: "Sensitive project", folder: "D:\\secret" },
  accounts: [
    {
      instanceId: ProviderInstanceId.make("codex"),
      driver: ProviderDriverKind.make("codex"),
      provider: "Codex",
      name: "work account",
      proven: true,
    },
  ],
  otherProjects: [{ id: ProjectId.make("game"), title: "Game mod" }],
  links: [],
  oldCopies: false,
  devices: [
    { id: "mac", name: "Mac app", kind: "desktop-app" },
    { id: "phone", name: "Phone", kind: "phone" },
  ],
};
const good: ProtectedMachineReport = {
  state: "closed",
  testedAt: "2027-01-02T14:02:00.000Z",
  testedMsAgo: 0,
};

// Questions are asked only where both streams are terminals.
const asTerminal = Effect.acquireRelease(
  Effect.sync(() =>
    [process.stdin, process.stdout].map((stream) => {
      const descriptor = Object.getOwnPropertyDescriptor(stream, "isTTY");
      Object.defineProperty(stream, "isTTY", { configurable: true, value: true });
      return { stream, descriptor };
    }),
  ),
  (saved) =>
    Effect.sync(() => {
      for (const { stream, descriptor } of saved) {
        if (descriptor === undefined) Reflect.deleteProperty(stream, "isTTY");
        else Object.defineProperty(stream, "isTTY", descriptor);
      }
    }),
);

/** Each question gets the next list of keys. */
const pressing = (keys: ReadonlyArray<ReadonlyArray<string>>) => {
  const left = [...keys];
  return Terminal.make({
    columns: Effect.succeed(80),
    rows: Effect.succeed(24),
    size: Queue.unbounded<Terminal.Size, Cause.Done>(),
    readInput: Effect.gen(function* () {
      const input = yield* Queue.unbounded<Terminal.UserInput, Cause.Done>();
      for (const name of left.shift() ?? ["escape"]) {
        yield* Queue.offer(input, {
          input: name.length === 1 ? Option.some(name) : Option.none(),
          key: { name, ctrl: name === "escape", meta: false, shift: false },
        });
      }
      yield* Queue.end(input);
      return input;
    }),
    readLine: Effect.succeed(""),
    display: () => Effect.void,
  });
};

const enter = ["enter"];
const second = ["down", "enter"];

const run = (
  keys: ReadonlyArray<ReadonlyArray<string>>,
  host: Partial<ProtectedHost["Service"]>,
  terminal = true,
) =>
  Effect.gen(function* () {
    if (terminal) yield* asTerminal;
    const ended = yield* Command.runWith(protectCommand, { version: "0.0.0" })([]).pipe(
      Effect.provideService(Terminal.Terminal, pressing(keys)),
      Effect.provideService(ProtectedHost, {
        machine: "Office server",
        projects: Effect.succeed([{ id: secret, title: "Sensitive project" }]),
        report: () => Effect.succeed({ state: "none" }),
        plan: () => Effect.succeed(plan),
        protect: () => Effect.die("setup was not expected"),
        repair: Effect.die("repair was not expected"),
        test: Effect.die("a test was not expected"),
        undo: () => Effect.die("undo was not expected"),
        ...host,
      }),
      Effect.exit,
    );
    return { ended, said: (yield* TestConsole.logLines).join("\n") };
  }).pipe(Effect.scoped, Effect.provide(Layer.fresh(TestConsole.layer)));

it.layer(NodeServices.layer)("t3 protect", (it) => {
  it.effect(
    "asks every question, asks again for what setup finds, and looks afresh at the end",
    () =>
      Effect.gen(function* () {
        const sent: Array<ProtectedAnswers> = [];
        let report: ProtectedMachineReport = { state: "none" };
        const { said } = yield* run(
          // Project, "Protect here", the account, no agents for the other project, the phone: allow;
          // then the folder setup found (leave it) and its old copies (yes).
          [enter, enter, enter, second, ["down", "down", "enter"], second, ["y"]],
          {
            report: () => Effect.sync(() => report),
            protect: (answers) =>
              Effect.sync(() => {
                sent.push(answers);
                if (sent.length === 1) {
                  return {
                    result: "questions",
                    links: [{ link: "D:\\secret\\a", target: "D:\\shared" }],
                    oldCopies: true,
                  };
                }
                report = good;
                return { result: "done" };
              }),
          },
        );
        expect(sent).toHaveLength(2);
        expect(sent[1]).toEqual({
          projectId: "secret",
          account: "codex",
          otherProjects: [{ id: "game", place: "no-agents" }],
          links: [{ target: "D:\\shared", protect: false }],
          removeOldCopies: true,
          devices: [
            { id: "mac", answer: "no" },
            { id: "phone", answer: "allow" },
          ],
        });
        expect(said).toContain("Agents still start here, and they can read this project.");
        expect(said).toContain("Mac app: This computer runs agents that can read what it shows.");
        expect(said).toContain("T3 is not a certified security product.");
        expect(said).toContain("Protected: tested at ");
      }),
  );

  it.effect("never says Protected because a setup ended well", () =>
    Effect.gen(function* () {
      const { said } = yield* run([enter, enter, enter, enter, enter], {
        protect: () => Effect.succeed({ result: "done" }),
      });
      expect(said).not.toContain("Protected: tested");
    }),
  );

  it.effect("deletes what Free time made only after a second yes", () =>
    Effect.gen(function* () {
      const asked: Array<boolean> = [];
      const undo = (deleteFreeTimeFiles: boolean) =>
        Effect.sync(() => {
          asked.push(deleteFreeTimeFiles);
          return deleteFreeTimeFiles
            ? ({ result: "undone", left: ["D:\\secret\\x"], atNextStart: true } as const)
            : ({ result: "undo-questions", freeTimeFiles: 12, folder: "C:\\Free" } as const);
        });
      const host = { report: () => Effect.succeed(good), undo };
      const no = yield* run([enter, second, ["y"], ["n"]], host);
      expect(asked).toEqual([false]);
      expect(no.said).toContain("Nothing changed.");
      const yes = yield* run([enter, second, ["y"], ["y"]], host);
      expect(asked).toEqual([false, false, true]);
      expect(yes.said).toContain("T3 could not put back the old rights of D:\\secret\\x.");
    }),
  );

  it.effect("starts nothing without a person at the terminal", () =>
    Effect.gen(function* () {
      const { ended } = yield* run([], {}, false);
      const why = ended._tag === "Failure" ? Cause.pretty(ended.cause) : ended._tag;
      expect(why).toContain("Run it yourself in a terminal window.");
    }),
  );
});

describe("a system part's answer as a person reads it", () => {
  const gate = { agents: "start" } as const;
  it("gives no success for anything but a clean one", () => {
    const closed = { closed: true, window: false, drives: {}, freeTime: "ready" } as const;
    expect(protectedOutcomeOf({ done: true, check: closed }, gate)).toEqual({ result: "done" });
    expect(protectedOutcomeOf({ closed: false, declined: true }, gate).result).toBe("declined");
    const refused = (answer: Parameters<typeof protectedOutcomeOf>[0]) => {
      const outcome = protectedOutcomeOf(answer, gate);
      return outcome.result === "refused" ? [outcome.agents, outcome.reason.text] : outcome.result;
    };
    expect(refused({ closed: false, reason: { key: "setup-not-finished" } })).toEqual([
      "start",
      "Setup was not finished.",
    ]);
    expect(refused({ closed: false, notPossible: "Not this folder." })).toEqual([
      "start",
      "Not this folder.",
    ]);
    // Unforeseen, a reason without its blank, and one this T3 does not know.
    const failed = ["start", sendReason({ key: "check-failed" }).text];
    expect(refused({ closed: false, error: "boom at C:\\secret" })).toEqual(failed);
    expect(refused({ closed: false, reason: { key: "file-open" } })).toEqual(failed);
    expect(refused({ closed: false, reason: { key: "toString" } })).toEqual(failed);
  });
});
