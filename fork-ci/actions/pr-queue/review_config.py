"""The `review` block of the queue's config: which paths need which lens reads, and the round cap (README.md, "Review
rules").

Parsed and checked here; review_judge.py judges a change by it (the head gate). Strict like config.py: every key is
required, an unknown key or a wrong value is an error, and every problem is named at once. A rule set that could leave
a changed path without the lenses its weight needs is refused, never repaired: no hidden defaults in the merge path.

Globs use one small dialect, so the Python gate and T3 match a path the same way: `*` any characters inside one path
segment, `**` any number of whole segments (only as a segment of its own), `?` one character inside a segment. Paths
are repo-relative with `/`. No braces, character classes, `!` or backslashes. Matching is case-sensitive, and `*`,
`**` and `?` also match names that start with `.` (`**` matches `.github/x`): a matcher that skips dot-names by
default must be told not to.

The catch-all rule is the first rule with a glob that matches every path (`**`, `**/*`, `*/**`, `**/?*` ...), however
it is written; a rule after it can never match.

A rule's optional `except_rules` names rules further down the list: a path one of their globs matches does not belong
to this rule and goes on down the list (`except_rules: ["tests-and-docs"]` on a critical rule: its tests and docs need
what they need elsewhere). It only leaves paths out, so the rule order check ignores it (it compares every glob, as if
no rule had the key: never fewer refusals).
"""
import contextlib
import contextvars
import json
import re
from collections import deque
from dataclasses import dataclass
from functools import lru_cache

import lens
from config import ConfigError

VERSION = 1
MODES = ('shadow', 'enforce')
WEIGHTS = ('critical', 'normal', 'light')   # heaviest first
CATCH_ALL = '**'
KEYS = ('version', 'mode', 'rules', 'lenses', 'min_lenses', 'rounds', 'findings', 'state_line')
# Optional keys, with what leaving them out means. override_authors: the GitHub logins whose override comment counts as a
# person's decision (a finding cleared, the round cap passed). Left out or empty: no override is a person's (issue #78:
# while agents post as the owner's login, an override from it proves no person). A listed login's override clears every
# lens report older than it, blockers too, in any round; so the fork lists none until agents post under their own GitHub
# App identity (issue #916), or an agent's routine vouch for a read would count as a person's decision (issue #1287).
# The change that first lists a login must also make the gate ignore that login's override comments posted before the
# listing (comment time older than the base commit that adds the login): agents have posted overrides as the owner's
# login, and once it is listed every one of them would at once clear older reports and pass the round cap. The gate
# reads no listing time today, so that change adds the input and a shared review.vectors.json case for it ("an
# override older than the listing of its author does not count").
#
# pin_only (issue #1714): {"lenses": [...]}, the lenses of a change whose every changed line moves the fork CI pin
# (review_judge.pin_only_problem says what counts). Left out: no such class, and a pin bump is judged by its paths
# (workflow files: critical). The lenses are checked as a rule's are, but the class has no weight and min_lenses does
# not apply: taking fewer lenses than critical for a pin move is the consumer's own decision, made by writing the key.
# They replace only what the catch-all rule and the protected paths add: a rule of the consumer's own that matches the
# files keeps its lenses (review_judge.own_rules), unless pin_only.replaces names it.
# pin_only.links (optional, issue #1714 follow-up): globs of the consumer's files that link to the review kit at the
# pinned tag (its lens prompts, its review skill, a comment that names the tag), which its own pin PR moves with the
# pin. A changed file one of them matches may stay in the class when every changed line of it only swaps the pin's old
# tag and sha (or a prefix of the sha) for the new ones (review_judge.link_line); any other change in it leaves the path
# judgement. The pin files themselves are always judged as pin files, never as links, and the queue config never
# changes in a pin-only change. Left out: no link file (a pin PR that moves the links is judged by its paths).
# pin_only.replaces (optional, issue #1776): names of the consumer's own rules (a `.github/**` rule) whose lenses the
# pin_only lenses replace too, only in a change already proven pin-only. Every other change, the weight and what counts
# as pin-only stay as they are. Left out or []: every rule of the consumer's own keeps its lenses.
# small_change (owner decision, issue #1966 A): {"max_lines": N}. A change of at most N changed lines (added plus
# deleted, git diff --numstat from the merge base) whose every path counts only for rules that are not critical and
# that touches no built-in protected path needs no lens (review_judge.small_problem says what counts). A binary file,
# a line count the caller could not read or a critical rule hit leaves the path judgement. Left out: no such class.
OPTIONAL = ('override_authors', 'pin_only', 'small_change')
SMALL_KEYS = ('max_lines',)
MAX_SMALL_LINES = 10000
PIN_ONLY_KEYS = ('lenses', 'links', 'replaces')
MAX_PIN_LINKS = 20   # globs in pin_only.links
LOGIN_RE = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}')
MAX_OVERRIDE_AUTHORS = 20
RULE_KEYS = ('name', 'weight', 'paths', 'lenses', 'except_rules')
# except_rules (optional, left out: []): names of rules further down whose paths this rule leaves to them (module doc).
# A named rule must come after this one (above, it takes its paths first anyway), must not be the catch-all rule (this
# rule would match nothing) and must not have except_rules of its own (one level: what a rule leaves out is read off
# the named rules' globs alone).
RULE_OPTIONAL = ('except_rules',)
# The rule order check's search steps (states visited by glob_witness, cached segment searches counted again) that
# head_check allows in a config a pull request writes (order_step_limit): over it, the config is refused. Counted,
# never timed, so the same config gets the same answer on every machine.
ORDER_STEPS_DEFAULT = None   # no limit: the base's own config and every other reader
_ORDER_STEPS = contextvars.ContextVar('order_steps', default=ORDER_STEPS_DEFAULT)
ROUND_KEYS = ('approach_at', 'max', 'approach_lens')
# rounds.approach_at null: no round requires the approach lens, and approach_lens may be left out. A missing
# approach_at is not null: it is refused.
MAX_LENSES = 10
MAX_ROUNDS = 20
# Characters of glob dialects this one does not have: a project that wrote `{a,b}`, `[ab]` or `!x` would otherwise get
# a rule that silently matches nothing it meant.
NOT_IN_DIALECT = re.compile(r'[{}\[\]!\\]')
# The end of each shadow order warning: the config that judges a head is the base's, so a base that switched to enforce
# with this order would refuse every head, the one that fixes the order too.
SWITCH = 'mode enforce refuses this config: fix it before switching'


@dataclass(frozen=True)
class Rule:
    name: str
    weight: str
    paths: tuple
    lenses: tuple
    except_rules: tuple = ()   # names of rules further down whose paths this rule leaves to them


@dataclass(frozen=True)
class Lens:
    name: str
    prompt: str


@dataclass(frozen=True)
class MinLenses:
    critical: int
    normal: int
    light: int


@dataclass(frozen=True)
class Rounds:
    approach_at: 'int | None'   # None: no round requires the approach lens
    max: int
    approach_lens: 'str | None'   # None only when approach_at is None


@dataclass(frozen=True)
class ReviewRules:
    version: int
    mode: str
    rules: tuple      # of Rule, in the order written: a changed path belongs to the first rule that matches it
    lenses: tuple     # of Lens, in the order written
    min_lenses: MinLenses
    rounds: Rounds
    findings: bool
    state_line: bool
    # What the config check says but does not refuse (mode shadow only: a rule above another that takes its paths with
    # fewer lenses, which enforce refuses). Shown in the gate's summary row.
    warnings: tuple = ()
    # The rule-order problems themselves, in either mode (enforce_order_problems): empty in a parsed enforce block.
    order: tuple = ()
    override_authors: tuple = ()   # GitHub logins as written, each once (case-insensitive); empty: no person's override
    pin_only: 'tuple | None' = None   # the pin-only class's lens names; None: no such class (the key is left out)
    pin_links: tuple = ()   # pin_only.links: globs of the files whose review-kit links move with the pin
    pin_replaces: tuple = ()   # pin_only.replaces: names of the rules whose lenses a pin-only change does not keep
    small_lines: 'int | None' = None   # small_change.max_lines; None: no small class (the key is left out)

    def lens(self, name):
        return next((x for x in self.lenses if x.name == name), None)


def _text(v):
    return isinstance(v, str) and v.strip() == v and v != '' and '\n' not in v and '\r' not in v


def _int(v, lo, hi):
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _show(v):
    return json.dumps(v)[:80]


def exact_path_problem(p):
    """Why `p` is not a repo-relative file path spelled as git names a changed file (`/` between segments, no empty, .
    or .. segment), or None. Any other character is the file's own, glob characters too (`queue[main].json`): a path
    that is only ever compared exactly, never matched as a glob, needs nothing more."""
    if not _text(p):
        return 'must be a non-empty line without surrounding blanks'
    if p.startswith('/'):
        return 'must be repo-relative (no leading /)'
    if any(seg in ('', '.', '..') for seg in p.split('/')):
        return 'has an empty, . or .. segment'
    return None


def _path_problem(p):
    """Why `p` is no repo-relative path in `/` form of the dialect's characters, or None."""
    why = exact_path_problem(p)
    if why or not NOT_IN_DIALECT.search(p):
        return why
    return 'has a character the dialect does not have ({, }, [, ], !, \\)'


def _matches_any_segment(seg):
    """`seg` (no `**`) matches every path segment: segments are never empty, so `*`, `*?`, `*?*` do; `?` and `??`
    (exactly one or two characters) do not."""
    return set(seg) <= {'*', '?'} and '*' in seg and seg.count('?') <= 1


def matches_every_path(g):
    """The valid glob `g` matches every repo-relative path: it has a `**` segment and at most one other segment, which
    matches any segment (every path has at least one segment)."""
    segs = g.split('/')
    rest = [s for s in segs if s != '**']
    return len(rest) < len(segs) and len(rest) <= 1 and all(_matches_any_segment(s) for s in rest)


class OrderTooLong(Exception):
    """The rule order check took more search steps than order_step_limit allows."""


class OrderStepsError(ConfigError):
    """parse_review's refusal when the rule order check ran out of steps."""


class _Steps:
    def __init__(self, limit):
        self.limit, self.used = limit, 0

    def spend(self, n):
        self.used += n
        if self.limit is not None and self.used > self.limit:
            raise OrderTooLong(self.limit)


@contextlib.contextmanager
def order_step_limit(steps):
    """Within it, a rule order check (_shadowed) that takes more than `steps` search steps refuses the config
    (head_check: a config a pull request writes). Counted per check, so a config gets the same answer whatever was
    parsed before it."""
    token = _ORDER_STEPS.set(steps)
    try:
        yield
    finally:
        _ORDER_STEPS.reset(token)


def _search(start, end, steps, count=None):
    """A shortest list of step labels from `start` to `end` over `steps(state)` -> [(label, next state)], or None.
    Breadth-first over a finite product of positions: at most len(a) * len(b) states, never exponential. count: a
    one-item list that gets the states visited added."""
    seen, todo = {start: None}, deque([start])
    visited = 0
    try:
        while todo:
            state = todo.popleft()
            visited += 1
            if state == end:
                labels = []
                while seen[state] is not None:
                    state, label = seen[state]
                    labels.append(label)
                return labels[::-1]
            for label, nxt in steps(state):
                if nxt not in seen:
                    seen[nxt] = (state, label)
                    todo.append(nxt)
        return None
    finally:
        if count is not None:
            count[0] += visited


def _segment_witness(a, b):
    """A path segment both glob segments `a` and `b` (no `**`) match, or None. Each segment is a small automaton (`*`
    any characters, `?` one, a letter itself); this walks both at once."""
    return _segment_search(a, b)[0]


@lru_cache(maxsize=4096)
def _segment_search(a, b):
    """(_segment_witness, the search states it visited): the count is cached with the answer, so a cached answer
    costs the order step count what the search cost (the same count whatever was searched before)."""
    def steps(state):
        i, j = state
        out = []
        if i < len(a) and a[i] == '*':
            out.append(('', (i + 1, j)))
        if j < len(b) and b[j] == '*':
            out.append(('', (i, j + 1)))
        if i < len(a) and j < len(b):
            ca, cb = a[i], b[j]
            na, nb = (i if ca == '*' else i + 1), (j if cb == '*' else j + 1)
            wild_a, wild_b = ca in '*?', cb in '*?'
            if wild_a or wild_b or ca == cb:
                out.append((cb if wild_a and not wild_b else ca if not wild_a else 'x', (na, nb)))
        return out
    count = [0]
    labels = _search((0, 0), (len(a), len(b)), steps, count)
    if labels is None:
        return None, count[0]
    # Only two all-`*` segments meet on the empty text; they also meet on any letter (a segment is never empty).
    return ''.join(labels) or 'x', count[0]


def glob_witness(a, b, spent=None):
    """A repo-relative path both valid globs `a` and `b` match, or None when no path matches both. spent: a _Steps
    that pays for every search state, the segment searches' too."""
    g, h = a.split('/'), b.split('/')
    count = [0]

    def steps(state):
        i, j = state
        out = []
        if i < len(g) and g[i] == '**':
            out.append(('', (i + 1, j)))
        if j < len(h) and h[j] == '**':
            out.append(('', (i, j + 1)))
        if i < len(g) and j < len(h):
            sa, sb = g[i], h[j]
            seg, cost = _segment_search('*' if sa == '**' else sa, '*' if sb == '**' else sb)
            count[0] += cost
            if spent is not None:
                spent.spend(count[0])
                count[0] = 0
            if seg is not None:
                out.append((seg, (i if sa == '**' else i + 1, j if sb == '**' else j + 1)))
        return out
    labels = _search((0, 0), (len(g), len(h)), steps, count)
    if spent is not None:
        spent.spend(count[0])
    if labels is None:
        return None
    return '/'.join(x for x in labels if x) or 'x'


def globs_meet(a, b):
    """Some path matches both valid globs."""
    return glob_witness(a, b) is not None


def _shadowed(rules):
    """Why a rule above another takes paths the lower one names with fewer lenses: a changed path belongs to the first
    rule that matches it and gets only its lenses. A lighter rule above a heavier one (`**/*.md` light above `src/**`
    critical: `src/notes.md` needs no lens), or a rule of the same weight without one of the lower rule's lenses
    (`**/*.py` critical [a] above `src/**/*` critical [a, b]: `src/x.py` needs no b). Only the match-every globs of the
    catch-all rule are exempt: it is the default for every path no rule above names, so a lighter rule above it is the
    normal case, but an explicit glob it also names (`[src/**, **]`) says what that folder needs like any other rule's.
    Lens names match exactly: two names the gate reads as one lens are refused in `lenses` already."""
    out, spent = [], _Steps(_ORDER_STEPS.get())
    every = next((r for r in rules if any(matches_every_path(g) for g in r.paths)), None)
    for k, low in enumerate(rules):
        globs = [g for g in low.paths if not (low is every and matches_every_path(g))]
        for up in rules[:k]:
            if WEIGHTS.index(up.weight) < WEIGHTS.index(low.weight):
                continue   # a heavier rule above: its paths need more than the lower rule's weight
            same = up.weight == low.weight
            missing = [n for n in low.lenses if n not in up.lenses] if same else []
            if same and not missing:
                continue
            meet = next(((ga, gb, w) for ga in up.paths for gb in globs
                         for w in [glob_witness(ga, gb, spent)] if w is not None), None)
            if not meet:
                continue
            ga, gb, w = meet
            if same:
                lenses = ', '.join(map(repr, missing))
                what = (f'rule {up.name!r} ({up.weight}) comes before the rule {low.name!r} of the same weight '
                        f'without its lens{"es" if len(missing) > 1 else ""} {lenses}')
                fix = 'put the rule with more lenses first, or give the first rule those lenses too'
            else:
                what = f'rule {up.name!r} ({up.weight}) comes before the heavier rule {low.name!r} ({low.weight})'
                fix = 'put the heavier rule first'
            out.append(f'{what}, and {ga!r} and {gb!r} both match a path such as {w!r}: such a path belongs to the '
                       f'first rule and gets only its lenses; {fix}')
    return out


def enforce_order_problems(raw):
    """The rule-order problems mode `enforce` would refuse the raw `review` block for, whatever mode it is written in;
    [] when the block has no rules to order (it does not parse for another reason: the base's parse refuses that, this
    check is only about the order). head_check refuses a pull request whose new config is in enforce with such an
    order: merged, it would refuse every head after it, the one that fixes the order too (the config that judges a head
    is the base's)."""
    if not isinstance(raw, dict):
        return []
    try:
        return list(parse_review({**raw, 'mode': 'shadow'}).order)
    except ConfigError:
        return []


def glob_problem(g):
    """Why `g` is not a glob of the dialect (module doc), or None."""
    why = _path_problem(g)
    if why:
        return why
    if any('**' in seg and seg != '**' for seg in g.split('/')):
        return '** must be a whole segment (write a/**/b or **/*.md, not a** or **.md)'
    return None


def prompt_problem(p):
    why = _path_problem(p)
    if why:
        return why
    if '*' in p or '?' in p:
        return 'is a file path, not a glob'
    return None


def _keys(obj, keys, where, problems, optional=()):
    """True when `obj` is an object; names its unknown keys and its missing keys but the `optional` ones."""
    if not isinstance(obj, dict):
        problems.append(f'{where} is {_show(obj)}: must be an object')
        return False
    problems.extend(f'{where}: unknown key {k!r} (known: {", ".join(keys)})' for k in obj if k not in keys)
    problems.extend(f'{where}: {k} is missing' for k in keys if k not in obj and k not in optional)
    return True


def _lens_name(name, where, problems):
    if not _text(name) or not lens.names_a_lens(name):
        problems.append(f'{where} {_show(name)} names no lens (a placeholder, a round marker, blanks or nothing)')
        return False
    # The gate reads a lens name out of a comment header after dropping Markdown and field text: a name it would read
    # as another one (`data *2*` reads as `data 2`) would count as two lenses here and as one there.
    header = lens.lens_header(f'lens: {name}')
    if header is None or lens.lens_key(header[0]) != lens.lens_key(name):
        read = 'nothing' if header is None else repr(header[0])
        problems.append(f'{where} {_show(name)} reads as {read} in a lens header (Markdown, a reviewer: or read at '
                        f'field): write it the way the gate reads it')
        return False
    return True


def _lenses(raw, problems):
    """{name: prompt} of the valid entries; problems for the rest, and for two names the gate reads as one lens."""
    out, by_key = {}, {}
    if not isinstance(raw, dict) or raw == {}:
        problems.append(f'lenses is {_show(raw)}: must be an object of lens name -> {{"prompt": "<file>"}}')
        return out
    for name, entry in raw.items():
        where = f'lenses[{name!r}]'
        if not _lens_name(name, 'lens name', problems):
            continue
        key = lens.lens_key(name)
        if key in by_key:
            problems.append(f'lens names {by_key[key]!r} and {name!r} are one lens to the gate (both read as '
                            f'{key!r}): rename one')
            continue
        by_key[key] = name
        if not _keys(entry, ('prompt',), where, problems) or 'prompt' not in entry:
            continue
        why = prompt_problem(entry['prompt'])
        if why:
            problems.append(f'{where}.prompt {_show(entry["prompt"])} {why}')
            continue
        out[name] = entry['prompt']
    return out


def _min_lenses(raw, problems):
    if not _keys(raw, WEIGHTS, 'min_lenses', problems):
        return None
    bad = [w for w in WEIGHTS if w in raw and not _int(raw[w], 0, MAX_LENSES)]
    problems.extend(f'min_lenses.{w} is {_show(raw[w])}: must be a whole number 0-{MAX_LENSES}' for w in bad)
    if bad or any(w not in raw for w in WEIGHTS) or any(k not in WEIGHTS for k in raw):
        return None
    if not raw['critical'] >= raw['normal'] >= raw['light']:
        problems.append('min_lenses must not fall with weight: critical >= normal >= light')
    return MinLenses(**raw)


def _rules(raw, declared, mins, problems):
    if not isinstance(raw, list) or raw == []:
        problems.append(f'rules is {_show(raw)}: must be a non-empty list of rules')
        return ()
    rules, names, catch_all, targets = [], set(), None, None
    for i, r in enumerate(raw):
        where, before = f'rules[{i}]', len(problems)
        if not _keys(r, RULE_KEYS, where, problems, RULE_OPTIONAL):
            continue
        if 'name' in r:
            if not _text(r['name']):
                problems.append(f'{where}.name is {_show(r["name"])}: must be a non-empty line')
            elif r['name'] in names:
                problems.append(f'{where}: rule name {r["name"]!r} is written twice')
            else:
                names.add(r['name'])
                where = f'{where} ({r["name"]!r})'
        weight = r.get('weight')
        if 'weight' in r and weight not in WEIGHTS:
            problems.append(f'{where}.weight is {_show(weight)}: must be one of {", ".join(WEIGHTS)}')
            weight = None
        paths = r.get('paths')
        if 'paths' in r:
            if not isinstance(paths, list) or paths == []:
                problems.append(f'{where}.paths is {_show(paths)}: must be a non-empty list of globs')
                paths = None
            else:
                for g in paths:
                    why = glob_problem(g)
                    if why:
                        problems.append(f'{where}.paths: {_show(g)} {why}')
                if len(set(map(json.dumps, paths))) != len(paths):
                    problems.append(f'{where}.paths has a glob written twice')
                if catch_all is not None:
                    problems.append(f'{where} comes after the catch-all rule {catch_all} and can never match: '
                                    f'move it above (or drop it, if it matches every path too)')
                elif any(isinstance(g, str) and not glob_problem(g) and matches_every_path(g) for g in paths):
                    catch_all = where
                    if weight == 'light':
                        problems.append(f'{where} is the catch-all rule (a glob that matches every path, such as '
                                        f'**) and must not be light: a new folder must never need no lens')
        names_ = r.get('lenses')
        if 'lenses' in r:
            if not isinstance(names_, list):
                problems.append(f'{where}.lenses is {_show(names_)}: must be a list of lens names')
                names_ = None
            else:
                good = [n for n in names_ if _lens_name(n, f'{where}.lenses:', problems)]
                for n in good:
                    if n not in declared:
                        problems.append(f'{where}.lenses: {n!r} has no entry in lenses')
                if len(set(good)) != len(good):
                    problems.append(f'{where}.lenses has a name written twice')
                if names_ == [] and weight not in (None, 'light'):
                    problems.append(f'{where} is {weight} with no lenses: only a light rule may have none')
                elif weight and mins:
                    keys = {lens.lens_key(n) for n in good}
                    need = getattr(mins, weight)
                    if len(keys) < need:
                        problems.append(f'{where}: {weight} needs {need} different lens{"es" if need != 1 else ""}, '
                                        f'found {len(keys)} (names that differ only in case, blanks or a round '
                                        f'marker such as r2 are one lens)')
        left = ()
        if 'except_rules' in r:
            targets = targets or _except_targets(raw)   # once per config, not once per rule that has the key
            left = _except_rules(r['except_rules'], i, raw, targets, where, problems)
        if len(problems) == before:
            rules.append(Rule(r['name'], weight, tuple(paths), tuple(names_), left))
    if catch_all is None:
        problems.append(f'no rule has the catch-all path {CATCH_ALL!r} (or another glob that matches every path): a '
                        f'new folder must never fall to no rule')
    if not any(isinstance(r, dict) and r.get('weight') == 'critical' for r in raw):
        problems.append('no critical rule: the built-in protected paths (the config, every lens prompt, '
                        '.github/workflows/**) take the lenses of the first critical rule')
    return tuple(rules)


def _catch_all_index(raw):
    """The index of the first raw rule with a valid glob that matches every path, or None."""
    return next((k for k, r in enumerate(raw) if isinstance(r, dict) and isinstance(r.get('paths'), list)
                 and any(isinstance(g, str) and not glob_problem(g) and matches_every_path(g) for g in r['paths'])),
                None)


def _except_targets(raw):
    """What _except_rules checks names against: each rule name's first index, and the catch-all rule's index."""
    index = {}
    for k, r in enumerate(raw):
        if isinstance(r, dict) and isinstance(r.get('name'), str):
            index.setdefault(r['name'], k)
    return index, _catch_all_index(raw)


def _leaves_out(r):
    """Whether raw rule r leaves paths to other rules: a non-empty except_rules ([] is the same as left out)."""
    return 'except_rules' in r and r['except_rules'] != []


def _except_rules(names, i, raw, targets, where, problems):
    """rules[i].except_rules (RULE_OPTIONAL): a list of rule names, each once, each of a rule after rule i that is not
    the catch-all rule and leaves out no rules of its own. [] leaves nothing out, exactly as if left out. Anything
    else (not a list, an entry that is no name: a number, a list, an object) is refused, never a crash."""
    if not isinstance(names, list):
        problems.append(f'{where}.except_rules is {_show(names)}: must be a list of rule names ([] = none)')
        return ()
    (index, every), seen = targets, set()
    for n in names:
        if not _text(n):   # first: an entry that is no string (maybe unhashable) goes no further
            problems.append(f'{where}.except_rules: {_show(n)} must be a rule name')
            continue
        k = index.get(n)
        if k is None:
            problems.append(f'{where}.except_rules: {n!r} is no rule in rules')
        elif k == i:
            problems.append(f'{where}.except_rules: {n!r} is this rule itself')
        elif k < i:
            problems.append(f'{where}.except_rules: {n!r} comes before this rule, so it takes its paths first and '
                            f'leaves this rule nothing to leave out: name only rules further down')
        elif k == every:
            problems.append(f'{where}.except_rules: {n!r} is the catch-all rule: this rule would match no path')
        elif _leaves_out(raw[k]):
            problems.append(f'{where}.except_rules: {n!r} has except_rules of its own: name the rules it leaves '
                            f'paths to instead (one level)')
        elif n in seen:
            problems.append(f'{where}.except_rules: {n!r} is written twice')
        seen.add(n)
    return tuple(names)


def _rounds(raw, declared, problems):
    never = isinstance(raw, dict) and 'approach_at' in raw and raw['approach_at'] is None
    if not _keys(raw, ROUND_KEYS, 'rounds', problems, ('approach_lens',) if never else ()):
        return None
    ok = True
    for k in ('approach_at', 'max'):
        if k in raw and not (k == 'approach_at' and never) and not _int(raw[k], 1, MAX_ROUNDS):
            problems.append(f'rounds.{k} is {_show(raw[k])}: must be a whole number 1-{MAX_ROUNDS}'
                            + (', or null for no approach lens' if k == 'approach_at' else ''))
            ok = False
    if ok and not never and 'approach_at' in raw and 'max' in raw and raw['max'] < raw['approach_at']:
        problems.append(f'rounds.max {raw["max"]} is below rounds.approach_at {raw["approach_at"]}: the approach '
                        f'lens would never be asked for')
        ok = False
    if 'approach_lens' in raw:
        name = raw['approach_lens']
        if not _lens_name(name, 'rounds.approach_lens', problems):
            ok = False
        elif name not in declared:
            problems.append(f'rounds.approach_lens {name!r} has no entry in lenses')
            ok = False
    if not ok or any(k not in raw for k in ROUND_KEYS if not (never and k == 'approach_lens')):
        return None
    return Rounds(raw['approach_at'], raw['max'], raw.get('approach_lens'))


def parse_review(obj, where='review'):
    """ReviewRules from the parsed `review` value, or ConfigError naming every problem at once."""
    problems = []
    if not isinstance(obj, dict):
        raise ConfigError(f'{where} is {_show(obj)}: must be an object (README.md, "Review rules")')
    if 'version' in obj and not (_int(obj['version'], VERSION, VERSION)):
        # Another version may have other keys: naming them all as unknown would only hide the one real problem.
        newer = _int(obj['version'], VERSION + 1, 2 ** 31)
        raise ConfigError(f'{where}: version {_show(obj["version"])} is not {VERSION}, the only version this release '
                          f'reads' + (': update the pinned release first' if newer else ''))
    problems.extend(f'unknown key {k!r} (known: {", ".join(KEYS + OPTIONAL)})' for k in obj
                    if k not in KEYS + OPTIONAL)
    problems.extend(f'{k} is missing' for k in KEYS if k not in obj)
    if 'mode' in obj and obj['mode'] not in MODES:
        problems.append(f'mode is {_show(obj["mode"])}: must be one of {", ".join(MODES)}')
    for k in ('findings', 'state_line'):
        if k in obj and not isinstance(obj[k], bool):
            problems.append(f'{k} is {_show(obj[k])}: must be true or false')
    lenses = _lenses(obj['lenses'], problems) if 'lenses' in obj else {}
    # Every name written in `lenses`, even one whose entry is wrong: that entry's own problem is named once, not again
    # as "no entry" by each rule that lists it.
    declared = set(obj['lenses']) if isinstance(obj.get('lenses'), dict) else set()
    mins = _min_lenses(obj['min_lenses'], problems) if 'min_lenses' in obj else None
    rules = _rules(obj['rules'], declared, mins, problems) if 'rules' in obj else ()
    rounds = _rounds(obj['rounds'], declared, problems) if 'rounds' in obj else None
    authors = _override_authors(obj.get('override_authors', []), problems)
    pin_only, pin_links, pin_replaces = None, (), ()
    if 'pin_only' in obj:
        pin_only, pin_links = _pin_only(obj['pin_only'], declared, problems)
        if isinstance(obj['pin_only'], dict):
            pin_replaces = _pin_replaces(obj['pin_only'].get('replaces', []), obj.get('rules'), rules, problems)
    small = _small_change(obj['small_change'], problems) if 'small_change' in obj else None
    # Rule order: refused in enforce (the rules decide), a warning in shadow (they only say what they would have said).
    try:
        order = _shadowed(rules)
    except OrderTooLong as e:
        raise OrderStepsError(f'{where}: the rule order check stopped after {e.args[0]} search steps, the most it takes '
                          f'in a config a pull request writes: write fewer or plainer globs') from None
    warnings = tuple(f'{w}; {SWITCH}' for w in order) if obj.get('mode') == 'shadow' else ()
    order_only = tuple(order) if obj.get('mode') == 'enforce' and not problems else ()
    if obj.get('mode') != 'shadow':
        problems.extend(order)
    if problems:
        raise ConfigError(f'{where}: ' + '; '.join(problems), order=order_only)
    return ReviewRules(obj['version'], obj['mode'], rules, tuple(Lens(n, p) for n, p in lenses.items()), mins,
                       rounds, obj['findings'], obj['state_line'], warnings, tuple(order), authors, pin_only,
                       pin_links, pin_replaces, small)


def _small_change(raw, problems):
    """small_change.max_lines: a whole number 1-MAX_SMALL_LINES, or None (problems named)."""
    if not _keys(raw, SMALL_KEYS, 'small_change', problems):
        return None
    n = raw.get('max_lines')
    if 'max_lines' in raw and not _int(n, 1, MAX_SMALL_LINES):
        problems.append(f'small_change.max_lines is {_show(n)}: must be a whole number 1-{MAX_SMALL_LINES}')
        return None
    return n if 'max_lines' in raw else None


def _pin_only(raw, declared, problems):
    """(lens names, link globs) of the pin_only block. Lenses: at least one, each declared in `lenses`, each lens once
    as the gate reads names (lens.lens_key). Links (optional): globs of the dialect, each once, at most MAX_PIN_LINKS,
    none that matches every path (every file of the repository would then be a link file). Replaces: _pin_replaces."""
    if not _keys(raw, PIN_ONLY_KEYS, 'pin_only', problems, optional=('links', 'replaces')):
        return None, ()
    names = raw.get('lenses')
    links = _pin_links(raw.get('links', []), problems)
    if 'lenses' in raw and (not isinstance(names, list) or names == []):
        problems.append(f'pin_only.lenses is {_show(names)}: must be a non-empty list of lens names')
        return None, ()
    good = [n for n in names or () if _lens_name(n, 'pin_only.lenses:', problems)]
    problems.extend(f'pin_only.lenses: {n!r} has no entry in lenses' for n in good if n not in declared)
    if len({lens.lens_key(n) for n in good}) != len(good):
        problems.append('pin_only.lenses names one lens twice (names that differ only in case, blanks or a round '
                        'marker such as r2 are one lens)')
    return (tuple(names) if names else None), links


# Files CI runs, which no pin_only.links glob makes a link file (review_judge.is_link_path): every path under
# .github/workflows/ (any name, case or extension, wider than the gate's WORKFLOWS glob) and every action manifest.
CI_DIR, CI_MANIFESTS = ('.github', 'workflows'), ('action.yml', 'action.yaml')


def runs_in_ci(path):
    """`path` is a file CI may run: under .github/workflows/ or an action manifest, compared without case."""
    segs = path.lower().split('/')
    return tuple(segs[:2]) == CI_DIR and len(segs) > 2 or segs[-1] in CI_MANIFESTS


def _pin_links(raw, problems):
    if not isinstance(raw, list):
        problems.append(f'pin_only.links is {_show(raw)}: must be a list of globs ([] = no link file)')
        return ()
    if len(raw) > MAX_PIN_LINKS:
        problems.append(f'pin_only.links has {len(raw)} globs: at most {MAX_PIN_LINKS}')
    good = []
    for g in raw:
        why = glob_problem(g)
        if why:
            problems.append(f'pin_only.links: {_show(g)} {why}')
        elif matches_every_path(g):
            problems.append(f'pin_only.links: {_show(g)} matches every path: name the files that link to the review '
                            'kit')
        elif runs_in_ci(g):   # its written-out segments say so: it can only match files CI runs
            problems.append(f'pin_only.links: {_show(g)} names only files CI runs (under .github/workflows/, or an '
                            'action.yml or action.yaml), which are never link files')
        else:
            good.append(g)
    if len(set(map(json.dumps, raw))) != len(raw):
        problems.append('pin_only.links has a glob written twice')
    return tuple(good)


def _pin_replaces(raw, raw_rules, rules, problems):
    """The rule names of pin_only.replaces: a list, each name once and the name of a rule. The catch-all rule (every
    glob of it matches every path) is refused: it already gives way in a pin-only change, so naming it does nothing. A
    rule that lists `**` beside other globs keeps its lenses there (review_judge.own_rules), so it may be named."""
    if not isinstance(raw, list):
        problems.append(f'pin_only.replaces is {_show(raw)}: must be a list of rule names ([] = no rule)')
        return ()
    # Every name written in `rules`, even of a wrong rule: that rule's own problem is named once, not again here.
    written = {r['name'] for r in raw_rules if isinstance(r, dict) and _text(r.get('name'))} \
        if isinstance(raw_rules, list) else set()
    every = {r.name for r in rules if all(matches_every_path(g) for g in r.paths)}
    good = []
    for n in raw:
        if not _text(n):
            problems.append(f'pin_only.replaces: {_show(n)} must be a rule name (a non-empty line)')
        elif n not in written:
            problems.append(f'pin_only.replaces: {n!r} is no rule in rules')
        elif n in every:
            problems.append(f'pin_only.replaces: {n!r} is the catch-all rule, which already gives way in a pin-only '
                            'change: leave it out')
        elif n in good:
            problems.append(f'pin_only.replaces: {n!r} is written twice')
        else:
            good.append(n)
    return tuple(good)


def _override_authors(raw, problems):
    """The override_authors list: GitHub logins, each once (case-insensitive), at most MAX_OVERRIDE_AUTHORS."""
    if not isinstance(raw, list):
        problems.append(f'override_authors is {_show(raw)}: must be a list of GitHub logins ([] = no override is a '
                        f'person\'s)')
        return ()
    if len(raw) > MAX_OVERRIDE_AUTHORS:
        problems.append(f'override_authors has {len(raw)} logins: at most {MAX_OVERRIDE_AUTHORS}')
    seen, out = set(), []
    for x in raw:
        if not isinstance(x, str) or not LOGIN_RE.fullmatch(x):
            problems.append(f'override_authors: {_show(x)} is not a GitHub login')
        elif x.lower() in seen:
            problems.append(f'override_authors: {x!r} is listed twice')
        else:
            seen.add(x.lower())
            out.append(x)
    return tuple(out)
