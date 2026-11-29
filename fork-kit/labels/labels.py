"""labels: one general label set from the fork kit (general.json, next to this file), a project's own labels on top
from the `labels` section of its `.t3code/issues.json`, and the tools that keep a repository's labels and issues in
line with them.

  sync     create the missing labels and fix their colour and description; never deletes; lists labels the config
           does not know. A dry run unless --apply.
  relabel  apply a reviewed TSV (issue, labels to add, labels to remove, new title) to open issues, checking each
           result against the rules. A dry run unless --apply.
  check    print the config's labels, groups and required groups (no GitHub access).

GitHub only, through `gh api` with the caller's token. Python standard library only. Usage: README.md next to this file.
"""
import argparse, json, os, re, subprocess, sys, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
GENERAL = os.path.join(HERE, 'general.json')
COLOR = re.compile(r'^[0-9A-Fa-f]{6}$')
REPOSITORY = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
NOT_FOUND = re.compile(r'\(HTTP 404\)')
ALREADY_EXISTS = re.compile(r'already_exists|already exists', re.IGNORECASE)
LABEL_KEYS = ('name', 'color', 'description')
GROUP_KEYS = ('prefixes', 'max')
SECTION_KEYS = ('project', 'groups', 'required', 'unset')
GENERAL_KEYS = ('labels', 'groups')


class ConfigError(Exception):
    pass


def _label(where, raw):
    if not isinstance(raw, dict):
        raise ConfigError(f'{where}: a label must be an object with {", ".join(LABEL_KEYS)}')
    for key in raw:
        if key not in LABEL_KEYS:
            raise ConfigError(f'{where}: {key} is not a label key ({", ".join(LABEL_KEYS)})')
    name, color, description = raw.get('name'), raw.get('color'), raw.get('description', '')
    if not isinstance(name, str) or not name.strip() or name != name.strip() or ',' in name or len(name) > 50:
        raise ConfigError(f'{where}: name must be a label name (no comma, no outer spaces, at most 50 characters)')
    if not isinstance(color, str) or not COLOR.match(color):
        raise ConfigError(f'{where}: {name}: color must be six hex digits, without #')
    if not isinstance(description, str) or len(description) > 100:
        raise ConfigError(f'{where}: {name}: description must be text of at most 100 characters')
    return {'name': name, 'color': color, 'description': description}


def _group(where, name, raw):
    if not isinstance(raw, dict):
        raise ConfigError(f'{where}.{name}: a group must be an object with prefixes and an optional max')
    for key in raw:
        if key not in GROUP_KEYS:
            raise ConfigError(f'{where}.{name}: {key} is not a group key ({", ".join(GROUP_KEYS)})')
    prefixes, most = raw.get('prefixes'), raw.get('max')
    if not isinstance(prefixes, list) or not prefixes or not all(isinstance(p, str) and p.strip() for p in prefixes):
        raise ConfigError(f'{where}.{name}: prefixes must be a list of label name prefixes')
    if most is not None and (isinstance(most, bool) or not isinstance(most, int) or most < 1):
        raise ConfigError(f'{where}.{name}: max must be a whole number of at least 1')
    return {'prefixes': prefixes, 'max': most}


def _read(path, what):
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except FileNotFoundError:
        raise ConfigError(f'{path}: no such file ({what})') from None
    except (OSError, ValueError) as e:
        raise ConfigError(f'{path} could not be read: {e}') from None
    if not isinstance(raw, dict):
        raise ConfigError(f'{path}: the file must hold one JSON object')
    return raw


def load_general(path=GENERAL):
    raw = _read(path, 'the fork kit\'s general label set')
    for key in raw:
        if key not in GENERAL_KEYS:
            raise ConfigError(f'{path}: {key} is not a key of the general set ({", ".join(GENERAL_KEYS)})')
    labels, groups = raw.get('labels'), raw.get('groups', {})
    if not isinstance(labels, list) or not labels:
        raise ConfigError(f'{path}: labels must be a list of labels')
    if not isinstance(groups, dict):
        raise ConfigError(f'{path}: groups must be an object')
    parsed, seen = [], set()
    for i, raw_label in enumerate(labels):
        label = _label(f'{path}: labels[{i}]', raw_label)
        if label['name'].lower() in seen:
            raise ConfigError(f'{path}: labels[{i}]: {label["name"]} is defined twice')
        seen.add(label['name'].lower())
        parsed.append(label)
    return parsed, {name: _group(f'{path}: groups', name, g) for name, g in groups.items()}


def load_config(path, general_path=GENERAL):
    """The labels a repository should have and the rules issues follow: the general set, then the project's `labels`
    section of its issues config. A missing file, a file with no `labels` section (a project that has not adopted the
    set) and every unknown key or wrong type are refused, so a typo never syncs or relabels anything."""
    labels, groups = load_general(general_path)
    raw = _read(path, 'the project\'s issues config; a project adopts the label set by adding a labels section')
    section = raw.get('labels')
    if section is None:
        raise ConfigError(f'{path}: no labels section: this project has not adopted the label set')
    if not isinstance(section, dict):
        raise ConfigError(f'{path}: labels must be an object')
    for key in section:
        if key not in SECTION_KEYS:
            raise ConfigError(f'{path}: labels.{key} is not a key ({", ".join(SECTION_KEYS)})')
    project = section.get('project', [])
    if not isinstance(project, list):
        raise ConfigError(f'{path}: labels.project must be a list of labels')
    general = {l['name'].lower() for l in labels}
    seen = set()
    for i, raw_label in enumerate(project):
        label = _label(f'{path}: labels.project[{i}]', raw_label)
        key = label['name'].lower()   # GitHub's label names do not tell case apart
        if key in general:
            raise ConfigError(f'{path}: labels.project[{i}]: {label["name"]} is a label of the general set')
        if key in seen:
            raise ConfigError(f'{path}: labels.project[{i}]: {label["name"]} is defined twice')
        seen.add(key)
        labels.append(label)
    extra = section.get('groups', {})
    if not isinstance(extra, dict):
        raise ConfigError(f'{path}: labels.groups must be an object')
    for name, raw_group in extra.items():
        if name in groups:
            raise ConfigError(f'{path}: labels.groups.{name} is a group of the general set')
        groups[name] = _group(f'{path}: labels.groups', name, raw_group)
    required = section.get('required', [])
    if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
        raise ConfigError(f'{path}: labels.required must be a list of group names')
    for name in required:
        if name not in groups:
            raise ConfigError(f'{path}: labels.required names {name}, which is no group ({", ".join(groups)})')
    unset = section.get('unset', {})
    if not isinstance(unset, dict):
        raise ConfigError(f'{path}: labels.unset must be an object of group: label')
    names = {l['name'].lower() for l in labels}
    for name, label in unset.items():
        if name not in groups:
            raise ConfigError(f'{path}: labels.unset.{name} is no group ({", ".join(groups)})')
        if name in required:
            raise ConfigError(f'{path}: labels.unset.{name}: a required group is never unset')
        if not isinstance(label, str) or label.lower() not in names or not in_group(label, groups[name]):
            raise ConfigError(f'{path}: labels.unset.{name} must name one of the config\'s {name} labels')
    return {'labels': labels, 'groups': groups, 'required': list(dict.fromkeys(required)), 'unset': unset}


def in_group(label, group):
    return any(label.lower().startswith(p.lower()) for p in group['prefixes'])


def problems(names, config):
    """What breaks the rules in one issue's labels: a required group with none, a group with more than its max."""
    found = []
    for name, group in config['groups'].items():
        members = [n for n in names if in_group(n, group)]
        if name in config['required'] and not members:
            found.append(f'no {name} label')
        if group['max'] is not None and len(members) > group['max']:
            found.append(f'more than {group["max"]} {name} label{"s" if group["max"] > 1 else ""}: '
                         + ', '.join(sorted(members)))
    return found


# GitHub.

def gh_run(*args, input=None):
    return subprocess.run(['gh', *args], input=input, text=True, capture_output=True)


def _api_lines(gh, path, jq):
    r = gh('api', '--paginate', path, '--jq', jq)
    if r.returncode:
        raise RuntimeError(f'gh api {path} failed: {(r.stderr or "").strip()[:300]}')
    return [json.loads(line) for line in r.stdout.splitlines() if line.strip()]


def _write(gh, method, path, body=None):
    args = ['api', '-X', method, path]
    if body is not None:
        args += ['--input', '-']
    return gh(*args, input=None if body is None else json.dumps(body))


def repo_labels(gh, repo):
    return _api_lines(gh, f'repos/{repo}/labels?per_page=100',
                      '.[] | {name, color, description: (.description // "")} | @json')


# sync.

def plan_sync(have, want):
    """What makes the repository's labels match the config: creates, updates (colour, description or the name's case)
    and the labels the config does not know. Colours compare without case, as GitHub's do."""
    by_name = {l['name'].lower(): l for l in have}
    creates, updates = [], []
    for label in want:
        old = by_name.get(label['name'].lower())
        if old is None:
            creates.append(label)
        elif (old['name'] != label['name'] or old['color'].lower() != label['color'].lower()
              or (old['description'] or '') != label['description']):
            updates.append((old, label))
    known = {l['name'].lower() for l in want}
    unknown = sorted((l['name'] for l in have if l['name'].lower() not in known), key=str.lower)
    return creates, updates, unknown


def sync(gh, repo, config, apply, out):
    have = repo_labels(gh, repo)
    creates, updates, unknown = plan_sync(have, config['labels'])
    for label in creates:
        out(f'create {label["name"]} #{label["color"]} "{label["description"]}"')
    for old, label in updates:
        what = [f'name {old["name"]} -> {label["name"]}'] if old['name'] != label['name'] else []
        if old['color'].lower() != label['color'].lower():
            what.append(f'colour #{old["color"]} -> #{label["color"]}')
        if (old['description'] or '') != label['description']:
            what.append(f'description "{old["description"]}" -> "{label["description"]}"')
        out(f'update {label["name"]}: ' + '; '.join(what))
    for name in unknown:
        out(f'not in the config (left alone): {name}')
    changed = 0
    if apply:
        for label in creates:
            r = _write(gh, 'POST', f'repos/{repo}/labels', label)
            if r.returncode and ALREADY_EXISTS.search((r.stderr or '') + (r.stdout or '')):
                # Made by someone else since the read: update it in place, never a second label.
                r = _patch(gh, repo, label['name'], label)
            if r.returncode:
                raise RuntimeError(f'could not create {label["name"]} in {repo}: {(r.stderr or "").strip()[:300]}')
            changed += 1
        for old, label in updates:
            r = _patch(gh, repo, old['name'], label)
            if r.returncode:
                raise RuntimeError(f'could not update {old["name"]} in {repo}: {(r.stderr or "").strip()[:300]}')
            changed += 1
    out(f'{repo}: {len(creates)} to create, {len(updates)} to update, {len(unknown)} not in the config'
        + (f'; {changed} changed' if apply else '; dry run, nothing changed (--apply writes)'))
    return changed


def _patch(gh, repo, old_name, label):
    return _write(gh, 'PATCH', f'repos/{repo}/labels/{urllib.parse.quote(old_name, safe="")}',
                  {'new_name': label['name'], 'color': label['color'], 'description': label['description']})


# relabel.

def _names(cell):
    return [n.strip() for n in cell.split(',') if n.strip()]


def read_tsv(path):
    """Rows of `number<TAB>add<TAB>remove<TAB>title`: labels separated by commas, an empty cell for none, an empty
    title for no change. A number may start with `#`; `#` and anything but a digit starts a comment line; a first line
    starting with `number` is the header."""
    try:
        with open(path, encoding='utf-8') as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise ConfigError(f'{path} could not be read: {e}') from None
    rows, seen = [], set()
    for n, line in enumerate(lines, 1):
        text = line.lstrip()
        comment = text.startswith('#') and not text[1:2].isdigit()   # `#12` is an issue, `# note` a comment
        if not text or comment or (n == 1 and text.lower().startswith('number')):
            continue
        cells = line.split('\t')
        if len(cells) > 4:
            raise ConfigError(f'{path}:{n}: more than four columns (number, add, remove, title)')
        cells += [''] * (4 - len(cells))
        number = cells[0].strip().lstrip('#')
        if not number.isascii() or not number.isdigit() or int(number) < 1:
            raise ConfigError(f'{path}:{n}: {cells[0]!r} is not an issue number')
        if number in seen:
            raise ConfigError(f'{path}:{n}: issue #{number} is listed twice')
        seen.add(number)
        add, remove, title = _names(cells[1]), _names(cells[2]), cells[3].strip()
        both = {a.lower() for a in add} & {r.lower() for r in remove}
        if both:
            raise ConfigError(f'{path}:{n}: #{number} both adds and removes {", ".join(sorted(both))}')
        rows.append({'number': int(number), 'add': add, 'remove': remove, 'title': title})
    if not rows:
        raise ConfigError(f'{path}: no rows')
    return rows


def plan_relabel(rows, issues, repo_names, config):
    """Each row's change against the issue as it is now, and why the list cannot be applied (errors). A row whose
    issue is no longer open is skipped, not an error: it was closed after the review."""
    known = {l['name'].lower(): l['name'] for l in config['labels']}
    in_repo = {n.lower() for n in repo_names}
    by_number = {i['number']: i for i in issues}
    plans, skipped, errors, missing = [], [], [], []
    for row in rows:
        issue = by_number.get(row['number'])
        if issue is None:
            skipped.append(row['number'])
            continue
        if issue['pull']:
            errors.append(f'#{row["number"]} is a pull request')
            continue
        for name in row['add']:
            if name.lower() not in known:
                errors.append(f'#{row["number"]}: {name} is not a label of the config')
            elif name.lower() not in in_repo and known[name.lower()] not in missing:
                missing.append(known[name.lower()])
        current = {n.lower(): n for n in issue['labels']}
        add = [known.get(n.lower(), n) for n in row['add'] if n.lower() not in current]
        remove = [current[n.lower()] for n in row['remove'] if n.lower() in current]
        after = [n for n in issue['labels'] if n not in remove] + add
        title = row['title'] if row['title'] and row['title'] != issue['title'] else ''
        broken = problems(after, config)
        for p in broken:
            errors.append(f'#{row["number"]}: {p}')
        plans.append({'number': row['number'], 'add': add, 'remove': remove, 'title': title, 'after': after,
                      'problems': broken})
    if missing:
        errors.append(f'not in the repository yet (run sync --apply first): {", ".join(sorted(missing))}')
    return plans, skipped, errors


def open_issues(gh, repo):
    return _api_lines(gh, f'repos/{repo}/issues?state=open&per_page=100',
                      '.[] | {number, title, pull: (.pull_request != null), labels: [.labels[].name]} | @json')


def relabel(gh, repo, config, rows, apply, out):
    issues = open_issues(gh, repo)
    plans, skipped, errors = plan_relabel(rows, issues, [l['name'] for l in repo_labels(gh, repo)], config)
    listed = {r['number'] for r in rows}
    for p in plans:
        parts = ([f'+ {", ".join(p["add"])}'] if p['add'] else []) + (
            [f'- {", ".join(p["remove"])}'] if p['remove'] else []) + (
            [f'title -> "{p["title"]}"'] if p['title'] else [])
        out(f'#{p["number"]}: ' + ('; '.join(parts) if parts else 'no change'))
    for number in skipped:
        out(f'#{number}: not an open issue now, skipped')
    uncovered = sorted(i['number'] for i in issues if not i['pull'] and i['number'] not in listed)
    for number in uncovered:
        issue = next(i for i in issues if i['number'] == number)
        found = problems(issue['labels'], config)
        out(f'#{number}: not in the list' + (f' ({"; ".join(found)})' if found else ''))
    for e in errors:
        out(f'refused: {e}')
    todo = [p for p in plans if p['add'] or p['remove'] or p['title']]
    if errors:
        out(f'{repo}: {len(errors)} problem{"s" if len(errors) != 1 else ""}; nothing changed')
        return None
    changed = 0
    if apply:
        for p in todo:
            number = p['number']
            if p['title']:
                _check(_write(gh, 'PATCH', f'repos/{repo}/issues/{number}', {'title': p['title']}), repo, number)
            if p['add']:
                _check(_write(gh, 'POST', f'repos/{repo}/issues/{number}/labels', {'labels': p['add']}), repo, number)
            for name in p['remove']:
                r = _write(gh, 'DELETE', f'repos/{repo}/issues/{number}/labels/{urllib.parse.quote(name, safe="")}')
                if r.returncode and NOT_FOUND.search(r.stderr or ''):
                    continue   # taken off by someone since the read: off, as wanted
                _check(r, repo, number)
            changed += 1
    out(f'{repo}: {len(todo)} issue{"s" if len(todo) != 1 else ""} to change, {len(skipped)} skipped, '
        f'{len(uncovered)} open not in the list'
        + (f'; {changed} changed' if apply else '; dry run, nothing changed (--apply writes)'))
    return changed


def _check(r, repo, number):
    if r.returncode:
        raise RuntimeError(f'could not change {repo}#{number}: {(r.stderr or "").strip()[:300]}')


# CLI.

def cli(argv=None, gh=None, out=print):
    gh = gh or gh_run
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--config', default='.t3code/issues.json', help='the project\'s issues config')
    p.add_argument('--general', default=GENERAL, help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest='command', required=True)
    s = sub.add_parser('sync', help='create and fix the repository\'s labels from the config')
    s.add_argument('--repo', required=True, help='owner/name')
    s.add_argument('--apply', action='store_true', help='write (default: a dry run)')
    r = sub.add_parser('relabel', help='apply a reviewed TSV of label changes to open issues')
    r.add_argument('--repo', required=True, help='owner/name')
    r.add_argument('--tsv', required=True, help='number<TAB>add<TAB>remove<TAB>title rows')
    r.add_argument('--apply', action='store_true', help='write (default: a dry run)')
    sub.add_parser('check', help='print the config: labels, groups, required groups')
    a = p.parse_args(argv)
    try:
        config = load_config(a.config, a.general)
        if a.command == 'check':
            for label in config['labels']:
                out(f'{label["name"]}\t#{label["color"]}\t{label["description"]}')
            for name, group in config['groups'].items():
                out(f'group {name}: {", ".join(group["prefixes"])}'
                    + (f', at most {group["max"]}' if group['max'] else '')
                    + (', required' if name in config['required'] else '')
                    + (f', unset counts as {config["unset"][name]}' if name in config['unset'] else ''))
            return 0
        if not REPOSITORY.match(a.repo):
            raise ConfigError(f'--repo {a.repo!r} is not owner/name')
        if a.command == 'sync':
            sync(gh, a.repo, config, a.apply, out)
            return 0
        return 0 if relabel(gh, a.repo, config, read_tsv(a.tsv), a.apply, out) is not None else 1
    except (ConfigError, RuntimeError) as e:
        out(f'error: {e}')
        return 1


if __name__ == '__main__':
    sys.exit(cli())
