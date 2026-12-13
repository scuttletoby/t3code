#!/usr/bin/env python3
"""Check records: what a CI run tested, part by part, and which parts a later run may reuse (README.md here).

A record names the run that wrote it (repository, workflow, run id and attempt, event), the commits it tested (head,
base, the tested commit and its tree), the tools it ran with, and for each part (a job, or a group of checks) a digest
of that part's inputs, its result, its coverage, when the run that ran it started and the sha256 of each artifact it
kept. A later run (a push, a re-label, a merge train, main, a release) plans with it: a part is reused only when every
check below holds, and runs otherwise. Anything unreadable, unknown or unverified means "run": every part, or the one
part it is about.

The rules and the parts come from the project's config as the trusted base has it (`git show <base>:<config>`), never
from the head under test. A part's digest covers the git blob of every file its inputs match, the config's shared
inputs, the workflow, the config and the `producer` files (what the workflow runs), its own definition and the digests
of the parts it runs after: that is the dependency graph. It is computed on the tested commit (on a pull request,
GitHub's merge commit), so a moved base changes only the digests of the parts whose inputs the base changed.

    check_record.py write    --config C --head H --base B [--tested T] --run-json R --result part=success ...
    check_record.py plan     --config C --record F --record-sha256 X --run-json R --candidate T --base B --event E
    check_record.py compare  --selected A --full B
    check_record.py affected --config C --base B [--head H] [--fast]

write and plan never fail their step for a reason about the change: write prints why it wrote no record and removes an
older one at --out (a missing record later means "run"), plan answers "run every part" with the reason. Exit 2 is a
usage error, compare exits 1 when the selection missed a failure the full run found. Python standard library only.
"""
import argparse, calendar, hashlib, json, math, os, re, subprocess, sys, tempfile, time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'git-clean'))
from git_clean import GIT_ENV, GIT_SAFE  # noqa: E402  (one definition of the safe git settings)

KIND, VERSION = 'check-record', 1
SHA = re.compile(r'[0-9a-f]{40}')
HEX64 = re.compile(r'[0-9a-f]{64}')
PART = re.compile(r'[a-z0-9][a-z0-9_.-]{0,63}')
RESULTS = ('success', 'failure', 'cancelled', 'skipped')
COVERAGE = ('full', 'selected')
# Where the workflow that wrote a record came from: GitHub runs a pull request's workflow from its merge commit (the
# record's `tested`), every other event's from the run's head_sha. A dispatch's head_sha is the ref it was started on,
# which may not be the commit it tested (a train or `inputs.ref`): its workflow still came from head_sha.
MERGE_EVENTS = ('pull_request',)
# Which of the record's commits the run's head_sha must be, by event; a record of any other event is refused. A dispatch
# (and a call from one) is not compared: its head_sha says which ref started it, not what it tested, so it proves
# nothing either way.
HEAD_OF_EVENT = {'pull_request': 'head', 'push': 'tested', 'merge_group': 'tested', 'schedule': 'tested',
                 'workflow_dispatch': None}
GIT_TIMEOUT = 60
CONFIG_KEYS = {'version', 'enabled', 'repo', 'workflow', 'max_age_hours', 'fresh_events', 'shared', 'producer',
               'parts'}
PART_KEYS = {'inputs', 'after', 'tools', 'always', 'fast', 'command', 'why'}


class Unsure(Exception):
    """Something this run cannot prove: every part runs, with this reason."""


def one_line(text):
    """`text` for the log or a step output. A reason quotes the record, which a pull request may have written: a line
    break in it would start a new line of $GITHUB_OUTPUT, so a `reuse=` of its own."""
    return ' '.join(str(text).encode('utf-8', 'replace').decode().splitlines())


def git(repo, *args):
    env = {**os.environ, **GIT_ENV, 'LC_ALL': 'C', 'GIT_TERMINAL_PROMPT': '0'}
    try:
        r = subprocess.run(['git', *GIT_SAFE, '-C', repo, *args], capture_output=True, env=env,
                           stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unsure(f'git {args[0]} failed ({type(e).__name__})')
    if r.returncode != 0:
        raise Unsure(f'git {args[0]} {" ".join(args[1:3])} failed: {r.stderr.decode(errors="replace").strip()[:200]}')
    return r.stdout


def commit_of(repo, rev):
    sha = git(repo, 'rev-parse', '--verify', '-q', f'{rev}^{{commit}}').decode().strip()
    if not SHA.fullmatch(sha):
        raise Unsure(f'{rev!r} is no commit')
    return sha


def parents(repo, sha):
    head = git(repo, 'cat-file', 'commit', sha).decode(errors='replace').split('\n\n', 1)[0]
    return re.findall(r'^parent ([0-9a-f]{40})$', head, re.M)


def tree_files(repo, sha):
    """{path: (mode, blob)} of every file at `sha`, from git objects, never the working tree."""
    out = {}
    for entry in git(repo, 'ls-tree', '-r', '-z', '--full-tree', sha).split(b'\0'):
        if entry:
            meta, path = entry.split(b'\t', 1)
            mode, _, oid = meta.decode().split(' ')
            out[path.decode('utf-8', 'surrogateescape')] = (mode, oid)
    return out


def regexes(where, items):
    if not isinstance(items, list) or not all(isinstance(s, str) and s for s in items):
        raise Unsure(f'config: {where} is not a list of regular expressions')
    try:
        return [re.compile(s) for s in items]
    except re.error as e:
        raise Unsure(f'config: {where}: {e}')


def read_config(repo, base, path):
    """The project's config as the trusted base has it: (config, the config file's blob id)."""
    try:
        blob = git(repo, 'rev-parse', '--verify', '-q', f'{base}:{path}').decode().strip()
        cfg = json.loads(git(repo, 'cat-file', 'blob', blob))
    except (Unsure, ValueError, RecursionError) as e:
        raise Unsure(f'no readable config {path} on the base {base[:12]} ({e})')
    if not isinstance(cfg, dict) or cfg.get('version') != 1 or set(cfg) - CONFIG_KEYS:
        raise Unsure(f'config {path}: version is not 1, or unknown keys {sorted(set(cfg) - CONFIG_KEYS) if isinstance(cfg, dict) else ""}')
    for key in ('repo', 'workflow'):
        if not isinstance(cfg.get(key), str) or not cfg[key]:
            raise Unsure(f'config {path}: no {key}')
    if not isinstance(cfg.get('enabled', True), bool):
        raise Unsure(f'config {path}: enabled is {cfg["enabled"]!r}, not true or false')
    max_age, fresh = cfg.get('max_age_hours', 24), cfg.get('fresh_events', ['schedule'])
    # NaN and Infinity are no JSON, but Python reads them, and nothing is ever older than either
    if type(max_age) not in (int, float) or (type(max_age) is float and not math.isfinite(max_age)):
        raise Unsure(f'config {path}: max_age_hours is {max_age!r}, not a finite number')
    if not isinstance(fresh, list) or not all(isinstance(s, str) for s in fresh):
        raise Unsure(f'config {path}: fresh_events is {fresh!r}, not a list of event names')
    parts = cfg.get('parts')
    if not isinstance(parts, dict) or not parts:
        raise Unsure(f'config {path}: no parts')
    for name, part in parts.items():
        if not PART.fullmatch(name) or not isinstance(part, dict) or set(part) - PART_KEYS:
            raise Unsure(f'config {path}: part {name!r} is malformed')
        regexes(f'parts.{name}.inputs', part.get('inputs'))
        for key in ('after', 'tools'):
            if not isinstance(part.get(key, []), list) or not all(isinstance(s, str) for s in part.get(key, [])):
                raise Unsure(f'config {path}: parts.{name}.{key} is not a list of names')
        for dep in part.get('after', []):
            if dep not in parts:
                raise Unsure(f'config {path}: parts.{name}.after names no part {dep!r}')
    order(parts)
    regexes('shared', cfg.get('shared', []))
    regexes('producer', cfg.get('producer', [r'^\.github/']))
    return cfg, blob


def order(parts):
    """The parts, each after the ones it runs after; a cycle is a config error."""
    done, seen, out = set(), set(), []

    def visit(name, path):
        if name in done:
            return
        if name in seen:
            raise Unsure(f'config: parts run after each other in a circle ({" -> ".join(path + [name])})')
        seen.add(name)
        for dep in parts[name].get('after', []):
            visit(dep, path + [name])
        done.add(name)
        out.append(name)
    for name in sorted(parts):
        visit(name, [])
    return out


def sha256_of(data):
    return hashlib.sha256(data).hexdigest()


def producer_files(cfg, config, files):
    """The paths that decide what a run does and what it records: the workflow, the config file and whatever the
    `producer` patterns match (the scripts and actions the workflow runs)."""
    rx = regexes('producer', cfg.get('producer', [r'^\.github/']))
    return {p for p in files if p in (cfg['workflow'], config) or any(r.search(p) for r in rx)}


def digests(cfg, config, files):
    """{part: digest} for one commit's files. The producer files are in every part's digest: a changed script the
    workflow runs may change any part's result, so no result from before the change proves anything after it."""
    shared = regexes('shared', cfg.get('shared', []))
    every = producer_files(cfg, config, files)
    out = {}
    for name in order(cfg['parts']):
        part = cfg['parts'][name]
        rx = regexes(f'parts.{name}.inputs', part['inputs']) + shared
        picked = sorted((p, *files[p]) for p in files if p in every or any(r.search(p) for r in rx))
        body = json.dumps({'part': name, 'definition': part, 'files': picked,
                           'after': {d: out[d] for d in part.get('after', [])}}, sort_keys=True)
        out[name] = sha256_of(body.encode())
    return out


def producer_digest(cfg, config, files):
    return sha256_of(json.dumps(sorted((p, *files[p]) for p in producer_files(cfg, config, files))).encode())


def pairs(items, what):
    out = {}
    for item in items or []:
        name, sep, value = item.partition('=')
        if not sep or not name:
            raise Unsure(f'{what} {item!r} is not name=value')
        if name in out:
            raise Unsure(f'{what} names {name} twice')
        out[name] = value
    return out


def artifact_pairs(items):
    out = {}
    for item in items or []:
        name, sep, rel = item.partition('=')
        if not sep or not name or not rel:
            raise Unsure(f'--artifact {item!r} is not part=path')
        out.setdefault(name, []).append(rel)
    return out


def read_json(path, what):
    try:
        with open(path, 'rb') as f:
            raw = f.read()
        return raw, json.loads(raw)
    except (OSError, ValueError, RecursionError) as e:
        raise Unsure(f'{what} {path} is not readable JSON ({type(e).__name__})')


def run_facts(run):
    """The run as GitHub's API reports it (GET /repos/{repo}/actions/runs/{id}), checked for the fields used."""
    try:
        facts = {'id': int(run['id']), 'attempt': int(run['run_attempt']), 'event': str(run['event']),
                 'path': str(run['path']).split('@', 1)[0], 'status': str(run['status']),
                 'head_sha': str(run['head_sha']), 'repo': str(run['repository']['full_name']),
                 'head_repo': str(run['head_repository']['full_name']),
                 'created_at': str(run['created_at'])}
    except (KeyError, TypeError, ValueError, OverflowError) as e:
        raise Unsure(f'the run JSON lacks a field ({type(e).__name__}: {e})')
    if not SHA.fullmatch(facts['head_sha']):
        raise Unsure('the run JSON has no head_sha')
    return facts


def write_atomic(path, data):
    """The whole file or none: a run stopped half-way leaves the old record (or no record), never half of one."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)   # a caller's --out may name a folder nothing made yet ($RUNNER_TEMP/x/record.json)
    fd, tmp = tempfile.mkstemp(prefix='.check-record-', suffix='.tmp', dir=folder)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---------------------------------------------------------------------------------------------------------- write

def tested_commits(repo, head, base, tested):
    """(head, base, tested) when `tested` is `head` itself (a push, a dispatch of a branch) or GitHub's merge of
    `head` into `base` (first parent the base, second the head); anything else is no record."""
    head, base, tested = commit_of(repo, head), commit_of(repo, base), commit_of(repo, tested or head)
    if tested == head:
        if base != head and git(repo, 'merge-base', base, head).decode().strip() != base:
            raise Unsure(f'the base {base[:12]} is not an ancestor of the head {head[:12]}')
        return head, base, tested
    if parents(repo, tested) != [base, head]:
        raise Unsure(f'{tested[:12]} is not the merge of the head {head[:12]} into the base {base[:12]}')
    return head, base, tested


def build_record(a, repo):
    head, base, tested = tested_commits(repo, a.head, a.base, a.tested)
    cfg, cfg_blob = read_config(repo, base, a.config)
    _, run = read_json(a.run_json, 'run JSON')
    facts = run_facts(run)
    files = tree_files(repo, tested)
    if cfg['workflow'] not in files:
        raise Unsure(f'{cfg["workflow"]} is not in the tested commit')
    results, coverage = pairs(a.result, '--result'), pairs(a.coverage, '--coverage')
    unknown = sorted((set(results) | set(coverage)) - set(cfg['parts']))
    if unknown:
        raise Unsure(f'parts the config does not name: {unknown}')
    now, tools = digests(cfg, a.config, files), pairs(a.tool, '--tool')
    parts = {}
    for name, result in results.items():
        cov = coverage.get(name, 'full')
        if result not in RESULTS or cov not in COVERAGE:
            raise Unsure(f'part {name}: result {result!r} or coverage {cov!r} is not one this knows')
        parts[name] = {'digest': now[name], 'result': result, 'coverage': cov, 'artifacts': {},
                       'tools': {t: tools[t] for t in cfg['parts'][name].get('tools', []) if t in tools},
                       'created_at': facts['created_at']}
    for name, rels in artifact_pairs(a.artifact).items():
        if name not in parts:
            raise Unsure(f'--artifact names part {name} without a --result')
        for rel in rels:
            try:
                with open(os.path.join(a.artifact_root, rel), 'rb') as f:
                    parts[name]['artifacts'][rel] = sha256_of(f.read())
            except OSError as e:
                raise Unsure(f'artifact {rel} of {name} is not readable ({type(e).__name__})')
    carried = carry(a, tested, now, results) if a.plan else {}
    parts.update(carried)
    return {'kind': KIND, 'version': VERSION, 'repo': cfg['repo'], 'workflow': cfg['workflow'],
            'run_id': facts['id'], 'run_attempt': facts['attempt'], 'event': facts['event'],
            'head': head, 'base': base, 'tested': tested, 'tree': commit_tree(repo, tested),
            'config_blob': cfg_blob, 'tools': dict(sorted(tools.items())),
            'parts': dict(sorted(parts.items()))}, sorted(carried)


def commit_tree(repo, sha):
    return git(repo, 'rev-parse', '--verify', '-q', f'{sha}^{{tree}}').decode().strip()


def malformed(entry):
    """The field of a record's or a plan's entry that is not what `write` and `plan` put there, or None."""
    if not isinstance(entry.get('artifacts', {}), dict):
        return 'artifacts'
    if not isinstance(entry.get('tools', {}), dict):
        return 'tools'
    if 'reused_from' in entry:
        source = entry['reused_from']
        if not isinstance(source, dict) or any(type(source.get(k)) is not int for k in ('run_id', 'run_attempt')):
            return 'reused_from'
    return None


def carry(a, tested, now, results):
    """Parts this run reused (its plan) carry their earlier result into this record, so a result made on a pull
    request reaches the train, main and the release. Only when this run did not run the part itself and the digest
    on this tested commit is still the one the plan reused. `created_at` and `tools` stay those of the run that really
    ran the part, so carrying a result makes it neither younger nor a result of this run's tools. A plan that is
    missing, broken or for another commit (a file left by an earlier run) carries nothing, and a malformed entry is left
    out: the parts this run ran are recorded all the same."""
    try:
        _, plan = read_json(a.plan, 'plan')
    except Unsure as e:
        print(f'::warning title=check-record::{one_line(e)}: nothing is carried')
        return {}
    if not isinstance(plan, dict) or plan.get('candidate') != tested or not isinstance(plan.get('reuse'), dict):
        print(f'::warning title=check-record::the plan {a.plan} is no plan for {tested[:12]}: nothing is carried')
        return {}
    out = {}
    for name, entry in plan['reuse'].items():
        if name in results or name not in now or not isinstance(entry, dict) or entry.get('digest') != now[name]:
            continue
        odd = malformed(entry) or (None if 'reused_from' in entry else 'reused_from')
        if odd:
            print(f'::warning title=check-record::the plan has no readable {odd} for {name}: it is not carried')
            continue
        out[name] = {'digest': now[name], 'result': 'success', 'coverage': 'full',
                     'artifacts': entry.get('artifacts', {}), 'tools': entry.get('tools', {}),
                     'created_at': entry.get('created_at'), 'reused_from': entry['reused_from']}
    return out


def cmd_write(a, repo):
    if not a.out:
        print('check_record write: --out is empty', file=sys.stderr)
        return 2
    try:
        record, carried = build_record(a, repo)
    except Unsure as e:
        print(f'::warning title=check-record::no record written: {one_line(e)}')
        try:
            os.unlink(a.out)   # an older run's record: a caller that uploads --out must not publish it as this run's
        except FileNotFoundError:
            pass
        except OSError as err:
            print(f'::error title=check-record::the older record {a.out} cannot be removed ({type(err).__name__})')
            return 1
        return 0
    data = (json.dumps(record, indent=1, sort_keys=True) + '\n').encode()
    write_atomic(a.out, data)
    digest = sha256_of(data)
    print(f'record {a.out}: {len(record["parts"])} parts ({len(carried)} carried), sha256 {digest}')
    out_file(sha256=digest, path=a.out)
    return 0


# ----------------------------------------------------------------------------------------------------------- plan

def check_record_shape(rec):
    if not isinstance(rec, dict) or rec.get('kind') != KIND:
        raise Unsure('the record is no check record')
    if rec.get('version') != VERSION:
        raise Unsure(f'the record is version {rec.get("version")!r}, this reads {VERSION}: an old record')
    for key in ('head', 'base', 'tested', 'tree'):
        if not isinstance(rec.get(key), str) or not SHA.fullmatch(rec[key]):
            raise Unsure(f'the record has no {key}')
    if not isinstance(rec.get('parts'), dict) or not isinstance(rec.get('tools'), dict):
        raise Unsure('the record has no parts or tools')


def age_problem(created_at, cfg, now_s):
    """Why a result of a run that started at `created_at` is too old to reuse (or of no known age), or None."""
    try:
        created = calendar.timegm(time.strptime(created_at, '%Y-%m-%dT%H:%M:%SZ'))
    except (TypeError, ValueError):
        return f'has no readable created_at ({created_at!r})'
    max_age = cfg.get('max_age_hours', 24)   # a finite number (read_config)
    if created > now_s + 300:
        return f'says it started at {created_at}, later than now'
    if (now_s - created) / 3600 > max_age:
        return f'started {int((now_s - created) / 3600)} h ago, over max_age_hours {max_age}'
    return None


def fork_point(repo, base, head):
    """(the newest commit of the base branch that `head` contains, None) or (None, why). That commit is the merge base
    while the pull request is open. Once it has landed, the plain merge base is `head` itself, which would compare the
    head with itself; so only the base's first parents count, what the branch was before and after each merge. A head
    that is itself one of those first parents (main moved onto the pull request's own commits by a fast-forward) says
    nothing about where its commits began: no answer, so the record is not trusted."""
    newer = git(repo, 'rev-list', '--first-parent', '--topo-order', base, '--not', head).decode().split()
    fork = next(iter(parents(repo, newer[-1])), None) if newer else commit_of(repo, base)
    if fork is None:
        return None, f'the pull request head {head[:12]} contains no commit of the base branch'
    if fork == head:
        return None, (f'the pull request head {head[:12]} is itself a commit of the base branch (a fast-forward '
                      'landing): where its commits left the base is unknown')
    return fork, None


def head_problem(repo, cfg, config, base, head):
    """Why the pull request run of `head` (GitHub's head_sha) may have had a record writer of its own, or None. The
    record's `tested` is that writer's word, so it may name a clean commit: the head is compared with where it left the
    base, and neither of the two comes from the record."""
    fork, why = fork_point(repo, base, head)
    if fork is None:
        return why
    if producer_digest(cfg, config, tree_files(repo, head)) != producer_digest(cfg, config, tree_files(repo, fork)):
        return (f'the pull request changes the workflow or the files that write records ({head[:12]} against '
                f'{fork[:12]}, where it left the base)')
    return None


def check_producer(repo, rec, facts, cfg, config, cfg_blob, base, now_s, record_sha256, raw):
    """Every reason not to trust the record as a whole, or None."""
    if not HEX64.fullmatch(record_sha256 or ''):
        return 'no --record-sha256: the record is not verified'
    if sha256_of(raw) != record_sha256:
        return 'the record is not the one its run published (sha256 differs)'
    if (rec.get('repo'), rec.get('workflow')) != (cfg['repo'], cfg['workflow']):
        return f'the record is from {rec.get("repo")} {rec.get("workflow")}, not {cfg["repo"]} {cfg["workflow"]}'
    if (rec.get('run_id'), rec.get('run_attempt'), rec.get('event')) != (facts['id'], facts['attempt'],
                                                                           facts['event']):
        return 'the record names another run, attempt or event than the run that holds it'
    if facts['repo'] != cfg['repo'] or facts['path'] != cfg['workflow']:
        return f'the run is {facts["repo"]} {facts["path"]}, not this repository\'s {cfg["workflow"]}'
    if facts['head_repo'] != cfg['repo']:
        return f'the run is for a pull request from {facts["head_repo"]}'
    if facts['status'] != 'completed':
        return f'the run is {facts["status"]}, not completed'
    if facts['event'] not in HEAD_OF_EVENT:
        return f'the run is a {facts["event"]} run, whose head this cannot check'
    field = HEAD_OF_EVENT[facts['event']]
    if field and rec[field] != facts['head_sha']:
        return f'the record says {field} {rec[field][:12]}, its {facts["event"]} run was for {facts["head_sha"][:12]}'
    why = age_problem(facts['created_at'], cfg, now_s)
    if why:
        return f'the run {why}'
    if rec.get('config_blob') != cfg_blob:
        return 'the config changed since the record was written'
    trusted = producer_digest(cfg, config, tree_files(repo, base))
    source = rec['tested'] if facts['event'] in MERGE_EVENTS else facts['head_sha']
    # The tested commit too: a dispatch's workflow file comes from head_sha, but the scripts and local actions it runs
    # (the record writer may be one) come from the commit it checked out.
    for sha, what in ((source, "the commit the run's workflow came from"), (rec['tested'], 'the commit it tested')):
        if producer_digest(cfg, config, tree_files(repo, sha)) != trusted:
            return (f'the workflow or the files that write records ({sha[:12]}, {what}) differ from the base '
                    f'{base[:12]}')
    return head_problem(repo, cfg, config, base, facts['head_sha']) if facts['event'] in MERGE_EVENTS else None


def plan(a, repo):
    """(run, reuse, reasons): parts that run, parts reused with their entries, one reason per part."""
    base = commit_of(repo, a.base)
    cfg, cfg_blob = read_config(repo, base, a.config)
    names = order(cfg['parts'])
    everything = lambda why: (names, {}, {n: why for n in names})  # noqa: E731
    if cfg.get('enabled') is False:
        return everything('reuse is off in the config (enabled: false)')
    if a.event in cfg.get('fresh_events', ['schedule']):
        return everything(f'a {a.event} run never reuses: it is the cold run that finds what reuse could hide')
    if not a.record:
        return everything('no record to reuse')
    try:
        raw, rec = read_json(a.record, 'record')
        check_record_shape(rec)
        _, run = read_json(a.run_json, 'run JSON')
        facts = run_facts(run)
        why = check_producer(repo, rec, facts, cfg, a.config, cfg_blob, base, a.now, a.record_sha256, raw)
        if why:
            return everything(why)
        now = digests(cfg, a.config, tree_files(repo, commit_of(repo, a.candidate)))
        tools = pairs(a.tool, '--tool')
    except Unsure as e:
        return everything(str(e))
    run, reuse, reasons = [], {}, {}
    for name in names:
        part, entry = cfg['parts'][name], rec['parts'].get(name)
        odd = malformed(entry) if isinstance(entry, dict) else None
        ran_with = entry.get('tools', {}) if isinstance(entry, dict) and not odd else {}   # its own run's versions
        changed = [t for t in part.get('tools', []) if not tools.get(t) or tools[t] != ran_with.get(t)]
        if part.get('always'):
            why = 'always runs (config: always)'
        elif not isinstance(entry, dict):
            why = 'not in the record'
        elif odd:
            why = f'its {odd} is malformed in the record'
        elif entry.get('result') != 'success':
            why = f'was {entry.get("result")} in run {rec["run_id"]}'
        elif entry.get('coverage') != 'full':
            why = f'ran {entry.get("coverage")} only in run {rec["run_id"]}'
        elif entry.get('digest') != now[name]:
            why = 'its inputs changed'
        elif changed:
            why = 'a tool it uses differs or has no version: ' + ', '.join(
                f'{t} {ran_with.get(t) or "none"} -> {tools.get(t) or "none"}' for t in changed)
        elif any(d in run for d in part.get('after', [])):
            why = 'runs after ' + ', '.join(d for d in part.get('after', []) if d in run) + ', which runs'
        else:
            why = age_problem(entry.get('created_at'), cfg, a.now)   # its own run's, not the one that carried it
            why = f'the run that ran it {why}' if why else artifacts_problem(entry, a.artifacts)
        if why:
            run.append(name)
            reasons[name] = why
        else:
            source = entry.get('reused_from', {'run_id': rec['run_id'], 'run_attempt': rec['run_attempt']})
            reuse[name] = {'digest': entry['digest'], 'artifacts': entry.get('artifacts', {}), 'tools': ran_with,
                           'created_at': entry['created_at'], 'reused_from': source}
            reasons[name] = f'reused from run {source["run_id"]}'
    return run, reuse, reasons


def artifacts_problem(entry, folder):
    for rel, digest in sorted(entry.get('artifacts', {}).items()):
        if not folder:
            return f'its artifact {rel} was not downloaded (no --artifacts)'
        try:
            full = os.path.realpath(os.path.join(folder, rel))
            if not full.startswith(os.path.realpath(folder) + os.sep):
                return f'its artifact {rel} is outside the artifacts folder'
            with open(full, 'rb') as f:
                if sha256_of(f.read()) != digest:
                    return f'its artifact {rel} differs from the one recorded (sha256)'
        except OSError:
            return f'its artifact {rel} is missing'
        except ValueError:   # a NUL or half a surrogate pair in the path
            return f'its artifact path {rel!r} is no path'
    return None


def write_plan(a, repo, run, reuse, reasons):
    if not a.out:
        return
    try:
        candidate = commit_of(repo, a.candidate)
    except Unsure:
        candidate = None   # write carries nothing from a plan that names no commit
    result = {'candidate': candidate, 'run': run, 'reuse': reuse, 'reasons': reasons}
    write_atomic(a.out, (json.dumps(result, indent=1, sort_keys=True) + '\n').encode())


def cmd_plan(a, repo):
    try:
        run, reuse, reasons = plan(a, repo)
    except Unsure as e:   # no readable config on the base: nothing to name, so the caller runs every job
        print(f'::warning title=check-record::{one_line(e)}: every part runs')
        write_plan(a, repo, 'all', {}, {})   # over an older plan at --out, which write would carry from
        out_file(run='"all"', reuse='[]', reason=f'all: {e}')
        return 0
    write_plan(a, repo, run, reuse, reasons)
    for name in sorted(reasons):
        print(f'{name}: {"reuse" if name in reuse else "run"}: {one_line(reasons[name])}')
    summary = (f'reuse {len(reuse)} of {len(reasons)} parts' if reuse
               else f'all: {next(iter(set(reasons.values())))}' if len(set(reasons.values())) == 1
               else f'run all {len(run)} parts')
    print(one_line(summary))
    out_file(run=json.dumps(run), reuse=json.dumps(sorted(reuse)), reason=summary)
    return 0


# -------------------------------------------------------------------------------------------- compare, affected

def cmd_compare(a, _repo):
    """A selected or reusing run beside a full run of the same tree: every part the full run failed that the other
    counted as passed (or never ran) is a miss. Run it before narrowing further, and after any miss go back to full."""
    try:
        _, sel = read_json(a.selected, 'selected record')
        _, full = read_json(a.full, 'full record')
        check_record_shape(sel)
        check_record_shape(full)
    except Unsure as e:
        print(f'check_record compare: {one_line(e)}', file=sys.stderr)
        return 2
    if sel.get('tree') != full.get('tree'):
        print('check_record compare: the two records tested different trees', file=sys.stderr)
        return 2
    partial = sorted(n for n, p in full['parts'].items() if not isinstance(p, dict) or p.get('coverage') != 'full'
                     or 'reused_from' in p or p.get('result') not in ('success', 'failure'))
    partial += sorted(set(sel['parts']) - set(full['parts']))
    if partial or not full['parts']:
        # part names come from the records: one line, so a name cannot start a log line (an annotation) of its own
        print(one_line('check_record compare: the full record is no full run (selected, reused, cancelled, skipped or '
                       f'missing parts: {", ".join(partial) or "all"})'), file=sys.stderr)
        return 2
    failed = {n for n, p in sel['parts'].items() if isinstance(p, dict) and p.get('result') == 'failure'}
    missed = sorted(n for n, p in full['parts'].items() if p.get('result') == 'failure' and n not in failed)
    print(json.dumps({'missed': missed, 'parts': len(full['parts'])}, sort_keys=True))
    return 1 if missed else 0


def cmd_affected(a, repo):
    """For a pre-push hook: the parts the change from the merge base with `--base` to `--head` reaches, by the same
    digests CI uses, so the fast checks a push would trigger can run first on this machine."""
    try:
        head = commit_of(repo, a.head)
        mb = git(repo, 'merge-base', commit_of(repo, a.base), head).decode().strip()
        cfg, _ = read_config(repo, mb, a.config)
        before, after = (digests(cfg, a.config, tree_files(repo, sha)) for sha in (mb, head))
    except Unsure as e:
        print(f'check_record affected: {e}', file=sys.stderr)
        return 3
    for name in order(cfg['parts']):
        part = cfg['parts'][name]
        if before[name] != after[name] and (part.get('fast') or not a.fast):
            print(f'{name}\t{part.get("command", "")}'.rstrip('\t'))
    return 0


def out_file(**values):
    path = os.environ.get('GITHUB_OUTPUT')
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            for k, v in values.items():
                f.write(f'{k}={one_line(v)}\n')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--repo', default='.', help='the git checkout (default: the current folder)')
    sub = p.add_subparsers(dest='cmd', required=True)
    w = sub.add_parser('write')
    w.add_argument('--config', required=True)
    w.add_argument('--head', required=True)
    w.add_argument('--base', required=True)
    w.add_argument('--tested', default='')
    w.add_argument('--run-json', required=True)
    w.add_argument('--result', action='append', default=[], help='part=success|failure|cancelled|skipped')
    w.add_argument('--coverage', action='append', default=[], help='part=full|selected (default full)')
    w.add_argument('--artifact', action='append', default=[], help='part=path, relative to --artifact-root')
    w.add_argument('--artifact-root', default='.')
    w.add_argument('--tool', action='append', default=[], help='name=version')
    w.add_argument('--plan', default='', help='this run\'s plan: the parts it reused are carried')
    w.add_argument('--out', required=True)
    pl = sub.add_parser('plan')
    pl.add_argument('--config', required=True)
    pl.add_argument('--record', default='')
    pl.add_argument('--record-sha256', default='')
    pl.add_argument('--run-json', default='')
    pl.add_argument('--candidate', required=True)
    pl.add_argument('--base', required=True)
    pl.add_argument('--event', required=True)
    pl.add_argument('--tool', action='append', default=[])
    pl.add_argument('--artifacts', default='')
    pl.add_argument('--now', type=float, default=None)
    pl.add_argument('--out', default='')
    c = sub.add_parser('compare')
    c.add_argument('--selected', required=True)
    c.add_argument('--full', required=True)
    af = sub.add_parser('affected')
    af.add_argument('--config', required=True)
    af.add_argument('--base', required=True)
    af.add_argument('--head', default='HEAD')
    af.add_argument('--fast', action='store_true')
    a = p.parse_args(argv)
    if a.cmd == 'plan' and a.now is None:
        a.now = time.time()
    if a.cmd == 'plan' and not math.isfinite(a.now):
        p.error('--now is no finite number')
    return {'write': cmd_write, 'plan': cmd_plan, 'compare': cmd_compare, 'affected': cmd_affected}[a.cmd](a, a.repo)


if __name__ == '__main__':
    sys.exit(main())
