/**
 * Fork: TypeScript parser and runner assigner for `.github/review-kit.json`, matching
 * `fork-kit/review/lib/review_kit.py` (`parse_settings` and `assign_runners`) and held to the shared
 * vectors in `fork-kit/review/review-kit.vectors.json`.
 */
import { ProviderDriverKind, type ReviewWeight } from "@t3tools/contracts";

export const REVIEW_KIT_PATH = ".github/review-kit.json";
const SETTINGS_VERSION = 1;
const WEIGHTS: ReadonlyArray<ReviewWeight> = ["critical", "normal", "light"];
const MINORS_VALUES = new Set(["same-round", "issue"]);
const DRIVER_RE = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/u;
const EFFORT_OPTION_RE = /^[A-Za-z_][A-Za-z0-9_./-]{0,63}$/u;
const CTRL_RE = /[\u0000-\u001f\u007f]/u;

const KNOWN_KEYS = [
  "version",
  "queue_config",
  "runner",
  "weight_runners",
  "lens_runners",
  "audit_runner",
  "forbidden_efforts",
  "lens_rounds",
  "minors",
  "state_question",
] as const;
const KNOWN_KEY_SET = new Set<string>(KNOWN_KEYS);
const RUNNER_BASE_KEYS = new Set(["model", "effort", "driver", "effort_option"]);
const RUNNER_KEYS = new Set([...RUNNER_BASE_KEYS, "fallback"]);

const DEFAULT_STATE_QUESTION =
  "What happens when this runs again, stops half-way, or meets existing, old or empty state?";

export interface ReviewKitBaseRunner {
  readonly driver?: ProviderDriverKind;
  readonly model: string;
  readonly effort: string;
  readonly effortOption?: string;
}

export interface ReviewKitRunner extends ReviewKitBaseRunner {
  readonly fallback?: ReviewKitBaseRunner;
}

export type ReviewKitWeightEntry = ReviewKitRunner | ReadonlyArray<ReviewKitRunner>;

export interface ReviewKitConfig {
  readonly version: 1;
  readonly queueConfig: string;
  readonly runner: ReviewKitRunner;
  readonly weightRunners: Partial<Record<ReviewWeight, ReviewKitWeightEntry>>;
  readonly lensRunners: Readonly<Record<string, ReviewKitRunner>>;
  readonly auditRunner: ReviewKitRunner;
  readonly forbiddenEfforts: ReadonlyArray<string>;
  readonly lensRounds: number;
  readonly minors: "same-round" | "issue";
  readonly stateQuestion: string;
  /** Weights written explicitly in the file's `weight_runners` object. */
  readonly explicitWeights: ReadonlySet<ReviewWeight>;
  readonly explicitRunner: boolean;
  readonly explicitLensRunners: boolean;
}

const DEFAULT_RUNNER: ReviewKitRunner = { model: "claude-opus-5-5", effort: "medium" };
const DEFAULT_CRITICAL_RUNNER: ReviewKitRunner = { model: "claude-opus-5-5", effort: "high" };
const DEFAULT_AUDIT_RUNNER: ReviewKitRunner = { model: "claude-fable-5-2", effort: "high" };
const DEFAULT_FORBIDDEN_EFFORTS: ReadonlyArray<string> = ["low", "max"];

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const isTrimmedNonEmpty = (value: unknown): value is string =>
  typeof value === "string" && value.length > 0 && value.trim() === value && !CTRL_RE.test(value);

const runnerIdentity = (runner: ReviewKitBaseRunner): string =>
  JSON.stringify([
    runner.driver ?? null,
    runner.model,
    runner.effort,
    runner.effortOption ?? "effort",
  ]);

function parseRunner(
  value: unknown,
  where: string,
  forbidden: ReadonlySet<string>,
  allowFallback: boolean,
): { readonly runner: ReviewKitRunner } | { readonly problem: string } {
  const allowed = allowFallback ? RUNNER_KEYS : RUNNER_BASE_KEYS;
  if (!isRecord(value)) {
    const extra = `optional "driver", "effort_option"${allowFallback ? ', "fallback"' : ""}`;
    return { problem: `${where} must be {"model": "<model id>", "effort": "<effort>"} (${extra})` };
  }
  const keys = Object.keys(value);
  if (
    !Object.hasOwn(value, "model") ||
    !Object.hasOwn(value, "effort") ||
    keys.some((k) => !allowed.has(k))
  ) {
    const extra = `optional "driver", "effort_option"${allowFallback ? ', "fallback"' : ""}`;
    return { problem: `${where} must be {"model": "<model id>", "effort": "<effort>"} (${extra})` };
  }
  if (!isTrimmedNonEmpty(value.model) || !isTrimmedNonEmpty(value.effort)) {
    return { problem: `${where} must be {"model": "<model id>", "effort": "<effort>"}` };
  }
  let driver: ProviderDriverKind | undefined;
  if (Object.hasOwn(value, "driver")) {
    if (typeof value.driver !== "string" || !DRIVER_RE.test(value.driver)) {
      return { problem: `${where}.driver must be a provider driver id` };
    }
    driver = ProviderDriverKind.make(value.driver);
  }
  let effortOption: string | undefined;
  if (Object.hasOwn(value, "effort_option")) {
    if (typeof value.effort_option !== "string" || !EFFORT_OPTION_RE.test(value.effort_option)) {
      return {
        problem: `${where}.effort_option must be a reasoning option id (for example "thought_level")`,
      };
    }
    effortOption = value.effort_option;
  }
  if (forbidden.has(value.effort)) {
    return {
      problem: `${where} has effort ${JSON.stringify(value.effort)}, which forbidden_efforts lists`,
    };
  }
  const base: ReviewKitBaseRunner = {
    ...(driver === undefined ? {} : { driver }),
    model: value.model,
    effort: value.effort,
    ...(effortOption === undefined ? {} : { effortOption }),
  };
  if (Object.hasOwn(value, "fallback")) {
    const fb = parseRunner(value.fallback, `${where}.fallback`, forbidden, false);
    if ("problem" in fb) return fb;
    if (runnerIdentity(fb.runner) === runnerIdentity(base)) {
      return { problem: `${where}.fallback must differ from ${where}` };
    }
    return { runner: { ...base, fallback: fb.runner } };
  }
  return { runner: base };
}

/**
 * Parse `.github/review-kit.json` text. Returns the parsed config or a plain error message naming
 * every problem; never throws.
 */
export function parseReviewKitConfig(
  text: string,
  rel = REVIEW_KIT_PATH,
): ReviewKitConfig | string {
  if (text.trim() === "") {
    return `the kit settings ${rel} are empty: write {"version": ${SETTINGS_VERSION}} for the defaults, or delete the file`;
  }
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch (error) {
    return `the kit settings ${rel} are not JSON: ${error instanceof Error ? error.message : String(error)}`;
  }
  if (!isRecord(raw)) {
    return `the kit settings ${rel} must be a JSON object`;
  }
  const ver = Object.hasOwn(raw, "version") ? raw.version : null;
  if (typeof ver !== "number" || !Number.isInteger(ver) || ver !== SETTINGS_VERSION) {
    const newer = typeof ver === "number" && Number.isInteger(ver) && ver > SETTINGS_VERSION;
    return `the kit settings ${rel} have version ${JSON.stringify(ver)}; this kit reads version ${SETTINGS_VERSION}${newer ? ": update the kit" : ""}`;
  }

  const problems: string[] = [];
  for (const key of Object.keys(raw)) {
    if (!KNOWN_KEY_SET.has(key)) {
      problems.push(`unknown key ${JSON.stringify(key)} (known: ${KNOWN_KEYS.join(", ")})`);
    }
  }

  const rawForbidden = Object.hasOwn(raw, "forbidden_efforts")
    ? raw.forbidden_efforts
    : DEFAULT_FORBIDDEN_EFFORTS;
  let forbiddenList: ReadonlyArray<string> = [];
  if (Array.isArray(rawForbidden) && rawForbidden.every((x) => typeof x === "string")) {
    forbiddenList = rawForbidden;
  } else {
    problems.push("forbidden_efforts must be a list of effort names");
  }
  const forbidden = new Set(forbiddenList);

  const explicitRunner = Object.hasOwn(raw, "runner");
  const parsedRunner = explicitRunner
    ? parseRunner(raw.runner, "runner", forbidden, true)
    : { runner: DEFAULT_RUNNER };
  if ("problem" in parsedRunner) problems.push(parsedRunner.problem);

  const parsedAudit = Object.hasOwn(raw, "audit_runner")
    ? parseRunner(raw.audit_runner, "audit_runner", forbidden, true)
    : { runner: DEFAULT_AUDIT_RUNNER };
  if ("problem" in parsedAudit) problems.push(parsedAudit.problem);

  const explicitLensRunners = Object.hasOwn(raw, "lens_runners");
  const lensRunners: Record<string, ReviewKitRunner> = Object.create(null);
  if (explicitLensRunners) {
    if (!isRecord(raw.lens_runners)) {
      problems.push('lens_runners must be an object {"<lens name>": {"model", "effort"}}');
    } else {
      for (const [name, entry] of Object.entries(raw.lens_runners)) {
        const parsed = parseRunner(entry, `lens_runners.${name}`, forbidden, true);
        if ("problem" in parsed) problems.push(parsed.problem);
        else lensRunners[name] = parsed.runner;
      }
    }
  }

  const weightRunners: Partial<Record<ReviewWeight, ReviewKitWeightEntry>> = {
    critical: DEFAULT_CRITICAL_RUNNER,
  };
  const explicitWeights = new Set<ReviewWeight>();
  if (Object.hasOwn(raw, "weight_runners")) {
    if (!isRecord(raw.weight_runners)) {
      problems.push(
        'weight_runners must be an object {"<weight>": <runner or non-empty list of runners>}',
      );
    } else {
      for (const [weight, entry] of Object.entries(raw.weight_runners)) {
        if (!WEIGHTS.includes(weight as ReviewWeight)) {
          problems.push(
            `weight_runners has ${JSON.stringify(weight)}, which is no weight (${WEIGHTS.join(", ")})`,
          );
        }
        const where = `weight_runners.${weight}`;
        if (Array.isArray(entry)) {
          if (entry.length === 0) {
            problems.push(`${where} must be a runner or a non-empty list of runners`);
          } else {
            const list: ReviewKitRunner[] = [];
            entry.forEach((item, index) => {
              const parsed = parseRunner(item, `${where}[${index}]`, forbidden, true);
              if ("problem" in parsed) problems.push(parsed.problem);
              else list.push(parsed.runner);
            });
            if (WEIGHTS.includes(weight as ReviewWeight)) {
              weightRunners[weight as ReviewWeight] = list;
              explicitWeights.add(weight as ReviewWeight);
            }
          }
        } else {
          const parsed = parseRunner(entry, where, forbidden, true);
          if ("problem" in parsed) problems.push(parsed.problem);
          else if (WEIGHTS.includes(weight as ReviewWeight)) {
            weightRunners[weight as ReviewWeight] = parsed.runner;
            explicitWeights.add(weight as ReviewWeight);
          }
        }
      }
    }
  } else {
    // Check default critical runner against custom forbidden_efforts, matching review_kit.py.
    const parsedDefaultCritical = parseRunner(
      DEFAULT_CRITICAL_RUNNER,
      "weight_runners.critical",
      forbidden,
      true,
    );
    if ("problem" in parsedDefaultCritical) problems.push(parsedDefaultCritical.problem);
  }
  if (
    !explicitWeights.has("critical") &&
    Object.hasOwn(raw, "weight_runners") &&
    isRecord(raw.weight_runners)
  ) {
    const parsedDefaultCritical = parseRunner(
      DEFAULT_CRITICAL_RUNNER,
      "weight_runners.critical",
      forbidden,
      true,
    );
    if ("problem" in parsedDefaultCritical) problems.push(parsedDefaultCritical.problem);
  }

  const queueConfig = Object.hasOwn(raw, "queue_config")
    ? raw.queue_config
    : ".github/pr-queue.json";
  if (typeof queueConfig !== "string" || queueConfig.length === 0) {
    problems.push("queue_config must be the repo-relative path of the queue config");
  }

  const lensRounds = Object.hasOwn(raw, "lens_rounds") ? raw.lens_rounds : 2;
  if (
    typeof lensRounds !== "number" ||
    !Number.isInteger(lensRounds) ||
    lensRounds < 1 ||
    lensRounds > 20
  ) {
    problems.push("lens_rounds must be a whole number 1-20");
  }

  const minors = Object.hasOwn(raw, "minors") ? raw.minors : "same-round";
  if (typeof minors !== "string" || !MINORS_VALUES.has(minors)) {
    problems.push("minors must be one of issue, same-round");
  }

  const stateQuestion = Object.hasOwn(raw, "state_question")
    ? raw.state_question
    : DEFAULT_STATE_QUESTION;
  const trimmedLen =
    typeof stateQuestion === "string" ? Array.from(stateQuestion.trim()).length : 0;
  if (typeof stateQuestion !== "string" || trimmedLen < 20 || trimmedLen > 600) {
    problems.push("state_question must be text of 20-600 characters (it cannot be emptied)");
  }

  if (problems.length > 0) {
    return `the kit settings ${rel}: ${problems.join("; ")}`;
  }

  return {
    version: SETTINGS_VERSION,
    queueConfig: queueConfig as string,
    runner: "runner" in parsedRunner ? parsedRunner.runner : DEFAULT_RUNNER,
    weightRunners,
    lensRunners,
    auditRunner: "runner" in parsedAudit ? parsedAudit.runner : DEFAULT_AUDIT_RUNNER,
    forbiddenEfforts: forbiddenList,
    lensRounds: lensRounds as number,
    minors: minors as "same-round" | "issue",
    stateQuestion: stateQuestion as string,
    explicitWeights,
    explicitRunner,
    explicitLensRunners,
  };
}

const isRunnerList = (entry: ReviewKitWeightEntry): entry is ReadonlyArray<ReviewKitRunner> =>
  Array.isArray(entry);

/**
 * Assign each lens in `lenses` (in rule order) to its runner from `config`, matching
 * `review_kit.assign_runners`: `lens_runners` wins without advancing the tier slot; an ordered list
 * in `weight_runners[weight]` cycles across the remaining lenses.
 */
export function assignReviewKitRunners(
  config: ReviewKitConfig,
  lenses: ReadonlyArray<string>,
  weight: ReviewWeight,
): Map<string, ReviewKitRunner> {
  const tier = Object.hasOwn(config.weightRunners, weight)
    ? config.weightRunners[weight]
    : undefined;
  const out = new Map<string, ReviewKitRunner>();
  let slot = 0;
  for (const name of lenses) {
    if (Object.hasOwn(config.lensRunners, name)) {
      out.set(name, config.lensRunners[name]!);
    } else if (tier !== undefined && isRunnerList(tier)) {
      out.set(name, tier[slot % tier.length]!);
      slot += 1;
    } else if (tier !== undefined) {
      out.set(name, tier);
    } else {
      out.set(name, config.runner);
    }
  }
  return out;
}
