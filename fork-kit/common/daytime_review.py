"""Daytime review rule, shared by review-guard (agent-guards) and the slot filler.

The owner's fast day (12-18/12-19): daytime pull requests merge as soon as their light checks are green, with no
review. Reviews (review lenses, review rounds, fix-the-findings rounds) run in the nightly audit
(fork-kit/nightly-audit), or when the owner asks for a review of a pull request in their own words. A start that is a
review passes only then:

  nightly       the text names a nightly audit item, `na-<project>-<yyyymmdd>-<group>...` (the ids nightly-audit
                gives its lens items and writes in their briefs as `item: <id>`), and that night is the open night
                of <stateDir>/<project>/state.json (`current.night`, `current.state` "open"), or the open night
                keeps it (a lens an earlier, replaced night queued: its id is in one of the open night's groups).
                The audit's own state decides, not the clock. A fix of a nightly finding may also name a night that
                already ended, as long as the audit recorded it (<stateDir>/<project>/nights/<yyyy-mm-dd>.json).
                A lens of a replaced night the open night does not keep never starts: `replaced` says whether a
                later night covers its changes, so the slot filler can move it aside.
  owner-asked   one line `[owner-asked-review] "<the owner's words>" (owner <date>)`: a quote of at least
                OWNER_QUOTE_MIN characters and a date (yyyy-mm-dd or mm-dd) at most `maxDays` old.

Which starts are reviews is read from their shape, not guessed from loose words: a `role` of "review" or a `kind` of
"lens"; a prompt that asks for the lens report header the merge gate counts (a line starting `lens: <name>`) or
names `lens_report`; a title or prompt opening that says review or lens about a pull request (REVIEW_TITLE), or a
fix of review findings (FINDINGS_FIX). Stateless: the same text and the same audit state give the same answer.
"""
import datetime
import json
import os
import re

RULE = 'Daytime PRs merge on green with no review; reviews run in the nightly audit'
OWNER_MARK = '[owner-asked-review]'
OWNER_QUOTE_MIN = 8
DEFAULT_STATE_DIR = '~/.local/state/nightly-audit'
DEFAULT_MAX_DAYS = 3

NIGHT_ID = re.compile(r'\bna-([a-z0-9][a-z0-9_.-]*?)-(\d{4})(\d{2})(\d{2})-[A-Za-z0-9_.-]+')
OWNER_LINE = re.compile(r'\[owner-asked-review\][ \t]*([^\n]*)')
QUOTE = re.compile(r'["“”«»]([^"“”«»\n]+)["“”«»]')
DATE = re.compile(r'(?<![\d-])(?:(\d{4})-)?(\d{1,2})-(\d{1,2})(?![\d-])')
# the lens report header the merge gates count (fork-kit/review COMMENTS.md, nightly-audit's report shape)
LENS_HEADER = re.compile(r'(?im)^[\s>*`#-]{0,6}lens:[ \t]*[A-Za-z]')
LENS_TOOL = re.compile(r'\blens_report\b')
_RL = r'(?:re-?review(?:s|er|ers)?|reviews?|reviewers?|lens(?:es)?)'
# a title or opening that starts with review or lens counts when it is about a change (a PR, a diff, a head, ...):
# "Review the config files" (research) is no review round; "Review PR #12" is
REVIEW_START = re.compile(r'(?i)^\W*(?:r\d+\s+|round[- ]?\d+\s+|read-only\s+)?' + _RL + r'\b(?![-_/.]\w)')
CHANGE = re.compile(r'(?i)#\d+|\bprs?\b|\bpull requests?\b|\bdiffs?\b|\bhead\b|\bcommits?\b|\bbranch\b|\bmerge\b')
REVIEW_TITLE = re.compile(
    r'(?i)\b' + _RL + r'\s+(?:of\s+|on\s+|for\s+)?(?:(?:the\s+)?(?:pr|pull request)\s*)?#\d+'   # review #12, lens on PR #12
    r'|#\d+\W{0,3}(?:\w+\s+){0,3}?' + _RL + r'\b(?![-_/.]\w)'               # #12 r2 lenses, #12: Opus review
    r'|\b(?:round[- ]?\d+|r\d+)\s+' + _RL + r'\b'                           # round 2 review, r2 lenses
    r'|\b(?:second|independent|neon|opus|fable)\s+(?:high\s+)?(?:review(?:er)?|lens)\b'
    r'|\bread-only\s+review\b|\breview\s+lens\b|\bgh\s+pr\s+review\b')
FINDINGS_FIX = re.compile(
    r'(?i)\bfix(?:es|ing)?\b[^\n]{0,40}\b(?:findings?|lens(?:es)?)\b(?![-_/.]\w)'
    r'|\b(?:findings?|lens|review)\s+fix(?:es)?\b|\bfix[- ]round\b|\br\d+\s+fix(?:es)?\b')
OPENING = 400   # characters of a prompt read for its title-like opening
# usage-guard's open-pr kind (usage_reserve.DEFAULT_KINDS), taken from here so a line written from it is no review
# start to review_shape (#2500): a daytime fix round or review of a PR is a review, not open-PR work
OPEN_PR_WORK = 'finishes an already-open PR (CI fix, rebase, merge); name it as PR #n'


def _texts(value, out=None):
    out = [] if out is None else out
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _texts(v, out)
    elif isinstance(value, list):
        for v in value:
            _texts(v, out)
    return out


def review_shape(title, prompt, role=None, kind=None):
    """'review' or 'findings-fix' when a start with this title, prompt, role and kind is a review, else None."""
    if isinstance(role, str) and role.strip().lower() == 'review' or kind == 'lens':
        return 'review'
    title = title if isinstance(title, str) else ''
    prompt = prompt if isinstance(prompt, str) else ''
    opening = prompt[:OPENING]
    if LENS_HEADER.search(prompt) or LENS_TOOL.search(prompt):
        return 'review'
    about_change = CHANGE.search(title + '\n' + opening)
    for text in (title, opening):
        if text and (REVIEW_TITLE.search(text) or about_change and REVIEW_START.search(text)):
            return 'review'
    for text in (title, opening):
        if text and FINDINGS_FIX.search(text):
            return 'findings-fix'
    return None


def _date(y, m, d, today):
    try:
        if y:
            return datetime.date(int(y), int(m), int(d))
        got = datetime.date(today.year, int(m), int(d))
        return got if got <= today + datetime.timedelta(days=1) else datetime.date(today.year - 1, int(m), int(d))
    except ValueError:
        return None


def owner_asked(texts, now, max_days=DEFAULT_MAX_DAYS, pr=None):
    """(True, line) when one of `texts` has a valid owner-asked line (naming `#<pr>` when pr is given), else
    (False, why the best line found did not count, or None when there was none)."""
    today = now.astimezone(datetime.timezone.utc).date()
    why = None
    for text in texts:
        if not isinstance(text, str) or OWNER_MARK not in text:
            continue
        for m in OWNER_LINE.finditer(text):
            rest = m.group(1)
            q = QUOTE.search(rest)
            if not q or len(q.group(1).strip()) < OWNER_QUOTE_MIN:
                why = f'{OWNER_MARK} needs the owner\'s own words in quotes (at least {OWNER_QUOTE_MIN} characters)'
                continue
            after = rest[:q.start()] + ' ' + rest[q.end():]
            dates = [_date(*d.groups(), today) for d in DATE.finditer(after)]
            dates = [d for d in dates if d is not None]
            if not dates:
                why = f'{OWNER_MARK} needs the date the owner said it (yyyy-mm-dd or mm-dd)'
                continue
            fresh = [d for d in dates if -1 <= (today - d).days <= max_days]
            if not fresh:
                why = f'{OWNER_MARK} names {dates[0].isoformat()}: older than {max_days} days or in the future'
                continue
            if pr is not None and not re.search(rf'#{int(pr)}(?!\d)', rest):
                why = f'{OWNER_MARK} does not name PR #{int(pr)}'
                continue
            return True, m.group(0).strip()[:200]
    return False, why


def _state(state_dir, project):
    try:
        with open(os.path.join(os.path.expanduser(state_dir), project, 'state.json'), encoding='utf-8') as f:
            st = json.load(f)
        return st if isinstance(st, dict) else None
    except (OSError, ValueError):
        return None


def _open(st):
    cur = (st or {}).get('current')
    return cur if isinstance(cur, dict) and cur.get('state') == 'open' else None


def _groups(night):
    return [g for g in (night or {}).get('groups') or [] if isinstance(g, dict)]


def _kept_ids(cur):
    return {i for g in _groups(cur) for i in g.get('items') or [] if isinstance(i, str)}


def _read(path):
    try:
        with open(path, encoding='utf-8') as f:
            got = json.load(f)
        return got if isinstance(got, dict) else None
    except (OSError, ValueError):
        return None


def replaced(item_id, state_dir=DEFAULT_STATE_DIR):
    """For a lens item of a night the audit replaced (its record in nights/ says superseded) that the open night does
    not keep: (its night, the latest night, the units of its group no later night covers). Covered means a lens
    reported it (the ledger in state.json, or a finished group of a later night's record), or the open night reviews
    it with another item or defers it to the next night (the markers never pass an unreviewed unit). An empty list:
    nothing is lost when it goes. None for any other id (open or kept, an ended night, no record)."""
    m = NIGHT_ID.fullmatch(item_id or '')
    if not m or '/' in m.group(1) or m.group(1).startswith('.'):
        return None
    root = os.path.join(os.path.expanduser(state_dir), m.group(1))
    night = f'{m.group(2)}-{m.group(3)}-{m.group(4)}'
    rec = _read(os.path.join(root, 'nights', night + '.json'))
    if not rec or rec.get('state') != 'superseded':
        return None
    st = _state(state_dir, m.group(1)) or {}
    cur = _open(st)
    if cur and (cur.get('night') == night or item_id in _kept_ids(cur)):
        return None
    group = next((g for g in _groups(rec) if item_id in (g.get('items') or [])), None)
    units = [k for k in (group or {}).get('units') or [] if isinstance(k, str)]
    if not units:
        return night, (cur or {}).get('night') or night, [f'the group of {item_id} (not in the record of {night})']
    ledger = st.get('units') if isinstance(st.get('units'), dict) else {}
    covered = {k for k, v in ledger.items() if isinstance(v, dict) and v.get('reported')}
    try:
        later = sorted(n[:-5] for n in os.listdir(os.path.join(root, 'nights'))
                       if n.endswith('.json') and n[:-5] > night)
    except OSError:
        later = []
    for n in later:
        covered |= {k for g in _groups(_read(os.path.join(root, 'nights', n + '.json'))) if g.get('done')
                    for k in g.get('units') or []}
    if cur:
        covered |= {k for g in _groups(cur) if item_id not in (g.get('items') or []) for k in g.get('units') or []}
        covered |= set(cur.get('deferred') or [])
    latest = (cur or {}).get('night') or (later[-1] if later else night)
    return night, latest, [k for k in units if k not in covered]


def nightly(texts, state_dir=DEFAULT_STATE_DIR, ended_too=False):
    """The nightly audit item id one of `texts` names whose night is open in the audit's state (or, with ended_too,
    a night the audit recorded), else None."""
    seen = set()
    for text in texts:
        if not isinstance(text, str) or 'na-' not in text:
            continue
        for m in NIGHT_ID.finditer(text):
            project, night = m.group(1), f'{m.group(2)}-{m.group(3)}-{m.group(4)}'
            if (project, night) in seen or '/' in project or project.startswith('.'):
                continue
            seen.add((project, night))
            cur = _open(_state(state_dir, project))
            if cur and (cur.get('night') == night or m.group(0) in _kept_ids(cur)):
                return m.group(0)
            if ended_too and os.path.isfile(os.path.join(os.path.expanduser(state_dir), project, 'nights',
                                                         night + '.json')):
                return m.group(0)
    return None


def quote_of(line):
    """The quoted owner's words of an owner-asked line, whitespace folded, lower case ('' when none)."""
    q = QUOTE.search(line or '')
    return fold(q.group(1)) if q else ''


def fold(text):
    return ' '.join(text.split()).lower() if isinstance(text, str) else ''


def decide(shape, texts, now, state_dir=DEFAULT_STATE_DIR, max_days=DEFAULT_MAX_DAYS, pr=None, heard=None):
    """(allowed, how): how = 'nightly <id>' | 'owner-asked <line>' | why it is refused. `heard(quote)`, when given,
    says whether the quoted words really reached this session in a user message (None: it cannot tell)."""
    night = nightly(texts, state_dir, ended_too=shape == 'findings-fix')
    if night:
        return True, f'nightly {night}'
    ok, line = owner_asked(texts, now, max_days, pr=pr)
    if ok and heard is not None and heard(quote_of(line)) is False:
        return False, (f'the quoted words of {OWNER_MARK} are in no user message of this session: quote the owner '
                       'word for word')
    if ok:
        return True, f'owner-asked {line}'
    return False, line


def refusal(what, why=None):
    """The one-paragraph refusal; its first sentence is the rule."""
    return (f'{RULE}. Refused: {what}. Only two starts pass: a nightly audit item (its open night names it), or an '
            f'owner request in the owner\'s own words, as one line `{OWNER_MARK} "<the owner\'s words>" (owner '
            '<date>)`. Never write that line without the owner\'s real words. Otherwise merge on green and leave the '
            'review to the night.' + (f' ({why})' if why else ''))


texts_of = _texts
