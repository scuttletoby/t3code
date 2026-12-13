/**
 * Fork (issue 862, fix 2): POST /api/fork/pr-steps answers each open pull request's next step of
 * one repository (prSteps.ts) to a program (the slot filler), which starts it. A session token
 * with `orchestration:read` only, no browser. One sweep at a time; an answer is kept CACHE_MS per
 * request, so callers that ask often still cost GitHub one sweep in that time.
 */
import { AuthOrchestrationReadScope } from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";
import { HttpRouter, HttpServerRequest, HttpServerResponse } from "effect/http";

import * as EnvironmentAuth from "../../auth/EnvironmentAuth.ts";
import { ServerConfig } from "../../config.ts";
import * as ProcessRunner from "../../processRunner.ts";
// @effect-diagnostics-next-line nodeBuiltinImport:off -- the own-change key must be a deterministic digest.
import * as NodeCrypto from "node:crypto";

import {
  DEFAULT_LABELS,
  DEFAULT_REVIEWERS,
  type StepLabels,
  type StepReviewers,
} from "./prSteps.ts";
import {
  StepsError,
  sweepSteps,
  type StepsAnswer,
  type StepsRequest,
  type StepsWorld,
} from "./prStepsSweep.ts";

const PR_STEPS_PATH = "/api/fork/pr-steps";
/** How long one sweep's answer is given again for the same request. */
const CACHE_MS = 120_000;
/** The armed sweep's default: a red head waits this long for its one automatic re-run. */
const DEFAULT_RERUN_GRACE_MINUTES = 12;

const GH_TIMEOUT = Duration.seconds(60);
const LABEL = /^[^\n\r]{1,50}$/u;
const REPOSITORY = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/u;
const CONFIG_PATH = /^(?!\/)(?!.*\.\.)[A-Za-z0-9_.\-/]{1,200}$/u;
const TAG = /^[A-Za-z0-9][A-Za-z0-9-]{0,30}$/u;
/**
 * The answer's contract: 2 has `pairs`, `unlabel`, `unblock` and per-reviewer lenses. A caller that
 * knows another refuses the answer whole (an older judge labelled heads this one does not).
 */
export const STEPS_CONTRACT = 2;
/** Answers kept at most (one per request); the oldest go first. */
const CACHE_MAX = 32;
/** Own-change keys kept (by repository, base and commit), and how long: main can be rewritten. */
const CHANGE_CACHE_MAX = 2_000;
const CHANGE_CACHE_MS = 60 * 60_000;
/** GitHub's compare lists at most this many files: at this many the change is not known whole. */
const COMPARE_FILES_MAX = 300;

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** The request, or what is wrong with it. */
export function readStepsRequest(raw: unknown): StepsRequest | string {
  if (!isRecord(raw)) return "body must be a JSON object";
  const { repository, configPath, rerunGraceMinutes, labels, reviewers } = raw;
  if (typeof repository !== "string" || !REPOSITORY.test(repository)) {
    return "repository must be owner/name";
  }
  // No default: the caller names its repository's queue config (the app names no fork file).
  if (typeof configPath !== "string" || !CONFIG_PATH.test(configPath)) {
    return "configPath must be a repo-relative path";
  }
  if (
    rerunGraceMinutes !== undefined &&
    (typeof rerunGraceMinutes !== "number" ||
      !Number.isInteger(rerunGraceMinutes) ||
      rerunGraceMinutes < 0 ||
      rerunGraceMinutes > 240)
  ) {
    return "rerunGraceMinutes must be a whole number from 0 to 240";
  }
  let named: StepLabels = DEFAULT_LABELS;
  if (labels !== undefined) {
    const label = (value: unknown) => typeof value === "string" && LABEL.test(value);
    if (
      !isRecord(labels) ||
      !label(labels.ready) ||
      !label(labels.blocked) ||
      !Array.isArray(labels.skip) ||
      labels.skip.length > 20 ||
      !labels.skip.every(label)
    ) {
      return "labels must be { ready, blocked, skip: [names] }";
    }
    named = {
      ready: labels.ready as string,
      blocked: labels.blocked as string,
      // The default hands-off labels always hold: a request adds to them, never drops one.
      skip: [...new Set([...DEFAULT_LABELS.skip, ...(labels.skip as string[])])],
    };
  }
  let asked: StepReviewers = DEFAULT_REVIEWERS;
  if (reviewers !== undefined) {
    const tags = (value: unknown, least: number) =>
      Array.isArray(value) &&
      value.length <= 10 &&
      value.every((tag) => typeof tag === "string" && TAG.test(tag)) &&
      new Set(value.map((tag) => (tag as string).toLowerCase())).size === value.length &&
      value.length >= least;
    if (
      !isRecord(reviewers) ||
      !tags(reviewers.critical, 2) ||
      !tags(reviewers.normal, 1) ||
      !tags(reviewers.light, 1)
    ) {
      return (
        "reviewers must be { critical: [2 or more tags], normal: [tags], light: [tags] } " +
        "(a tag: letters, digits and -)"
      );
    }
    asked = {
      critical: reviewers.critical as string[],
      normal: reviewers.normal as string[],
      light: reviewers.light as string[],
    };
  }
  return {
    repository,
    configPath,
    labels: named,
    rerunGraceMinutes: (rerunGraceMinutes as number | undefined) ?? DEFAULT_RERUN_GRACE_MINUTES,
    reviewers: asked,
  };
}

const decodeJson = Schema.decodeUnknownOption(Schema.fromJsonString(Schema.Unknown));

const json = (status: number, body: unknown) =>
  HttpServerResponse.jsonUnsafe(body, { status, headers: { "cache-control": "no-store" } });

type Auth = Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateHttpRequest">;

/** The route over a world (tests give a fake GraphQL call). */
const makeHandler = Effect.fn("PrSteps.makeHandler")(function* (auth: Auth, world: StepsWorld) {
  const one = yield* Semaphore.make(1);
  const cache = new Map<string, { readonly at: number; readonly answer: StepsAnswer }>();
  return Effect.gen(function* () {
    const request = yield* HttpServerRequest.HttpServerRequest;
    if (request.headers.origin !== undefined) {
      return HttpServerResponse.text("Not Found", { status: 404 });
    }
    const session = yield* auth.authenticateHttpRequest(request).pipe(Effect.option);
    if (Option.isNone(session)) return HttpServerResponse.text("Unauthorized", { status: 401 });
    if (!session.value.scopes.includes(AuthOrchestrationReadScope)) {
      return HttpServerResponse.text(`This session lacks ${AuthOrchestrationReadScope}`, {
        status: 403,
      });
    }
    const text = yield* request.text.pipe(Effect.option);
    const input = Option.match(Option.flatMap(text, decodeJson), {
      onNone: () => "body must be JSON",
      onSome: readStepsRequest,
    });
    if (typeof input === "string") {
      return json(400, { state: "refused", code: "bad_request", message: input });
    }
    // The request is plain JSON data (readStepsRequest built it): one key per request.
    const key = [
      input.repository,
      input.configPath,
      input.rerunGraceMinutes,
      input.labels.ready,
      input.labels.blocked,
      ...input.labels.skip,
      "|",
      input.reviewers.critical.join(","),
      input.reviewers.normal.join(","),
      input.reviewers.light.join(","),
    ].join("\u0000");
    const answer = yield* one
      .withPermits(1)(
        Effect.gen(function* () {
          const now = yield* Clock.currentTimeMillis;
          const kept = cache.get(key);
          if (kept !== undefined && now - kept.at < CACHE_MS)
            return { at: kept.at, ...kept.answer };
          for (const [old, entry] of cache) if (now - entry.at >= CACHE_MS) cache.delete(old);
          const swept = yield* sweepSteps(world, input, now);
          cache.set(key, { at: now, answer: swept });
          while (cache.size > CACHE_MAX) cache.delete(cache.keys().next().value!);
          return { at: now, ...swept };
        }),
      )
      .pipe(Effect.result);
    if (answer._tag === "Failure") {
      return json(502, { state: "refused", code: "github", message: answer.failure.message });
    }
    const { at, steps, cut } = answer.success;
    const sweptAt = DateTime.formatIso(DateTime.makeUnsafe(at));
    return json(200, { state: "ok", contract: STEPS_CONTRACT, sweptAt, cut, steps });
  });
});

/**
 * The own-change key of GitHub's compare of a pull request's base with one of its commits (from
 * their merge base): the files' names, statuses and patches with the hunk headers dropped (they
 * move when the base edits other lines), else the file's blob. Null: not known whole.
 */
export function ownChangeKey(answer: unknown): string | null {
  if (!isRecord(answer) || !Array.isArray(answer.files)) return null;
  if (answer.files.length >= COMPARE_FILES_MAX) return null;
  const parts: string[] = [];
  for (const file of answer.files) {
    if (!isRecord(file) || typeof file.filename !== "string" || typeof file.status !== "string") {
      return null;
    }
    const body =
      typeof file.patch === "string"
        ? `patch\u0000${file.patch.replace(/^@@.*$/gmu, "@@")}`
        : typeof file.sha === "string"
          ? `blob\u0000${file.sha}`
          : null;
    if (body === null) return null;
    const from = typeof file.previous_filename === "string" ? file.previous_filename : "";
    parts.push(`${file.filename}\u0000${from}\u0000${file.status}\u0000${body}`);
  }
  parts.sort();
  return `change:${NodeCrypto.createHash("sha256").update(parts.join("\u0001")).digest("hex")}`;
}

/** `gh api graphql` as the server's own gh login. */
const liveWorld = Effect.gen(function* () {
  const runner = yield* ProcessRunner.ProcessRunner;
  const config = yield* ServerConfig;
  const changes = new Map<string, { readonly at: number; readonly key: string }>();
  const world: StepsWorld = {
    graphql: Effect.fn("PrSteps.graphql")(function* (document: string) {
      const out = yield* runner
        .run({
          command: "gh",
          args: ["api", "graphql", "--hostname", "github.com", "-f", `query=${document}`],
          cwd: config.stateDir,
          timeout: GH_TIMEOUT,
          timeoutBehavior: "timedOutResult",
        })
        .pipe(
          Effect.mapError(
            (error) => new StepsError({ message: `gh could not run: ${error.message}` }),
          ),
        );
      if (out.timedOut) return yield* new StepsError({ message: "gh timed out" });
      // gh exits non-zero on a GraphQL error but still prints the answer: the parser judges it
      // (an answer without errors from a gh that failed is refused there too: see below).
      const parsed = decodeJson(out.stdout);
      if (
        Option.isSome(parsed) &&
        out.code !== 0 &&
        !(isRecord(parsed.value) && Array.isArray(parsed.value.errors))
      ) {
        return yield* new StepsError({
          message: `gh api graphql exited ${String(out.code)}: ${out.stderr.trim().slice(0, 300)}`,
        });
      }
      if (Option.isNone(parsed)) {
        return yield* new StepsError({
          message: `gh api graphql failed: ${out.stderr.trim().slice(0, 300)}`,
        });
      }
      return parsed.value;
    }),
    ownChange: Effect.fn("PrSteps.ownChange")(function* (repository, base, sha) {
      const id = `${repository}\u0000${base}\u0000${sha}`;
      const now = yield* Clock.currentTimeMillis;
      const kept = changes.get(id);
      if (kept !== undefined && now - kept.at < CHANGE_CACHE_MS) return kept.key;
      const out = yield* runner
        .run({
          command: "gh",
          args: [
            "api",
            "--hostname",
            "github.com",
            `repos/${repository}/compare/${encodeURIComponent(base)}...${sha}`,
          ],
          cwd: config.stateDir,
          timeout: GH_TIMEOUT,
          timeoutBehavior: "timedOutResult",
        })
        .pipe(Effect.option);
      if (Option.isNone(out) || out.value.timedOut || out.value.code !== 0) return null;
      const parsed = decodeJson(out.value.stdout);
      const key = Option.isSome(parsed) ? ownChangeKey(parsed.value) : null;
      // Only a known key is kept: an unknown one is asked again next sweep.
      if (key !== null) {
        changes.set(id, { at: now, key });
        while (changes.size > CHANGE_CACHE_MAX) changes.delete(changes.keys().next().value!);
      }
      return key;
    }),
  };
  return world;
});

/** The route in the server's routes (fork/forkLayers.ts). */
export const layer = Layer.unwrap(
  Effect.gen(function* () {
    const auth = yield* EnvironmentAuth.EnvironmentAuth;
    const handler = yield* makeHandler(auth, yield* liveWorld);
    return HttpRouter.add("POST", PR_STEPS_PATH, handler);
  }),
);
