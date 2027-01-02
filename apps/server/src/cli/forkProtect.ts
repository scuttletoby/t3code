/**
 * Fork: `t3 protect`, the screens of protected projects for a computer nobody sits at: the same
 * sentences and the same questions, in an administrator window. Not a command of `t3` yet.
 */
import type {
  ProtectedDevice,
  ProtectedDeviceAnswer,
  ProtectedOutcome,
  ProtectedPlan,
  ProtectedReasonSent,
} from "@t3tools/contracts";
import {
  choicesWithQuestions,
  deviceRefused,
  firstChoices,
  linkTargets,
  planWithQuestions,
  protectedAnswers,
  type ProtectedButton,
  protectedButtons,
  type ProtectedChoices,
  type ProtectedLine,
  protectedLine,
  protectedWord,
  refusedWords,
  sendReason,
} from "@t3tools/shared/forkProtected";
import * as Clock from "effect/Clock";
import * as Console from "effect/Console";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import { CliError, Command, Prompt } from "effect/cli";

import { ProtectedHost } from "../fork/protectedHost.ts";

/** "2027-01-02 14:02", in this computer's own time. */
const timeText = (at: string) => {
  const moment = DateTime.make(at);
  if (moment._tag === "None") return at;
  return DateTime.formatLocal(moment.value, {
    locale: "en-GB",
    dateStyle: "medium",
    timeStyle: "short",
  });
};

/** The server's own sentence, with the moment in it as people write it. */
const reasonText = (reason: ProtectedReasonSent) => {
  const time = reason.blanks?.time;
  return time === undefined ? reason.text : reason.text.replace(time, timeText(time));
};

const refusedText = (refused: Extract<ProtectedLine, { readonly state: "not-protected" }>) => {
  const { before, after } = refusedWords(refused);
  return [
    protectedWord(before),
    reasonText(refused.reason),
    ...after.map((word) => protectedWord(word)),
  ].join(" ");
};

const lineText = (machine: string, line: ProtectedLine) => {
  switch (line.state) {
    case "protected":
      return [
        protectedWord("protected", { time: timeText(line.testedAt) }),
        ...line.notes.map((note) => protectedWord(`note-${note}`)),
      ].join("\n  ");
    case "testing":
      return protectedWord("testing");
    case "not-known":
      return protectedWord("not-known-ever", { machine });
    case "not-set-up":
      return [
        protectedWord("not-protected"),
        protectedWord("not-set-up"),
        protectedWord("agents-start"),
      ].join(" ");
    case "not-protected":
      return refusedText(line);
  }
};

const outcomeText = (outcome: ProtectedOutcome) => {
  switch (outcome.result) {
    case "done":
      return undefined;
    case "questions":
      return protectedWord("more-questions");
    case "declined":
      return protectedWord("declined");
    case "refused":
      return refusedText({ state: "not-protected", ...outcome });
    case "undo-questions":
      return protectedWord("undo-files", {
        count: String(outcome.freeTimeFiles),
        folder: outcome.folder,
      });
    case "undone":
      return [
        protectedWord("undone"),
        ...outcome.left.map((file) => protectedWord("undone-left", { file })),
        ...(outcome.atNextStart ? [protectedWord("undone-next-start")] : []),
      ].join("\n");
  }
};

const askDevice = Effect.fn("cli.protect.device")(function* (device: ProtectedDevice) {
  if (deviceRefused(device)) {
    yield* Console.log(`${device.name}: ${reasonText(sendReason({ key: "device-with-agents" }))}`);
    return "no" as const;
  }
  return yield* Prompt.run(
    Prompt.Select<ProtectedDeviceAnswer>({
      message: [
        `${device.name}: ${protectedWord("ask-device")} ${protectedWord("ask-device-about")}`,
        ...(device.kind === "browser" ? [protectedWord("browser-agents")] : []),
      ].join(" "),
      choices: [
        { title: protectedWord("button-no"), value: "no" },
        { title: protectedWord("button-own-network"), value: "own-network" },
        { title: protectedWord("button-allow"), value: "allow" },
      ],
    }),
  );
});

/** What setup found on top of the first questions. */
const askFound = Effect.fn("cli.protect.found")(function* (
  plan: ProtectedPlan,
  before: ProtectedChoices,
) {
  const links = new Map(before.links);
  for (const folder of linkTargets(plan.links)) {
    if (links.has(folder)) continue;
    links.set(
      folder,
      yield* Prompt.run(
        Prompt.Select<boolean>({
          message: protectedWord("ask-link", { folder }),
          choices: [
            { title: protectedWord("button-link-yes"), value: true },
            {
              title: protectedWord("button-link-no"),
              description: protectedWord("link-left-open"),
              value: false,
            },
          ],
        }),
      ),
    );
  }
  const removeOldCopies =
    plan.oldCopies &&
    (yield* Prompt.run(
      Prompt.Confirm({
        message: protectedWord(plan.host === "mac" ? "ask-old-copies-mac" : "ask-old-copies"),
        initial: false,
      }),
    ));
  return { ...before, links, removeOldCopies };
});

const askAll = Effect.fn("cli.protect.questions")(function* (plan: ProtectedPlan) {
  const proven = plan.accounts.filter((account) => account.proven);
  if (proven.length === 0) {
    return yield* new CliError.UserError({
      cause: "account",
      userMessage: protectedWord("no-account"),
    });
  }
  const account = yield* Prompt.run(
    Prompt.Select<string>({
      message: protectedWord("ask-account"),
      choices: proven.map((one) => ({
        title: `${one.provider} - ${one.name}`,
        value: one.instanceId,
      })),
    }),
  );
  const places = new Map<string, "free-time" | "no-agents">();
  if (plan.otherProjects.length > 0) {
    yield* Console.log(`${protectedWord("ask-projects")} ${protectedWord("ask-places")}`);
  }
  for (const project of plan.otherProjects) {
    places.set(
      project.id,
      yield* Prompt.run(
        Prompt.Select<"free-time" | "no-agents">({
          message: project.title,
          choices: [
            { title: protectedWord("button-free-time"), value: "free-time" },
            { title: protectedWord("button-no-agents"), value: "no-agents" },
          ],
        }),
      ),
    );
  }
  const found = yield* askFound(plan, { ...firstChoices(plan), account, places });
  const devices = new Map<string, ProtectedDeviceAnswer>();
  if (plan.devices.length > 0) yield* Console.log(protectedWord("ask-devices"));
  for (const device of plan.devices) devices.set(device.id, yield* askDevice(device));
  return { ...found, devices };
});

/** Asks, sets up, and asks again for as long as setup finds more. Undefined: not everything was answered. */
const setUp = Effect.fn("cli.protect.setUp")(function* (first: ProtectedPlan) {
  const host = yield* ProtectedHost;
  let plan = first;
  let choices: ProtectedChoices = yield* askAll(plan);
  yield* Console.log(protectedWord("not-certified"));
  while (true) {
    const answers = protectedAnswers(plan, choices);
    if (answers === undefined) {
      yield* Console.log(protectedWord("answer-missing"));
      return undefined;
    }
    yield* Console.log(protectedWord("setting-up"));
    const outcome = yield* host.protect(answers);
    if (outcome.result !== "questions") return outcome;
    yield* Console.log(protectedWord("more-questions"));
    plan = planWithQuestions(plan, outcome);
    choices = yield* askFound(plan, choicesWithQuestions(choices, outcome));
  }
});

const undo = Effect.fn("cli.protect.undo")(function* () {
  const host = yield* ProtectedHost;
  const sure = (message: string) => Prompt.run(Prompt.Confirm({ message, initial: false }));
  if (!(yield* sure(protectedWord("undo-about")))) return undefined;
  const outcome = yield* host.undo(false);
  if (outcome.result !== "undo-questions") return outcome;
  return (yield* sure(outcomeText(outcome) ?? "")) ? yield* host.undo(true) : undefined;
});

const NOTHING = "nothing";

const protect = Effect.fn("cli.protect")(
  function* () {
    if (!(process.stdin.isTTY && process.stdout.isTTY)) {
      return yield* new CliError.UserError({
        cause: "protect",
        userMessage: "`t3 protect` asks questions. Run it yourself in a terminal window.",
      });
    }
    const host = yield* ProtectedHost;
    const look = Effect.fn("cli.protect.look")(function* (
      project: Parameters<typeof host.report>[0],
    ) {
      const report = yield* host.report(project);
      const now = yield* Clock.currentTimeMillis;
      return protectedLine(
        { machine: host.machine, connected: true, report, reportArrivedAt: now },
        now,
      );
    });

    const lines = new Map<string, ProtectedLine>();
    const projects = yield* host.projects;
    for (const project of projects) {
      const line = yield* look(project.id);
      lines.set(project.id, line);
      yield* Console.log(`${project.title}\n  ${lineText(host.machine, line)}`);
    }
    const project = yield* Prompt.run(
      Prompt.Select({
        message: "Which project?",
        choices: [
          ...projects.map((one) => ({ title: one.title, value: one })),
          { title: "None of them", value: undefined },
        ],
      }),
    );
    if (project === undefined) return yield* Console.log("Nothing changed.");
    const button = yield* Prompt.run(
      Prompt.Select<ProtectedButton | typeof NOTHING>({
        message: "What should T3 do?",
        choices: [
          ...protectedButtons(lines.get(project.id) ?? { state: "not-known" }).map((one) => ({
            title: protectedWord(`button-${one}`),
            value: one,
          })),
          { title: "Nothing", value: NOTHING },
        ],
      }),
    );
    const outcome =
      button === NOTHING
        ? undefined
        : button === "repair"
          ? yield* host.repair
          : button === "test-again"
            ? yield* host.test
            : button === "undo"
              ? yield* undo()
              : yield* setUp(yield* host.plan(project.id));
    if (outcome === undefined) return yield* Console.log("Nothing changed.");
    const text = outcomeText(outcome);
    if (text !== undefined) yield* Console.log(text);
    // What is true now comes from a fresh look, never from how the work ended.
    const line = yield* look(project.id);
    yield* Console.log(`${project.title}\n  ${lineText(host.machine, line)}`);
    if (line.state === "protected" && button !== "undo") {
      yield* Console.log(
        [protectedWord("may-system"), protectedWord("may-account"), protectedWord("may-open")].join(
          "\n",
        ),
      );
    }
  },
  Effect.catchTags({ QuitError: () => Console.log("Nothing changed.") }),
);

export const protectCommand = Command.make("protect", {}, protect).pipe(
  Command.withDescription(
    "Protect a project: keep the agents of your other projects out of it on this computer.",
  ),
);
