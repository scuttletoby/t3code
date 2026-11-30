/**
 * Fork: the known-flake list, read at the pull request's base so a pull request cannot list its own red. A head red
 * only in listed tests (open issue, unchanged by the pull request) is still worth reading; merging still needs green.
 */

/** Where the list lives in the repository, read at the pull request's base. */
export const KNOWN_FLAKES_PATH = ".github/fork-known-flakes.json";

export interface KnownFlake {
  /** The test file's repository path, exactly as CI names it (no globs). */
  readonly test: string;
  /** The open issue that tracks its fix. */
  readonly issue: number;
  readonly note?: string;
}

/** One failed part of a head's CI (a job or a check) and the test files it says failed; null: it names none. */
export interface RedPart {
  readonly where: string;
  readonly tests: ReadonlyArray<string> | null;
}

export type IssueState = "open" | "closed";

export interface RedHeadInput {
  readonly flakes: ReadonlyArray<KnownFlake>;
  /** Every failed part of the head's CI. */
  readonly failures: ReadonlyArray<RedPart>;
  /** The paths the pull request changes (`changedPaths` of base...head). */
  readonly changed: ReadonlyArray<string>;
  /** The listed issues' states; an issue missing here was not read. */
  readonly issues: ReadonlyMap<number, IssueState>;
}

export type RedHeadVerdict =
  | { readonly readable: true; readonly flakes: ReadonlyArray<KnownFlake> }
  | { readonly readable: false; readonly reasons: ReadonlyArray<string> };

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

/**
 * The list, or why it cannot be used. A missing file (null) is an empty list: no red counts as a flake. A file that
 * is there but wrong is refused as a whole, so a typo never lets a test through.
 */
export function parseKnownFlakes(text: string | null): ReadonlyArray<KnownFlake> | string {
  if (text === null) return [];
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch (error) {
    return `it is not JSON (${error instanceof Error ? error.message : String(error)})`;
  }
  if (!isRecord(raw)) return "it is not a JSON object";
  const extra = Object.keys(raw).filter((key) => key !== "version" && key !== "flakes");
  if (extra.length > 0) return `it has keys this version does not know: ${extra.join(", ")}`;
  if (raw.version !== 1) return "`version` is not 1";
  if (!Array.isArray(raw.flakes)) return "`flakes` is not a list";
  const flakes: KnownFlake[] = [];
  const seen = new Set<string>();
  for (const [index, entry] of raw.flakes.entries()) {
    const at = `flakes[${index}]`;
    if (!isRecord(entry)) return `${at} is not an object`;
    const unknown = Object.keys(entry).filter((key) => !["test", "issue", "note"].includes(key));
    if (unknown.length > 0)
      return `${at} has keys this version does not know: ${unknown.join(", ")}`;
    if (typeof entry.test !== "string") return `${at}.test is not a path`;
    const problem = pathProblem(entry.test);
    if (problem !== null) return `${at}.test ${JSON.stringify(entry.test)} ${problem}`;
    if (typeof entry.issue !== "number" || !Number.isSafeInteger(entry.issue) || entry.issue < 1)
      return `${at}.issue is not an issue number`;
    if (entry.note !== undefined && typeof entry.note !== "string") return `${at}.note is not text`;
    if (seen.has(entry.test)) return `${at}.test ${entry.test} is listed twice`;
    seen.add(entry.test);
    flakes.push({
      test: entry.test,
      issue: entry.issue,
      ...(entry.note === undefined ? {} : { note: entry.note }),
    });
  }
  return flakes;
}

/** The issues to read for `judgeRedHead`, each once, in list order. */
export const flakeIssues = (flakes: ReadonlyArray<KnownFlake>): ReadonlyArray<number> => [
  ...new Set(flakes.map((flake) => flake.issue)),
];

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
  const byTest = new Map(input.flakes.map((flake) => [flake.test, flake]));
  const changed = new Set(input.changed);
  const reasons: string[] = [];
  const used = new Map<string, KnownFlake>();
  if (input.failures.length === 0) reasons.push("no failed part of its CI was read");
  for (const part of input.failures) {
    if (part.tests === null || part.tests.length === 0) {
      reasons.push(`${part.where} failed without naming a failed test`);
      continue;
    }
    for (const test of part.tests) {
      const flake = byTest.get(test);
      if (flake === undefined) {
        reasons.push(`${test} failed in ${part.where} and is not on the known-flake list`);
        continue;
      }
      const state = input.issues.get(flake.issue);
      if (state === "closed") {
        reasons.push(
          `${test} failed in ${part.where}; its issue #${flake.issue} is closed, so fix it first`,
        );
      } else if (state === undefined) {
        reasons.push(
          `${test} failed in ${part.where}; its issue #${flake.issue} could not be read`,
        );
      } else if (changed.has(test)) {
        reasons.push(
          `${test} failed in ${part.where}, and this pull request changes it, so its red may be real`,
        );
      } else {
        used.set(test, flake);
      }
    }
  }
  if (reasons.length > 0) return { readable: false, reasons: [...new Set(reasons)] };
  return { readable: true, flakes: [...used.values()] };
}
