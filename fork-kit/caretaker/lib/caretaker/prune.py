"""prune: on every pass, deletes the branches and tags that nothing live uses (README, "Branch and tag pruning").

No ages: a ref goes as soon as nothing keeps it. Kept is the default branch, a protected branch, a name the config
keeps, an open PR's head or base, a branch checked out in a live worktree, the branch of an active Actions run, a
branch or tag a live agent's task or a queued item names, a tag a GitHub Release uses (unless its family says
"releases": "delete": then the Release goes with the tag), a tag in the newest N of its family, and a tag that a
pinned file names by name, by sha (its own or its commit's) or by the sha256 of a file of its Release. Pinned
files are read from repositories (for tags, including open PR heads that touch the paths), from files
on this machine and from commands (another machine's files over ssh): a repository one not read stops every
delete, a machine one not read (or read only in part) stops every tag delete in the repositories it pins. A tag
outside every configured family is never touched.

Every ref is deleted only on the pass AFTER the one that planned it, at the same sha (so a dry run, or the first
pass after an install, deletes nothing), only after its commits were fetched into a local archive repository, and
only when a read right before the delete still sees the planned sha and no open PR. Each delete is one line in
`<stateDir>/prune.jsonl` (append only, written before the delete: sha and archive ref, so it can be pushed back).
At most maxPerPass (or --max) deletes go per repository and pass, each tag family's oldest first; the rest wait.

Reads go through `CachedGet`: REST with ETags (a 304 costs no rate limit) and no GraphQL."""
import base64, calendar, concurrent.futures, fnmatch, glob, json, math, os, re, signal, subprocess, tempfile, time
import urllib.parse
from contextlib import ExitStack
from time import monotonic

import filler_work

from .gh import BudgetLow, GhError

ACTIVE_RUNS = ('in_progress', 'queued', 'waiting', 'requested', 'pending')
CACHE_V = 'v5 '          # bump when a projection below changes: a 304 must never return an old shape
MAX_PAGES = 30
MAX_PIN_FILES = 500
COMPARE_FILES = 300       # GitHub's compare lists at most this many files
TAG_PLAN_SECONDS = 120    # shared across repositories, checked between reads (each has its own timeout)
MAX_BLOB = 1_000_000
FAIL_LIMIT = 3            # GitHub refused a delete this often at one commit: stop trying until it moves
GONE_CAP = 2000           # deleted refs remembered per repository (a ref put back at the same commit stays)


MACHINE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
REPORT_HEAD = 'caretaker-report v1 worktrees\n'
PINS_HEAD = 'caretaker-report v1 pins\n'      # the same transport, a second payload: what `caretaker pins` prints
REPORT_END = b'caretaker-report v1 end '       # last line: the byte count of what came between (a cut-off payload
END_LINE = re.compile(rb'caretaker-report v1 end (\d+)\n')    # has none, or a count that does not match)
MAX_REPORT = 1_000_000


class PruneConfigError(Exception):
    pass


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def check_config(cfg, repos):
    """Fills defaults in cfg['prune'] and each repo's 'prune'; raises PruneConfigError."""
    p = cfg.get('prune')
    if p is None:
        return
    if not isinstance(p, dict) or p.get('mode', 'shadow') not in ('shadow', 'write'):
        raise PruneConfigError('"prune.mode" must be "shadow" or "write"')
    p.setdefault('mode', 'shadow')
    p.setdefault('maxPerPass', 25)
    p.setdefault('worktrees', [])
    p.setdefault('pins', [])
    p['archiveDir'] = os.path.expanduser(p.get('archiveDir') or os.path.join(cfg['stateDir'], 'archive'))
    if type(p['maxPerPass']) is not int or p['maxPerPass'] < 0:
        raise PruneConfigError('"prune.maxPerPass" must be a whole number')
    for s in p['worktrees']:
        if not isinstance(s, dict) or not isinstance(s.get('name'), str) or (
                not isinstance(s.get('globs'), list) and not isinstance(s.get('command'), list) and
                s.get('report') is not True):
            raise PruneConfigError('each prune.worktrees entry needs "name" and "globs" (a list), "command" (a list) '
                                   'or "report": true')
        if s.get('report') is True and not MACHINE.fullmatch(s['name']):
            raise PruneConfigError(f'prune.worktrees {s["name"]}: a "report" source\'s name is its folder: letters, '
                                   'digits, ".", "_" and "-" only')
        s.setdefault('required', True)
        s.setdefault('environments', [])
        if not isinstance(s['environments'], list) or not all(isinstance(x, str) and x for x in s['environments']):
            raise PruneConfigError(f'prune.worktrees {s["name"]}: "environments" must list T3 environment ids')
    for s in p['pins']:
        if not isinstance(s, dict):
            raise PruneConfigError('each prune.pins entry must be an object')
        if 'repo' in s:
            if 'report' in s:
                raise PruneConfigError('a prune.pins entry is a repository ("repo") or a machine ("report"), not both')
            if not re.fullmatch(r'[\w.-]+/[\w.-]+', s.get('repo') or '') or not isinstance(
                    s.get('paths'), list) or not s['paths']:
                raise PruneConfigError('a prune.pins repository entry needs "repo" (OWNER/NAME) and "paths" (a list)')
        elif not isinstance(s.get('name'), str) or not s['name'] or not (
                _str_list(s.get('globs')) or _str_list(s.get('names')) or _str_list(s.get('command')) or
                s.get('report') is True):
            raise PruneConfigError('each prune.pins entry needs "repo" and "paths", or "name" and "globs" / "names" '
                                   '(files or folder names on this machine), "command" (a list; prints the pinned '
                                   'text) or "report": true (what that machine pushes)')
        else:
            if 'command' in s and ('globs' in s or 'names' in s):
                raise PruneConfigError(f'prune.pins {s["name"]}: "command" or "globs"/"names", not both')
            if s.get('report') is True and (not MACHINE.fullmatch(s['name']) or any(
                    k in s for k in ('command', 'globs', 'names', 'maxAgeHours', 'timeoutSeconds'))):
                raise PruneConfigError(f'prune.pins {s["name"]}: a "report" source\'s name is its folder (letters, '
                                       'digits, ".", "_" and "-" only), with no "command", "globs", "names", '
                                       '"maxAgeHours" or "timeoutSeconds" (it counts only when fresh)')
            for k in ('globs', 'names'):
                if k in s and not _str_list(s[k]):
                    raise PruneConfigError(f'prune.pins {s["name"]}: "{k}" must be a list of globs')
            for k in ('timeoutSeconds', 'maxAgeHours'):
                if k in s and (type(s[k]) not in (int, float) or s[k] <= 0):
                    raise PruneConfigError(f'prune.pins {s["name"]}: "{k}" must be a number above 0')
            s.setdefault('repos', [])
            if not isinstance(s['repos'], list) or not all(
                    isinstance(x, str) and re.fullmatch(r'[\w.-]+/[\w.-]+', x) for x in s['repos']):
                raise PruneConfigError(f'prune.pins {s["name"]}: "repos" must be a list of OWNER/NAME')
        s.setdefault('required', True)
    for r in repos:
        rp = r.get('prune')
        if rp is None:
            continue
        if not isinstance(rp, dict):
            raise PruneConfigError(f'{r["name"]}: "prune" must be an object')
        rp.setdefault('branches', True)
        if rp['branches']:      # one delete path: a merged head goes through prune and all its keeps
            r['deleteMergedBranches'] = False
        rp.setdefault('keep', [])
        rp.setdefault('keepTags', [])
        rp.setdefault('tags', [])
        rp.setdefault('prRepos', [])
        if not isinstance(rp['prRepos'], list) or not all(
                isinstance(x, str) and re.fullmatch(r'[\w.-]+/[\w.-]+', x) for x in rp['prRepos']):
            raise PruneConfigError(f'{r["name"]}: "prRepos" must be a list of OWNER/NAME')
        for k in ('keep', 'keepTags'):
            if not isinstance(rp[k], list) or not all(isinstance(x, str) for x in rp[k]):
                raise PruneConfigError(f'{r["name"]}: "{k}" must be a list of names or globs')
        for f in rp['tags']:
            if not isinstance(f, dict) or not isinstance(f.get('match'), str) or type(
                    f.get('keep')) is not int or f['keep'] < 1 or f.get('order', 'date') not in ('date', 'name') or \
                    f.get('group', 'match') not in ('match', 'dir') or \
                    f.get('releases', 'keep') not in ('keep', 'delete'):
                raise PruneConfigError(f'{r["name"]}: each prune.tags entry needs "match", "keep" (>= 1), '
                                       '"order" date|name, "group" match|dir and "releases" keep|delete')
            f.setdefault('order', 'date')
            f.setdefault('group', 'match')
            f.setdefault('releases', 'keep')
        for f in rp['tags']:        # a Release may go only while a named source says what runs where, by sha256
            if f['releases'] != 'delete':
                continue
            src = next((s for s in p['pins'] if 'repo' not in s and s.get('name') == f.get('liveSource')), None)
            if src is None or not src.get('required') or r['repo'].lower() not in {x.lower() for x in src['repos']}:
                raise PruneConfigError(f'{r["name"]}: a "releases": "delete" family needs "liveSource": the name of '
                                       'a required machine pin source whose "repos" lists this repository (what runs '
                                       'where, by sha256): without one a live build\'s Release could go')
        if rp.get('archiveSeed'):
            rp['archiveSeed'] = os.path.expanduser(rp['archiveSeed'])


def _str_list(v):
    return isinstance(v, list) and bool(v) and all(isinstance(x, str) and x for x in v)


def _load(path, default):
    try:
        with open(path) as f:
            v = json.load(f)
        return v if isinstance(v, type(default)) else default
    except (OSError, ValueError):
        return default


def _save(path, data, unique=False):
    """Write whole, then one rename. unique: a temp file of its own (two `caretaker receive` may run at once)."""
    if unique:
        fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + '.', suffix='.part', dir=os.path.dirname(path))
        f = os.fdopen(fd, 'w')
    else:
        tmp = path + '.part'
        f = open(tmp, 'w')
    try:
        with f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.write('\n')
        os.replace(tmp, path)
    except BaseException:
        if unique and os.path.exists(tmp):
            os.unlink(tmp)
        raise


def q(name):
    return urllib.parse.quote(name, safe='/')


# --------------------------------------------------------------------------------------------- GitHub reads

class CachedGet:
    """GET with If-None-Match. The cache keeps only the projection a caller needs, keyed by path; a 304 returns it
    and costs no rate limit. Only the paths used this pass are kept (`kept()`)."""

    def __init__(self, gh, cache, fetch=None):
        self.gh = gh
        self.cache = cache if isinstance(cache, dict) else {}
        self.fetch = fetch or self._gh_fetch
        self.used = {}
        self.hits = 0
        self.prs = {}

    def _gh_fetch(self, path, etag):
        """(HTTP status, etag, JSON body) through `gh api --include`."""
        args = [path, '--include'] + (['-H', f'If-None-Match: {etag}'] if etag else [])
        try:
            p = self.gh.run(
                [*self.gh.reader(path), 'api', *args], capture_output=True, text=True, timeout=self.gh.timeout
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise GhError(f'gh api {path}: {e}')
        head, _, body = (p.stdout or '').replace('\r\n', '\n').partition('\n\n')
        m = re.match(r'HTTP/\S+ (\d{3})', head)
        code = int(m.group(1)) if m else 0
        if code == 304:
            return 304, etag, None
        if p.returncode != 0 or code != 200:
            err = (p.stderr or '').strip().splitlines()
            raise GhError(f'gh api {path}: {(err[-1] if err else f"HTTP {code}")[:300]}',
                          missing=code == 404 or 'HTTP 404' in (p.stderr or ''))
        try:
            data = json.loads(body) if body.strip() else None
        except ValueError:
            raise GhError(f'gh api {path}: an answer that is not JSON')
        tag = None
        for line in head.splitlines():
            if line.lower().startswith('etag:'):
                tag = line.split(':', 1)[1].strip()
        return 200, tag, data

    def get(self, path, project=lambda x: x, *, immutable=False, paths=None):
        key = CACHE_V + path
        if hasattr(self.gh, 'reader') and self.gh.reader(path)[0] == 'gh-as':
            key = CACHE_V + 'app ' + path
        if paths is not None:
            key += ' ' + json.dumps(paths)
        old = self.used.get(key, self.cache.get(key))
        if not isinstance(old, dict) or 'value' not in old:
            old = None
        if immutable and old is not None:
            self.used[key] = old
            return old['value']
        if old and not isinstance(old.get('etag'), str):
            old = None
        code, etag, data = self.fetch(path, (old or {}).get('etag'))
        if code == 304:
            if old is None:
                raise GhError(f'gh api {path}: 304 without a cached answer')
            self.hits += 1
            self.used[key] = old
            return old['value']
        self.gh.calls['rest'] += 1
        value = project(data)
        self.used[key] = {'etag': etag, 'value': value}
        return value

    def pages(self, path, project, key=None):
        """Every page of a list endpoint (per_page=100); a page that does not come is an error (never half)."""
        out = []
        sep = '&' if '?' in path else '?'

        def page_items(data):
            rows = data[key] if key else data
            if not isinstance(rows, list):
                raise GhError(f'{path}: missing list')
            return len(rows), project(rows)

        for page in range(1, MAX_PAGES + 1):
            data = self.get(f'{path}{sep}per_page=100&page={page}', page_items)
            n, items = data
            out += items
            if n < 100:
                return out
        raise GhError(f'{path}: more than {MAX_PAGES} pages')

    def open_prs(self, repo):
        if repo not in self.prs:
            self.prs[repo] = self.pages(f'repos/{repo}/pulls?state=open', lambda d: [
                {'n': x['number'], 'head': x['head']['ref'], 'base': x['base']['ref'],
                 'headSha': x['head'].get('sha'), 'baseSha': x['base'].get('sha'),
                 'same': ((x['head'].get('repo') or {}).get('full_name') or '').lower() == repo.lower()} for x in d])
        return self.prs[repo]

    def kept(self):
        return self.used


def _refs(data, prefix):
    if not isinstance(data, list):
        raise ValueError('not a list')
    return {x['ref'][len(prefix):]: [x['object']['sha'], x['object']['type']] for x in data
            if isinstance(x, dict) and str(x.get('ref', '')).startswith(prefix)}


def read_repo(cg, repo, rp, tags):
    """What GitHub says now about one repository. Raises GhError on any part not read (nothing is planned)."""
    info = cg.get(f'repos/{repo}', lambda d: {
        'default': d.get('default_branch'), 'name': d.get('full_name'), 'pages': bool(d.get('has_pages')),
        'parent': ((d.get('parent') or {}).get('full_name'))})
    if not info.get('default'):
        raise GhError('no default branch in the answer')
    if (info.get('name') or '').lower() != repo.lower():   # renamed or moved: every "same repository" test is off
        raise GhError(f'GitHub calls it {info.get("name")}: fix "repo" in the config')
    heads = cg.get(f'repos/{repo}/git/matching-refs/heads/', lambda d: _refs(d, 'refs/heads/'))
    protected = set(cg.pages(f'repos/{repo}/branches?protected=true', lambda d: [x['name'] for x in d]))
    prs = cg.open_prs(repo)
    runs = set()
    for got in par(lambda st: cg.pages(f'repos/{repo}/actions/runs?status={st}', lambda d: [
            x.get('head_branch') for x in d if x.get('head_branch')], key='workflow_runs'), ACTIVE_RUNS):
        runs |= set(got)
    if info['pages']:       # the branch GitHub Pages publishes from has no PR and must stay
        pg = cg.get(f'repos/{repo}/pages', lambda d: ((d or {}).get('source') or {}).get('branch'))
        if pg:
            protected.add(pg)
    pr_repos = [x for x in [info.get('parent')] + list(rp.get('prRepos') or []) if x and x.lower() != repo.lower()]
    out = {'default': info['default'], 'heads': heads, 'protected': protected, 'prs': prs, 'runs': runs,
           'prRepos': pr_repos}
    if rp['tags']:
        out['tags'] = tags
        out['files'] = {}
        out['releaseIds'] = releases(cg, repo, out['files'])
        out['released'] = set(out['releaseIds'])
    return out


def releases(cg, repo, files=None):
    """{tag name: [release id, ...]} of every Release, drafts too (one projection: CachedGet keys by path). files
    (a dict) gets {tag name: [each file's sha256, or None where GitHub gave none]}."""
    out = {}
    for tag, rid, digests in cg.pages(f'repos/{repo}/releases', lambda d: [[x['tag_name'], x['id'], [
            _sha256(a.get('digest')) for a in x.get('assets') or []]] for x in d]):
        out.setdefault(tag, []).append(rid)
        if files is not None:
            files.setdefault(tag, []).extend(digests)
    return out


def _sha256(digest):
    """The hex of a Release file's "sha256:<hex>" digest, or None."""
    m = re.fullmatch(r'sha256:([0-9a-f]{64})', (digest or '').lower())
    return m.group(1) if m else None


def open_elsewhere(cg, owner, pr_repos, branch, get=None):
    """The first other repository (the fork's parent, prRepos) with an open PR from owner:branch, or None. A read
    that fails raises (nothing is deleted)."""
    for other in pr_repos:
        path = f'repos/{other}/pulls?state=open&head={q(owner + ":" + branch)}&per_page=5'
        got = get(path) if get else cg.get(path, lambda d: len(d or []))
        if (len(got) if isinstance(got, list) else got) or not isinstance(got, (list, int)):
            return other
    return None


def head_prs(cg, repo, branch):
    owner = repo.split('/')[0]
    return cg.pages(f'repos/{repo}/pulls?state=all&head={q(owner + ":" + branch)}', lambda d: [
        {'n': x['number'], 'sha': x['head']['sha'], 'state': x['state'], 'merged': bool(x.get('merged_at'))}
        for x in d])


def tag_date(gh, repo, sha, typ, dates):
    """When a tag was made: the tagger's date (annotated) or its commit's date. Kept by sha (they never change)."""
    if sha in dates:
        return dates[sha]
    if typ == 'tag':
        d = gh.rest('GET', f'repos/{repo}/git/tags/{sha}')
        when = ((d or {}).get('tagger') or {}).get('date')
    else:
        d = gh.rest('GET', f'repos/{repo}/git/commits/{sha}')
        when = ((d or {}).get('committer') or {}).get('date')
    if not when:
        raise GhError(f'no date for {sha[:12]}')
    dates[sha] = calendar.timegm(time.strptime(when[:19], '%Y-%m-%dT%H:%M:%S'))
    return dates[sha]


def _pin_paths(pattern):
    """Like glob (non-recursive), but a directory we cannot list must not silently lose some of the pins."""
    folder, part = os.path.split(pattern)
    parents = _pin_paths(folder) if glob.has_magic(folder) else [folder]
    for parent in parents:
        if not glob.has_magic(part):
            path = os.path.join(parent, part)
            try:
                os.lstat(path)
            except (FileNotFoundError, NotADirectoryError):
                continue
            yield path
            continue
        try:
            entries = os.listdir(parent or '.')
        except NotADirectoryError:
            continue
        for name in sorted(fnmatch.filter(entries, part)):
            if part.startswith('.') or not name.startswith('.'):
                yield os.path.join(parent, name)


def local_pin_text(globs, names=(), max_age_s=None, now=None):
    """The pinned text on this machine: each file a glob in `globs` matches, whole, and the path of each entry a
    glob in `names` matches (a kit installer keeps installed releases in <libexec>/versions/<sha>/, so the
    folder name is the pin). Raises OSError when any one glob matches nothing (a moved file or a typo must not read
    as "nothing pinned there"), a `globs` match is a folder (only its name would be read, not what it holds), a
    file is not read, or, with max_age_s, a file is older than that (a machine that stopped reporting)."""
    texts, n, name_bytes = [], 0, 0
    now = time.time() if now is None else now
    for g, whole in [(g, True) for g in globs] + [(g, False) for g in names]:
        matched = False
        for path in _pin_paths(os.path.expanduser(g)):
            matched = True
            if not whole:
                # The file cap bounds opens and whole-file reads. Names cost only their text, like command output.
                name_bytes += len(os.fsencode(path)) + 1
                if name_bytes > MAX_PIN_FILES * MAX_BLOB:
                    raise OSError('too much pinned path text')
                texts.append(path)
                continue
            n += 1
            if n > MAX_PIN_FILES:
                raise OSError(f'more than {MAX_PIN_FILES} pinned files')
            if os.path.isdir(path):
                raise OSError(f'{path} is a folder (list its files, or name it under "names")')
            st = os.stat(path)
            if st.st_size > MAX_BLOB:
                raise OSError(f'{path} is over {MAX_BLOB} bytes')
            if max_age_s is not None and now - st.st_mtime > max_age_s:
                raise OSError(f'{path} is older than {max_age_s // 3600:g} hours')
            with open(path, encoding='utf-8', errors='replace') as f:
                texts.append(f.read())
        if not matched:
            raise OSError(f'{g} matched nothing')
    return '\n'.join(texts)


def _machine_pins(s, run_cmd, machines_dir=None, since=None, now=None):
    if s.get('report') is True:
        if not machines_dir:
            raise OSError('no machines folder')
        return report_pins(machines_dir, s['name'], since, now)
    if s.get('command'):
        p = run_cmd(s['command'], capture_output=True, text=True, timeout=s.get('timeoutSeconds', 60))
        if p.returncode != 0:
            raise OSError(f'exit {p.returncode}: {(p.stderr or "").strip()[-200:]}')
        if not (p.stdout or '').strip():
            raise OSError('the command printed nothing')
        if len(p.stdout) > MAX_PIN_FILES * MAX_BLOB:
            raise OSError('the command printed too much')
        return p.stdout
    age = s.get('maxAgeHours')
    return local_pin_text(s.get('globs') or [], s.get('names') or [], None if age is None else age * 3600)


def pin_texts(gh, cg, pins, blob_dir, run_cmd=subprocess.run, machines_dir=None, since=None, now=None, seen=None):
    """(text, notes, unread): the text of every file under each repository pin source's paths (blobs kept by sha
    on disk: a blob never changes), and of each machine source (files here, a command's output, or what a machine
    pushed: a "report" source, fresh only when it arrived after `since`, the previous pass's start). A repository
    source not read raises (nothing is deleted). A required machine source not read goes into unread: {repository
    it pins (its "repos"; '*' for all): why}, and no tag of those repositories is deleted; one with "required":
    false is left out with a note. seen (a set): the blob shas read, each blob's text once."""
    texts, notes, unread = [], [], {}
    os.makedirs(blob_dir, mode=0o700, exist_ok=True)
    for s in pins:
        if 'repo' not in s:
            try:
                texts.append(_machine_pins(s, run_cmd, machines_dir, since, now))
            except (OSError, subprocess.TimeoutExpired) as e:
                if s.get('required', True):
                    for x in s.get('repos') or ['*']:
                        unread[x.lower()] = f'pinned files {s["name"]}: {e}'
                else:
                    notes.append(f'pinned files {s["name"]}: {e} (not required)')
            continue
        texts.extend(_repo_pins(gh, cg, s['repo'], s['paths'], s.get('ref') or 'HEAD', blob_dir, seen=seen))
    return '\n'.join(texts), notes, unread


def _under(path, paths):
    return any(path == p or path.startswith(p.rstrip('/') + '/') for p in paths)


def _repo_pins(gh, cg, repo, paths, ref, blob_dir, immutable=False, seen=None):
    def select(data):
        if data['truncated'] is not False or not isinstance(data['tree'], list):
            raise GhError(f'{repo}: incomplete file tree')
        files = []
        for x in data['tree']:
            if x['type'] == 'blob' and _under(x['path'], paths):
                if not re.fullmatch('[0-9a-f]{40}', x['sha']) or not 0 <= x['size'] <= MAX_BLOB:
                    raise GhError(f'{repo}: invalid or oversized pinned file {x["path"]}')
                files.append([x['sha'], x['size']])
        if len(files) > MAX_PIN_FILES:
            raise GhError(f'{repo}: more than {MAX_PIN_FILES} pinned files')
        return files

    files = cg.get(f'repos/{repo}/git/trees/{q(ref)}?recursive=1', select, paths=paths, immutable=immutable)
    for sha, size in files:
        if seen is not None:
            if sha in seen:       # its text is in this read already (most PR heads share most blobs)
                continue
            seen.add(sha)
        f = os.path.join(blob_dir, sha)
        try:
            with open(f, 'rb') as fh:
                raw = fh.read()
        except OSError:
            raw = None
        if raw is None or len(raw) != size:
            d = gh.rest('GET', f'repos/{repo}/git/blobs/{sha}')
            if not isinstance(d, dict) or not isinstance(d.get('content'), str):
                raise GhError(f'{repo}: missing pinned blob {sha}')
            raw = base64.b64decode(''.join(d['content'].split()), validate=True)
            if len(raw) != size:
                raise GhError(f'{repo}: incomplete pinned blob {sha}')
            with open(f + '.part', 'wb') as fh:
                fh.write(raw)
            os.replace(f + '.part', f)
        yield raw.decode('utf-8', 'replace')


def _changed_paths(data):
    """The paths a comparison changes, or None when GitHub may have left some out (it lists at most 300 files):
    such a pull request counts as touching every pinned path, it never stops other tag deletes."""
    files = data['files']
    if not isinstance(files, list):
        raise GhError('PR file comparison without a file list')
    if len(files) >= COMPARE_FILES:
        return None
    paths = [f['filename'] for f in files] + [f['previous_filename'] for f in files if 'previous_filename' in f]
    if not all(isinstance(path, str) and path for path in paths):
        raise GhError('invalid PR file path')
    return paths


def read_tag_pins(gh, cg, sources, blob_dir, pins, work, agents, names, seen=None):
    """Pinned text, live agent work and the pinned files at each open PR head that changes a pinned path, as one
    index. seen: the blob shas whose text is in pins already. Compare immutable commits so a push cannot pair one
    head's paths with another head's files."""
    gaps = getattr(work, 'gaps', None)
    if gaps is None or gaps:
        raise GhError('slot-filler work or live agents read only in part: ' + '; '.join((gaps or ['unknown'])[:3]))
    if agents is None:
        raise GhError('live agents or slot-filler work unknown')
    names, seen = list(names), set() if seen is None else seen
    texts = []
    for s in sources:
        if 'repo' not in s:
            continue
        repo, paths = s['repo'], s['paths']
        heads = set()
        for pr in cg.open_prs(repo):
            base, head = pr['baseSha'], pr['headSha']
            if not all(re.fullmatch('[0-9a-f]{40}', v or '') for v in (base, head)):
                raise GhError(f'{repo}: missing PR base or head sha')
            if head in heads:
                continue
            changed = cg.get(f'repos/{repo}/compare/{base}...{head}?per_page=1', _changed_paths, immutable=True)
            if changed is None or any(_under(path, paths) for path in changed):
                heads.add(head)
                texts.extend(_repo_pins(gh, cg, repo, paths, head, blob_dir, immutable=True, seen=seen))
    return TagPins(pins, names).add(TagPins('\n'.join(texts), names, 'named in a pinned file at an open PR head')).add(
        TagPins(agents, names, 'named by live agent work'))


# --------------------------------------------------------------------------------------------- live use

def _porcelain(text, busy=None):
    """Branches checked out in `git worktree list --porcelain`. A detached worktree in the middle of a rebase or
    bisect still has its branch: busy(path) returns it (git does not print it)."""
    out, cur = set(), {}
    for line in (text or '').splitlines() + ['']:
        if not line.strip():
            if cur.get('branch') and not cur.get('prunable'):
                out.add(cur['branch'])
            elif cur.get('detached') and not cur.get('prunable') and busy and cur.get('path'):
                out |= busy(cur['path'])
            cur = {}
        elif line.startswith('worktree '):
            cur['path'] = line[9:].strip()
        elif line.startswith('branch '):
            cur['branch'] = line[7:].strip().removeprefix('refs/heads/')
        elif line.strip() == 'detached':
            cur['detached'] = True
        elif line.startswith('prunable'):
            cur['prunable'] = True
    return out


def _busy(path):
    """The branch a detached worktree is rebasing or bisecting (read from its git folder)."""
    try:
        g = os.path.join(path, '.git')
        if os.path.isfile(g):
            with open(g) as fh:
                t = fh.readline().strip()[7:].strip()
            g = t if os.path.isabs(t) else os.path.join(path, t)
        out = set()
        for f in ('rebase-merge/head-name', 'rebase-apply/head-name', 'BISECT_START'):
            try:
                with open(os.path.join(g, f)) as fh:
                    v = fh.read().strip()
            except OSError:
                continue
            if v and v != 'detached HEAD' and not re.fullmatch(r'[0-9a-f]{40,64}', v):
                out.add(v.removeprefix('refs/heads/'))
        return out
    except OSError:
        return set()


def _common_dir(d):
    """The shared git folder of a checkout, read from its files (no git call per folder), or None for a folder
    whose .git file points at a worktree entry git has pruned: git has no branch for it, so it holds none."""
    f = os.path.join(d, '.git')
    if os.path.isdir(f):
        return os.path.realpath(f)
    with open(f) as fh:
        line = fh.readline().strip()
    if not line.startswith('gitdir:'):
        raise OSError(f'{os.path.basename(d)}: .git is not a gitdir file')
    target = line[7:].strip()
    target = os.path.realpath(target if os.path.isabs(target) else os.path.join(d, target))
    if not os.path.isdir(target):
        return None
    cf = os.path.join(target, 'commondir')
    if os.path.isfile(cf):
        with open(cf) as fh:
            c = fh.read().strip()
        return os.path.realpath(c if os.path.isabs(c) else os.path.join(target, c))
    return target


def _git(args, timeout=60):
    """git in its own process group: when it is stuck the whole group goes (a fetch's remote helper and index-pack
    too), so nothing keeps writing into the archive after the pass moved on. Windows (where `caretaker worktrees`
    and `caretaker report` run too) has no process groups or killpg: there taskkill ends git's whole tree."""
    win = os.name == 'nt'
    p = subprocess.Popen(['git', *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         **({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
                            if win else
                            {'start_new_session': True}))
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(p, win)
        p.communicate()
        raise
    return subprocess.CompletedProcess(p.args, p.returncode, out, err)


def _kill_tree(p, win):
    try:
        if win:
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(p.pid)], capture_output=True,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        else:
            os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        p.kill()          # taskkill missing or refused, or the group already gone: at least git itself
    except OSError:
        pass


def _fixed_folder(g):
    """The part of a folder glob before its first wildcard (the whole path when it has none)."""
    parts = g.replace('\\', '/').split('/')
    for i, p in enumerate(parts):
        if glob.has_magic(p):
            return '/'.join(parts[:i]) or ('/' if i else '.')
    return g


def glob_branches(globs):
    """Branches held by the checkouts these folder globs match (their worktrees, a rebase or bisect in progress, and
    the remote name a local branch tracks). A git call that fails, or a glob whose fixed folder is missing (moved, a
    typo), is an error. An existing folder with no checkout in it is an answer: nothing is checked out there."""
    got, seen = set(), set()
    for g in globs:
        g = os.path.expanduser(g)
        if not os.path.isdir(_fixed_folder(g)):
            raise OSError(f'{_fixed_folder(g)} (from {g}) is not a folder')
        for d in sorted(glob.glob(g)):
            if not os.path.isdir(d) or not os.path.exists(os.path.join(d, '.git')):
                continue
            common = _common_dir(d)
            if common is None or common in seen:
                continue
            seen.add(common)
            w = _git(['--git-dir', common, 'worktree', 'list', '--porcelain'])
            u = _git(['--git-dir', common, 'for-each-ref', '--format=%(refname:short)%00%(upstream:short)',
                      'refs/heads'])
            if w.returncode != 0 or u.returncode != 0:
                raise OSError(f'{os.path.basename(d)}: git worktree list failed')
            local = _porcelain(w.stdout, _busy)
            got |= local
            for line in u.stdout.splitlines():   # a worktree's local name can track another remote name
                ln, _, up = line.partition('\0')
                if ln in local and '/' in up:
                    got.add(up.split('/', 1)[1])
    return got


def worktrees_text(globs):
    """`caretaker worktrees GLOB...` for a "command" source on another machine: what glob_branches finds, printed
    as `git worktree list --porcelain` (one block per branch), so a rebase there counts too."""
    got = glob_branches(globs)
    return ''.join(f'worktree {globs[0]}\nbranch refs/heads/{b}\n\n' for b in sorted(got)) or \
        f'worktree {globs[0]}\ndetached\n\n'


def payload(head, text):
    """What `caretaker report` sends: the first line, the text, and an end line with the text's byte count."""
    body = text.encode('utf-8', 'replace')       # a file name that is not UTF-8 never stops the report
    return head.encode() + body + REPORT_END + b'%d\n' % len(body)


def _unwrap(data, head):
    """The text between `head` and the end line, or None when the end line is missing or its count does not match
    (ssh cut, or the reporter killed, part way: half a list must never read as the whole one)."""
    rest = data[len(head):]
    i = rest.rfind(REPORT_END)
    if i < 0 or not END_LINE.fullmatch(rest[i:]) or int(END_LINE.fullmatch(rest[i:]).group(1)) != i:
        return None
    return rest[:i].decode('utf-8', 'replace')


def _drop_old_parts(d, now, age_s=600):
    """Temp files a killed `receive` left (each has its own name, so none is ever written over)."""
    for f in glob.glob(os.path.join(glob.escape(d), '*.part')):
        try:
            if now - os.stat(f).st_mtime > age_s:
                os.unlink(f)
        except OSError:
            pass


def receive(machines_dir, sources, name, data, now, pin_sources=()):
    """`caretaker receive NAME` (another machine's pinned ssh command; its `caretaker report` sends the payload):
    stores that machine's worktree list as `<machines_dir>/<NAME>/worktrees.json`, or (first line PINS_HEAD) its
    pinned text as `pins.json`, with this machine's clock as "received". Only a configured "report" source (worktree
    or pin), one payload of at most MAX_REPORT bytes that ends with its end line (byte count matching), and lists a
    worktree, or holds pinned text that is not empty; the file is replaced in one rename, so a pass never reads half
    of it. A pins payload refused from a configured machine replaces its pins.json with the reason (its pins are
    unknown from then on, not the last good ones). Returns what was stored, in words."""
    if isinstance(data, str):
        data = data.encode()
    d = os.path.join(machines_dir, name)
    if data.startswith(PINS_HEAD.encode()):
        if not any(s.get('report') is True and s.get('name') == name for s in pin_sources):
            raise ValueError(f'{name} is not a "report" pin source in this config')
        text = None if len(data) > MAX_REPORT else _unwrap(data, PINS_HEAD.encode())
        why = f'more than {MAX_REPORT} bytes' if len(data) > MAX_REPORT else \
            'cut off on the way (no end line, or its byte count does not match)' if text is None else \
            'the pins report is empty (its pins could not be read there)' if not text.strip() else None
        os.makedirs(d, mode=0o700, exist_ok=True)
        _drop_old_parts(d, now)
        _save(os.path.join(d, 'pins.json'), {'received': now, 'error': why} if why else {'received': now, 'pins': text},
              True)
        if why:
            raise ValueError(why)
        return f'{len(text)} bytes of pins'
    if not any(s.get('report') is True and s['name'] == name for s in sources):
        raise ValueError(f'{name} is not a "report" worktree source in this config')
    if len(data) > MAX_REPORT:
        raise ValueError(f'more than {MAX_REPORT} bytes')
    if not data.startswith(REPORT_HEAD.encode()):
        raise ValueError('not a caretaker worktrees report (first line)')
    text = _unwrap(data, REPORT_HEAD.encode())
    if text is None:
        raise ValueError('cut off on the way (no end line, or its byte count does not match)')
    if not any(line.startswith('worktree ') for line in text.splitlines()):
        raise ValueError('the report lists no worktree')
    os.makedirs(d, mode=0o700, exist_ok=True)
    _drop_old_parts(d, now)
    _save(os.path.join(d, 'worktrees.json'), {'received': now, 'worktrees': text}, True)
    return f'{len(_porcelain(text))} branches'


def _pushed(machines_dir, name, kind, since, now=None):
    """A machine's last pushed `kind` (worktrees, pins) if it arrived after `since` (the start of the previous pass:
    a machine that stopped reporting is unknown, not "nothing there"), and not after the clock now (a report stamped
    while this host's clock ran ahead would otherwise stay "fresh" after the clock is put right). `now` may be a
    function: it is called after the file is read, so a report that landed while the pass read other sources counts."""
    path = os.path.join(machines_dir, name, f'{kind}.json')
    try:
        with open(path, encoding='utf-8') as f:
            r = json.load(f, parse_int=float)    # a huge whole number reads as inf (refused), never OverflowError
    except FileNotFoundError:
        raise OSError(f'no {kind} report from that machine yet') from None
    except (ValueError, RecursionError) as e:
        raise OSError(f'{kind} report unreadable: {e}') from None
    if not isinstance(r, dict) or not isinstance(r.get('received'), (int, float)) or not math.isfinite(r['received']):
        raise OSError(f'{kind} report unreadable: wrong shape')
    if r.get('error'):
        raise OSError(f'its last {kind} report was refused: {r["error"]}')
    if not isinstance(r.get(kind), str):
        raise OSError(f'{kind} report unreadable: wrong shape')
    if not isinstance(since, (int, float)):
        raise OSError('no earlier pass to compare its report with')
    if r['received'] <= since:     # since: the newest stamp the previous pass allowed; a report counts in one pass
        raise OSError(f'its last {kind} report ({iso(r["received"])}) came before the previous pass ({iso(since)}): '
                      'it stopped reporting')
    limit = now() if callable(now) else time.time() if now is None else now     # the clock at read time
    if r['received'] > limit:
        raise OSError(f'its last {kind} report is stamped {iso(r["received"])}, after now: a clock ran ahead')
    return r[kind]


def report_pins(machines_dir, name, since, now=None):
    """A "report" pin source: the pinned text the machine last pushed, if fresh (see _pushed) and not empty."""
    text = _pushed(machines_dir, name, 'pins', since, now)
    if not text.strip():
        raise OSError('the pins report is empty')
    return text


def report_branches(machines_dir, name, since, now=None):
    """A "report" source: the branches in the machine's last pushed list, if fresh (see _pushed)."""
    text = _pushed(machines_dir, name, 'worktrees', since, now)
    if 'worktree ' not in text:
        raise OSError('the report listed no worktree')
    return _porcelain(text)


def worktree_branches(sources, cached, run_cmd=subprocess.run, machines_dir=None, since=None, now=None):
    """(branch names, errors, new cache). A required source that fails, or that finds no worktree at all (a moved
    folder, a typo, a command that printed nothing, a machine whose report did not arrive since the previous pass),
    leaves the set unknown (None): no branch is deleted. No source at all is unknown too. The cache only shows the
    last good list."""
    names, errs, cache, unknown = set(), [], dict(cached or {}), not sources
    if not sources:
        errs.append('no worktree source configured')
    for s in sources:
        try:
            got = set()
            if s.get('command'):
                p = run_cmd(s['command'], capture_output=True, text=True, timeout=s.get('timeoutSeconds', 60))
                if p.returncode != 0:
                    raise OSError(f'exit {p.returncode}: {(p.stderr or "").strip()[-200:]}')
                if 'worktree ' not in (p.stdout or ''):
                    raise OSError('the command listed no worktree')
                got = _porcelain(p.stdout)
            if s.get('report') is True:
                if not machines_dir:
                    raise OSError('no machines folder')
                got |= report_branches(machines_dir, s['name'], since, now)
            if s.get('globs'):
                got |= glob_branches(s['globs'])
            cache[s['name']] = sorted(got)
            names |= got
        except (OSError, subprocess.TimeoutExpired) as e:
            names |= set(cache.get(s['name']) or [])
            if s.get('required', True):
                errs.append(f'worktrees {s["name"]}: {e}; no branch is deleted this pass')
                unknown = True
            else:
                errs.append(f'worktrees {s["name"]}: {e} (not required: its last list used)')
    return (None if unknown else names), errs, cache


def agent_text(work):
    """The text of what agents work on now: live children's titles, queued items, live started items. None when T3
    could not be asked (nothing is known: no branch or tag is deleted)."""
    if work is None or work.live is None or not getattr(work, 'parents', None):
        return None
    qd = getattr(work, 'queue_dir', None)
    if qd and not os.path.isdir(qd):          # a moved queue folder is unknown, not empty
        return None
    parts = list(work.live_titles)
    for _where, _p, it in work.items:
        parts += [str(it.get('title') or ''), work.instructions(it)]
    for it in work.started:
        parts += [str(it.get('title') or ''), work.instructions(it, started=True)]
    return None if work.gaps else '\n'.join(parts)


def _word(c):
    return c.isalnum() or c == '_'


def names_in(text, name):
    """Is name in text as a whole ref name: not inside a longer name (a '/' before it is fine: origin/name). Plain
    find, not a regex: the pinned text can be megabytes and this runs once per branch."""
    if not text or not name:
        return False
    i, n = text.find(name), len(name)
    while i >= 0:
        b = text[i - 1] if i else ' '
        e = text[i + n] if i + n < len(text) else ' '
        if not (_word(b) or b in '.-') and not (_word(e) or e in '/-'):
            return True
        i = text.find(name, i + 1)
    return False


def par(fn, items, n=8):
    """fn over items, n at a time (each is one `gh api` process), results in order; the first error is raised."""
    items = list(items)
    if len(items) < 2:
        return [fn(x) for x in items]
    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as ex:
        return list(ex.map(fn, items))


PIN_HEX = re.compile(r'(?<![0-9a-fA-F])(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})(?![0-9a-fA-F])')


class TagPins:
    """One index per read of the pinned files, including the fresh read after an archive."""

    def __init__(self, text, names, why='named in a pinned file'):
        self.hashes = {m[0].lower() for m in PIN_HEX.finditer(text)}
        self.names = set()
        self.why = {}         # name -> which kind of source named it first
        # A name may start anywhere, even inside another name. Walk backwards from each possible end
        # through a tree of reversed names, recording every match (e.g. both v1 and kit/v1).
        ends = {}
        for name in names:
            node = ends
            for char in reversed(name):
                node = node.setdefault(char, {})
            node[None] = name
        if not ends:
            return
        boundary = '[' + re.escape(''.join(ends)) + '](?![A-Za-z0-9])'
        for match in re.finditer(boundary, text):
            i = match.start()
            node = ends[match[0]]
            while node:
                if None in node:
                    self.names.add(node[None])
                    self.why.setdefault(node[None], why)
                if not i:
                    break
                i -= 1
                node = node.get(text[i])

    def add(self, other):
        self.hashes |= other.hashes
        self.names |= other.names
        for n, why in other.why.items():
            self.why.setdefault(n, why)
        return self

    def has_sha(self, sha):
        if not PIN_HEX.fullmatch(sha):
            raise GhError('invalid pin hash')
        return sha.lower() in self.hashes


HEX64 = re.compile(r'(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])')


def peel(gh, repo, sha, typ, cache, hashes=None):
    """The commit an annotated tag points to (kept by tag sha: a tag object never changes). hashes (a set) gets every
    sha256 its tag messages name (a release tag's `jar: <file> sha256=<hex>` lines: what it shipped, Release or not)."""
    for _ in range(4):
        if typ != 'tag':
            return sha
        c = cache.get(sha)
        if not (isinstance(c, list) and len(c) == 3 and isinstance(c[0], str) and re.fullmatch(r'[0-9a-f]{40}', c[0])
                and isinstance(c[1], str) and isinstance(c[2], list) and all(
                    isinstance(x, str) and HEX64.fullmatch(x) for x in c[2])):
            d = gh.rest('GET', f'repos/{repo}/git/tags/{sha}')     # not cached, an older state file or an odd one
            o = (d or {}).get('object') or {}
            msg = (d or {}).get('message')
            if not re.fullmatch(r'[0-9a-f]{40}', o.get('sha') or '') or not o.get('type') or not isinstance(msg, str):
                raise GhError(f'no object or message for tag {sha[:12]}')
            cache[sha] = [o['sha'], o['type'], sorted(set(HEX64.findall(msg.lower())))]
        if hashes is not None:
            hashes.update(cache[sha][2])
        sha, typ = cache[sha][:2]
    raise GhError('a tag of a tag of a tag')


def pin_why(pins, gh, repo, name, sha, typ, peeled, files):
    """Why pinned text keeps this tag, or None: its name, its sha or its commit's, the sha256 of a file of its
    Release, or a sha256 its tag message names. Raises when its commit is not read (a sha pin could hold it)."""
    if name in pins.names:
        return pins.why[name]
    hashes = set()
    commit = peel(gh, repo, sha, typ, peeled, hashes)
    if pins.has_sha(sha) or pins.has_sha(commit):
        return 'its sha is in a pinned file'
    if any(x and pins.has_sha(x) for x in files):
        return 'a file of its GitHub Release is in a pinned file (by sha256)'
    if any(pins.has_sha(x) for x in sorted(hashes)):
        return 'a sha256 its tag message names is in a pinned file'
    return None


def tag_family(rp, name):
    """The first prune.tags family a tag name matches, with its index, or (None, None)."""
    for i, f in enumerate(rp['tags']):
        if fnmatch.fnmatchcase(name, f['match']):
            return i, f
    return None, None


VERSION = re.compile(r'v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?')


def _version(name):
    """A sort key for a version tag's last part (v1.2.3, v1.2.3-rc1, v1.2.3+build): numbers first, a release
    above its pre-releases, build metadata ignored (two builds of one version tie). None when it is no version."""
    head, _, leaf = name.rpartition('/')
    m = VERSION.fullmatch(leaf)
    if not m:
        return None
    pre = m.group(2)
    return head, tuple(int(x) for x in m.group(1).split('.')), pre is None, tuple(_natural(pre or ''))


def _natural(s):
    return [(0, int(x), '') if x.isdigit() else (1, 0, x) for x in re.split(r'(\d+)', s)]


# --------------------------------------------------------------------------------------------- the plan

def _held(name, sha, kind, held):
    """Why a ref is held back by the pass history (held: {'gone': {ref: [sha, time]}, 'failed': {ref: [sha, n]}};
    a gone entry [sha, time, 'deleting'] is a DELETE not known to have gone out, and holds nothing)."""
    ref = f'{kind}/{name}'
    g = (held.get('gone') or {}).get(ref)
    if isinstance(g, list) and len(g) == 2 and g[0] == sha:
        return 'put back after a delete (same commit)'
    f = (held.get('failed') or {}).get(ref)
    if isinstance(f, list) and len(f) == 2 and f[0] == sha and isinstance(f[1], int) and f[1] >= FAIL_LIMIT:
        return (f'its delete failed {f[1]} times at this commit (GitHub refused it or the archive missed it): '
                'held until the ref moves or its entry leaves prune-held.json')
    return None


def plan_branches(r, seen, cg, live, why_cache=None, held=None):
    """[(name, sha, why)] to delete and {name: why kept}. The open-PR list decides; the PR history of a branch
    only names the reason, so it is read once per branch tip (why_cache: {name: [sha, why]})."""
    why_cache = {} if why_cache is None else why_cache
    held = held or {}
    owner = r['repo'].split('/')[0]
    rp, repo = r['prune'], r['repo']
    keep_pat = list(rp['keep']) + list(r.get('protectedBranches') or [])
    heads_open = {p['head'] for p in seen['prs'] if p['same']}
    bases_open = {p['base'] for p in seen['prs']}
    out, kept, left = [], {}, []
    for name, (sha, _t) in sorted(seen['heads'].items()):
        why = None
        if name == seen['default']:
            why = 'default branch'
        elif name in seen['protected']:
            why = 'protected'
        elif any(fnmatch.fnmatchcase(name, p) for p in keep_pat):
            why = 'kept by config'
        elif name in heads_open:
            why = 'open PR'
        elif name in bases_open:
            why = 'base of an open PR'
        elif name in live['worktrees']:
            why = 'live worktree'
        elif name in seen['runs']:
            why = 'active Actions run'
        elif names_in(live['agents'], name):
            why = 'named by live agent work'
        elif names_in(live.get('pins') or '', name):
            why = 'named in a pinned file'
        else:
            why = _held(name, sha, 'heads', held)
        if why:
            kept[name] = why
            continue
        left.append((name, sha))
    if seen.get('prRepos'):        # a fork's PR to its parent: one read per branch (304 when unchanged), 8 at a time
        others = par(lambda x: open_elsewhere(cg, owner, seen['prRepos'], x[0]), left)
        for (name, _sha), other in zip(list(left), others):
            if other:
                kept[name] = f'open PR in {other}'
                left.remove((name, _sha))
    for name, sha in left:
        hit = why_cache.get(name)
        if isinstance(hit, list) and len(hit) == 2 and hit[0] == sha:
            out.append((name, sha, hit[1]))
            continue
        prs = head_prs(cg, repo, name)
        at = [p for p in prs if p['sha'] == sha]
        if any(p['state'] == 'open' for p in at):
            kept[name] = 'open PR'
            continue
        m = [p for p in at if p['merged']]
        c = [p for p in at if not p['merged']]
        why = (f'PR #{m[0]["n"]} merged' if m else f'PR #{c[0]["n"]} closed' if c else
               f'no PR at this commit (PR #{prs[0]["n"]} is older)' if prs else 'no PR, nothing live uses it')
        why_cache[name] = [sha, why]
        out.append((name, sha, why))
    for name in [n for n in why_cache if n not in seen['heads']]:
        why_cache.pop(name)
    return out, kept


def plan_tags(gh, r, seen, pins, dates, deadline, held=None, peeled=None):
    def check_time():
        if monotonic() >= deadline:
            raise TimeoutError('tag planning time limit reached')

    check_time()
    rp, repo = r['prune'], r['repo']
    held = held or {}
    peeled = {} if peeled is None else peeled
    fam = {}
    for name, (sha, typ) in seen['tags'].items():
        i, f = tag_family(rp, name)
        if f is not None:
            key = name.rsplit('/', 1)[0] if f['group'] == 'dir' and '/' in name else ''
            fam.setdefault((i, key), []).append((name, sha, typ))
    out, kept = [], {}
    for (i, key), tags in fam.items():
        gone = []                 # this family's deletes, newest first: they go out oldest first (see run_pass)
        f = rp['tags'][i]
        label = f'{key}/ in {f["match"]}' if key else f['match']
        vers = {t[0]: _version(t[0]) for t in tags}
        if f['order'] == 'name' and all(vers.values()):
            # versions: by number; builds of one version (v1.2+a, v1.2+b) by date, which is read only for those
            ties = {}
            for t in tags:
                ties.setdefault(vers[t[0]], []).append(t)
            when = {}
            for same in ties.values():
                for t in same if len(same) > 1 else ():
                    try:
                        check_time()
                        when[t[0]] = tag_date(gh, repo, t[1], t[2], dates)
                    except (GhError, ValueError, TypeError) as e:     # unknown age: kept, not counted (see below)
                        kept[t[0]] = f'date not read ({e})'
            tags = sorted([t for t in tags if t[0] not in kept], key=lambda t: (
                vers[t[0]], when.get(t[0], 0), _natural(t[0])), reverse=True)
        elif f['order'] == 'name':
            tags.sort(key=lambda t: _natural(t[0]), reverse=True)
        else:
            when = {}
            for t in tags:
                check_time()
                try:
                    when[t[0]] = tag_date(gh, repo, t[1], t[2], dates)
                except (GhError, ValueError, TypeError) as e:     # unknown age: kept, and it does not count
                    kept[t[0]] = f'date not read ({e})'           # towards the newest N (more is kept, never less)
            tags = sorted([t for t in tags if t[0] in when], key=lambda t: (when[t[0]], _natural(t[0])), reverse=True)
        for k, (name, sha, typ) in enumerate(tags):
            check_time()
            hold = _held(name, sha, 'tags', held)
            released = name in seen['released']
            if released and f['releases'] == 'keep':
                kept[name] = 'GitHub Release'
            elif name in seen['runs']:
                kept[name] = 'active Actions run'
            elif any(fnmatch.fnmatchcase(name, p) for p in rp['keepTags']):
                kept[name] = 'kept by config'
            elif k < f['keep']:
                kept[name] = f'newest {f["keep"]} of {label}'
            elif pins is None:
                kept[name] = 'pinned files not read'
            elif name in pins.names:
                kept[name] = pins.why[name]
            elif hold:
                kept[name] = hold
            else:
                files = (seen.get('files') or {}).get(name) or []
                try:
                    why = pin_why(pins, gh, repo, name, sha, typ, peeled, files)
                except (GhError, ValueError, TypeError) as e:     # its commit not known: a sha pin could hold it
                    kept[name] = f'commit not read ({e})'
                    continue
                if why:
                    kept[name] = why
                elif released and not all(files):      # a file pin (what runs where) could hold it: not known
                    kept[name] = 'a file of its GitHub Release has no sha256'
                else:
                    gone.append((name, sha, f'older than the newest {f["keep"]} of {label}, not pinned' + (
                        ', its GitHub Release goes too' if released else ', no release')))
        out += reversed(gone)
    check_time()
    return out, kept


# --------------------------------------------------------------------------------------------- archive

def archive(arch_dir, repo, seed, refs, url=None, timeout=300):
    """Fetch each ('heads'|'tags', name, sha) into a local bare repository as refs/caretaker/<kind>/<sha>, so a
    deleted ref can be pushed back after GitHub drops its commits. Returns {(kind, sha): archive ref} of what is
    there (an annotated tag is kept as the tag object, a branch as its commit)."""
    d = os.path.join(arch_dir, repo.replace('/', '__') + '.git')
    if not os.path.isdir(d):
        os.makedirs(arch_dir, mode=0o700, exist_ok=True)
        tmp = d + '.part'
        if os.path.isdir(tmp):
            subprocess.run(['rm', '-rf', '--', tmp], check=False)
        if seed and os.path.isdir(seed):    # a local clone: hard links, so the first archive costs no download
            p = _git(['clone', '--bare', '--no-tags', '-q', seed, tmp], timeout)
        else:
            p = _git(['init', '--bare', '-q', tmp], timeout)
        if p.returncode != 0:
            raise OSError(f'archive {repo}: {(p.stderr or "").strip()[-200:]}')
        alt = os.path.join(tmp, 'objects', 'info', 'alternates')
        if os.path.exists(alt):      # the archive must not lean on a clone that may be deleted later
            p = _git(['--git-dir', tmp, 'repack', '-a', '-d', '-q'], timeout)
            if p.returncode != 0:
                raise OSError(f'archive {repo}: repack: {(p.stderr or "").strip()[-200:]}')
            os.remove(alt)
        os.rename(tmp, d)
    want, uniq = {}, {}
    for kind, name, sha in refs:          # one fetch line per destination: git refuses two updates of one ref
        want[(kind, sha)] = f'refs/caretaker/{kind}/{sha}'
        uniq.setdefault((kind, sha), (kind, name, sha))
    have = {}
    missing = []
    for key, item in uniq.items():
        p = _git(['--git-dir', d, 'rev-parse', '-q', '--verify', want[key]])
        if p.returncode == 0 and p.stdout.strip() == key[1]:
            have[key] = want[key]
        else:
            missing.append(item)
    src = url or f'https://github.com/{repo}.git'
    for t in glob.glob(os.path.join(d, 'objects', 'pack', 'tmp_*')):    # left by a fetch that was killed
        try:
            os.remove(t)
        except OSError:
            pass

    def fetch(items):
        _git(['-c', 'gc.autoDetach=false', '--git-dir', d, 'fetch', '--no-tags', '--no-write-fetch-head', '-q', src,
              *[f'+refs/{kind}/{name}:{want[(kind, sha)]}' for kind, name, sha in items]], timeout)
        left = []
        for kind, name, sha in items:
            p = _git(['--git-dir', d, 'rev-parse', '-q', '--verify', want[(kind, sha)]])
            if p.returncode == 0 and p.stdout.strip() == sha:
                have[(kind, sha)] = want[(kind, sha)]
            else:
                left.append((kind, name, sha))
        return left

    if missing and fetch(missing) and len(missing) > 1:
        for one in [m for m in missing if (m[0], m[2]) not in have]:     # a gone ref fails the whole fetch
            fetch([one])
    return have


# --------------------------------------------------------------------------------------------- one pass

def run_pass(cfg, gh, work, now, write, only=None, max_n=None, run_cmd=subprocess.run, archive_fn=archive,
             fetch=None, save=True, fresh_s=None, clock=time.time):
    """One pass over every repository with a "prune" entry. Returns {repo name: summary}. save=False (caretaker
    run --dry-run) leaves the state and the plan files as they were. A ref is deleted only when the previous saved
    plan, made for the same repository at most fresh_s seconds ago, named it at the same sha. clock: the real clock
    (a pushed report stamped after max(clock(), now), taken when the report is read, does not count; tests set it)."""
    p = cfg.get('prune')
    if not p:
        return {}
    fresh_s = 3 * 60 * int((cfg.get('every') or {}).get('prune') or 5) if fresh_s is None else fresh_s
    sd = cfg['stateDir']
    st = _load(os.path.join(sd, 'prune-state.json'), {})
    for k in ('plans', 'dates', 'peeled', 'worktrees', 'etags', 'why'):
        if not isinstance(st.get(k), dict):
            st[k] = {}
    # what was deleted and what GitHub refused: a small file of its own, written before every delete (a pass that
    # stops half-way still knows which refs it took)
    held_path = os.path.join(sd, 'prune-held.json')
    hf = _load(held_path, {})
    for k in ('gone', 'failed'):
        if not isinstance(hf.get(k), dict):
            hf[k] = {}
    cg = CachedGet(gh, st['etags'], fetch)
    log_path = os.path.join(sd, 'prune.jsonl')
    limit = p['maxPerPass'] if max_n is None else max_n
    # a machine's pushed worktree list or pins count when they arrived after the previous pass started (old state:
    # unknown)
    machines = os.path.join(sd, 'machines')
    since = st.get('passAt') if isinstance(st.get('passAt'), (int, float)) else None
    st['passAt'] = now
    # the newest report allowed: the clock when the report is read (reading the sources takes tens of seconds). The
    # highest limit used becomes the next pass's `since`, so no report counts in two passes: a delete planned on one
    # report needs a newer one (a machine that stopped reporting right after the plan is unknown, not still fresh)

    def latest():
        st['passAt'] = max(st['passAt'], clock(), now)
        return st['passAt']
    trees, terrs, st['worktrees'] = worktree_branches(p['worktrees'], st['worktrees'], run_cmd, machines, since,
                                                      latest)  # newest report allowed: the clock when it is read
    # T3 does not say which branch a child on a linked machine works on: only that machine's worktrees can
    covered = {e for s in p['worktrees'] for e in s['environments']}
    unseen = set(getattr(work, 'live_envs', None) or ()) - covered
    if unseen and trees is not None:
        trees = None
        terrs.append(f'a live agent runs on linked machine {", ".join(sorted(unseen))} and no worktree source lists '
                     'it ("environments"); no branch is deleted this pass')
    blob_dir = os.path.join(sd, 'blobs')
    pins, perr, pnotes, unread, blobs = None, None, [], {}, set()
    try:
        pins, pnotes, unread = pin_texts(gh, cg, p['pins'], blob_dir, run_cmd, machines, since, latest, blobs)
    except (GhError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as e:
        perr = f'pinned files: {e}; nothing is deleted'
    live = {'worktrees': trees, 'agents': agent_text(work), 'pins': pins}
    # Collect tag names before matching so all repositories share one scan. Use exactly these refs
    # to plan: a name first seen after the scan would not have been checked for pins.
    refs, ref_errors = {}, {}
    for r in cfg['repos']:
        if not (r.get('prune') or {}).get('tags') or (only and r['name'] != only):
            continue
        repo = r['repo']
        try:
            refs[repo] = cg.get(f'repos/{repo}/git/matching-refs/tags/', lambda d: _refs(d, 'refs/tags/'))
        except (GhError, ValueError, KeyError, TypeError) as e:
            ref_errors[repo] = e
    tag_pins, tag_error = None, None
    remaining = TAG_PLAN_SECONDS
    if refs and pins is not None:
        started = monotonic()
        try:
            names = (n for tags in refs.values() for n in tags)
            tag_pins = read_tag_pins(gh, cg, p['pins'], blob_dir, pins, work, live['agents'], names, blobs)
        except (GhError, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            tag_error = f'tag use: {e}'
        remaining -= monotonic() - started
    out, tag_shas, read_all = {}, set(), only is None
    pause = None
    for r in cfg['repos']:
        if not r.get('prune') or (only and r['name'] != only):
            if r['name'] in st['plans'] and not r.get('prune'):
                st['plans'].pop(r['name'])
            continue
        rp, repo, name = r['prune'], r['repo'], r['name']
        s = out[name] = {'mode': 'write' if write else 'dry-run', 'errors': list(terrs) + pnotes, 'planned': [],
                         'deleted': [], 'skipped': [], 'kept': {}}
        if pause:
            s['errors'].append(pause)
            read_all = False
            continue
        if perr:
            s['errors'].append(perr)
        for k in ('gone', 'failed'):
            if not isinstance(hf[k].get(repo), dict):
                hf[k][repo] = {}
        held = {'gone': hf['gone'][repo], 'failed': hf['failed'][repo]}
        try:
            if repo in ref_errors:
                raise ref_errors[repo]
            seen = read_repo(cg, repo, rp, refs.get(repo))
        except (GhError, ValueError, KeyError, TypeError) as e:
            s['errors'].append(f'read: {e}; nothing planned')
            read_all = False
            continue
        tag_shas |= {v[0] for v in (seen.get('tags') or {}).values()}
        for ref, g in list(held['gone'].items()):    # a pass stopped around its DELETE: did the ref go?
            kind, _, n = ref.partition('/')
            if isinstance(g, list) and len(g) == 3 and kind in seen:
                if n in seen[kind]:
                    held['gone'].pop(ref)            # still there: it never went, so it is planned again
                else:
                    held['gone'][ref] = g[:2]        # it went: a return at that commit is a person's
        cands = []
        if rp['branches'] and None not in (live['worktrees'], live['agents'], live['pins']):
            try:
                wc = st['why'].get(name)
                if not isinstance(wc, dict):
                    wc = st['why'][name] = {}
                b, kept = plan_branches(r, seen, cg, live, wc, held)
                cands += [('heads', n, sha, why) for n, sha, why in b]
                s['kept'].update(kept)
            except (GhError, ValueError, KeyError, TypeError) as e:
                s['errors'].append(f'branches: {e}; no branch planned')
        elif rp['branches']:
            s['errors'].append('live worktrees, agents or pinned files unknown: no branch is deleted this pass')
        why_unread = '; '.join(filter(None, (unread.get('*') or unread.get(repo.lower()), tag_error)))
        if rp['tags'] and why_unread:
            s['errors'].append(f'{why_unread}; no tag is deleted this pass')
        elif rp['tags'] and pins is not None:
            started = monotonic()
            try:
                t, kept = plan_tags(gh, r, seen, tag_pins, st['dates'], started + remaining, held, st['peeled'])
                cands += [('tags', n, sha, why) for n, sha, why in t]
                s['kept'].update({f'tag {k}': v for k, v in kept.items()})
            except (GhError, ValueError, KeyError, TypeError, TimeoutError) as e:
                s['errors'].append(f'tags: {e}; no tag planned or deleted this pass')
            finally:
                remaining -= monotonic() - started
        prev = st['plans'].get(name)
        before = {}
        if isinstance(prev, dict) and prev.get('repo') == repo and isinstance(prev.get('at'), (int, float)) and \
                0 <= now - prev['at'] <= fresh_s and isinstance(prev.get('refs'), dict):
            before = prev['refs']
        st['plans'][name] = {'repo': repo, 'at': now, 'refs': {f'{k}/{n}': sha for k, n, sha, _w in cands}}
        ready = [c for c in cands if before.get(f'{c[0]}/{c[1]}') == c[2]]
        s['planned'] = [{'ref': f'{k}/{n}', 'sha': sha, 'why': why,
                         'confirmed': before.get(f'{k}/{n}') == sha} for k, n, sha, why in cands]
        now_refs = {f'heads/{n}': v[0] for n, v in seen['heads'].items()}
        now_refs.update({f'tags/{n}': v[0] for n, v in seen['tags'].items()} if 'tags' in seen else {})
        for ref, f in list(held['failed'].items()):     # a refusal counts only while the ref stays at that commit
            if not isinstance(f, list) or not f or now_refs.get(ref) != f[0]:
                held['failed'].pop(ref)
        if not write or not ready:
            continue
        if len(ready) > limit:            # a backlog goes N per pass, each family's oldest first; the rest stay
            s['skipped'] += [{'ref': f'{k}/{n}', 'why': f'more than {limit} ready: a later pass'}   # planned
                             for k, n, _s, _w in ready[limit:]]
            ready = ready[:limit]
            if not ready:
                continue
        try:
            arch = archive_fn(p['archiveDir'], repo, rp.get('archiveSeed'), [(k, n, sha) for k, n, sha, _w in ready],
                              p.get('gitUrl', 'https://github.com/{repo}.git').format(repo=repo))
        except (OSError, subprocess.TimeoutExpired) as e:
            s['errors'].append(f'archive: {e}; nothing deleted')
            continue
        # Archiving can take minutes. A fresh read may reveal new children or gaps even without a launch.
        try:
            fresh = work.refresh()
            agents = agent_text(fresh)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            s['errors'].append(f'work after archive: {e}; nothing deleted')
            continue
        if any(c[0] == 'heads' for c in ready):
            again, _e, _c = worktree_branches(p['worktrees'], dict(st['worktrees']), run_cmd, machines, since,
                                              latest)  # a report may have landed during the pass
            for c in [c for c in ready if c[0] == 'heads']:
                if again is None or c[1] in again:
                    why = 'checked out (or worktrees unknown) after the plan'
                elif agents is None or fresh.live_envs - covered or names_in(agents, c[1]):
                    why = 'live agent or slot filler work changed or unknown after the plan'
                else:
                    continue
                ready.remove(c)
                s['skipped'].append({'ref': f'heads/{c[1]}', 'why': why})
        tags_ready = [c for c in ready if c[0] == 'tags']
        if tags_ready:      # ... and the pins (a deploy or a rollback may have put an old build live meanwhile)
            try:
                blobs2 = set()
                again, _n, unread2 = pin_texts(gh, cg, p['pins'], blob_dir, run_cmd, machines, since, latest,
                                               blobs2)
                why2 = unread2.get('*') or unread2.get(repo.lower())
                if not why2:
                    cg.prs.clear()
                    again = read_tag_pins(gh, cg, p['pins'], blob_dir, again, fresh, agents,
                                          (c[1] for c in tags_ready), blobs2)
            except (GhError, OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as e:
                why2 = f'tag use: {e}'
                s['errors'].append(why2)
            for c in tags_ready:
                try:
                    w = why2 or pin_why(again, gh, repo, c[1], c[2], seen['tags'][c[1]][1], st['peeled'],
                                        (seen.get('files') or {}).get(c[1]) or [])
                except (GhError, ValueError, TypeError) as e:
                    w = f'commit not read ({e})'
                if w:
                    ready.remove(c)
                    s['skipped'].append({'ref': f'tags/{c[1]}', 'why': f'pins read again after the archive: {w}'})
        rel = []

        def released_now():          # the Release list read again (304 when unchanged), once per repository
            if not rel:
                files = {}
                rel.append((releases(cg, repo, files), files))
            return rel[0]
        for index, (kind, n, sha, why) in enumerate(ready):
            ref = f'{kind}/{n}'
            if (kind, sha) not in arch:      # counts like a refused delete: held after FAIL_LIMIT, the backlog goes on
                _count_fail(held, ref, sha)
                s['skipped'].append({'ref': ref, 'why': 'not in the archive'})
                continue
            rec = {'t': now, 'at': iso(now), 'repo': repo, 'ref': ref, 'sha': sha, 'why': why,
                   'archive': arch[(kind, sha)]}

            def before_write(releases_gone=(), ref=ref, sha=sha, rec=rec):
                if releases_gone:
                    rec['releases'] = releases_gone
                held['gone'][ref] = [sha, now, 'deleting']
                while len(held['gone']) > GONE_CAP:      # the oldest goes first
                    held['gone'].pop(min(held['gone'], key=lambda x: _when(held['gone'][x])))
                _save(held_path, hf)
                _log(log_path, dict(rec, result='deleting'))
            fam = tag_family(rp, n)[1] if kind == 'tags' else None
            try:
                res = _delete(gh, repo, kind, n, sha, before_write, seen.get('prRepos') or [], released_now,
                              work=fresh, plan_work=work if kind == 'heads' else None, filler=cfg.get('filler'),
                              with_release=bool(fam and fam['releases'] == 'delete'),
                              planned=((seen.get('releaseIds') or {}).get(n) or [],
                                       (seen.get('files') or {}).get(n) or []))
            except BudgetLow as e:
                # No refusal. If a Release already went, keep the journal and the in-progress
                # marker so the next pass reconciles the tag just like an interrupted delete.
                pause = str(e)
                s['errors'].append(pause)
                s['skipped'] += [{'ref': f'{k}/{n}', 'why': pause} for k, n, _, _ in ready[index:]]
                break
            except GhError as e:
                res = f'GitHub: {e}'
            if res != 'done':
                if res.startswith('GitHub'):    # the delete itself may have failed after its log line
                    _log(log_path, dict(rec, result='failed', error=res))
                    if (held['gone'].get(ref) or [None])[0] == sha:
                        held['gone'].pop(ref)    # still there: not "put back"
                    _count_fail(held, ref, sha)
                s['skipped'].append({'ref': ref, 'why': res})
                continue
            st['plans'][name]['refs'].pop(ref, None)
            held['gone'][ref] = [sha, now]
            held['failed'].pop(ref, None)
            _log(log_path, dict(rec, result='deleted'))
            s['deleted'].append(rec)
    if read_all:      # a tag's date and commit are kept while a tag has that sha
        st['dates'] = {k: v for k, v in st['dates'].items() if k in tag_shas}
        st['peeled'] = {k: v for k, v in st['peeled'].items() if k in tag_shas}
    if save:
        _save(held_path, hf)
        st['etags'] = dict(cg.cache, **cg.kept()) if only else cg.kept()
        _save(os.path.join(sd, 'prune-state.json'), st)
        _save(os.path.join(sd, 'prune-plan.json'), {'at': iso(now), 'repos': out})
    return out


def _count_fail(held, ref, sha):
    f = held['failed'].get(ref)
    n = f[1] + 1 if isinstance(f, list) and len(f) == 2 and f[0] == sha and isinstance(f[1], int) else 1
    held['failed'][ref] = [sha, n]


def _when(v):
    return v[1] if isinstance(v, list) and len(v) >= 2 and isinstance(v[1], (int, float)) else 0


def _release_record(gh, repo, rid):
    """What a Release held, for the log line before it is deleted (its files are not kept: the commit is)."""
    d = gh.rest('GET', f'repos/{repo}/releases/{rid}')
    if not isinstance(d, dict) or d.get('id') != rid:
        raise GhError(f'release {rid} not read')
    return {k: d.get(k) for k in ('id', 'tag_name', 'name', 'body', 'draft', 'prerelease', 'created_at',
                                  'published_at', 'target_commitish')} | {
        'assets': [{k: a.get(k) for k in ('name', 'size', 'digest')} for a in d.get('assets') or []]}


def _delete(gh, repo, kind, name, sha, before_write, pr_repos=(), released_now=None, with_release=False,
            planned=([], []), work=None, filler=None, plan_work=None):
    """Read again, then log, then delete: 'done' or why not. with_release: the tag's GitHub Releases go first
    (each one's text and file list go to the log line); planned: (Release ids, file sha256s) the plan judged,
    so a Release made or changed since then (its files never checked against the pins) stops it."""
    try:
        now = gh.rest('GET', f'repos/{repo}/git/ref/{kind}/{q(name)}')
    except GhError as e:
        if e.missing:
            return 'gone already'
        raise
    if not isinstance(now, dict) or now.get('ref') != f'refs/{kind}/{name}':
        return 'gone already'
    if (now.get('object') or {}).get('sha') != sha:
        return 'it moved since the plan'
    rels = []
    if kind == 'tags':
        if released_now is None:
            return 'the Release list was not read'
        ids, files = released_now()
        rels = ids.get(name) or []         # the list, not releases/tags/X: a '/' in a tag name is safe
        if rels and not with_release:
            return 'a GitHub Release uses it now'
        if sorted(rels) != sorted(planned[0]) or (files.get(name) or []) != list(planned[1]):
            return 'its GitHub Releases changed since the plan'
    else:
        owner = repo.split('/')[0]
        for qs in (f'head={q(owner + ":" + name)}', f'base={q(name)}'):
            got = gh.rest('GET', f'repos/{repo}/pulls?state=open&{qs}&per_page=5')
            if not isinstance(got, list) or got:
                return 'an open PR uses it now (or GitHub did not say)'
        if open_elsewhere(None, owner, pr_repos, name, get=lambda path: gh.rest('GET', path)):
            return 'an open PR in another repository uses it now (or GitHub did not say)'
    runs = gh.rest('GET', f'repos/{repo}/actions/runs?branch={q(name)}&per_page=20')     # a tag push's run too
    if not isinstance(runs, dict) or any(x.get('status') != 'completed' for x in runs.get('workflow_runs') or []):
        return 'an Actions run uses it now (or GitHub did not say)'
    gone = [_release_record(gh, repo, rid) for rid in rels]
    with ExitStack() as stack:
        if filler and work is None:
            return 'slot filler work not read'
        if filler:
            # Slot filler holds this lock from before launch until the start is on disk. Take it only
            # for the final check and DELETE, never for a network read or while archiving.
            import fcntl

            try:
                lock = stack.enter_context(open(os.path.join(filler['stateDir'], 'filler.lock'), 'a'))
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return 'slot filler busy or work unreadable'

        def changed():
            try:
                if filler and (not work.unchanged(plan_work) or filler_work.launch_pending(filler['stateDir'])):
                    return 'slot filler work changed or has a launch in flight since the plan'
            except OSError:
                return 'slot filler work unreadable'
            return None

        if why := changed():
            return why
        gh.check_budget(len(rels) + 1)  # leave enough for the tag before taking its Releases
        before_write(gone)  # the log line comes first: no delete is ever missing from prune.jsonl
        paths = [f'repos/{repo}/releases/{rid}' for rid in rels]
        paths.append(f'repos/{repo}/git/refs/{kind}/{q(name)}')
        for path in paths:
            # Journal sync and each network call can outlast an external edit. Leave 'deleting'
            # intact on a pause so the next pass reconciles any partial progress without a refusal.
            if why := changed():
                return why
            gh.rest('DELETE', path)
    return 'done'


def _log(path, rec):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'a') as f:
        f.write(json.dumps(rec, sort_keys=True) + '\n')
        f.flush()
        os.fsync(f.fileno())


def table(out):
    """The plan as plain lines for a person (caretaker prune)."""
    lines = []
    for name, s in out.items():
        lines.append(f'== {name} ({s["mode"]}): {len(s["planned"])} planned, {len(s["deleted"])} deleted, '
                     f'{len(s["skipped"])} skipped, {len(s["kept"])} kept')
        done = {d['ref'] for d in s['deleted']}
        for x in s['planned']:
            state = 'deleted' if x['ref'] in done else ('ready' if x['confirmed'] else 'planned')
            lines.append(f'  {state:8} {x["ref"]}  {x["sha"][:10]}  {x["why"]}')
        for x in s['skipped']:
            lines.append(f'  skipped  {x["ref"]}  {x["why"]}')
        for e in s['errors']:
            lines.append(f'  error    {e}')
    return '\n'.join(lines)
