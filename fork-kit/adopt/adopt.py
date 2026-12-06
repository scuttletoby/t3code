"""adopt: set a repository up for the fork kit from one template (#850). Apply repository settings from a checked template.

  github show   print a repository's GitHub setup (its own rulesets, the Actions settings, the Actions secret
                names) in the template's form: the list to trim into a template, each secret with an empty "why"
                to fill in (check refuses an empty one: every secret must say why it is there).
  github plan   compare a checked template with the repository and print what differs, numbered. Writes nothing.
                Exit 0 when nothing differs, 2 when something does, 1 when the command line, the template or a read
                is refused.
  github check  check a template and print a summary (no GitHub access).

A template with "labels": true also wants the fork kit's general label set (fork-kit/labels/general.json, the one list
fork CI and the label tools read): plan names each label to create; a label the repository has is kept, and its colour,
description and name's case change only with --update-labels.

GitHub only, through `gh api` with the caller's token (reading rulesets, Actions settings and secret names needs
admin on the repository). Python standard library only. Usage: README.md next to this file.
"""
import argparse, difflib, functools, importlib.util, json, re, subprocess, sys, urllib.parse
from pathlib import Path

REPOSITORY = re.compile(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+')
SECRET_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
TOP_KEYS = ('rulesets', 'actions', 'secrets', 'labels')
RULESET_KEYS = ('name', 'target', 'enforcement', 'conditions', 'rules', 'bypass_actors')
TARGETS = ('branch', 'tag')
ENFORCEMENTS = ('active', 'evaluate', 'disabled')
# GitHub's rule types for a repository ruleset (REST API, "Create a repository ruleset"). The last four guard what a
# push may hold and belong to push rulesets, which adopt does not handle yet.
RULE_TYPES = ('creation', 'update', 'deletion', 'required_linear_history', 'merge_queue', 'required_deployments',
              'required_signatures', 'pull_request', 'required_status_checks', 'non_fast_forward',
              'commit_message_pattern', 'commit_author_email_pattern', 'committer_email_pattern',
              'branch_name_pattern', 'tag_name_pattern', 'workflows', 'code_scanning', 'code_quality',
              'code_coverage', 'copilot_code_review', 'license_compliance_scanning')
PUSH_RULE_TYPES = ('file_path_restriction', 'max_file_path_length', 'file_extension_restriction', 'max_file_size')
# Rule parameters that weaken the rule when set and that GitHub lets a ruleset leave out: a template that leaves one
# out wants the strong value, so it is compared like a named one (and GitHub leaving it out reads as that value).
STRONG_DEFAULTS = {'required_status_checks': {'do_not_enforce_on_create': False},
                   'workflows': {'do_not_enforce_on_create': False}}
# Rule parameters a template must name: left out, any value would match, including one that weakens the rule (no
# approval needed).
NAMED_PARAMETERS = {'pull_request': ('required_approving_review_count',)}
# What a bypass actor must name: left out, it would match any actor (who) or any mode (always or pull_request).
BYPASS_ACTOR_KEYS = ('actor_id', 'actor_type', 'bypass_mode')
# The Actions settings a template may name: key -> (allowed values, the endpoint under repos/<repo>/ that holds it).
ACTIONS = {
    'enabled': ((True, False), 'actions/permissions'),
    'allowed_actions': (('all', 'local_only', 'selected'), 'actions/permissions'),
    'default_workflow_permissions': (('read', 'write'), 'actions/permissions/workflow'),
    'can_approve_pull_request_reviews': ((True, False), 'actions/permissions/workflow'),
}


class TemplateError(Exception):
    pass


class ReadError(Exception):
    pass


# The template.

def _keys(where, raw, allowed, required=()):
    if not isinstance(raw, dict):
        raise TemplateError(f'{where}: must be an object')
    unknown = [k for k in raw if k not in allowed]
    if unknown:
        raise TemplateError(f'{where}: unknown key {unknown[0]!r} (known: {", ".join(allowed)})')
    missing = [k for k in required if k not in raw]
    if missing:
        raise TemplateError(f'{where}: missing {missing[0]!r}')


def _strings(where, raw, empty_ok):
    if not isinstance(raw, list) or not all(isinstance(x, str) and x for x in raw):
        raise TemplateError(f'{where}: must be a list of non-empty strings')
    if not raw and not empty_ok:
        raise TemplateError(f'{where}: must name at least one')
    return list(raw)


def _ruleset(where, raw):
    _keys(where, raw, RULESET_KEYS, ('name', 'target', 'conditions', 'rules'))
    name = raw['name']
    if not isinstance(name, str) or not name.strip():
        raise TemplateError(f'{where}: "name" must be a non-empty string')
    where = f'ruleset "{name}"'
    if raw['target'] == 'push':
        raise TemplateError(f'{where}: push rulesets are not handled yet (only branch and tag rulesets)')
    if raw['target'] not in TARGETS:
        raise TemplateError(f'{where}: "target" must be one of {", ".join(TARGETS)}')
    enforcement = raw.get('enforcement', 'active')
    if enforcement not in ENFORCEMENTS:
        raise TemplateError(f'{where}: "enforcement" must be one of {", ".join(ENFORCEMENTS)}')
    _keys(f'{where} conditions', raw['conditions'], ('ref_name',), ('ref_name',))
    ref = raw['conditions']['ref_name']
    _keys(f'{where} conditions.ref_name', ref, ('include', 'exclude'), ('include',))
    include = _strings(f'{where} conditions.ref_name.include', ref['include'], empty_ok=True)   # GitHub allows []
    exclude = _strings(f'{where} conditions.ref_name.exclude', ref.get('exclude', []), empty_ok=True)
    if not isinstance(raw['rules'], list) or not raw['rules']:
        raise TemplateError(f'{where}: "rules" must be a non-empty list')
    rules, seen = [], set()
    for i, rule in enumerate(raw['rules']):
        _keys(f'{where} rules[{i}]', rule, ('type', 'parameters'), ('type',))
        if not isinstance(rule['type'], str) or not rule['type']:
            raise TemplateError(f'{where} rules[{i}]: "type" must be a non-empty string')
        if rule['type'] in PUSH_RULE_TYPES:
            raise TemplateError(f'{where}: rule {rule["type"]} is for push rulesets, which adopt does not handle yet')
        if rule['type'] not in RULE_TYPES:
            near = difflib.get_close_matches(rule['type'], RULE_TYPES, n=1)
            raise TemplateError(f'{where} rules[{i}]: unknown rule type {rule["type"]!r}'
                                + (f' (did you mean {near[0]}?' if near else ' (')
                                + f' GitHub\'s: {", ".join(RULE_TYPES)})')
        if rule['type'] in seen:
            raise TemplateError(f'{where}: rule {rule["type"]} is named twice')
        seen.add(rule['type'])
        if 'parameters' in rule and not isinstance(rule['parameters'], dict):
            raise TemplateError(f'{where} rule {rule["type"]}: "parameters" must be an object')
        unnamed = [k for k in NAMED_PARAMETERS.get(rule['type'], ()) if k not in rule.get('parameters', {})]
        if unnamed:
            raise TemplateError(f'{where} rule {rule["type"]}: "parameters" must name {unnamed[0]}')
        rules.append({'type': rule['type'], **({'parameters': rule['parameters']} if 'parameters' in rule else {})})
    out = {'name': name, 'target': raw['target'], 'enforcement': enforcement,
           'conditions': {'ref_name': {'include': include, 'exclude': exclude}}, 'rules': rules}
    actors = raw.get('bypass_actors', [])   # left out: nobody may bypass (GitHub's own default)
    if not isinstance(actors, list) or not all(isinstance(a, dict) for a in actors):
        raise TemplateError(f'{where}: "bypass_actors" must be a list of objects')
    for i, actor in enumerate(actors):
        _keys(f'{where} bypass_actors[{i}]', actor, BYPASS_ACTOR_KEYS, BYPASS_ACTOR_KEYS)
        if actor['actor_id'] is not None and type(actor['actor_id']) is not int:
            raise TemplateError(f'{where} bypass_actors[{i}]: "actor_id" must be a number or null')
        for key in ('actor_type', 'bypass_mode'):
            if not isinstance(actor[key], str) or not actor[key]:
                raise TemplateError(f'{where} bypass_actors[{i}]: "{key}" must be a non-empty string')
    out['bypass_actors'] = actors
    return out


def parse_template(raw):
    _keys('template', raw, TOP_KEYS)
    template = {'rulesets': [], 'actions': {}, 'secrets': [], 'labels': raw.get('labels', False)}
    if type(template['labels']) is not bool:
        raise TemplateError('template: "labels" must be true (the fork kit\'s general label set) or false')
    rulesets = raw.get('rulesets', [])
    if not isinstance(rulesets, list):
        raise TemplateError('template: "rulesets" must be a list')
    for i, item in enumerate(rulesets):
        ruleset = _ruleset(f'rulesets[{i}]', item)
        if any(r['name'] == ruleset['name'] for r in template['rulesets']):
            raise TemplateError(f'ruleset "{ruleset["name"]}" is named twice')
        template['rulesets'].append(ruleset)
    actions = raw.get('actions', {})
    _keys('actions', actions, tuple(ACTIONS))
    for key, value in actions.items():
        allowed = ACTIONS[key][0]
        if not any(value is a or (type(value) is type(a) and value == a) for a in allowed):
            raise TemplateError(f'actions.{key}: must be one of {", ".join(json.dumps(a) for a in allowed)}')
    template['actions'] = dict(actions)
    secrets = raw.get('secrets', [])
    if not isinstance(secrets, list):
        raise TemplateError('template: "secrets" must be a list')
    for i, secret in enumerate(secrets):
        _keys(f'secrets[{i}]', secret, ('name', 'why'), ('name', 'why'))
        name, why = secret['name'], secret['why']
        if not isinstance(name, str) or not SECRET_NAME.fullmatch(name):
            raise TemplateError(f'secrets[{i}]: name {name!r} is not a secret name (letters, digits, _)')
        if not isinstance(why, str) or not why.strip():
            raise TemplateError(f'secret {name}: "why" is empty (say what needs it, or drop the secret)')
        if any(s['name'].upper() == name.upper() for s in template['secrets']):
            raise TemplateError(f'secret {name} is named twice (GitHub does not tell case apart)')
        template['secrets'].append({'name': name, 'why': why.strip()})
    return template


def unique_keys(pairs):
    unique = {}
    for key, value in pairs:
        if key in unique:
            raise ValueError(f'key {key!r} is named twice')
        unique[key] = value
    return unique


def load_template(path):
    try:
        with open(path, encoding='utf-8') as f:
            text = f.read()
    except OSError as e:
        raise TemplateError(f'template {path}: cannot read it ({e.strerror or e})')
    if not text.strip():
        raise TemplateError(f'template {path}: the file is empty')
    try:
        raw = json.loads(text, object_pairs_hook=unique_keys)
    except ValueError as e:
        raise TemplateError(f'template {path}: not JSON ({e})')
    return parse_template(raw)


# Reading the repository.

def gh_run(*args, input=None):
    try:
        return subprocess.run(['gh', *args], text=True, capture_output=True, input=input)
    except FileNotFoundError:
        raise ReadError('gh (the GitHub CLI) is not on PATH: install it from https://cli.github.com and sign in'
                        ' with gh auth login')


def _api(gh, path, paginate=False, jq=None):
    args = ['api'] + (['--paginate'] if paginate else []) + [path] + (['--jq', jq] if jq else [])
    r = gh(*args)
    if r.returncode:
        raise ReadError(f'reading {path} was refused: {(r.stderr or "").strip()[:300] or "no message"}'
                        ' (reading rulesets, Actions settings and secret names needs admin on the repository)')
    try:
        if jq:
            return [json.loads(line) for line in r.stdout.splitlines() if line.strip()]
        return json.loads(r.stdout)
    except ValueError:
        raise ReadError(f'reading {path}: gh did not print JSON')


def _repo_ruleset(raw):
    ref = ((raw.get('conditions') or {}).get('ref_name') or {})
    out = {'name': raw.get('name', ''), 'target': raw.get('target', ''), 'enforcement': raw.get('enforcement', ''),
           'conditions': {'ref_name': {'include': list(ref.get('include') or []),
                                       'exclude': list(ref.get('exclude') or [])}},
           'rules': [{'type': r.get('type', ''), **({'parameters': r['parameters']} if r.get('parameters') else {})}
                     for r in raw.get('rules') or []]}
    if raw.get('target') in TARGETS:
        # GitHub returns bypass_actors only to a caller with write access to the ruleset: without them, who may
        # bypass is unknown, and guessing "nobody" would hide a weakened rule.
        if not isinstance(raw.get('bypass_actors'), list):
            raise ReadError(f'ruleset "{out["name"]}": GitHub did not say who may bypass it (it lists'
                            ' bypass_actors only for a caller with write access to the ruleset)')
        out['bypass_actors'] = raw['bypass_actors']
    return out


@functools.cache
def labels_kit():
    """fork-kit/labels/labels.py, the one place the general label set is read and compared."""
    path = Path(__file__).resolve().parents[1] / 'labels' / 'labels.py'
    spec = importlib.util.spec_from_file_location('fork_kit_labels', path)
    kit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kit)
    return kit


def general_labels():
    kit = labels_kit()
    try:
        return kit.load_general()[0]
    except kit.ConfigError as e:
        raise TemplateError(f'the fork kit\'s label set: {e}') from None


def read_repo(gh, repo, labels=True):
    """The repository's own rulesets (not an organisation's), its Actions settings and its Actions secret names, and
    with `labels` its labels. Every read must succeed: a refused one stops the run, nothing is guessed."""
    ids = _api(gh, f'repos/{repo}/rulesets?includes_parents=false&per_page=100', paginate=True, jq='.[] | .id')
    if any(type(rid) is not int or rid <= 0 for rid in ids) or len(set(ids)) != len(ids):
        raise ReadError('GitHub returned invalid or duplicate ruleset IDs')
    rulesets = [_repo_ruleset(_api(gh, f'repos/{repo}/rulesets/{i}')) for i in ids]
    actions, action_settings = {}, {}
    for endpoint in dict.fromkeys(e for _, e in ACTIONS.values()):
        values = _api(gh, f'repos/{repo}/{endpoint}')
        action_settings[endpoint] = values
        actions.update({k: values.get(k) for k, (_, e) in ACTIONS.items() if e == endpoint})
    secrets = _api(gh, f'repos/{repo}/actions/secrets?per_page=100', paginate=True, jq='.secrets[] | .name | @json')
    have_labels = (_api(gh, f'repos/{repo}/labels?per_page=100', paginate=True,
                        jq='.[] | {name, color, description: (.description // "")} | @json') if labels else None)
    return {'rulesets': rulesets, 'rule_ids': ids, 'actions': actions,
            'action_settings': action_settings, 'secrets': sorted(secrets), 'labels': have_labels}


def show(repo_state):
    """(template, notes): the repository in the template's form, to trim into a template, and a note for each
    ruleset left out because a template cannot hold it yet (push rulesets), so check takes the output."""
    rulesets = [r for r in repo_state['rulesets'] if r['target'] in TARGETS]
    notes = [f'ruleset "{r["name"]}" left out: {r["target"] or "untargeted"} rulesets are not handled yet'
             ' (plan lists it as left alone)' for r in repo_state['rulesets'] if r['target'] not in TARGETS]
    return {'rulesets': rulesets,
            'actions': {k: v for k, v in repo_state['actions'].items() if v is not None},   # not set: not shown
            'secrets': [{'name': n, 'why': ''} for n in repo_state['secrets']]}, notes


# The plan.

def matches(want, have):
    """`want` (from the template) holds for `have` (from GitHub): an object's named keys match (keys GitHub adds are
    not differences), a list has the same length and each item matches a different one (order does not count), any
    other value is equal."""
    if isinstance(want, dict):
        return isinstance(have, dict) and all(k in have and matches(v, have[k]) for k, v in want.items())
    if isinstance(want, list):
        if not isinstance(have, list) or len(want) != len(have):
            return False
        rest = list(have)
        for w in want:
            hit = next((i for i, h in enumerate(rest) if matches(w, h)), None)
            if hit is None:
                return False
            rest.pop(hit)
        return True
    return type(want) is type(have) and want == have


def _short(value):
    return json.dumps(value, separators=(',', ':'), sort_keys=True)


def _ruleset_summary(r):
    ref = r['conditions']['ref_name']
    return (f'{r["target"]}, {r["enforcement"]}, include {", ".join(ref["include"]) or "(none)"}'
            + (f', exclude {", ".join(ref["exclude"])}' if ref['exclude'] else '')
            + f'; rules {", ".join(x["type"] for x in r["rules"])}')


def _ruleset_changes(want, have):
    name, out = want['name'], []
    for key in ('target', 'enforcement'):
        if want[key] != have[key]:
            out.append(f'ruleset "{name}": {key} {have[key] or "(none)"} -> {want[key]}')
    for key in ('include', 'exclude'):
        w, h = want['conditions']['ref_name'][key], have['conditions']['ref_name'][key]
        if sorted(w) != sorted(h):
            out.append(f'ruleset "{name}": {key} {", ".join(h) or "(none)"} -> {", ".join(w) or "(none)"}')
    have_rules = {r['type']: r for r in have['rules']}
    for rule in want['rules']:
        got = have_rules.get(rule['type'])
        if got is None:
            out.append(f'ruleset "{name}": add rule {rule["type"]}'
                       + (f' {_short(rule["parameters"])}' if rule.get('parameters') else ''))
            continue
        strong = STRONG_DEFAULTS.get(rule['type'], {})
        params = {**strong, **(got.get('parameters') or {})}
        for key, value in {**strong, **(rule.get('parameters') or {})}.items():
            if key not in params or not matches(value, params[key]):
                out.append(f'ruleset "{name}": rule {rule["type"]} {key} '
                           f'{_short(params[key]) if key in params else "(none)"} -> {_short(value)}')
    wanted = {r['type'] for r in want['rules']}
    out += [f'ruleset "{name}": remove rule {r["type"]}' for r in have['rules'] if r['type'] not in wanted]
    if not matches(want['bypass_actors'], have.get('bypass_actors') or []):
        out.append(f'ruleset "{name}": bypass_actors {_short(have.get("bypass_actors") or [])} '
                   f'-> {_short(want["bypass_actors"])}')
    return out


def label_plan(template, repo_state, update_labels):
    """(creates, updates, kept, unknown) for the template's labels: the general set's labels the repository lacks,
    the ones that differ (colour, description or the name's case) split by --update-labels into updates and kept, and
    the count of the repository's labels the set does not know (never touched)."""
    if not template['labels']:
        return [], [], [], 0
    creates, differ, unknown = labels_kit().plan_sync(repo_state['labels'], general_labels())
    return creates, (differ if update_labels else []), ([] if update_labels else differ), len(unknown)


def _label_difference(old, new):
    what = [f'name {old["name"]} -> {new["name"]}'] if old['name'] != new['name'] else []
    if old['color'].lower() != new['color'].lower():
        what.append(f'colour #{old["color"]} -> #{new["color"]}')
    if (old['description'] or '') != new['description']:
        what.append(f'description {_short(old["description"] or "")} -> {_short(new["description"])}')
    return '; '.join(what)


def plan(template, repo_state, update_labels=False):
    """(changes, left alone): what makes the repository match the template, and what it has that the template does
    not name (left alone, not a change: dropping it is a person's decision)."""
    changes, left = [], []
    have = {r['name']: r for r in repo_state['rulesets']}
    for want in template['rulesets']:
        if want['name'] not in have:
            changes.append(f'ruleset "{want["name"]}": create ({_ruleset_summary(want)})')
        else:
            changes += _ruleset_changes(want, have[want['name']])
    named = {r['name'] for r in template['rulesets']}
    left += [f'ruleset "{r["name"]}"' for r in repo_state['rulesets'] if r['name'] not in named]
    for key, value in template['actions'].items():
        got = repo_state['actions'].get(key)
        if not matches(value, got):
            changes.append(f'Actions {key}: {_short(got) if got is not None else "(none)"} -> {_short(value)}')
    have_secrets = {s.upper() for s in repo_state['secrets']}
    for secret in template['secrets']:
        if secret['name'].upper() not in have_secrets:
            changes.append(f'secret {secret["name"]}: add it by hand (Settings > Secrets and variables > Actions):'
                           f' {secret["why"]}')
    wanted = {s['name'].upper() for s in template['secrets']}
    left += [f'secret {s}' for s in repo_state['secrets'] if s.upper() not in wanted]
    creates, updates, kept, unknown = label_plan(template, repo_state, update_labels)
    changes += [f'label "{l["name"]}": create (#{l["color"]}, {_short(l["description"])})' for l in creates]
    changes += [f'label "{new["name"]}": {_label_difference(old, new)}' for old, new in updates]
    left += [f'label "{old["name"]}" ({_label_difference(old, new)}; --update-labels changes it)'
             for old, new in kept]
    left += [f'{unknown} label{"s" if unknown != 1 else ""} not in the fork\'s set'] if unknown else []
    return changes, left


def _with_defaults(want, current):
    """Overlay named parameters while keeping an existing check's integration and other unnamed fields."""
    if isinstance(want, dict) and isinstance(current, dict):
        return {**current, **{key: _with_defaults(value, current.get(key)) for key, value in want.items()}}
    if isinstance(want, list) and isinstance(current, list):
        remaining = list(current)
        result = []
        for item in want:
            index = next((i for i, old in enumerate(remaining) if matches(item, old)), None)
            result.append(item if index is None else _with_defaults(item, remaining.pop(index)))
        return result
    return want


def _desired_ruleset(want, current):
    old_rules = {rule['type']: rule for rule in current['rules']} if current else {}
    rules = []
    for rule in want['rules']:
        kind = rule['type']
        old = old_rules.get(kind, {}).get('parameters', {})
        params = _with_defaults({**STRONG_DEFAULTS.get(kind, {}), **rule.get('parameters', {})}, old)
        rules.append({'type': kind, **({'parameters': params} if params else {})})
    return {**want, 'rules': rules}


def write_plan(template, state, update_labels=False):
    """Validate the entire mutation plan before writing anything. Paths are relative to repos/<repo>."""
    writes = []
    for wanted in template['rulesets']:
        name = wanted['name']
        same = [(rid, rule) for rid, rule in zip(state['rule_ids'], state['rulesets']) if rule['name'] == name]
        if len(same) > 1:
            raise ReadError(f'ruleset "{name}": several rulesets have this name. Rename the duplicate first.')
        if not same:
            writes.append(('POST', 'rulesets', _desired_ruleset(wanted, None)))
            continue
        rid, current = same[0]
        if current['target'] != wanted['target']:
            raise ReadError(f'ruleset "{name}": target differs. Rename the existing ruleset before applying.')
        if _ruleset_changes(wanted, current):
            writes.append(('PUT', f'rulesets/{rid}', _desired_ruleset(wanted, current)))
    for endpoint, current in state['action_settings'].items():
        keys = [key for key, (_, path) in ACTIONS.items() if path == endpoint]
        requested = {key: template['actions'][key] for key in keys if key in template['actions']}
        if not requested or matches(requested, current):
            continue
        # GitHub requires enabled even if only allowed_actions changes. Carry forward known settings
        # on each PUT, including the SHA pin requirement an earlier template couldn't configure.
        keys += ['sha_pinning_required'] if endpoint == 'actions/permissions' else []
        payload = {**{key: current[key] for key in keys if current.get(key) is not None}, **requested}
        if endpoint == 'actions/permissions' and type(payload.get('enabled')) is not bool:
            raise ReadError('GitHub did not report whether Actions is enabled')
        writes.append(('PUT', endpoint, payload))
    creates, updates, _, _ = label_plan(template, state, update_labels)
    writes += [('POST', 'labels', label) for label in creates]
    writes += [('PATCH', f'labels/{urllib.parse.quote(old["name"], safe="")}',
                {'new_name': new['name'], 'color': new['color'], 'description': new['description']})
               for old, new in updates]
    return writes


def apply(template, state, gh, repo, out, update_labels=False):
    writes = write_plan(template, state, update_labels)
    for method, path, body in writes:
        endpoint = f'repos/{repo}/{path}'
        result = gh('api', '--method', method, endpoint, '--input', '-', input=json.dumps(body))
        if result.returncode and path == 'labels' and labels_kit().ALREADY_EXISTS.search(
                (result.stderr or '') + (result.stdout or '')):
            # Made by someone else since the read: kept, never a second label (the plan below shows any difference).
            out(f'label "{body["name"]}" exists already: kept')
            continue
        if result.returncode:
            detail = (result.stderr or '').strip()[:300] or 'no message'
            raise ReadError(f'{method} {endpoint} failed: {detail}. Rerun plan to see what remains.')
        out(f'applied {method} {path}')
    if not writes:
        return plan(template, state, update_labels)[0]
    return plan(template, read_repo(gh, repo, template['labels']), update_labels)[0]


# The command line.

def cli(argv=None, gh=None, out=print, err=None):
    gh = gh or gh_run
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ['project']:
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from project import main
        return main(argv[1:], gh=gh)
    err = err or (lambda text: print(text, file=sys.stderr))
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = p.add_subparsers(dest='area', required=True)
    sub.add_parser('project', help='set up, check, and update a project checkout')
    g = sub.add_parser('github', help='the repository\'s GitHub side: rulesets, Actions settings, secrets')
    gsub = g.add_subparsers(dest='command', required=True)
    s = gsub.add_parser('show', help='print the repository\'s setup in the template\'s form')
    s.add_argument('--repo', required=True, help='owner/name')
    pl = gsub.add_parser('plan', help='print what differs from the template (writes nothing)')
    pl.add_argument('--repo', required=True, help='owner/name')
    pl.add_argument('--template', required=True, help='the template file (JSON)')
    ap = gsub.add_parser('apply', help='print and apply the plan, then verify the result')
    ap.add_argument('--repo', required=True, help='owner/name')
    ap.add_argument('--template', required=True, help='the template file (JSON)')
    for sp in (pl, ap):
        sp.add_argument('--update-labels', action='store_true',
                        help='also change the colour and description of labels that differ from the fork\'s set')
    c = gsub.add_parser('check', help='check a template (no GitHub access)')
    c.add_argument('--template', required=True, help='the template file (JSON)')
    try:
        a = p.parse_args(argv)
    except SystemExit as e:   # a usage error (argparse's 2) is a refusal, not "something differs"
        return 0 if e.code in (0, None) else 1
    try:
        if a.command in ('plan', 'apply', 'check'):
            template = load_template(a.template)
        if a.command == 'check':
            out(f'template {a.template}: {len(template["rulesets"])} rulesets, {len(template["actions"])} Actions'
                f' settings, {len(template["secrets"])} secrets'
                + (f', the fork\'s {len(general_labels())} general labels' if template['labels'] else ''))
            for r in template['rulesets']:
                out(f'ruleset "{r["name"]}": {_ruleset_summary(r)}')
            return 0
        if not REPOSITORY.fullmatch(a.repo) or a.repo.split('/')[1] in ('.', '..'):
            raise TemplateError(f'--repo {a.repo!r} is not owner/name')
        state = read_repo(gh, a.repo, a.command != 'show' and template['labels'])
        if a.command == 'show':
            shown, notes = show(state)
            out(json.dumps(shown, indent=2))
            for note in notes:
                err(f'adopt: {note}')
            return 0
        changes, left = plan(template, state, a.update_labels)
        if changes:
            out(f'plan for {a.repo} from {a.template}: {len(changes)} to change')
            for i, line in enumerate(changes, 1):
                out(f'{i}. {line}')
        else:
            out(f'plan for {a.repo} from {a.template}: nothing to change')
        if left:
            out(f'left alone (not in the template): {"; ".join(left)}')
        if a.command == 'apply':
            changes = apply(template, state, gh, a.repo, out, a.update_labels)
            for change in changes:
                out(f'remaining: {change}')
        return 2 if changes else 0
    except (TemplateError, ReadError) as e:
        err(f'adopt: {e}')
        return 1


if __name__ == '__main__':
    sys.exit(cli())
