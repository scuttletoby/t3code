/**
 * Fork (#1638): the starts the usage pacing gate lets through while their account is ahead of pace
 * (`usagePacingExempt`, off by default). Only explicit signals, set by server code, never read from
 * a brief's text:
 *
 * - a lens reviewer: `lens_start` starts it, for a pull request head it confirmed open just before
 *   (`lensStartServer.ts` provides {@link CurrentPacingTie} around its `delegate_task` call);
 * - a queue item: the slot filler names the item's issue or pull request number on
 *   `POST /api/fork/delegate` (`fillerDelegate.ts`), and that issue carries a listed label.
 *
 * An agent's own `delegate_task` call carries no tie, so it is paced as before. An exempt start is
 * still a start: it runs on its account, and its usage counts toward the pace of everything else.
 * Nothing is stored; the label cache lives in memory.
 */
import type { ProjectId, ServerSettings } from "@t3tools/contracts";
import * as Cache from "effect/Cache";
import * as Context from "effect/Context";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Option from "effect/Option";

import * as ProcessRunner from "../processRunner.ts";
import * as ProjectEnrichmentService from "../project/ProjectEnrichmentService.ts";
import * as ProjectService from "../project/ProjectService.ts";

/** What one start is for, as the server code that starts it says. */
export type PacingTie =
  | {
      readonly kind: "lens";
      readonly prs: ReadonlyArray<{ readonly number: number; readonly head: string }>;
    }
  | { readonly kind: "issue"; readonly number: number };

/** The tie of the `delegate_task` call running now; none for an agent's own call. */
export const CurrentPacingTie = Context.Reference<PacingTie | undefined>(
  "t3/fork/pacingExemption/CurrentPacingTie",
  { defaultValue: () => undefined },
);

/** The gate's answer for one start that would be held: exempt or not, and why (for the reply). */
export interface Exemption {
  readonly exempt: boolean;
  readonly why: string;
}

/** An issue's label names; undefined when they cannot be read (no repository, gh fails, unknown). */
export type LabelsOf = (number: number) => Effect.Effect<ReadonlyArray<string> | undefined>;

const short = (sha: string) => sha.slice(0, 7);

/**
 * Whether the owner's setting exempts this start. Undefined: nothing to say (no tie, or the setting
 * names nothing for its kind), so the gate answers as before. Labels are read only for a tie to an
 * issue while `issueLabels` names one; an unreadable label is not exempt.
 */
export const exemptionOf = Effect.fn("PacingExemption.exemptionOf")(function* (
  /** Undefined: settings from before the key (read as off). */
  setting: ServerSettings["usagePacingExempt"] | undefined,
  tie: PacingTie | undefined,
  labelsOf: LabelsOf,
): Effect.fn.Return<Exemption | undefined> {
  if (tie === undefined || setting === undefined) return undefined;
  if (tie.kind === "lens") {
    if (!setting.lenses) return undefined;
    const prs = tie.prs.map((pr) => `#${pr.number} at ${short(pr.head)}`).join(", ");
    return { exempt: true, why: `lens reviewer of ${prs}, usagePacingExempt.lenses` };
  }
  if (setting.issueLabels.length === 0) return undefined;
  const labels = yield* labelsOf(tie.number);
  if (labels === undefined) {
    return {
      exempt: false,
      why: `the labels of #${tie.number} could not be read, so it is paced as usual`,
    };
  }
  const wanted = new Set(setting.issueLabels.map((label) => label.toLowerCase()));
  const hit = labels.find((label) => wanted.has(label.toLowerCase()));
  return hit === undefined
    ? { exempt: false, why: `#${tie.number} carries none of usagePacingExempt.issueLabels` }
    : { exempt: true, why: `#${tie.number} is labelled ${hit}, usagePacingExempt.issueLabels` };
});

/** A read label list is kept this long; GitHub's REST budget is shared with every other gh call. */
export const LABELS_TTL = Duration.minutes(5);
/** A failed read is asked again only after this, so a held item that retries costs few calls. */
export const LABELS_FAILED_TTL = Duration.minutes(1);
const GH_TIMEOUT = Duration.seconds(15);

/**
 * Reads an issue's (or pull request's: GitHub's issues API serves both) labels in a project's own
 * GitHub repository, with `gh api`, one REST call per issue and {@link LABELS_TTL}. The services
 * are optional: without them every read is unreadable, so nothing is exempt by label.
 */
export const makeLabelReader = Effect.fn("PacingExemption.makeLabelReader")(function* () {
  const runner = yield* Effect.serviceOption(ProcessRunner.ProcessRunner);
  const projects = yield* Effect.serviceOption(ProjectService.ProjectService);
  const enrichment = yield* Effect.serviceOption(ProjectEnrichmentService.ProjectEnrichmentService);

  const read = Effect.fn("PacingExemption.readLabels")(function* (key: string) {
    const [projectId = "", numberText = ""] = key.split("\u0000");
    if (Option.isNone(runner) || Option.isNone(projects)) return yield* Effect.fail("no services");
    const shell = yield* projects.value
      .getShell(projectId as ProjectId)
      .pipe(Effect.mapError(() => "no project"));
    if (Option.isNone(shell)) return yield* Effect.fail("no project");
    const root = shell.value.workspaceRoot;
    const identity =
      shell.value.repositoryIdentity ??
      (Option.isSome(enrichment) && root !== null
        ? yield* enrichment.value.readRepositoryIdentity(root)
        : null);
    if (
      identity?.provider !== "github" ||
      identity.owner === undefined ||
      identity.name === undefined
    ) {
      return yield* Effect.fail("not a GitHub repository");
    }
    const out = yield* runner.value
      .run({
        command: "gh",
        args: [
          "api",
          `repos/${identity.owner}/${identity.name}/issues/${numberText}`,
          "--jq",
          "[.labels[].name]",
        ],
        ...(root === null ? {} : { cwd: root }),
        timeout: GH_TIMEOUT,
        timeoutBehavior: "timedOutResult",
      })
      .pipe(Effect.mapError(() => "gh could not run"));
    if (out.timedOut || out.code !== 0) return yield* Effect.fail("gh failed");
    const parsed: unknown = yield* Effect.try({
      try: () => JSON.parse(out.stdout) as unknown,
      catch: () => "not JSON",
    });
    if (!Array.isArray(parsed) || !parsed.every((name) => typeof name === "string")) {
      return yield* Effect.fail("not a label list");
    }
    return parsed as ReadonlyArray<string>;
  });

  const cache = yield* Cache.makeWith(read, {
    capacity: 512,
    timeToLive: (exit) => (Exit.isSuccess(exit) ? LABELS_TTL : LABELS_FAILED_TTL),
  });

  return (projectId: ProjectId): LabelsOf =>
    (number) =>
      Number.isSafeInteger(number) && number > 0
        ? Cache.get(cache, `${projectId}\u0000${number}`).pipe(
            Effect.orElseSucceed(() => undefined),
          )
        : Effect.undefined;
});
