"""labels: one general label set from the fork kit (general.json, next to this file), a project's own labels on top
from the `labels` section of its `.t3code/issues.json`, and the tools that keep a repository's labels and issues in
line with them.

  sync     create the missing labels and fix their colour and description; never deletes; lists labels the config
           does not know. A dry run unless --apply.
  relabel  apply a reviewed TSV (issue, labels to add, labels to remove, new title) to open issues, checking each
           result against the rules. A dry run unless --apply.
  status   `size:big` on an issue with sub-issues, `status:blocked` while an issue that blocks it ("blocked by") is
           open, off once all are closed; `status:needs-labels` while a required group has no label, off once each
           has one. A dry run unless --apply.
  claim    claim an open issue for an agent run: one claim comment, then `status:in-progress`; refused (exit 3) when
           another run holds it or a person put the label on.
  release  take a claim off (with --run, only that run's).
  stale    release claims older than --hours (24) that no open pull request mentions. A dry run unless --apply.
  check    print the config's labels, groups and required groups (no GitHub access).

GitHub only, through `gh api` with the caller's token. Python standard library only. Usage: README.md next to this file.
"""
import argparse, datetime, json, os, re, subprocess, sys, time, urllib.parse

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


# status: labels from GitHub's own links (D3).

BLOCKED, BIG, CLAIMED, NEEDS = 'status:blocked', 'size:big', 'status:in-progress', 'status:needs-labels'


def _summary_count(summary, *keys):
    return sum(int((summary or {}).get(k) or 0) for k in keys)


def status_issues(gh, repo):
    return _api_lines(gh, f'repos/{repo}/issues?state=open&per_page=100',
                      '.[] | {number, pull: (.pull_request != null), labels: [.labels[].name],'
                      ' subIssues: (.sub_issues_summary.total // 0), dependencies: .issue_dependencies_summary} | @json')


def blockers(gh, repo, number):
    """The issues that block this one, each with its state, from GitHub's "blocked by" links."""
    return _api_lines(gh, f'repos/{repo}/issues/{number}/dependencies/blocked_by?per_page=100',
                      '.[] | {number, state, repo: (.repository_url | split("/") | .[-2:] | join("/"))} | @json')


def plan_status(issue, blocking, config):
    """The label changes GitHub's links ask for on one open issue: `size:big` (in place of another size) while it has
    sub-issues, and `status:blocked` while an issue that blocks it is open, off once every one is closed. A
    `status:blocked` with no links is a person's (an outside fix): left alone. `size:big` is never taken off here:
    an issue with no sub-issues may still be big. `status:needs-labels` while a required group has no label (after
    these changes), off once each has one; a config with no required groups leaves it to whatever else sets it."""
    have = {n.lower(): n for n in issue['labels']}
    add, remove = [], []
    if issue['subIssues'] > 0:
        if BIG not in have:
            add.append(BIG)
        # Also when size:big is on already: a run stopped between the two writes left the other size.
        size = config['groups'].get('size')
        if size:
            remove += [n for n in issue['labels'] if in_group(n, size) and n.lower() != BIG]
    if blocking is not None:
        still = [b for b in blocking if b['state'] == 'open']
        if still and BLOCKED not in have:
            add.append(BLOCKED)
        elif blocking and not still and BLOCKED in have:
            remove.append(have[BLOCKED])
    if config['required']:
        gone = {n.lower() for n in remove}
        after = [n for n in issue['labels'] if n.lower() not in gone] + add
        lacking = any(not any(in_group(n, config['groups'][g]) for n in after) for g in config['required'])
        if lacking and NEEDS not in have:
            add.append(NEEDS)
        elif not lacking and NEEDS in have:
            remove.append(have[NEEDS])
    return add, remove


def status(gh, repo, config, apply, out):
    issues = [i for i in status_issues(gh, repo) if not i['pull']]
    in_repo = {l['name'].lower() for l in repo_labels(gh, repo)}
    plans = []
    for issue in issues:
        links = _summary_count(issue['dependencies'], 'blocked_by', 'total_blocked_by')
        # The summary only says whether to look (GitHub does not document which of its counts hold closed issues);
        # the list says which blockers are open. A labelled issue is read too, so one whose links were all closed
        # (and perhaps no longer counted) is unblocked.
        labelled = BLOCKED in {n.lower() for n in issue['labels']}
        blocking = blockers(gh, repo, issue['number']) if links or labelled else None
        add, remove = plan_status(issue, blocking, config)
        if add or remove:
            plans.append((issue['number'], add, remove))
    missing = sorted({n for _, add, _ in plans for n in add if n.lower() not in in_repo})
    for number, add, remove in plans:
        out(f'#{number}: ' + '; '.join(([f'+ {", ".join(add)}'] if add else [])
                                       + ([f'- {", ".join(remove)}'] if remove else [])))
    if missing:
        out(f'refused: not in the repository yet (run sync --apply first): {", ".join(missing)}')
        out(f'{repo}: nothing changed')
        return None
    changed = 0
    if apply:
        for number, add, remove in plans:
            _change_labels(gh, repo, number, add, remove)
            changed += 1
    out(f'{repo}: {len(plans)} issue{"s" if len(plans) != 1 else ""} to change'
        + (f'; {changed} changed' if apply else '; dry run, nothing changed (--apply writes)'))
    return changed


def _change_labels(gh, repo, number, add, remove):
    if add:
        _check(_write(gh, 'POST', f'repos/{repo}/issues/{number}/labels', {'labels': add}), repo, number)
    for name in remove:
        r = _write(gh, 'DELETE', f'repos/{repo}/issues/{number}/labels/{urllib.parse.quote(name, safe="")}')
        if r.returncode and NOT_FOUND.search(r.stderr or ''):
            continue   # taken off by someone since the read: off, as wanted
        _check(r, repo, number)


# claims (D4): `status:in-progress` and one claim comment.

CLAIM_MARK = re.compile(r'<!-- fork-kit-labels:claim run=([A-Za-z0-9._:/#-]{1,200}) -->')
RUN = re.compile(r'^[A-Za-z0-9._:/#-]{1,200}$')
# Who may hold a claim: a comment by someone who can write the repository, or by an app or bot. A stranger's comment
# with the marker on a public repository claims nothing.
CLAIMERS = ('OWNER', 'MEMBER', 'COLLABORATOR')
# A claim comment on an issue without the label: younger than this (seconds), a run between its comment and its
# label; older, left over.
PENDING = 600


def claim_text(run):
    return (f'Claimed: an agent run is working on this (`{run}`). The claim is taken off when the run ends without a'
            f' pull request, or after a day with none.\n\n<!-- fork-kit-labels:claim run={run} -->')


def claims(gh, repo, number):
    """The issue's claim comments, oldest first: {id, run, at}."""
    rows = _api_lines(gh, f'repos/{repo}/issues/{number}/comments?per_page=100',
                      '.[] | {id, body, at: .created_at, association: .author_association,'
                      ' bot: (.user.type == "Bot")} | @json')
    found = []
    for row in rows:
        m = CLAIM_MARK.search(row.get('body') or '')
        if m and (row['bot'] or row['association'] in CLAIMERS):
            found.append({'id': row['id'], 'run': m.group(1), 'at': row['at']})
    return sorted(found, key=lambda c: c['id'])


def _issue(gh, repo, number):
    r = gh('api', f'repos/{repo}/issues/{number}', '--jq',
           '{number, state, pull: (.pull_request != null), labels: [.labels[].name]} | @json')
    if r.returncode:
        raise RuntimeError(f'gh api repos/{repo}/issues/{number} failed: {(r.stderr or "").strip()[:300]}')
    return json.loads(r.stdout)


def claim(gh, repo, number, run, out, now):
    """Claim an open issue for one run: one claim comment, then the label. The label is the claim and the comment
    says whose. The same run again changes nothing; an issue another run holds is refused (exit 3), and so is a
    `status:in-progress` with no claim comment (a person's). On an issue without the label, a claim comment older
    than PENDING is left over (the label was taken off by hand, or a release or claim stopped half-way) and is deleted;
    a younger one is a run between its two writes, and the oldest comment wins: a run whose comment is not the oldest
    takes it back and is refused, before it touches the label."""
    if not RUN.match(run or ''):
        raise RuntimeError(f'--run {run!r}: letters, digits and ._:/#- only, at most 200')
    # Comments before the issue: a release takes the label off before the comments, so a claim it is releasing shows
    # here as a comment with no label (left over, or a run between its two writes), never as a label with no comment.
    held = claims(gh, repo, number)
    issue = _issue(gh, repo, number)
    if issue['pull'] or issue['state'] != 'open':
        raise RuntimeError(f'{repo}#{number} is not an open issue')
    if CLAIMED in {n.lower() for n in issue['labels']}:
        if not held:
            # A person's, or a run that wrote its comment after our comment read and its label before our issue read.
            out(f'{repo}#{number}: in progress with no claim comment (a person\'s, or a run claiming right now); left')
            return 3
        if held[0]['run'] != run:
            if _persons_label(timeline(gh, repo, number), held):
                out(f'{repo}#{number}: in progress, put on by hand after an old claim comment (a person\'s); left')
            else:
                out(f'{repo}#{number}: claimed by another run ({held[0]["run"]}, {held[0]["at"]})')
            return 3
        return _trim(gh, repo, number, run, held, out)
    for c in held:
        if now - _when(c['at']) >= PENDING:
            _delete_comment(gh, repo, c['id'])
    held = [c for c in held if now - _when(c['at']) < PENDING]
    if held and held[0]['run'] != run:
        out(f'{repo}#{number}: being claimed by another run ({held[0]["run"]}, {held[0]["at"]})')
        return 3
    if not held:
        _check(_write(gh, 'POST', f'repos/{repo}/issues/{number}/comments', {'body': claim_text(run)}), repo, number)
    held = claims(gh, repo, number)
    if not held or held[0]['run'] != run:
        return _lost(gh, repo, number, run, held, out)
    try:
        _change_labels(gh, repo, number, [CLAIMED], [])
    except RuntimeError:
        # A write that errored but was applied (a timeout) leaves the label with no comment: a person's to every
        # check, taken off only by `release` without --run (README).
        for c in held:
            if c['run'] == run:
                _delete_comment(gh, repo, c['id'])   # no half claim; a stop here leaves a comment that goes stale
        raise
    held = claims(gh, repo, number)
    if not held or held[0]['run'] != run:
        # Only after a stop longer than PENDING between the two writes: another run took this comment for left
        # over. The label is left on, the other run's.
        return _lost(gh, repo, number, run, held, out)
    return _trim(gh, repo, number, run, held, out)


def _lost(gh, repo, number, run, held, out):
    for c in held:
        if c['run'] == run:
            _delete_comment(gh, repo, c['id'])
    who = f'another run ({held[0]["run"]}, {held[0]["at"]})' if held else 'another run (its comment was taken off)'
    out(f'{repo}#{number}: claimed by {who}')
    return 3


def _trim(gh, repo, number, run, held, out):
    for c in [c for c in held if c['run'] == run][1:]:
        _delete_comment(gh, repo, c['id'])   # one claim comment, however often this run claimed
    out(f'{repo}#{number}: claimed for {run}')
    return 0


def _delete_comment(gh, repo, comment_id):
    r = _write(gh, 'DELETE', f'repos/{repo}/issues/comments/{comment_id}')
    if r.returncode and not NOT_FOUND.search(r.stderr or ''):
        raise RuntimeError(f'could not delete comment {comment_id} in {repo}: {(r.stderr or "").strip()[:300]}')


def release(gh, repo, number, run, out, judged=None):
    """Take a claim off: the label, then the claim comments (a claim that reads in between sees a comment with no
    label, which is a claim no more). With a run, only that run's claim: another run's is left
    (exit 3, after taking back any comment of this run), and so is a label with no claim comment (whose it is cannot be
    told). Nothing to take off is no error, so a run's end can release whatever happened before. `judged` (stale) is
    the claim comment id judged stale: a claim with another oldest comment is newer and is left (exit 3)."""
    if run is not None and not RUN.match(run):
        raise RuntimeError(f'--run {run!r}: letters, digits and ._:/#- only, at most 200')
    held = claims(gh, repo, number)
    if judged is not None and (not held or held[0]['id'] != judged):
        out(f'{repo}#{number}: the claim changed since it was judged stale; left')
        return 3
    if run is not None and held and held[0]['run'] != run:
        for c in held:
            if c['run'] == run:
                _delete_comment(gh, repo, c['id'])
        out(f'{repo}#{number}: claimed by another run ({held[0]["run"]}); left')
        return 3
    issue = _issue(gh, repo, number)
    have = {n.lower(): n for n in issue['labels']}
    released = CLAIMED in have and (held or run is None)
    if released:
        _change_labels(gh, repo, number, [], [have[CLAIMED]])
    for c in held:
        _delete_comment(gh, repo, c['id'])
    if released:
        out(f'{repo}#{number}: released')
    elif CLAIMED in have:
        out(f'{repo}#{number}: in progress with no claim comment (a person\'s, or a run claiming right now); left')
    else:
        out(f'{repo}#{number}: ' + ('claim comments taken off' if held else 'not claimed'))
    return 0


def timeline(gh, repo, number):
    """The issue's timeline, two kinds of rows: {pr, url} for each open pull request that mentions it (GitHub's
    cross-reference events, any repository) and {label, at} for each label put on."""
    return _api_lines(gh, f'repos/{repo}/issues/{number}/timeline?per_page=100',
                      '.[] | if .event == "cross-referenced" then (.source.issue'
                      ' | select(.pull_request != null and .state == "open") | {pr: .number, url: .html_url})'
                      ' elif .event == "labeled" then {label: .label.name, at: .created_at} else empty end | @json')


def _persons_label(rows, held):
    """True when `status:in-progress` last went on more than PENDING after the oldest claim comment: a claim puts it
    on seconds after its comment, so this is a person's label over a comment left by a release stopped half-way.
    With no `labeled` event (older than GitHub's record) the comment holds, as before."""
    on = [_when(r['at']) for r in rows if (r.get('label') or '').lower() == CLAIMED]
    return bool(on) and max(on) - _when(held[0]['at']) > PENDING


def stale(gh, repo, hours, now, apply, out):
    """Release each claim older than `hours` whose issue no open pull request mentions. A `status:in-progress` with
    no claim comment is a person's: left alone."""
    issues = [i for i in status_issues(gh, repo) if not i['pull'] and CLAIMED in {n.lower() for n in i['labels']}]
    todo = []   # (number, run, comment id) judged stale
    for issue in issues:
        held = claims(gh, repo, issue['number'])
        if not held:
            out(f'#{issue["number"]}: in progress with no claim comment (a person\'s); left')
            continue
        age = (now - _when(held[0]['at'])) / 3600
        if age < hours:
            continue
        rows = timeline(gh, repo, issue['number'])
        if _persons_label(rows, held):
            out(f'#{issue["number"]}: in progress, put on by hand after an old claim comment (a person\'s); left')
            continue
        prs = [r for r in rows if 'pr' in r]
        if prs:
            out(f'#{issue["number"]}: claim {age:.0f} h old, open pull request #{prs[0]["pr"]}; kept')
            continue
        out(f'#{issue["number"]}: claim of {held[0]["run"]} is {age:.0f} h old with no open pull request; release')
        todo.append((issue['number'], held[0]['run'], held[0]['id']))
    changed = 0
    if apply:
        for number, run, comment_id in todo:
            # With the run and the comment judged: a claim made since (the old run released, a run claimed) is left.
            changed += release(gh, repo, number, run, lambda _line: None, judged=comment_id) == 3
    out(f'{repo}: {len(todo)} stale claim{"s" if len(todo) != 1 else ""}'
        + (f'; {len(todo) - changed} released' + (f', {changed} changed since the read and left' if changed else '')
           if apply else '; dry run, nothing changed (--apply writes)'))
    return len(todo)


def _when(text):
    try:
        t = datetime.datetime.fromisoformat(re.sub(r'Z$', '+00:00', text))
    except (TypeError, ValueError):
        raise RuntimeError(f'a claim time GitHub gave cannot be read: {text!r}') from None
    return (t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)).timestamp()


# CLI.

def cli(argv=None, gh=None, out=print, now=None):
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
    st = sub.add_parser('status', help='size:big for issues with sub-issues, status:blocked from "blocked by" links, '
                                       'status:needs-labels while a required group has no label')
    st.add_argument('--repo', required=True, help='owner/name')
    st.add_argument('--apply', action='store_true', help='write (default: a dry run)')
    for name, text in (('claim', 'claim an open issue for an agent run (status:in-progress and a claim comment)'),
                       ('release', 'take a claim off')):
        c = sub.add_parser(name, help=text)
        c.add_argument('--repo', required=True, help='owner/name')
        c.add_argument('--issue', required=True, type=int, help='the issue number')
        c.add_argument('--run', required=name == 'claim', help='the run\'s id (release: only this run\'s claim)')
    sl = sub.add_parser('stale', help='release claims older than --hours that no open pull request mentions')
    sl.add_argument('--repo', required=True, help='owner/name')
    sl.add_argument('--hours', type=float, default=24.0, help='age of a stale claim (default 24)')
    sl.add_argument('--apply', action='store_true', help='write (default: a dry run)')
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
        if a.command == 'status':
            return 0 if status(gh, a.repo, config, a.apply, out) is not None else 1
        if a.command in ('claim', 'release') and a.issue < 1:
            raise ConfigError(f'--issue {a.issue} is not an issue number')
        if a.command == 'claim':
            return claim(gh, a.repo, a.issue, a.run, out, time.time() if now is None else now)
        if a.command == 'release':
            return release(gh, a.repo, a.issue, a.run, out)
        if a.command == 'stale':
            if not a.hours > 0:
                raise ConfigError(f'--hours {a.hours} must be more than 0')
            stale(gh, a.repo, a.hours, time.time() if now is None else now, a.apply, out)
            return 0
        return 0 if relabel(gh, a.repo, config, read_tsv(a.tsv), a.apply, out) is not None else 1
    except (ConfigError, RuntimeError) as e:
        out(f'error: {e}')
        return 1


if __name__ == '__main__':
    sys.exit(cli())
