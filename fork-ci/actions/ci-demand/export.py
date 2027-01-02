#!/usr/bin/env python3
"""The scorecard rows nothing else writes: released, verified and accepted (#2740).

  python3 -I export.py --config FILE --archive DIR --git DIR --cache DIR [--share-file FILE] [--max-wait S]
                       [--installs FILE]... [--smoke FILE]... [--launches DIR [OWNER/NAME]]... [--json]

It writes three files under --archive (<project> is ciDemand.scorecard.project), each a whole new file (a `.part-` file, then a rename), so a run that stops
half-way changes nothing and a run again gives the same bytes:

- releases/<project>/released.jsonl: one `released` row per release with the changes of its git range: the pull requests whose
  commits the release's tag reaches and no earlier release's tag did (never from the release notes, which GitHub cuts).
  Keep recorded ranges when the repository prunes old releases.
- releases/<project>/verified.jsonl: one `verified` row per release, from the records of verified installs (a t3-golive
  journal, --installs) or passed smoke tests (--smoke). A release that was skipped counts at the switch that installed
  a later one, also when GitHub no longer lists it. A row once written stays, also when its install record is trimmed.
  With ciDemand.export.module (one repository releasing several modules), a skip counts only inside one module, and the
  release tags on one commit are one deploy, verified when each of its modules is.
- events/<project>/accepted.jsonl: one `accepted` row per merged change, at the launch of the work for it (a slot-filler
  started record, --launches). A change with no launch record gets no row: none is made up. A record counts only for
  the config's `repo`: its own `repo`, else the OWNER/NAME given with its folder (the slot filler's config `repo`, which
  a record without one belongs to); a record with neither is not counted, as one folder serves several repositories.

The release list (tag, publish time) and the newest issue number are the only GitHub reads, through ci_demand.Api (GET, the same reserve and share).
Everything else is local: the git checkout (--git, kept fetched with tags by the caller) and the given files. The rows,
the config and the rules are in README.md ("Export"). Exit: 0 complete, 2 bad arguments or an API error, 3 written but
something could not be read (a tag not in --git, an unreadable record; listed in `problems`).
"""
import argparse, collections, contextlib, glob, json, os, re, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)   # python3 -I leaves the script's folder out
import ci_demand   # noqa: E402
import scorecard   # noqa: E402
from scorecard import iso, shown, when   # noqa: E402

FILES = {'released': 'releases', 'verified': 'releases', 'accepted': 'events'}   # the folder of <name>.jsonl
REPO = re.compile(r'^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$')   # owner/name, as the slot filler takes an item's `repo`
TRAILER = re.compile(r'(?:\s*\(#[0-9]+\))+\s*$')               # a squash merge: "subject (#issue) (#pull)"
MERGE = re.compile(r'Merge pull request #([0-9]+) ')            # a merge commit
NAMES = re.compile(r'\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?|part of)\s*:?\s+#([0-9]+)', re.I)


def read_config(path):
    """(the scorecard's config, the tag pattern of a release, the tag pattern of history that is not the project's,
    the tag pattern of a release's module or None)."""
    cfg = scorecard.read_config(path)
    with open(path, encoding='utf-8-sig') as f:
        section = json.load(f)['ciDemand'].get('export')
    if not isinstance(section, dict) or set(section) - {'releaseTags', 'notFrom', 'module'}:
        raise ValueError(f'{path}: ciDemand.export must be an object of releaseTags, notFrom and module')
    patterns = []
    for key in ('releaseTags', 'notFrom', 'module'):
        v = section.get(key)
        if v is None and key != 'releaseTags':
            patterns.append(None)
            continue
        try:
            patterns.append(re.compile(v) if isinstance(v, str) and v else None)
        except re.error as e:
            raise ValueError(f'{path}: ciDemand.export.{key} is not a pattern ({e})')
        if patterns[-1] is None or (key != 'notFrom' and patterns[-1].groups > 1):
            raise ValueError(f'{path}: ciDemand.export.{key} must be a pattern (releaseTags, module: one group at '
                             'most)')
    if patterns[2] and patterns[0].groups:
        raise ValueError(f'{path}: with ciDemand.export.module, releaseTags has no group (a release is its whole tag)')
    return cfg, *patterns


def module_of(pattern):
    """A release's module: the `module` pattern's group, else its match, in the tag (None: one line of releases)."""
    def of(tag):
        m = pattern.search(tag) if pattern else None
        return (m.group(1) if pattern.groups else m.group(0)) if m else None
    return of


# --- releases and their changes ---

def releases(api, repo, tags, module=None):
    """[(published, tag, release id)] oldest first: published releases whose tag matches `tags`, and `module` when it
    is set. The id is the pattern's group (the version an install names), else the tag."""
    out, page = {}, 1
    while True:
        body = api.get(f'repos/{repo}/releases?per_page=100&page={page}', 'list')
        for r in body:
            tag = r.get('tag_name') if isinstance(r, dict) else None
            at = when(r.get('published_at')) if isinstance(r, dict) else None
            m = tags.search(tag) if isinstance(tag, str) else None
            if m and at and not r.get('draft') and (module is None or module.search(tag)):
                rid = m.group(1) if tags.groups else tag
                if rid in out and out[rid][1] != tag:   # the same tag again: a release published between two pages
                    raise ValueError(f'release id {shown(rid)} of two tags: fix ciDemand.export.releaseTags')
                out[rid] = (at, tag, rid)
        api.check()
        if len(body) < 100:
            return sorted(out.values())
        page += 1


def newest_number(api, repo):
    """The repository's newest issue or pull request number: a commit that names a higher one names another
    repository's (a fork's commit that follows an upstream pull request), never a change of this one."""
    body = api.get(f'repos/{repo}/issues?state=all&sort=created&direction=desc&per_page=1', 'list')
    api.check()
    number = body[0].get('number') if body and isinstance(body[0], dict) else 0
    if not (isinstance(number, int) and not isinstance(number, bool) and number >= 0):
        raise ci_demand.ApiError(f'repos/{repo}/issues: unexpected answer (no number)')
    return number


def git(folder, *args, stdin=None):
    r = subprocess.run(['git', '-C', folder, *args], input=stdin, capture_output=True, text=True, encoding='utf-8',
                       errors='replace')
    if r.returncode:
        raise ValueError(f'git {args[0]} in --git: {shown(r.stderr.strip()[:300])}')
    return r.stdout


LOG_CHUNK = 256 * 1024
MESSAGE_BYTES = 128 * 1024 * 1024
MESSAGE_COUNT = 16384


def records(stream):
    """Split before decoding. Join a long record only once, even when it spans many reads."""
    pending = []
    while chunk := stream.read(LOG_CHUNK):
        parts = chunk.split(b'\x1e')
        pending.append(parts[0])
        if len(parts) > 1:
            yield b''.join(pending)
            yield from parts[1:-1]
            pending = [parts[-1]]
    if pending:
        yield b''.join(pending)


@contextlib.contextmanager
def git_log(folder, refs):
    # Keep stderr separate so a full error pipe cannot block Git while we read stdout.
    cmd = ['git', '-C', folder, 'log', '--stdin', '--format=%H%x1f%aI%x1f%B%x1e']
    with tempfile.TemporaryFile() as revisions, tempfile.TemporaryFile('w+', encoding='utf-8', errors='replace') as err:
        revisions.write(refs.encode())
        revisions.seek(0)
        with subprocess.Popen(cmd, stdin=revisions, stdout=subprocess.PIPE, stderr=err) as proc:
            try:
                yield records(proc.stdout)
                if proc.wait():
                    err.seek(0)
                    prefix = ''
                    while chunk := err.read(4096):
                        prefix = (prefix + chunk).lstrip()
                        if len(prefix.rstrip()) >= 300:
                            break
                        prefix = prefix[:300]
                    raise ValueError(f'git log in --git: {shown(prefix.rstrip()[:300])}')
            except BaseException:
                proc.kill()
                proc.wait()
                raise


def decoded(raw):
    return raw.decode('utf-8', 'replace').replace('\r\n', '\n').replace('\r', '\n')


def change_of(message):
    """(pull request number or None, the issues it names) of one commit message."""
    subject, _, body = message.partition('\n')
    m, t = MERGE.match(subject), TRAILER.search(subject)
    if not (m or t):
        return None, frozenset()
    numbers = [int(m.group(1))] if m else [int(n) for n in re.findall(r'#([0-9]+)', t.group(0))]
    return numbers[-1], frozenset({int(n) for n in NAMES.findall(body)} | set(numbers[:-1]))


class History:
    """The project's commits in --git: every commit a release tag or HEAD reaches, less what a `notFrom` tag reaches
    (another project's history, such as the upstream a fork follows). Changes are the pull requests they name, up to
    the repository's newest number."""

    def __init__(self, folder, release_tags, not_from, newest):
        self.folder = folder
        self.commit = {}   # tag: the commit it points at (an annotated tag's, peeled)
        for line in git(folder, 'for-each-ref', '--format=%(refname:short)%09%(objectname)%09%(*objectname)',
                        'refs/tags').splitlines():
            tag, sha, peeled = (line.split('\t') + ['', ''])[:3]
            self.commit[tag] = peeled or sha
        self.tags = set(self.commit)
        self.exclude = ''.join(f'^refs/tags/{t}\n' for t in sorted(self.tags) if not_from and not_from.search(t))
        refs = ''.join(f'refs/tags/{t}\n' for t in sorted(self.tags & set(release_tags))) + 'HEAD\n'
        self.commits = {}   # sha: (pull request, the issues it names, author time: when GitHub merged it)
        # Rebases repeat whole messages. Limit both raw key bytes and the number of parsed results per scan.
        memo, size = collections.OrderedDict(), 0
        with git_log(folder, refs + self.exclude) as log:
            for raw in log:
                fields = raw.strip(b'\r\n').split(b'\x1f', 2)
                if len(fields) != 3:
                    continue
                sha, at, message = fields
                parsed = memo.get(message)
                if parsed is not None:
                    memo.move_to_end(message)
                else:
                    parsed = change_of(decoded(message))
                    if len(message) <= MESSAGE_BYTES:
                        while size + len(message) > MESSAGE_BYTES or len(memo) >= MESSAGE_COUNT:
                            size -= len(memo.popitem(last=False)[0])
                        memo[message] = parsed
                        size += len(message)
                pr, names = parsed
                if sha and pr and pr <= newest and (stamp := when(decoded(at))):
                    self.commits[decoded(sha)] = (pr, names, stamp)

    def changes(self, tag, before=()):
        """The pull requests whose commits `tag` reaches and the tags `before` do not."""
        not_before = ''.join(f'^refs/tags/{t}\n' for t in before)
        shas = git(self.folder, 'rev-list', '--stdin', stdin=f'refs/tags/{tag}\n' + not_before + self.exclude).split()
        return {self.commits[s][0] for s in shas if s in self.commits}

    def merged(self):
        """{pull request: (merged at, {itself and the issues it names})}, at its first commit (a rebase copies it)."""
        out = {}
        for pr, names, at in self.commits.values():
            old = out.get(pr)
            out[pr] = (min(at, old[0]) if old else at, (old[1] if old else {pr}) | names)
        return out


def released_rows(project, rels, history, problems, old):
    """Rebuild each observable range, including moved tags. The first available tag has no lower bound, so it
    can keep a recorded row but cannot generate one. Retired and missing tags keep their rows too."""
    available = [rid for _, tag, rid in rels if tag in history.tags]
    rebuild = set(available[1:])
    retained = [r for r in old if r.get('project') == project and isinstance(r.get('release'), str)
                and r['release'] and r['release'] not in rebuild and isinstance(r.get('changes'), list)
                and r['changes'] and all(type(n) is int and n > 0 for n in r['changes'])]
    retained = merge(retained, [], 'release')
    recorded = {r['release'] for r in retained}
    # A wider range after pruning must not assign a retired release's changes to a later deployment.
    seen = {n for row in retained for n in row['changes']}
    rows, done = [], []
    for at, tag, rid in rels:
        if tag not in history.tags:
            effect = 'kept its recorded changes' if rid in recorded else 'its changes count in the next release'
            problems.append(f'tag {shown(tag)} is not in --git (fetch the tags): {effect}')
            continue
        got = history.changes(tag, done)   # a rebase copies a commit: the pull request counts once still
        new, edge = sorted(got - seen), not done
        seen |= got
        done.append(tag)
        if new and not edge:
            rows.append({'project': project, 'event': 'released', 'at': iso(at), 'release': rid, 'changes': new})
    return merge(retained, rows, 'release')


# --- verified installs ---

def install_records(path, problems):
    """[(time, release id)] of the builds a t3-golive journal recorded as verified: a `verify` step done (a switch or
    an adopted build), or a settle that names the build the owner verified. A torn last line (a killed run) is left
    out; another line that is not JSON is a problem."""
    out, bad = [], 0
    with open(path, encoding='utf-8', errors='replace') as f:
        lines = f.read().split('\n')
    for n, line in enumerate(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            bad += bool(line.strip()) and n < len(lines) - 1   # a torn last line: a killed run, as golive reads it
            continue
        if not isinstance(rec, dict) or not when(rec.get('at')):
            continue
        data = rec.get('data') if isinstance(rec.get('data'), dict) else {}
        if rec.get('event') == 'step' and rec.get('step') == 'verify' and rec.get('phase') == 'done':
            version = data.get('version')
        elif rec.get('event') == 'settle':
            version = rec.get('verified')
        else:
            continue
        if isinstance(version, str) and version:
            out.append((when(rec['at']), version))
    if bad:
        problems.append(f'{shown(path)}: {bad} lines are not JSON')
    return out


def smoke_records(path, problems):
    """[(time, release id)] of passed smoke tests: lines {"release", "at", "status": "passed"}."""
    out, bad = [], 0
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                rec = None
            if not (isinstance(rec, dict) and when(rec.get('at')) and isinstance(rec.get('release'), str)):
                bad += 1
            elif rec.get('status') == 'passed':
                out.append((when(rec['at']), rec['release']))
    if bad:
        problems.append(f'{shown(path)}: {bad} lines are not {{"release", "at", "status"}}')
    return out


def verified_at(rels, sources, module=lambda tag: None):
    """{release id: first time it was live and verified}. Per source (one host's journal, one smoke log) and module
    (one line of releases without `module`), in time order: a record verifies its release, and a switch up from the
    module's record before it verifies every release of that module it skipped, in publish order (one version can have
    several builds). A source's first record of a module verifies only its own release: what was live before it is
    not known. The same record twice changes nothing."""
    lines, index = {}, {}
    for _, tag, rid in rels:
        line = lines.setdefault(module(tag), [])
        index[rid] = (module(tag), len(line))
        line.append(rid)
    out = {}
    for records in sources:
        before = {}
        for at, rid in sorted(r for r in records if r[1] in index):
            m, i = index[rid]
            b = before.get(m)
            for j in range(i if b is None or b >= i else b + 1, i + 1):
                name = lines[m][j]
                out[name] = min(out.get(name, at), at)
            before[m] = i
    return out


def deploys_verified(rels, found, commit, module):
    """{release id: verified at} with `module`: the release tags on one commit are one deploy, and it is verified
    when each of its modules is, at the latest of them. A module with several tags (builds) on the commit counts at
    the first of them verified."""
    deploy = {}   # commit: {module: [verified at of each of its tags there]}
    for _, tag, rid in rels:
        if tag in commit:
            deploy.setdefault(commit[tag], {}).setdefault(module(tag), []).append(found.get(rid))
    out = {}
    for _, tag, rid in rels:
        mods = deploy.get(commit.get(tag), {})
        firsts = [min((t for t in times if t), default=None) for times in mods.values()]
        if firsts and all(firsts):
            out[rid] = max(firsts)
    return out


# --- accepted at launch ---

def launch_records(folder, repo, default, problems, seen):
    """[(time, issue)] of the writers a slot-filler started (<queue>/started/*.json with `startedAt` and `issue`) for
    `repo`. One filler serves several repositories, and an issue number names another issue in each: a record counts
    only when its `repo` is this one (GitHub ignores case). The filler writes `repo` only for an item that named one;
    a record without it is of the filler's config `repo`, `default` (None: not known, so it is not counted). `seen`
    counts the writer records per answer: `counted`, `otherRepository`, `noRepository`."""
    out = []
    for path in sorted(glob.glob(os.path.join(glob.escape(folder), '*.json'))):
        try:
            with open(path, encoding='utf-8') as f:
                rec = json.load(f)
        except (OSError, ValueError):
            problems.append(f'{shown(os.path.basename(path))}: not a launch record')
            continue
        issue = rec.get('issue') if isinstance(rec, dict) else None
        if not (isinstance(rec, dict) and rec.get('kind') == 'writer' and when(rec.get('startedAt'))
                and isinstance(issue, int) and not isinstance(issue, bool) and issue > 0):
            continue
        own = default if rec.get('repo') is None else rec['repo']
        if own is None:
            seen['noRepository'] += 1
        elif isinstance(own, str) and own.lower() == repo.lower():
            seen['counted'] += 1
            out.append((when(rec['startedAt']), issue))
        else:
            seen['otherRepository'] += 1
    return out


def accepted_rows(project, merged, launches):
    """A merged change is accepted at the earliest launch, before its merge, of a writer for it or an issue it names
    that no change merged before it took (one issue's slices are launched and merged one by one)."""
    by_issue = {}
    for n, (at, issue) in enumerate(sorted(launches)):
        by_issue.setdefault(issue, []).append((at, n))
    used, rows = set(), []
    for pr, (at, names) in sorted(merged.items(), key=lambda kv: (kv[1][0], kv[0])):
        pick = min((x for i in names for x in by_issue.get(i, ()) if x[0] <= at and x[1] not in used), default=None)
        if pick:
            used.add(pick[1])
            rows.append({'project': project, 'event': 'accepted', 'at': iso(pick[0]), 'change': pr})
    return rows


# --- files ---

def kept(path, event):
    """The rows of `event` a file already holds (a row once written stays); none when there is no file."""
    rows = []
    with contextlib.suppress(FileNotFoundError), open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            with contextlib.suppress(ValueError):
                row = json.loads(line)
                if isinstance(row, dict) and row.get('event') == event and when(row.get('at')):
                    rows.append(row)
    return rows


def merge(old, new, key):
    """One row per `key`, the earliest; old rows whose key the sources no longer name stay."""
    out = {}
    for row in [*old, *new]:
        k = json.dumps(row.get(key))
        if k not in out or when(row['at']) < when(out[k]['at']):
            out[k] = row
    return sorted(out.values(), key=lambda r: (when(r['at']), json.dumps(r.get(key))))


def write_rows(path, rows):
    """Atomic; True when the file changed."""
    body = ''.join(json.dumps(r, sort_keys=True) + '\n' for r in rows)
    with contextlib.suppress(OSError, UnicodeDecodeError), open(path, encoding='utf-8') as f:
        if f.read() == body:
            return False
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    part = os.path.join(os.path.dirname(path), f'.part-{os.getpid()}-{os.path.basename(path)}')
    try:
        with open(part, 'w', encoding='utf-8') as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(part)
        raise
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    for name, what in (('config', "the project's JSON file"), ('archive', 'the folder of exported rows'),
                       ('git', 'a checkout of the repository, fetched with its tags'),
                       ('cache', 'the --cache folder of ci_demand.py')):
        ap.add_argument(f'--{name}', required=True, help=what)
    ap.add_argument('--installs', action='append', default=[], help='a t3-golive journal.jsonl (repeatable)')
    ap.add_argument('--smoke', action='append', default=[], help='a JSONL file of smoke test results (repeatable)')
    ap.add_argument('--launches', action='append', nargs='+', default=[], metavar=('DIR', 'OWNER/NAME'),
                    help="a slot-filler's started/ folder, then that filler's config `repo`: the repository of a "
                         'record without one (none given: such a record is not counted; repeatable)')
    ap.add_argument('--max-requests', type=int, default=50)
    ap.add_argument('--max-wait', type=int, default=ci_demand.MAX_WAIT)
    ap.add_argument('--share-file', help="ci_demand.py's --share-file of this run")
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    problems, written = [], {}
    try:
        cfg, tags, not_from, module = read_config(args.config)
        project = cfg['project']
        paths = {k: os.path.join(args.archive, folder, project, f'{k}.jsonl') for k, folder in FILES.items()}
        for folder, *default in args.launches:     # before any GitHub read: a bad argument costs no request
            if len(default) > 1 or not all(REPO.match(r) for r in default):
                raise ValueError(f'--launches {shown(" ".join([folder, *default]))}: give a folder and at most one '
                                 'owner/name')
        api = ci_demand.Api(args.cache, args.max_requests, None, max_wait=args.max_wait, share_file=args.share_file)
        rels = releases(api, cfg['repo'], tags, module)
        history = History(args.git, [t for _, t, _ in rels], not_from, newest_number(api, cfg['repo']))
        released = released_rows(project, rels, history, problems, kept(paths['released'], 'released'))
        sources = [install_records(p, problems) for p in args.installs] + [smoke_records(p, problems) for p in args.smoke]
        seen = dict.fromkeys(('counted', 'otherRepository', 'noRepository'), 0)
        launches = []
        for folder, *default in args.launches:
            launches += launch_records(folder, cfg['repo'], (default or [None])[0], problems, seen)
    except ci_demand.Budget as e:
        print(f'export: stopped before writing: {shown(e)}; run it again later', file=sys.stderr)
        return 3
    except (ValueError, OSError, ci_demand.ApiError) as e:
        print(f'export: {shown(e)}', file=sys.stderr)
        return 2
    has_row = {r['release'] for r in released}
    # A recorded release GitHub no longer lists keeps its changes, so a switch that skips it must still verify it.
    # With `module` an id is its whole tag; without it the tag is not asked for.
    listed = {rid for _, _, rid in rels}
    pruned = [(when(r['at']), r['release'], r['release']) for r in released if r['release'] not in listed]
    every, of = sorted(rels + pruned), module_of(module)
    found = verified_at(every, sources, of)
    if module:
        alone = {rid: found[rid] for _, _, rid in pruned if rid in found and rid not in history.commit}
        found = {**alone, **deploys_verified(every, found, history.commit, of),
                 **deploys_verified(rels, found, history.commit, of)}   # a listed one never waits for a pruned one
    verified = merge(kept(paths['verified'], 'verified'), [
        {'project': project, 'event': 'verified', 'at': iso(at), 'release': rid}
        for rid, at in found.items() if rid in has_row], 'release')
    accepted = merge(kept(paths['accepted'], 'accepted'), accepted_rows(project, history.merged(), launches), 'change')
    try:
        for name, rows in (('released', released), ('verified', verified), ('accepted', accepted)):
            written[name] = {'rows': len(rows), 'changed': write_rows(paths[name], rows)}
    except OSError as e:
        print(f'export: {shown(e)}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({'project': project, 'releases': len(rels), 'files': written, 'launches': seen,
                          'problems': problems, 'requests': api.requests}, indent=1))
    else:
        print(f'{project}: ' + ', '.join(f'{n} {w["rows"]} rows' + (' (changed)' if w['changed'] else '')
                                         for n, w in written.items()) + f'; {api.requests} requests')
        if seen['noRepository']:
            print(f'  {seen["noRepository"]} launch records name no repository and their folder none: not counted')
        for p in problems:
            print(f'  {p}')
    return 3 if problems else 0


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    sys.exit(main())
