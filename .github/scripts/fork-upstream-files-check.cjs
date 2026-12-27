// Usage: [--config-ref <rev>] <base> <head> <files> also runs the test-name ratchet.
// --light-pr <number> <main> only checks guarded files on HEAD^1..HEAD.
// Compare git tree entries from the merge-base to exclude upstream changes reaching main through fork-follow.

const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const { parseRawDiff } = require("./fork-schema-check.cjs");

// An edit passes for the one pull request (number from the Actions event) an entry names. Read at
// <rev> only (CI: the default branch), so a pull request cannot approve itself. A run without a pull
// request (Fork tests full over main's commits) applies the entries of the pull requests merged in
// its range instead: see approvedInRange.
const APPROVALS = ".github/fork-upstream-files-approvals.json";

function git(args) {
  return execFileSync("git", ["-c", "core.quotePath=false", ...args], {
    encoding: "utf8",
    maxBuffer: 512 * 1024 * 1024,
  });
}

/** The tree entry of `file` in `rev` ("<mode> <type> <sha>"), or undefined when absent. */
function entryAt(rev, file) {
  const record = git(["ls-tree", "-z", "--full-tree", rev, "--", file]).split("\0")[0];
  const match = record.match(/^(\d+ \w+ [0-9a-f]+)\t(.+)$/s);
  return match && match[2] === file ? match[1] : undefined;
}

/** The list from the config line(s): paths separated by whitespace, each once. */
const parseList = (args) => [...new Set(args.join(" ").split(/\s+/).filter(Boolean))];

/**
 * One reason per refused file. `listed`: the guarded paths. `changed`: paths the branch changes
 * (merge-base to head). `atBase`/`atHead`: a path's tree entry there (undefined when absent).
 * `approved`: paths this pull request may edit (a content edit only; a delete, rename or mode change
 * stays refused). `onApproved(file)` is called for each approved edit.
 */
function findUpstreamFileChanges(
  listed,
  changed,
  { atBase, atHead, approved = new Set(), onApproved = () => {} },
) {
  const reasons = [];
  const touched = new Set(changed);
  for (const file of listed) {
    const base = atBase(file);
    // A listed file main does not have guards nothing: the list is out of date (upstream moved or
    // removed it). Fail closed, so the guard is never silently empty.
    if (base === undefined) {
      reasons.push(
        `${file}: listed, but main does not have it (upstream moved or removed it?). Update the ` +
          "list in .github/workflows/fork-checks.yml (a guard file: the merge gate requires its " +
          "critical review).",
      );
      continue;
    }
    // A directory (or submodule) never shows up as one changed path, so edits inside it would pass.
    if (base.split(" ")[1] !== "blob") {
      reasons.push(
        `${file}: listed, but on main it is not a file. List files only, in ` +
          ".github/workflows/fork-checks.yml (a guard file: the merge gate requires its critical " +
          "review).",
      );
      continue;
    }
    if (!touched.has(file)) continue;
    const head = atHead(file);
    // The branch carries main's copy (e.g. it sits on the same upstream as main, reached another
    // way): it changes nothing main does not already have.
    if (head === base) continue;
    const [mode, type, blob] = base.split(" ");
    const now = head?.split(" ") ?? [];
    // An approval covers a content edit only: never a mode or type change (symlink, folder) with it.
    const what =
      head === undefined
        ? "deletes or renames it"
        : now[2] === blob
          ? "changes its file mode"
          : now[0] === mode && now[1] === type
            ? "changes it"
            : "changes it and its file mode or type";
    if (what === "changes it" && approved.has(file)) {
      onApproved(file);
      continue;
    }
    reasons.push(`${file}: this branch ${what}`);
  }
  return reasons;
}

/**
 * The approvals file's entries, checked: `{ approvals: [{ pr, files, decision }] }`. `text` undefined
 * (no file) is no approvals. Throws on anything else malformed, so a broken file fails closed.
 */
function parseApprovals(text) {
  if (text === undefined) return [];
  const data = JSON.parse(text);
  if (!data || !Array.isArray(data.approvals)) throw new Error("no approvals list");
  for (const [index, entry] of data.approvals.entries()) {
    const ok =
      entry &&
      Number.isSafeInteger(entry.pr) &&
      entry.pr > 0 &&
      Array.isArray(entry.files) &&
      entry.files.length > 0 &&
      entry.files.every((file) => typeof file === "string" && file !== "") &&
      typeof entry.decision === "string" &&
      /^https:\/\/\S+$/.test(entry.decision);
    if (!ok) {
      throw new Error(
        `entry ${index} needs pr (a number), files (paths) and decision (the decision's https link)`,
      );
    }
  }
  return data.approvals;
}

/** path -> decision link, for the files the approvals let pull request `pr` edit. */
function approvedFor(approvals, pr) {
  const approved = new Map();
  if (!Number.isSafeInteger(pr)) return approved;
  for (const entry of approvals) {
    if (entry.pr !== pr) continue;
    for (const file of entry.files) approved.set(file, entry.decision);
  }
  return approved;
}

/**
 * The pull request a main commit came from, by its subject: the "(#N)" a squash merge puts last, or
 * "Merge pull request #N". undefined for a commit with none (a direct push, an upstream commit's
 * own number is not last after the fork's). No API call, so it costs no GitHub quota.
 */
function subjectPullRequest(subject) {
  const match = subject.match(/\(#(\d+)\)\s*$/) ?? subject.match(/^Merge pull request #(\d+)\b/);
  const number = match ? Number(match[1]) : undefined;
  return Number.isSafeInteger(number) && number > 0 ? number : undefined;
}

/**
 * For a run without a pull request (Fork tests full over main's commits): path -> what approved it, for
 * each of `files` whose every changing commit in the range (`subjectsFor(file)`: the subjects of
 * the first-parent commits that change it) came from a pull request an entry approves for that
 * file. One commit without an approved pull request, or no commit found, leaves the file refused.
 */
function approvedInRange(approvals, files, subjectsFor) {
  const approved = new Map();
  for (const file of files) {
    const prs = [...new Set(subjectsFor(file).map(subjectPullRequest))];
    if (prs.length === 0) continue;
    const links = prs.map((pr) => approvedFor(approvals, pr).get(file));
    if (links.every(Boolean)) {
      approved.set(file, prs.map((pr, i) => `for #${pr} by ${links[i]}`).join(", "));
    }
  }
  return approved;
}

/** The pull request number of the Actions event, or undefined (no event, or not a pull request). */
function eventPullRequest(eventPath = process.env.GITHUB_EVENT_PATH) {
  if (!eventPath) return undefined;
  const number = JSON.parse(fs.readFileSync(eventPath, "utf8"))?.pull_request?.number;
  return Number.isSafeInteger(number) ? number : undefined;
}

/** The text of `file` at `rev`, or undefined when `rev` does not have it. */
function textAt(rev, file) {
  if (entryAt(rev, file) === undefined) return undefined;
  return git(["show", `${rev}:${file}`]);
}

/** `[--config-ref <rev>] <base> <head> <files...>` as { configRef, positional }. */
function parseArgs(argv) {
  if (argv[0] !== "--config-ref") return { configRef: undefined, positional: argv };
  return { configRef: argv[1], positional: argv.slice(2) };
}

// A dispatched head run has no pull_request event. Never infer its number from commit subjects.
function lightPullRequest(number, mainRef) {
  const pr = Number(number);
  if (!Number.isSafeInteger(pr) || pr <= 0 || !mainRef) {
    console.error("Usage: fork-upstream-files-check.cjs --light-pr <number> <main>");
    return 2;
  }
  const workflow = git(["show", `${mainRef}:.github/workflows/fork-checks.yml`]);
  const lists = [...workflow.matchAll(/^ +UPSTREAM_FILES: (.+)$/gm)];
  if (lists.length !== 1 || !lists[0][1].trim()) {
    console.error("Expected one nonempty UPSTREAM_FILES line in main's fork-checks.yml");
    return 1;
  }
  return main(["--config-ref", mainRef, "HEAD^1", "HEAD", lists[0][1]], pr);
}

function main(argv, pullRequest) {
  const { configRef, positional } = parseArgs(argv);
  const [base, head, ...rest] = positional;
  const listed = parseList(rest);
  if (!base || !head || listed.length === 0 || (argv[0] === "--config-ref" && !configRef)) {
    console.error(
      "Usage: fork-upstream-files-check.cjs [--config-ref <rev>] <base> <head> <files (whitespace-separated)>",
    );
    return 2;
  }
  const mergeBase = git(["merge-base", base, head]).trim();
  let approved = new Map();
  if (configRef) {
    let approvals;
    let pr;
    try {
      approvals = parseApprovals(textAt(configRef, APPROVALS));
      pr = pullRequest ?? eventPullRequest();
    } catch (error) {
      console.error(
        `${APPROVALS} at ${configRef} cannot be read: ${error instanceof Error ? error.message : error}`,
      );
      return 1;
    }
    approved =
      pr === undefined
        ? approvedInRange(approvals, listed, (file) =>
            git(["log", "--first-parent", "--format=%s", `${mergeBase}..${head}`, "--", file])
              .split("\n")
              .filter(Boolean),
          )
        : new Map(
            [...approvedFor(approvals, pr)].map(([file, link]) => [
              file,
              `for this pull request by ${link}`,
            ]),
          );
  }
  const changed = parseRawDiff(
    git(["diff", "--raw", "-z", "--no-abbrev", "--no-renames", "--no-ext-diff", mergeBase, head]),
  ).map((entry) => entry.path);
  const reasons = findUpstreamFileChanges(listed, changed, {
    atBase: (file) => entryAt(base, file),
    atHead: (file) => entryAt(head, file),
    approved: new Set(approved.keys()),
    onApproved: (file) => console.log(`${file}: changed, approved ${approved.get(file)}`),
  });
  if (reasons.length === 0) {
    console.log(
      `No upstream file changes (${listed.length} listed files, ${changed.length} changed files checked).`,
    );
    return 0;
  }
  console.error("Fork changes must leave these upstream files exactly as upstream has them:");
  for (const reason of reasons) console.error(`- ${reason}`);
  console.error(
    "Put the change in a file of the fork's own (its own layer, toolkit or budget file). If this " +
      "branch sits on an older main, rebase it onto main first. These files change only through " +
      "fork-follow's rebase onto upstream; to let the fork edit one, first take it off the list in " +
      ".github/workflows/fork-checks.yml, in a pull request of its own (a guard file: the merge " +
      "gate requires its critical review). To let one pull request edit one, an approved entry in " +
      `${APPROVALS} must reach main first, in a pull request of its own (also a guard file).`,
  );
  return 1;
}

module.exports = {
  approvedFor,
  approvedInRange,
  findUpstreamFileChanges,
  parseApprovals,
  parseArgs,
  parseList,
  subjectPullRequest,
};

function run(argv) {
  if (argv[0] === "--light-pr") return lightPullRequest(argv[1], argv[2]);
  // Fork checks' step runs this script, and with it the test-name ratchet on the same <base> <head>
  // (fork-test-names-check.cjs): a step of its own would be a workflow change. Each says its reasons.
  const files = main(argv);
  let names;
  try {
    names = require("./fork-test-names-check.cjs").main(parseArgs(argv).positional.slice(0, 2));
  } catch (error) {
    console.error(
      `fork-test-names-check crashed: ${error instanceof Error ? error.message : error}`,
    );
    names = 3;
  }
  return Math.max(files, names);
}

if (require.main === module) {
  process.exitCode = run(process.argv.slice(2));
}
