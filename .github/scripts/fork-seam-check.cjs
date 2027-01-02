// Usage: [--config-ref <rev>] [--approvals-ref <rev>] [--upstream <url> | --no-upstream] <base> <head> | --from-upstream [--after-rebase [--lowered-list <path>]] <upstream> <head>.
// Refuses <head>'s upstream-file changes beyond the list (.github/fork-seams.json, docs/fork/seams/): a PR defaults
// to the base's list. The light lane passes --config-ref HEAD --no-upstream to record lines with the change.
// --lowered-list writes the list as one JSON text; --write-list <path> writes one back and prints each path.

const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { check: checkFollowConfig } = require("./fork-follow-config.cjs");
const { APPROVALS, approvedEdits, readApprovals } = require("./fork-schema-check.cjs");

const CONFIG = ".github/fork-seams.json";
// Each "files" entry in a file of its own, <ENTRIES><upstream path>.json, so two pull requests that
// change different files' entries never edit the same lines. Outside .github: a path under
// .github/<folder>/ is a gate path, and an entry is reviewed like the list (the code lens).
const ENTRIES = "docs/fork/seams/";
const ENTRY_SUFFIX = ".json";
const ENTRIES_README = `${ENTRIES}README.md`;
// Upstream workflow files the fork deletes (fork-follow.sh keeps them deleted): with upstream's
// fork-*.yml, which fork-follow makes the fork delete (that list cannot name them), the only upstream
// files a change may delete.
const REMOVED = ".github/fork-removed-workflows.txt";
// Upstream, read from the list's commit (never the pull request's) only for a move to "files": the
// follow config's "upstream" (FOLLOW_FILE, the one place a fork names it), or on a commit from before
// that file the old UPSTREAM_FILE's git URL.
const FOLLOW_FILE = ".github/fork-follow.json";
const UPSTREAM_FILE = ".github/fork-upstream.json";
const REMOVED_PATH = /^\.github\/workflows\/[^/,\s]+\.ya?ml$/;
const FORK_WORKFLOW = /^\.github\/workflows\/fork-[^/]*\.ya?ml$/;
// Generated upstream files: the folder each is generated from, and the fork test that proves the
// file is the generator's output (a hand edit fails it). A fork route repeats upstream's lines
// (`} as any)`), so the file is not judged line by line when its folder changes too.
const GENERATED = new Map([
  [
    "apps/web/src/routeTree.gen.ts",
    { source: "apps/web/src/routes/", proof: "apps/web/src/forkRouteTree.test.ts" },
  ],
]);

function git(args, options = {}) {
  return execFileSync("git", ["-c", "core.quotePath=false", ...args], {
    encoding: "utf8",
    maxBuffer: 512 * 1024 * 1024,
    ...options,
  });
}

// One run's reads (withReads; none outside, so an in-process caller never meets a stale tree):
// each commit's tree from one `git ls-tree -r` (null when git cannot list it: its reads take the
// one-file path, which fails as before), and blob texts by id, many per `git cat-file --batch`.
let reads;

function treeAt(rev) {
  if (!reads.trees.has(rev)) {
    let tree = null;
    try {
      // Its stderr is kept: the one-file read below says the failure, once.
      const out = git(["ls-tree", "-r", "-z", "--full-tree", rev], { stdio: "pipe" });
      tree = new Map();
      for (const record of out.split("\0")) {
        if (record === "") continue;
        const match = record.match(/^\d+ (\w+) ([0-9a-f]+)\t(.+)$/s);
        // A record it cannot read would hide a path: the whole listing counts as failed.
        if (!match) throw new Error(`unreadable ls-tree record in ${rev}`);
        tree.set(match[3], { type: match[1], id: match[2] });
      }
    } catch {
      tree = null;
    }
    reads.trees.set(rev, tree);
  }
  return reads.trees.get(rev);
}

/** Every path `rev` has (blobs and submodules, as `git ls-tree -r --name-only` lists them). */
function pathsAt(rev) {
  const tree = reads ? treeAt(rev) : null;
  if (tree) return [...tree.keys()];
  return git(["ls-tree", "-r", "-z", "--name-only", rev]).split("\0").filter(Boolean);
}

/** True in a partial clone (CI fetches blob:none): a blob read that is not here is fetched then. */
function partialClone() {
  if (reads.partial === undefined) {
    try {
      const promisors = git(
        ["config", "--get-regexp", "^(remote\\..*\\.promisor|extensions\\.partialclone)$"],
        { stdio: "pipe" },
      );
      reads.partial = promisors.split("\n").some((line) => line !== "" && !/ false$/i.test(line));
    } catch {
      reads.partial = false; // Exit 1: no such key, so no promisor remote.
    }
  }
  return reads.partial;
}

// git fetches a missing blob when a read first asks for it, one at a time and once: a dropped
// connection fails the check. The shared helper fetches them all in one go, retried.
const GIT_RETRY_HELPER = `${__dirname}/fork-git-retry.sh`;

/** Fetches the blobs `ids` names that are not here, in one retried fetch. False: the fetch failed. */
function fetchBlobs(ids) {
  try {
    execFileSync("bash", ["-c", '. "$1" && git_fetch_blobs /dev/stdin', "bash", GIT_RETRY_HELPER], {
      input: `${ids.join("\n")}\n`,
      stdio: ["pipe", "ignore", "inherit"],
    });
    return true;
  } catch {
    return false;
  }
}

/**
 * Reads the blobs of `files` at each of `revs` in one `git cat-file --batch`, for textAt, after one
 * fetch of those a partial clone lacks. Reads only what is not read yet; a blob the batch does not
 * return is read alone when asked for, and if the fetch failed, every blob is.
 */
function prefetchTexts(revs, files) {
  if (!reads) return;
  const ids = new Set();
  for (const rev of revs) {
    const tree = treeAt(rev);
    if (!tree) continue;
    for (const file of files) {
      const entry = tree.get(file);
      if (entry?.type === "blob" && !reads.blobs.has(entry.id)) ids.add(entry.id);
    }
  }
  if (ids.size === 0) return;
  const wanted = [...ids];
  if (partialClone() && !fetchBlobs(wanted)) return;
  let out;
  try {
    out = execFileSync("git", ["cat-file", "--batch"], {
      input: `${wanted.join("\n")}\n`,
      maxBuffer: 512 * 1024 * 1024,
      stdio: "pipe",
    });
  } catch {
    return;
  }
  // Each answer: "<id> <type> <size>\n<size bytes>\n", or "<id> missing\n" (and the like).
  let at = 0;
  for (const id of wanted) {
    const eol = out.indexOf(10, at);
    if (eol < 0) return;
    const header = out.toString("latin1", at, eol).split(" ");
    at = eol + 1;
    if (header[0] !== id) return; // Out of step: the rest are read alone.
    if (header.length !== 3) continue;
    const size = Number(header[2]);
    if (!Number.isSafeInteger(size) || at + size >= out.length || out[at + size] !== 10) return;
    if (header[1] === "blob") reads.blobs.set(id, out.toString("utf8", at, at + size));
    at += size + 1;
  }
}

/**
 * The committer date (YYYY-MM-DD) of the commit `rev` names. A tag is peeled (`git show <tag>`
 * prints the tag before the date); anything but a day throws, as no day compares as "not expired".
 */
function commitDay(rev) {
  const day = git(["show", "-s", "--format=%cs", `${rev}^{commit}`]).trim();
  if (!isDay(day)) {
    throw new Error(
      `${rev}: no commit date (git show --format=%cs printed ${JSON.stringify(day.slice(0, 40))}); announcements are dated by it.`,
    );
  }
  return day;
}

/** The tree entry for `file` in `rev` ({ type, id }), or undefined. Reads trees only. */
function entryAt(rev, file) {
  const tree = reads ? treeAt(rev) : null;
  if (tree) return tree.get(file);
  const record = git(["ls-tree", "-z", "--full-tree", rev, "--", file]).split("\0")[0];
  const match = record.match(/^\d+ (\w+) ([0-9a-f]+)\t(.+)$/s);
  return match && match[3] === file ? { type: match[1], id: match[2] } : undefined;
}

/**
 * The file's text in `rev`, or undefined when `rev` has no such file. A submodule (gitlink) reads
 * as the line `git diff` shows for it, so a moved pointer counts as a changed line.
 */
function textAt(rev, file) {
  const entry = entryAt(rev, file);
  if (entry?.type === "commit") return `Subproject commit ${entry.id}\n`;
  if (entry?.type !== "blob") return undefined;
  if (reads?.blobs.has(entry.id)) return reads.blobs.get(entry.id);
  const text = git(["cat-file", "blob", entry.id]);
  reads?.blobs.set(entry.id, text);
  return text;
}

/** Counts of each non-blank line, trimmed. */
function lineCounts(text) {
  const counts = new Map();
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (line !== "") counts.set(line, (counts.get(line) ?? 0) + 1);
  }
  return counts;
}

/** Lines `head` has more often than `base`, as [line, extra copies]. */
function addedLines(base, head) {
  const baseCounts = lineCounts(base);
  return [...lineCounts(head)]
    .map(([line, count]) => [line, count - (baseCounts.get(line) ?? 0)])
    .filter(([, extra]) => extra > 0);
}

const total = (lines) => lines.reduce((sum, [, extra]) => sum + extra, 0);

/** A seam entry's lines: its "added" ones and those it announces (step 1 of a new line). */
const seamLines = (seam) => [...seam.added, ...(seam.announced?.added ?? [])];

// Control characters, then those that print as nothing or reorder text: soft hyphen, bidi marks,
// Hangul fillers, zero-width characters, variation selectors and tag characters.
const UNPRINTABLE =
  /[\u0000-\u0008\u000a-\u001f\u007f-\u009f\u00ad\u061c\u115f\u1160\u180e\u200b-\u200f\u2028-\u202e\u2060-\u2069\u3164\ufe00-\ufe0f\ufeff\uffa0\u{e0000}-\u{e007f}\u{e0100}-\u{e01ef}]/gu;

/**
 * `text` with those characters escaped: a list's key with a newline cannot start a log line, and
 * a bidi or invisible character shows as itself, not as the text it reorders or hides.
 */
const printable = (text) =>
  String(text).replace(UNPRINTABLE, (char) => {
    const hex = char.codePointAt(0).toString(16);
    return hex.length > 4 ? `\\u{${hex}}` : `\\u${hex.padStart(4, "0")}`;
  });

/**
 * The non-blank lines in order, with their indentation (in YAML or Python it is meaning) but no
 * trailing blanks or CR (as `git diff --ignore-space-at-eol --ignore-blank-lines` compares them).
 */
const orderedLines = (text) =>
  text
    .split("\n")
    .map((line) => line.trimEnd())
    .filter(Boolean);

/** Whether `head` keeps `base`'s lines, in their order and indentation (blank lines aside). */
function sameLines(base, head) {
  const [a, b] = [orderedLines(base), orderedLines(head)];
  return a.length === b.length && a.every((line, i) => line === b[i]);
}

/**
 * How many of the lines `base` lists `head` does not keep in their order: deleted, moved or changed
 * (`base`'s length less the longest common subsequence). Common ends are matched first, so the work
 * is the changed middle squared (a few ms for a 10,000-line file with fork lines at both ends).
 */
function lostLines(base, head) {
  let start = 0;
  while (start < base.length && start < head.length && base[start] === head[start]) start++;
  let end = 0;
  while (
    end < base.length - start &&
    end < head.length - start &&
    base[base.length - 1 - end] === head[head.length - 1 - end]
  ) {
    end++;
  }
  const ids = new Map();
  const id = (line) => ids.get(line) ?? ids.set(line, ids.size).get(line);
  const a = base.slice(start, base.length - end).map(id);
  const b = head.slice(start, head.length - end).map(id);
  let previous = new Uint32Array(b.length + 1);
  let row = new Uint32Array(b.length + 1);
  for (const line of a) {
    for (let j = 1; j <= b.length; j++) {
      row[j] = line === b[j - 1] ? previous[j - 1] + 1 : Math.max(previous[j], row[j - 1]);
    }
    [previous, row] = [row, previous];
  }
  return a.length - previous[b.length];
}

/** The upstream workflow paths a REMOVED list names; other lines are ignored. */
function parseRemoved(text = "") {
  return new Set(
    text
      .split("\n")
      .map((line) => line.trim())
      .filter((line) => REMOVED_PATH.test(line)),
  );
}

/**
 * Reasons for the seam files' lines: each listed line allows one copy more than `base` has (on a PR, main).
 * On `today` (a PR's run: the list's commit date) an expired or dated-ahead announcement allows nothing; its
 * in-date copies go to `late`. `atTip` (a PR's run: the base tip) spends the allowance too, so two branches
 * from one merge-base cannot each add the one listed copy once the first has merged.
 */
function findSeamBreaches(
  files,
  { atBase, atHead, atTip, upstream = false, today, late, restorable, lost, staleLost },
) {
  const reasons = [];
  const lateReasons = late ?? reasons;
  for (const [file, seam] of Object.entries(files)) {
    const base = atBase(file);
    const head = atHead(file);
    // Neither has it (upstream renamed it): nothing to guard, a note (findListedGone).
    if (base === undefined && head === undefined) continue;
    // A listed file upstream does not have guards nothing: fail closed, so the list is fixed.
    if (base === undefined) {
      reasons.push(
        `${file}: listed in ${CONFIG}, but the base does not have it (upstream moved or removed it?).`,
      );
      continue;
    }
    if (head === undefined) {
      reasons.push(`${file}: this change deletes or renames it.`);
      continue;
    }
    const since = seam.announced?.since;
    const expired =
      today !== undefined &&
      since !== undefined &&
      (isExpired(since, today) || isAhead(since, today));
    const allowed = lineCounts((expired ? seam.added : seamLines(seam)).join("\n"));
    const inDate = expired ? lineCounts(seamLines(seam).join("\n")) : allowed;
    const baseCounts = lineCounts(base);
    const tip = upstream || atTip === undefined ? undefined : atTip(file);
    const tipCounts = tip === undefined ? new Map() : lineCounts(tip);
    const spent = (line) => Math.max(baseCounts.get(line) ?? 0, tipCounts.get(line) ?? 0);
    const leftOf = (counts, line) => {
      const allowance = counts.get(line) ?? 0;
      return upstream ? allowance : Math.max(0, allowance - spent(line));
    };
    // `restorable` (restorableLost): lines put back for the own "lost" entry's lowered `gone`. With
    // none, main's "lost" (`lost`) names the way out for a line that may be one put back.
    let restore = upstream ? 0 : (restorable?.get(file)?.gone ?? 0);
    const putBack =
      !upstream && restore === 0 ? lostHint(file, "gone", { lost, restorable, staleLost }) : "";

    // The hint only where the base branch's newer copies alone make these too many: judged from
    // the merge-base (the copies the announcement allows in date), the branch would pass.
    // `counts` is the allowance the copies are judged by: in date for `late`, else `allowed` (an
    // expired announcement allows nothing from the merge-base either, so updating would not help).
    const adds = (copies, line, added, counts) =>
      `${file}: adds ${copies === 1 ? "" : `${copies}× `}\`${line}\`${
        (tipCounts.get(line) ?? 0) > (baseCounts.get(line) ?? 0) &&
        added <= (counts.get(line) ?? 0) - (baseCounts.get(line) ?? 0)
          ? " (the base branch has more copies than this branch's merge-base: update the branch from its base)"
          : ""
      }${putBack}`;
    for (const [line, added] of addedLines(base, head)) {
      const left = leftOf(allowed, line);
      const back = Math.min(Math.max(added - left, 0), restore);
      restore -= back;
      const extra = added - left - back;
      if (extra <= 0) continue;
      // Only the copies the announcement would allow in date are its to fix; the rest are refused
      // either way.
      const lateCopies = Math.min(extra, leftOf(inDate, line) - left);
      if (lateCopies > 0) {
        const when = isAhead(since, today)
          ? "is dated after"
          : `is more than ${ANNOUNCED_DAYS} days before`;
        lateReasons.push(
          `${adds(lateCopies, line, added, inDate)} (its announcement of ${since} ${when} ${today}, the list's commit date: announce it again with a list-only pull request)`,
        );
      }
      if (extra > lateCopies) reasons.push(adds(extra - lateCopies, line, added, allowed));
    }
  }
  return reasons;
}

const FORK_SEGMENT = /^(fork|fork[-_.A-Z].*|FORK_.*)$/;

/** A path named as the fork's: a folder or file `fork`, `fork-*`, `fork_*`, `forkName*` or `FORK_*`. */
const forkNamed = (file) => file.split("/").some((segment) => FORK_SEGMENT.test(segment));

const escape = (text) => text.replace(/[.+?^${}()|[\]\\]/g, "\\$&");

// One "forkFiles" pattern as a test: `dir/` is everything under it, `**` followed by `/` any
// folders, `*` any characters but `/`.
function compileForkPattern(pattern) {
  const body = pattern
    .split("**/")
    .map((part) => part.split("*").map(escape).join("[^/]*"))
    .join("(?:.*/)?");
  const re = new RegExp(`^${body}${pattern.endsWith("/") ? "" : "$"}`);
  return (file) => re.test(file);
}

/**
 * Is `file` the fork's own when judged from the fork's main? A fork name or a "forkFiles" pattern
 * makes it so, a `!` pattern never. Only used where upstream is not at hand (a pull request's run).
 */
function forkFileTest(patterns = []) {
  const include = [];
  const exclude = [];
  for (const pattern of patterns) {
    (pattern.startsWith("!") ? exclude : include).push(
      compileForkPattern(pattern.replace(/^!/, "")),
    );
  }
  return (file) =>
    !exclude.some((test) => test(file)) && (forkNamed(file) || include.some((test) => test(file)));
}

// The old base held the count exactly, so the rise came with the rebase (upstream's own change):
// the operator's step, not a pull request author's (fork-follow cannot commit the raise itself).
const AFTER_REBASE_RISE =
  " after the rebase onto this base (upstream's own change did it, not a fork pull request): rebase by hand as docs/fork/updates.md says and raise the {count} in the rebased series before pushing it, or push it and then raise the {count} with a list-only pull request to main; fork-follow lowers a count after a rebase, but never raises one (raising one is the owner's review).";

/**
 * Changed files outside the seams. An unlisted upstream file may not change or go (unless `removed` names it); one only
 * the range's start list (`rangeBaseFiles`) has, gaining no line, goes to findLostLines. A "pending" one holds its ceiling from
 * upstream (too high: `ceilings`, after a rebase `notes`; exceeded: `rises`; `lowered.pending` the new count). On a PR it
 * may not grow or gain a fork line; a change sets `ownPending` to what is left (`ownLost`) or moves it to `ownFiles`.
 */
function findUnlistedChanges(
  config,
  {
    changed,
    atBase,
    atHead,
    atMain = atBase,
    upstream,
    isForkFile,
    removed = new Set(),
    afterRebase = false,
    ownPending,
    ownFiles = {},
    ownLost = {},
    rangeBaseFiles,
    lowered,
  },
) {
  const reasons = [];
  const ceilings = [];
  const rises = [];
  const notes = [];
  const pending = config.pending ?? {};
  const deleted = (file) =>
    `${file}: upstream file this change deletes (or renames); only the workflow files ${REMOVED} lists (and upstream fork-*.yml) may go.`;
  for (const file of changed) {
    if (Object.hasOwn(config.files, file) || Object.hasOwn(pending, file)) continue;
    const base = atBase(file);
    if (base === undefined || (!upstream && isForkFile(file))) continue;
    const head = atHead(file);
    if (head === undefined) {
      if (!removed.has(file) && !FORK_WORKFLOW.test(file)) reasons.push(deleted(file));
      continue;
    }
    const generated = GENERATED.get(file);
    let unproven = "";
    if (generated !== undefined && changed.some((other) => other.startsWith(generated.source))) {
      const proof = atHead(generated.proof);
      if (proof === undefined) {
        reasons.push(
          `${file}: generated from ${generated.source}, but this change has no ${generated.proof}, the test that proves it is the generator's output.`,
        );
        continue;
      }
      // On a pull request the proof must be main's: a change to it (it.skip, an always-green test)
      // could pass its own hand edit. From upstream the head's own script and tests judge.
      if (upstream || proof === atMain(generated.proof)) continue;
      unproven = ` Judged line by line: this change's ${generated.proof} is not main's, so it proves nothing (change that test in its own pull request, or update the branch from main).`;
    }
    const added = total(addedLines(base, head));
    // Fork lines taken out with their entry: findLostLines judges what goes by the merge-base's.
    if (!upstream && added === 0 && Object.hasOwn(rangeBaseFiles ?? {}, file)) continue;
    const entry = upstream
      ? "."
      : ' (if it is a fork file upstream does not have, add it to "forkFiles").';
    if (added > 0) {
      reasons.push(
        `${file}: upstream file with ${added} fork line${added === 1 ? "" : "s"} but no entry in ${CONFIG}${entry}${unproven}`,
      );
    } else if (!sameLines(base, head)) {
      reasons.push(
        `${file}: upstream file whose lines this change deletes, moves or re-indents, but no entry in ${CONFIG}${entry}${unproven}`,
      );
    }
  }
  for (const [file, ceiling] of Object.entries(pending)) {
    const base = atBase(file);
    const head = atHead(file);
    if (base === undefined && head === undefined) continue;
    if (base === undefined) {
      reasons.push(
        `${file}: "pending" in ${CONFIG}, but the base does not have it (upstream moved or removed it?).`,
      );
      continue;
    }
    if (head === undefined) {
      reasons.push(deleted(file));
      continue;
    }
    const added = total(addedLines(base, head));
    if (upstream) {
      if (added > ceiling) {
        (afterRebase ? rises : reasons).push(
          `${file}: "pending" with ${added} fork lines, more than its ceiling of ${ceiling}${afterRebase ? AFTER_REBASE_RISE.replaceAll("{count}", "ceiling") : " (fork lines to move out, not add)."}`,
        );
      } else if (added < ceiling) {
        // A ceiling left too high is room to swap upstream lines for fork lines later, and a note
        // in the nightly log is never seen: refuse, naming the fix (only noted right after a
        // rebase, where fork-follow commits the lowered list into the series). Only a
        // lower count goes to `lowered`: a rise is refused.
        lowered?.pending.set(file, added);
        (afterRebase ? notes : ceilings).push(
          added === 0
            ? `${file}: "pending" with no fork lines left; remove it from the list${Object.hasOwn(config.lost ?? {}, file) ? ' (to "files" with "added": [] while "lost" names it)' : ""}.`
            : `${file}: "pending" with ${added} fork lines, fewer than its ceiling of ${ceiling}; lower it to ${added}.`,
        );
      }
      continue;
    }
    const grows = added - total(addedLines(head, base));
    if (grows > 0) {
      reasons.push(
        `${file}: "pending" (fork lines to move out), and this change adds ${grows} more line${grows === 1 ? "" : "s"} than it removes.`,
      );
      continue;
    }
    if (ownPending === undefined) continue;
    // A change sets the ceiling to exactly what is left (too high admits a fork line later; too low
    // fails the run from upstream). Fork lines change by lines gained less the change in "gone" (an
    // upstream line put back is a fork line fewer); that run holds both "gone" counts exact. The own
    // list only refuses, never widens; a list-only change (text unchanged) is not held: it may fix main.
    const goneOf = (lost) =>
      lost !== undefined && Object.hasOwn(lost, file) ? lost[file].gone : 0;
    const mainGone = goneOf(config.lost);
    const ownGone = goneOf(ownLost);
    const moved = Object.hasOwn(ownFiles, file) && !Object.hasOwn(ownPending, file);
    const edited = base !== head;
    if (!edited && !moved) continue;
    const want = Math.max(edited ? ceiling + grows + ownGone - mainGone : ceiling, 0);
    const parts = [];
    if (grows < 0) {
      parts.push(
        `removes ${-grows} more line${grows === -1 ? "" : "s"} than it adds (keep upstream's lines; if they are fork lines moved out)`,
      );
    }
    if (ownGone !== mainGone) {
      parts.push(
        `sets its own "lost" to name ${ownGone} upstream line${ownGone === 1 ? "" : "s"} gone where main's names ${mainGone} (an upstream line put back is a fork line fewer)`,
      );
    }
    const does = parts.length > 0 ? parts.join(", and ") : "changes its lines";
    const lines = (count) => `${count} fork line${count === 1 ? " is" : "s are"}`;
    // Above the ceiling only when the change swaps an upstream line for a fork line (it adds no
    // line, and its own "lost" says one more is gone): a pending file may not gain a fork line,
    // whether it stays in "pending" or moves to "files" (the own list never raises the ceiling).
    if (want > ceiling) {
      ceilings.push(
        `${file}: "pending" with a ceiling of ${ceiling}, and this change ${does}, so ${lines(want)} left, more than its ceiling: a pending file may not gain a fork line (an upstream line swapped for one is one more), whether it stays in "pending" or moves to "files"; make the change without it.`,
      );
      continue;
    }
    if (moved) {
      // A move only reclassifies the lines left: with some left, only a list-only change (main's
      // exact ceiling is the count), its "added" listing exactly those copies and its "announced"
      // none the file has. Which lines they are, only the run from upstream can tell (it refuses
      // a wrong one; the owner checks the entry).
      const entry = ownFiles[file];
      const what = `${edited ? `${does}, and ` : ""}moves it to "files" in this change's ${CONFIG}`;
      if (want > 0 && edited) {
        ceilings.push(
          `${file}: "pending" with a ceiling of ${ceiling}, and this change ${what} while ${lines(want)} left: with fork lines left, only a list-only change (the file's text unchanged) may move it; change the file in one pull request (keeping it in "pending"), and move it in another.`,
        );
        continue;
      }
      const declared = lineCounts(entry.added.join("\n"));
      const there = lineCounts(head);
      const listed = [...declared.values()].reduce((sum, count) => sum + count, 0);
      if (listed !== want) {
        ceilings.push(
          want === 0
            ? `${file}: "pending" with a ceiling of ${ceiling}, and this change ${what} with no fork line left: list no line under "added" in its new entry (it lists ${listed}; a line upstream has is never a seam line, and a new one is announced first).`
            : `${file}: "pending" with a ceiling of ${ceiling}, and this change ${what} while ${lines(want)} left: keep it in "pending" with a ceiling of ${want}, or list exactly those ${want === 1 ? "line" : `${want} lines`} under "added" in its new entry (it lists ${listed}; a move only reclassifies the lines left, and a new one is announced first).`,
        );
      }
      for (const [line, count] of declared) {
        const has = there.get(line) ?? 0;
        if (has < count) {
          ceilings.push(
            `${file}: moved to "files" in this change's ${CONFIG}, whose "added" lists \`${line}\`${count === 1 ? "" : ` ${count}×`}, but the file has ${has === 0 ? "no copy" : `${has}×`}: list only the fork lines the file has.`,
          );
        }
      }
      for (const line of lineCounts((entry.announced?.added ?? []).join("\n")).keys()) {
        const has = there.get(line) ?? 0;
        if (has > 0) {
          ceilings.push(
            `${file}: moved to "files" in this change's ${CONFIG}, whose "announced" lists \`${line}\`, but the file already has it (${has}× there): list a fork line the file has under "added", and announce only a line a later change adds (a line upstream has is never a seam line).`,
          );
        }
      }
      continue;
    }
    const listed = Object.hasOwn(ownPending, file);
    const own = listed ? ownPending[file] : 0;
    if (own !== want) {
      const has = listed ? `its list has ${own}` : "its list drops it";
      ceilings.push(
        want > 0
          ? `${file}: "pending" with a ceiling of ${ceiling}, and this change ${does}: set it to ${want} in this change's ${CONFIG} (${has}; main holds its ceiling exactly).`
          : `${file}: "pending" with a ceiling of ${ceiling}, and this change ${does}: remove it from "pending" in this change's ${CONFIG} (${has}).`,
      );
    }
  }
  return { reasons, ceilings, rises, notes };
}

/**
 * Upstream lines a seam or pending file lost (`lines` out of order, `gone` text gone), held from upstream to its
 * "lost" entry (0 when unlisted). On a PR only "added" lines may go, with the copies `rangeBaseFiles` lists beyond
 * it all together, and any line of an `approved` file (APPROVALS); an announced line in main's file is upstream's.
 */
function findLostLines(
  config,
  {
    atBase,
    atHead,
    upstream,
    afterRebase = false,
    lowered,
    restorable,
    staleLost,
    rangeBaseFiles,
    isForkFile = () => false,
    approved = new Set(),
  },
) {
  const reasons = [];
  const ceilings = [];
  const rises = [];
  const notes = [];
  const lost = config.lost ?? {};
  const listedIn = new Map(
    Object.entries(config.files).map(([file, seam]) => [file, lineCounts(seam.added.join("\n"))]),
  );
  // The range's start list's copies beyond the tip's: they may go only all together (see `gone` below).
  const extraIn = new Map();
  if (!upstream) {
    for (const [file, seam] of Object.entries(rangeBaseFiles ?? {})) {
      if (Object.hasOwn(config.pending ?? {}, file) || isForkFile(file)) continue;
      const listed = listedIn.get(file) ?? new Map();
      const extra = new Map();
      for (const [line, count] of lineCounts(seam.added.join("\n"))) {
        if (count > (listed.get(line) ?? 0)) extra.set(line, count - (listed.get(line) ?? 0));
      }
      listedIn.set(file, listed); // Judged even when its entry listed nothing.
      if (extra.size === 0) continue;
      extraIn.set(file, extra);
    }
  }
  const files = [...listedIn];
  if (upstream) for (const file of Object.keys(config.pending ?? {})) files.push([file, new Map()]);
  const say = (count, what) => `${count} upstream line${count === 1 ? "" : "s"} ${what}`;
  const what = {
    lines: "deleted, moved or re-indented",
    gone: "deleted or changed (its text is gone)",
  };
  for (let [file, listed] of files) {
    const base = atBase(file);
    const head = atHead(file);
    if (base === undefined || head === undefined) continue; // Refused (or noted) elsewhere.
    if (!upstream && approved.has(file)) continue;
    const lines = lostLines(orderedLines(base), orderedLines(head));
    const gone = addedLines(head, base); // [line, copies the head has fewer of]
    const extra = extraIn.get(file);
    if (extra !== undefined) {
      // Only when every such copy went: one kept would leave a fork line unlisted, and the line that
      // did go upstream's.
      const goneOf = new Map(gone);
      if ([...extra].every(([line, copies]) => (goneOf.get(line) ?? 0) >= copies)) {
        listed = new Map(listed);
        for (const [line, copies] of extra) listed.set(line, (listed.get(line) ?? 0) + copies);
      }
    }
    if (!upstream) {
      // Main's pending lines mix with upstream's, so only seam files: their listed lines may go,
      // not move (a moved `}` looks like upstream's).
      const dropped = gone.reduce(
        (sum, [line, copies]) => sum + Math.min(copies, listed.get(line) ?? 0),
        0,
      );
      // And lines moved or re-indented back for the own "lost" entry (restorableLost).
      const count = lines - dropped - (restorable?.get(file)?.lines ?? 0);
      if (count > 0) {
        // The way out for a line moved back where the own entry allows none (restorableLost).
        const back = restorable?.get(file)?.lines
          ? ""
          : lostHint(file, "lines", { lost, restorable, staleLost });
        reasons.push(
          `${file}: ${say(count, what.lines)} by this change (only its listed seam lines may go, and none may move: a moved copy looks like upstream's line)${back}.`,
        );
      }
      continue;
    }
    const counts = { lines, gone: total(gone) };
    // Own keys only: a file named `constructor` would read Object's and never be refused.
    const held = Object.hasOwn(lost, file) ? lost[file] : { lines: 0, gone: 0 };
    const below = [];
    for (const key of ["lines", "gone"]) {
      const text = say(counts[key], what[key]);
      if (counts[key] > held[key]) {
        (afterRebase ? rises : reasons).push(
          `${file}: ${text}, more than its "lost" ${key} count of ${held[key]}${afterRebase ? AFTER_REBASE_RISE.replaceAll("{count}", "count") : " (keep upstream's lines; a fork change goes in a file of the fork's own)."}`,
        );
      } else if (counts[key] < held[key]) {
        below.push(
          `${file}: ${text}, below its "lost" ${key} count of ${held[key]}; lower it to ${counts[key]}.`,
        );
      }
    }
    if (below.length > 0) {
      lowered?.lost.set(file, counts);
      (afterRebase ? notes : ceilings).push(
        ...(lines === 0
          ? [
              `${file}: no upstream lines ${what.lines}, below its "lost" entry; remove it from "lost".`,
            ]
          : below),
      );
    }
  }
  return { reasons, ceilings, rises, notes };
}

/**
 * Spare listed "added" copies: room for a line nobody announced. From upstream, a copy the head does
 * not add over the base is refused (after a rebase: a note, and `lowered.added` keeps the copies in
 * use). A pull request that drops copies lists exactly main's copies less those in `ownFiles`;
 * `baseFiles` (the merge-base's list) tells when main's count changed since the branch left it.
 */
function findSpareSeamLines(
  files,
  { atBase, atHead, upstream, afterRebase = false, ownFiles, baseFiles, lowered },
) {
  const ceilings = [];
  const notes = [];
  const times = (count) => (count === 1 ? "" : ` ${count}×`);
  for (const [file, seam] of Object.entries(files)) {
    const base = atBase(file);
    const head = atHead(file);
    if (base === undefined || head === undefined) continue; // Refused (or noted) elsewhere.
    const listed = lineCounts(seam.added.join("\n"));
    const baseCounts = lineCounts(base);
    const headCounts = lineCounts(head);
    if (upstream) {
      const used = new Map();
      const spare = [];
      for (const [line, count] of listed) {
        const over = Math.max(0, (headCounts.get(line) ?? 0) - (baseCounts.get(line) ?? 0));
        used.set(line, Math.min(count, over));
        if (over >= count) continue;
        spare.push(
          `${file}: "added" lists \`${line}\`${times(count)}, but the fork adds ${over === 0 ? "no copy" : `${over}×`} over upstream; ${over === 0 ? 'remove it from "added"' : `list it ${over}×`} (a spare copy lets a later change add the line unannounced).`,
        );
      }
      if (spare.length > 0) {
        lowered?.added.set(file, used);
        (afterRebase ? notes : ceilings).push(...spare);
      }
      continue;
    }
    if (ownFiles === undefined) continue;
    const own = Object.hasOwn(ownFiles, file)
      ? lineCounts(ownFiles[file].added.join("\n"))
      : new Map();
    const before =
      baseFiles !== undefined && Object.hasOwn(baseFiles, file)
        ? lineCounts(baseFiles[file].added.join("\n"))
        : new Map();
    for (const [line, count] of listed) {
      const dropped = (baseCounts.get(line) ?? 0) - (headCounts.get(line) ?? 0);
      if (dropped <= 0) continue;
      const want = Math.max(0, count - dropped);
      const has = own.get(line) ?? 0;
      if (has === want) continue;
      // `count` is main's (the list's commit), `dropped` this branch's: right once they agree.
      const stale =
        baseFiles !== undefined && (before.get(line) ?? 0) !== count
          ? ` (this branch's merge-base lists it ${before.get(line) ?? 0}×: update the branch from main, whose list changed since)`
          : "";
      ceilings.push(
        `${file}: this change drops${times(dropped)} \`${line}\`, which main's list has${times(count)} under "added": ${want === 0 ? "remove it from" : `list it ${want}× under`} "added" in this change's ${CONFIG} (its list has ${has === 0 ? "none" : `${has}`}; a spare copy lets a later change add the line unannounced, too few fails the next run from upstream)${stale}.`,
      );
    }
  }
  return { ceilings, notes };
}

/**
 * The way out for a refused line that may be upstream's back (`key` of main's "lost" entry counts
 * it): lower that entry, or put it where upstream has it when the own entry is `misplaced`
 * (restorableLost). `staleLost`: files whose entry main changed since this branch's merge-base.
 */
function lostHint(file, key, { lost, restorable, staleLost }) {
  const misplaced = restorable?.get(file)?.misplaced;
  const held = lost !== undefined && Object.hasOwn(lost, file) ? lost[file][key] : 0;
  const hint =
    misplaced !== undefined
      ? ` (this change's ${CONFIG} lowers its "lost" gone by ${misplaced.gone} but lines by only ${misplaced.lines}: put each upstream line back where upstream has it, in order, which lowers both)`
      : held > 0
        ? ` (if it ${key === "gone" ? "puts back" : "moves or re-indents back"} an upstream line counted in "lost", lower that entry in this change's ${CONFIG})`
        : "";
  return hint === "" ? "" : `${hint}${staleHint(file, staleLost)}`;
}

/** The update hint for a file whose "lost" entry main changed since this branch's merge-base. */
const staleHint = (file, staleLost) =>
  staleLost?.has(file)
    ? ` (this branch's merge-base has another "lost" entry for it than main: update the branch from main, whose list changed since)`
    : "";

/**
 * Main's seam files whose "lost" entry the own list lowers (none raised), among `counted` (exact from
 * upstream): lowered `gone` allows that many lines put back, `lines` beyond it that many moved back.
 * A line put back in place lowers `lines` too; lowering `gone` more puts one out of order: `misplaced`.
 */
function restorableLost(config, ownLost, counted) {
  const restorable = new Map();
  if (ownLost === undefined) return restorable;
  const of = (lost, file) =>
    lost !== undefined && Object.hasOwn(lost, file) ? lost[file] : { lines: 0, gone: 0 };
  for (const file of counted) {
    if (!Object.hasOwn(config.files, file)) continue;
    const [main, own] = [of(config.lost, file), of(ownLost, file)];
    if (own.lines > main.lines || own.gone > main.gone) continue;
    const gone = main.gone - own.gone;
    const fewer = main.lines - own.lines;
    if (fewer < gone) {
      restorable.set(file, { gone: 0, lines: 0, misplaced: { gone, lines: fewer } });
      continue;
    }
    const lines = fewer - gone;
    if (gone > 0 || lines > 0) restorable.set(file, { gone, lines });
  }
  return restorable;
}

/**
 * The "pending" files this change's own list moves to "files" (main's list has them in "pending",
 * this change's in "files" and not in "pending"): main's list cannot tell which lines they hold.
 */
const promotedFiles = (config, ownFiles = {}, ownPending = {}) =>
  Object.keys(config.pending ?? {}).filter(
    (file) => Object.hasOwn(ownFiles, file) && !Object.hasOwn(ownPending, file),
  );

/**
 * The seam files whose own "added" lists some line more or less often than the merge-base's list
 * (`baseFiles`; a missing entry lists nothing). Only upstream can tell spare room or a dropped line
 * in use; an entry that lists nothing, or "announced" alone, changes no count. Unreadable: all.
 */
function listEditedFiles(baseFiles, ownFiles) {
  const counts = (files, file) =>
    files !== undefined && Object.hasOwn(files, file)
      ? lineCounts(files[file].added.join("\n"))
      : new Map();
  const all = new Set([...Object.keys(baseFiles ?? {}), ...Object.keys(ownFiles)]);
  return [...all].filter((file) => {
    if (baseFiles === undefined) return true;
    const [before, after] = [counts(baseFiles, file), counts(ownFiles, file)];
    return [...new Set([...before.keys(), ...after.keys()])].some(
      (line) => (before.get(line) ?? 0) !== (after.get(line) ?? 0),
    );
  });
}

/**
 * The rest of the own list that only upstream can check, against the merge-base's (`baseList`,
 * undefined when unreadable: all of it): "pending" ceilings and "lost" counts it sets, raises,
 * lowers or drops, and whether "forkFiles" changed. A raised one is room for fork lines later.
 */
function listEditedCounts(baseList, own) {
  const differ = (key, same) =>
    [...new Set([...Object.keys(baseList?.[key] ?? {}), ...Object.keys(own[key])])].filter(
      (file) =>
        baseList === undefined ||
        !Object.hasOwn(baseList[key], file) ||
        !Object.hasOwn(own[key], file) ||
        !same(baseList[key][file], own[key][file]),
    );
  const sameLost = (a, b) => a.lines === b.lines && a.gone === b.gone;
  const patterns = (list) => JSON.stringify([...new Set(list.forkFiles)].sort());
  return {
    pending: differ("pending", (a, b) => a === b),
    lost: differ("lost", sameLost),
    forkFiles: baseList === undefined || patterns(baseList) !== patterns(own),
  };
}

const plural = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;

/**
 * Own-list entries for `files` that differ from the head's fork lines counted over `atUpstream`
 * (`name`): each "added" line exactly (more is spare room, fewer stops fork-follow), a "pending"
 * ceiling as a total, and a dropped entry none left. `promoted`: files moved from "pending";
 * `wasPending`: files main's or the merge-base's list has in "pending".
 */
function findListedNotFork(
  files,
  ownFiles,
  { atUpstream, atHead, name, promoted, ownPending, wasPending },
) {
  const ceilings = [];
  const times = (count) => (count === 1 ? "" : ` ${count}×`);
  for (const file of files) {
    const listedHere = Object.hasOwn(ownFiles, file);
    const ceiling =
      !listedHere && ownPending !== undefined && Object.hasOwn(ownPending, file)
        ? ownPending[file]
        : undefined;
    const where = promoted?.has(file)
      ? `moved to "files" in this change's ${CONFIG}`
      : listedHere
        ? `listed in this change's ${CONFIG}`
        : ceiling !== undefined
          ? `"pending" with a ceiling of ${ceiling} in this change's ${CONFIG}`
          : `dropped from ${wasPending?.has(file) ? '"pending"' : '"files"'} in this change's ${CONFIG}`;
    const head = atHead(file);
    if (head === undefined) {
      // A dropped entry for a file the head deletes is refused as a deletion (or is right).
      if (listedHere || ceiling !== undefined) {
        ceilings.push(
          `${file}: ${where}, but the head does not have it: list only a file this change keeps.`,
        );
      }
      continue;
    }
    const up = atUpstream(file);
    if (up === undefined) {
      ceilings.push(
        `${file}: ${where}, but upstream (${name}) does not have it, so its fork lines cannot be counted: ${promoted?.has(file) ? 'keep it in "pending"' : "keep main's entry"} (upstream moved or removed it?).`,
      );
      continue;
    }
    const fork = new Map(addedLines(up, head));
    if (!listedHere) {
      const forkLines = total([...fork]);
      if (ceiling !== undefined && forkLines !== ceiling) {
        ceilings.push(
          `${file}: ${where}, but the fork adds ${plural(forkLines, "line")} over upstream (${name}): ${forkLines === 0 ? 'remove it from "pending"' : `set its ceiling to ${forkLines}`} (a ceiling above the count is room for a fork line later; below it, fork-follow's next run refuses main).`,
        );
      } else if (ceiling === undefined && forkLines !== 0) {
        ceilings.push(
          `${file}: ${where}, but the fork adds ${plural(forkLines, "line")} over upstream (${name}): keep its entry, listing each (every fork line the file holds is listed).`,
        );
      }
      continue;
    }
    const listed = lineCounts(ownFiles[file].added.join("\n"));
    for (const [line, count] of listed) {
      const over = fork.get(line) ?? 0;
      if (count <= over) continue;
      ceilings.push(
        `${file}: ${where}, whose "added" lists \`${line}\`${times(count)}, but the fork adds ${over === 0 ? "no copy" : `${over}×`} over upstream (${name}): ${over === 0 ? 'remove it from "added"' : `list it ${over}×`} (a line upstream has is never a seam line, and a spare copy lets a later change add the line unannounced).`,
      );
    }
    for (const [line, over] of fork) {
      const count = listed.get(line) ?? 0;
      if (count >= over) continue;
      ceilings.push(
        `${file}: ${where}, whose "added" lists \`${line}\`${count === 0 ? " not at all" : times(count)}, but the fork adds it${times(over)} over upstream (${name}): list it${times(over)} (every fork line the file holds is listed).`,
      );
    }
  }
  return ceilings;
}

/**
 * Own "lost" entries for `files` that differ from the upstream lines the head loses over
 * `atUpstream` (`name`), as fork-follow counts them: a count set too high lets a later change swap
 * an upstream line for a fork line unseen; too low, or dropped, stops fork-follow.
 */
function findLostNotUpstream(files, ownLost, { atUpstream, atHead, name, wasLost, staleLost }) {
  const ceilings = [];
  for (const file of files) {
    const own = Object.hasOwn(ownLost, file) ? ownLost[file] : undefined;
    // `wasLost`: the files main's or the merge-base's list has in "lost" (unknown: all of them).
    const verb =
      own !== undefined ? "set in" : wasLost?.has(file) === false ? "not in" : "dropped from";
    const where = `${verb} "lost" in this change's ${CONFIG}`;
    const head = atHead(file);
    if (head === undefined) {
      if (own !== undefined) {
        ceilings.push(
          `${file}: ${where}, but the head does not have it: list only a file this change keeps.`,
        );
      }
      continue;
    }
    const up = atUpstream(file);
    if (up === undefined) {
      ceilings.push(
        `${file}: ${where}, but upstream (${name}) does not have it, so its lost lines cannot be counted: keep main's entry (upstream moved or removed it?).`,
      );
      continue;
    }
    const lines = lostLines(orderedLines(up), orderedLines(head));
    const gone = total(addedLines(head, up));
    const held = own ?? { lines: 0, gone: 0 };
    if (held.lines === lines && held.gone === gone) continue;
    const says = own === undefined ? "no entry" : `{"lines": ${own.lines}, "gone": ${own.gone}}`;
    ceilings.push(
      `${file}: ${where} (${says}), but the fork loses ${plural(lines, "upstream line")} over upstream (${name}) (deleted, moved or re-indented), ${gone} of them gone: ${lines === 0 ? 'remove it from "lost"' : `set it to {"lines": ${lines}, "gone": ${gone}}`} (a count above the lines lost is room to swap one for a fork line later)${staleHint(file, staleLost)}.`,
    );
  }
  return ceilings;
}

/**
 * Upstream files (in `upstreamFiles`, those the head has) that this change's own "forkFiles"
 * takes for the fork's own where the merge-base's (`baseForkFiles`, undefined: none) did not:
 * merged, pull requests could then change them unchecked.
 */
function findOwnHiddenFiles(upstreamFiles, ownForkFiles, baseForkFiles, atHead) {
  const isOwn = forkFileTest(ownForkFiles);
  const wasOwn = baseForkFiles === undefined ? () => false : forkFileTest(baseForkFiles);
  return upstreamFiles
    .filter((file) => isOwn(file) && !wasOwn(file) && atHead(file) !== undefined)
    .map(
      (file) =>
        `${file}: upstream has it, but this change's ${CONFIG} "forkFiles" takes it for a fork file (merged, pull requests could change it unchecked): exclude it with "!${file}", or narrow the pattern.`,
    );
}

// Where a pull request's run keeps upstream's default branch while it finds the merge-base: in a
// throwaway repository (see upstreamBase), never in the checkout. A failed fetch refuses, and an
// earlier run's head is never judged by: each run starts a new repository.
const UPSTREAM_REF = "refs/fork-seam-check/upstream";
// The upstream fetch: each attempt, and both together, well below fork-checks' 5-minute job (its
// checkout and tests take about a minute): a hung upstream is a named refusal, not a timeout.
const FETCH_ATTEMPT_MS = 60_000;
const FETCH_TOTAL_MS = 120_000;
// Only https:// (tests point a URL at a local repository with git's url.<base>.insteadOf): a
// file:// path on the runner (the checkout itself) would count the fork's lines from the fork.
const UPSTREAM_URL = /^https:\/\/[^\s\u0000-\u001f\u007f]+$/;

/** Why `url` cannot name upstream, or undefined: one https:// URL, never an option or transport. */
const upstreamUrlProblem = (url, where) =>
  typeof url === "string" && UPSTREAM_URL.test(url)
    ? undefined
    : `${where}: "url" must be one https:// git URL`;

/**
 * The upstream git URL `rev` names: { url }, or { problem } when it names none or cannot be read.
 * Missing is a problem too: the count it allows cannot be skipped. The follow config names it as
 * owner/name on GitHub; a commit without that file is read from UPSTREAM_FILE as before.
 */
function upstreamNamedAt(rev) {
  const text = textAt(rev, FOLLOW_FILE);
  if (text === undefined) return upstreamFileAt(rev);
  const at = `${FOLLOW_FILE} at ${rev.slice(0, 12)}`;
  if (textAt(rev, UPSTREAM_FILE) !== undefined) {
    return {
      problem: `${at} names upstream, so ${UPSTREAM_FILE} there must go (one file names upstream: delete ${UPSTREAM_FILE})`,
    };
  }
  const checked = checkFollowConfig(text);
  if (checked.problem) return { problem: `${at} cannot be used: ${checked.problem}` };
  const upstream = checked.lines.find((line) => line.startsWith("upstream="));
  if (upstream === undefined) {
    return {
      problem: `${at} names no "upstream" (add "upstream": "owner/name"; by hand, pass --upstream <url>)`,
    };
  }
  return { url: `https://github.com/${upstream.slice("upstream=".length)}.git` };
}

/** The old way to name upstream, UPSTREAM_FILE's git URL, for a commit from before FOLLOW_FILE. */
function upstreamFileAt(rev) {
  const text = textAt(rev, UPSTREAM_FILE);
  const at = `${UPSTREAM_FILE} at ${rev.slice(0, 12)}`;
  if (text === undefined) {
    return {
      problem: `there is no ${FOLLOW_FILE} (or old ${UPSTREAM_FILE}) at ${rev.slice(0, 12)} (add ${FOLLOW_FILE} naming "upstream": "owner/name"; by hand, pass --upstream <url>)`,
    };
  }
  let raw;
  try {
    raw = JSON.parse(text);
  } catch (error) {
    return { problem: `${at} is not JSON (${error instanceof Error ? error.message : error})` };
  }
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    return { problem: `${at} is not a JSON object` };
  }
  const unknown = Object.keys(raw).find((key) => !key.startsWith("//") && key !== "url");
  if (unknown !== undefined) {
    return { problem: `${at} has an unknown key ${JSON.stringify(unknown)} (known: url)` };
  }
  const problem = upstreamUrlProblem(raw.url, at);
  return problem === undefined ? { url: raw.url } : { problem };
}

// The checkout's own settings a fetch reads (url rewrites, http, credentials, protocols, and a
// remote of the fetch's name). The throwaway repository reads the user's and system's itself.
const FETCH_CONFIG = /^(?:(?:url|http|credential|protocol)\.|remote\.fork-seam-upstream\.)/i;

/**
 * The checkout's own FETCH_CONFIG settings (its config and the caller's -c) as GIT_CONFIG_*
 * variables, for a repository that does not read them.
 */
function fetchConfigEnv(run) {
  const env = {};
  let count = 0;
  // -z: "scope", then "key\nvalue" (a key alone for a bare boolean), each ending in NUL.
  const fields = run(["config", "--list", "--show-scope", "-z"]).split("\0");
  for (let at = 0; at + 1 < fields.length; at += 2) {
    const [scope, record] = [fields[at], fields[at + 1]];
    const cut = record.indexOf("\n");
    const key = cut === -1 ? record : record.slice(0, cut);
    if (!["local", "worktree", "command"].includes(scope) || !FETCH_CONFIG.test(key)) continue;
    env[`GIT_CONFIG_KEY_${count}`] = key;
    env[`GIT_CONFIG_VALUE_${count}`] = cut === -1 ? "true" : record.slice(cut + 1);
    count++;
  }
  return { ...env, GIT_CONFIG_COUNT: String(count) };
}

/**
 * Fetches upstream's default branch from `url` (commits only, negotiated from `tips`) into a throwaway
 * store on the checkout's objects, never the checkout (tree-less commits there make it partial), and
 * returns { rev: its merge-base with `main` } or { problem } (shallow clone, unreachable, slow, no
 * common history, or a branch holding `main`). Options are for tests.
 */
function upstreamBase(
  url,
  main,
  tips,
  { cwd, attemptMs = FETCH_ATTEMPT_MS, totalMs = FETCH_TOTAL_MS, now = Date.now } = {},
) {
  const runIn = (gitDir, args, timeout, env = { ...process.env, GIT_TERMINAL_PROMPT: "0" }) =>
    execFileSync("git", gitDir === undefined ? args : ["--git-dir", gitDir, ...args], {
      cwd,
      encoding: "utf8",
      stdio: ["ignore", "pipe", "pipe"],
      timeout,
      env,
    });
  const run = (args, timeout) => runIn(undefined, args, timeout);
  // A shallow clone has no merge-base to find: say so, not "shares no commit".
  if (run(["rev-parse", "--is-shallow-repository"]).trim() === "true") {
    return {
      problem: `this clone is shallow, so the commit main shares with upstream is not in it (fetch its whole history: git fetch --unshallow)`,
    };
  }
  // Old state: a run from before the store, stopped half-way, left UPSTREAM_REF in the checkout,
  // on a commit whose trees it lacks. Deleted only when there (a delete locks packed-refs).
  if (run(["for-each-ref", "--format=%(refname)", UPSTREAM_REF]).trim() !== "") {
    run(["update-ref", "-d", UPSTREAM_REF]);
  }
  const mainRev = run(["rev-parse", "--verify", `${main}^{commit}`]).trim();
  const tipRevs = tips.map((tip) => run(["rev-parse", "--verify", `${tip}^{commit}`]).trim());
  const objects = run(["rev-parse", "--path-format=absolute", "--git-path", "objects"]).trim();
  const format = run(["rev-parse", "--show-object-format"]).trim();
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "fork-seam-upstream-"));
  const store = path.join(scratch, "git");
  // The checkout's own variables (a hook's GIT_DIR, GIT_OBJECT_DIRECTORY, -c ...) never reach it.
  const plain = { ...process.env, GIT_TERMINAL_PROMPT: "0" };
  for (const name of run(["rev-parse", "--local-env-vars"]).split("\n")) delete plain[name];
  const inStore = (args, timeout, env = plain) => runIn(store, args, timeout, env);
  try {
    inStore(["init", "-q", "--bare", `--object-format=${format}`]);
    fs.writeFileSync(path.join(store, "objects", "info", "alternates"), `${objects}\n`);
    // A remote for this one command only (-c): its partialclonefilter makes it a promisor, fetched
    // commits only, and it never reaches a config (a --filter flag would write one into the store).
    const remote = "fork-seam-upstream";
    const fetch = [
      "-c",
      `remote.${remote}.url=${url}`,
      "-c",
      `remote.${remote}.partialclonefilter=tree:0`,
      "fetch",
      "--quiet",
      "--no-tags",
      "--no-write-fetch-head",
      "--no-recurse-submodules",
      "--no-auto-maintenance",
      ...tipRevs.map((tip) => `--negotiation-tip=${tip}`),
      remote,
      `+HEAD:${UPSTREAM_REF}`,
    ];
    const fetchEnv = { ...plain, ...fetchConfigEnv(run) };
    const started = now();
    let error;
    // One retry, within the total: a dropped connection is not a reason to refuse.
    for (let attempt = 0; attempt < 2; attempt++) {
      const left = totalMs - (now() - started);
      if (left <= 0) break;
      try {
        inStore(fetch, Math.min(attemptMs, left), fetchEnv);
        error = undefined;
        break;
      } catch (caught) {
        error = caught;
      }
    }
    if (error !== undefined) {
      const said = String(error.stderr ?? "")
        .trim()
        .split("\n")
        .slice(-3)
        .join(" / ");
      const why = error.signal
        ? `no answer within ${Math.round(totalMs / 1000)} s in all (${error.signal})`
        : said || error.message;
      return { problem: `could not fetch the default branch of ${url}: ${why}` };
    }
    const tip = inStore(["rev-parse", UPSTREAM_REF]).trim();
    let rev;
    try {
      rev = inStore(["merge-base", mainRev, UPSTREAM_REF]).trim();
    } catch {
      return {
        problem: `upstream's default branch (${url}, ${tip.slice(0, 12)}) shares no commit with ${main}`,
      };
    }
    // Upstream holding main whole: the URL names this fork (or a copy), and every fork line would
    // count as upstream's. Not caught: such a URL while fork-follow rewrites main mid-run.
    if (rev === mainRev) {
      return {
        problem: `upstream's default branch (${url}, ${tip.slice(0, 12)}) holds ${main.slice(0, 12)} itself, so the URL names this fork, not its upstream`,
      };
    }
    return { rev };
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
}

/**
 * Listed seam and pending paths that neither the base nor the head has: nothing there to guard.
 * Upstream renamed (or removed) the file, so the list names both paths until the base moves on, and
 * the checks before and after fork-follow's rebase each see one. A note, not a refusal.
 */
function findListedGone(config, { atBase, atHead }) {
  return [...Object.keys(config.files), ...Object.keys(config.pending ?? {})]
    .filter((file) => atBase(file) === undefined && atHead(file) === undefined)
    .map(
      (file) =>
        `${file}: listed in ${CONFIG}, but neither the base nor the head has it (renamed or removed upstream?); remove the entry once the fork's base no longer has it.`,
    );
}

/**
 * Upstream files in head that a pull request's run would take for the fork's own. Refused, except
 * right after a rebase that writes a lowered list: there each goes to `lowered.hidden` and lowerList
 * excludes it in "forkFiles", which only narrows what a pull request's run takes for the fork's own.
 */
function findHiddenUpstreamFiles(upstreamFiles, isForkFile, atHead, lowered) {
  const hidden = upstreamFiles.filter((file) => isForkFile(file) && atHead(file) !== undefined);
  if (lowered !== undefined) {
    for (const file of hidden) lowered.hidden.add(file);
    return [];
  }
  return hidden.map(
    (file) =>
      `${file}: upstream has it, but a pull request's run takes it for a fork file (its name or "forkFiles"); exclude it with "!${file}".`,
  );
}

/**
 * Announced lines already in their file, as { file, line, count }: step 2 moved them to "added"
 * (a line is never in both), or upstream has them. `read(file)`: the file's text, or undefined.
 */
function findLandedAnnouncements(files, read) {
  const landed = [];
  for (const [file, seam] of Object.entries(files)) {
    const text = seam.announced === undefined ? undefined : read(file);
    if (text === undefined) continue;
    const there = lineCounts(text);
    for (const line of lineCounts(seam.announced.added.join("\n")).keys()) {
      const count = there.get(line) ?? 0;
      if (count > 0) landed.push({ file, line, count });
    }
  }
  return landed;
}

/**
 * Why the list no longer matches the tree: a listed seam line its file lacks, or an announced line
 * already there (step 2 moves it to "added"). `read(file)`: the file's text, or undefined. Run by
 * the tests on the tree they test (a pull request's included); from upstream the run refuses the
 * second kind before fork-follow pushes it, as main's tree then fails these tests for every PR.
 */
function findStaleSeamLines(files, read) {
  const problems = [];
  for (const [file, seam] of Object.entries(files)) {
    const text = read(file);
    if (text === undefined) {
      problems.push(`${file}: listed in ${CONFIG}, but the tree does not have it.`);
      continue;
    }
    const there = lineCounts(text);
    for (const line of lineCounts(seam.added.join("\n")).keys()) {
      if (!there.has(line)) {
        problems.push(
          `${file}: the listed seam line \`${line}\` is not in the file; remove it from the list.`,
        );
      }
    }
  }
  for (const { file, line, count } of findLandedAnnouncements(files, read)) {
    problems.push(
      `${file}: the announced line \`${line}\` is already in the file (${count}× there): move it to "added" in the change that adds it, or drop it (a line upstream has cannot be a seam line a pull request adds).`,
    );
  }
  return problems;
}

const ANNOUNCED_DAYS = 14;
const WARN_DAYS = 3;
const DAY_MS = 24 * 60 * 60 * 1000;
/** `day` as a count of days. Throws on anything but a day: NaN compares as "not expired". */
function dayNumber(day) {
  if (!isDay(day)) {
    throw new Error(`not a day (YYYY-MM-DD): ${JSON.stringify(String(day).slice(0, 40))}`);
  }
  return Date.parse(`${day}T00:00:00Z`) / DAY_MS;
}
// The day an announcement made again carries: "today" would lose the days its review takes.
const SINCE_AGAIN = 'set "since" to the day that pull request merges';
const dayAfter = (day, days) =>
  new Date((dayNumber(day) + days) * DAY_MS).toISOString().slice(0, 10);
/** Whether an announcement of `since` is more than its days old on `today`. */
const isExpired = (since, today) => dayNumber(today) - dayNumber(since) > ANNOUNCED_DAYS;
/** Whether `since` is after `today`, beyond the one day left for time zones. */
const isAhead = (since, today) => dayNumber(since) - dayNumber(today) > 1;

/**
 * Announcements past their days, or dated after `today` (the head's commit date: a fresh rebase is
 * dated when it ran). From upstream only; a PR's run refuses just a line an expired announcement
 * alone allows (findSeamBreaches), so the change that drops one is green.
 */
function findExpiredAnnouncements(files, today) {
  const reasons = [];
  for (const [file, seam] of Object.entries(files)) {
    if (seam.announced === undefined) continue;
    const { since, added } = seam.announced;
    const lines = `${added.length} line${added.length === 1 ? "" : "s"} "announced" on ${since}`;
    if (isExpired(since, today)) {
      reasons.push(
        `${file}: ${lines}, more than ${ANNOUNCED_DAYS} days before ${today} (the head's commit date): announce ${added.length === 1 ? "it" : "them"} again (${SINCE_AGAIN}) or remove the announcement, with a list-only pull request to main.`,
      );
    } else if (isAhead(since, today)) {
      reasons.push(
        `${file}: ${lines}, after ${today} (the head's commit date): date it the day it is announced.`,
      );
    }
  }
  return reasons;
}

/**
 * Warnings (never failures) for the announcements a pull request's own list adds or changes that
 * fork-follow refuses within WARN_DAYS of `today` (the clock's day) or that are dated after it:
 * a step-1 change that waited for its reviews would merge as good as expired.
 */
function findAnnouncementWarnings(ownFiles, baseFiles, today) {
  const warnings = [];
  for (const [file, seam] of Object.entries(ownFiles)) {
    if (seam.announced === undefined) continue;
    const before = Object.hasOwn(baseFiles, file) ? baseFiles[file].announced : undefined;
    if (JSON.stringify(before) === JSON.stringify(seam.announced)) continue;
    const { since } = seam.announced;
    const fix = 'set "since" to the day this pull request merges.';
    const refused = dayAfter(since, ANNOUNCED_DAYS + 1);
    if (isAhead(since, today)) {
      warnings.push(
        `${file}: "announced" on ${since}, after today (${today}), so fork-follow refuses it: ${fix}`,
      );
    } else if (dayNumber(refused) - dayNumber(today) <= WARN_DAYS) {
      warnings.push(
        `${file}: "announced" on ${since}, so fork-follow refuses it from ${refused} (more than ${ANNOUNCED_DAYS} days): ${fix}`,
      );
    }
  }
  return warnings;
}

/**
 * In-date announcements in main's list that this change's own list drops (neither announced nor in
 * "added"), counting only copies the merge-base's list had (main's when unreadable). The caller
 * skips list-only changes, which may withdraw one; expired ones may go with any change.
 */
function findDroppedAnnouncements(mainFiles, baseFiles, ownFiles, today) {
  const reasons = [];
  const counts = (files, file) =>
    Object.hasOwn(files, file) ? lineCounts(seamLines(files[file]).join("\n")) : new Map();
  for (const [file, seam] of Object.entries(mainFiles)) {
    if (seam.announced === undefined) continue;
    const { since } = seam.announced;
    if (isExpired(since, today) || isAhead(since, today)) continue;
    const before = baseFiles === undefined ? undefined : counts(baseFiles, file);
    const own = counts(ownFiles, file);
    for (const [line, count] of lineCounts(seam.announced.added.join("\n"))) {
      const kept = Math.min(count, before === undefined ? count : (before.get(line) ?? 0));
      if ((own.get(line) ?? 0) >= kept) continue;
      reasons.push(
        `${file}: this change's ${CONFIG} drops the announced line \`${line}\` (main's list announces it since ${since}, in date): keep it under "announced", or move it to "added" in the change that adds it (a list from an older copy drops another change's announcement unseen). To withdraw it on purpose, drop it in a list-only pull request.`,
      );
    }
  }
  return reasons;
}

const KINDS = ["files", "pending", "forkFiles", "lost"];
const SEAM_KEYS = ["why", "added", "announced"];
const ANNOUNCED_KEYS = ["since", "added"];

/** A path git reads as itself: relative, no `.`, `..` or empty part, no pathspec magic or `\\`. */
const isRepoPath = (file) =>
  !file.startsWith(":") &&
  !/[\\\u0000-\u001f\u007f]/.test(file) &&
  file.split("/").every((part) => part.trim() !== "" && part !== "." && part !== "..");

/** Whether `day` is a real calendar day written YYYY-MM-DD. */
function isDay(day) {
  if (typeof day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return false;
  const date = new Date(`${day}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === day;
}

/** Refuses a key the check does not read (a misspelt block guards nothing); "//…" is a comment. */
function refuseUnknownKeys(object, known, where) {
  for (const key of Object.keys(object)) {
    if (!key.startsWith("//") && !known.includes(key)) {
      throw new Error(
        `${CONFIG}: ${where}unknown key ${JSON.stringify(key)} (known: ${known.join(", ")})`,
      );
    }
  }
}

const isStringList = (value) =>
  Array.isArray(value) && value.every((item) => typeof item === "string" && item.trim() !== "");

/** Refuses a listed line with a line break: split, it would allow a line nobody listed as one. */
function refuseLineBreaks(file, lines) {
  const broken = lines.find((line) => /[\n\r]/.test(line));
  if (broken !== undefined) {
    throw new Error(
      `${CONFIG}: ${file}: a listed line holds a line break (one line per item): ${JSON.stringify(broken)}`,
    );
  }
}

/** The config, checked; throws on a malformed config so the check never runs empty. */
function parseConfig(text) {
  const config = JSON.parse(text);
  const files = config?.files;
  if (typeof files !== "object" || files === null || Array.isArray(files)) {
    throw new Error(`${CONFIG}: "files" must be an object`);
  }
  refuseUnknownKeys(config, KINDS, "");
  for (const [file, seam] of Object.entries(files)) {
    if (!isRepoPath(file)) {
      throw new Error(`${CONFIG}: "files": not a plain repository path: ${JSON.stringify(file)}`);
    }
    if (typeof seam?.why !== "string" || seam.why.trim() === "") {
      throw new Error(`${CONFIG}: ${file} needs a "why"`);
    }
    if (!Array.isArray(seam.added) || seam.added.some((line) => typeof line !== "string")) {
      throw new Error(`${CONFIG}: ${file}: "added" must be a list of lines`);
    }
    refuseUnknownKeys(seam, SEAM_KEYS, `${file}: `);
    refuseLineBreaks(file, seam.added);
    if (seam.announced !== undefined) {
      const announced = seam.announced;
      const shape = `${CONFIG}: ${file}: "announced" needs {"since": "YYYY-MM-DD", "added": [lines]}: the day it is announced and at least one line`;
      if (typeof announced !== "object" || announced === null || Array.isArray(announced)) {
        throw new Error(shape);
      }
      refuseUnknownKeys(announced, ANNOUNCED_KEYS, `${file}: "announced": `);
      if (!isDay(announced.since) || !isStringList(announced.added) || !announced.added.length) {
        throw new Error(shape);
      }
      refuseLineBreaks(file, announced.added);
      // Counted twice, a copied line would allow a second copy that nobody reviewed.
      const listed = new Set(seam.added.map((line) => line.trim()));
      const both = announced.added.find((line) => listed.has(line.trim()));
      if (both !== undefined) {
        throw new Error(
          `${CONFIG}: ${file}: ${JSON.stringify(both.trim())} is in "added" and "announced": step 2 moves a line from "announced" to "added", it does not copy it.`,
        );
      }
    }
  }
  if (config.forkFiles !== undefined && !isStringList(config.forkFiles)) {
    throw new Error(`${CONFIG}: "forkFiles" must be a list of paths`);
  }
  const pending = config.pending ?? {};
  if (typeof pending !== "object" || pending === null || Array.isArray(pending)) {
    throw new Error(`${CONFIG}: "pending" must map each path to its ceiling of fork lines`);
  }
  for (const [file, ceiling] of Object.entries(pending)) {
    if (!isRepoPath(file)) {
      throw new Error(`${CONFIG}: "pending": not a plain repository path: ${JSON.stringify(file)}`);
    }
    if (!Number.isSafeInteger(ceiling) || ceiling < 1) {
      throw new Error(`${CONFIG}: "pending": ${file} needs a ceiling of 1 or more fork lines`);
    }
    if (Object.hasOwn(files, file))
      throw new Error(`${CONFIG}: ${file} is in "files" and "pending"`);
  }
  const lost = config.lost ?? {};
  if (typeof lost !== "object" || lost === null || Array.isArray(lost)) {
    throw new Error(`${CONFIG}: "lost" must map each path to its count of upstream lines lost`);
  }
  for (const [file, entry] of Object.entries(lost)) {
    if (!Object.hasOwn(files, file) && !Object.hasOwn(pending, file)) {
      throw new Error(`${CONFIG}: "lost": ${JSON.stringify(file)} is not in "files" or "pending"`);
    }
    // `gone` (text gone) is at most `lines` (not kept in order) for any file, so more never matches.
    const { lines, gone, ...other } = entry ?? {};
    if (
      Object.keys(other).length > 0 ||
      !Number.isSafeInteger(lines) ||
      lines < 1 ||
      !Number.isSafeInteger(gone) ||
      gone < 0 ||
      gone > lines
    ) {
      throw new Error(
        `${CONFIG}: "lost": ${file} needs {"lines": N, "gone": M}, with N at least 1 and M from 0 to N`,
      );
    }
  }
  for (const pattern of config.forkFiles ?? []) {
    const path = pattern.replace(/^!/, "");
    if (
      path === "" ||
      path.startsWith("/") ||
      path.split("/").includes("..") ||
      /^\**\/?$/.test(path)
    ) {
      throw new Error(`${CONFIG}: "forkFiles": not a repository path pattern: ${pattern}`);
    }
  }
  // Last: the structure above is JSON.parse's reading, which keeps only the last of two equal keys
  // (two pull requests that each add an entry for one file): the other is shown but never applies.
  refuseDuplicateKey(text);
  return { files, pending, forkFiles: config.forkFiles ?? [], lost };
}

/** Throws when an object of `text` (valid JSON) has a key twice (findDuplicateKey). */
function refuseDuplicateKey(text) {
  const duplicate = findDuplicateKey(text);
  if (duplicate !== undefined) {
    throw new Error(
      `${CONFIG}: duplicate key ${JSON.stringify(duplicate)} (JSON keeps only the last, so the other is shown but never applies): merge them into one entry`,
    );
  }
}

/**
 * The first key an object of `text` (valid JSON) has twice, decoded, or undefined. JSON.parse keeps
 * the last one, so the other is shown in the list but never applies.
 */
function findDuplicateKey(text) {
  const objects = []; // A Set of keys per open object, null per open array.
  let atKey = false;
  for (let at = 0; at < text.length; at++) {
    const char = text[at];
    if (char === '"') {
      let end = at + 1;
      while (text[end] !== '"') end += text[end] === "\\" ? 2 : 1;
      const keys = objects.at(-1);
      if (keys && atKey) {
        const key = JSON.parse(text.slice(at, end + 1));
        if (keys.has(key)) return key;
        keys.add(key);
        atKey = false;
      }
      at = end;
    } else if (char === "{" || char === "[") {
      objects.push(char === "{" ? new Set() : null);
      atKey = char === "{";
    } else if (char === "}" || char === "]") {
      objects.pop();
      atKey = false;
    } else if (char === ",") {
      atKey = objects.at(-1) instanceof Set;
    }
  }
  return undefined;
}

/**
 * Why a pull request's own list cannot become main's (its format only: its rules are not in force
 * here), or undefined. Merged, a malformed list crashes every later run, the fix's run included.
 */
function ownListProblem(text, unreadable) {
  const own = `this change's own ${CONFIG}`;
  if (text === undefined && unreadable === undefined) return `${own}: this change deletes it.`;
  try {
    if (unreadable !== undefined) throw unreadable;
    // A split list's CONFIG has no "files"; combineList leaves one with a key twice as it is, and
    // that key, not the missing "files", is what to fix.
    const config = JSON.parse(text);
    if (config !== null && typeof config === "object" && !Object.hasOwn(config, "files")) {
      refuseDuplicateKey(text);
    }
    parseConfig(text);
    return undefined;
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    const reason = message.startsWith(`${CONFIG}: `) ? message.slice(CONFIG.length + 2) : message;
    return printable(`${own} is malformed: ${reason}`);
  }
}

// The "why" of a pending file fork-follow moves to "files" (see lowerList).
const MOVED_WHY =
  'Was "pending": fork-follow moved it here once it had no fork line left, as its "lost" entry still counts upstream lines it loses. No seam line: a fork line goes in a file of the fork\'s own.';

/**
 * `text` with `lowered` (pending/lost/added Maps, `hidden` Set) applied, as { text, changes }, or
 * undefined. Only lowers: a 0 count or spare "added" copy goes, an emptied "pending" file moves to
 * "files", a hidden file stops being a fork file ("forkFiles" entry or `!`). Parsed again after.
 */
function lowerList(text, lowered) {
  const raw = JSON.parse(text);
  const changes = [];
  const lost = raw.lost ?? {};
  const counts = ({ lines, gone }) => `${lines}/${gone}`;
  const lostAfter = Object.entries(lost).flatMap(([file, entry]) => {
    const found = lowered.lost.get(file);
    if (found === undefined) return [[file, entry]];
    // Each count only lowers: one that rose is refused, and nothing is written then.
    const to = {
      lines: Math.min(found.lines, entry.lines),
      gone: Math.min(found.gone, entry.gone),
    };
    if (to.lines === entry.lines && to.gone === entry.gone) return [[file, entry]];
    if (to.lines === 0) {
      changes.push(`${file}: "lost" ${counts(entry)} removed (no upstream line lost)`);
      return [];
    }
    changes.push(`${file}: "lost" ${counts(entry)} -> ${counts(to)}`);
    return [[file, { lines: to.lines, gone: to.gone }]];
  });
  if (raw.lost !== undefined) raw.lost = Object.fromEntries(lostAfter);
  const stillLost = new Set(lostAfter.map(([file]) => file));
  const moved = [];
  if (raw.pending !== undefined) {
    raw.pending = Object.fromEntries(
      Object.entries(raw.pending).flatMap(([file, ceiling]) => {
        const to = lowered.pending.get(file);
        if (to === undefined || to >= ceiling) return [[file, ceiling]];
        if (to === 0 && stillLost.has(file)) {
          changes.push(
            `${file}: "pending" ${ceiling} moved to "files" with no seam line (no fork line left; "lost" still counts its upstream lines)`,
          );
          moved.push(file);
          return [];
        }
        if (to === 0) {
          changes.push(`${file}: "pending" ${ceiling} removed (no fork line left)`);
          return [];
        }
        changes.push(`${file}: "pending" ${ceiling} -> ${to}`);
        return [[file, to]];
      }),
    );
  }
  for (const file of lowered.hidden ?? []) {
    const patterns = raw.forkFiles ?? [];
    const kept = patterns.filter((pattern) => pattern !== file);
    const named = forkFileTest(kept)(file);
    if (named) kept.push(`!${file}`);
    raw.forkFiles = kept;
    const what = !named
      ? "entry removed"
      : kept.length === patterns.length
        ? `entry replaced by "!${file}"`
        : `"!${file}" added`;
    changes.push(
      `${file}: "forkFiles" ${what} (upstream has it; a pull request's run took it for a fork file)`,
    );
  }
  // Spare "added" copies go, the first listed copies stay: only narrows what a change may add.
  for (const [file, used] of lowered.added ?? []) {
    if (!Object.hasOwn(raw.files ?? {}, file)) continue;
    const seam = raw.files[file];
    const kept = new Map();
    const removed = [];
    const added = seam.added.filter((item) => {
      const line = item.trim();
      const count = (kept.get(line) ?? 0) + 1;
      kept.set(line, count);
      if (count <= (used.get(line) ?? Infinity)) return true;
      removed.push(line);
      return false;
    });
    if (removed.length === 0) continue;
    changes.push(
      `${file}: "added" ${seam.added.length} -> ${added.length} lines (spare: ${removed.map((line) => `\`${line}\``).join(", ")})`,
    );
    seam.added = added;
  }
  // Appended through defineProperty: a file named `__proto__` stays an own key.
  for (const file of moved) {
    Object.defineProperty(raw.files, file, {
      value: { why: MOVED_WHY, added: [] },
      enumerable: true,
      writable: true,
      configurable: true,
    });
  }
  if (changes.length === 0) return undefined;
  const lowerText = `${JSON.stringify(raw, null, 2)}\n`;
  parseConfig(lowerText);
  return { text: lowerText, changes };
}

const hasConfig = (rev) => entryAt(rev, CONFIG)?.type === "blob";

/** Whether `file` belongs to the list: CONFIG or a path under ENTRIES. */
const isListFile = (file) => file === CONFIG || file.startsWith(ENTRIES);

/** The upstream path whose entry `file` (a path under ENTRIES) holds; throws for any other file there. */
function entryFile(file) {
  const upstream = file.slice(ENTRIES.length, -ENTRY_SUFFIX.length);
  if (file !== ENTRIES_README && (!file.endsWith(ENTRY_SUFFIX) || upstream === "")) {
    throw new Error(
      `${CONFIG}: ${file}: not an entry file: ${ENTRIES} holds <upstream path>${ENTRY_SUFFIX} files and its README.md only`,
    );
  }
  return file === ENTRIES_README ? undefined : upstream;
}

/**
 * The list as one JSON text, from CONFIG's `text` and `entries` ([path, text] for each file under
 * ENTRIES): CONFIG with "files" built from the entry files, in path order. CONFIG's own "files" is
 * the layout from before the split, read as it is when there are no entry files (an old commit).
 * Returns { text, split }; a malformed CONFIG comes back as it is, for parseConfig to say why.
 */
function combineList(text, entries) {
  let config;
  try {
    config = JSON.parse(text);
  } catch {
    return { text, split: false };
  }
  if (config === null || typeof config !== "object" || Array.isArray(config)) {
    return { text, split: false };
  }
  const seams = entries.filter(([file]) => entryFile(file) !== undefined);
  if (Object.hasOwn(config, "files")) {
    if (seams.length === 0) return { text, split: false };
    throw new Error(
      `${CONFIG}: "files" is in the list and in ${ENTRIES}: each entry goes in its own file, ${ENTRIES}<upstream path>${ENTRY_SUFFIX} (${ENTRIES_README}).`,
    );
  }
  // JSON.parse keeps only the last of two equal keys: left as it is, parseConfig names it.
  if (findDuplicateKey(text) !== undefined) return { text, split: false };
  const files = {};
  for (const [file, entryText] of [...seams].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))) {
    let seam;
    try {
      seam = JSON.parse(entryText);
    } catch (error) {
      throw new Error(
        `${CONFIG}: ${file}: not JSON (${error instanceof Error ? error.message : error})`,
        {
          cause: error,
        },
      );
    }
    const duplicate = findDuplicateKey(entryText);
    if (duplicate !== undefined) {
      throw new Error(
        `${CONFIG}: ${file}: duplicate key ${JSON.stringify(duplicate)} (JSON keeps only the last, so the other is shown but never applies): merge them into one`,
      );
    }
    // Through defineProperty: an entry for a file named `__proto__` stays an own key.
    Object.defineProperty(files, entryFile(file), {
      value: seam,
      enumerable: true,
      writable: true,
      configurable: true,
    });
  }
  const { "//": comment, ...rest } = config;
  const combined = { ...(comment === undefined ? {} : { "//": comment }), files, ...rest };
  return { text: `${JSON.stringify(combined, null, 2)}\n`, split: true };
}

/**
 * Whether `text` is a list in the one-file layout: a JSON object with "files" and no key twice.
 * Any other text that combineList left unsplit is malformed, which ownListProblem names.
 */
function holdsFiles(text) {
  try {
    const config = JSON.parse(text);
    return (
      config !== null &&
      typeof config === "object" &&
      !Array.isArray(config) &&
      Object.hasOwn(config, "files") &&
      findDuplicateKey(text) === undefined
    );
  } catch {
    return false;
  }
}

/** The list at `rev` ({ text, split }, see combineList), or undefined when `rev` has no CONFIG. */
function readList(rev) {
  const text = textAt(rev, CONFIG);
  if (text === undefined) return undefined;
  const files = pathsAt(rev).filter((file) => file.startsWith(ENTRIES));
  prefetchTexts([rev], files);
  return combineList(
    text,
    files.map((file) => {
      const entry = textAt(rev, file);
      if (entry === undefined) throw new Error(`${CONFIG}: ${file}: not a file`);
      return [file, entry];
    }),
  );
}

/**
 * The files that hold the list `text` (one JSON text, as combineList returns it) in a layout:
 * split, CONFIG without "files" and one entry file per "files" key; else CONFIG alone. A Map of
 * path to text.
 */
function splitList(text, split) {
  if (!split) return new Map([[CONFIG, text]]);
  const { files, ...rest } = JSON.parse(text);
  const out = new Map([[CONFIG, `${JSON.stringify(rest, null, 2)}\n`]]);
  for (const [file, seam] of Object.entries(files)) {
    out.set(`${ENTRIES}${file}${ENTRY_SUFFIX}`, `${JSON.stringify(seam, null, 2)}\n`);
  }
  return out;
}

/**
 * Writes the list in `listFile` (one JSON text, as --lowered-list writes it) into the checkout in
 * its own list's layout; returns each path written or removed, for git add (fork-follow). Removes
 * tracked entry files only: an untracked one there is left alone, as git add could not take it.
 */
function writeList(listFile, root = ".") {
  const text = fs.readFileSync(listFile, "utf8");
  parseConfig(text);
  const own = fs.readFileSync(`${root}/${CONFIG}`, "utf8");
  const split = !Object.hasOwn(JSON.parse(own), "files");
  const want = splitList(text, split);
  // The index, not the folder: what the commit holds. A file deleted but not staged is still here.
  const tracked = new Set(
    git(["ls-files", "-z", "--", CONFIG, ENTRIES], { cwd: root }).split("\0").filter(Boolean),
  );
  const touched = [];
  for (const file of tracked) {
    if (!split || !file.startsWith(ENTRIES) || file === ENTRIES_README || want.has(file)) continue;
    fs.rmSync(`${root}/${file}`, { force: true });
    touched.push(file);
  }
  // The same JSON in another layout (the formatter's) is left as it is.
  const same = (file, content) => {
    try {
      const was = JSON.stringify(JSON.parse(fs.readFileSync(file, "utf8")));
      return was === JSON.stringify(JSON.parse(content));
    } catch {
      return false;
    }
  };
  for (const [file, content] of want) {
    const at = `${root}/${file}`;
    // An untracked file is written and returned even when it already reads the same: else the
    // commit would miss it.
    if (tracked.has(file) && fs.existsSync(at) && same(at, content)) continue;
    fs.mkdirSync(at.slice(0, at.lastIndexOf("/")), { recursive: true });
    fs.writeFileSync(at, content);
    touched.push(file);
  }
  return touched;
}

/** Whether commit `a` is in `b`'s history. */
function isAncestor(a, b) {
  try {
    git(["merge-base", "--is-ancestor", a, b]);
    return true;
  } catch (error) {
    if (error.status === 1) return false;
    throw error;
  }
}

/** Reads the list at `rev` (readList); throws when that commit has none or it is malformed. */
function readConfigAt(rev) {
  if (!hasConfig(rev)) throw new Error(`${rev} has no ${CONFIG}`);
  try {
    return parseConfig(readList(rev).text);
  } catch (error) {
    // Names the commit: on a pull request main's list, the merge-base's and its own are all read.
    const message = error instanceof Error ? error.message : String(error);
    throw new Error(
      message.startsWith(`${CONFIG}: `)
        ? `${CONFIG} at ${rev.slice(0, 12)}: ${message.slice(CONFIG.length + 2)}`
        : `${CONFIG} at ${rev.slice(0, 12)}: ${message}`,
      { cause: error },
    );
  }
}

function parseArgs(argv) {
  const args = [...argv];
  const flag = (name) => {
    const at = args.indexOf(name);
    if (at !== -1) args.splice(at, 1);
    return at !== -1;
  };
  const fromUpstream = flag("--from-upstream");
  const afterRebase = flag("--after-rebase");
  const noUpstream = flag("--no-upstream");
  const option = (name) => {
    const at = args.indexOf(name);
    if (at === -1) return { value: undefined };
    const value = args[at + 1];
    if (!value || value.startsWith("--")) return undefined;
    args.splice(at, 2);
    return { value };
  };
  const configRef = option("--config-ref");
  const approvalsRef = option("--approvals-ref");
  const loweredList = option("--lowered-list");
  const upstreamUrl = option("--upstream");
  if (!configRef || !approvalsRef || !loweredList || !upstreamUrl) return undefined;
  if (args.length !== 2 || args.some((arg) => arg.startsWith("--"))) return undefined;
  // A pull request's run never runs from upstream; only a run from upstream has a rebase behind it.
  if (fromUpstream ? (configRef.value ?? approvalsRef.value) !== undefined : afterRebase)
    return undefined;
  // From upstream the base is upstream already; --no-upstream leaves no upstream to name.
  if ((fromUpstream || noUpstream) && upstreamUrl.value !== undefined) return undefined;
  if (fromUpstream && noUpstream) return undefined;
  // Only a run after a rebase lowers the list: fork-follow commits it into the rebased series.
  if (loweredList.value !== undefined && !afterRebase) return undefined;
  return {
    configRef: configRef.value,
    approvalsRef: approvalsRef.value,
    loweredList: loweredList.value,
    upstreamUrl: upstreamUrl.value,
    noUpstream,
    fromUpstream,
    afterRebase,
    base: args[0],
    head: args[1],
  };
}

/** Runs `body` with one run's reads (treeAt, the blob cache); main runs the whole check in it. */
function withReads(body) {
  const outer = reads;
  reads = { trees: new Map(), blobs: new Map(), partial: undefined };
  try {
    return body();
  } finally {
    reads = outer;
  }
}

function main(argv) {
  if (argv[0] === "--write-list") {
    if (argv.length !== 2) return check([]);
    for (const file of writeList(argv[1])) console.log(file);
    return 0;
  }
  return withReads(() => check(argv));
}

/**
 * FORK_SEAM_FROM_UPSTREAM=true (fork-checks.yml, when main was rewritten since the night's last pass) stands for
 * --from-upstream on the night run's one-line call, `--config-ref <tip> <upstream commit> <tip>`: main whole from
 * the upstream commit it sits on, judged by the tip's list, as fork-follow runs it. Only with a list from the head
 * itself (never a pull request's call, whose list is main's); "false" or unset: the call as it reads.
 */
function fromUpstreamEnv(parsed, env = process.env) {
  const value = env.FORK_SEAM_FROM_UPSTREAM;
  if (value === undefined || value === "" || value === "false" || !parsed) return parsed;
  if (value !== "true") return undefined;
  if (parsed.fromUpstream || parsed.noUpstream || parsed.upstreamUrl !== undefined)
    return undefined;
  if (parsed.configRef === undefined) return undefined;
  let revs;
  try {
    revs = [parsed.configRef, parsed.head].map((rev) =>
      git(["rev-parse", "--verify", "--quiet", `${rev}^{commit}`], { stdio: "pipe" }).trim(),
    );
  } catch {
    return undefined;
  }
  if (revs[0] !== revs[1]) return undefined;
  return { ...parsed, fromUpstream: true, configRef: undefined, approvalsRef: undefined };
}

function check(argv) {
  const parsed = fromUpstreamEnv(parseArgs(argv));
  if (!parsed) {
    console.error(
      "Usage: fork-seam-check.cjs [--config-ref <rev>] [--approvals-ref <rev>] [--upstream <https url> | --no-upstream] <base> <head>\n" +
        "       fork-seam-check.cjs --from-upstream [--after-rebase [--lowered-list <path>]] <upstream> <head>\n" +
        "       fork-seam-check.cjs --write-list <path>\n" +
        "FORK_SEAM_FROM_UPSTREAM=true stands for --from-upstream on a --config-ref <head> <upstream> <head> call (fork-checks.yml).",
    );
    return 2;
  }
  const { base, head } = parsed;
  // Only the caller knows that `base` is upstream (fork-follow says so): a base without the list
  // used to be taken for upstream, and an upstream that has one (a fork of this fork) for main.
  const upstream = parsed.fromUpstream;
  const mergeBase = git(["merge-base", base, head]).trim();
  if (!upstream) {
    // A pull request's base and merge-base are the fork's: without the list, the whole old series
    // (or a base branch that dropped the list) would count as this change's lines.
    const stale = !hasConfig(base)
      ? `The base ${base} has no ${CONFIG}: open the pull request against main or a branch of it (a run from an upstream commit passes --from-upstream).`
      : !hasConfig(mergeBase)
        ? `This branch predates the last rebase of its base onto upstream (the merge-base ${mergeBase.slice(0, 12)} has no ${CONFIG}). Update the branch from its base; the seam check then judges only its own lines.`
        : undefined;
    if (stale) {
      console.error(stale);
      return 1;
    }
  }
  const configRef = parsed.configRef ?? (upstream ? head : base);
  const light = parsed.noUpstream && parsed.configRef === head;
  const policyRef = light ? base : configRef;
  const policy = readConfigAt(policyRef);
  // Light PRs can record new seam lines directly. Deltas (pending ceilings, lost lines and
  // dropped copies) still need the counts before the change, or a reduction is applied twice.
  const selected = light ? readConfigAt(head) : policy;
  const config = light
    ? { ...policy, files: selected.files, forkFiles: selected.forkFiles }
    : policy;
  const removed = parseRemoved(textAt(policyRef, REMOVED));
  const atBase = (file) => textAt(mergeBase, file);
  const atHead = (file) => textAt(head, file);
  const changed = git(["diff", "--no-renames", "--name-only", "-z", mergeBase, head])
    .split("\0")
    .filter(Boolean);
  // The files the checks below read at these commits, in one batch (anything else reads alone).
  prefetchTexts(
    [configRef, mergeBase, head],
    [
      CONFIG,
      REMOVED,
      ...Object.keys(config.files),
      ...Object.keys(config.pending),
      ...Object.keys(config.lost),
      ...changed,
    ],
  );
  const isForkFile = forkFileTest(config.forkFiles);
  // The list as one text (readList): an entry file it cannot take is the own list's problem.
  const listAt = (rev) => {
    try {
      return { list: readList(rev) };
    } catch (error) {
      return { error };
    }
  };
  const own = upstream ? {} : listAt(head);
  const ownList = own.list?.text;
  const editsList =
    !upstream && (own.error !== undefined || ownList !== listAt(mergeBase).list?.text);
  const listProblem = !editsList
    ? undefined
    : own.error !== undefined
      ? ownListProblem(undefined, own.error)
      : own.list !== undefined &&
          !own.list.split &&
          holdsFiles(ownList) &&
          readList(policyRef).split
        ? printable(
            `this change's own ${CONFIG} still holds "files": main keeps each entry in its own file, ${ENTRIES}<upstream path>${ENTRY_SUFFIX}. Update the branch from main first; if ${CONFIG} then conflicts, keep main's copy and write each entry this change added or changed to its own file there (${ENTRIES_README}).`,
          )
        : ownListProblem(ownList);
  // A pull request that moves fork lines out of a "pending" file lowers its ceiling in its own
  // list (read only for that: a lower ceiling never widens the gate).
  let ownPending;
  let ownFiles;
  let ownLost;
  let ownConfig;
  let baseList;
  if (!upstream && listProblem === undefined && ownList !== undefined) {
    try {
      ownConfig = parseConfig(ownList);
      ({ pending: ownPending, files: ownFiles, lost: ownLost } = ownConfig);
    } catch {
      ownPending = undefined; // The list judged it is main's; a malformed own one is said below.
    }
    try {
      baseList = readConfigAt(mergeBase);
    } catch {
      baseList = undefined; // Unreadable: every entry counts as edited (listEditedFiles).
    }
  }
  const baseFiles = baseList?.files;
  // Fork tests full and light PRs can remove lines with their entries. On a light PR the range
  // starts at the merge commit's first parent, not an arbitrary branch point.
  const rangeBaseFiles =
    parsed.configRef !== undefined &&
    git(["rev-parse", configRef]).trim() === git(["rev-parse", head]).trim()
      ? baseFiles
      : undefined;
  const lowered =
    parsed.loweredList === undefined
      ? undefined
      : { pending: new Map(), lost: new Map(), added: new Map(), hidden: new Set() };
  const unlisted = findUnlistedChanges(config, {
    changed,
    atBase,
    atHead,
    atMain: (file) => textAt(policyRef, file),
    upstream,
    isForkFile,
    removed,
    afterRebase: parsed.afterRebase,
    ownPending,
    ownFiles,
    ownLost,
    rangeBaseFiles,
    lowered,
  });
  // The own list's edits that only upstream can check, counted below.
  const edits =
    upstream || ownConfig === undefined
      ? { files: [], pending: [], lost: [], forkFiles: false }
      : { files: listEditedFiles(baseFiles, ownFiles), ...listEditedCounts(baseList, ownConfig) };
  const restorable = restorableLost(config, ownLost, edits.lost);
  // Main's "lost" entries that differ from the merge-base's: the branch's own may be stale.
  const entryOf = (lost, file) => (Object.hasOwn(lost, file) ? lost[file] : { lines: 0, gone: 0 });
  const staleLost = new Set(
    baseList === undefined
      ? []
      : [...new Set([...Object.keys(config.lost), ...Object.keys(baseList.lost)])].filter(
          (file) => {
            const [a, b] = [entryOf(config.lost, file), entryOf(baseList.lost, file)];
            return a.lines !== b.lines || a.gone !== b.gone;
          },
        ),
  );
  // Never from `configRef`: on the light lane that is the pull request's own head.
  const approved = approvedEdits(readApprovals(parsed.approvalsRef), mergeBase, head);
  for (const { file, why } of approved)
    console.log(`Approved edit (${APPROVALS}), its upstream lines may go: ${file}: ${why}`);
  const lost = findLostLines(config, {
    approved: new Set(approved.map(({ file }) => file)),
    atBase,
    atHead,
    upstream,
    afterRebase: parsed.afterRebase,
    lowered,
    restorable,
    staleLost,
    rangeBaseFiles,
    isForkFile,
  });
  const spare = findSpareSeamLines(policy.files, {
    atBase,
    atHead,
    upstream,
    afterRebase: parsed.afterRebase,
    ownFiles,
    baseFiles,
    lowered,
  });
  // Counts the own list changes (seam "added", "pending", "lost", "forkFiles", a move to "files")
  // and the pending files' text changes main's list cannot check: only upstream can. Every way the count cannot run refuses (fail
  // closed); fork-tests' run on the merge commit passes --no-upstream, as fork-checks' run counts.
  const promoted = upstream ? [] : promotedFiles(config, ownFiles, ownPending);
  // The "pending" files whose text this change edits. Main's tree cannot tell which line it drops
  // is upstream's: a swapped upstream line (one out, one in) keeps every count it sees, and
  // fork-follow then refuses main. Counted from upstream as fork-follow counts them: fork
  // lines against the own ceiling, lost lines against the own "lost" entry.
  const changedFiles = new Set(changed);
  const pendingEdited =
    upstream || ownConfig === undefined
      ? []
      : Object.keys(config.pending).filter((file) => {
          if (!changedFiles.has(file)) return false;
          const [before, after] = [atBase(file), atHead(file)];
          return before !== undefined && after !== undefined && before !== after;
        });
  const toCount = [
    ...new Set([...promoted, ...edits.files, ...edits.pending, ...pendingEdited]),
  ].sort();
  const lostToCount = [...new Set([...edits.lost, ...pendingEdited])].sort();
  const countedCeilings = [];
  const cannotCount = [];
  if (toCount.length > 0 || lostToCount.length > 0 || edits.forkFiles) {
    const seamEdited = edits.files.filter((file) => !promoted.includes(file));
    const ceilingEdited = edits.pending.filter((file) => !promoted.includes(file));
    const listDoes = [
      ...(promoted.length > 0
        ? [`moves ${promoted.join(", ")} from "pending" to "files"`]
        : seamEdited.length > 0
          ? ["edits their seam lines"]
          : []),
      ...(ceilingEdited.length > 0
        ? [`changes the "pending" ceiling of ${ceilingEdited.join(", ")}`]
        : []),
      ...(edits.lost.length > 0 ? [`changes the "lost" entry of ${edits.lost.join(", ")}`] : []),
      ...(edits.forkFiles ? ['changes "forkFiles"'] : []),
    ];
    const does = [
      ...(listDoes.length > 0 ? [`${listDoes.join(", and ")} in its ${CONFIG}`] : []),
      ...(pendingEdited.length > 0
        ? [
            `changes the text of the "pending" file${pendingEdited.length === 1 ? "" : "s"} ${pendingEdited.join(", ")} (a pull request's run cannot tell an upstream line from a fork line there)`,
          ]
        : []),
    ];
    const subjects = [...new Set([...toCount, ...lostToCount])].sort();
    const what = `${subjects.length > 0 ? subjects.join(", ") : '"forkFiles"'}: this change ${does.join(", and ")}`;
    const named = parsed.noUpstream
      ? {}
      : parsed.upstreamUrl === undefined
        ? upstreamNamedAt(configRef)
        : {
            url: parsed.upstreamUrl,
            problem: upstreamUrlProblem(parsed.upstreamUrl, "--upstream"),
          };
    if (parsed.noUpstream) {
      console.log(
        printable(
          `Note: ${what}; --no-upstream: whether each entry lists exactly the fork lines is checked by Fork checks (at night on main for light runs).`,
        ),
      );
    } else if (named.problem !== undefined) {
      cannotCount.push(
        `${what}, but ${named.problem}, so their fork lines cannot be counted: fix that with a pull request to main first.`,
      );
    } else {
      const found = upstreamBase(named.url, configRef, [configRef, head]);
      if (found.problem !== undefined) {
        cannotCount.push(`${what}, but ${found.problem}, so their fork lines cannot be counted.`);
      } else if (!isAncestor(found.rev, head)) {
        cannotCount.push(
          `${what}, but this branch does not have upstream's commit ${found.rev.slice(0, 12)} that ${configRef.slice(0, 12)} sits on, so their fork lines cannot be counted: update the branch from its base.`,
        );
      } else {
        const name = found.rev.slice(0, 12);
        const atUpstream = (file) => textAt(found.rev, file);
        prefetchTexts([found.rev, head], [...toCount, ...lostToCount]);
        countedCeilings.push(
          ...findListedNotFork(toCount, ownFiles, {
            atUpstream,
            atHead,
            name,
            promoted: new Set(promoted),
            ownPending,
            wasPending: new Set([
              ...Object.keys(config.pending),
              ...Object.keys(baseList?.pending ?? {}),
            ]),
          }),
          ...findLostNotUpstream(lostToCount, ownLost, {
            atUpstream,
            atHead,
            name,
            wasLost:
              baseList === undefined
                ? undefined
                : new Set([...Object.keys(config.lost), ...Object.keys(baseList.lost)]),
            staleLost,
          }),
          ...(edits.forkFiles
            ? findOwnHiddenFiles(
                pathsAt(found.rev),
                ownConfig.forkFiles,
                baseList?.forkFiles,
                atHead,
              )
            : []),
        );
        if (countedCeilings.length === 0) {
          console.log(
            printable(
              `Note: ${what}; each entry lists exactly the fork lines counted from upstream (${name}, the merge-base of ${configRef.slice(0, 12)} and ${named.url}).`,
            ),
          );
        }
      }
    }
  }
  // A ceiling above the count is fixed by lowering it, not by moving lines: its own hint. A count
  // that rose with a rebase names the operator's step in its own text.
  const ceilings = [...unlisted.ceilings, ...lost.ceilings, ...spare.ceilings, ...countedCeilings];
  const rises = [...unlisted.rises, ...lost.rises];
  // A PR author sets their own commit date. Date announcements by the policy commit.
  const today = upstream ? undefined : commitDay(policyRef);
  const late = [];
  const reasons = [
    // A pull request's base is its base branch's tip: a listed copy another change has merged
    // there since this branch's merge-base is spent.
    ...findSeamBreaches(config.files, {
      atBase,
      atHead,
      upstream,
      today,
      late,
      atTip: upstream ? undefined : (file) => textAt(base, file),
      restorable,
      lost: config.lost,
      staleLost,
    }),
    ...lost.reasons,
    ...unlisted.reasons,
    ...(upstream ? findHiddenUpstreamFiles(pathsAt(mergeBase), isForkFile, atHead, lowered) : []),
  ];
  const expired = upstream ? findExpiredAnnouncements(config.files, commitDay(head)) : [];
  // A change that edits its list and something else keeps main's in-date announcements.
  const listOnly = changed.every(isListFile);
  const dropped =
    editsList && ownFiles !== undefined && !listOnly
      ? findDroppedAnnouncements(policy.files, baseFiles, ownFiles, today)
      : [];
  // Upstream added an announced line: pushed, main's tree fails the stale-list test that
  // fork-checks runs for every pull request (the fix's too). Stop before the push.
  const landed = upstream
    ? findLandedAnnouncements(config.files, atHead).map(
        ({ file, line, count }) =>
          `${file}: the announced line \`${line}\` is already in the head's file (${count}× there): upstream added it, so no fork pull request can (a line upstream has is never a seam line).`,
      )
    : [];
  const from = parsed.configRef ? `--config-ref ${configRef}` : upstream ? "the head" : "the base";
  const notes = [
    ...findListedGone(config, { atBase, atHead }),
    ...unlisted.notes,
    ...lost.notes,
    ...spare.notes,
  ];
  for (const note of notes) console.log(printable(`Note: ${note}`));
  if (editsList) {
    console.log(`Note: this change edits ${CONFIG}; it is judged by the list in ${from}.`);
    if (listProblem === undefined) {
      const own = parseConfig(ownList).files;
      const now = new Date().toISOString().slice(0, 10);
      for (const warning of findAnnouncementWarnings(own, policy.files, now)) {
        console.log(printable(`Warning: ${warning}`));
      }
    }
  }
  const counted = upstream ? "every upstream file" : "every upstream file it changes";
  if (listProblem !== undefined) {
    console.error(listProblem);
    console.error(
      `Fix the list in this change: merged, it is main's list, and a malformed one stops every later pull request and fork-follow run.`,
    );
  }
  const refused = [...reasons, ...late, ...rises, ...ceilings, ...expired, ...landed, ...dropped];
  if (cannotCount.length > 0) {
    // Not a seam breach: the count could not run, so nothing in this change is known wrong yet.
    console.error(
      `Could not count this change's list edits from upstream (an upstream, fetch or branch problem, not a wrong list; list from ${from}):`,
    );
    for (const problem of cannotCount) console.error(printable(`- ${problem}`));
    console.error(
      "Run the check again once the cause is fixed: \"Re-run failed jobs\" on the pull request's Fork checks run (the same commits and main's script), or push to the branch. By hand: --upstream <https url>.",
    );
  }
  if (refused.length === 0) {
    if (listProblem !== undefined || cannotCount.length > 0) return 1;
    if (lowered !== undefined) {
      // After a rebase only: fork-follow commits the lowered list into the rebased series.
      const listText = readList(configRef).text;
      const lower = lowerList(listText, lowered);
      const isStillFork = forkFileTest(parseConfig(lower?.text ?? listText).forkFiles);
      const still = [...lowered.hidden].filter((file) => isStillFork(file));
      if (still.length > 0) {
        for (const file of still) {
          console.error(
            printable(`${file}: the lowered list still takes this upstream file for a fork file.`),
          );
        }
        return 1;
      }
      if (lower !== undefined) {
        fs.writeFileSync(parsed.loweredList, lower.text);
        for (const change of lower.changes) console.log(printable(`Lowered: ${change}`));
      }
    }
    console.log(
      `Fork lines in upstream files: only the pinned seams (${counted}; list from ${from}).`,
    );
    return 0;
  }
  console.error(
    `Fork changes to upstream files must stay within the seam lines in ${CONFIG} (list from ${from}):`,
  );
  for (const reason of refused) console.error(printable(`- ${reason}`));
  if (reasons.length > 0) {
    console.error(
      "Put the change in a file of the fork's own (a fork setting goes in " +
        "packages/contracts/src/forkSettings.ts; see docs/fork/updates.md). A new seam line needs " +
        `its own entry in ${CONFIG}, which the owner approves.`,
    );
  }
  if (ceilings.length > 0) {
    console.error(
      `Lower each "pending" ceiling and "lost" count, and drop each spare "added" copy, named above (or remove the entry, or set the value its line names) in ${CONFIG}: in this change's list where the line says so, otherwise with a pull request to main.`,
    );
  }
  if (late.length > 0) {
    console.error(
      `Announce each line named above again (${SINCE_AGAIN}) in ${CONFIG} with a list-only pull request to main, then update this change from main (docs/fork/updates.md, "Adding a seam line").`,
    );
  }
  if (expired.length > 0) {
    console.error(
      `Announce each line named above again (${SINCE_AGAIN}) or remove its announcement, with a list-only pull request to main; only then step 2. Step 2 alone is refused once main's commit date is past the announcement's days too (a pull request's run dates it by that; docs/fork/updates.md, "Adding a seam line").`,
    );
  }
  if (landed.length > 0) {
    console.error(
      `Remove each announcement named above from ${CONFIG} with a list-only pull request to main, then run fork-follow again. The series was not pushed: pushed, main's seam-check tests ("no announced line is in its file yet") would fail every pull request.`,
    );
  }
  return 1;
}

module.exports = {
  CONFIG,
  fromUpstreamEnv,
  combineList,
  ENTRIES,
  GENERATED,
  compileForkPattern,
  findAnnouncementWarnings,
  findDroppedAnnouncements,
  findDuplicateKey,
  findExpiredAnnouncements,
  findHiddenUpstreamFiles,
  findListedGone,
  findLostLines,
  findListedNotFork,
  findLostNotUpstream,
  findOwnHiddenFiles,
  FETCH_ATTEMPT_MS,
  FETCH_TOTAL_MS,
  listEditedCounts,
  listEditedFiles,
  findSeamBreaches,
  findSpareSeamLines,
  findStaleSeamLines,
  findUnlistedChanges,
  forkFileTest,
  lineCounts,
  lostLines,
  lowerList,
  ownListProblem,
  parseConfig,
  parseRemoved,
  prefetchTexts,
  promotedFiles,
  restorableLost,
  sameLines,
  splitList,
  textAt,
  FOLLOW_FILE,
  UPSTREAM_FILE,
  UPSTREAM_REF,
  upstreamBase,
  upstreamNamedAt,
  withReads,
  writeList,
};

if (require.main === module) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (error) {
    console.error(
      printable(`fork-seam-check crashed: ${error instanceof Error ? error.message : error}`),
    );
    process.exitCode = 3;
  }
}
