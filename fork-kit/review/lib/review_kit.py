"""The review kit's helpers (../README.md): `plan` says which lenses a change needs and how to run them, `check` says how
the gate reads one lens comment, and `doc` checks that every example in COMMENTS.md reads as it says.

Every rule about paths, lens comments, findings, rounds and the `state:` line is the gate's own code
(fork-ci/actions/pr-queue: config.py, lens.py, review_config.py, review_judge.py; fork-ci/actions/head-check:
head_check.changed_paths), imported, never copied: the kit cannot read a comment or a change another way than the gate
does. It imports that code from the fork checkout it runs in, so run the kit at the release the project's gate pins
(README.md). The kit adds only what the gate does not judge: the project's kit settings (who runs a lens, how many lens
rounds, what happens to minors, the state question) and requiring the `state:` line in `check` (the gate parses
`state_line` but does not enforce it yet; what counts as one is review_judge.has_state_line).

  python3 -I fork-kit/review/lib/review_kit.py plan  [--root DIR] [--settings FILE] (--base REF | --changes FILE|-)
  python3 -I fork-kit/review/lib/review_kit.py check [--root DIR] [--settings FILE] [--head SHA] FILE|-
  python3 -I fork-kit/review/lib/review_kit.py doc   [FILE]
  python3 -I fork-kit/review/lib/review_kit.py merge [--settings FILE] --repo OWNER/NAME --pr N
                                                     [--head SHA] [--required-lenses TEXT] [--daytime] [--dry-run]

`merge` merges one pull request only when the head gate would pass its head now, judged by the gate's own code
(lib/review_merge.py); anything else holds it (exit 1), turns auto-merge off and says why. It reads its settings at the
base tip (FILE there) and runs only from an up-to-date checkout of the base branch.

No state: every run reads the files again, so the same input gives the same output. A missing, empty, old or broken
file gives a plain message and exit 2, never a traceback.
"""
import fnmatch
import glob
import json
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True   # keep the fork-ci folder free of __pycache__

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATE = os.path.join(os.path.dirname(os.path.dirname(KIT)), 'fork-ci', 'actions', 'pr-queue')
sys.path.insert(0, GATE)
sys.path.insert(0, os.path.join(os.path.dirname(GATE), 'head-check'))
import config as gate_config  # noqa: E402
import head_check  # noqa: E402
import pr_queue  # noqa: E402
import review_config  # noqa: E402
import lens  # noqa: E402
import review_judge  # noqa: E402

SETTINGS = '.github/review-kit.json'
SETTINGS_VERSION = 1
STATE_QUESTION = 'What happens when this runs again, stops half-way, or meets existing, old or empty state?'
DEFAULTS = {
    'version': SETTINGS_VERSION,
    'queue_config': '.github/pr-queue.json',
    # The 2026-11-28 eval (eval/README.md): Opus 5.5 medium found every confirmed bug high found on normal code, at
    # about two thirds of the cost; on critical code it is not shown to be at parity (one extra miss each for two
    # bugs), so critical lenses keep high. A file's `weight_runners` merges per weight over this one.
    'runner': {'model': 'claude-opus-5-5', 'effort': 'medium'},
    'weight_runners': {'critical': {'model': 'claude-opus-5-5', 'effort': 'high'}},
    'lens_runners': {},
    'audit_runner': {'model': 'claude-fable-5-2', 'effort': 'high'},
    'forbidden_efforts': ['low', 'max'],
    'lens_rounds': 2,
    'minors': 'same-round',
    'state_question': STATE_QUESTION,
}
MINORS = {'issue': 'minors not fixed when the pull request stops go into one follow-up issue, linked on it, with the '
                   'project\'s risk labels',
          # The one place the kit states the same-round rule; SKILL.md, REVIEW.md and docs point here.
          'same-round': 'a minor or nit is fixed in the same pull request when it is small and in scope (in the fix round '
                        'that is running, adding no lens round), else dropped with a one-line reason under "Left" in the '
                        'pull request description; it becomes an issue only when it is a real bug (wrong result, data, '
                        'hang or security) outside the pull request\'s scope, as a comment on an open issue that covers '
                        'that area if there is one. A follow-up pull request\'s own minors and nits never become an '
                        'issue, and missing tests, wording, naming or style are never an issue by themselves'}
FALLBACK_LENS = 'review'


class Problem(Exception):
    """A plain message for the person or agent: what is wrong and what to do. Exit 2."""


def read_text(path, what):
    """The file's text, or None when it does not exist. Problem when it cannot be read or is not UTF-8."""
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise Problem(f'{what} {path} cannot be read: {e.strerror}') from None
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        raise Problem(f'{what} {path} is not UTF-8 text') from None


DRIVER_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_-]{0,63}$')
EFFORT_OPTION_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_./-]{0,63}$')
_CTRL_RE = re.compile(r'[\x00-\x1f\x7f]')
_RUNNER_BASE_KEYS = frozenset({'model', 'effort', 'driver', 'effort_option'})
_RUNNER_KEYS = _RUNNER_BASE_KEYS | {'fallback'}


def _is_trimmed_nonempty(v):
    return isinstance(v, str) and bool(v) and v == v.strip() and not _CTRL_RE.search(v)


def _runner_identity(r):
    return (r.get('driver'), r['model'], r['effort'], r.get('effort_option', 'effort'))


def _runner_problem(v, where, forbidden, allow_fallback=True):
    allowed = _RUNNER_KEYS if allow_fallback else _RUNNER_BASE_KEYS
    if not isinstance(v, dict) or not ({'model', 'effort'} <= set(v) <= allowed):
        extra = ', optional "driver", "effort_option"' + (', "fallback"' if allow_fallback else '')
        return f'{where} must be {{"model": "<model id>", "effort": "<effort>"}} ({extra.lstrip(", ")})'
    if not _is_trimmed_nonempty(v['model']) or not _is_trimmed_nonempty(v['effort']):
        return f'{where} must be {{"model": "<model id>", "effort": "<effort>"}}'
    if 'driver' in v and not (isinstance(v['driver'], str) and DRIVER_RE.fullmatch(v['driver'])):
        return f'{where}.driver must be a provider driver id'
    if 'effort_option' in v and not (isinstance(v['effort_option'], str)
                                     and EFFORT_OPTION_RE.fullmatch(v['effort_option'])):
        return f'{where}.effort_option must be a reasoning option id (for example "thought_level")'
    if v['effort'] in forbidden:
        return f'{where} has effort {v["effort"]!r}, which forbidden_efforts lists'
    if 'fallback' in v:
        fb = v['fallback']
        fb_problem = _runner_problem(fb, f'{where}.fallback', forbidden, allow_fallback=False)
        if fb_problem:
            return fb_problem
        if _runner_identity(fb) == _runner_identity(v):
            return f'{where}.fallback must differ from {where}'
    return None


def _weight_runner_problems(v, where, forbidden):
    if isinstance(v, list):
        if not v:
            return [f'{where} must be a runner or a non-empty list of runners']
        return [_runner_problem(item, f'{where}[{i}]', forbidden) for i, item in enumerate(v)]
    return [_runner_problem(v, where, forbidden)]


def parse_settings(text, rel=SETTINGS):
    """Parse kit settings JSON text over DEFAULTS. Problem for empty, non-JSON, non-object, unknown version/key or
    invalid value (every problem named at once)."""
    if not text.strip():
        raise Problem(f'the kit settings {rel} are empty: write {{"version": {SETTINGS_VERSION}}} for the defaults, '
                      f'or delete the file')
    try:
        raw = json.loads(text)
    except ValueError as e:
        raise Problem(f'the kit settings {rel} are not JSON: {e}') from None
    if not isinstance(raw, dict):
        raise Problem(f'the kit settings {rel} must be a JSON object')
    ver = raw.get('version')
    if isinstance(ver, bool) or ver != SETTINGS_VERSION:
        newer = isinstance(ver, int) and not isinstance(ver, bool) and ver > SETTINGS_VERSION
        raise Problem(f'the kit settings {rel} have version {json.dumps(ver)}; this kit reads version '
                      f'{SETTINGS_VERSION}' + (': update the kit' if newer else ''))
    problems = [f'unknown key {k!r} (known: {", ".join(DEFAULTS)})' for k in raw if k not in DEFAULTS]
    s = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
    forbidden = s['forbidden_efforts']
    if not isinstance(forbidden, list) or not all(isinstance(x, str) for x in forbidden):
        problems.append('forbidden_efforts must be a list of effort names')
        forbidden = []
    for key in ('runner', 'audit_runner'):
        problems.append(_runner_problem(s[key], key, forbidden))
    if not isinstance(s['lens_runners'], dict):
        problems.append('lens_runners must be an object {"<lens name>": {"model", "effort"}}')
    else:
        problems += [_runner_problem(v, f'lens_runners.{k}', forbidden) for k, v in s['lens_runners'].items()]
    if not isinstance(s['weight_runners'], dict):
        problems.append('weight_runners must be an object {"<weight>": <runner or non-empty list of runners>}')
    else:
        # Per weight over the default, so a file that names only `light` keeps critical on high.
        s['weight_runners'] = {**DEFAULTS['weight_runners'], **s['weight_runners']}
        problems += [f'weight_runners has {k!r}, which is no weight ({", ".join(review_config.WEIGHTS)})'
                     for k in s['weight_runners'] if k not in review_config.WEIGHTS]
        problems += [p for k, v in s['weight_runners'].items()
                     for p in _weight_runner_problems(v, f'weight_runners.{k}', forbidden)]
    if not isinstance(s['queue_config'], str) or not s['queue_config']:
        problems.append('queue_config must be the repo-relative path of the queue config')
    if not (isinstance(s['lens_rounds'], int) and not isinstance(s['lens_rounds'], bool) and 1 <= s['lens_rounds'] <= 20):
        problems.append('lens_rounds must be a whole number 1-20')
    if not isinstance(s['minors'], str) or s['minors'] not in MINORS:
        problems.append(f'minors must be one of {", ".join(MINORS)}')
    if not isinstance(s['state_question'], str) or not 20 <= len(s['state_question'].strip()) <= 600:
        problems.append('state_question must be text of 20-600 characters (it cannot be emptied)')
    problems = [p for p in problems if p]
    if problems:
        raise Problem(f'the kit settings {rel}: ' + '; '.join(problems))
    return s


def load_settings(root, path=None, base=None):
    """(settings, note). The project's kit settings over DEFAULTS; no file: DEFAULTS, and the note says so. Read from
    the commit `base` (a full sha) with git when given, as load_queue_config reads the queue config, else from the file.
    Problem for an empty file, a file that is not a JSON object or not UTF-8, a newer or unknown version, an unknown key
    or a wrong value (every problem named at once)."""
    rel = path or SETTINGS
    if base:
        data = base_file(root, base, rel)
        try:
            text = None if data is None else data.decode('utf-8')
        except UnicodeDecodeError:
            raise Problem(f'the kit settings {rel} at {base[:12]} are not UTF-8 text') from None
    else:
        text = read_text(os.path.join(root, rel), 'the kit settings')
    if text is None:
        if path:
            raise Problem(f'the kit settings {rel} do not exist (given with --settings)')
        return dict(DEFAULTS), f'no {rel}: the kit defaults apply (REVIEW.md, "Kit settings")'
    return parse_settings(text, rel), None


def git(root, *a):
    """git in the repository at `root` as the gate runs it: the queue's safe flags (no hooks, fsmonitor, commit-graph,
    replace refs or attributes file) and its environment (no global or system config, none of the caller's GIT_DIR,
    GIT_REPLACE_REF_BASE and the like). A `refs/replace` entry or a ~/.gitconfig then cannot make the kit read another
    config than the gate reads."""
    return subprocess.run(['git', *head_check.GIT_SAFE, '-C', root, *a], capture_output=True,
                          env=pr_queue.git_env(os.environ))


def commit_of(root, ref):
    """The full sha of the commit `ref` names in the repository at `root`; Problem when it names none."""
    r = git(root, 'rev-parse', '--verify', '--quiet', '--end-of-options', f'{ref}^{{commit}}')
    sha = r.stdout.decode('ascii', 'replace').strip()
    if r.returncode != 0 or not head_check.SHA.fullmatch(sha):
        raise Problem(f'{ref} is not a commit in {root}')
    return sha


def _git_said(r):
    return os.fsdecode(r.stderr or b'').strip()[:200] or f'exit {r.returncode}'


def base_file(root, base, rel):
    """The bytes of `rel` in the commit `base` (a full sha), or None only when its tree has no such entry. Any other
    git failure (a missing tree or blob, a partial clone offline) is a Problem: the file is there, so judging as if it
    were not would advise fewer lenses than the gate asks."""
    path = head_check.repo_path(rel)
    r = git(root, 'ls-tree', '-z', '--full-tree', base, '--', path)
    if r.returncode != 0:
        raise Problem(f'git cannot read the tree of {base[:12]} in {root} to find {rel}: {_git_said(r)}')
    if not r.stdout:
        return None
    r = git(root, 'show', f'{base}:{path}')
    if r.returncode != 0:
        raise Problem(f'{rel} is in {base[:12]} but git cannot read it: {_git_said(r)}; fetch the missing objects '
                      f'(or run from a full clone) and plan again')
    return r.stdout


def other_settings(root, base=None):
    """Files in `.github` named like kit settings under another name (a project's `<name>-review-kit.json`): the plan
    names them when it found no settings and no queue config, as the likely missing --settings. With `base` (a full
    sha), the files of that commit's `.github`, read with git."""
    if base:
        r = git(root, 'ls-tree', '-z', '--name-only', '--full-tree', base, '--', '.github/')
        if r.returncode != 0:
            raise Problem(f'git cannot read the tree of {base[:12]} in {root}: {_git_said(r)}')
        names = [os.fsdecode(n) for n in r.stdout.split(b'\0') if n]
        return sorted(n for n in names if fnmatch.fnmatchcase(n, '.github/*review-kit*.json') and n != SETTINGS)
    found = glob.glob(os.path.join(glob.escape(os.path.join(root, '.github')), '*review-kit*.json'))
    return sorted(os.path.relpath(f, root) for f in found if os.path.relpath(f, root) != SETTINGS)


def load_queue_config(root, settings, base=None):
    """(gate Config or None, note). The config is read from the commit `base` (a full sha) with git when given (as the
    gate reads it, from the base tip, as bytes: one that is not UTF-8 is refused as the gate refuses it), else from the
    file. No file, or no `review` block (a config from before the review rules): None, and the note says how the plan
    judges. Problem for an empty or invalid config (the gate would refuse it too), and for a base config git cannot
    read (base_file)."""
    rel = settings['queue_config']
    if base:
        text = base_file(root, base, rel)
    else:
        text = read_text(os.path.join(root, rel), 'the queue config')
    where = f'{rel} at {base}' if base else rel
    if text is None:
        return None, (f'no queue config {where}: no review rules, so every change is judged normal with one lens '
                      f'({FALLBACK_LENS!r}); no path is critical, because the kit does not guess (REVIEW.md, step 1)')
    if not text.strip():
        raise Problem(f'the queue config {where} is empty: the gate refuses it too')
    try:
        cfg = gate_config.parse(text, where)
    except gate_config.ConfigError as e:
        raise Problem(f'the gate refuses the queue config: {e}') from None
    if cfg.review is None:
        return cfg, (f'{where} has no `review` block (a config from before the review rules): every change is judged '
                     f'normal with one lens ({FALLBACK_LENS!r}); add the block (REVIEW.md, step 1)')
    return cfg, None


def git_dir(root):
    """The repository's common git folder (a linked worktree's too): where its objects, `shallow` and `info/grafts`
    are."""
    r = git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    if r.returncode != 0:
        raise Problem(f'{root} is not in a git repository: {r.stderr.decode("utf-8", "replace").strip()}')
    return os.fsdecode(r.stdout.rstrip(b'\n'))


def changes_from(root, base=None, changes=None, review=None):
    """([(status, paths)], sides) as the gate reads them: with `base` (a full sha), the gate's own
    head_check.changed_paths from `base` to HEAD (every merge base, git's safe flags and no global config), after the
    gate's own Checkout.problem() (a repository whose grafts, shallow file, alternates or attributes change what git
    reads is refused, as the gate refuses it): never fewer paths than the gate sees; and, when `review` has the
    pin-only class, the gate's own head_check.pin_sides. Else a file of `git diff --name-status -z -M` output, with no
    sides: a name-status file cannot show a pin-only change, so the plan judges it by path. The third part: the changed
    lines (head_check.changed_lines) when `review` has the small class and `base` is given, else None (never small)."""
    if base:
        head = commit_of(root, 'HEAD')
        checkout = head_check.Checkout(git_dir(root), bare=(base, head))
        why = checkout.problem()
        if why:
            raise Problem(f'the repository at {root} cannot be read as the gate reads it ({why}): its paths could differ '
                          f'from the gate\'s; plan from a full clone without it, or give the changes with --changes')
        found, why = head_check.changed_paths(checkout, base, head)
        if found is None:
            raise Problem(why)
        pinned = review is not None and review.pin_only is not None
        small = review is not None and review.small_lines is not None
        return (found, head_check.pin_sides(checkout, base, head, found, review.pin_links) if pinned else None,
                head_check.changed_lines(checkout, base, head) if small else None)
    try:
        if changes == '-':
            text = sys.stdin.buffer.read().decode('utf-8', 'surrogateescape')
        else:
            with open(changes, 'rb') as f:
                text = f.read().decode('utf-8', 'surrogateescape')
    except OSError as e:
        raise Problem(f'the changes file {changes} cannot be read: {e.strerror}') from None
    try:
        return review_judge.parse_name_status(text), None, None
    except review_judge.JudgeError as e:
        raise Problem(str(e)) from None


def format_runner(r):
    """One runner as text: `[<driver> ]<model> <effort>[ (<effort_option>=<effort>; fallback: ...)]`."""
    head = f'{r["driver"]} {r["model"]} {r["effort"]}' if 'driver' in r else f'{r["model"]} {r["effort"]}'
    extra = []
    if 'effort_option' in r:
        extra.append(f'{r["effort_option"]}={r["effort"]}')
    if 'fallback' in r:
        extra.append(f'fallback: {format_runner(r["fallback"])}')
    return f'{head} ({"; ".join(extra)})' if extra else head


def assign_runners(settings, lenses, weight):
    """Assign each lens name in `lenses` (in order) to its runner dict. `lens_runners` wins for its own lens without
    advancing the tier list; an ordered list in `weight_runners[weight]` cycles across the remaining lenses in order."""
    tier = settings['weight_runners'].get(weight)
    out = {}
    slot = 0
    for name in lenses:
        if name in settings['lens_runners']:
            out[name] = settings['lens_runners'][name]
        elif isinstance(tier, list):
            out[name] = tier[slot % len(tier)]
            slot += 1
        elif tier is not None:
            out[name] = tier
        else:
            out[name] = settings['runner']
    return out


def runner_text(settings, name, weight, runner=None):
    """A lens's runner as text: `runner` when already assigned, else its own (`lens_runners`), else its change's
    weight's (`weight_runners`, first entry when a list), else `runner`."""
    if runner is None:
        tier = settings['weight_runners'].get(weight)
        runner = (settings['lens_runners'].get(name)
                  or (tier[0] if isinstance(tier, list) else tier)
                  or settings['runner'])
    return format_runner(runner)


def plan(root, settings, cfg, note, changes, sides=None, lines=None):
    """The plan as text lines: which lenses, run by whom, with which question, for how many rounds."""
    out = ['review plan']
    if note:
        out.append(f'note: {note}')
    review = cfg.review if cfg else None
    if review is None:
        weight, lenses, why, prompts = 'normal', (FALLBACK_LENS,), 'no review rules', {}
    else:
        try:
            j = review_judge.judge(review, changes, settings['queue_config'], sides, lines)
        except review_judge.JudgeError as e:
            raise Problem(f'the gate cannot judge this change: {e}') from None
        weight, lenses, why = j.weight, j.lenses, j.text()
        prompts = {x.name: x.prompt for x in review.lenses}
        if review.mode == 'shadow':
            out.append('note: the review block is in shadow: the gate only reports these lenses; its required-lenses '
                       'input still decides')
        out += [f'note: {w}' for w in review.warnings]
    out.append(f'weight: {weight}')
    if not lenses:
        out.append('lenses: none (small change, issue #1966): CI only' if review is not None and j.small == ''
                   else 'lenses: none (light): CI only')
    else:
        how = ('independent: one new read-only agent each, no shared context, none sees another\'s report'
               if len(lenses) > 1 else 'one read-only agent')
        out.append(f'lenses: {", ".join(lenses)} ({how})')
        assigned = assign_runners(settings, lenses, weight)
        for n in lenses:
            prompt = prompts.get(n, 'the kit\'s built-in lens text (SKILL.md, "Lens prompt")')
            out.append(f'  {n}: prompt {prompt}; runner {runner_text(settings, n, weight, assigned[n])}')
    out.append(f'why: {why}')
    out.append(f'state question (word for word in every lens prompt, answered on a `state:` line): '
               f'{settings["state_question"].strip()}')
    rounds = f'lens rounds: at most {settings["lens_rounds"]}; after that the orchestrator checks each fix diff itself'
    if review is not None:
        rounds += f'; the gate caps rounds at {review.rounds.max} and asks for ' + (
            'no approach lens' if review.rounds.approach_at is None else
            f'the lens {review.rounds.approach_lens!r} from round {review.rounds.approach_at}')
        if settings['lens_rounds'] > review.rounds.max:
            out.append(f'note: lens_rounds {settings["lens_rounds"]} is above the gate\'s rounds.max '
                       f'{review.rounds.max}: the gate fails the head first')
    out.append(rounds)
    audit = {**settings, 'runner': settings['audit_runner'], 'lens_runners': {}, 'weight_runners': {}}
    out.append(f'stuck after the last lens round: one audit, {runner_text(audit, "", "")}'
               f' ("good enough to merge / what next")')
    out.append(f'minors: {MINORS[settings["minors"]]}')
    out.append(f'findings: {"judged by the gate" if review is not None and review.findings else "not judged by the gate"}'
               f'; state line: {"required by config, not enforced by the gate yet" if review is not None and review.state_line else "kit check only"}')
    return out


# --- one comment, as the gate reads it ---------------------------------------------------------------------------

# What counts as a `state:` line is the gate's rule; the kit's `check` requires one (the gate does not enforce it yet).
has_state_line = review_judge.has_state_line


def reader(override_prefix):
    return lens.Review((), override_prefix, 'OWNER', ('OWNER',), log=lambda *_: None)


def verdict(body, override_prefix, head=None):
    """How the gate reads one lens comment by a counted author, as a list of words (COMMENTS.md, "Verdicts")."""
    review = reader(override_prefix)
    post = {'body': body, 'authorAssociation': 'OWNER', 'includesCreatedEdit': False, 'createdAt': '1'}
    if review.override_sha(post):
        return ['override']
    kind = review.report_problem(post)[1]   # the gate's one rule for a comment that looks like a report (issue #865)
    if kind == lens.BROKEN:
        return ['reads nothing']
    if kind == lens.HELD:   # no lens marker, but an open finding: it blocks until deleted or `not a lens:`
        return ['reads nothing', 'no lens marker']
    if kind == lens.NOT_LENS:   # no lens marker and no open finding: no report, never a read or a block
        return ['not a lens', 'no lens marker']
    header = lens.lens_header(body)
    if not header:
        return ['not a lens']
    name, sha = header
    words = [f'lens {lens.lens_key(name)}']
    marker = review_judge.round_marker(name)
    if marker:
        words.append(f'round {marker}')
    if not lens.FULL_SHA.fullmatch(sha or ''):
        return words + ['short sha' if sha else 'no sha']
    words.append('read')
    if head and sha != head.lower():
        words.append('not this head')
    found, section = review_judge.read_findings(body)
    kinds = [k for k in review_judge.BLOCKING if any(kind == k for kind, _ in found)]
    words += kinds or (['clean'] if section else ['no findings section'])
    words.append('state' if has_state_line(body) else 'no state')
    return words


GOOD = {'read', 'clean', 'state'}


def check(body, override_prefix, head=None):
    """(exit code, text): 0 only for a read of the head (when given) with a findings section, no blocker or major, and a
    state line."""
    words = verdict(body, override_prefix, head)
    ok = GOOD <= set(words) and 'not this head' not in words
    return (0 if ok else 1), ', '.join(words) + ''.join(contradictions(body) if 'read' in words else [])


def contradictions(body):
    """A line of text for each blocker or major the gate reads (review_judge.read_findings) while another line of the
    report says there is none of that kind (review_judge.said_none): usually a recap of an earlier round written with
    the label (`(major 1) x is FIXED`), which the gate counts as an open finding."""
    none = review_judge.said_none(body)
    verdict_line = 'drop the NOT SAFE line, or name its blocker on a `blocker:` line'
    recap = 'recap an earlier round without the words blocker or major (`round 1, fixed: <what>`)'
    return [f'\ncontradiction: `{line}` reads as an open {kind} while `{none[kind]}` says there is none; '
            + (verdict_line if line.startswith(review_judge.NOT_SAFE_FINDING) else recap)
            for kind, line in review_judge.read_findings(body)[0] if kind in none]


def printable(text, out):
    """text as out can write it: a character its encoding lacks (a dash or emoji quoted from a report, on a latin-1 or
    ASCII stdout) as a backslash escape, not a UnicodeEncodeError."""
    enc = getattr(out, 'encoding', None) or 'utf-8'
    try:
        return text.encode(enc, 'backslashreplace').decode(enc)
    except LookupError:
        return text


# --- COMMENTS.md: every example reads as it says -----------------------------------------------------------------

DOC = os.path.join(KIT, 'COMMENTS.md')
PREFIX_RE = re.compile(r'The examples use the override prefix `([^`]+)`\.')
SAYS_RE = re.compile(r'The gate reads: `([^`]+)`\s*$')
OPEN_RE = re.compile(r'(`{3,}|~{3,})text\s*$')


def doc_examples(text):
    """(override prefix, [(line number, stated verdict, comment body)]); Problem when the doc's own shape is broken: an
    example fence with no stated verdict before it, a stated verdict with no example after it, no prefix line."""
    m = PREFIX_RE.search(text)
    if not m:
        raise Problem('COMMENTS.md does not say which override prefix its examples use')
    lines, out, i, said = text.splitlines(), [], 0, None
    while i < len(lines):
        s = SAYS_RE.match(lines[i])
        o = OPEN_RE.match(lines[i])
        if s:
            if said:
                raise Problem(f'COMMENTS.md line {said[0]}: a stated verdict with no example after it')
            said = (i + 1, s.group(1))
        elif o:
            if not said:
                raise Problem(f'COMMENTS.md line {i + 1}: an example with no `The gate reads:` line before it')
            fence, body, i = o.group(1), [], i + 1
            while i < len(lines) and lines[i].strip() != fence:
                body.append(lines[i])
                i += 1
            if i == len(lines):
                raise Problem(f'COMMENTS.md line {said[0]}: the example is never closed')
            out.append((said[0], said[1], '\n'.join(body)))
            said = None
        i += 1
    if said:
        raise Problem(f'COMMENTS.md line {said[0]}: a stated verdict with no example after it')
    return m.group(1), out


def doc_problems(text):
    """Every example of COMMENTS.md whose stated verdict is not what the gate's parser reads."""
    prefix, examples = doc_examples(text)
    if not examples:
        raise Problem('COMMENTS.md has no examples')
    out = []
    for line, said, body in examples:
        got = ', '.join(verdict(body, prefix))
        if got != said:
            out.append(f'COMMENTS.md line {line}: says `{said}`, the gate reads `{got}`')
    return out


# --- command line ------------------------------------------------------------------------------------------------

def _args(argv, flags, positional=0):
    opts, rest = {}, []
    it = iter(argv)
    for a in it:
        if a in flags:
            v = next(it, None)
            if v is None:
                raise Problem(f'{a} needs a value')
            opts[a] = v
        elif a.startswith('--') and a != '-':
            raise Problem(f'unknown option {a}')
        else:
            rest.append(a)
    if len(rest) > positional:
        raise Problem(f'unexpected argument {rest[positional]}')
    return opts, rest


def merge_command(argv, out):
    """`merge`: review_merge.merge (0 merged, 1 held). The kit settings (`--settings`, else the default file) are read
    at the base tip by review_merge, never from the working tree: a pull request's checkout cannot pick its config."""
    dry_run = '--dry-run' in argv
    pilot = '--daytime' in argv
    opts, _ = _args([a for a in argv if a not in ('--dry-run', '--daytime')],
                    ('--settings', '--repo', '--pr', '--head', '--required-lenses'))
    for need in ('--repo', '--pr'):
        if need not in opts:
            raise Problem(f'merge needs {need}')
    if not re.fullmatch(r'[1-9][0-9]{0,9}', opts['--pr']):
        raise Problem(f'--pr {opts["--pr"]!r} is not a pull request number')
    if os.path.dirname(os.path.abspath(__file__)) not in sys.path:   # python3 -I does not add the script's folder
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import review_merge   # imports the gate's head_gate too: only this command needs it
    return review_merge.merge(opts['--repo'], int(opts['--pr']), opts.get('--settings'),
                              opts.get('--required-lenses', ''), opts.get('--head'), dry_run,
                              out=lambda line: print(line, file=out), cache=review_merge.cache_path(opts['--repo']), pilot=pilot)


def main(argv, out=sys.stdout):
    if not argv or argv[0] not in ('plan', 'check', 'doc', 'merge'):
        print(__doc__.split('\n\n')[2], file=out)
        return 2
    cmd, argv = argv[0], argv[1:]
    if cmd == 'merge':
        return merge_command(argv, out)
    if cmd == 'doc':
        _, rest = _args(argv, (), 1)
        text = read_text(rest[0] if rest else DOC, 'the comment format doc')
        if text is None:
            raise Problem(f'{rest[0] if rest else DOC} does not exist')
        problems = doc_problems(text)
        for p in problems:
            print(p, file=out)
        if not problems:
            print(f'ok: every example reads as it says ({len(doc_examples(text)[1])} examples)', file=out)
        return 1 if problems else 0
    opts, rest = _args(argv, ('--root', '--settings', '--base', '--changes', '--head'), 1 if cmd == 'check' else 0)
    if cmd == 'plan' and ('--base' in opts) == ('--changes' in opts):
        raise Problem('plan needs exactly one of --base REF or --changes FILE (git diff --name-status -z -M output)')
    root = opts.get('--root', '.')
    settings, note = load_settings(root, opts.get('--settings'))
    base = commit_of(root, opts['--base']) if '--base' in opts else None
    cfg, cfg_note = load_queue_config(root, settings, base)
    others = other_settings(root) if cfg is None and note else []
    if others:
        cfg_note += (f'; {", ".join(others)} looks like kit settings under another name: if it is this project\'s, '
                     f'pass --settings {others[0]}')
    if cmd == 'check':
        if not rest:
            raise Problem('check needs the comment: a file, or - for stdin')
        if rest[0] == '-':
            body = sys.stdin.read()
        else:
            body = read_text(rest[0], 'the comment')
            if body is None:
                raise Problem(f'the comment file {rest[0]} does not exist')
        if cfg is None:
            print(f'note: {cfg_note}; override comments are not recognised', file=out)
        code, text = check(body, cfg.override_prefix if cfg else '\0', opts.get('--head'))
        print(printable(text, out), file=out)
        return code
    changes, sides, lines = changes_from(root, base, opts.get('--changes'), cfg.review if cfg else None)
    for line in plan(root, settings, cfg, '; '.join(x for x in (note, cfg_note) if x), changes, sides, lines):
        print(line, file=out)
    return 0


def run(argv, out=sys.stdout, err=sys.stderr):
    try:
        return main(argv, out)
    except Problem as e:
        print(f'review-kit: {e}', file=err)
        return 2


if __name__ == '__main__':
    sys.exit(run(sys.argv[1:]))
