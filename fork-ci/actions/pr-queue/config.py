"""The merge queue's project facts: one JSON file in the project's repository (README.md, "Config").

Strict on purpose: an unknown key (a typo such as `required_check`), a key written twice, a missing required key, an
empty `required_checks` or a value of the wrong type is an error, and the queue then touches no PR. A queue that read a
wrong list of required checks would update, wait for or pass over the wrong PRs, so there are no guessed defaults for
anything a project must decide; only timings have defaults.
"""
import json
import re
from dataclasses import dataclass, field

MERGE_METHODS = ('merge', 'squash', 'rebase')
# GitHub's CommentAuthorAssociation values a stranger cannot get: the repository's owner, a member of its organisation,
# an invited collaborator. Not CONTRIBUTOR, FIRST_TIME_CONTRIBUTOR, FIRST_TIMER or NONE, which anyone gets by commenting
# or by having a commit merged. MEMBER and COLLABORATOR say nothing about the permission (an organisation member may
# only read the repository): a project lists only the associations whose holders may all vouch for a head.
ASSOCIATIONS = ('OWNER', 'MEMBER', 'COLLABORATOR')


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    required_checks: frozenset
    merge_method: str
    bot_logins: tuple
    lens_author_associations: tuple
    override_prefix: str
    override_association: str
    ready_command: str
    push_command: str
    lens_format_doc: str
    head_check: str = None        # optional: without it there is no head gate (README.md, "Config")
    wait_seconds: int = 60
    poll_seconds: int = 5
    list_limit: int = 50
    update_when_base_was_red: bool = False
    head_check_app: int = None
    head_check_dispatch: str = None   # the gate caller's workflow file: the queue dispatches it with pr (rejudge)
    delete_branch: bool = False   # read and checked, never used: the queue deletes no branch (README.md, "Config")
    review: object = None         # review_config.ReviewRules, or None without the key (head_check judges by it)
    notify_command: tuple = ()    # argv the queue runs once per new notice (pr_queue.Queue.notify); () = none
    notify_timeout_seconds: int = 30
    priority_labels: tuple = ()   # label names, earliest first: their PRs are updated first (README.md, "Priority")
    label_run_checks: tuple = ()  # required checks only the ready label's run posts (README.md, "Config")
    ci_check: str = None          # the required check holding the CI result (review_kit.py merge); None: its default
    fast: object = None           # FastRules: the fast lane (fast_lane.py, README.md "Fast lane"), or None
    # The git blob id of the file this was read from (pr_queue.committed_config, head_check.tip_config), never a JSON
    # key: the head check names it in its run (CONFIG_NOTE), and the queue re-runs a check judged under another one.
    blob: str = field(default='', compare=False)

    def ready(self, n):
        """The command that re-arms PR n after a lens read, as the project writes it."""
        return self.ready_command.replace('{pr}', str(n))


DISPATCH = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.ya?ml')


def _text(v):
    return isinstance(v, str) and v.strip() == v and v != '' and '\n' not in v


def _associations(v):
    return isinstance(v, list) and v != [] and all(a in ASSOCIATIONS for a in v) and len(set(v)) == len(v)


def _no_duplicates(pairs):
    """json.loads keeps the last of a key written twice (say a merge-conflict fix left two `required_checks`): refuse."""
    keys = [k for k, _ in pairs]
    twice = sorted({k for k in keys if keys.count(k) > 1})
    if twice:
        raise ConfigError(f'key written twice: {", ".join(twice)}')
    return dict(pairs)


def _int(lo, hi):
    return lambda v: isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _notify_command(v):
    """An argv list, never a shell line: the queue appends GitHub's text (a check name, a base name) to it, and in a
    shell line that text could run. Its first item is a bare name (found on PATH) or an absolute path: a relative path
    would be found in the job's workspace, which the next checkout empties."""
    return (isinstance(v, list) and v != [] and all(isinstance(a, str) and '\0' not in a for a in v)
            and _text(v[0]) and (v[0].startswith('/') or '/' not in v[0]))


def _priority_labels(v):
    """Distinct label names as GitHub compares them (ignoring case), each at most GitHub's 50 characters."""
    return (isinstance(v, list) and all(_text(x) and len(x) <= 50 for x in v)
            and len({x.casefold() for x in v}) == len(v))


def _review(v):
    """The `review` block's own parser names its problems (a ConfigError); imported here, as it imports this module."""
    import review_config
    return review_config.parse_review(v, 'review') is not None


@dataclass(frozen=True)
class Unrelated:
    """fast.unrelated: the evidence that a red required check was not caused by the pull request (fast_lane.py)."""
    issue_label: str
    paths: dict = None            # {check: (glob, ...)}
    shared: tuple = ()            # a change to any of these can break every check: no `paths` evidence then
    base_red: bool = False
    never: frozenset = frozenset()


@dataclass(frozen=True)
class FastRules:
    ready: str = 'auto-merge'     # 'auto-merge', 'label:<name>' or 'open'
    hold_labels: tuple = ()
    authors: tuple = ()           # () = every author
    unrelated: object = None      # Unrelated, or None: no owner bypass, a red required check always waits
    workflows: dict = None        # {check: workflow file path}: only that workflow's runs of the check count


FAST_KEYS = {'ready', 'hold_labels', 'authors', 'unrelated', 'workflows'}
WORKFLOW_PATH = re.compile(r'\.github/workflows/[\w.-]+\.ya?ml')
UNRELATED_KEYS = {'issue_label', 'paths', 'shared', 'base_red', 'never'}


def _names(v):
    return isinstance(v, list) and all(map(_text, v)) and len(set(v)) == len(v)


def _fast(v):
    """The `fast` block (README.md, "Fast lane"); a ConfigError names what is wrong in it."""
    bad = []
    if not isinstance(v, dict):
        raise ConfigError('fast must be a JSON object (README.md, "Fast lane")')
    bad += [f'fast: unknown key {k!r} (known: {", ".join(sorted(FAST_KEYS))})' for k in v if k not in FAST_KEYS]
    ready = v.get('ready', 'auto-merge')
    if not (ready in ('auto-merge', 'open') or (isinstance(ready, str) and ready.startswith('label:')
                                                 and _text(ready[6:]) and len(ready) <= 56)):
        bad.append(f'fast.ready is {json.dumps(ready)[:60]}: must be "auto-merge", "open" or "label:<name>"')
    for key in ('hold_labels', 'authors'):
        if key in v and not (_names(v[key]) and all(len(x) <= 50 for x in v[key])):
            bad.append(f'fast.{key} must be a list of distinct names')
    w = v.get('workflows', {})
    if not (isinstance(w, dict) and all(_text(k) and isinstance(f, str) and WORKFLOW_PATH.fullmatch(f)
                                        for k, f in w.items())):
        bad.append('fast.workflows must map check names to workflow file paths (".github/workflows/<file>.yml")')
    u = v.get('unrelated')
    if u is not None:
        if not isinstance(u, dict):
            bad.append('fast.unrelated must be a JSON object')
        else:
            bad += [f'fast.unrelated: unknown key {k!r} (known: {", ".join(sorted(UNRELATED_KEYS))})'
                    for k in u if k not in UNRELATED_KEYS]
            if not (_text(u.get('issue_label')) and len(u.get('issue_label')) <= 50):
                bad.append('fast.unrelated.issue_label is missing: the label of the follow-up issues (at most 50 '
                           'characters)')
            if 'never' in u and not _names(u['never']):
                bad.append('fast.unrelated.never must be a list of distinct check names')
            if 'shared' in u and not _names(u['shared']):
                bad.append('fast.unrelated.shared must be a list of distinct globs')
            if u.get('paths') and 'shared' not in u:   # the project says what can break every check (its workflows)
                bad.append('fast.unrelated.shared is missing: with paths, the globs a change to which can break every '
                           'check (the workflow files at least; [] only when nothing can)')
            if 'base_red' in u and not isinstance(u['base_red'], bool):
                bad.append('fast.unrelated.base_red must be true or false')
            paths = u.get('paths', {})
            if not (isinstance(paths, dict) and all(_text(k) and _names(g) and g != [] for k, g in paths.items())):
                bad.append('fast.unrelated.paths must map check names to non-empty lists of distinct globs')
            if not bad:   # a glob that matches nothing would make its check "untouched" by every change
                import review_config
                for g in [g for gs in paths.values() for g in gs] + list(u.get('shared', ())):
                    why = review_config.glob_problem(g)
                    if why:
                        bad.append(f'fast.unrelated glob {g!r}: {why}')
    if not bad and ready == 'open' and not v.get('authors'):
        bad.append('fast.ready "open" with no authors: anyone\'s pull request would merge once its checks pass (name '
                   'the authors, or arm with auto-merge or a label)')
    if bad:
        raise ConfigError('; '.join(bad))
    return True


def _fast_rules(v):
    u = v.get('unrelated')
    if u is not None:
        u = Unrelated(issue_label=u['issue_label'], paths={k: tuple(g) for k, g in u.get('paths', {}).items()},
                      shared=tuple(u.get('shared', ())),
                      base_red=u.get('base_red', False), never=frozenset(u.get('never', ())))
    return FastRules(ready=v.get('ready', 'auto-merge'), hold_labels=tuple(v.get('hold_labels', ())),
                     authors=tuple(v.get('authors', ())), unrelated=u, workflows=dict(v.get('workflows', {})))


# key: (required, check, what a valid value is)
KEYS = {
    'required_checks': (True, lambda v: isinstance(v, list) and v != [] and all(map(_text, v)) and len(set(v)) == len(v),
                        'a non-empty list of distinct check names (exactly the branch ruleset\'s required checks)'),
    'merge_method': (True, lambda v: v in MERGE_METHODS, f'one of {", ".join(MERGE_METHODS)}'),
    'delete_branch': (False, lambda v: isinstance(v, bool), 'true or false (no longer used: the queue deletes no '
                      'branch; the repository\'s "Automatically delete head branches" setting does)'),
    'bot_logins': (True, lambda v: isinstance(v, list) and all(map(_text, v)),
                   'a list of logins whose comments never count as a lens (may be empty; list every bot: gh drops `[bot]`)'),
    'lens_author_associations': (True, _associations, f'a non-empty list of distinct author associations from '
                                 f'{", ".join(ASSOCIATIONS)}: only their comments count as lens comments'),
    'override': (True, lambda v: isinstance(v, dict) and set(v) == {'prefix', 'author_association'}
                 and _text(v['prefix']) and v['author_association'] in ASSOCIATIONS,
                 f'{{"prefix": "<text before the sha>", "author_association": one of {", ".join(ASSOCIATIONS)}}}'),
    'ready_command': (True, lambda v: _text(v) and '{pr}' in v, 'the re-arm command with {pr} for the PR number'),
    'push_command': (True, _text, 'the command that pushes a fixed branch'),
    'lens_format_doc': (True, _text, 'where the project documents its lens comments'),
    'head_check': (False, _text, 'the required check that fails a head no lens read (without one there is no head '
                   'gate: a push to an armed PR that is already up to date merges unread)'),
    'wait_seconds': (False, _int(5, 600), 'whole seconds, 5-600'),
    'poll_seconds': (False, _int(1, 60), 'whole seconds, 1-60'),
    'list_limit': (False, _int(1, 100), 'how many open PRs the queue reads, 1-100'),
    'update_when_base_was_red': (False, lambda v: isinstance(v, bool),
                                 'true only when every required check\'s job runs the tested-base action, else false'),
    'head_check_app': (False, _int(1, 2 ** 53),
                       'the id of the GitHub App that alone posts head_check (the head gate): the queue then counts '
                       'only that App\'s check runs of that name'),
    'head_check_dispatch': (False, lambda v: isinstance(v, str) and bool(DISPATCH.fullmatch(v)),
                            'the file name of the head gate\'s caller workflow in .github/workflows (say '
                            '"head-gate.yml"), whose workflow_dispatch input `pr` it passes to the gate: the queue '
                            'dispatches it to judge a head again under a changed config (README.md, "Config changes")'),
    'review': (False, _review, 'the review rules block (README.md, "Review rules")'),
    'notify_command': (False, _notify_command,
                       'a non-empty list: the command and its first arguments (argv, no shell), the command a bare '
                       'name on PATH or an absolute path; the queue appends repo, PR, head, kind, reason and link '
                       '(README.md, "Notify")'),
    'notify_timeout_seconds': (False, _int(1, 300), 'whole seconds, 1-300: how long notify_command may run'),
    'priority_labels': (False, _priority_labels,
                        'a list of distinct label names (ignoring case, at most 50 characters each), earliest first: '
                        'an armed PR carrying an earlier one is updated first (README.md, "Priority")'),
    'label_run_checks': (False, lambda v: isinstance(v, list) and all(map(_text, v)) and len(set(v)) == len(v),
                         'a list of distinct check names from required_checks, never head_check: the required checks '
                         'only the run the ready label starts posts (README.md, "Config")'),
    'fast': (False, _fast, 'the fast lane block (README.md, "Fast lane")'),
    'ci_check': (False, _text, 'the required check holding the project\'s CI result, which `review_kit.py merge` '
                 'reads itself (one of required_checks, never head_check)'),
}


def parse(text, where='config'):
    """A Config from the JSON text (str, or bytes that must be UTF-8), or ConfigError naming every problem at once."""
    if isinstance(text, bytes):
        try:
            text = text.decode('utf-8')
        except UnicodeDecodeError as e:   # a ValueError, but not JSON's: say what it is, never crash on it
            raise ConfigError(f'{where}: not UTF-8 text ({e.reason} at byte {e.start}): commit the config as UTF-8 '
                              'JSON') from None
    try:
        raw = json.loads(text, object_pairs_hook=_no_duplicates)
    except ConfigError as e:
        raise ConfigError(f'{where}: {e}') from None
    except ValueError as e:
        raise ConfigError(f'{where}: not JSON: {e}') from None
    if not isinstance(raw, dict):
        raise ConfigError(f'{where}: must be a JSON object')
    problems = [f'unknown key {k!r} (known: {", ".join(KEYS)})' for k in raw if k not in KEYS]
    for key, (required, ok, what) in KEYS.items():
        if key not in raw:
            if required:
                problems.append(f'{key} is missing: {what}')
        else:
            try:
                good = ok(raw[key])
            except ConfigError as e:   # a block with its own parser (review) names its own problems
                problems.append(str(e))
                continue
            if not good:
                problems.append(f'{key} is {json.dumps(raw[key])[:80]}: must be {what}')
    if not problems and 'head_check' in raw and raw['head_check'] not in raw['required_checks']:
        problems.append(f'head_check {raw["head_check"]!r} is not one of required_checks')
    u = (raw.get('fast') or {}).get('unrelated') if isinstance(raw.get('fast'), dict) else None
    if not problems and isinstance(u, dict):
        named = set(u.get('never', ())) | set(u.get('paths', {}))
        if named - set(raw['required_checks']):   # a typo would quietly drop the guard (never) or the evidence
            problems.append('fast.unrelated names a check that is not one of required_checks: '
                            + ', '.join(sorted(named - set(raw['required_checks']))))
        elif raw.get('head_check') in set(u.get('paths', {})):
            problems.append('fast.unrelated.paths maps head_check: the lens gate is never bypassed')
    w = (raw.get('fast') or {}).get('workflows') if isinstance(raw.get('fast'), dict) else None
    if not problems and isinstance(w, dict) and set(w) - set(raw['required_checks']):
        problems.append('fast.workflows names a check that is not one of required_checks: '
                        + ', '.join(sorted(set(w) - set(raw['required_checks']))))
    if not problems and 'head_check_app' in raw and 'head_check' not in raw:
        problems.append('head_check_app without head_check: there is no check for the App to post')
    if not problems and 'head_check_dispatch' in raw and 'head_check_app' not in raw:
        problems.append('head_check_dispatch without head_check_app: only the head gate is dispatched')
    if not problems and set(raw.get('label_run_checks', ())) - (set(raw['required_checks']) - {raw.get('head_check')}):
        problems.append('label_run_checks names a check that is not one of required_checks, or head_check')
    if not problems and 'ci_check' in raw and (raw['ci_check'] not in raw['required_checks']
                                               or raw['ci_check'] == raw.get('head_check')):
        problems.append(f'ci_check {raw["ci_check"]!r} is not one of required_checks, or is head_check')
    if not problems and raw.get('poll_seconds', 5) > raw.get('wait_seconds', 60):
        problems.append('poll_seconds is longer than wait_seconds')
    if not problems and 'notify_timeout_seconds' in raw and 'notify_command' not in raw:
        problems.append('notify_timeout_seconds without notify_command: there is no command to time')
    if problems:
        raise ConfigError(f'{where}: ' + '; '.join(problems))
    override = raw.pop('override')
    if 'review' in raw:
        import review_config
        raw['review'] = review_config.parse_review(raw['review'], 'review')
    if 'notify_command' in raw:
        raw['notify_command'] = tuple(raw['notify_command'])
    if 'priority_labels' in raw:
        raw['priority_labels'] = tuple(raw['priority_labels'])
    if 'label_run_checks' in raw:
        raw['label_run_checks'] = tuple(raw['label_run_checks'])
    if 'fast' in raw:
        raw['fast'] = _fast_rules(raw['fast'])
    return Config(required_checks=frozenset(raw.pop('required_checks')), bot_logins=tuple(raw.pop('bot_logins')),
                  lens_author_associations=tuple(raw.pop('lens_author_associations')),
                  override_prefix=override['prefix'], override_association=override['author_association'], **raw)

