"""Which lens reads a change needs by the `review` block's path rules (README.md, "Review rules", How the gate judges).

Pure: the changed paths come in (parse_name_status reads `git diff --name-status -z -M`; head_check.changed_paths runs
git), the judgement goes out. Nothing here reads GitHub, a file or the clock, so the same input gives the same answer
every time, and the TypeScript side can be tested on the same vectors (review.vectors.json).

  - Every changed path belongs to the first rule with a glob that matches it, unless a glob of a rule the rule's
    `except_rules` names matches it too: then it goes on down the list (first_rule). A rename or copy counts under its
    old AND its new path; a delete, a mode change and a type change count under their path.
  - Built-in protected paths, not configurable: the config file itself, every lens prompt file named in `lenses`, and
    `.github/workflows/**`. Such a path also counts for the first critical rule of the list, whatever rule it
    belongs to.
  - The heaviest weight hit is the change's weight. The required lenses are the lenses of every rule that was hit,
    whatever its weight, in the order of the rules and of each rule's list, each name once: each rule's paths get
    their own rule's read, so an app change plus one gate file needs the code lens and the gate lenses (owner
    decision: issue #82, "one extra review"), never the gate lenses alone.
  - No changed path at all (an empty diff) counts as the catch-all rule: the change is judged as a new folder would
    be, never as "no lens needed".
  - The pin-only class (issue #1714), only with the optional `pin_only` key: a change whose every changed line moves
    the fork CI pin (pin_only_problem) takes that key's lenses instead of those the catch-all rule and the protected
    paths would add (a rule of the consumer's own for these files keeps its lenses unless `pin_only.replaces` names it:
    own_rules; the weight stays the path rules'). Deciding it needs the two sides of every changed file and the base's
    pin files (PinSides, read by head_check.pin_sides), not only the names; any doubt (a line it cannot prove is a pin
    swap where GitHub reads one, a side it could not read, a base that changed the file since the merge base) leaves
    the path judgement.
Unknown never judges: a path no rule matches, a protected path with no critical rule (the parser refuses both, so
only a hand-built rule set gets here) or a diff line this module cannot read raises JudgeError, which the gate turns
into a failure.

judge_rounds judges the review itself, from the lens comments (README.md, "Review rules", Findings and rounds):
  - Findings (`findings: true`): a lens whose newest entry has a blocker or major finding (read_findings: labels,
    headings, bold, tables, folded Unicode; never inside a fenced code block) fails the head, until that lens posts a
    new report on a fixed head without one (a later round of the same lens clears it; another lens's clean read never
    does, head_check.review_rounds), or a person's override newer than the report covers it (every older report,
    blockers too, of any lens and round). A person is a login listed in `override_authors`; none listed (the default)
    means no override clears anything. A report with no findings section (a blocker label and a major label, `none`
    allowed) cannot be judged and fails that lens.
    Owner decision: issue #99.
  - Rounds: a round is a lens read of a different change, not of a different sha (head_check.own_change: the diff from
    the merge base, so a head that only merges the base in is the same round), old, edited and hidden headers too. The
    cap counts FIX rounds, not reads (fix_rounds): the first round counts, and a later one only when the round before it
    had a blocker or major, or its findings cannot be read (no findings section, an edited, hidden or unread report, no
    body given). A confirm read after a round with no blocker or major is no round, a read of a merge-in after it too; a
    merge that resolves a conflict after a round with a major is a fix round (git cannot tell a resolution from a fix).
    A round marker (`r3`) higher than the reads seen says a read was deleted: its findings are unknown, so then every
    read counts, the marker too. From round `rounds.approach_at` the approach lens is required. `rounds.max` only plans
    how many fix rounds start (T3's lens_start); a round past it never fails the head by itself (owner 12-13: the latest
    reads decide, issue #100 as amended). A person's override for the head, newer than every lens comment, waives the
    approach lens. Owner decisions: issue #100 (cap), 2026-11-16 (one fix round; round 3+ never by default; the cap
    stops fix loops, not reads).
Pure as judge is: the lens comments come in (lens.Review.lens_scan), the verdict goes out.

has_state_line says what counts as a report's `state:` line (the answer to the state question). The `state_line`
setting is parsed but not enforced yet; the review kit (fork-kit/review, `check`) imports this rule, so the gate and
the kit read one rule when the gate starts enforcing it.
"""
import bisect
import html
import itertools
import json
import re
import unicodedata
import dataclasses
from dataclasses import dataclass

import lens
import review_config
import review_glob

WORKFLOWS = '.github/workflows/**'
# Every status `git diff --name-status` prints for two trees: Added, Copied, Deleted, Modified, Renamed, Type changed.
# U (unmerged), X (unknown) and B (broken pair, -B only) never come from a tree-to-tree diff without -B: unknown, so
# refused.
ONE_PATH, TWO_PATHS = set('ADMT'), set('CR')
SHOW_PATHS = 5   # paths named per rule in the summary; the count says how many there are


class JudgeError(Exception):
    """The judge cannot say which lenses the change needs: the gate fails the head."""


@dataclass(frozen=True)
class Hit:
    rule: str
    weight: str
    paths: tuple   # the changed paths that counted for this rule, in diff order


@dataclass(frozen=True)
class Judgement:
    weight: str
    lenses: tuple      # the required lens names, in rule order, each once; pin-only: the pin_only key's
    hits: tuple        # of Hit, in rule order: every rule at least one path counted for
    protected: tuple   # the changed paths that are built-in protected
    paths: int         # how many different changed paths were judged
    # None: the config has no pin_only key, or the changed names alone rule the class out (pin_files). '': the change
    # is pin-only (`lenses` are the key's). Else why a change of pin files only is not pin-only.
    pin_only: str | None = None
    by_path: tuple = ()   # pin-only: the lenses the path rules alone would have required
    pin_move: str = ''    # pin-only: `ci/vA to ci/vB`, and how many review-kit link files moved with it
    kept: tuple = ()      # pin-only: the rules whose own lenses stay required (own_rules)
    replaced: tuple = ()  # pin-only: the rules that would keep theirs, but pin_only.replaces names them
    # None: the config has no small_change key. '': the change is small (no lens; `by_path` holds what the path rules
    # alone require). Else why it is not small. `lines`: the changed lines counted, None when unknown.
    small: str | None = None
    lines: int | None = None

    def text(self):
        """One line for the check summary: weight, lenses, then why. Pin-only: the class first, then what the path
        rules alone say, so the summary shows why fewer lenses than critical are required."""
        lenses = ', '.join(self.by_path if self.pin_only == '' else self.lenses) or 'none'
        why = '; '.join(f'{h.rule} ({h.weight}): {_some(h.paths)}' for h in self.hits)
        protected = f'; protected: {_some(self.protected)}' if self.protected else ''
        text = f'{self.weight}, lenses {lenses} ({self.paths} changed path{"s" if self.paths != 1 else ""}; {why}' \
               f'{protected})'
        if self.small == '':
            return (f'small, lenses none ({self.lines} changed lines, at most small_change.max_lines, no critical rule '
                    f'and no protected path; by path: {text})')
        if self.small:
            text = f'{text}; not small: {self.small}'
        if self.pin_only == '':
            kept = f'; rule {", ".join(self.kept)} keeps its lenses' if self.kept else ''
            gone = f'; rule {", ".join(self.replaced)} gives way (pin_only.replaces)' if self.replaced else ''
            return (f'pin-only, lenses {", ".join(self.lenses)} (every changed line moves the fork CI pin from '
                    f'{self.pin_move}{gone}{kept}; by path: {text})')
        return text if self.pin_only is None else f'{text}; not pin-only: {self.pin_only}'


@dataclass(frozen=True)
class Sides:
    """One changed file as the merge base and the head hold it: its git modes and its exact bytes (pin_only_problem).
    Bytes, never decoded text: a changed line ending must count as a changed line."""
    path: str
    old_mode: str
    new_mode: str
    old: bytes
    new: bytes


def shown(path):
    """A changed path as text that can be written anywhere: a file name that is not UTF-8 reaches the judge with its
    bytes kept as lone surrogates (head_check.changed_paths decodes git with surrogateescape), and those are written as
    \\xNN here. Matching uses the path itself, never this."""
    try:
        return path.encode('utf-8', 'surrogateescape').decode('utf-8', 'backslashreplace')
    except UnicodeEncodeError:
        return path.encode('utf-8', 'backslashreplace').decode('utf-8')


def _some(paths):
    if not paths:
        return 'no changed path'
    shown_ = ', '.join(shown(p) for p in paths[:SHOW_PATHS])
    return shown_ + (f' and {len(paths) - SHOW_PATHS} more' if len(paths) > SHOW_PATHS else '')


def parse_name_status(text):
    """[(status letter, (path, ...))] from `git diff --name-status -z` output (NUL-separated: no quoting, any path).
    JudgeError for anything else: a status this module does not know, a missing path, an empty path."""
    if text == '':
        return []
    if not text.endswith('\0'):
        raise JudgeError('git diff --name-status -z output does not end with NUL: cut short')
    fields, out, i = text[:-1].split('\0'), [], 0
    while i < len(fields):
        status = fields[i]
        letter = status[:1]
        if letter in TWO_PATHS and status[1:].isdigit() and len(status) <= 4:
            n = 2
        elif letter in ONE_PATH and len(status) == 1:
            n = 1
        else:
            raise JudgeError(f'git diff printed the status {status[:20]!r}, which the judge does not know')
        paths = tuple(fields[i + 1:i + 1 + n])
        if len(paths) != n or any(p == '' for p in paths):
            raise JudgeError(f'git diff printed the status {status!r} without its path{"s" if n > 1 else ""}')
        out.append((letter, paths))
        i += 1 + n
    return out


def numstat_lines(text):
    """Added plus deleted lines of `git diff --numstat -z --no-renames` output, or None when a file has no count
    (binary: `-`), the output is cut short (no closing NUL) or an entry cannot be read. A rename entry (its path is
    empty) is one of those: git counts a moved file as 0 lines, whatever it holds."""
    if text == '':
        return 0
    if not text.endswith('\0'):
        return None
    total = 0
    for entry in text[:-1].split('\0'):
        added, deleted, path = (entry.split('\t', 2) + ['', ''])[:3]
        if not path or not all(n.isascii() and n.isdigit() for n in (added, deleted)):
            return None
        total += int(added) + int(deleted)
    return total


def unread_lenses(required, read_keys):
    """The required lens names (as written, in order, each lens once) that no read names: the gate's lens count
    (head_check.verdict), which the gardener's review-tiers check imports, never copies. read_keys are lens keys
    (lens.Review.lens_reads). Each required lens needs a read of its own name: two reads of one lens, by two
    reviewers or in two rounds, are one lens, never a second one the rules name (issue #1287)."""
    have, out = set(read_keys), {}
    for name in required:
        out.setdefault(lens.lens_key(name), name)
    return [name for key, name in out.items() if key not in have]


def protected_paths(review, config_path):
    """The exact paths that always count as critical: the config file and every lens prompt file. The config path is
    written as git names a changed file (one leading ./ aside): git also reads `././x` or `a//b`, but no changed path is
    ever spelled so, and the config would not be protected: JudgeError. Glob characters are part of the name
    (`queue[main].json`): the set is compared exactly, never matched."""
    rel = config_path[2:] if config_path.startswith('./') else config_path
    why = review_config.exact_path_problem(rel)
    if why:
        raise JudgeError(f'the config path {config_path!r} {why}: write it as git names the file (such as '
                         '.github/pr-queue.json), or a change to it would not count as protected')
    return {rel, *(x.prompt for x in review.lenses)}


def is_protected(path, exact):
    return path in exact or review_glob.matches(WORKFLOWS, path)


def first_rule(rules, path, skip=()):
    """The first rule (not named in `skip`) a glob of which matches `path` and no glob of any rule its except_rules
    names does, or None. Each rule's globs are matched against the path once."""
    by_name, hit = {r.name: r for r in rules}, {}

    def matches(r):
        if r.name not in hit:
            hit[r.name] = review_glob.matches_any(r.paths, path)
        return hit[r.name]
    return next((r for r in rules if r.name not in skip and matches(r)
                 and not any(matches(by_name[n]) for n in r.except_rules)), None)


def catch_all(review):
    return next((r for r in review.rules if any(review_config.matches_every_path(g) for g in r.paths)), None)


# --- the pin-only class (issue #1714) -----------------------------------------------------------------------------
# Where a consumer holds the fork CI pin, as fork-kit's `project pin --open-pr` moves it (fork-kit/adopt/project.py,
# upgrade_files): `uses:` lines of its workflows, the scheduled pin workflow's runtime checkout (`repository:` then
# `ref: '<sha>' # ci/vN`), the pin file (`.github/fork-ci.json`: sha, tag and the blob ids of `files`) and the project
# index (`.t3code/project.json`: forkCi.sha and forkCi.tag). Only these lines may change, each in its sha and tag only,
# each where GitHub reads it as a pin (workflow_keys), and all of them naming the fork CI repository the base names.
# Also the checkout-state lint's config (`.github/checkout-state.json`, issue #1719): the `uses` value of a reviewed
# `reusable` or `actions` entry, `<owner>/<repo>/(fork-ci|.github/workflows)/<path>@<40-hex>` (no tag in that file),
# its sha moved to the new sha of the pin file in the same change (state_pins).
# And the consumer's review-kit links (`pin_only.links`: its lens prompts, its review skill, a comment naming the tag),
# which its pin PR moves with the pin because its own tests hold them to the pin: in such a file each changed line only
# swaps the pin's old tag and sha (or a prefix of it) for the new ones (link_line), and the pin itself moves in the same
# change. The pin files are judged as pin files even when a links glob matches them, and no file CI runs (any file
# under .github/workflows/, any action manifest: review_config.runs_in_ci) is ever a link file.
PIN_WORKFLOW_RE = re.compile(r'\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml')
PIN_FILE, PIN_INDEX = '.github/fork-ci.json', '.t3code/project.json'
CHECKOUT_STATE = '.github/checkout-state.json'
PIN_FILES = (PIN_FILE, PIN_INDEX, CHECKOUT_STATE)
PIN_MODES = ('100644', '100755')
# head_check.pin_sides reads no side larger than this, nor more than the second in all (the sides and the base's pin
# file and index): a pin file is a few KiB.
MAX_PIN_FILE_BYTES, MAX_PIN_READ_BYTES = 256 * 1024, 1024 * 1024
_SHA, _TAG = rb'(?P<sha>[0-9a-f]{40})', rb'(?P<tag>ci/v[1-9][0-9]{0,8})'
_REPO = rb'(?P<repo>[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100})'
USES_RE = re.compile(rb'[ \t]*(?:-[ \t]+)?uses:[ \t]*(?P<q>["\']?)' + _REPO
                     + rb'/(?:fork-ci|\.github/workflows)/[A-Za-z0-9._/-]+@' + _SHA + rb'(?P=q)[ \t]+#[ \t]*' + _TAG
                     + rb'[ \t]*')
# Quoted only: a bare 40-hex sha of digits (or `1e…`) is a YAML number, which the runner formats into another ref than
# the line names. fork-kit writes it quoted.
REF_RE = re.compile(rb'[ \t]*ref:[ \t]*(?P<q>["\'])' + _SHA + rb'(?P=q)[ \t]+#[ \t]*' + _TAG + rb'[ \t]*')
REPOSITORY_RE = re.compile(rb'[ \t]*repository:[ \t]*(?P<q>["\']?)' + _REPO + rb'(?P=q)[ \t]*')
CHECKOUT_RE = re.compile(rb'[ \t]*(?:-[ \t]+)?uses:[ \t]*(?P<q>["\']?)actions/checkout@[A-Za-z0-9._-]+(?P=q)'
                         rb'(?:[ \t]+#.*)?')
JSON_PIN_RE = re.compile(rb'[ \t]*"[A-Za-z0-9_./-]+":[ \t]*"(?P<value>[0-9a-f]{40}|ci/v[1-9][0-9]{0,8})",?[ \t]*')
_STATE_USES = _REPO + rb'/(?:fork-ci|\.github/workflows)/[A-Za-z0-9._/-]+@' + _SHA
STATE_LINE_RE = re.compile(rb'[ \t]*"uses":[ \t]*"' + _STATE_USES + rb'",?[ \t]*')
STATE_USES_RE = re.compile(_STATE_USES.decode())
SHA_RE, TAG_RE, REPO_RE = re.compile(_SHA.decode()), re.compile(_TAG.decode()), re.compile(_REPO.decode())


@dataclass(frozen=True)
class PinSides:
    """What the pin-only class reads beyond the names (head_check.pin_sides): the Sides of every changed file, and the
    base tip's pin file and index as bytes, those it holds ((path, bytes) pairs: they name the fork CI repository).
    why: when not '', why the gate read nothing it may judge (the base changed a changed file since the merge base, a
    file over the size caps): not pin-only."""
    files: tuple = ()
    base_pins: tuple = ()
    why: str = ''


def is_pin_path(path):
    return bool(PIN_WORKFLOW_RE.fullmatch(path)) or path in PIN_FILES


def is_link_path(path, links):
    """A review-kit link file (pin_only.links): matched by a links glob, no pin file (those keep their own rules) and
    no file CI runs (review_config.runs_in_ci: any file under .github/workflows/, any action manifest), where a moved
    `ci/vN` may be another repository's tag. The queue config is never freed either (judge keeps it in `exact`)."""
    return (bool(links) and not is_pin_path(path) and not review_config.runs_in_ci(path)
            and review_glob.matches_any(links, path))


def pin_files(changes, links=()):
    """The changed paths, each once, when the names alone allow a pin-only change: at least one, every one an edit
    ('M') of a file that can hold the pin or of a review-kit link file (`links`: the pin_only.links globs). None for
    anything else (an add, delete, rename, copy or type change, another file, an empty diff): then no side is read."""
    if not changes or any(s != 'M' or not (is_pin_path(ps[0]) or is_link_path(ps[0], links)) for s, ps in changes):
        return None
    return list(dict.fromkeys(ps[0] for _, ps in changes))


# A tag and a sha (or a prefix of one, at least 7 hex digits) where a link line may name them: a whole token each.
LINK_TAG_RE = re.compile(rb'(?<![A-Za-z0-9])ci/v[1-9][0-9]{0,8}(?![0-9A-Za-z])')
LINK_SHA_RE = re.compile(rb'(?<![A-Za-z0-9])[0-9a-f]{7,40}(?![A-Za-z0-9])')


def link_line(old, new, move):
    """True when line `new` is line `old` (bytes) with every token of the pin's old tag moved to the new tag and every
    token of the old sha, or of a prefix of it, moved to the new sha cut to the same length, and nothing else changed.
    A token that is another tag, a sha of another length or any other word change makes it False. move: (old sha, new
    sha, old tag, new tag)."""
    old_sha, new_sha, old_tag, new_tag = (x.encode() for x in move)
    moved = LINK_TAG_RE.sub(lambda m: new_tag if m[0] == old_tag else m[0], old)
    moved = LINK_SHA_RE.sub(lambda m: new_sha[:len(m[0])] if old_sha.startswith(m[0]) else m[0], moved)
    return moved == new


def _swap(rx, old, new):
    """{group: (old, new)} of the sha, tag or value groups of `rx` when both lines match it and `new` is `old` with only
    those groups' text changed, else None."""
    a, b = rx.fullmatch(old), rx.fullmatch(new)
    if not (a and b):
        return None
    groups = sorted((g for g in ('sha', 'tag', 'value') if g in rx.groupindex), key=a.start)
    rebuilt, at = [], 0
    for g in groups:
        rebuilt += [old[at:a.start(g)], b[g]]
        at = a.end(g)
    if b''.join(rebuilt) + old[at:] != new:
        return None
    out = {g: (a[g].decode(), b[g].decode()) for g in groups}
    if 'repo' in rx.groupindex:
        out['repo'] = a['repo'].decode()
    return out


def _no_twice(pairs):
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError('a key written twice')
    return dict(pairs)


def _json_pin(path, old, new):
    """((repo, (old sha, new sha, old tag, new tag)), None) when the two JSON sides differ only in the pin's sha and
    tag (and, in the pin file, the blob ids of `files`), else (None, why)."""
    try:
        a, b = (json.loads(x.decode('utf-8'), object_pairs_hook=_no_twice) for x in (old, new))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        return None, f'{path} is not one JSON object with each key once ({str(e)[:80]})'
    if path == PIN_INDEX:
        if not (isinstance(a, dict) and isinstance(b, dict)) or {**a, 'forkCi': 0} != {**b, 'forkCi': 0}:
            return None, f'{path} changes more than forkCi'
        a, b = a.get('forkCi'), b.get('forkCi')
    if not (isinstance(a, dict) and isinstance(b, dict)) or a.keys() != b.keys():
        return None, f'{path} changes more than the pin\'s sha and tag'
    for k in a:
        if k in ('sha', 'tag'):
            rx = SHA_RE if k == 'sha' else TAG_RE
            if not all(isinstance(x, str) and rx.fullmatch(x) for x in (a[k], b[k])):
                return None, f'{path} holds a {k} that is not one'
        elif k == 'files' and path == PIN_FILE:
            if not (isinstance(a[k], dict) and isinstance(b[k], dict) and a[k].keys() == b[k].keys()
                    and all(isinstance(x, str) and SHA_RE.fullmatch(x) for x in (*a[k].values(), *b[k].values()))):
                return None, f'{path} changes files in more than their blob ids'
        elif a[k] != b[k]:
            return None, f'{path} changes {k}'
    if 'sha' not in a or 'tag' not in a or not isinstance(a.get('repo'), str):
        return None, f'{path} has no repo, sha and tag'
    return (a['repo'], (a['sha'], b['sha'], a['tag'], b['tag'])), None


def state_pins(path, old, new):
    """([(repo, new sha)], None) when the two sides of the checkout-state config differ only in the sha of `uses`
    values of its `reusable` and `actions` entries (each `<owner>/<repo>/(fork-ci|.github/workflows)/<path>@<40-hex>`
    on both sides), one pair per changed value; else (None, why): a changed `why` or other value, an entry added or
    removed, a key added, removed or renamed."""
    try:
        a, b = (json.loads(x.decode('utf-8'), object_pairs_hook=_no_twice) for x in (old, new))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        return None, f'{path} is not one JSON object with each key once ({str(e)[:80]})'
    out = []

    def walk(x, y, at):
        if type(x) is not type(y):
            return f'{path} changes the type of a value'
        if isinstance(x, dict):
            if list(x) != list(y):
                return f'{path} adds, removes or renames a key'
            return next((w for k in x if (w := walk(x[k], y[k], (*at, k)))), None)
        if isinstance(x, list):
            if len(x) != len(y):
                return f'{path} adds or removes an entry'
            return next((w for i, (u, v) in enumerate(zip(x, y)) if (w := walk(u, v, (*at, i)))), None)
        if x == y:
            return None
        if not (len(at) == 3 and at[0] in ('reusable', 'actions') and isinstance(at[1], int) and at[2] == 'uses'):
            return f'{path} changes {".".join(map(str, at)) or "its value"}, not the uses of an entry'
        m, n = STATE_USES_RE.fullmatch(x), STATE_USES_RE.fullmatch(y)
        if not (m and n and x[:m.start('sha')] == y[:n.start('sha')]):
            return f'{path} changes {".".join(map(str, at))} in more than its sha'
        out.append((m['repo'], n['sha']))
        return None

    try:
        why = walk(a, b, ())
    except RecursionError:   # walk nests deeper than json.loads: judge by path, never crash the gate
        return None, f'{path} is nested too deeply to compare'
    return (None, why) if why else (out, None)


def base_fork_repo(base_pins):
    """(repo, None): the fork CI repository the base names, in its pin file (`repo`) and its index (`forkCi.repo`),
    those it holds, the same in both (fork-kit counts a workflow line as a pin only when it names that repository).
    Else (None, why): a pin of any other repository is no fork CI pin."""
    named = {}
    for path, raw in base_pins:
        try:
            obj = json.loads(raw.decode('utf-8'), object_pairs_hook=_no_twice)
        except (UnicodeDecodeError, ValueError, RecursionError):
            return None, f'the base\'s {path} is not one JSON object with each key once'
        if path == PIN_INDEX:
            obj = obj.get('forkCi') if isinstance(obj, dict) else None
        repo = obj.get('repo') if isinstance(obj, dict) else None
        if not (isinstance(repo, str) and REPO_RE.fullmatch(repo)):
            return None, f'the base\'s {path} names no fork CI repository'
        named[path] = repo
    if not named:
        return None, f'the base holds neither {PIN_FILE} nor {PIN_INDEX}, so it names no fork CI repository'
    if len(set(named.values())) != 1:
        return None, f'the base\'s {PIN_FILE} and {PIN_INDEX} name different fork CI repositories'
    return next(iter(named.values())), None


# --- where a workflow line sits (pin-only) --------------------------------------------------------------------------
# A line counts as a pin only where GitHub reads it as one: the value of a job's or a step's `uses:` key, or the `ref:`
# input of an actions/checkout step whose own `repository:` input names the repository. workflow_keys reads a workflow's
# YAML structure far enough for that and refuses (None) whatever it does not read exactly: a tab or an anchor, alias,
# tag, complex key, directive or document marker; quoted or flow text over more than one line (a flow collection on
# one line may hold quoted scalars: `env: { X: "${{ a }}" }`); a plain scalar that runs on to the next line; a
# duplicate key; a YAML line break other than \n (\r, U+0085, U+2028, U+2029). The text of a block scalar (`run: |`,
# `X: >-`) is text, never a key, whatever it looks like.
_YKEY = re.compile(r'(?P<k>[A-Za-z0-9_][A-Za-z0-9_.-]*|"[A-Za-z0-9_.-]+"|\'[A-Za-z0-9_.-]+\'):(?= |$)')
_YBLOCK = re.compile(r'[|>](?:[1-9][+-]?|[+-][1-9]?)?(?: +#.*)?')
_YQUOTED = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\']|\'\')*\'')
_YTAIL = re.compile(r'(?: +#.*)?')
_YBREAKS = ('\r', '\x85', ' ', ' ')


class _Unread(Exception):
    pass


def _value(value):
    """'none' (nothing on the line: a child node, or null), 'block' (a block scalar header) or 'one' (a scalar or a flow
    collection that ends on this line). _Unread for anything else."""
    if not value or value.startswith('#'):
        return 'none'
    if _YBLOCK.fullmatch(value):
        return 'block'
    if value[0] in '"\'':
        m = _YQUOTED.match(value)
        if not m or not _YTAIL.fullmatch(value, m.end()):
            raise _Unread
        return 'one'
    if value[0] in '[{':
        # A flow collection on this one line; a quoted scalar in it is skipped whole (`{ X: "${{ a }}" }`), so a
        # bracket, comma or # inside the quotes is text. A quote opens a quoted scalar only right after `[`, `{` or
        # `,` (blanks between allowed) or after a `:` and a blank: YAML reads `a:"x` as plain text, and a quote further
        # on would then open a scalar that runs over the next lines. After the closing quote only blanks, then `,`,
        # `]`, `}` or a key's `:`. Anything else, or a quote that does not close on the line, is refused.
        depth, at = 0, 0
        while at < len(value):
            c = value[at]
            if c in '"\'':
                m, before = _YQUOTED.match(value, at), value[:at]
                last = before.rstrip(' ')[-1:]
                opens = last in ('[', '{', ',') or last == ':' and before.endswith(' ')
                if not m or not opens or value[m.end():].lstrip(' ')[:1] not in (',', ']', '}', ':'):
                    raise _Unread
                at = m.end()
                continue
            if c in '#&*!|>':
                raise _Unread
            depth += (c in '[{') - (c in ']}')
            at += 1
            if depth == 0:
                break
        if depth or not _YTAIL.fullmatch(value, at):
            raise _Unread
        return 'one'
    if value[0] in '&*!%@`|>,]}?:' or value == '-' or value.startswith('- '):
        raise _Unread
    text = value.split(' #', 1)[0].rstrip(' ')
    if ': ' in text or text.endswith(':'):
        raise _Unread
    return 'one'


def workflow_keys(text):
    """{line index: key path} of every key of a workflow's text, a path being its keys and sequence indices from the
    top (`('jobs', 'a', 'steps', 0, 'uses')`); None when the text holds YAML this does not read (above)."""
    if any(c in text for c in _YBREAKS):
        return None
    out, stack = {}, []   # stack: [column, path, 'map' or 'seq', the keys seen or the next index]
    pending = ((), -1)    # (path, column) of a node whose child may follow: the document first
    block = after = None  # the column of an open block scalar's key; of the last one-line value

    def container(col, dash):
        nonlocal pending
        kind = 'seq' if dash else 'map'
        while stack and (stack[-1][0] > col or (stack[-1][0] == col and stack[-1][2] == 'seq' and not dash
                                                and len(stack) > 1 and stack[-2][0] == col)):
            stack.pop()
        if pending is not None:
            path, at = pending
            pending = None
            if col > at or (dash and col == at):   # `key:` then `- item` at the key's own column is YAML too
                stack.append([col, path, kind, 0 if dash else set()])
                return stack[-1]
        if not stack or stack[-1][0] != col or stack[-1][2] != kind:
            raise _Unread
        return stack[-1]

    try:
        for i, line in enumerate(text.split('\n')):
            body = line.lstrip(' ')
            col = len(line) - len(body)
            if block is not None:
                if not body or col > block:
                    continue
                block = None
            if not body or body.startswith('#'):
                continue
            if after is not None and col > after:   # a plain scalar's next line, or worse
                raise _Unread
            after = None
            while body == '-' or body.startswith('- '):
                seq = container(col, True)
                path = (*seq[1], seq[3])
                seq[3] += 1
                rest = body[1:].lstrip(' ')
                pending = (path, col)
                if not rest or rest.startswith('#'):
                    break
                if not (rest == '-' or rest.startswith('- ') or _YKEY.match(rest)):   # a scalar item
                    pending = None
                    kind = _value(rest)
                    block, after = (col, None) if kind == 'block' else (None, col)
                    break
                col, body = col + len(body) - len(rest), rest
            else:
                m = _YKEY.match(body)
                if not m:
                    raise _Unread
                mapping = container(col, False)
                key = m['k'].strip('"\'')
                if key in mapping[3]:
                    raise _Unread
                mapping[3].add(key)
                out[i] = (*mapping[1], key)
                kind = _value(body[m.end():].lstrip(' '))
                if kind == 'none':
                    pending = (out[i], col)
                elif kind == 'block':
                    block = col
                else:
                    after = col
    except _Unread:
        return None
    return out


def _pin_line(p, i, old, new, keys, at):
    """(swap, None) when line i of workflow `p` moves a pin where GitHub reads one (workflow_keys), else (None, why)."""
    path = keys.get(i)
    swap = _swap(USES_RE, old[i], new[i])
    if swap:
        if path and path[0] == 'jobs' and isinstance(path[1], str) and (
                path[2:] == ('uses',) or (len(path) == 5 and path[2] == 'steps' and isinstance(path[3], int)
                                          and path[4] == 'uses')):
            return swap, None
        return None, f'line {i + 1} of {shown(p)} is a uses: line that is no job\'s or step\'s uses key'
    swap = _swap(REF_RE, old[i], new[i])
    if not swap:
        return None, f'line {i + 1} of {shown(p)} is no fork CI pin swap'
    if not (path and len(path) == 6 and path[0] == 'jobs' and path[2] == 'steps' and isinstance(path[3], int)
            and path[4:] == ('with', 'ref')):
        return None, f'line {i + 1} of {shown(p)} is a ref: line that is no step\'s with.ref input'
    step = path[:4]
    uses, repository = at.get((*step, 'uses')), at.get((*step, 'with', 'repository'))
    if uses is None or not CHECKOUT_RE.fullmatch(old[uses]):
        return None, f'line {i + 1} of {shown(p)} is the ref of a step that is no actions/checkout'
    m = repository is not None and old[repository] == new[repository] and REPOSITORY_RE.fullmatch(old[repository])
    if not m:
        return None, f'line {i + 1} of {shown(p)} is the ref of a checkout with no plain repository input of its own'
    return {**swap, 'repo': m['repo'].decode()}, None


def pin_only_problem(changes, sides, exact=frozenset(), links=()):
    """(None, 'ci/vA to ci/vB') when every changed line of `changes` moves the fork CI pin, else (why not, '').

    sides: the PinSides head_check.pin_sides read (None: unread, so not pin-only). Every changed path is an edit of a
    file that holds the pin or of a review-kit link file (pin_files, `links`), none of them a file that must not change
    (`exact`: the queue config, and each lens prompt that is no link file), with its mode unchanged (100644 or
    100755). Both sides have the same number of lines (a pin swap adds and removes none), and each
    line that differs is, on both sides:
      - in a workflow (UTF-8 text with no NUL, whose YAML workflow_keys reads), a
        `uses: <owner>/<repo>/(fork-ci|.github/workflows)/<path>@<40-hex> # ci/vN` line that is a job's or a step's
        `uses` key (quotes allowed), or a `ref: '<40-hex>' # ci/vN` line that is the `with.ref` input of an
        actions/checkout step whose own `with.repository` line, unchanged, names `<owner>/<repo>`;
      - in the pin file or the index, a `"<key>": "<40-hex or ci/vN>"` line, and the two parsed JSON sides differ in
        nothing but the pin's sha and tag (and the pin file's blob ids under `files`);
      - in the checkout-state config, a `"uses": "<owner>/<repo>/(fork-ci|.github/workflows)/<path>@<40-hex>"` line,
        and the two parsed JSON sides differ in nothing but the sha of `reusable` and `actions` entries' `uses`
        (state_pins), each moved to the new sha of the pin file, which the change also moves;
      - in a review-kit link file (`links`, never a pin file), a line that only moves the pin's tag and sha
        (link_line), checked once the other files gave the move: a change of link files alone is no pin move;
    the new line being the old one with only the sha and the tag changed. All of them name the fork CI repository the
    base names (base_fork_repo) and make one move: one old sha and tag to one new sha and a higher tag. Bytes are
    compared as they are: a changed line ending is a changed line, and no shape above allows one. Not checked here
    (no network): that the new sha is the tag's commit on the fork's release branch, nor the pin file's blob ids; the
    pin_only lens checks those (README.md, "How the gate judges")."""
    paths = pin_files(changes, links)
    if paths is None:
        return 'a change other than edits of the files that hold the fork CI pin', ''
    if sides is None:
        return 'the gate could not read both sides of the changed files', ''
    if sides.why:
        return sides.why, ''
    fork, why = base_fork_repo(sides.base_pins)
    if why:
        return why, ''
    by = {s.path: s for s in sides.files}
    if sorted(by) != sorted(paths) or len(sides.files) != len(paths):
        return 'the sides read are not those of the changed files', ''
    repos, moves, state_shas, linked = set(), set(), set(), []
    for p in paths:
        s = by[p]
        if p in exact:
            return f'{p} is the queue config or a lens prompt', ''
        if s.old_mode != s.new_mode or s.old_mode not in PIN_MODES:
            return f'{p} changes its mode or is no regular file', ''
        old, new = s.old.split(b'\n'), s.new.split(b'\n')
        if len(old) != len(new):
            return f'{p} adds or removes lines', ''
        changed = [i for i, (x, y) in enumerate(zip(old, new)) if x != y]
        if not changed:
            return f'{p} changes no line', ''
        if is_link_path(p, links):
            linked.append((p, old, new, changed))
            continue
        if p == CHECKOUT_STATE:
            i = next((i for i in changed if _swap(STATE_LINE_RE, old[i], new[i]) is None), None)
            if i is not None:
                return f'line {i + 1} of {shown(p)} is no fork CI pin swap', ''
            pins, why = state_pins(p, s.old, s.new)
            if why:
                return why, ''
            repos.update(r for r, _ in pins)
            state_shas.update(sha for _, sha in pins)
            continue
        if p in (PIN_FILE, PIN_INDEX):
            if any(_swap(JSON_PIN_RE, old[i], new[i]) is None for i in changed):
                i = next(i for i in changed if _swap(JSON_PIN_RE, old[i], new[i]) is None)
                return f'line {i + 1} of {shown(p)} is no fork CI pin swap', ''
            pin, why = _json_pin(p, s.old, s.new)
            if why:
                return why, ''
            repos.add(pin[0])
            moves.add(pin[1])
            continue
        try:
            texts = [x.decode('utf-8') for x in (s.old, s.new)]
        except UnicodeDecodeError:
            return f'{p} is not UTF-8 text', ''
        if any('\0' in t for t in texts):
            return f'{p} holds a NUL byte: no workflow text', ''
        keys = workflow_keys(texts[0])
        if keys is None or workflow_keys(texts[1]) != keys:
            return f'{p} holds YAML the gate does not read line by line (a tab, an anchor, text over several lines, ' \
                   'a duplicate key, a line break other than \\n...)', ''
        at = {path: i for i, path in keys.items()}
        for i in changed:
            swap, why = _pin_line(p, i, old, new, keys, at)
            if why:
                return why, ''
            repos.add(swap['repo'])
            moves.add((*swap['sha'], *swap['tag']))
    if not repos:
        return 'only review-kit link files change: no pin moves', ''
    if len(repos) != 1:
        return f'the pins name more than one repository ({", ".join(sorted(repos))})', ''
    if repos != {fork}:
        return f'the pins name {next(iter(repos))}, not the fork CI repository the base names ({fork})', ''
    if state_shas and PIN_FILE not in paths:
        return f'{CHECKOUT_STATE} moves a sha but {PIN_FILE} does not change', ''
    if len(moves) != 1:
        return 'the pins do not all make one move from one release to one other', ''
    old_sha, new_sha, old_tag, new_tag = moves.pop()
    if old_sha == new_sha or old_tag == new_tag:
        return 'a pin keeps its sha or its tag', ''
    if int(new_tag[4:]) < int(old_tag[4:]):
        return f'the pins move down, from {old_tag} to {new_tag}: only an upgrade is pin-only', ''
    if state_shas - {new_sha}:
        return f'{CHECKOUT_STATE} moves a uses to a sha other than the new pin sha of {PIN_FILE}', ''
    for p, old, new, changed in linked:
        i = next((i for i in changed if not link_line(old[i], new[i], (old_sha, new_sha, old_tag, new_tag))), None)
        if i is not None:
            return (f'line {i + 1} of {shown(p)} is no review-kit link move (only {old_tag} and the old pin sha may '
                    f'change, to {new_tag} and the new one)'), ''
    also = f' (and the review-kit links in {len(linked)} file{"s" if len(linked) != 1 else ""})' if linked else ''
    return None, f'{old_tag} to {new_tag}{also}'


def own_rules(review, changes, replaces=()):
    """The rules whose lenses a pin-only change keeps: each the first rule whose own globs match a changed path, unless
    it is the catch-all as a whole (every glob of it matches every path). The class replaces only what the catch-all
    and the protected paths would require; a rule the consumer wrote for these files (a deploy workflow's) keeps its
    lenses, also when it lists `**` beside them (`[".github/workflows/deploy.yml", "**"]`).
    replaces: rule names left out of the search (pin_only.replaces). Each path then counts for the next rule that
    matches it, so a rule not named keeps its lenses also where a named rule stands above it."""
    first = {getattr(first_rule(review.rules, p, replaces), 'name', None) for _, ps in changes for p in ps}
    return tuple(r for r in review.rules
                 if r.name in first and not all(review_config.matches_every_path(g) for g in r.paths))


def small_problem(review, j, lines):
    """Why the path Judgement `j` is not a small change (issue #1966, owner decision A), '' when it is: at most
    small_change.max_lines changed lines (`lines`: added plus deleted from the merge base; None when the caller could
    not count them, a binary file among them), no path counted for a critical rule, no built-in protected path and no
    fork CI pin file (PIN_FILES: those are the pin-only class's to judge). Unknown is never small, nor is an empty
    change."""
    if not j.paths:
        return 'it changes no path'
    if lines is None:
        return 'the changed lines could not be counted (a binary file, a submodule, or no line count read)'
    if lines > review.small_lines:
        return f'{lines} changed lines, over small_change.max_lines {review.small_lines}'
    if j.protected:
        return f'it changes a protected path ({_some(j.protected)})'
    pins = [p for h in j.hits for p in h.paths if p in PIN_FILES]
    if pins:
        return f'it changes a fork CI pin file ({_some(pins)})'
    critical = [h.rule for h in j.hits if h.weight == 'critical']
    if critical:
        return f'it changes paths of the critical rule {", ".join(critical)}'
    return ''


def judge(review, changes, config_path, sides=None, lines=None):
    """The Judgement of `changes` ([(status, paths)], parse_name_status) under the parsed `review` rules; the config
    file is `config_path` (repo-relative). sides: the PinSides head_check.pin_sides read, for the pin-only class;
    None: not read, so not pin-only. lines: the change's added plus deleted lines (numstat_lines), for the small class;
    None: unknown, so not small. JudgeError when it cannot say."""
    j = _by_path(review, changes, config_path)
    if review.small_lines is not None:
        why = small_problem(review, j, lines)
        if why == '':   # a small change touches no workflow and no pin file, so the pin-only class cannot apply
            return dataclasses.replace(j, lenses=(), small='', lines=lines, by_path=j.lenses)
        j = dataclasses.replace(j, small=why, lines=lines)
    links = review.pin_links
    if review.pin_only is None or pin_files(changes, links) is None:   # no class, or the names already rule it out
        return j
    # A lens prompt may change in a pin-only change only as a link file; the queue config never.
    config = protected_paths(dataclasses.replace(review, lenses=()), config_path)
    fixed = {p for p in protected_paths(review, config_path) if p in config or not is_link_path(p, links)}
    why, move = pin_only_problem(changes, sides, fixed, links)
    if why:
        return dataclasses.replace(j, pin_only=why)
    # Only here, where the change is proven pin-only, does pin_only.replaces count.
    kept = own_rules(review, changes, review.pin_replaces)
    replaced = tuple(r.name for r in own_rules(review, changes) if r.name in review.pin_replaces)
    lenses = tuple(dict.fromkeys((*review.pin_only, *(n for r in kept for n in r.lenses))))
    return dataclasses.replace(j, lenses=lenses, pin_only='', by_path=j.lenses, pin_move=move,
                               kept=tuple(r.name for r in kept), replaced=replaced)


def _by_path(review, changes, config_path):
    paths = list(dict.fromkeys(p for _, ps in changes for p in ps))   # each once, in diff order
    exact = protected_paths(review, config_path)
    first_critical = next((r for r in review.rules if r.weight == 'critical'), None)
    counted = {r.name: [] for r in review.rules}
    protected = []
    if not paths:
        rule = catch_all(review)
        if rule is None:
            raise JudgeError('no changed path, and no catch-all rule to judge an empty change by')
        counted[rule.name] = None   # hit, with no path
    for p in paths:
        rule = first_rule(review.rules, p)
        if rule is None:
            raise JudgeError(f'no rule matches the changed path {p!r} (a rule set without a catch-all rule)')
        counted[rule.name].append(p)
        if is_protected(p, exact):
            if first_critical is None:
                raise JudgeError(f'{p!r} is a protected path, but the rules have no critical rule to take its lenses '
                                 'from')
            protected.append(p)
            if first_critical is not rule:
                counted[first_critical.name].append(p)
    hits = tuple(Hit(r.name, r.weight, tuple(counted[r.name] or ())) for r in review.rules
                 if counted[r.name] is None or counted[r.name])
    weight = next(w for w in review_config.WEIGHTS if any(h.weight == w for h in hits))
    lenses = tuple(dict.fromkeys(n for r in review.rules if any(h.rule == r.name for h in hits) for n in r.lenses))
    return Judgement(weight, lenses, hits, tuple(protected), len(paths))


# --- findings (issue #99) -----------------------------------------------------------------------------------------
# What a lens report writes, as the fork's reports are written (README.md, "Findings and rounds"; the table in
# review_judge.test.py, Findings): a label `blocker`, `blocking`, `major` (also plural, `Major findings`, `major 2`,
# `major (state)`), then
#   - a separator and the finding on the same line: `major: x`, `**Blocking:** x`, `major — x`, `major - x`, `[major] x`,
#     `🔴 Major: x`; or a table row `| major | x |` (or a table whose header row names the label: its column);
#   - nothing on the line (`### Major`, `**Blocking**`, `Major:`): the first line under it is the finding.
# Text that says nothing (NONE_RE: `none`, `None found.`, `none (only minors)`, `n/a`, `-` ...) is no finding, and every
# label of a line is judged (`Blocker: none, major: none`). `minor` and `nit` labels never block; they only end the
# text of the label before them. Lines inside a fenced code block hold no label (a report quotes code and test vectors
# there); the line under a bare label is its content even when it opens a fence. A report has a findings section only
# when it has a blocker label AND a major label (`blocker: none` and `major: none` too), or `findings: none`, or
# `finding: <kind> ...` lines: with one of the two labels only, a major written in a form not read here
# (`F1 (major): x`) would pass as clean, so such a report cannot be judged (judge_rounds fails it). Each finding is one
# line `finding: <blocker|major|minor> ...` in that format (FINDING_LINE_RE). A recap of an earlier round with a label
# (`Major 1: fixed`) is read as a finding like any other; write it without one (`round 1, fixed: x`).
# Before any of this the text is folded (fold): NFKC (`Ｍajor` -> Major), format characters removed (zero-width space and
# joiner, soft hyphen, bidi marks: category Cf), and Cyrillic and Greek letters that look like Latin ones read as Latin
# (`majоr` with a Cyrillic о); a 0 for an o in a label is read too (`maj0r`); HTML entities decoded (`ma&#106;or`) and
# Markdown backslash escapes dropped (`major\: x`), as GitHub renders them. Each line is then read in NFKC again
# (lens.norm_line), after the entities are decoded, so what an entity writes reads as GitHub shows it (issue #1005, the
# shared vectors marked #1005): `blocker&#65306; x` (a full-width colon) blocks, `&#65358;&#65359;&#65358;&#65349;` (a
# full-width none) reads as none, and `none` with a zero-width space and then an accent is `noné`, no none, so it blocks.
CONFUSABLES = str.maketrans({
    'А': 'A', 'В': 'B', 'Е': 'E', 'К': 'K', 'М': 'M', 'Н': 'H', 'О': 'O', 'Р': 'P', 'С': 'C', 'Т': 'T', 'Х': 'X',
    'І': 'I', 'Ј': 'J', 'Ѕ': 'S', 'а': 'a', 'е': 'e', 'о': 'o', 'р': 'p', 'с': 'c', 'х': 'x', 'у': 'y', 'і': 'i',
    'ј': 'j', 'ѕ': 's', 'к': 'k', 'ԁ': 'd', 'ӏ': 'l', 'һ': 'h', 'ԛ': 'q', 'ԝ': 'w',
    'Α': 'A', 'Β': 'B', 'Ε': 'E', 'Ζ': 'Z', 'Η': 'H', 'Ι': 'I', 'Κ': 'K', 'Μ': 'M', 'Ν': 'N', 'Ο': 'O', 'Ρ': 'P',
    'Τ': 'T', 'Υ': 'Y', 'Χ': 'X', 'ο': 'o', 'ι': 'i', 'κ': 'k', 'ν': 'v', 'α': 'a', 'ρ': 'p',
    'ı': 'i', 'ℓ': 'l', 'ǀ': 'l', '∶': ':',
})
_KW = r'(?P<kw>bl[o0]ck(?:ers?|ing)|ma[j][o0]rs?|m[i1]n[o0]rs?|nits?)'
_LABEL = (_KW + r'(?![^\W_])(?:\s+(?:findings?|issues?|problems?|items?|points?|bugs?|ones?)(?![^\W_]))?'
          r'(?:\s*#?\d{1,4}(?![^\W_]))?(?:\s*\([^()\n]{0,80}\))?')
_SEP = r'\s*(?::|[—–=]|-(?=\s|$))'
# A label that starts a part of a line, with a separator after it (`Major version: 2` is no label) or in brackets
# (`[major] x`): at the line start, or after punctuation, `and` or `but` (`blocker: none, major: x`).
LABEL_RE = re.compile(r'(?:^|(?<=[,;.!?|/])\s*|\s+(?:and|but)\s+)(?:\[' + _LABEL + r'\]|\(' + _LABEL.replace('kw', 'kw2')
                      + r'\)|' + _LABEL.replace('kw', 'kw3') + _SEP + ')', re.I)
BARE_RE = re.compile(r'[\[(]?' + _LABEL + r'[\])]?' + _SEP + r'?\s*', re.I)
CELL_RE = re.compile(_LABEL + r'\s*:?\s*', re.I)
NONE_RE = re.compile(
    r'[(\[]?\s*(?:none|nothing|nil|no|zero|0|n/?a|-+|—|–)'
    r'(?:\s+(?:found|open|left|remaining|seen|here|known|so\s+far|at\s+all|this\s+round|blocking|blockers?|majors?|'
    r'findings?|issues?|problems?))*\s*(?:$|[.,;:!?)(\[]|[^\w\s\x00-\x7f]|-(?=\s|$))', re.I)
FINDING_LINE_RE = re.compile(r'findings?\s*:\s*[\[(]?' + _KW + r'(?![^\W_])', re.I)   # `finding: major x`
FINDINGS_NONE_RE = re.compile(r'(?:findings|issues|problems)\s*:\s*(?:none|nothing|no|0|n/?a)\s*\.?\s*$', re.I)
NOT_SAFE_RE = re.compile(r'\bnot\s+safe\b', re.I)
NOT_SAFE_TO_MERGE_RE = re.compile(r'\bnot\s+safe\s+to\s+merge\b', re.I)   # read_findings(unmarked=True), any line
VERDICT_NOT_SAFE_RE = re.compile(r'verdict\s*[:—–-]?\s*not\s+safe\b', re.I)
RULE_LINE_RE = re.compile(r'\s*(?:[-*_]\s*){3,}')   # a thematic break: no content
HEADING_RE = re.compile(r' {0,3}#{1,6}(?:\s|$)')
TABLE_RE = re.compile(r'\s*\|')
TABLE_RULE_RE = re.compile(r'\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?')   # on a stripped line: linear time
LIST_ITEM_RE = re.compile(r'\s*(?:[-*+]|\d{1,9}[.)])(?:\s|$)')   # a list item starts a paragraph (_wrapped_not_safe)
SAFE_TO_MERGE_RE = re.compile(r'\bsafe\s+to\s+merge\b', re.I)   # lens.Review.read_problem, over a paragraph
# A `<br>` line break (`<br/>`, `<br class="x">`): a space, as it renders, where any other tag is nothing. Each try runs to
# the next `<` or `>`, so the scan takes linear time.
BR_RE = re.compile(r'<br(?=[\s/>])[^<>]*>', re.I)
ROUND_RE = re.compile(r'r(\d{1,9})')
SHOW_FINDING = 120   # characters of a finding line named in the reason
NOT_SAFE_FINDING = 'the report says NOT SAFE'   # the start of a NOT SAFE title or verdict line's finding text
BLOCKING = ('blocker', 'major')


@lens.memo
def _fold(text, _=False):
    """fold, remembered (lens.memo)."""
    text = lens.nfkc(text)
    # html.unescape raises on a number reference past int's 4,300-digit limit: its value, or one past Unicode (U+FFFD)
    text = re.sub(r'&#0*([0-9]+)', lambda m: '&#' + (m[1] if len(m[1]) <= 7 else '1114112'), text)
    text = html.unescape(text)
    lens.unicode_check(text)   # `&#x1C89;` is read as U+1C89, so it drifts as the letter itself does
    text = re.sub(r'\\([!-/:-@\[-`{-~])', r'\1', text)
    cf = ''.join(re.escape(ch) for ch in set(text) if unicodedata.category(ch) == 'Cf')
    return (re.sub(f'[{cf}]', '', text) if cf else text).translate(CONFUSABLES)


def fold(text):
    """The text as the findings rules read it: NFKC, format characters (category Cf) gone, look-alike letters Latin.
    Refused on a Python whose Unicode is not the rules' (lens.unicode_check)."""
    lens.unicode_check(text or '')
    return _fold(text or '')


def _kind(kw):
    kw = kw.lower().replace('0', 'o').replace('1', 'i')
    return 'blocker' if kw.startswith('block') else 'major' if kw.startswith('major') else 'minor'


def _plain(line, narrow):
    """One line normalised (lens.norm_line), folded, with leading symbols (emoji, arrows, bullets) gone and each run of
    whitespace one space (the label patterns then take linear time on a long run of spaces)."""
    return _tidy(lens.norm_line(fold(line), narrow))


def _tidy(text):
    """_plain's last step: leading symbols gone, each run of whitespace one space."""
    return re.sub(r'\s+', ' ', re.sub(r'^[^\w\[(]+', '', text)).strip()


def _says_nothing(text):
    return bool(NONE_RE.match(re.sub(r'^[^\w\-—–(\[]+', '', text.strip())))


def _cells(raw):
    return [c.strip() for c in fold(raw).strip().strip('|').split('|')]


def _read(body, narrow):
    """(findings [(line index, kind, text)], the set of label kinds seen), one way of reading."""
    lines = (body or '').splitlines()
    out, seen, fence, columns = [], set(), None, None
    for i, raw in enumerate(lines):
        fence, fenced = lens.fence_step(fence, raw)
        if fenced:
            columns = None
            continue
        if TABLE_RE.match(raw):
            cells = [_plain(c, narrow) for c in _cells(raw)]
            if i + 1 < len(lines) and TABLE_RULE_RE.fullmatch(lines[i + 1].strip()):   # a header row: its label columns
                columns = {j: _kind(m.group('kw')) for j, c in enumerate(cells) for m in [CELL_RE.fullmatch(c)] if m}
                seen |= set(columns.values())
                continue
            if TABLE_RULE_RE.fullmatch(raw.strip()):
                continue
            row, after, said = _plain(raw, narrow), [], ''   # once per row: per cell, a wide row took minutes
            for c in reversed(cells):   # after[j]: the first non-empty cell after cell j
                after.append(said)
                said = c or said
            after.reverse()
            for j, c in enumerate(cells):   # a label cell: the next cell says what it found
                m = CELL_RE.fullmatch(c)
                if m and _kind(m.group('kw')) in BLOCKING:
                    seen.add(_kind(m.group('kw')))
                    if not _says_nothing(after[j]):
                        out.append((i, _kind(m.group('kw')), row))
            for j, kind in (columns or {}).items():
                if kind in BLOCKING and j < len(cells):
                    if not _says_nothing(cells[j]):
                        out.append((i, kind, row))
            continue
        columns = None
        line = _plain(raw, narrow)
        if FINDINGS_NONE_RE.match(line):
            seen |= set(BLOCKING)
            continue
        m = FINDING_LINE_RE.match(line)
        if m:   # `finding: major x`: that format's section, and a finding of its kind
            seen |= set(BLOCKING)
            if _kind(m.group('kw')) in BLOCKING:
                out.append((i, _kind(m.group('kw')), line))
            continue
        if BARE_RE.fullmatch(line):   # `### Major`: the first line under it says what it found
            kind = _kind(BARE_RE.fullmatch(line).group('kw'))
            if kind not in BLOCKING:
                continue
            seen.add(kind)
            under = _under(lines, i + 1, narrow)
            if under is None or not _says_nothing(under):
                out.append((i, kind, f'{line} (nothing under it)' if under is None else f'{line} {under}'))
            continue
        marks = list(LABEL_RE.finditer(line))
        for n, m in enumerate(marks):
            kind = _kind(m.group('kw') or m.group('kw2') or m.group('kw3'))
            if kind not in BLOCKING:
                continue
            seen.add(kind)
            said = line[m.end():marks[n + 1].start() if n + 1 < len(marks) else len(line)]
            if not _says_nothing(said):
                out.append((i, kind, line))
                break
    return out, seen


def _under(lines, start, narrow):
    """The first content line after a bare label, normalised, or None when the next one is a heading, another label or
    the end (nothing under it). Blank lines and thematic breaks are skipped; a fence line is content."""
    for raw in lines[start:]:
        if not raw.strip() or RULE_LINE_RE.fullmatch(raw):
            continue
        if HEADING_RE.match(raw):
            return None
        line = _plain(raw, narrow)
        if BARE_RE.fullmatch(line) or LABEL_RE.match(line):
            return None
        return line or raw.strip()
    return None


def read_findings(body, unmarked=False):
    """(findings, has_section). findings: [(kind, line)] of the report's blocker and major findings in line order, kind
    'blocker' or 'major', line as normalised (cut to SHOW_FINDING). Read both ways lens reads a line (clean_inline
    narrow or not): a line either way reads as a finding is one. has_section: the report has a blocker label and a major
    label (`blocker: none` and `major: none` too), or `findings: none`, or `finding: <kind>` lines. A first line (the
    lens header, or the title line under it) or a `verdict:` line that says NOT SAFE is a blocker whatever the labels
    say. unmarked: a comment without the lens marker (lens.Review.report_problem): its first two lines are read as a
    header and its title line are (a heading, then NOT SAFE under it), and `not safe to merge` on any line outside a
    fenced code block, or over the lines of one paragraph (_wrapped_not_safe), is a blocker too."""
    found = {}
    seen = set()
    for narrow in (False, True):
        out, saw = _read(body, narrow)
        seen |= saw
        for i, kind, text in out:
            found.setdefault(i, (kind, text[:SHOW_FINDING]))
    lines = (body or '').splitlines()
    top = [i for i, line in enumerate(lines) if line.strip()][:2]
    first = set(top if unmarked or lens.lens_header(body) else top[:1])   # the line after a header is a title too
    fence = None
    for i, raw in enumerate(lines):
        fence, fenced = lens.fence_step(fence, raw)
        if fenced or i in found:
            continue
        # either way, as _read: a tag one way hides `not safe` the other way shows. The raw line first: a stray `<x`
        # before a `<br>` is one tag with it, which a space for the `<br>` would take apart
        for text, narrow in itertools.product((raw, BR_RE.sub(' ', raw)), (False, True)):
            line = _plain(text, narrow)
            if (i in first and NOT_SAFE_RE.search(line)) or VERDICT_NOT_SAFE_RE.match(line) \
                    or (unmarked and NOT_SAFE_TO_MERGE_RE.search(line)):
                found[i] = ('blocker', f'{NOT_SAFE_FINDING}: {line}'[:SHOW_FINDING])
                break
    if unmarked:
        _wrapped_not_safe(lines, found)
    return [found[i] for i in sorted(found)], seen >= set(BLOCKING)


def _wrapped_not_safe(lines, found):
    """read_findings(unmarked): `not safe to merge` over the lines of one paragraph (_paragraphs: "not safe" / "to
    merge") is a blocker too, at the line it starts on, its text those lines joined with one space (_rendered). Read
    both ways (clean_inline narrow or not). One the line rule read already, or one that reaches a line already read as
    a finding, adds nothing: the comment holds already."""
    for para in _paragraphs(lines):
        for narrow in (False, True):
            segs = _rendered(lines, para, narrow)
            text, starts = '', []
            for seg in segs:
                starts.append(len(text))
                text += seg + ' '
            for m in NOT_SAFE_TO_MERGE_RE.finditer(text):
                a, b = bisect.bisect_right(starts, m.start()) - 1, bisect.bisect_right(starts, m.end() - 1) - 1
                span = [para[min(k, len(para) - 1)] for k in range(a, b + 1)]
                if not any(i in found for i in span):
                    found[span[0]] = ('blocker', f'{NOT_SAFE_FINDING}: {" ".join(segs[a:b + 1])}'[:SHOW_FINDING])


def _paragraphs(lines):
    """[[line index]] of each paragraph: a run of lines outside fenced code blocks that are not blank (spaces and
    tabs only, as in CommonMark), a heading, a table row or a thematic break. A list item starts a new one; its indented next line goes on with it."""
    out, para, fence = [], [], None
    for i, raw in enumerate(lines):
        fence, fenced = lens.fence_step(fence, raw)
        ends = fenced or not raw.strip(' \t') or HEADING_RE.match(raw) or TABLE_RE.match(raw) or RULE_LINE_RE.fullmatch(raw)
        if para and (ends or LIST_ITEM_RE.match(raw)):
            out.append(para)
            para = []
        if not ends:
            para.append(i)
    if para:
        out.append(para)
    return out


def _rendered(lines, para, narrow):
    """A paragraph's words as GitHub renders them, one text per line (_plain's reading): its lines are read as one text
    joined at the line ends, so a tag or link over a line end (`not safe [to` / `merge](x)`) reads as it renders; a
    hard break (a trailing backslash) and `<br>` read as a space. A tag over a line end joins the texts of the lines it
    spans: the text after it counts to an earlier line, never to none."""
    raw = '\n'.join(_hard_break(lines[i]) for i in para)
    text = lens.clean_inline(lens.nfkc(fold(BR_RE.sub(' ', raw))), narrow)
    return [_tidy(lens.LEADING_MARKERS_RE.sub('', seg, count=1).strip()) for seg in text.split('\n')]


def _hard_break(line):
    """The line without the backslash of a hard line break (CommonMark: an odd run of backslashes at its end)."""
    n = len(line) - len(line.rstrip('\\'))
    return line[:-1] if n % 2 else line


def reads_safe_to_merge(body, narrow=False):
    """lens.Review.read_problem: `safe to merge` over the lines of one paragraph (_paragraphs, _rendered) of the
    comment's plain lines (lens.plain_lines: no fence, indented block or quote): a report hard-wrapped there looks like
    one as it does on one line (issue #888)."""
    lines = lens.plain_lines(body, blank=True)
    return any(SAFE_TO_MERGE_RE.search(' '.join(_rendered(lines, para, narrow))) for para in _paragraphs(lines))


STATE_RE = re.compile(r'state\s*:\s*\S', re.I)


def has_state_line(body):
    """A `state:` line with an answer (anything but blanks after the colon), outside fenced and indented code blocks and
    quotes, read as a lens header is (folded, markdown and list markers stripped: `**State:** ok`, `- state: ok`)."""
    return any(STATE_RE.match(lens.norm_line(fold(raw))) for raw in lens.plain_lines(body))


def findings(body, unmarked=False):
    """[(kind, line)] of the report's blocker and major findings (read_findings)."""
    return read_findings(body, unmarked)[0]


AREA_LABEL_RE = re.compile(r'\w\s*\(')   # a label match naming an area (`major (a.py):`), not `(major)` alone


def said_none(body):
    """{kind: line} of each kind ('blocker', 'major') a line of the report, read on its own as read_findings reads a
    line (both ways), labels and says nothing for the whole report (`major: none`, `findings: none`), with the first
    such line (stripped, cut to SHOW_FINDING). A `finding: <kind>` line says nothing about the other kinds, and a table
    row or a label naming an area (`major (a.py): none`) says it for one part only: neither counts. Not used by the
    gate: the review kit's `check` names a finding that contradicts it (a recap like `(major 1) x is FIXED` under
    `major: none` reads as an open major)."""
    out, fence = {}, None
    for raw in (body or '').splitlines():
        fence, fenced = lens.fence_step(fence, raw)
        if fenced or TABLE_RE.match(raw):
            continue
        for narrow in (False, True):
            line = _plain(raw, narrow)
            if FINDING_LINE_RE.match(line):
                continue
            got, seen = _read(raw, narrow)
            scoped = {_kind(m.group('kw') or m.group('kw2') or m.group('kw3'))
                      for m in LABEL_RE.finditer(line) if AREA_LABEL_RE.search(m.group(0))}
            for kind in sorted(seen - scoped - {k for _, k, _ in got}):
                out.setdefault(kind, raw.strip()[:SHOW_FINDING])
    return out


def round_marker(name):
    """The highest round marker (`r3`, `-r3`, `_r3`) in a lens name, or 0: any word after the first that is `rN`, plus
    any trailing `-rN`/`_rN` suffix lens_key strips (before trailing `rN`/`lens`/`re-check` words). Markdown emphasis
    or backticks around the marker are stripped first (`data **r3**`, `**code-r3**`), and the name is folded (`r３`)."""
    words = [w.strip('*_`') for w in fold(name).lower().split()]
    lo = 0
    while lo < len(words) and not words[lo]:
        lo += 1
    words = words[lo:]
    most = max((int(m.group(1)) for w in words[1:] for m in [ROUND_RE.fullmatch(w)] if m), default=0)
    hi = len(words)
    while hi > 0:
        w = words[hi - 1]
        end = len(w)
        while end > 0:
            if w[end - 1] in '*_`':
                end -= 1
                continue
            j = end
            while j > 0 and w[j - 1].isdecimal():
                j -= 1
            if j < end and j >= 2 and w[j - 1] == 'r' and w[j - 2] in '-_' and (hi >= 2 or j > 2):
                if end - j <= 9:
                    most = max(most, int(w[j:end]))
                end = j - 2
                continue
            break
        w = w[:end]
        if not w:
            hi -= 1
            continue
        if hi >= 2 and re.fullmatch(r'r\d+|lens|re-?check', w):
            m = ROUND_RE.fullmatch(w)
            if m:
                most = max(most, int(m.group(1)))
            hi -= 1
            continue
        break
    return most


def review_round(history, change_of=None):
    """The fix-and-review round the lens headers say (fix_rounds' count)."""
    return fix_rounds(history, change_of)[0]


def opens_round(entry):
    """Whether a read makes the read after it a fix round: its report has a blocker or major, or its findings cannot
    be read (no body given: a `(lens name, sha)` entry, an edited, hidden or unread report; no findings section: an
    old report). Unknown opens one: it counts more rounds, never fewer."""
    body = entry[2] if len(entry) > 2 else None
    if body is None:
        return True
    said, section = read_findings(body)
    return bool(said) or not section


def fix_rounds(history, change_of=None):
    """(rounds, reads). reads: how many different changes the lens headers read. rounds: how many of those reads are fix
    rounds (issue #100): the first read, and each later one whose round before had a blocker or major (opens_round),
    walked in chronological order. A round marker (`r3`) sets a floor at that point in the history, so a later clean
    read never drops below it and a later fix after a marked finding advances past it. A no-sha report counts no read of
    its own, but its round marker sets a floor and its open or unknown findings open a fix round for the next change.
    history: [(lens name, sha or None) or (lens name, sha or None, body or None)] of every lens header that counts
    (lens.Review.round_history), in chronological (when, index) order, old, edited and hidden ones too, a short sha
    too. change_of(sha): what the pull request changes at that commit (head_check.own_change: the diff from its merge
    base with the base, so a commit that only merges the base in, or another lens's read of the same change, is the same
    round); without it each different sha is one. A round's reads are ordered by its first read. (0, 0): no lens header
    yet."""
    change_of = change_of or (lambda sha: sha)
    opens = {}          # each read change, in first-read order: whether it opens a fix round
    marked = {}         # each read change: highest round marker seen on it
    before_open = {}    # each read change: a no-sha entry before its first read opened a fix round
    before_marker = {}  # each read change: highest round marker on a no-sha entry before its first read
    pending_open = False
    pending_marker = 0
    for entry in history:
        m = round_marker(entry[0])
        if entry[1]:
            change = change_of(entry[1].lower())
            if change not in opens:
                opens[change] = False
                marked[change] = 0
                before_open[change] = pending_open
                before_marker[change] = pending_marker
                pending_open = False
                pending_marker = 0
            opens[change] = opens[change] or opens_round(entry)
            if m > marked[change]:
                marked[change] = m
        else:
            if m > pending_marker:
                pending_marker = m
            if opens_round(entry):
                pending_open = True
    r, prev_opens = 0, False
    for i, change in enumerate(opens):
        if i == 0:
            r = max(1, before_marker[change]) + (1 if before_open[change] else 0)
        else:
            if prev_opens:
                r += 1
            if before_marker[change] > r:
                r = before_marker[change] + (1 if before_open[change] else 0)
            elif before_open[change] and not prev_opens:
                r += 1
        if marked[change] > r:
            r = marked[change]
        prev_opens = opens[change]
    if pending_marker > r:
        r = pending_marker
    return r, len(opens)


# How judge_rounds reads each lens's newest entry (head_check.review_rounds says which one it is):
REPORT = 'report'       # a read that counts: its findings, and it needs a findings section
LOOSE = 'loose'         # a comment that looks like a report but reads nothing, covered by an override that is no
#                         person's: its finding lines block, it needs no section (it may be a fix-round note)
UNREAD = 'unread'       # a lens report that reads nothing (edited, hidden, a short sha), covered by such an override:
#                         its findings cannot be read, so it blocks
STALE = 'stale'         # a report of an older commit (a full sha, neither the head nor its change), covered by such
#                         an override: judged as a REPORT, but the override stands in for its read, not for its
#                         findings, so a blocker or major in it holds the head until that lens reads the head (#888)
CLEARED = 'cleared'     # a person's override for this head is newer (head_check.review_rounds): nothing of it is
#                         judged
NOT_JUDGED = 'skip'     # it reads nothing and nothing covers it: the head fails for it already


@dataclass(frozen=True)
class Rounds:
    round: int          # review_round of the lens headers: the fix rounds
    approach: bool      # the approach lens is required (round >= rounds.approach_at, not null, and no person decided)
    over_cap: bool      # round > rounds.max and no person decided: no more lens rounds start; never a problem itself
    findings: tuple     # (lens key, kind, line) of every blocker or major no later round or person cleared
    problems: tuple     # why the head fails, plain text; empty: findings and rounds pass
    reads: int = 0      # how many different changes the lens headers read (fix_rounds); more than round: some are no
    #                     fix round

    def text(self, review):
        """One line for the check summary."""
        cap = review.rounds.max
        said = f'round {self.round} of {cap}'
        if self.reads > self.round:
            said += f' ({self.reads} reads: a read after a round with no blocker or major is no round)'
        if self.approach:
            said += f', approach lens {review.rounds.approach_lens} required from round {review.rounds.approach_at}'
        if not review.findings:
            said += '; findings are not judged (findings: false)'
        return said + ('; ' + '; '.join(self.problems) if self.problems else '; no blocker or major open')


def person_way(review, prefix='override for head'):
    """How a person lets a head through, as the reasons say it: who may, and what they write."""
    if not review.override_authors:   # never tells an agent to write an override: it would decide nothing (#1287)
        return ('the owner decides it, not an override (review.override_authors lists no one: issue #78, agents post as '
                'the owner\'s login, so an override from it proves no person; the list stays empty until agents post '
                'under their own GitHub App identity, issue #916)')
    return (f'an override comment `{prefix} <head sha>: <why>` for this head by '
            f'{" or ".join(review.override_authors)}, newer than every lens comment')


def judge_rounds(review, history, reports, decided=False, change_of=None, prefix='override for head'):
    """Rounds of a pull request's lens comments under the parsed `review` rules. history: fix_rounds' (lens name, sha)
    or (lens name, sha, body or None) of every lens header that counts (lens.Review.scan_posts); reports: {lens key:
    (how, body)} of each lens's newest entry, how one of REPORT, STALE, LOOSE, UNREAD, CLEARED, NOT_JUDGED
    (head_check.review_rounds); decided: a person's override (one of review.override_authors) for this head is newer
    than every lens comment; change_of: fix_rounds'. prefix: the config's override prefix, for the
    reasons."""
    (n, reads), cap = fix_rounds(history, change_of), review.rounds.max
    over = n > cap and not decided   # planning only (owner 12-13): the cap never holds a head by itself
    way = person_way(review, prefix)
    problems = []
    found = []
    if review.findings:
        for key in sorted(reports):
            how, body = reports[key]
            if how in (CLEARED, NOT_JUDGED):
                continue
            if how == UNREAD:
                problems.append(f'lens {key}: its newest report reads nothing and only an override that is no '
                                f'person\'s covers it, so its findings cannot be read (issue #99): that lens posts a '
                                f'new report, or {way}')
                continue
            # a loose comment without the lens marker reads as report_problem read it to hold the head (HELD): its
            # title line and its `not safe to merge` prose are findings too, so an agent's override clears none of them
            said, section = read_findings(body, how == LOOSE and not lens.has_marker(body))
            for kind, line in said:
                found.append((key, kind, line))
            if how in (REPORT, STALE) and not said and not section:
                problems.append(f'lens {key}: its newest report has no findings section, so it cannot be judged '
                                f'(issue #99): write `blocker: none` and `major: none`, or the findings, as lines of '
                                f'the report body (findings in inline review comments are not read)')
        stale = {key for key in reports if reports[key][0] == STALE}
        for key, kind, line in found:
            if key in stale:   # lens_start starts that lens again: its report reads an older commit (#888)
                problems.append(f'lens {key} reported a {kind} at an older commit that no later round cleared (issue '
                                f'#99): {lens.py_repr(line)}; an override that is no person\'s stands in for its '
                                f'read, never for its finding: lens {key} posts a new report on this head with no '
                                f'blocker or major (`major: none`); or {way}')
                continue
            again = (f'fix it, and lens {key} posts a new report on the fixed head with no blocker or major '
                     f'(`major: none`); or {way}')
            problems.append(f'lens {key} reported a {kind} that no later round cleared (issue #99): {lens.py_repr(line)}; {again}')
    approach = review.rounds.approach_at is not None and n >= review.rounds.approach_at and not decided
    return Rounds(n, approach, over, tuple(found), tuple(problems), reads)
