/**
 * Fork: the known-flake list, read at the pull request's base so a pull request cannot list its own red. A head red
 * only in listed tests (open issue, unchanged by the pull request) is still worth reading; merging still needs green.
 */

/** Where the list lives in the repository, read at the pull request's base. */
export const KNOWN_FLAKES_PATH = ".github/fork-known-flakes.json";

/** The list as read: the flaky tests, and the checks that fail only because another part failed. */
export interface KnownFlakeList {
  readonly flakes: ReadonlyArray<KnownFlake>;
  /**
   * Checks that only gather the others' results (a job that needs every other job and fails when one did): a red
   * one is read past when another part is red too, never alone.
   */
  readonly rollups: ReadonlyArray<string>;
  /**
   * Jobs (a shard number after the name left out) whose test step is one Vitest process. In any other job another
   * process of the step may have failed without an annotation, so its Vitest errors never name all that failed.
   */
  readonly oneProcess: ReadonlyArray<string>;
}

export interface KnownFlake {
  /** The test file's repository path, exactly as CI names it (no globs). */
  readonly test: string;
  /** The one flaky test in it, as Vitest's annotation titles it after the file; absent: any test of the file. */
  readonly name?: string;
  /** The open issue that tracks its fix. */
  readonly issue: number;
  readonly note?: string;
}

/** One failed test as CI names it; `name` null: only its file is known (the fork runner runs whole files). */
export interface FailedTest {
  readonly file: string;
  readonly name: string | null;
}

/** One failed part of a head's CI (a job or a check) and the tests it says failed; null: it names none. */
export interface RedPart {
  readonly where: string;
  readonly tests: ReadonlyArray<FailedTest> | null;
}

/** "pull": the number is a pull request, not an issue. */
export type IssueState = "open" | "closed" | "pull";

export interface RedHeadInput {
  readonly flakes: ReadonlyArray<KnownFlake>;
  /** The list's rollup checks (KnownFlakeList.rollups); absent: none. */
  readonly rollups?: ReadonlyArray<string>;
  /** Every failed part of the head's CI. */
  readonly failures: ReadonlyArray<RedPart>;
  /** The paths the pull request changes (`changedPaths` of base...head). */
  readonly changed: ReadonlyArray<string>;
  /** The listed issues' states; an issue missing here was not read. */
  readonly issues: ReadonlyMap<number, IssueState>;
}

export type RedHeadVerdict =
  /** `past`: each failed test read past, with the issue that tracks it. */
  | {
      readonly readable: true;
      readonly past: ReadonlyArray<FailedTest & { readonly issue: number }>;
    }
  /** `unjudged`: the red itself was not judged (a read failed, or the list is refused). */
  | {
      readonly readable: false;
      readonly reasons: ReadonlyArray<string>;
      readonly unjudged?: true;
    };

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const GLOB = /[*?[\]{}]/u;

/** Why `path` is not a plain repository path of a file, or null when it is one. */
function pathProblem(path: string): string | null {
  if (path.length === 0) return "is empty";
  if (path.trim() !== path) return "has spaces around it";
  if (path.startsWith("/")) return "is not a repository path (it starts with /)";
  if (path.includes("\\")) return "has a backslash (write / between folders)";
  if (GLOB.test(path)) return "has a glob character (list each test file by its path)";
  if (path.split("/").some((part) => part === "" || part === "." || part === ".."))
    return "has an empty, . or .. folder";
  return null;
}

/** The list's check names under `key` (absent: none), or why they cannot be used. */
function checkNames(
  raw: Readonly<Record<string, unknown>>,
  key: "rollups" | "oneProcess",
): ReadonlyArray<string> | string {
  const listed = raw[key] ?? [];
  if (!Array.isArray(listed)) return `\`${key}\` is not a list`;
  const names: string[] = [];
  for (const [index, name] of listed.entries()) {
    if (typeof name !== "string" || name.trim() === "" || name.trim() !== name)
      return `${key}[${index}] is not a check name`;
    if (names.includes(name)) return `${key}[${index}] ${name} is listed twice`;
    names.push(name);
  }
  return names;
}

/**
 * The list, or why it cannot be used. A missing file (null) is an empty list: no red counts as a flake. A file that
 * is there but wrong is refused as a whole, so a typo never lets a test through.
 */
export function parseKnownFlakes(text: string | null): KnownFlakeList | string {
  if (text === null) return { flakes: [], rollups: [], oneProcess: [] };
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch (error) {
    return `it is not JSON (${error instanceof Error ? error.message : String(error)})`;
  }
  if (!isRecord(raw)) return "it is not a JSON object";
  const extra = Object.keys(raw).filter(
    (key) => !["version", "flakes", "rollups", "oneProcess"].includes(key),
  );
  if (extra.length > 0) return `it has keys this version does not know: ${extra.join(", ")}`;
  if (raw.version !== 1) return "`version` is not 1";
  if (!Array.isArray(raw.flakes)) return "`flakes` is not a list";
  const rollups = checkNames(raw, "rollups");
  if (typeof rollups === "string") return rollups;
  const oneProcess = checkNames(raw, "oneProcess");
  if (typeof oneProcess === "string") return oneProcess;
  const flakes: KnownFlake[] = [];
  for (const [index, entry] of raw.flakes.entries()) {
    const at = `flakes[${index}]`;
    if (!isRecord(entry)) return `${at} is not an object`;
    const unknown = Object.keys(entry).filter(
      (key) => !["test", "name", "issue", "note"].includes(key),
    );
    if (unknown.length > 0)
      return `${at} has keys this version does not know: ${unknown.join(", ")}`;
    if (typeof entry.test !== "string") return `${at}.test is not a path`;
    const problem = pathProblem(entry.test);
    if (problem !== null) return `${at}.test ${JSON.stringify(entry.test)} ${problem}`;
    if (typeof entry.issue !== "number" || !Number.isSafeInteger(entry.issue) || entry.issue < 1)
      return `${at}.issue is not an issue number`;
    if (entry.note !== undefined && typeof entry.note !== "string") return `${at}.note is not text`;
    const name = entry.name;
    if (name !== undefined && (typeof name !== "string" || name.trim() === ""))
      return `${at}.name is not a test's name`;
    // An entry for the whole file beside one for a test in it: the narrower one would mean nothing.
    const twice = flakes.some(
      (flake) =>
        flake.test === entry.test &&
        (flake.name === undefined || name === undefined || flake.name === name),
    );
    if (twice) return `${at}.test ${entry.test} is listed twice`;
    flakes.push({
      test: entry.test,
      ...(name === undefined ? {} : { name }),
      issue: entry.issue,
      ...(entry.note === undefined ? {} : { note: entry.note }),
    });
  }
  return { flakes, rollups, oneProcess };
}

/** The issues to read for `judgeRedHead`, each once, in list order. */
export const flakeIssues = (flakes: ReadonlyArray<KnownFlake>): ReadonlyArray<number> => [
  ...new Set(flakes.map((flake) => flake.issue)),
];

/** Whether a list entry is for this failed test; an entry that names one test never covers a file alone. */
export const covers = (flake: KnownFlake, failed: FailedTest) =>
  flake.test === failed.file && (flake.name === undefined || flake.name === failed.name);

/** A failed test in words: `file > test`, or the file alone. */
export const failedTestText = ({ file, name }: FailedTest) =>
  name === null ? file : `${file} > ${name}`;

/** Every path a base...head change row names (`[status, path]` or `[R|C<score>, old, new]`): both sides of a move. */
export const changedPaths = (rows: ReadonlyArray<ReadonlyArray<string>>): ReadonlyArray<string> => [
  ...new Set(rows.flatMap((row) => row.slice(1))),
];

/**
 * Whether a red head is still worth reading: every failed part names its failed tests, and each of them is listed,
 * its issue is read as open, and the pull request does not change it. Any other red (a part that names no test, an
 * unlisted test, a closed or unread issue, a listed test the pull request changes) leaves it red, with every reason.
 */
export function judgeRedHead(input: RedHeadInput): RedHeadVerdict {
  const changed = new Set(input.changed);
  const reasons: string[] = [];
  const past = new Map<string, FailedTest & { readonly issue: number }>();
  if (input.failures.length === 0) reasons.push("no failed part of its CI was read");
  const rollups = new Set(input.rollups ?? []);
  const own = input.failures.filter((part) => !rollups.has(part.where));
  if (input.failures.length > 0 && own.length === 0) {
    for (const part of input.failures)
      reasons.push(`${part.where} failed and no other part did, so its red is its own`);
  }
  for (const part of own) {
    if (part.tests === null || part.tests.length === 0) {
      reasons.push(`${part.where} failed without naming a failed test`);
      continue;
    }
    for (const failed of part.tests) {
      const test = failedTestText(failed);
      const flake = input.flakes.find((entry) => covers(entry, failed));
      if (flake === undefined) {
        reasons.push(`${test} failed in ${part.where} and is not on the known-flake list`);
        continue;
      }
      const state = input.issues.get(flake.issue);
      if (state === "closed") {
        reasons.push(
          `${test} failed in ${part.where}; its issue #${flake.issue} is closed, so fix it first`,
        );
      } else if (state === "pull") {
        reasons.push(
          `${test} failed in ${part.where}; #${flake.issue} is a pull request, not an issue`,
        );
      } else if (state === undefined) {
        reasons.push(
          `${test} failed in ${part.where}; its issue #${flake.issue} could not be read`,
        );
      } else if (changed.has(failed.file)) {
        reasons.push(
          `${test} failed in ${part.where}, and this pull request changes it, so its red may be real`,
        );
      } else {
        past.set(test, { ...failed, issue: flake.issue });
      }
    }
  }
  if (reasons.length > 0) return { readable: false, reasons: [...new Set(reasons)] };
  return { readable: true, past: [...past.values()] };
}

/** One annotation of a check run, as GitHub lists it (its file is a repository path). */
export interface CheckAnnotation {
  readonly level: string;
  readonly path: string;
  readonly title: string | null;
  readonly message: string;
}

/** One failed check run of the head, as GitHub gave it. */
export interface RedCheck {
  readonly name: string;
  readonly conclusion: string;
  /** Each step's conclusion (GitHub Actions); null: no steps were read (another app's check, or not a failure). */
  readonly steps: ReadonlyArray<string | null> | null;
  readonly annotations: ReadonlyArray<CheckAnnotation>;
}

/** GitHub keeps at most this many error annotations of one step: as many may mean some were dropped. */
const STEP_ERRORS_KEPT = 10;

/** The runner's own line for each failed step: names no test. */
const STEP_EXIT = /^Process completed with exit code \d+\.$/u;
/** A Vitest failure's title: `[project] ` optional, the file from the package, then ` > ` and the test. */
const VITEST_TITLE = /^(?:\[[^\]]+\] )?(\S+) > (.+)$/su;

const escapeRegExp = (text: string) => text.replaceAll(/[.*+?^${}()|[\]\\]/gu, "\\$&");

/** The failed test one failure annotation names, or null when it is no failed test (a list problem, a crash). */
function testOf(annotation: CheckAnnotation): FailedTest | null {
  const { path, title, message } = annotation;
  // fork-ci-tests.cjs: `<file>[ --run <label>] failed (exit N)` or `... timed out after N s`; nothing else it says.
  const runner = new RegExp(
    `^${escapeRegExp(path)}(?: --run .+)? (?:failed \\(exit [^)]+\\)|timed out after [0-9.]+ s)$`,
    "u",
  );
  if ((title ?? "") === "" && runner.test(message)) return { file: path, name: null };
  const vitest = VITEST_TITLE.exec(title ?? "");
  if (vitest === null || (path !== vitest[1] && !path.endsWith(`/${vitest[1]}`))) return null;
  return { file: path, name: vitest[2]! };
}

/**
 * The failed part one red check is: the tests it names, only when the job ended "failure" (not cancelled or timed
 * out) in exactly one step and every error it annotated is a failed test. Vitest errors count only in a `oneProcess`
 * job; the fork runner names every file it ran that failed, so its errors count in any. Any other red names none.
 */
export function redPartOf(check: RedCheck, oneProcess: ReadonlyArray<string>): RedPart {
  const none = { where: check.name, tests: null };
  if (check.conclusion !== "failure" || check.steps === null) return none;
  if (check.steps.filter((step) => step === "failure").length !== 1) return none;
  const errors = check.annotations.filter(
    (annotation) => annotation.level === "failure" && !STEP_EXIT.test(annotation.message),
  );
  if (errors.length === 0 || errors.length >= STEP_ERRORS_KEPT) return none;
  const job = check.name.replace(/ \d+$/u, "");
  const single = oneProcess.includes(check.name) || oneProcess.includes(job);
  const tests = new Map<string, FailedTest>();
  for (const annotation of errors) {
    const test = testOf(annotation);
    if (test === null || (test.name !== null && !single)) return none;
    tests.set(failedTestText(test), test);
  }
  return { where: check.name, tests: [...tests.values()] };
}
