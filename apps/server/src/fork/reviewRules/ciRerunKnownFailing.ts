/**
 * Fork: `ci_rerun` refuses a red whose failed test is on the known-failing list (knownFlakes.ts, read at the
 * pull request's base so a pull request cannot list its own red): such a test is fixed first, never re-run past.
 * The fork's MCP rule checks the call (fork/mcpT3ToolRule.ts); a read that fails lets the re-run through.
 */
import * as Effect from "effect/Effect";
import * as Predicate from "effect/Predicate";
import * as Schema from "effect/Schema";
import * as McpSchema from "effect/ai/McpSchema";

import {
  covers,
  failedTestText,
  KNOWN_FLAKES_PATH,
  parseKnownFlakes,
  redPartOf,
} from "./knownFlakes.ts";
import type { LensReadError, LensStartWorld } from "./lensStartRun.ts";

export const CI_RERUN_TOOL = "ci_rerun";

export class CiRerunRefused extends Schema.Error<CiRerunRefused>("CiRerunRefused")({
  ...McpSchema.McpErrorBase.fields,
  _tag: Schema.tag("CiRerunRefused"),
  code: Schema.tag(-32001),
}) {}

const field = (value: unknown, key: string): unknown =>
  Predicate.hasProperty(value, key) ? value[key] : undefined;

/**
 * What a `tools/call` of ci_rerun (`payload`: `{ name, arguments }`) asks of this server; null for a call another
 * environment runs (its own server judges it). A value of the wrong type is left to the tool's own schema.
 */
export function ciRerunRequestOf(payload: unknown) {
  const args = field(payload, "arguments");
  if (field(args, "environmentId") !== undefined) return null;
  const text = (key: string) => {
    const value = field(args, key);
    return typeof value === "string" && value.trim() !== "" ? value.trim() : undefined;
  };
  const number = field(args, "number");
  return {
    number:
      typeof number === "number" && Number.isSafeInteger(number) && number > 0 ? number : undefined,
    repository: text("repository"),
    check: text("check"),
  };
}

export type CiRerunWorld = Pick<
  LensStartWorld,
  "repo" | "readPullRefs" | "readFile" | "readRedChecks"
>;

/** The refusal of a re-run of `pr`'s red (only `check`'s, when it names one), or null: no listed test failed. */
export const knownFailingRerun = Effect.fn("ciRerun.knownFailing")(
  function* (
    world: CiRerunWorld,
    request: { readonly pr: number; readonly check?: string | undefined },
  ) {
    if (
      world.repo === null ||
      world.readPullRefs === undefined ||
      world.readRedChecks === undefined
    ) {
      return null;
    }
    const pull = yield* world.readPullRefs(request.pr);
    if (pull === null || !pull.open) return null;
    const list = parseKnownFlakes(yield* world.readFile(pull.base, KNOWN_FLAKES_PATH));
    if (typeof list === "string" || list.flakes.length === 0) return null;
    const listed = new Set(
      (yield* world.readRedChecks(pull.head))
        .filter((check) => request.check === undefined || check.name === request.check)
        .flatMap((check) => redPartOf(check, list.oneProcess).tests ?? [])
        .flatMap((failed) => {
          const flake = list.flakes.find((entry) => covers(entry, failed));
          return flake === undefined ? [] : [`${failedTestText(failed)} (#${flake.issue})`];
        }),
    );
    if (listed.size === 0) return null;
    return `ci_rerun refused: at ${pull.head.slice(0, 7)} of #${request.pr}, ${[...listed].join(", ")} failed, and ${KNOWN_FLAKES_PATH} lists it as known to fail. A known-failing test is fixed first, never re-run past: fix it through its issue, then push or update this branch.`;
  },
  Effect.catch((error: LensReadError) =>
    Effect.logWarning(`ci_rerun's known-failing check could not read: ${error.message}`).pipe(
      Effect.as(null),
    ),
  ),
);
