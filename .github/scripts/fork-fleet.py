#!/usr/bin/env python3
"""Fork only: where fork-tests.yml's Linux jobs run, the repository's own fleet of self-hosted runners or GitHub-hosted.

Every fact about the repository and its fleet is in one file, .github/fork-fleet.json (CONFIG); none is here. Runbook,
owner steps, the design and the failure table: .github/fork-fleet.md.

  python3 -I fork-fleet.py route     the last step of fork-tests.yml's `changes` job (GitHub-hosted). Writes to
                                     $GITHUB_OUTPUT: runners=<JSON {job key: runs-on}>, mode, attempt, watch,
                                     fallback=<JSON runs-on for a job of another attempt (a re-run of failed jobs)>,
                                     rerun=<JSON where a trusted person's re-run may go instead; {} for none>.
                                     A job key is the job id, or <id>-<shard> for a sharded job.
  python3 -I fork-fleet.py watch     fork-tests.yml's `fleet_watch` job (GitHub-hosted, actions: write): a fleet job of
                                     its run that waits too long for a runner cancels the run with an error.
  python3 -I fork-fleet.py sweep     fork-fleet.yml every 10 minutes (GitHub-hosted, actions: write): in auto and github
                                     mode, a trusted run that the fleet did not finish is re-run once, GitHub-hosted;
                                     in fleet mode, a run whose fleet job waited 2 hours is cancelled with an error.
  python3 -I fork-fleet.py route-release   fork-release.yml's `route` job (GitHub-hosted): which release jobs (the
                                     macOS build and its check, CONFIG["release"]) go to the release pool, the owner's
                                     Mac; watch --release bounds their wait, rescue-release (fork-fleet.yml, when a
                                     release run ends) re-runs what that pool did not finish, GitHub-hosted, and
                                     once a release whose hosted job GitHub never took (a push run's macOS jobs: from
                                     route, for that pool, when it has a free slot).
  python3 -I fork-fleet.py dispatch  a fleet host's dispatcher, as root, from an installed copy of main's script and
                                     CONFIG: starts a one-job runner for each queued fleet job of a trusted run.
  python3 -I fork-fleet.py gate      every fleet runner's job-started hook, from the same installed copy: a job that
                                     breaks the rule has its Runner.Worker killed before the job's first step.

The setting, repository variable CONFIG["variable"] (route and sweep read it from $FLEET_MODE):
  auto (also unset)  a job goes to a pool whose dispatcher reports a free slot, GitHub-hosted otherwise. No heartbeat
                     is GitHub-hosted with a log line; an old or unreadable one (the dispatcher is down, its token
                     expired) with an error annotation, so it is never silent. auto never makes a run red.
  fleet              every job that runs goes to the fleet, pools with a free slot first, the rest queue on the pool
                     marked `waits`. A job that only prints a skip stays GitHub-hosted. Untrusted runs go hosted.
In every mode a job never goes to a pool whose job_memory_mb (the most one job may use there) is below its memory_mb;
one that no pool with a free slot holds, and in fleet mode not the pool marked `waits` either, is GitHub-hosted.
With "hosted": false (no GitHub-hosted runners) every job that would go GitHub-hosted goes to the always-on (static)
pool for its kind of run instead, and a run that may hold code from another repository fails red. A static pool
(runners registered by hand) has no dispatcher and no job-started hook, so it is only for a private repository: the
config must say "private": true, and route refuses static pools unless the event says the repository is private.
  github             every job GitHub-hosted, as before the fleet.

No fleet runner waits for work. The dispatcher makes a one-job (JIT) runner for one queued job at a time, and only when:
the job asks for exactly a pool's label plus the per-run random label `route` made for it, which the job's runs-on ends
with its own attempt (so a runner made for one attempt can never be given another's job); GitHub's own record of the
run passes the trust rule (`refused`: a workflow in trusted.workflows of this repository, started and triggered by a
trusted actor, as a push to a trusted branch or a pull request whose head and base are this repository and which a
trusted actor opened); and no other queued job could take that runner. A job that names a fleet label by itself (a
changed workflow, a pull request from a fork) finds no runner. The job-started hook (`gate`) is the second line: it
refuses any job but the run and attempt its runner was made for, or one that breaks the rule, by killing the job's
Runner.Worker, so no later step runs, `if: always()` ones included.
Standard library only: a fleet host copies this file and CONFIG, nothing else.
"""
import argparse, atexit, calendar, hashlib, http.client, json, os, re, secrets, signal, socket, subprocess, sys, tempfile, time
import urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(os.path.dirname(HERE), 'fork-fleet.json')
MODES = ('auto', 'fleet', 'github')
API = os.environ.get('GITHUB_API_URL') or 'https://api.github.com'
# Labels a self-hosted runner may get without asking, or a job may ask for without naming a pool. A pool's label is none
# of them, and the dispatcher counts all of them as its runner's own when it checks that no other job could take it.
GENERIC = frozenset(('self-hosted', 'linux', 'x64', 'arm64', 'arm', 'windows', 'macos'))
LABEL = re.compile(r'[a-z0-9][a-z0-9-]{0,62}')
VARIABLE = re.compile(r'(?!GITHUB_)[A-Z][A-Z0-9_]{0,99}')
JOB_ID = re.compile(r'[a-z0-9_]{1,40}')
POOL = re.compile(r'[a-z0-9][a-z0-9_-]{0,39}')
SEED_MAX_MB = 16384   # a seed's largest max_mb: 16 GiB
KINDS = ('push', 'draft', 'ready')   # a pool's `takes`: pushes, draft pull requests, pull requests ready for review
# Events whose code and workflow are this repository's own (a pull request event: only when head and base are too).
OWN_EVENTS = ('push', 'workflow_dispatch', 'schedule')
# Who a re-run made with a workflow's GITHUB_TOKEN (the rescue's, the sweep's) names as its triggering actor.
RESCUER = 'github-actions[bot]'
# fork-release.yml's route job, by its name: the rescue re-runs it (and so the jobs that need it) to give a push
# run's macOS jobs the release pool when GitHub had no hosted runner (rescue_hosted; Wiring holds it to the workflow).
ROUTE_JOB = 'Route macOS jobs'
# fork-release.yml's run name for a macOS follow-up of a tag (its run-name), and its publish job's name (#2699).
FOLLOW_TITLE = 'macOS for '
PUBLISH_JOB = 'Publish release'
# fork-release.yml's jobs that end red only because the Mac's job did: a landing's rescue does not count them as reds.
AFTER_MAC_JOBS = ('Release pool watch', 'Assemble release files')
# fork-follow.yml's run-name for a run started with a prepared series: the dispatcher sees no inputs, only this title.
LANDING_TITLE = re.compile(r'Landing (?P<sha>[0-9a-f]{40}) of (?P<ref>\S+)')
REPORT_TITLE = 'Mac report '   # fork-fleet.yml's run-name for a run started with report_for (live_beacon)
REPORT_WAIT = 45               # seconds route waits for that run to be listed
# A release's own macOS files (fork-release.sh mac_file_re).
MAC_FILE = re.compile(r'T3-Code-[0-9A-Za-z.+-]+-arm64\.(zip|dmg)(\.blockmap)?')
# The run's label for one job: <pool label>-<job key>-<16 hex, made by route>-a<attempt, added by the job's runs-on>.
NONCE = re.compile(r'(?P<key>[a-z0-9_]{1,40}(?:-[0-9]{1,3})?)-[0-9a-f]{16}-a(?P<attempt>[1-9][0-9]{0,4})')
VERSION = re.compile(r'v?([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})')
JIT = re.compile(r'[A-Za-z0-9+/=]{1,65536}')
SHA = re.compile(r'[0-9a-f]{40}')
TAG_PREFIX = re.compile(r'[a-z0-9][a-z0-9/_-]{0,58}/')
SYNC_REMOTE = 'https://github.com/{}.git'   # .format(repository): read anonymously, the repository is public
SYNC_CHECK_SECONDS = 30
RELEASE_CHECK_SECONDS = 90   # the release commit's check: main's commits only (no trees, no files), one fetch
WINDOW = 24 * 3600     # the sweep looks at runs created this long ago at most
CANCEL_WAIT = 120      # seconds the sweep watches a run it cancelled, to re-run it in the same pass
SHOW_UP = 120          # seconds the watch waits for every routed fleet job to be listed (a skipped one never is)
FAILED = ('failure', 'timed_out')
MAX_TRIES = 3          # runners the dispatcher starts for one job before it leaves the job to the watch and the sweep
RUNNER_GROUP = 1       # the repository's default runner group
# The JIT runner's work folder, relative to its copy: in the job's home (the launcher's $dir/home), as on GitHub-hosted
# runners (/home/runner/work). actions/cache keeps a ~ path relative to the workspace, so an entry restored there comes
# back into this job's home, not one folder above it. The runbook's hand-made runners use the same folder.
WORK_FOLDER = 'home/_work'
WORKER = 'Runner.Worker'


def say(msg):
    print(msg, flush=True)


def load(path=CONFIG):
    with open(path, encoding='utf-8') as f:
        cfg = json.load(f)
    problems = check_config(cfg)
    if problems:
        raise ValueError(f'{path}: ' + '; '.join(problems))
    return cfg


def positive(x):
    return isinstance(x, int) and not isinstance(x, bool) and x > 0


JOB_FIELDS = frozenset({'job', 'memory_mb', 'shards', 'gates', 'avoid'})


def check_config(cfg):
    out = []
    for key in ('repository', 'hosted', 'trusted', 'pools', 'jobs', 'stuck_seconds', 'fleet_stuck_seconds'):
        if key not in cfg:
            out.append(f'no {key!r}')
    pools = cfg.get('pools') or []
    launched = [p for p in pools if not p.get('static')]
    for key in ('beacon_fresh_seconds', 'dispatch') if launched else ():
        if key not in cfg:
            out.append(f'no {key!r} (a pool without "static": true has a dispatcher)')
    if out:
        return out
    hosted = cfg['hosted']
    if not (hosted is False or isinstance(hosted, str) and re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,62}', hosted)):
        out.append('hosted must be a GitHub-hosted runner label, or false for none')
    elif hosted is not False and self_hosted(cfg, hosted):
        out.append(f'hosted is {hosted!r}, a self-hosted, pool or retired label: untrusted runs go there')
    if hosted is False and 'upstream_sync' in cfg:
        out.append('upstream_sync needs a hosted label: upstream code runs on GitHub-hosted runners only')
    if 'upstream_sync' in cfg and cfg.get('private') is True:
        out.append('upstream_sync cannot go with "private": true: the sync check reads the sync tags anonymously, '
                   'which a private repository refuses, so every push run would be refused (drop upstream_sync if '
                   'this repository has no upstream sync)')
    if any(p.get('static') for p in pools) and cfg.get('private') is not True:
        out.append('a static pool needs "private": true: its runners have no job-started hook, so on a public '
                   'repository a pull request from a fork could name their labels (static pools: private repositories '
                   'only)')
    if 'private' in cfg and not isinstance(cfg['private'], bool):
        out.append('private must be true or false')
    for key in ('stuck_seconds', 'fleet_stuck_seconds') + (('beacon_fresh_seconds',) if launched else ()):
        if not positive(cfg[key]):
            out.append(f'{key} must be a positive whole number')
    for key in ('every_seconds', 'beacon_seconds', 'idle_passes') if launched else ():
        if not positive((cfg['dispatch'] or {}).get(key)):
            out.append(f'dispatch.{key} must be a positive whole number')
    if 'upstream_sync' in cfg:
        prefix = (cfg['upstream_sync'] or {}).get('tag_prefix')
        if not (isinstance(prefix, str) and TAG_PREFIX.fullmatch(prefix)):
            out.append('upstream_sync.tag_prefix must be a tag name prefix ending in / (a-z, 0-9, /, _ and -)')
        out += check_landing(cfg['upstream_sync'] or {})
    retired = cfg.get('retired_labels', [])
    if not (isinstance(retired, list) and all(isinstance(x, str) and LABEL.fullmatch(x) and x not in GENERIC
                                              for x in retired)):
        out.append(f'retired_labels must be a list of labels, none of {sorted(GENERIC)}')
    if 'reruns' in cfg and cfg['reruns'] not in [p.get('name') for p in launched]:
        out.append(f'reruns is {cfg["reruns"]!r}: it must name a dispatcher pool (where a person\'s re-run of failed '
                   'jobs may go)')
    out += check_release(cfg)
    rel = [release_pool(cfg)] if isinstance(cfg.get('release'), dict) and isinstance(release_pool(cfg), dict) else []
    for field, among in (('name', pools + rel), ('label', launched + rel), ('beacon', launched + rel)):
        got = [p.get(field) for p in among]
        if len(set(map(str, got))) != len(got):
            out.append(f'two pools with one {field}')
    out += check_retired(cfg, launched)
    for p in pools:
        who = f'pool {p.get("name")!r}'
        if not (isinstance(p.get('name'), str) and POOL.fullmatch(p['name'])):
            out.append(f'{who}: name must be a-z, 0-9, _ and - (it names the dispatcher\'s lock file)')
        seeds = p.get('seeds', [])   # a desk pool's warm caches: fork-fleet-desk-seed.py
        if not (isinstance(seeds, list) and all(
                isinstance(x, dict) and isinstance(x.get('name'), str) and POOL.fullmatch(x['name'])
                and all(positive(x.get(k)) for k in ('every_hours', 'max_age_hours', 'max_mb'))
                and x['max_age_hours'] >= x['every_hours'] and x['max_mb'] <= SEED_MAX_MB for x in seeds)):
            out.append(f'{who}: seeds must list {{"name" (a-z, 0-9, _, -), "every_hours", "max_age_hours" (at least '
                       f'every_hours), "max_mb" (at most {SEED_MAX_MB})}}, each a positive whole number')
        elif len({x['name'] for x in seeds}) != len(seeds):
            out.append(f'{who}: two seeds with one name')
        if not positive(p.get('slots')):
            out.append(f'{who}: slots must be a positive whole number')
        if not isinstance(p.get('waits'), bool):
            out.append(f'{who}: waits must be true or false')
        takes = p.get('takes', list(KINDS))
        if not (isinstance(takes, list) and takes and all(x in KINDS for x in takes)):
            out.append(f'{who}: takes must list some of {list(KINDS)}')
        if 'per_run' in p and (p.get('waits') is not False or not positive(p['per_run'])):
            out.append(f'{who}: per_run must be a positive whole number, on a pool that does not wait')
        if 'job_memory_mb' in p and (p.get('static') or not positive(p['job_memory_mb'])):
            out.append(f'{who}: job_memory_mb must be a positive whole number of megabytes, on a pool with a '
                       'dispatcher (a static pool is where a job goes when nothing else takes it)')
        if p.get('static'):
            got = p.get('runs_on')
            if not (isinstance(got, list) and got and all(isinstance(x, str) and LABEL.fullmatch(x) for x in got)
                    and set(got) - GENERIC):
                out.append(f'{who}: runs_on must list its runners\' labels, one of them not one of {sorted(GENERIC)}')
            elif any(dispatcher_or_retired(cfg, x) for x in got if x not in GENERIC):
                out.append(f'{who}: runs_on names a dispatcher pool\'s or a retired label')
            continue
        if not (isinstance(p.get('label'), str) and LABEL.fullmatch(p['label']) and p['label'] not in GENERIC):
            out.append(f'{who}: label must be one label of its own (a-z, 0-9, -), none of {sorted(GENERIC)}')
        if not (isinstance(p.get('beacon'), str) and VARIABLE.fullmatch(p['beacon'])):
            out.append(f'{who}: beacon must be a repository variable name (A-Z, 0-9, _; not GITHUB_)')
        launch = p.get('launch')
        if not (isinstance(launch, list) and launch and all(isinstance(x, str) and x for x in launch)):
            out.append(f'{who}: launch must be a command list')
    for kind in KINDS:
        if sum(1 for p in pools if p.get('waits') is True and kind in takes_of(p)) != 1:
            out.append(f'exactly one pool with "waits": true must take {kind} runs (where fleet mode queues them)')
        if hosted is False and not any(p.get('static') and kind in takes_of(p) for p in pools):
            out.append(f'with "hosted": false a static pool must take {kind} runs (where jobs that are not routed, '
                       're-runs of failed jobs and runs the dispatchers refuse go)')
    for j in cfg['jobs']:
        unknown = sorted(set(j) - JOB_FIELDS) if isinstance(j, dict) else []
        if unknown:
            out.append(f'job {j.get("job")!r}: unknown key {", ".join(map(repr, unknown))} (a job takes only '
                       f'{", ".join(sorted(JOB_FIELDS))}; a misspelled key would be ignored)')
        if not (isinstance(j.get('job'), str) and JOB_ID.fullmatch(j['job'])):
            out.append(f'job {j.get("job")!r}: the id must be a-z, 0-9 and _')
        if not positive(j.get('memory_mb')):
            out.append(f'job {j.get("job")!r}: memory_mb must be a positive number')
        if j.get('shards') is not None and not (positive(j['shards']) and j['shards'] < 1000):
            out.append(f'job {j.get("job")!r}: shards must be 1 to 999')
        out += avoid_problems(pools, j)
    if out:
        return out
    keys = [k for k, _ in job_keys(cfg)]
    if len(set(keys)) != len(keys):
        out.append('a job key twice')
    return out


RELEASE_FIELDS = frozenset({'_doc', 'workflow', 'variable', 'stuck_seconds', 'show_up_seconds', 'follow_tries', 'report_workflow', 'pool',
                            'jobs'})
RELEASE_POOL_FIELDS = frozenset({'_doc', 'name', 'label', 'slots', 'beacon', 'launch', 'waits', 'job_memory_mb'})
WORKFLOW_PATH = re.compile(r'\.github/workflows/[a-z0-9][a-z0-9._-]{0,80}\.yml')


def check_landing(sync):
    """upstream_sync's workflow, approvals and candidate (all three, or none): what an approved landing on the release
    pool is checked against (landing_refused)."""
    got = [sync.get(k) for k in ('workflow', 'approvals', 'candidate')]
    if got == [None] * 3:
        return []
    out = []
    if not (isinstance(got[0], str) and WORKFLOW_PATH.fullmatch(got[0])):
        out.append('upstream_sync.workflow must be a workflow path, .github/workflows/<name>.yml')
    for key, value in zip(('approvals', 'candidate'), got[1:]):
        if not (isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9._][A-Za-z0-9._/-]*', value) and '..' not in value):
            out.append(f'upstream_sync.{key} must be a {"file path" if key == "approvals" else "branch name"}')
    return out


def check_release(cfg):
    """The release's own jobs (CONFIG["release"]): which workflow they belong to, its setting, how long a job may wait
    for the release pool's runner, the pool (a dispatcher pool that never waits) and the jobs it takes."""
    if 'release' not in cfg:
        return []
    rel, out = cfg['release'], []
    if not isinstance(rel, dict):
        return ['release must be an object']
    unknown = sorted(set(rel) - RELEASE_FIELDS)
    if unknown:
        out.append(f'release: unknown key {", ".join(map(repr, unknown))}')
    workflow = rel.get('workflow')
    if not (isinstance(workflow, str) and WORKFLOW_PATH.fullmatch(workflow)):
        out.append('release.workflow must be a workflow path, .github/workflows/<name>.yml')
    elif workflow in (cfg.get('trusted') or {}).get('workflows', []):
        out.append('release.workflow is in trusted.workflows: a release run is trusted only by its own rule (a manual '
                   'run of or a push to a trusted branch)')
    report = rel.get('report_workflow')
    if report is not None and not (isinstance(report, str) and WORKFLOW_PATH.fullmatch(report)):
        out.append('release.report_workflow must be a workflow path, .github/workflows/<name>.yml')
    if not (isinstance(rel.get('variable'), str) and VARIABLE.fullmatch(rel['variable'])) \
            or rel.get('variable') == cfg.get('variable'):
        out.append('release.variable must be a repository variable name of its own (not the fork-tests setting)')
    for key in ('stuck_seconds', 'show_up_seconds', 'follow_tries'):
        if not positive(rel.get(key)):
            out.append(f'release.{key} must be a positive whole number')
    pool = rel.get('pool')
    if not isinstance(pool, dict):
        return out + ['release.pool must be a pool object']
    unknown = sorted(set(pool) - RELEASE_POOL_FIELDS)
    if unknown:
        out.append(f'release.pool: unknown key {", ".join(map(repr, unknown))} (the release pool has no static, '
                   'takes, per_run, seeds or retired)')
    if not (isinstance(pool.get('name'), str) and POOL.fullmatch(pool['name'])):
        out.append('release.pool: name must be a-z, 0-9, _ and -')
    if not (isinstance(pool.get('label'), str) and LABEL.fullmatch(pool['label']) and pool['label'] not in GENERIC):
        out.append(f'release.pool: label must be one label of its own (a-z, 0-9, -), none of {sorted(GENERIC)}')
    elif pool['label'] in (cfg.get('retired_labels') or []):
        out.append('release.pool: its label is in retired_labels (whose offline registrations dispatchers delete)')
    if not (isinstance(pool.get('beacon'), str) and VARIABLE.fullmatch(pool['beacon'])):
        out.append('release.pool: beacon must be a repository variable name')
    launch = pool.get('launch')
    if not (isinstance(launch, list) and launch and all(isinstance(x, str) and x for x in launch)):
        out.append('release.pool: launch must be a command list')
    if not positive(pool.get('slots')):
        out.append('release.pool: slots must be a positive whole number')
    if pool.get('waits') is not False:
        out.append('release.pool: waits must be false: a release never waits for this pool (stuck_seconds)')
    if 'job_memory_mb' in pool and not positive(pool['job_memory_mb']):
        out.append('release.pool: job_memory_mb must be a positive whole number of megabytes')
    jobs = rel.get('jobs')
    if not (isinstance(jobs, list) and jobs):
        return out + ['release.jobs must list the release jobs']
    for j in jobs:
        if not (isinstance(j, dict) and set(j) <= {'job', 'memory_mb'} and isinstance(j.get('job'), str)
                and JOB_ID.fullmatch(j['job']) and positive(j.get('memory_mb'))):
            out.append(f'release.jobs: {j!r} must be {{"job": <a-z, 0-9, _>, "memory_mb": <MB>}}')
    names = [j.get('job') for j in jobs if isinstance(j, dict)]
    if len(set(names)) != len(names):
        out.append('release.jobs: a job twice')
    return out


def avoid_problems(pools, job):
    """A job's `avoid` ({pool name: [kinds]}): the pools this job is never sent to for those kinds of run. Only a
    dispatcher pool that does not wait may be avoided: the pool that waits and the static pools are where a job goes
    when nothing else takes it (fleet mode, "hosted": false, re-runs), so avoiding one could leave it nowhere."""
    if 'avoid' not in job:
        return []
    who, got = f'job {job.get("job")!r}: avoid', job['avoid']
    if not (isinstance(got, dict) and got):
        return [f'{who} must be an object {{"<pool name>": ["push", ...]}}']
    out, named = [], {p.get('name'): p for p in pools}
    for name, kinds in got.items():
        pool = named.get(name)
        if pool is None:
            out.append(f'{who} names pool {name!r}, which the config does not have')
        elif pool.get('static') or pool.get('waits') is not False:
            out.append(f'{who} names pool {name!r}: only a dispatcher pool that does not wait may be avoided (the '
                       'static pools and the pool that waits are where a job goes when nothing else takes it)')
        if not (isinstance(kinds, list) and kinds and all(k in KINDS for k in kinds)):
            out.append(f'{who}[{name!r}] must list some of {list(KINDS)}')
    return out


def check_retired(cfg, launched):
    """A dispatcher pool's `retired`: the labels it had before. Its dispatcher deletes the offline registrations it
    made under them, so each must be this pool's alone: in retired_labels, no pool's label now, in no other pool's."""
    out, seen = [], set()
    listed, current = cfg.get('retired_labels', []), {p.get('label') for p in launched}
    # A label still retired is no pool's label now: a host still on the config that retired it deletes the offline
    # registrations under it (another pool's runners, before they connect). Reuse it only after it left retired_labels.
    if isinstance(listed, list):
        out += [f'{x!r} is a dispatcher pool\'s label and in retired_labels: take it out of retired_labels (and every '
                'retired) first' for x in listed if isinstance(x, str) and x in current]
    for p in cfg.get('pools') or []:
        if 'retired' not in p:
            continue
        who = f'pool {p.get("name")!r}'
        got = p['retired']
        if p.get('static'):
            out.append(f'{who}: retired is for a dispatcher pool (a static pool\'s runners are registered by hand)')
            continue
        if not (isinstance(got, list) and all(isinstance(x, str) for x in got)):
            out.append(f'{who}: retired must be a list of the labels it had before')
            continue
        unlisted = [x for x in got if not isinstance(listed, list) or x not in listed]
        now = [x for x in got if x in current]
        shared = [x for x in got if x in seen]
        if unlisted:
            out.append(f'{who}: retired {unlisted} must also be in retired_labels')
        if now:
            out.append(f'{who}: retired {now} is a dispatcher pool\'s label now: its registrations are that pool\'s')
        if shared:
            out.append(f'{who}: retired {shared} is another pool\'s too: whose registrations they are is unknown')
        seen.update(got)
    return out


def avoids(job, pool, kind):
    """Is this job never sent to this pool for this kind of run (its config `avoid`)?"""
    return kind in ((job.get('avoid') or {}).get(pool['name']) or ())


def holds(pool, job):
    """Does one job of this kind fit in this pool's per-job memory (`job_memory_mb`: the most a job there may use
    before it is slowed, its unit's MemoryHigh)? A pool without job_memory_mb holds every job, as before the setting.
    Fails closed: a job whose memory_mb is missing or not a number fits no pool that has one, and a job_memory_mb that
    is not a number holds no job (route may be handed a config that did not pass `load`)."""
    if 'job_memory_mb' not in pool:
        return True
    need, cap = job.get('memory_mb'), pool['job_memory_mb']
    return positive(need) and positive(cap) and need <= cap


def biggest_held(cfg, pool):
    """The biggest memory_mb of a job this pool holds (`holds`), or None when it holds none: route never sends it a
    bigger one, so its heartbeat counts free slots in this job, and a host's per-job cap needs to cover only this."""
    return max([j['memory_mb'] for _, j in pool_jobs(cfg, pool) if holds(pool, j)], default=None)


def dispatcher_or_retired(cfg, label):
    """Is this a dispatcher pool's label, one of its run labels, or a retired label (or a run label of one)?"""
    retired = cfg.get('retired_labels')
    pool = (cfg.get('release') or {}).get('pool') if isinstance(cfg.get('release'), dict) else None
    names = [p.get('label') for p in cfg.get('pools') or [] if not p.get('static')] + (
        retired if isinstance(retired, list) else []) + ([pool.get('label')] if isinstance(pool, dict) else [])
    return any(isinstance(n, str) and (label == n or label.startswith(n + '-')) for n in names)


def self_hosted(cfg, label):
    """Could a self-hosted runner of this fleet have this label: a generic one, a static pool's, a dispatcher pool's (or
    a run label of one) or a retired one? `hosted` must be none of them."""
    static = {x for p in cfg.get('pools') or [] if p.get('static') and isinstance(p.get('runs_on'), list)
              for x in p['runs_on']}
    return label in GENERIC or label in static or dispatcher_or_retired(cfg, label)


def takes_of(pool):
    got = pool.get('takes', KINDS)
    return got if isinstance(got, list) else KINDS


def job_keys(cfg):
    """[(key, job entry)] in CONFIG's order (its preference: the longest jobs first)."""
    out = []
    for j in cfg['jobs']:
        n = j.get('shards')
        out += [(f'{j["job"]}-{i}', j) for i in range(1, n + 1)] if n else [(j['job'], j)]
    return out


def mode_of(value):
    """The setting as one of MODES; ValueError for anything else (a typo must not quietly mean auto)."""
    got = (value or '').strip().lower() or 'auto'
    if got not in MODES:
        raise ValueError(f'the repository variable is {value!r}, not one of {", ".join(MODES)} (or unset: auto)')
    return got


def stamp(text):
    return calendar.timegm(time.strptime(text, '%Y-%m-%dT%H:%M:%SZ')) if text else None


def dispatched(cfg):
    """The pools a dispatcher serves for fork-tests; a "static" pool's runners are registered by hand and always there.
    The release pool (`release_pool`) is not one of them: fork-tests' route never sends a job there."""
    return [p for p in cfg['pools'] if not p.get('static')]


def release_pool(cfg):
    """The pool of the release's own jobs (CONFIG["release"]["pool"], the owner's Mac), or None."""
    return (cfg.get('release') or {}).get('pool')


def launched(cfg):
    """Every pool a dispatcher serves: fork-tests' pools and the release pool."""
    pool = release_pool(cfg)
    return dispatched(cfg) + ([pool] if pool else [])


def is_release_pool(cfg, pool):
    """Is this the release pool? Pool names are unique across fork-tests' pools and the release pool (check_config)."""
    return release_pool(cfg) is not None and pool.get('name') == release_pool(cfg).get('name')


def pool_jobs(cfg, pool):
    """[(key, job entry)] a pool's dispatcher starts runners for: the release jobs on the release pool, fork-tests'
    jobs (job_keys) on every other pool. A job key of the other kind on a pool finds no runner (fleet_job)."""
    if is_release_pool(cfg, pool):
        return [(j['job'], j) for j in cfg['release']['jobs']]
    return job_keys(cfg)


def release_workflow(cfg):
    """The release workflow's path (".github/workflows/fork-release.yml"), or None when the config has no release."""
    return (cfg.get('release') or {}).get('workflow')


def landing_workflow(cfg):
    """The upstream sync's workflow, whose approved landing may use the release pool, or None: no landing may."""
    return (cfg.get('upstream_sync') or {}).get('workflow') if cfg.get('release') else None


def is_landing(cfg, env):
    """Is this a run of the upstream sync's workflow (its release is a workflow_call: the caller's workflow ref)?"""
    sync = landing_workflow(cfg)
    return bool(sync) and (env.get('GITHUB_WORKFLOW_REF') or '').startswith(f'{cfg["repository"]}/{sync}@')


def fleet_labels(cfg):
    """Labels that mark a job as the fleet's: the watch and the sweep handle a job asking for one. retired_labels keep
    a job queued on a pool's old label (a run routed before the change) handled until it is gone."""
    return ({p['label'] for p in launched(cfg)} | set(cfg.get('retired_labels', []))
            | {x for p in cfg['pools'] if p.get('static') for x in p['runs_on'] if x not in GENERIC})


def is_fleet(cfg, job):
    return bool(set(job.get('labels') or ()) & fleet_labels(cfg))


# ---------------------------------------------------------------- the rule: route, dispatcher, sweep and the hook

def refused(cfg, env, event, landing=False):
    """Why this run may NOT use the fleet, or None when it may. env: the GITHUB_* variables; event: the payload.
    `landing`: the question is about the release pool, which an approved landing of the upstream sync may use too
    (sync_refused). Every other pool leaves it False: no job of the sync ever runs there."""
    repo, trusted = cfg['repository'], cfg['trusted']
    if env.get('GITHUB_REPOSITORY') != repo:
        return f'repository {env.get("GITHUB_REPOSITORY")!r}, not {repo}'
    ref = env.get('GITHUB_WORKFLOW_REF') or ''
    # The release workflow (CONFIG["release"]["workflow"]) is trusted only as a manual run of, or a push to, a
    # trusted branch of this repository (a push run may take the owner's Mac, at its first attempt or at the rescue's
    # re-run from route when GitHub had no runner). Its workflow_call from the upstream sync carries the caller's
    # workflow ref: refused here (owner decision 2026-11-12), but for an approved landing's macOS jobs on the release
    # pool (owner decision 2026-12-26, sync_refused).
    if landing and is_landing(cfg, env):
        return sync_refused(cfg, env, event)
    release = release_workflow(cfg)
    is_release = bool(release) and ref.startswith(f'{repo}/{release}@')
    if not is_release and not any(ref.startswith(f'{repo}/{w}@') for w in trusted['workflows']):
        return f'workflow {ref!r} is not one of {trusted["workflows"]}' + (
            f' or a run of {release}' if release else '')
    kind = env.get('GITHUB_EVENT_NAME')
    for name in ('GITHUB_ACTOR', 'GITHUB_TRIGGERING_ACTOR'):
        if env.get(name) in trusted['actors']:
            continue
        if (name == 'GITHUB_TRIGGERING_ACTOR' and is_release and kind == 'push' and env.get(name) == RESCUER
                and str(env.get('GITHUB_RUN_ATTEMPT')) == '2'):
            continue   # the rescue's one re-run of a trusted push (rescue_hosted): the same pushed commit, attempt 2
        if is_release and kind == 'workflow_dispatch' and env.get(name) == RESCUER and follow_up_tag(env, event):
            continue   # a macOS follow-up macos_follow started with fork-fleet.yml's token; it builds a commit on main
        return f'{name} is {env.get(name)!r}, not a trusted actor'
    if not isinstance(event, dict):
        return 'no event payload'
    if is_release:
        if kind not in ('workflow_dispatch', 'push'):
            return (f'a {kind!r} run of the release workflow (only a manual run of a trusted branch or a push to one '
                    'is trusted)')
        how = 'manual' if kind == 'workflow_dispatch' else 'push'
        branches = [f'refs/heads/{b}' for b in trusted['push_branches']]
        if env.get('GITHUB_REF') not in branches or not any(ref == f'{repo}/{release}@{b}' for b in branches):
            return (f'a {how} release run of {env.get("GITHUB_REF")!r} (workflow {ref!r}), not of a trusted branch '
                    f'({", ".join(trusted["push_branches"])})')
        if (event.get('repository') or {}).get('full_name') != repo:
            return f'a {how} run of another repository'
        return made_by_the_sync(cfg, env.get('GITHUB_SHA')) if kind == 'push' else None
    if kind == 'push':
        branches = [f'refs/heads/{b}' for b in trusted['push_branches']]
        if env.get('GITHUB_REF') not in branches:
            return f'a push to {env.get("GITHUB_REF")!r}'
        if (event.get('repository') or {}).get('full_name') != repo:
            return 'a push to another repository'
        return made_by_the_sync(cfg, env.get('GITHUB_SHA'))
    if kind != 'pull_request':
        return f'a {kind!r} event'
    pr = event.get('pull_request') or {}
    for side in ('head', 'base'):
        got = ((pr.get(side) or {}).get('repo') or {}).get('full_name')
        if got != repo:
            return f'a pull request whose {side} is {got!r}'
    if (pr.get('user') or {}).get('login') not in trusted['actors']:
        return f'a pull request opened by {(pr.get("user") or {}).get("login")!r}'
    return None


def landing_of(env, event):
    """(prepared branch, its head) a run of the upstream sync was started with, from the event's inputs, else from its
    run name in GitHub's record of the run (LANDING_TITLE); None for a run that lands no prepared series."""
    if isinstance(event, dict) and 'inputs' in event:
        inputs = event['inputs'] if isinstance(event['inputs'], dict) else {}
        ref, sha = inputs.get('series_ref'), inputs.get('series_sha')
        return (ref, sha) if isinstance(ref, str) and ref and isinstance(sha, str) and sha else None
    m = LANDING_TITLE.fullmatch(env.get('FLEET_RUN_TITLE') or '')
    return (m['ref'], m['sha']) if m else None


def sync_refused(cfg, env, event):
    """Why the macOS jobs of this run of the upstream sync may NOT use the release pool, or None: only a manual run on
    a trusted branch, started and triggered by a trusted actor (never the rescue's re-run), that lands a series main
    approves now (landing_refused). RELEASE_SHA (route's environment): the commit the release builds."""
    repo, sync = cfg['repository'], landing_workflow(cfg)
    if env.get('GITHUB_EVENT_NAME') != 'workflow_dispatch':
        return f'a {env.get("GITHUB_EVENT_NAME")!r} run of the upstream sync (only a manual landing may use the pool)'
    for name in ('GITHUB_ACTOR', 'GITHUB_TRIGGERING_ACTOR'):
        if env.get(name) not in cfg['trusted']['actors']:
            return f'{name} is {env.get(name)!r}, not a trusted actor'
    branches = [f'refs/heads/{b}' for b in cfg['trusted']['push_branches']]
    if env.get('GITHUB_REF') not in branches or env['GITHUB_WORKFLOW_REF'] != f'{repo}/{sync}@{env["GITHUB_REF"]}':
        return (f'a run of the upstream sync on {env.get("GITHUB_REF")!r} (workflow {env["GITHUB_WORKFLOW_REF"]!r}), '
                'not on a trusted branch')
    if not isinstance(event, dict):
        return 'no event payload'
    if (event.get('repository') or {}).get('full_name') != repo:
        return 'a run of another repository'
    return landing_refused(cfg, landing_of(env, event), env.get('RELEASE_SHA'))


def approval(git, text, main, prepared, branch):
    """The one check of the approval list (.github/fork-follow-approved.txt, whose head says what a line means):
    fork-follow.sh's plan asks it (the `approval` command) and so does landing_refused. text: the list; git(*args): git
    in a repository that has `main` (the series head) and `prepared` (the head of the prepared branch `branch`).
    Returns {bad: lines that are not of the form, approved: [(approved head, series commit)] of the line that names
    `prepared`, else of the nearest unlanded branch=<branch> line it descends from (two: which one cannot be told),
    merges: merge commits on top of the approved head, current: does main have the series commit}."""
    def inside(a, b):
        return git('merge-base', '--is-ancestor', a, b).returncode == 0

    def listed(*args):
        got = git('rev-list', *args)
        if got.returncode != 0:
            raise ValueError(f'git rev-list exit {got.returncode}')
        return got.stdout.split()
    lines = [x for x in (line.split('#', 1)[0] for line in text.split('\n')) if x.strip()]
    out = {'bad': [x for x in lines if not re.match(r'[0-9a-f]{40}\s+[0-9a-f]{40}(\s|$)', x)],
           'approved': [], 'merges': [], 'current': False}
    if out['bad']:
        return out
    rows = [x.split() for x in lines]
    out['approved'] = sorted({(r[0], r[1]) for r in rows if r[0] == prepared})
    if not out['approved']:
        near = {}
        for head, commit in sorted({(r[0], r[1]) for r in rows if r[2:3] == [f'branch={branch}']}):
            if inside(head, prepared) and not inside(head, main):
                near.setdefault(int(listed('--count', f'{head}..{prepared}')[0]), []).append((head, commit))
        out['approved'] = near[min(near)] if near else []
    if len(out['approved']) == 1:
        (head, commit), = out['approved']
        out['merges'] = listed('--merges', f'{head}..{prepared}')
        out['current'] = inside(commit, main)
    return out


def cmd_approval(path, at, main, prepared, branch, run=subprocess.run):
    """approval: fork-follow.sh's own question, in its checkout, about the list `path` at commit `at` (no such file is
    an empty list). Prints one `bad LINE`, `approved HEAD COMMIT`, `merge COMMIT` or `current` a line."""
    def git(*args):
        return run(['git', *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                   text=True, check=False)
    got = git('show', f'{at}:{path}')
    out = approval(git, got.stdout if got.returncode == 0 else '', main, prepared, branch)
    print('\n'.join([f'bad {x}' for x in out['bad']] + [f'approved {h} {c}' for h, c in out['approved']]
                    + [f'merge {x}' for x in out['merges']] + ['current'] * out['current']))
    return 0


def landing_refused(cfg, landing, commit=None, run=subprocess.run):
    """Why the release pool may NOT build this landing of a prepared series, or None (owner decision 2026-12-26): main's
    own approval list, read now, must approve the series head (`approval`). The Mac has no containment, so this is all
    that stands before it. landing: (prepared branch, its head) or None. commit: what the release builds, else the
    sync's candidate branch (the dispatcher and the gate are not told the commit): it must be that head plus plain
    commits. A landing whose head main already has is refused: such a run rebases onto upstream by itself, code no
    review approved. Read anonymously in a scratch repository, like release_commit_refused; any doubt refuses, and a
    refusal only ever means GitHub-hosted."""
    sync = cfg['upstream_sync']
    if not landing:
        return 'the upstream sync without a prepared series: nothing approved its commit'
    branch, sha = landing
    if not SHA.fullmatch(sha):
        return f'the prepared series {sha!r} is not a full sha, so whether it is approved cannot be told'
    if commit is not None and not SHA.fullmatch(commit):
        return f'the release commit {commit!r} is not a full sha, so whether its landing is approved cannot be told'
    main, built = 'refs/heads/main', 'refs/heads/built'
    plain = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_NOSYSTEM': '1',
             'GIT_CONFIG_GLOBAL': '/dev/null'}
    unsure = f'whether the landing of {sha[:12]} is approved cannot be told'
    with tempfile.TemporaryDirectory(prefix='fork-fleet-landing-') as d:
        def git(*args):
            return run(['git', '-c', 'protocol.version=2', '-c', 'http.version=HTTP/1.1', '-c', 'gc.auto=0', '-c',
                        'maintenance.auto=false', *args], env=plain, cwd=d, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=RELEASE_CHECK_SECONDS, check=False)
        try:
            for verb, *args in (('init', '-q', '--bare'),
                                ('remote', 'add', 'origin', SYNC_REMOTE.format(cfg['repository'])),
                                ('fetch', '-q', '--no-tags', '--filter=tree:0', 'origin',
                                 f'+refs/heads/{cfg["trusted"]["push_branches"][0]}:{main}',
                                 f'+{commit or "refs/heads/" + sync["candidate"]}:{built}')):
                got = git(verb, *args)
                if got.returncode != 0:
                    said = first_line(got.stderr, prefer=('fatal:', 'error:'))
                    return f'{unsure} (git {verb} exit {got.returncode}{": " + said if said else ""})'
            landed, on_top = (git('merge-base', '--is-ancestor', sha, x).returncode for x in (main, built))
            if landed not in (0, 1) or on_top not in (0, 1):
                return f'{unsure} (git merge-base exit {landed}, {on_top})'
            if landed == 0:
                return f'the prepared series {sha[:12]} is on main already: its approval covers nothing more'
            merges = git('rev-list', '--merges', f'{sha}..{built}')
            if on_top == 1 or merges.returncode != 0 or merges.stdout.strip():
                return f'the release does not build the prepared series {sha[:12]} plus plain commits'
            text = git('show', f'{main}:{sync["approvals"]}')
            if text.returncode != 0:
                return f'{unsure} (main has no readable {sync["approvals"]})'
            got = approval(git, text.stdout, main, sha, branch)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            return f'{unsure} ({e.__class__.__name__})'
    if got['bad'] or len(got['approved']) > 1:
        return f'{unsure}: {sync["approvals"]} on main has a malformed line, or two lines for it'
    if not got['approved']:
        return f'main\'s {sync["approvals"]} does not approve the prepared series {sha[:12]}'
    if got['merges'] or not got['current']:
        return (f'the approval of the prepared series {sha[:12]} does not hold: a merge on top of the approved head, or '
                'a series commit main does not have')
    return None


def made_by_the_sync(cfg, sha, run=subprocess.run):
    """Why a push of commit `sha` may not use the fleet because the upstream sync made it, or None.

    Owner decision: upstream's code runs on GitHub-hosted runners only. The sync (fork-follow-push.sh advance) moves
    main with the owner's token, so its push run passes every other check here. It first tags the commit
    <upstream_sync.tag_prefix><sha> in this repository and moves main only when that push worked. A tag here can only
    be made by a holder of push rights (the owner, the sync's token): nothing an upstream commit holds (its message,
    author, files, a branch or pull request upstream) makes or removes one. And a tag only ever sends a run to
    GitHub-hosted runners, so the worst a stray tag does is that. Read anonymously (the job hook has no token), from
    / so git never reads a checkout's .git/config (actions/checkout keeps the job's token there); any doubt (no full
    sha, git failing, a timeout) refuses. Such a refusal is final where it is made: `route` sends the whole run
    GitHub-hosted and the gate kills the job; only the dispatcher asks again, on its next pass."""
    if 'upstream_sync' not in cfg:
        return None   # this repository has no upstream sync
    if not (isinstance(sha, str) and SHA.fullmatch(sha)):
        return f'the pushed commit {sha!r} is not a full sha, so whether the upstream sync made it cannot be told'
    ref = f'refs/tags/{cfg["upstream_sync"]["tag_prefix"]}{sha}'
    plain = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_NOSYSTEM': '1',
             'GIT_CONFIG_GLOBAL': '/dev/null'}   # no git config of whoever runs this (the job hook: a runner user)
    try:
        # HTTP/1.1: over HTTP/2 GitHub answered this anonymous read with 103 then 401 most of the time on one host.
        got = run(['git', '-c', 'protocol.version=2', '-c', 'http.version=HTTP/1.1', 'ls-remote', '--exit-code',
                   SYNC_REMOTE.format(cfg['repository']), ref], env=plain, cwd='/', stdin=subprocess.DEVNULL,
                  capture_output=True, text=True, timeout=SYNC_CHECK_SECONDS,
                  check=False)   # cwd: never a checkout, whose .git/config holds a token
    except (OSError, subprocess.SubprocessError) as e:
        return f'whether the upstream sync made {sha[:12]} cannot be told ({e.__class__.__name__})'
    if got.returncode == 2:   # --exit-code: the remote has no such ref
        return None
    if got.returncode == 0:
        return (f'commit {sha[:12]} was pushed by the upstream sync (tag {ref}): upstream code runs on '
                'GitHub-hosted runners only')
    said = first_line(got.stderr, prefer=('fatal:', 'error:'))
    return (f'whether the upstream sync made {sha[:12]} cannot be told (git ls-remote exit {got.returncode}'
            f'{": " + said if said else ""})')


def release_commit_refused(cfg, sha, run=subprocess.run):
    """Why the release pool may NOT build commit `sha`, or None: it must be on a trusted branch (main). The Mac has no
    containment (the owner's user, the signing secrets), and the release builds whatever its ref input names: any
    branch, an unmerged pull request's head, another fork's pull request commit by sha. The trust rule (`refused`)
    sees only the workflow's own branch, and fork-release.sh's on-main check runs only before a publish. So
    route-release (preflight's resolved commit) and the gate hook (the event's inputs.ref) check the commit itself:
    its fetch from this repository with the trusted branches, commits only, and git's merge-base. Anonymous like
    made_by_the_sync, in a scratch repository of its own (never a checkout's .git/config); any doubt (no full sha, a
    commit or branch that cannot be fetched, git failing, a timeout) refuses, and a refusal only ever means
    GitHub-hosted."""
    branches = cfg['trusted']['push_branches']
    if not (isinstance(sha, str) and SHA.fullmatch(sha)):
        return f'the release commit {sha!r} is not a full sha, so whether it is on {", ".join(branches)} cannot be told'
    plain = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_NOSYSTEM': '1',
             'GIT_CONFIG_GLOBAL': '/dev/null'}
    with tempfile.TemporaryDirectory(prefix='fork-fleet-release-') as d:
        def git(*args):
            return run(['git', '-c', 'protocol.version=2', '-c', 'http.version=HTTP/1.1', *args], env=plain, cwd=d,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=RELEASE_CHECK_SECONDS,
                       check=False)
        try:
            for verb, *args in (('init', '-q', '--bare'),
                                ('fetch', '-q', '--no-tags', '--filter=tree:0', SYNC_REMOTE.format(cfg['repository']),
                                 sha, *[f'+refs/heads/{b}:refs/heads/{b}' for b in branches])):
                got = git(verb, *args)
                if got.returncode != 0:
                    said = first_line(got.stderr, prefer=('fatal:', 'error:'))
                    return (f'whether the release commit {sha[:12]} is on {", ".join(branches)} cannot be told (git '
                            f'{verb} exit {got.returncode}{": " + said if said else ""})')
            for b in branches:
                got = git('merge-base', '--is-ancestor', sha, f'refs/heads/{b}')
                if got.returncode == 0:
                    return None
                if got.returncode != 1:
                    return (f'whether the release commit {sha[:12]} is on {b} cannot be told (git merge-base exit '
                            f'{got.returncode})')
        except (OSError, subprocess.SubprocessError) as e:
            return (f'whether the release commit {sha[:12]} is on {", ".join(branches)} cannot be told '
                    f'({e.__class__.__name__})')
    return (f'the release builds commit {sha[:12]}, which is not on {", ".join(branches)}: only a merged commit is '
            'built on the release pool')


def release_input_refused(cfg, env, event, check=release_commit_refused):
    """The gate's own check of a release run's commit, or None for any other run: the event's inputs.ref (what the
    release's preflight builds) must name a trusted branch or a commit on one (release_commit_refused). Anything else,
    a missing input included, refuses. A push run builds its pushed commit (preflight: inputs.ref || github.sha),
    which must be on a trusted branch too."""
    release = release_workflow(cfg)
    if not release or not (env.get('GITHUB_WORKFLOW_REF') or '').startswith(f'{cfg["repository"]}/{release}@'):
        return None
    if env.get('GITHUB_EVENT_NAME') == 'push':
        return check(cfg, env.get('GITHUB_SHA'))
    inputs = event.get('inputs') if isinstance(event, dict) else None
    ref = inputs.get('ref') if isinstance(inputs, dict) else None
    if ref in cfg['trusted']['push_branches']:
        return None
    if isinstance(ref, str) and SHA.fullmatch(ref):
        return check(cfg, ref)
    return (f'a release run of {ref!r} (its ref input): only a trusted branch or a commit on one is built on the '
            'release pool')


def follow_up_tag(env, event):
    """The tag a macOS follow-up run adds macOS to (fork-release.yml's macos_for input, or its run name in GitHub's
    record of the run), else None."""
    inputs = event.get('inputs') if isinstance(event, dict) else None
    tag = inputs.get('macos_for') if isinstance(inputs, dict) else None
    if isinstance(tag, str) and tag:
        return tag
    title = env.get('FLEET_RUN_TITLE') or ''
    return title[len(FOLLOW_TITLE):] or None if title.startswith(FOLLOW_TITLE) else None


def first_line(text, limit=200, prefer=()):
    """The first non-empty line of a tool's output, printable characters only and at most `limit` long, for a log
    line: never more than one line, so it cannot add a line (a workflow command) of its own. With `prefer`, the first
    line that starts with one of those words comes first (git's `fatal:` after a `warning:` line), else the first."""
    lines = [x for x in (''.join(c for c in line if c.isprintable()).strip() for line in (text or '').splitlines())
             if x]
    return next((x for x in lines if x.startswith(prefer)), lines[0] if lines else '')[:limit]


def command_text(text):
    """text for the message of a workflow command (::error::, ::notice::): the runner reads %25, %0D and %0A in it as
    %, a carriage return and a line break, so a % written as it is (one from git's stderr, say) is escaped first."""
    return text.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')


def facts_of_run(run):
    """The GITHUB_* variables `refused` reads, from GitHub's own record of a workflow run (never from a job)."""
    repo = (run.get('repository') or {}).get('full_name')
    path = (run.get('path') or '').split('@')[0]
    return {'GITHUB_REPOSITORY': repo, 'GITHUB_WORKFLOW_REF': f'{repo}/{path}@refs/heads/{run.get("head_branch")}',
            'GITHUB_ACTOR': (run.get('actor') or {}).get('login'),
            'GITHUB_TRIGGERING_ACTOR': (run.get('triggering_actor') or {}).get('login'),
            'GITHUB_EVENT_NAME': run.get('event'), 'GITHUB_REF': f'refs/heads/{run.get("head_branch")}',
            'GITHUB_SHA': run.get('head_sha'), 'GITHUB_RUN_ATTEMPT': str(run.get('run_attempt')),
            'FLEET_RUN_TITLE': run.get('display_title') or ''}


def run_refused(cfg, gh, run, landing=False):
    """`refused` for a run as GitHub records it (landing: see there). A pull request run must list its pull requests (GitHub lists none for
    one from a fork); each is read from pulls/<n>, and its head must be the run's head repository."""
    env = facts_of_run(run)
    if env['GITHUB_EVENT_NAME'] != 'pull_request':
        return refused(cfg, env, {'repository': run.get('repository') or {}}, landing)
    prs = run.get('pull_requests') or []
    if not prs:
        return 'a pull request run with no pull request of this repository (one from a fork)'
    head = (run.get('head_repository') or {}).get('full_name')
    for p in prs:
        pull = gh.call(f'pulls/{int(p["number"])}')
        got = ((pull.get('head') or {}).get('repo') or {}).get('full_name')
        if got != head:
            return f'pull request #{p["number"]} has head {got!r}, the run {head!r}'
        why = refused(cfg, env, {'pull_request': {'head': {'repo': {'full_name': head}}, 'base': pull.get('base'),
                                                  'user': pull.get('user')}})
        if why:
            return why
    return None


def read_event(env):
    path = env.get('GITHUB_EVENT_PATH')
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f), None
    except (TypeError, OSError, ValueError) as e:
        return None, f'the event file {path!r} cannot be read ({e.__class__.__name__})'


def made_for(env):
    """Why this job is not the one its runner was made for, or None. The dispatcher's launcher puts FORK_FLEET_RUN and
    FORK_FLEET_ATTEMPT in the runner's environment from a root-only file; a workflow cannot set the hook's environment."""
    want = (env.get('FORK_FLEET_RUN'), env.get('FORK_FLEET_ATTEMPT'))
    got = (env.get('GITHUB_RUN_ID'), env.get('GITHUB_RUN_ATTEMPT'))
    if not all(want):
        return 'this runner was not started by the dispatcher (no FORK_FLEET_RUN in its environment)'
    if want != got:
        return f'this runner was made for run {want[0]} attempt {want[1]}, not run {got[0]} attempt {got[1]}'
    return None


def ps_parent(pid, run=subprocess.run):
    """(command name, parent pid) of a process from ps, for a system with no /proc (macOS), or None."""
    try:
        got = run(['/bin/ps', '-o', 'ppid=', '-o', 'comm=', '-p', str(int(pid))], capture_output=True, text=True,
                  timeout=10, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    parts = got.stdout.strip().split(None, 1) if got.returncode == 0 else []
    if len(parts) != 2 or not parts[0].isdigit():
        return None
    return os.path.basename(parts[1].strip()), int(parts[0])


def worker_above(pid=None, proc='/proc', parent=ps_parent):
    """The pid of the nearest Runner.Worker among this process's ancestors, or None. With no `proc` folder (macOS),
    each step is read from ps."""
    pid = os.getppid() if pid is None else pid
    if not os.path.isdir(proc):
        for _ in range(64):
            if pid <= 1:
                return None
            got = parent(pid)
            if got is None:
                return None
            if got[0] == WORKER:
                return pid
            pid = got[1]
        return None
    for _ in range(64):
        if pid <= 1:
            return None
        try:
            with open(f'{proc}/{pid}/stat', encoding='utf-8', errors='replace') as f:
                stat = f.read()
        except OSError:
            return None
        comm, rest = stat[stat.index('(') + 1:stat.rindex(')')], stat[stat.rindex(')') + 2:].split()
        if comm == WORKER:
            return pid
        pid = int(rest[1])
    return None


def stop_job(why, kill=os.kill, find=worker_above, pause=time.sleep):
    """Refuse the job for good: an exit code alone would let the job's `if: always()` steps run."""
    say(f'::error::fork-fleet: this job may not run on a fleet runner: {command_text(why)} (.github/fork-fleet.md)')
    pid = find()
    if pid is None:
        say(f'::error::fork-fleet: no {WORKER} above this hook, so the job cannot be stopped: failing the hook')
        return 1
    pause(2)   # the worker waits for this hook, so nothing of the job runs meanwhile; the log line above gets out
    kill(pid, signal.SIGKILL)
    return 1


def gate(cfg, env, stop=stop_job, release_check=release_commit_refused):
    event, why = read_event(env)
    pool = release_pool(cfg)   # a landing is only ever allowed on the release pool's own runners (dispatch_pass's names)
    landing = bool(pool) and bool(re.fullmatch(re.escape(pool['label']) + '-[0-9]+', env.get('RUNNER_NAME') or ''))
    why = (why or made_for(env) or refused(cfg, env, event, landing)
           or release_input_refused(cfg, env, event, release_check))
    if why:
        return stop(why)
    say(f'fork-fleet: allowed (run {env.get("GITHUB_RUN_ID")} attempt {env.get("GITHUB_RUN_ATTEMPT")}, '
        f'{env.get("GITHUB_EVENT_NAME")} {env.get("GITHUB_REF")})')
    return 0


# ---------------------------------------------------------------- GitHub

ETAG = re.compile(r'(?:W/)?"[\x21\x23-\x7e]{1,200}"')   # an entity tag as GitHub sends it, weak or strong
CACHE_KEEP = 24 * 3600   # seconds an answer nobody asked for again stays in the shared cache


class ETagCache:
    """GET answers with their ETag, one file per URL in a folder that every dispatcher on this host shares (its lock
    folder, #2724): the next read of the same URL asks with If-None-Match, and GitHub's 304 for an answer that has not
    changed does not count against the token's hourly limit. So a list one pool's dispatcher read is free for the other
    pool's, and an unchanged one is free every pass. The ETag only ever saves the body: GitHub decides each time, so an
    old entry (another process, a restart, another pool) is either confirmed by a 304 or replaced by a full answer.
    An entry that is unreadable, half written, for another URL or without a body is no entry: a full read. Each file
    is written whole (a temporary file renamed over it), so a reader sees the old answer or the new one."""

    def __init__(self, folder):
        self.folder = folder

    def path(self, url):
        return os.path.join(self.folder, hashlib.sha256(url.encode()).hexdigest() + '.json')

    def get(self, url):
        """(etag, body bytes) when a whole entry for this URL is stored, else None."""
        try:
            with open(self.path(url), encoding='utf-8') as f:
                got = json.load(f)
            etag, body = got['etag'], got['body']
            if got['url'] != url or not isinstance(etag, str) or not ETAG.fullmatch(etag) or not isinstance(body, str):
                return None
            raw = body.encode()
            json.loads(raw)   # a body that does not parse would make the 304 a broken answer
            return etag, raw
        except (OSError, ValueError, KeyError, TypeError, UnicodeError):
            return None

    def put(self, url, etag, body):
        """Store a full answer; a missing or odd ETag, a body that is not text, or a folder that cannot be written
        leaves nothing (the next read is a full one)."""
        if not isinstance(etag, str) or not ETAG.fullmatch(etag):
            return
        try:
            text = body.decode()
        except UnicodeError:
            return
        self.write(self.path(url), {'url': url, 'etag': etag, 'body': text})

    def write(self, path, record):
        try:
            os.makedirs(self.folder, mode=0o700, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.folder, prefix='.new-')
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    json.dump(record, f, separators=(',', ':'))
                os.replace(tmp, path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except (OSError, UnicodeError):
            return

    def touch(self, url):
        """A 304 confirmed this entry: it is in use (prune keeps it)."""
        try:
            os.utime(self.path(url))
        except OSError:
            pass

    def prune(self, now, keep=CACHE_KEEP):
        """Delete entries nobody read for `keep` seconds (the jobs of runs long over), and temporary files a stopped
        writer left. Returns how many."""
        gone = 0
        try:
            names = os.listdir(self.folder)
        except OSError:
            return 0
        for name in names:
            if not (name.endswith('.json') or name.startswith('.new-')):
                continue
            path = os.path.join(self.folder, name)
            try:
                old = now - os.stat(path).st_mtime > (keep if name.endswith('.json') else 3600)
                if old:
                    os.unlink(path)
                    gone += 1
            except OSError:
                pass
        return gone


SUMMARY_304_EVERY = 300   # seconds between a dispatcher's 304 summary lines to the journal


def _send_journal(row):
    """Send one JSON telemetry row to /dev/log. A missing or busy journal cannot block a request."""
    if not os.environ.get('JOURNAL_STREAM'):
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(b'<14>fork-github: ' + json.dumps(row).encode(), '/dev/log')
    except (AttributeError, OSError, TypeError, ValueError):
        pass


def journal_response(status, headers, route, caller='fleet', now=time.time):
    """Fixed labels and numeric counters only. A missing or busy journal cannot block a request."""
    if not os.environ.get('JOURNAL_STREAM'):
        return
    try:
        row = {'t': now(), 'k': 'rest', 'u': caller, 'route': route, 'status': status}
        if (headers or {}).get('x-ratelimit-resource') == 'core':
            row['resource'] = 'core'
        for key in ('limit', 'remaining', 'used', 'reset'):
            value = (headers or {}).get('x-ratelimit-' + key)
            if value and str(value).isascii() and str(value).isdigit():
                row[key] = int(value)
        _send_journal(row)
    except (AttributeError, OSError, TypeError, ValueError):
        pass


class Summary304:
    """Rolls free cached 304 responses into one fork-github summary line per `every` seconds (default 5 min),
    with counts per caller and per (caller, route, resource, reset). Flush on stop so the last window is not lost."""

    def __init__(self, caller='fleet', every=SUMMARY_304_EVERY, now=time.time):
        self.caller = caller
        self.every = every
        self.now = now
        self.counts = {}
        self.since = None

    def record(self, caller, route, headers=None, t=None):
        t = self.now() if t is None else t
        resource = 'core' if (headers or {}).get('x-ratelimit-resource') == 'core' else None
        raw_reset = (headers or {}).get('x-ratelimit-reset')
        reset = int(raw_reset) if raw_reset and str(raw_reset).isascii() and str(raw_reset).isdigit() else None
        if self.since is None:
            self.since = t
        key = (caller, route, resource, reset)
        self.counts[key] = self.counts.get(key, 0) + 1
        self.flush(force=False, t=t)

    def flush(self, force=False, t=None):
        if not self.counts:
            self.since = None
            return False
        t = self.now() if t is None else t
        since = t if self.since is None else self.since
        if not force and 0 <= t - since < self.every:
            return False
        pending = self.counts
        self.counts = {}
        self.since = None
        if not os.environ.get('JOURNAL_STREAM'):
            return False
        callers = {}
        entries = []
        for (caller, route, resource, reset), count in sorted(
            pending.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] or '', kv[0][3] or 0)
        ):
            callers[caller] = callers.get(caller, 0) + count
            entry = {'u': caller, 'route': route, 'count': count}
            if resource:
                entry['resource'] = resource
            if reset is not None:
                entry['reset'] = reset
            entries.append(entry)
        row = {
            't': t,
            'k': 'rest-304-summary',
            'u': self.caller,
            'status': 304,
            'since': since,
            'total': sum(callers.values()),
            'callers': callers,
            'entries': entries,
        }
        _send_journal(row)
        return True


class Tally:
    """GitHub calls of one dispatcher: `counted` count against the token's hourly limit, `free` were 304s."""

    def __init__(self, now):
        self.counted, self.free, self.since = 0, 0, now


class GitHub:
    def __init__(self, token, repo, cache=None, tally=None, caller='fleet', summary_304=None, now=time.time):
        self.token, self.repo, self.cache, self.tally = token, repo, cache, tally
        self.caller = caller
        self.now = now
        self.summary_304 = summary_304 if summary_304 is not None else Summary304(caller=caller, now=now)

    def call(self, path, method='GET', data=None):
        """path: below /repos/<repo>/, or from the API's root when it starts with /. With a cache, a GET asks with
        the stored ETag and a 304 returns the stored body."""
        if not self.token:
            raise ValueError(f'no token for {path}')
        body = None if data is None else json.dumps(data).encode()
        url = f'{API}{path}' if path.startswith('/') else f'{API}/repos/{self.repo}/{path}'
        headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'fork-fleet',
                   'Authorization': f'Bearer {self.token}'}
        stored = self.cache.get(url) if self.cache and method == 'GET' else None
        if stored:
            headers['If-None-Match'] = stored[0]
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        route = next(
            (name for name in ('actions/runners', 'actions/runs', 'actions/jobs', 'pulls') if path.startswith(name)),
            'other',
        )
        if path.startswith('actions/variables') and method in ('PATCH', 'POST'):
            route = 'heartbeat'
        if re.match(r'actions/runs/[^?]+/jobs(?:[?]|$)', path):
            route = 'actions/jobs'
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                journal_response(getattr(r, 'status', 200), r.headers, route, caller=self.caller, now=self.now)
                got, etag = r.read(), r.headers.get('ETag')
        except urllib.error.HTTPError as e:
            if e.code == 304 and stored:
                self.summary_304.record(self.caller, route, e.headers)
                if self.tally:
                    self.tally.free += 1
                self.cache.touch(url)
                return json.loads(stored[1])
            journal_response(e.code, e.headers, route, caller=self.caller, now=self.now)
            if self.tally:
                self.tally.counted += 1
            raise   # a 304 to a request that sent no ETag is no answer: the pass stops, the next one reads in full
        if self.tally:
            self.tally.counted += 1
        if self.cache and method == 'GET':
            self.cache.put(url, etag, got)
        return json.loads(got) if got else {}

    def pages(self, path, key, most=10):
        out = []
        for page in range(1, most + 1):
            got = self.call(f'{path}{"&" if "?" in path else "?"}per_page=100&page={page}')[key]
            out += got
            if len(got) < 100:
                return out
        return out


# A truncated reply is http.client.IncompleteRead (an HTTPException), a garbled one a ValueError.
TROUBLE = (urllib.error.URLError, http.client.HTTPException, OSError, ValueError, KeyError, TypeError)


# ---------------------------------------------------------------- route

def runs(job, gates):
    """Does this job run for this change? gates: the `changes` job's outputs (None when they are missing)."""
    if not job.get('gates') or gates is None:
        return True
    return any(str(gates.get(g)) != 'false' for g in job['gates'])


def beacon_free(cfg, pool, env, now):
    """(free slots its dispatcher last reported, why none are counted) from the pool's heartbeat variable."""
    raw = env.get(pool['beacon']) or ''
    if not raw:
        return 0, f'no heartbeat in {pool["beacon"]} (no dispatcher has run)'
    try:
        got = json.loads(raw)
        at, free = got['at'], got['free']
        if isinstance(at, bool) or not isinstance(at, (int, float)) or isinstance(free, bool) or not isinstance(free, int):
            raise ValueError(raw)
    except (ValueError, TypeError, KeyError):
        return 0, f'its heartbeat {pool["beacon"]} cannot be read'
    age = now - at
    if age > cfg['beacon_fresh_seconds'] or age < -60:
        return 0, f'its dispatcher\'s last heartbeat is {int(age)} s old'
    note = got.get('why')
    if free <= 0 and isinstance(note, str) and note:
        return 0, 'its dispatcher says: ' + re.sub(r'[^\w .,:;()/+=-]', '?', note)[:300]
    return max(free, 0), None


def beacon_kit(pool, env):
    """What the pool's heartbeat says about its kit (the Mac's: why it is not the host's), or ''."""
    try:
        note = json.loads(env.get(pool['beacon']) or '{}').get('kit')
    except (ValueError, AttributeError):
        return ''
    return re.sub(r'[^\w .,:;()/+=-]', '?', note)[:300] if isinstance(note, str) else ''


def mode_in(cfg, value):
    """The setting as route, watch and sweep apply it: with no GitHub-hosted runners ("hosted": false), auto and github
    act as fleet, so a job always has a runner of the fleet's to wait for."""
    mode = mode_of(value)
    if cfg['hosted'] is False and mode != 'fleet':
        if mode == 'github':
            say('::error::fork-fleet: the setting is github, but this repository has no GitHub-hosted runners '
                '("hosted": false in the fleet config): fleet mode instead')
        return 'fleet'
    return mode


def kind_of(env, event):
    """One of KINDS for a run of this repository (`outside` let it through): any event but a pull request is a push."""
    if env.get('GITHUB_EVENT_NAME') not in ('pull_request', 'pull_request_target'):
        return 'push'
    return 'draft' if (event.get('pull_request') or {}).get('draft') is True else 'ready'


def outside(cfg, env, event):
    """Why this run may hold code or a workflow from another repository, or None: a push, a manual or a scheduled run
    of this repository, or a pull request (or pull_request_target) whose head and base are this repository. Wider than
    the trust rule (`refused`): any actor, branch and workflow of this repository passes."""
    repo = cfg['repository']
    if env.get('GITHUB_REPOSITORY') != repo:
        return f'repository {env.get("GITHUB_REPOSITORY")!r}, not {repo}'
    if not isinstance(event, dict):
        return 'no event payload'
    kind = env.get('GITHUB_EVENT_NAME')
    if kind in ('pull_request', 'pull_request_target'):
        pr = event.get('pull_request') or {}
        for side in ('head', 'base'):
            got = ((pr.get(side) or {}).get('repo') or {}).get('full_name')
            if got != repo:
                return f'a pull request whose {side} is {got!r}'
        return None
    if kind not in OWN_EVENTS:
        return f'a {kind!r} event (it may carry code from another repository)'
    got = (event.get('repository') or {}).get('full_name')
    return None if got == repo else f'a {kind} event of repository {got!r}'


def static_refused(cfg, event):
    """Why no static pool may take this run, or None. Their runners are always there and have no job-started hook, so
    a workflow a pull request changed could name their labels: they serve a private repository only. Unknown refuses."""
    if not any(p.get('static') for p in cfg['pools']):
        return None
    got = ((event or {}).get('repository') or {}).get('private') if isinstance(event, dict) else None
    if got is not True:
        return f'the event does not say the repository is private (repository.private: {got!r})'
    return None


def hosted_of(cfg):
    """The hosted label (or False), checked again here: a config route is handed need not have passed `load`."""
    hosted = cfg['hosted']
    if hosted is not False and (not isinstance(hosted, str) or self_hosted(cfg, hosted)):
        raise ValueError(f'hosted is {hosted!r}: not a GitHub-hosted label (a self-hosted, pool or retired one)')
    return hosted


def always_on(cfg, kind, static_why):
    """The static pool that takes `kind` runs (the one that waits first), or None (none, or static pools refused)."""
    if static_why:
        return None
    pools = [p for p in cfg['pools'] if p.get('static') and kind in takes_of(p)]
    return next(iter(sorted(pools, key=lambda p: not p['waits'])), None)


def route(cfg, env, event, mode_value, gates, now=time.time, nonce=None, attempt=None):
    """(mode, {key: runs-on}); route_all without the fallback."""
    return route_all(cfg, env, event, mode_value, gates, now, nonce, attempt)[:2]


def route_all(cfg, env, event, mode_value, gates, now=time.time, nonce=None, attempt=None, rerun=None):
    """(mode, {key: runs-on}, fallback). Raises for a broken setting or CONFIG, and with "hosted": false for a run that
    may hold another repository's code or that no static pool may take (red: nothing can run it). It calls no API (a
    push: one anonymous git ls-remote, made_by_the_sync). With `attempt`, a run label ends with -a<attempt> already.
    Every runs-on is the hosted label, a static pool's runs_on, or a dispatcher pool's label plus this run's own label:
    never a label that nothing serves. `fallback` is the runs-on for a job of another attempt (a re-run of failed jobs
    does not re-run route, and a run label serves one attempt only): the always-on pool for a trusted run, else where
    this run's jobs went; never a dispatcher pool's label. A dict passed as `rerun` gets the `rerun` output
    (rerun_labels): where a trusted person's re-run may go instead."""
    mode = mode_in(cfg, mode_value)
    hosted = hosted_of(cfg)
    keys = [key for key, _ in job_keys(cfg)]
    foreign = outside(cfg, env, event)
    if foreign:
        if hosted is False:
            raise ValueError(f'this run may hold code from another repository ({foreign}): it may never use a '
                             'self-hosted runner, and the config has no GitHub-hosted one ("hosted": false), so no job '
                             'of it can run')
        say(f'::notice::fork-fleet: GitHub-hosted for every job: {foreign} (only trusted runs may use the fleet; '
            f'never a self-hosted runner for a run that may hold another repository\'s code, in any mode: {hosted})')
        return mode, {key: hosted for key in keys}, hosted
    kind = kind_of(env, event)
    static_why = static_refused(cfg, event)
    if static_why:
        say(f'::error::fork-fleet: no static pool is used: {static_why} (static pools serve private repositories only)')
    home = always_on(cfg, kind, static_why)
    spare = hosted or (list(home['runs_on']) if home else None)
    if spare is None:
        raise ValueError(f'no runner may take this {kind} run: the config has no GitHub-hosted one ("hosted": false), '
                         f'and {static_why or "no static pool takes it"}')
    there = 'GitHub-hosted' if hosted else f'pool {home["name"]} (always there)'
    out = {key: spare for key in keys}
    if mode == 'github':
        say('GitHub-hosted for every job: the setting is github')
        return mode, out, spare
    why = refused(cfg, env, event)
    if why:
        say(f'::notice::fork-fleet: {there} for every job: {command_text(why)} (only trusted runs may use the fleet; '
            + (f'never a self-hosted runner for them, in any mode: {hosted})' if hosted else
               'a run of this repository, and the config has no GitHub-hosted runner)'))
        return mode, out, spare
    fallback = list(home['runs_on']) if home else spare
    wanted = [key for key, job in job_keys(cfg) if runs(job, gates)]
    if not wanted:
        say(f'{there} for every job: no routed job runs for this change')
        return mode, out, fallback
    nonce = nonce or secrets.token_hex(8)   # this run's own label: no runner exists for it until the dispatcher makes one

    def labels(pool, key):
        if pool.get('static'):
            return list(pool['runs_on'])
        return [pool['label'], f'{pool["label"]}-{key}-{nonce}' + (f'-a{int(attempt)}' if attempt else '')]
    todo, t, entry = list(wanted), now(), dict(job_keys(cfg))
    if rerun is not None:
        rerun.update(rerun_labels(cfg, env, kind, wanted, nonce, t))
    for pool in cfg['pools']:
        if kind not in takes_of(pool):
            say(f'pool {pool["name"]}: does not take {kind} runs')
            continue
        if pool.get('static') and static_why:
            continue
        free, why = (pool['slots'], None) if pool.get('static') else beacon_free(cfg, pool, env, t)
        if why:
            # A pool its dispatcher closed (a new actions/runner release, until refresh renews the template) or reports
            # down: a notice. A heartbeat gone stale or garbled (the dispatcher is down, its token expired or was
            # revoked): an error on the run page, or the jobs would go elsewhere unseen for days. A pool with no
            # heartbeat at all was never set up: a log line.
            seen = ('' if not env.get(pool['beacon']) else '::notice::fork-fleet: '
                    if why.startswith('its dispatcher says') else '::error::fork-fleet: ')
            say(f'{seen}pool {pool["name"]}: no free slot counted: {why}'
                + (' (is its dispatcher running, with a valid token? .github/fork-fleet.md)' if 'error' in seen else ''))
        kept = [key for key in todo if avoids(entry[key], pool, kind)]
        if kept and free:
            say(f'pool {pool["name"]}: not for {", ".join(kept)} in {kind} runs (the job\'s avoid)')
        big = [key for key in todo if key not in kept and not holds(pool, entry[key])]
        if big and free:
            say(f'pool {pool["name"]}: not for {", ".join(big)}: {too_big(pool, entry, big)}')
        kept += big
        for _ in range(min(free, pool.get('per_run', free))):
            key = next((k for k in todo if k not in kept), None)
            if key is None:
                break
            todo.remove(key)
            out[key] = labels(pool, key)
            say(f'{key}: pool {pool["name"]} ' + ('(always there)' if pool.get('static') else
                                                  '(its dispatcher reports a free slot)'))
    waiting = next(p for p in cfg['pools'] if p['waits'] and kind in takes_of(p))
    if mode == 'fleet' and todo and not (waiting.get('static') and static_why):
        big = [key for key in todo if not holds(waiting, entry[key])]
        for key in todo:
            if key in big:
                continue
            out[key] = labels(waiting, key)
            say(f'{key}: queues on pool {waiting["name"]} (fleet mode waits for a fleet runner)')
        if big:
            say(f'{there}, the pool fleet mode waits on does not hold it: {", ".join(big)} ('
                f'{too_big(waiting, entry, big)}, on pool {waiting["name"]})')
    elif todo:
        say(f'{there}, no free fleet slot left: {", ".join(todo)}')
    return mode, out, fallback


def too_big(pool, entry, keys):
    """Why `holds` refused these jobs on this pool, for the log."""
    need = ', '.join(f'{k} {entry[k].get("memory_mb")!r}' for k in keys)
    return f'memory_mb ({need}) above its job_memory_mb {pool.get("job_memory_mb")!r} MB, or unknown'


def rerun_labels(cfg, env, kind, keys, nonce, t):
    """The `rerun` output, {"actors": [...], "pool": <label>, "labels": {key: <run label without -a<attempt>>}}, or {}.
    A re-run of failed jobs does not re-run route, so its jobs take `fallback` (never a dispatcher pool). With the
    config's `reruns` pool, a job that pool takes (its `takes`, the job's `avoid`, `holds`) may instead ask for the
    pool's label and its run label plus -a<the re-run's attempt> (the job's runs-on adds it), when a trusted actor
    started the re-run: the dispatcher makes a runner only for a trusted attempt, and the gate checks the attempt. A
    re-run that fleet-watch started is the bot's: `fallback`. Only when the pool's heartbeat was fresh now: a full pool
    is waited for (the sweep bounds the wait), a dispatcher that is down, closed or never ran is not."""
    pool = next((p for p in dispatched(cfg) if p['name'] == cfg.get('reruns')), None)
    if pool is None or kind not in takes_of(pool):
        return {}
    _, why = beacon_free(cfg, pool, env, t)
    if why:
        say(f're-runs of failed jobs take the fallback, not pool {pool["name"]}: {why}')
        return {}
    entry = dict(job_keys(cfg))
    labels = {key: f'{pool["label"]}-{key}-{nonce}' for key in keys
              if not avoids(entry[key], pool, kind) and holds(pool, entry[key])}
    return {'actors': list(cfg['trusted']['actors']), 'pool': pool['label'], 'labels': labels} if labels else {}


def with_vars(cfg, env):
    """env, with the setting and each dispatcher pool's heartbeat also read from $FLEET_VARS, the repository variables
    as one JSON object (the fleet-route action's `vars` input, toJSON(vars)). A variable set in env itself wins."""
    raw = env.get('FLEET_VARS')
    if not raw:
        return env
    try:
        got = json.loads(raw)
        if not isinstance(got, dict):
            raise ValueError(raw)
    except ValueError:
        say('::error::fork-fleet: the vars input is not a JSON object of repository variables: no heartbeat and no '
            'setting are read from it')
        return env
    env = dict(env)
    names = [p['beacon'] for p in dispatched(cfg)] + ([cfg['variable']] if cfg.get('variable') else [])
    for name in names:
        if not env.get(name) and isinstance(got.get(name), str):
            env[name] = got[name]
    if not env.get('FLEET_MODE') and cfg.get('variable'):
        env['FLEET_MODE'] = env.get(cfg['variable']) or ''
    return env


def cmd_route(cfg, env, with_attempt=False):
    env = with_vars(cfg, env)
    event, _ = read_event(env)
    gates = None
    try:
        gates = json.loads(env.get('GATES') or 'null')
    except ValueError:
        say('::warning::fork-fleet: the changes outputs cannot be read: every routed job counts as running')
    attempt = env.get('GITHUB_RUN_ATTEMPT') or '1'
    rerun = {}
    mode, out, fallback = route_all(cfg, env, event, env.get('FLEET_MODE'), gates,
                                    attempt=with_attempt and int(attempt), rerun=rerun)
    fleet = sum(1 for v in out.values() if not isinstance(v, str))
    lines = [f'runners={json.dumps(out, separators=(",", ":"))}', f'mode={mode}', f'attempt={attempt}',
             f'watch={"true" if fleet else "false"}', f'fallback={json.dumps(fallback, separators=(",", ":"))}',
             f'rerun={json.dumps(rerun, separators=(",", ":"))}']
    with open(env['GITHUB_OUTPUT'], 'a', encoding='utf-8') as f:
        f.write(''.join(f'{line}\n' for line in lines))
    where = {}
    for key, labels in out.items():
        if isinstance(labels, str):
            shown = labels
        elif len(labels) == 2 and labels[1].startswith(labels[0] + '-'):
            shown = f'pool label {labels[0]}'
        else:
            shown = ', '.join(labels)
        where.setdefault(shown, []).append(key)
    summary(env, [f'### Runners ({mode}, attempt {attempt})', '', '| Runs on | Jobs |', '| --- | --- |']
            + [f'| `{w}` | {", ".join(keys)} |' for w, keys in where.items()])
    return 0


RELEASE_MODES = ('auto', 'github')


def beacon_lands(pool, env):
    """Does the pool's dispatcher say it knows the landing rule? An older one would leave the job to the watch."""
    try:
        return json.loads(env.get(pool['beacon']) or '{}').get('landing') == 1
    except (ValueError, AttributeError):
        return False


def release_mode(value):
    """The release's setting (CONFIG["release"]["variable"]): auto (also unset) or github. Anything else is github,
    with an error: a release never fails, nor waits, over its runner setting."""
    got = (value or '').strip().lower() or 'auto'
    if got not in RELEASE_MODES:
        say(f'::error::fork-fleet: the release setting is {value!r}, not auto or github: GitHub-hosted')
        return 'github'
    return got


def vars_read_at(env, now):
    """When the run read its `vars` (the heartbeat route judges): FLEET_VARS_AT, preflight's start in this attempt,
    else now. GitHub reads them when the run starts, and route runs minutes later, after preflight: measured from now,
    a heartbeat written a minute before the run looked stale (run 51406532688: 193 s)."""
    raw = env.get('FLEET_VARS_AT') or ''
    return int(raw) if raw.isdigit() and 0 < int(raw) <= now else now


def beacon_at(raw):
    """The time a heartbeat was written, or None when it cannot be read."""
    try:
        at = json.loads(raw or '')['at']
    except (ValueError, TypeError, KeyError):
        return None
    return at if isinstance(at, (int, float)) and not isinstance(at, bool) else None


def live_beacon(cfg, gh, now=time.time, sleep=time.sleep, nonce=None):
    """The release pool's heartbeat as it is now, or None when GitHub did not answer. GitHub fixes a run's vars when it
    creates the run, for a called workflow too, and no permission of a job's token reads a variable. So this starts a
    run of release.report_workflow, whose run-name (REPORT_TITLE) holds the variable as it is then; all its jobs are
    skipped, and only its title is read."""
    path = cfg['release'].get('report_workflow')
    if not path:
        return None
    workflow, nonce = os.path.basename(path), nonce or secrets.token_hex(8)
    title, start = f'{REPORT_TITLE}{nonce}:', now()
    try:
        gh.call(f'actions/workflows/{workflow}/dispatches', method='POST',
                data={'ref': cfg['trusted']['push_branches'][0], 'inputs': {'report_for': nonce}})
        while now() - start < REPORT_WAIT:
            sleep(3)
            got = gh.call(f'actions/workflows/{workflow}/runs?event=workflow_dispatch&per_page=30')['workflow_runs']
            for run in got:
                if (run.get('display_title') or '').startswith(title):
                    return run['display_title'][len(title):].strip()
        why = f'no run {title!r} within {REPORT_WAIT} s'
    except TROUBLE as e:
        why = f'{e.__class__.__name__}: {e}'
    say(f'::warning::fork-fleet: the Mac\'s report could not be read fresh ({command_text(first_line(why))})')
    return None


def heartbeat_unknown(cfg, pool, env, now):
    """Why the pool's heartbeat tells nothing about the Mac now, or None: it reads fine but is older than
    beacon_fresh_seconds when route runs. GitHub fixes a run's vars when it creates the run, and a push run may wait
    in its concurrency group long after that (run 51468811544: a 1039 s old heartbeat said no slot while the Mac had
    one). Missing or unreadable is not unknown: no dispatcher has reported (beacon_free)."""
    at = beacon_at(env.get(pool['beacon']))
    if at is None:
        return None
    read_at = vars_read_at(env, now)
    if read_at - at <= cfg['beacon_fresh_seconds']:
        return None
    raw = env.get('FLEET_RUN_CREATED') or ''
    created = int(raw) if raw.isdigit() and int(raw) <= now else None
    if created is None:
        return f'its heartbeat is {int(read_at - at)} s old'
    return (f'its heartbeat was {int(created - at)} s old when GitHub created this run and fixed its vars, and the run '
            f'started {max(int(read_at - created), 0)} s later: {int(read_at - at)} s old')


def route_release(cfg, env, event, now=time.time, nonce=None, release_check=release_commit_refused, live=None):
    """{release job: runs-on labels} for the jobs that go to the release pool, {} for all GitHub-hosted, None to leave
    macOS to a follow-up run (a release run that cannot judge the Mac: heartbeat_unknown). Only for a
    trusted run (`refused`: a manual run of the release workflow on a trusted branch by a trusted actor, or a push to
    one, or the upstream sync's landing of an approved series) in auto, and only when the pool's dispatcher reported a free slot within beacon_fresh_seconds: the owner's Mac
    is awake, on power, with its lid open and memory free (its launcher's `fits`). That holds for a push run's first
    attempt too (Mac first, owner decision 2026-12-23): no release waits ~15 minutes for GitHub to give up on a hosted
    macOS runner. Each label ends with -a<this attempt>, so a re-run of failed jobs (which does not re-run route, as
    the rescue's way back from a Mac that slept, stalled or failed) never asks for it: its jobs take the hosted runner
    instead. `live` reads the heartbeat as it is now (live_beacon), asked only when the run's own copy is too old. A
    landing never defers: with no report to trust, its macOS jobs are GitHub-hosted, as before 2026-12-26."""
    rel = cfg.get('release')
    if not rel:
        return {}
    if release_mode(env.get('FLEET_MODE')) == 'github':
        say('GitHub-hosted: the release setting is github')
        return {}
    landing = is_landing(cfg, env)
    why = outside(cfg, env, event) or refused(cfg, env, event, landing=True)
    if why:
        say(f'::notice::fork-fleet: GitHub-hosted: {command_text(why)} (only a trusted manual or push release, or an '
            'approved landing, uses the release pool)')
        return {}
    attempt = int(env.get('GITHUB_RUN_ATTEMPT') or 1)
    pool = rel['pool']
    t = now()
    at = beacon_at(env.get(pool['beacon']))
    fresh = live() if live and at is not None and t - at > cfg['beacon_fresh_seconds'] else None
    if fresh is not None:
        t = now()
        env = {**env, pool['beacon']: fresh, 'FLEET_VARS_AT': ''}   # read just now: its age counts from now
        say(f'pool {pool["name"]}: the run\'s own copy of the heartbeat was {int(t - at)} s old; read fresh: {fresh}')
    free, why = beacon_free(cfg, pool, env, t if landing else vars_read_at(env, t))
    kit = beacon_kit(pool, env)
    if kit:
        say(f'::warning::fork-fleet: pool {pool["name"]}: {kit}')
    if landing and not why and free > 0 and (kit or not beacon_lands(pool, env)):
        why = 'its dispatcher or the Mac\'s kit is older than the landing rule (install main\'s kit on the host)'
    if why or free < 1:
        unknown = heartbeat_unknown(cfg, pool, env, t) if fresh is None and not landing else None
        if unknown and not env.get('FLEET_MACOS_FOR'):
            say(f'::notice::fork-fleet: macOS left to a follow-up run: pool {pool["name"]}: {unknown}, so nothing tells '
                'whether the Mac is there now; the server, Linux and Windows are published without waiting (#2699)')
            return None
        say(f'GitHub-hosted: pool {pool["name"]}: ' + (why or 'no free slot'))
        return {}
    why = None if landing else release_check(cfg, env.get('RELEASE_SHA'))   # a landing's commit: landing_refused
    if why:
        say(f'::notice::fork-fleet: GitHub-hosted: {command_text(why)}')
        return {}
    nonce = nonce or secrets.token_hex(8)
    out = {j['job']: [pool['label'], f'{pool["label"]}-{j["job"]}-{nonce}-a{attempt}'] for j in rel['jobs']}
    say(f'{", ".join(out)}: pool {pool["name"]} (its dispatcher reports a free slot); GitHub-hosted if no runner '
        f'takes a job within {rel["stuck_seconds"]} s')
    return out


def cmd_route_release(cfg, env, release_check=release_commit_refused):
    """route-release: writes attempt, watch, want and one output per release job (its runs-on as JSON, or empty for
    GitHub-hosted) to $GITHUB_OUTPUT."""
    rel = cfg.get('release') or {}
    event, _ = read_event(env)
    gh = GitHub(env.get('GITHUB_TOKEN'), cfg['repository'])
    out = route_release(cfg, env, event, release_check=release_check, live=lambda: live_beacon(cfg, gh))
    defer = out is None
    out = out or {}
    lines = [f'attempt={env.get("GITHUB_RUN_ATTEMPT") or "1"}', f'watch={"true" if out else "false"}',
             f'want={len(out)}', f'defer={"true" if defer else "false"}']
    lines += [f'{j["job"]}={json.dumps(out[j["job"]], separators=(",", ":")) if j["job"] in out else ""}'
              for j in rel.get('jobs', [])]
    with open(env['GITHUB_OUTPUT'], 'a', encoding='utf-8') as f:
        f.write(''.join(f'{line}\n' for line in lines))
    where = 'a follow-up run' if defer else f'pool {rel["pool"]["name"]}' if out else 'GitHub-hosted'
    summary(env, [f'### Release runners: {where}', ''] + [f'- `{k}`' for k in out])
    return 0


def summary(env, lines):
    path = env.get('GITHUB_STEP_SUMMARY')
    if path and lines:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(''.join(f'{line}\n' for line in lines))


# ---------------------------------------------------------------- watch

def watch(cfg, env, gh, now=time.time, sleep=time.sleep, release=False):
    """Bounds this run's wait for fleet runners: a fleet job queued stuck_seconds (fleet mode: fleet_stuck_seconds)
    cancels the run with an error; in auto the sweep then re-runs it GitHub-hosted. `release` (watch --release, the
    release's own watch): CONFIG["release"]'s stuck_seconds, $FLEET_WANT jobs, and a job that is listed only after the
    one before it ends (verify after build) is waited for up to show_up_seconds; a fleet job that ended other than
    success ends the watch (the jobs after it never come). The rescue (fork-fleet.yml) re-runs the failed jobs."""
    if release:
        mode, bound, show_up = 'auto', cfg['release']['stuck_seconds'], cfg['release']['show_up_seconds']
        try:
            want = int(env.get('FLEET_WANT') or 0)
        except ValueError:
            want = 0
    else:
        mode = mode_in(cfg, env.get('FLEET_MODE'))
        bound, show_up = (cfg['fleet_stuck_seconds'] if mode == 'fleet' else cfg['stuck_seconds']), SHOW_UP
        try:
            want = sum(1 for v in json.loads(env.get('FLEET_RUNNERS') or '{}').values() if not isinstance(v, str))
        except (ValueError, AttributeError):
            want = 0
    rid, attempt = int(env['GITHUB_RUN_ID']), int(env.get('GITHUB_RUN_ATTEMPT') or 1)
    start, seen = now(), set()
    while True:
        try:
            jobs = [j for j in gh.pages(f'actions/runs/{rid}/attempts/{attempt}/jobs', 'jobs') if is_fleet(cfg, j)]
            seen |= {j['id'] for j in jobs}
            waiting = [j for j in jobs if j.get('status') == 'queued' and not j.get('runner_name')]
            late = [j for j in waiting if now() - (stamp(j.get('created_at')) or now()) >= bound]
            if late:
                j = late[0]
                waited = int((now() - stamp(j['created_at'])) // 60)
                say(f'::error::fork-fleet: {j["name"]} waited {waited} min for a fleet runner (labels '
                    f'{", ".join(j.get("labels") or [])}): cancelling this run. '
                    + ('The rescue (fork-fleet.yml) re-runs what is left GitHub-hosted when it has ended.'
                       if release else 'The sweep re-runs it GitHub-hosted within 10 minutes.' if mode != 'fleet' else
                       'Fleet mode: check the pool\'s dispatcher (.github/fork-fleet.md).'))
                gh.call(f'actions/runs/{rid}/cancel', method='POST')
                return 1
            ended = [j for j in jobs if j.get('status') == 'completed' and j.get('conclusion') != 'success']
            if release and ended:
                say(f'{ended[0]["name"]} ended {ended[0].get("conclusion")}: stopped watching (the rescue re-runs '
                    'the failed jobs GitHub-hosted when the run has ended)')
                return 0
            if not waiting and (len(seen) >= want or now() - start >= show_up):
                say(f'every fleet job of this run has a runner ({len(seen)} of {want})')
                return 0
        except TROUBLE as e:
            say(f'::warning::fork-fleet: the job list cannot be read ({e.__class__.__name__}: {e}); trying again')
        if now() - start >= bound + show_up:
            say('::warning::fork-fleet: stopped watching: GitHub did not answer; in auto the '
                + ('rescue' if release else 'sweep') + ' is the fallback')
            return 0
        sleep(30)


# ---------------------------------------------------------------- sweep

def rescue_reason(cfg, run, jobs):
    """Why a completed run gets one re-run, or None. jobs: its fleet jobs (latest attempt)."""
    for j in jobs:
        if not j.get('runner_name'):
            created, done = stamp(j.get('created_at')), stamp(j.get('completed_at'))
            if created and done and done - created >= cfg['stuck_seconds']:
                return f'{j["name"]} waited {int((done - created) // 60)} min for a fleet runner and never started'
    if run.get('conclusion') == 'cancelled':
        return None   # cancelled by a person (or a newer push) while a fleet runner had it: that stands
    for j in jobs:
        if not j.get('runner_name') or j.get('conclusion') not in FAILED:
            continue
        if not [s for s in j.get('steps') or [] if s.get('conclusion') == 'failure']:
            return f'{j["name"]} ended {j["conclusion"]} on {j["runner_name"]} with no failed step of its own'
    return None


def current(gh, run):
    """Is the run's commit still the head of its branch? A newer push makes an old run moot."""
    try:
        branch = gh.call(f'branches/{urllib.parse.quote(run.get("head_branch") or "", safe="")}')
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False   # the branch is gone (merged and deleted)
        raise
    return (branch.get('commit') or {}).get('sha') == run.get('head_sha')


def fleet_jobs_of(cfg, gh, run_id):
    return [j for j in gh.pages(f'actions/runs/{run_id}/jobs?filter=latest', 'jobs') if is_fleet(cfg, j)]


def sweep(cfg, env, gh, now=time.time, sleep=time.sleep):
    # Fleet mode re-runs nothing; it only cancels, with an error, a run whose fleet job waited past
    # fleet_stuck_seconds (the run's own watch does that too, but a re-run of failed jobs has no watch).
    fleet = mode_in(cfg, env.get('FLEET_MODE')) == 'fleet'
    bound = cfg['fleet_stuck_seconds'] if fleet else cfg['stuck_seconds']
    workflow = os.path.basename(cfg['trusted']['workflows'][0])
    since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now() - WINDOW))
    notes, trouble = [], 0
    for run in gh.pages(f'actions/workflows/{workflow}/runs?created=%3E%3D{since}', 'workflow_runs', most=3):
        try:
            jobs = fleet_jobs_of(cfg, gh, run['id'])
            if not jobs:
                continue
            # The sweep's own re-run is triggered by github-actions: untrusted, so each run is re-run once at most.
            why = run_refused(cfg, gh, run)
            if why:
                say(f'run {run["id"]}: left alone, not a trusted run: {why}')
                continue
            if run.get('status') != 'completed':
                stuck = [j for j in jobs if j.get('status') == 'queued' and not j.get('runner_name')
                         and now() - stamp(j['created_at']) >= bound]
                if not stuck:
                    continue
                waited = f'{stuck[0]["name"]} has waited {int((now() - stamp(stuck[0]["created_at"])) // 60)} min'
                if fleet:
                    say(f'::error::fork-fleet: run {run["id"]}: {waited} for a fleet runner: cancelling the run '
                        f'(fleet mode: not re-run; is the fleet\'s dispatcher up? .github/fork-fleet.md)')
                    gh.call(f'actions/runs/{run["id"]}/cancel', method='POST')
                    notes.append(f'run {run["id"]} cancelled: {waited} for a fleet runner (fleet mode)')
                    continue
                say(f'run {run["id"]}: {waited} for a fleet runner: cancelling the run, to re-run it GitHub-hosted')
                gh.call(f'actions/runs/{run["id"]}/cancel', method='POST')
                notes.append(f'run {run["id"]} cancelled: {stuck[0]["name"]} waited for a fleet runner')
                end = now() + CANCEL_WAIT
                while now() < end:
                    sleep(10)
                    run = gh.call(f'actions/runs/{run["id"]}')
                    if run.get('status') == 'completed':
                        break
                else:
                    say(f'run {run["id"]}: not finished cancelling yet; the next sweep re-runs it')
                    continue
                jobs = fleet_jobs_of(cfg, gh, run['id'])
            why = None if fleet else rescue_reason(cfg, run, jobs)
            if not why:
                continue
            if not current(gh, run):
                say(f'run {run["id"]}: {why}, but {run.get("head_branch")!r} has moved on: not re-run')
                continue
            gh.call(f'actions/runs/{run["id"]}/rerun', method='POST')
            say(f'run {run["id"]} re-run (GitHub-hosted: the sweep\'s re-run is not a trusted one): {why}')
            notes.append(f'run {run["id"]} re-run: {why}')
        except TROUBLE as e:
            trouble += 1
            say(f'::warning::fork-fleet: run {run.get("id")}: {e.__class__.__name__}: {e}; the next sweep tries again')
    summary(env, notes)
    return 1 if trouble else 0


def release_rescue_reason(cfg, run, jobs):
    """Why a completed release run gets its failed jobs re-run once, GitHub-hosted, or None. jobs: its fleet jobs
    (latest attempt). A job that waited stuck_seconds with no runner (the release watch cancelled the run): always.
    A job that ran on the release pool and did not succeed: unless a person cancelled the run. Unlike the sweep, a
    failed step of the job's own counts too: the Mac is not a clean machine, and a release never waits on it."""
    bound = cfg['release']['stuck_seconds']
    for j in jobs:
        if not j.get('runner_name'):
            created, done = stamp(j.get('created_at')), stamp(j.get('completed_at'))
            if created and done and done - created >= bound:
                return f'{j["name"]} waited {int(done - created)} s for a runner of the release pool'
    if run.get('conclusion') == 'cancelled':
        return None
    for j in jobs:
        if j.get('runner_name') and j.get('conclusion') in FAILED + ('cancelled',):
            return f'{j["name"]} ended {j["conclusion"]} on {j["runner_name"]}'
    return None


# GitHub's own annotation on a hosted job it ended because no runner ever took it (run 51011622960, #2573).
NOT_ACQUIRED = 'not acquired by Runner'


def unacquired(cfg, gh, every):
    """The jobs of a completed run that GitHub ended because none of its hosted runners took them: a GitHub-hosted
    job (no fleet label) that did not succeed, with no runner name, no step that ran, and GitHub's failure
    annotation "The job was not acquired by Runner of type hosted ...". None of our code ran in such a job."""
    out = []
    for j in every:
        if (is_fleet(cfg, j) or j.get('runner_name') or j.get('steps')
                or j.get('conclusion') in ('success', 'skipped', 'neutral', None)):
            continue
        notes = gh.call(f'check-runs/{int(j["id"])}/annotations')
        if any(a.get('annotation_level') == 'failure' and NOT_ACQUIRED in (a.get('message') or '') for a in notes):
            out.append(j)
    return out


def hosted_refused(cfg, run):
    """Why a release run that lost a hosted job to GitHub gets no re-run, or None. Only the first attempt of a run
    of this repository's release workflow, started by a trusted actor: a push to a trusted branch or a manual run.
    The rescue's own re-run is triggered by github-actions and is attempt 2: one rescue per run."""
    trusted = cfg['trusted']
    if (run.get('repository') or {}).get('full_name') != cfg['repository']:
        return 'a run of another repository'
    for who in ('actor', 'triggering_actor'):
        login = (run.get(who) or {}).get('login')
        if login not in trusted['actors']:
            return f'its {who} is {login!r}, not a trusted actor'
    if run.get('run_attempt') != 1:
        return f'it is attempt {run.get("run_attempt")}: a run is re-run once at most'
    if run.get('event') not in ('push', 'workflow_dispatch'):
        return f'a {run.get("event")!r} run'
    if run.get('head_branch') not in trusted['push_branches']:
        return f'a run of {run.get("head_branch")!r}, not of a trusted branch'
    return None


def newer_push_run(cfg, gh, run):
    """A push run of the release workflow newer than this push run, or None. It carries this run's commits: the
    newest push run is the one to release, and an old run re-run behind it would only hold the next one up."""
    if run.get('event') != 'push':
        return None
    workflow = os.path.basename(cfg['release']['workflow'])
    branch = urllib.parse.quote(run.get('head_branch') or '', safe='')
    got = gh.call(f'actions/workflows/{workflow}/runs?event=push&branch={branch}&per_page=1')
    newest = (got.get('workflow_runs') or [None])[0]
    return newest if newest and int(newest['id']) > int(run['id']) else None


def pool_rerun(cfg, env, run, every, lost, now):
    """(the run's route job, None) when a release run that GitHub lost for want of a hosted runner should be re-run
    from its route, so that route may give its macOS jobs the release pool (the owner's Mac, #2573 option 2); else
    (None, why it is re-run GitHub-hosted). Only a push run, whose first route found the Mac busy or away (a manual
    run's re-run by github-actions is never trusted), only when every lost job is a hosted macOS job and no macOS job of
    the run succeeded (re-running route re-runs every job after it: the build, then its check), only in auto, and only
    when the pool's dispatcher reports a free slot now. route itself decides again at attempt 2 (trust, heartbeat,
    the commit), so a Mac that went away since gives GitHub-hosted, as before."""
    rel = cfg['release']
    if run.get('event') != 'push':
        return None, 'a manual run asked for the release pool in its own route'
    if release_mode(env.get('FLEET_MODE')) == 'github':
        return None, 'the release setting is github'

    def mac(j):
        names = [x.lower() for x in j.get('labels') or ()]
        return bool(names) and all(x.startswith('macos') for x in names)
    if not all(mac(j) for j in lost):
        return None, 'a job that is not macOS was lost too'
    if any(mac(j) and j.get('conclusion') == 'success' for j in every):
        return None, 'a macOS job of the run succeeded'
    route = [j for j in every if j.get('name') == ROUTE_JOB and j.get('conclusion') == 'success']
    if len(route) != 1:
        return None, f'no one successful {ROUTE_JOB!r} job'
    free, why = beacon_free(cfg, rel['pool'], env, now())
    if why or free < 1:
        return None, f'pool {rel["pool"]["name"]}: ' + (why or 'no free slot')
    return route[0], None


def rescue_hosted(cfg, env, gh, run, every, lost, now=time.time):
    """A release run that GitHub ended because no hosted runner took a job (#2573): its failed jobs are re-run once,
    unless it is not the first trusted attempt, another job failed on its own (our code ran there: never re-run past
    a red), or a newer push run carries its commits. A push run whose lost jobs are macOS jobs is re-run from its
    route instead when the release pool has a free slot (pool_rerun): its first attempt went GitHub-hosted because the
    Mac was busy or away, and GitHub then had no runner either. Whatever is decided, the log says GitHub had no runner."""
    names = ', '.join(str(j.get('name')) for j in lost)
    head = f'run {run["id"]}: GitHub had no hosted runner for {names} (it ended the job, no step ran)'
    why = hosted_refused(cfg, run)
    if why:
        say(f'::error::fork-fleet: {head}; not re-run: {why}. This release is lost; the next push to '
            f'{run.get("head_branch")} releases its commits, or a person re-runs it (#2573)')
        summary(env, [f'{head}; not re-run: {why}'])
        return 0
    ids = {j['id'] for j in lost}
    reds = [j for j in every if j['id'] not in ids and j.get('conclusion') in FAILED + ('cancelled',)]
    if reds:
        left = ', '.join(sorted(str(j.get('name')) for j in reds))
        say(f'::error::fork-fleet: {head}; not re-run: {left} also failed on its own and is left to a person')
        summary(env, [f'{head}; not re-run: {left} failed on its own'])
        return 0
    newer = newer_push_run(cfg, gh, run)
    if newer:
        say(f'::notice::fork-fleet: {head}; not re-run: the newer push run {newer["id"]} '
            f'({newer.get("status")}) carries its commits')
        summary(env, [f'{head}; not re-run: newer push run {newer["id"]} carries its commits'])
        return 0
    route, hosted = pool_rerun(cfg, env, run, every, lost, now)
    if route:
        gh.call(f'actions/jobs/{int(route["id"])}/rerun', method='POST')
        pool = cfg['release']['pool']['name']
        say(f'::notice::fork-fleet: {head}: re-run once from {ROUTE_JOB} (attempt 2): pool {pool} reports a free '
            'slot, so route may send the macOS jobs there; GitHub-hosted if it is gone by then')
        summary(env, [f'{head}: re-run once from {ROUTE_JOB}, for pool {pool}'])
        return 0
    gh.call(f'actions/runs/{run["id"]}/rerun-failed-jobs', method='POST')
    say(f'::notice::fork-fleet: {head}: its failed jobs re-run once, GitHub-hosted ({hosted})')
    summary(env, [f'{head}: failed jobs re-run once, GitHub-hosted ({hosted})'])
    return 0


def rescue_landing(cfg, env, gh, run, every, jobs):
    """A landing of the upstream sync that ended without its release because the Mac did not finish a macOS job (it
    slept, went away, failed): the whole run is re-run once. Not its failed jobs only: the sync moves main only when its
    guard passed in the same attempt. The re-run is triggered by github-actions, no trusted actor, so route sends it
    GitHub-hosted and it is never rescued again. The plan runs again too: it checks the approval and main's head anew.
    Left to a person: a landing the Mac had no part in (as before), one the owner cancelled, one whose approval no
    longer holds, and one where another job of the release failed on its own."""
    why = release_rescue_reason(cfg, run, jobs) if jobs else None
    refusal = run_refused(cfg, gh, run, landing=True) if why else None
    if not why or refusal:
        say(f'run {run["id"]}: a landing, left alone: ' + (refusal or 'no job of the release pool to rescue'))
        return 0
    reds = [j['name'] for j in every if not is_fleet(cfg, j) and j.get('conclusion') in FAILED
            and ' / ' in j['name'] and j['name'].split(' / ')[-1] not in AFTER_MAC_JOBS]
    if reds:
        say(f'::warning::fork-fleet: run {run["id"]}: {why}, but {", ".join(sorted(reds))} failed on its own: the '
            'landing is left to a person')
        return 0
    gh.call(f'actions/runs/{run["id"]}/rerun', method='POST')
    say(f'::notice::fork-fleet: run {run["id"]}: {why}: the landing is re-run GitHub-hosted')
    summary(env, [f'run {run["id"]}: the landing re-run GitHub-hosted: {why}'])
    return 0


def rescue_release(cfg, env, gh, now=time.time):
    """fork-fleet.yml's rescue job, on each completed release run (workflow_run): a trusted run whose jobs on the
    release pool did not finish has them re-run, GitHub-hosted: the re-run does not re-run route, so its jobs' runs-on
    take the hosted runner (the attempt output is not theirs). The re-run is triggered by github-actions, not a
    trusted actor, so its own end is left alone: one rescue per run at most. The one exception is a push run's
    attempt 2, the rescue's re-run from route for the pool (rescue_hosted): `refused` trusts github-actions there, so
    a Mac that did not finish it is rescued once more, GitHub-hosted (attempt 3, which nothing trusts again).

    What is re-run: when every other job that failed was only cancelled (the watch's cancel stops the whole run), the
    run's failed jobs, so the release can finish. When another job failed or timed out on its own (a Tests shard went
    red), only the release pool's first unfinished job and the jobs after it (POST actions/jobs/<id>/rerun takes its
    dependents; the pool's jobs are a chain, the check needs the build): a red of the release's own is left to a
    person, never retried here only because the Mac's job also failed.

    A run with nothing of the pool to rescue (route sent it GitHub-hosted) whose GitHub-hosted job no runner took
    goes to rescue_hosted (#2573); a push run's re-run from there may use the pool (pool_rerun)."""
    rel = cfg.get('release')
    if not rel:
        say('no release pool in the config: nothing to rescue')
        return 0
    run = gh.call(f'actions/runs/{int(env["RELEASE_RUN_ID"])}')
    path = (run.get('path') or '').split('@')[0]
    landing = path == landing_workflow(cfg)
    if not (landing or path == rel['workflow']) or run.get('status') != 'completed' or run.get('conclusion') == 'success':
        say(f'run {run.get("id")}: {path} {run.get("status")} {run.get("conclusion")}: nothing to rescue')
        return 0
    if (run.get('display_title') or '').startswith(FOLLOW_TITLE):
        say(f'run {run["id"]}: a macOS follow-up: macos-follow re-runs it GitHub-hosted or starts the next one')
        return 0
    every = gh.pages(f'actions/runs/{run["id"]}/jobs?filter=latest', 'jobs')
    if any((j.get('name') or '').split(' / ')[-1] == PUBLISH_JOB and j.get('conclusion') == 'success' for j in every):
        say(f'run {run["id"]}: published (without its macOS, which GitHub or the Mac did not build): macos-follow adds it')
        return 0
    jobs = [j for j in every if is_fleet(cfg, j)]
    if landing:
        return rescue_landing(cfg, env, gh, run, every, jobs)
    refusal = run_refused(cfg, gh, run)
    why = None if refusal else release_rescue_reason(cfg, run, jobs)
    if not why:
        lost = unacquired(cfg, gh, every) if run.get('conclusion') != 'cancelled' else []
        if lost:
            return rescue_hosted(cfg, env, gh, run, every, lost, now)
        say(f'run {run["id"]}: left alone, not a trusted run: {refusal}' if refusal
            else f'run {run["id"]}: left alone: no job of the release pool to rescue, and no job GitHub lost')
        return 0
    reds = [j for j in every if not is_fleet(cfg, j) and j.get('conclusion') in FAILED]
    if not reds:
        gh.call(f'actions/runs/{run["id"]}/rerun-failed-jobs', method='POST')
        say(f'::notice::fork-fleet: run {run["id"]}: {why}: its failed jobs re-run GitHub-hosted')
        summary(env, [f'run {run["id"]}: failed jobs re-run GitHub-hosted: {why}'])
        return 0
    left = ', '.join(sorted(str(j.get('name')) for j in reds))
    first = min((j for j in jobs if j.get('conclusion') in FAILED + ('cancelled',)), key=lambda j: int(j['id']),
                default=None)
    if first is None:
        say(f'::warning::fork-fleet: run {run["id"]}: {why}, and {left} failed: no job of the release pool to re-run, '
            'left to a person')
        return 0
    gh.call(f'actions/jobs/{int(first["id"])}/rerun', method='POST')
    say(f'::notice::fork-fleet: run {run["id"]}: {why}: {first.get("name")} and the jobs after it re-run '
        f'GitHub-hosted; {left} failed on its own and is left to a person')
    summary(env, [f'run {run["id"]}: {first.get("name")} re-run GitHub-hosted ({why}); not re-run: {left}'])
    return 0


def macos_missing(tag, assets):
    """Why the latest release (tag, its uploaded asset names) still waits for its macOS part, or None when it is
    whole. By name only: a feed or SHA256SUMS swap a run left (NAME.new, or no feed), or macOS files of another
    version (a carried part, or one a swap has not cleared yet). fork-release.sh mac-state reads the feed itself."""
    version = tag[1:]
    if 'latest-mac.yml' not in assets:
        return 'it has no latest-mac.yml (a run stopped inside its swap)'
    if any(n.endswith('.new') for n in assets):
        return 'a swap waits to be finished'
    own = {f'T3-Code-{version}-arm64.zip', f'T3-Code-{version}-arm64.dmg'}
    if not own <= assets:
        return 'it carries the macOS part of an earlier release'
    if any(MAC_FILE.fullmatch(n) and f'-{version}-arm64.' not in n for n in assets):
        return 'macOS files of an earlier release are left'
    return None


def rescue_follow_up(cfg, env, gh, run):
    """True when the newest macOS follow-up (a completed run) had its failed jobs re-run here, GitHub-hosted: its
    first attempt's jobs on the release pool did not finish (release_rescue_reason: no runner took one within
    stuck_seconds and the release watch cancelled the run, or the Mac's job failed). The rescue never sees such a run:
    macos_follow dispatches it with fork-fleet.yml's GITHUB_TOKEN, and GitHub sends no workflow_run when a run made
    with that token ends (run 51510382312, cancelled by its watch, started no fork-fleet.yml run). The re-run does not
    re-run route, so its macOS jobs take the hosted runner; it is attempt 2, never re-run again: a red of its own, or
    a red of a job off the pool, goes to the next follow-up (macos_follow's limit)."""
    if (run.get('status') != 'completed' or run.get('conclusion') == 'success'
            or str(run.get('run_attempt') or 1) != '1'):
        return False
    every = gh.pages(f'actions/runs/{int(run["id"])}/jobs?filter=latest', 'jobs')
    why = release_rescue_reason(cfg, run, [j for j in every if is_fleet(cfg, j)])
    if not why:
        return False
    reds = sorted(str(j.get('name')) for j in every if not is_fleet(cfg, j) and j.get('conclusion') in FAILED)
    if reds:
        say(f'follow-up run {run["id"]}: {why}, and {", ".join(reds)} failed: no re-run, the next follow-up builds it')
        return False
    gh.call(f'actions/runs/{int(run["id"])}/rerun-failed-jobs', method='POST')
    say(f'::notice::fork-fleet: follow-up run {run["id"]}: {why}: its failed jobs re-run GitHub-hosted')
    summary(env, [f'follow-up run {run["id"]}: failed jobs re-run GitHub-hosted: {why}'])
    return True


FOLLOW_END_WAIT_SECONDS = 300


def follow_up_ended(env, gh, now=time.time, sleep=time.sleep):
    """None once the follow-up run $FOLLOW_AFTER_RUN (its id; unset: nothing to wait for) has completed, else why not.
    Its last job (fork-release.yml's follow_up_end) dispatches this pass, so the run may not be marked completed yet
    when the pass starts: a re-run of its failed jobs needs a completed run, and a run in progress reads as "on it".
    At most FOLLOW_END_WAIT_SECONDS: a run still going by then is not ending."""
    rid = (env.get('FOLLOW_AFTER_RUN') or '').strip()
    if not rid:
        return None
    if not rid.isdigit():
        return f'FOLLOW_AFTER_RUN is {rid!r}, not a run id'
    end = now() + FOLLOW_END_WAIT_SECONDS
    while True:
        run = gh.call(f'actions/runs/{int(rid)}')
        if run.get('status') == 'completed':
            return None
        if now() >= end:
            return f'follow-up run {rid} is still {run.get("status")} {FOLLOW_END_WAIT_SECONDS} s after its last job'
        sleep(10)


def macos_follow(cfg, env, gh, now=time.time, sleep=time.sleep):
    """fork-fleet.yml's macOS follow-up (#2699): while the latest release still waits for its macOS part
    (macos_missing), dispatch fork-release.yml with macos_for=<its tag> and ref=<its commit>. The new run reads the
    Mac's heartbeat live (route). Events only, no timer (#2713): a pass runs when a release run ends (workflow_run)
    and when a follow-up ends (its follow_up_end job: GitHub sends no workflow_run for a run made with this token).
    At most one follow-up per tag at a time, follow_tries in all. A follow-up the Mac did not finish is first re-run
    GitHub-hosted (rescue_follow_up); any other end starts the next one at once."""
    why = follow_up_ended(env, gh, now, sleep)
    if why:
        say(f'::error::fork-fleet: {why}: no macOS follow-up pass')
        return 1
    rel = cfg.get('release')
    if not rel:
        say('no release in the config: no macOS follow-up')
        return 0
    latest = gh.call('releases/latest')
    tag = latest.get('tag_name') or ''
    assets = {a.get('name') for a in latest.get('assets') or [] if a.get('state') == 'uploaded'}
    why = macos_missing(tag, assets)
    if not why:
        say(f'{tag}: its macOS part is whole')
        return 0
    workflow = os.path.basename(rel['workflow'])
    title = FOLLOW_TITLE + tag
    tries = [r for r in gh.pages(f'actions/workflows/{workflow}/runs?event=workflow_dispatch', 'workflow_runs', most=3)
             if r.get('display_title') == title]
    running = [r for r in tries if r.get('status') != 'completed']
    if running:
        say(f'{tag}: {why}; follow-up run {running[0].get("id")} is on it')
        return 0
    newest = max(tries, key=lambda r: int(r.get('id') or 0), default=None)
    if newest and rescue_follow_up(cfg, env, gh, newest):
        return 0
    if len(tries) >= rel['follow_tries']:
        say(f'::warning::fork-fleet: {tag}: {why}, and {len(tries)} follow-up runs did not add it: no more are '
            'started; the next release brings macOS again')
        return 0
    sha = latest.get('target_commitish') or ''
    if not SHA.fullmatch(sha):
        say(f'::error::fork-fleet: {tag}: its release names {sha!r}, not a commit, so no follow-up can build it')
        return 1
    branch = cfg['trusted']['push_branches'][0]
    gh.call(f'actions/workflows/{workflow}/dispatches', method='POST',
            data={'ref': branch, 'inputs': {'ref': sha, 'macos_for': tag}})
    say(f'::notice::fork-fleet: {tag}: {why}: follow-up {len(tries) + 1} of {rel["follow_tries"]} started')
    summary(env, [f'{tag}: macOS follow-up {len(tries) + 1} of {rel["follow_tries"]} started ({why})'])
    return 0


# ---------------------------------------------------------------- dispatch (a fleet host, as root)

class HostError(Exception):
    pass


class Host:
    """A pool's `launch` command: .github/scripts/fork-fleet-launch.sh, or a wrapper that runs it on another machine."""

    def __init__(self, pool, run=subprocess.run):
        self.pool, self.run = pool, run
        self.mine = re.compile(rf'{re.escape(pool["label"])}-[0-9]{{1,20}}')
        old = '|'.join(map(re.escape, pool.get('retired', [])))   # labels it had before (check_retired: its alone)
        self.old = re.compile(rf'(?:{old})-[0-9]{{1,20}}') if old else None

    def made(self, name):
        """Is this a runner name this pool's dispatcher made, under its label now or one it had before?"""
        return bool(self.mine.fullmatch(name) or self.old and self.old.fullmatch(name))

    def _do(self, *args, stdin=None):
        try:
            got = self.run(list(self.pool['launch']) + list(args), input=stdin, capture_output=True, text=True,
                           timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            raise HostError(f'pool {self.pool["name"]}: {args[0]}: {e.__class__.__name__}') from None
        return got

    def _must(self, *args, stdin=None):
        got = self._do(*args, stdin=stdin)
        if got.returncode != 0:
            last = (got.stderr or '').strip().splitlines()[-1:] or [f'exit {got.returncode}']
            raise HostError(f'pool {self.pool["name"]}: {args[0]}: {last[0]}')
        return got.stdout

    def units(self):
        """Names of this pool's runners whose unit is still there (starting, running or stopping), under its label
        now or one it had before (a runner started just before the label changed)."""
        return {n for n in self._must('active').split() if self.made(n)}

    def fits(self, mb):
        """Whether MB fit now; when not, `no` holds the launcher's reason (its last stderr line)."""
        got = self._do('fits', str(int(mb)))
        last = (got.stderr or '').strip().splitlines()[-1:]
        self.no = re.sub(r'^[\w-]+: (not free: )?', '', last[0]) if got.returncode and last else None
        return got.returncode == 0

    def ready(self, newest):
        """HostError (with the launcher's reason) unless the pool's runner template is not older than `newest`; else
        what the launcher says about its kit (the Mac's: why it is not the host's), or ''."""
        return self._must('ready', newest).strip()

    def refresh_net(self):
        """HostError unless the host looked its own public address up again and blocks it for running jobs too."""
        self._must('refresh-net')

    def start(self, name, env_text):
        self._must('start', name, stdin=env_text)

    def stop(self, name):
        self._must('stop', name)

    def prune(self):
        self._must('prune')


def fleet_job(cfg, labels):
    """(pool, job key, attempt) when a job asks for exactly a pool's label and the run's own label for that job."""
    labels = list(labels or ())
    if len(labels) != 2 or labels[0] == labels[1]:
        return None
    for pool in launched(cfg):
        if pool['label'] not in labels:
            continue
        keys = {k for k, _ in pool_jobs(cfg, pool)}   # the release pool: the release jobs only, and only there
        other = labels[1] if labels[0] == pool['label'] else labels[0]
        prefix = pool['label'] + '-'
        m = NONCE.fullmatch(other[len(prefix):]) if other.startswith(prefix) else None
        return (pool, m['key'], int(m['attempt'])) if m and m['key'] in keys else None
    return None


def workflow_mismatch(cfg, pool, run):
    """Why this run's job may not have a runner of this pool, or None: the release pool serves the release workflow
    (and the upstream sync's landing, which calls it) only, and every other pool never serves it (its trust rule is the
    manual run's, not fork-tests')."""
    path = (run.get('path') or '').split('@')[0]
    release = release_workflow(cfg)
    if is_release_pool(cfg, pool):
        return None if path in (release, landing_workflow(cfg)) else f'pool {pool["name"]} serves {release} only, not {path!r}'
    return f'{path} runs on the release pool only, not on pool {pool["name"]}' if release and path == release else None


def could_take(runner_labels, job_labels):
    """Could a runner with these labels (plus every default label GitHub may add) be given this job?"""
    have = {x.lower() for x in runner_labels} | GENERIC
    return {x.lower() for x in job_labels or ()} <= have


def runner_env(jit, run):
    """The launcher's stdin: KEY=value lines, read into a root-only EnvironmentFile (never argv)."""
    if not JIT.fullmatch(jit or ''):
        raise ValueError('generate-jitconfig gave no usable config')
    return (f'ACTIONS_RUNNER_INPUT_JITCONFIG={jit}\nFORK_FLEET_RUN={int(run["id"])}\n'
            f'FORK_FLEET_ATTEMPT={int(run["run_attempt"])}\n')


def set_variable(gh, name, value):
    try:
        gh.call(f'actions/variables/{name}', 'PATCH', {'name': name, 'value': value})
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        gh.call('actions/variables', 'POST', {'name': name, 'value': value})


def new_state():
    """Kept between passes only to pace heartbeats, idle checks, retries, messages and the newest runner release.
    GitHub (runs, jobs, runner registrations) and the host (units) hold everything else, so a restarted dispatcher
    picks up where one stopped."""
    return {'beacon': {}, 'idle': {}, 'tries': {}, 'said': set(), 'newest': None, 'down': {}}


RELEASE_EVERY = 3600   # seconds between reads of the newest actions/runner release


def newest_runner(gh, state, now):
    """The newest actions/runner release (x.y.z), read at most once an hour. A failed read keeps the last one; with
    none yet it raises (TROUBLE), so no runner starts before the template has been checked against it."""
    last = state['newest']
    if last and now - last[1] < RELEASE_EVERY:
        return last[0]
    try:
        got = gh.call('/repos/actions/runner/releases/latest')
        m = VERSION.fullmatch(str(got.get('tag_name')))
        if not m:
            raise ValueError(f'actions/runner\'s latest release is {got.get("tag_name")!r}')
    except TROUBLE:
        if last:
            return last[0]
        raise
    state['newest'] = ('.'.join(m.groups()), now)
    return state['newest'][0]


DOWN_EVERY = 600   # seconds between "still left alone" lines of a pool that stays down for the same reason


def say_down(state, pool, why, t):
    """A pool's host failed: said at once; while it keeps failing for the same reason (a desktop asleep all night),
    again only every DOWN_EVERY s, with the count of passes."""
    downs = state.setdefault('down', {})
    last = downs.get(pool)
    if last and last['why'] == why:
        last['passes'] += 1
        if t - last['said'] >= DOWN_EVERY:
            last['said'] = t
            say(f'::warning::fork-fleet: {why}; pool {pool} is still left alone ({last["passes"]} passes in a row)')
        return
    downs[pool] = {'why': why, 'passes': 1, 'said': t}
    say(f'::warning::fork-fleet: {why}; pool {pool} is left alone for this pass, the other pools go on')


def once(state, key, msg):
    if key not in state['said']:
        state['said'].add(key)
        say(msg)


def dispatch_queue(cfg, gh, state, now):
    """Share only a complete scan that found no fleet work, for at most one poll from its start. The next
    dispatcher still asks GitHub for registrations. With any runner or outstanding attempt, read every job:
    a stale answer must never start or stop a runner, miss a rival or reset a job's retry limit."""
    cache = getattr(gh, 'cache', None)
    if cache:
        start = now()
        # A different installation, login, config or API cannot vouch for this queue. Only the digest goes to disk.
        key = cache.path(json.dumps(['idle-v1', API, gh.token, cfg], sort_keys=True))
        if not state['tries'] and not state['idle']:
            try:
                with open(key, encoding='utf-8') as f:
                    stamp = json.load(f)
            except (OSError, ValueError):
                stamp = None
            if (isinstance(stamp, dict) and stamp.get('empty') is True and type(stamp.get('at')) in (int, float)
                    and 0 <= start - stamp['at'] < min(20, cfg['dispatch']['every_seconds'])):
                runners = gh.pages('actions/runners', 'runners')
                if not runners:
                    return [], runners

    runs = {}
    for status in ('queued', 'in_progress'):
        for run in gh.pages(f'actions/runs?status={status}', 'workflow_runs', most=3):
            runs[run['id']] = run
    queued = [(run, j) for run in runs.values() for j in gh.pages(f'actions/runs/{run["id"]}/jobs?filter=latest', 'jobs')
              if j.get('status') == 'queued' and not j.get('runner_name')]
    if cache:
        empty = not any(fleet_job(cfg, j.get('labels')) for _, j in queued)
        cache.write(key, {'at': start, 'empty': empty})
    return queued, None


def dispatch_pass(cfg, gh, hosts, state, now=time.time):
    """One pass for the pools in `hosts`. GitHub trouble stops the pass. A pool whose host fails (HostError) is left
    alone for the rest of the pass, with a warning and a heartbeat of 0 free slots; the other pools go on."""
    pools = [p for p in launched(cfg) if p['name'] in hosts]
    down = {}     # pool name: why its host is left alone for the rest of this pass
    closed = {}   # pool name: why no runner starts on it this pass (its leftovers are still cleaned up)

    def host(p, verb, *args):
        """hosts[p].<verb>(*args); on a HostError, None and the pool is down for the rest of this pass."""
        try:
            return getattr(hosts[p['name']], verb)(*args)
        except HostError as e:
            down[p['name']] = str(e)
            say_down(state, p['name'], str(e), now())
            return None

    queued, registrations = dispatch_queue(cfg, gh, state, now)
    queued_ids = {j['id'] for _, j in queued}
    state['said'] = {k for k in state['said'] if k[0] in queued_ids or k[0] in ('ready', 'net')}
    state['tries'] = {k: v for k, v in state['tries'].items() if k in queued_ids}
    newest = newest_runner(gh, state, now())
    units, kits = {}, {}
    for p in pools:
        got = host(p, 'units')
        if got is None:
            continue
        units[p['name']] = got
        try:
            kits[p['name']] = hosts[p['name']].ready(newest)[:300]
        except HostError as e:
            closed[p['name']] = str(e)
            once(state, ('ready', p['name'], str(e)), f'::warning::fork-fleet: {e}')
        # This host's own public address, again every pass (the launcher asks its lookups at most every
        # OWN_ADDRESS_SECONDS): it may change while a job runs. The launcher re-applies
        # the block for the running jobs too; when no lookup answers, the last block stays and no runner starts.
        try:
            hosts[p['name']].refresh_net()
            state['said'] = {k for k in state['said'] if k[:2] != ('net', p['name'])}
        except HostError as e:
            closed[p['name']] = str(e)
            once(state, ('net', p['name'], str(e)), f'::warning::fork-fleet: {e}; no runner starts on pool '
                                                    f'{p["name"]} until it answers (the last block stays)')
    ours, old = {}, {}   # registrations under a pool's label now; under one it had before (offline ones are deleted)
    if registrations is None:
        registrations = gh.pages('actions/runners', 'runners')
    for r in registrations:
        for p in pools:
            if hosts[p['name']].mine.fullmatch(r.get('name') or ''):
                ours[r['name']] = (p, r)
            elif hosts[p['name']].made(r.get('name') or ''):
                old[r['name']] = (p, r)
    state['idle'] = {k: v for k, v in state['idle'].items() if k in ours or k in old}

    # Leftovers: a registration with no runner behind it, and a runner whose job went away before it started. Such a
    # runner is stopped at once when a queued job of another run could be given it (the hook would refuse that job),
    # else after idle_passes passes (a runner that is just taking its own job is not busy yet). A runner's labels name
    # the run attempt it was made for, so no job of another attempt can be given it. The same holds under a label the
    # pool had before: such a runner counts toward the pool's slots (units()), so an idle one is stopped too. Under
    # either label, only when its unit is on this host: GitHub may still list a runner online whose unit is gone (a
    # reboot, a crash) or runs on another host (the pool's launch moved, or a removed pool used an old label). It holds
    # no slot here, and `stop` would fail every pass and leave the pool down (#342, #356); once it is offline, the
    # branch above deletes its registration.
    for name, (p, r) in [*ours.items(), *old.items()]:
        if p['name'] in down:
            continue
        if r.get('status') == 'offline' and name not in units[p['name']]:
            try:
                gh.call(f'actions/runners/{int(r["id"])}', 'DELETE')
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
            say(f'{name}: deleted a registration with no runner behind it')
        elif r.get('status') == 'online' and not r.get('busy') and int(name.rsplit('-', 1)[1]) not in queued_ids \
                and name in units[p['name']]:
            state['idle'][name] = state['idle'].get(name, 0) + 1
            labels = [x.get('name') for x in r.get('labels') or [] if isinstance(x, dict)]
            if state['idle'][name] >= cfg['dispatch']['idle_passes'] or \
                    any(could_take(labels, j.get('labels')) for _, j in queued):
                host(p, 'stop', name)
                if p['name'] in down:
                    continue
                state['idle'].pop(name)
                say(f'{name}: stopped, its job is no longer queued')
        else:
            state['idle'].pop(name, None)
    for p in pools:
        if p['name'] not in down:
            host(p, 'prune')

    # Launches: one runner per queued fleet job of a trusted run.
    active = {name: len(got) for name, got in units.items()}
    pending = {p['name']: 0 for p in pools}
    started_mb = {p['name']: 0 for p in pools}   # memory of runners this pass started, not in use yet
    memory = {p['name']: {k: j['memory_mb'] for k, j in pool_jobs(cfg, p)} for p in pools}
    trust = {}
    for run, j in queued:
        hit = fleet_job(cfg, j.get('labels'))
        if not hit or hit[0]['name'] not in hosts:
            continue
        pool, key, attempt = hit
        if j.get('run_attempt', run.get('run_attempt')) != run.get('run_attempt'):
            continue   # re-run after the run list was read: its runner would be made for the old attempt; next pass
        if attempt != run.get('run_attempt'):
            continue   # its label names another attempt: the gate would refuse it on any runner
        name = f'{pool["label"]}-{int(j["id"])}'
        if pool['name'] in down or name in units[pool['name']] or name in ours:
            continue   # its host failed; or started already (its runner is coming up), or a leftover deleted above
        tag = f'job {j["id"]} ({j.get("name")}) of run {run["id"]}'
        landing = is_release_pool(cfg, pool)   # only there may an approved landing of the upstream sync run
        asked = (run['id'], run.get('run_attempt'), landing)
        if asked not in trust:
            trust[asked] = run_refused(cfg, gh, run, landing)
        why = trust[asked] or workflow_mismatch(cfg, pool, run)
        if why:
            once(state, (j['id'], 'trust'), f'{tag}: no runner, not a trusted run: {why}')
            continue
        pending[pool['name']] += 1
        if pool['name'] in closed:
            continue
        if state['tries'].get(j['id'], 0) >= MAX_TRIES:
            once(state, (j['id'], 'tries'), f'::warning::{tag}: {MAX_TRIES} runners started and none took it; left to '
                                            'the watch and the sweep')
            continue
        if active[pool['name']] >= pool['slots']:
            continue
        rivals = [o for _, o in queued if o['id'] != j['id'] and could_take(j['labels'], o.get('labels'))]
        if rivals:
            once(state, (j['id'], 'rival', rivals[0]['id']),
                 f'::warning::{tag}: not started while job {rivals[0]["id"]} ({rivals[0].get("name")}) of another run '
                 f'could take its runner (labels {rivals[0].get("labels")})')
            continue
        need = memory[pool['name']][key]
        fits = host(pool, 'fits', need + started_mb[pool['name']])
        if pool['name'] in down:
            continue
        if not fits:
            once(state, (j['id'], 'memory'), f'{tag}: waits for {need} MB on pool {pool["name"]}')
            continue
        try:
            got = gh.call('actions/runners/generate-jitconfig', 'POST',
                          {'name': name, 'runner_group_id': RUNNER_GROUP, 'labels': list(j['labels']),
                           'work_folder': WORK_FOLDER})
        except urllib.error.HTTPError as e:
            if e.code != 409:
                raise
            continue   # a registration with this name appeared since the list: the next pass sorts it out
        state['tries'][j['id']] = state['tries'].get(j['id'], 0) + 1
        host(pool, 'start', name, runner_env(got.get('encoded_jit_config'), run))
        if pool['name'] in down:
            continue   # the next pass deletes its registration (no runner behind it) and tries again
        active[pool['name']] += 1
        pending[pool['name']] -= 1
        started_mb[pool['name']] += need
        say(f'{name}: started for {tag}, attempt {run.get("run_attempt")}')

    # Heartbeats: what `route` may count on, per pool, with the reason when it is nothing.
    # `free` is how many of the biggest job fit on top of the runners started this pass, not only whether one does:
    # route hands a pool up to `free` jobs of one run, and a job that is routed but never starts costs the run the
    # watch's cancel (stuck_seconds) and a hosted re-run of all of it. At most `slots` fits calls per pool and pass.
    # The biggest job this pool holds (`holds`): route never sends it a bigger one.
    t = now()
    for p in pools:
        biggest = biggest_held(cfg, p) or max(memory[p['name']].values())
        why = down.get(p['name']) or closed.get(p['name'])
        slots = 0 if why else max(p['slots'] - active[p['name']] - pending[p['name']], 0)
        free = 0
        while free < slots and host(p, 'fits', (free + 1) * biggest + started_mb[p['name']]):
            free += 1
        if p['name'] in down:
            free, why = 0, down[p['name']]
        elif not free and slots:
            why = getattr(hosts[p['name']], 'no', None)   # the launcher's own reason: on battery, memory short
        beat = {'at': int(t), 'free': free}
        if is_release_pool(cfg, p) and landing_workflow(cfg):
            beat['landing'] = 1   # this dispatcher knows the landing rule (beacon_lands)
        if why:
            beat['why'] = why[:300]
        if kits.get(p['name']):
            beat['kit'] = kits[p['name']]
        last = state['beacon'].get(p['name'])
        if last and last[0] == (free, why, beat.get('kit')) and t - last[1] < cfg['dispatch']['beacon_seconds']:
            continue
        set_variable(gh, p['beacon'], json.dumps(beat, separators=(',', ':')))
        state['beacon'][p['name']] = ((free, why, beat.get('kit')), t)
    for p in pools:
        gone = p['name'] not in down and state.setdefault('down', {}).pop(p['name'], None)
        if gone and gone['passes'] > 1:
            say(f'fork-fleet: pool {p["name"]} answers again, after {gone["passes"]} passes left alone')
    return 0


def read_token(path):
    st = os.stat(path)
    if st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise ValueError(f'{path} must belong to this user and be readable by it alone (chmod 600)')
    with open(path, encoding='utf-8') as f:
        token = f.read().strip()
    if not token:
        raise ValueError(f'{path} is empty')
    return token


def take_lock(path):
    import fcntl
    os.makedirs(os.path.dirname(path) or '.', mode=0o700, exist_ok=True)   # /run is empty after a boot
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise ValueError(f'another dispatcher holds {path}') from None
    return fd


def take_locks(lock_dir, names):
    """One lock per pool served: a second dispatcher may serve the other pools, never one this one serves."""
    fds = []
    try:
        for name in sorted(set(names)):
            fds.append(take_lock(os.path.join(lock_dir, f'dispatch-{name}.lock')))
    except ValueError:
        for fd in fds:
            os.close(fd)
        raise
    return fds


def file_marks(paths):
    """What tells that one of these files changed: (device, inode, size, mtime) each, None for one that is gone."""
    out = []
    for path in paths:
        try:
            st = os.stat(path)
            out.append((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
        except OSError:
            out.append(None)
    return out


def say_stopped(state, e, token_file, t):
    """A pass stopped (e): said at once; while passes keep stopping for the same reason (a token GitHub refuses: it
    expired or was revoked), again only every DOWN_EVERY s, with the count of passes in a row (#929 item 12). A
    refusal by GitHub (401, 403) names the token file."""
    why = f'{e.__class__.__name__}: {e}'
    last = state.get('stopped')
    if last and last['why'] == why:
        last['passes'] += 1
        if t - last['said'] >= DOWN_EVERY:
            last['said'] = t
            say(f'::warning::fork-fleet: this pass stopped ({why}); the dispatcher still stops every pass '
                f'({last["passes"]} passes in a row)')
        return
    state['stopped'] = {'why': why, 'passes': (last or {}).get('passes', 0) + 1, 'said': t}
    hint = ''
    if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403):
        hint = (f' (GitHub refused the token in {token_file}: expired, revoked, or without the permissions of owner '
                'step 2 in .github/fork-fleet.md?)')
    say(f'::warning::fork-fleet: this pass stopped ({why}){hint}; the next one starts over')


def say_through(state):
    """A pass went through: after stopped ones, said once, with how many stopped in a row."""
    last = state.pop('stopped', None)
    if last:
        say(f'fork-fleet: passes go through again after {last["passes"]} stopped passes in a row')


CALLS_EVERY = 3600   # seconds between a dispatcher's lines with its GitHub calls


def say_calls(tally, cache, names, t):
    """Once an hour: the GitHub calls this dispatcher made that count against the token's hourly limit, and the free
    304s (#2724: the limit is shared with every other client of the owner's token); then old cache entries go."""
    if t - tally.since < CALLS_EVERY:
        return
    hours = (t - tally.since) / 3600
    say(f'fork-fleet: GitHub calls of the dispatcher for pool {", ".join(sorted(names))}: '
        f'{round(tally.counted / hours)} an hour counted against the limit, {round(tally.free / hours)} an hour free '
        f'(304, unchanged), over the last {int(t - tally.since)} s')
    tally.counted, tally.free, tally.since = 0, 0, t
    cache.prune(t)


def cmd_dispatch(cfg, args, sleep=time.sleep, now=time.time):
    """Passes until stopped. A dispatcher reads its config, its token and this script once, at start: when any of
    them changes on disk (host step 3 installs new files, a new token), it exits 0 after the pass, and its unit's
    Restart=always starts it again with them. So a config change reaches every dispatcher unit on the host (the vm
    pool's and each desk pool's) without a restart by hand, and no unit keeps an old slots or launch. A pass that
    stops is said once per reason (say_stopped), and the first that goes through after it once (say_through)."""
    names = args.pool or [p['name'] for p in launched(cfg)]
    unknown = sorted(set(names) - {p['name'] for p in launched(cfg)})
    if unknown:
        raise ValueError(f'no pool {", ".join(unknown)} with a dispatcher in the config')
    watched = [getattr(args, 'config', CONFIG), os.path.abspath(__file__), args.token_file]
    marks = file_marks(watched)
    token = read_token(args.token_file)
    locks = take_locks(args.lock_dir, names)
    cache = ETagCache(os.path.join(args.lock_dir, 'github-cache'))
    tally = Tally(now())
    summary_304 = Summary304(now=now)
    gh = GitHub(token, cfg['repository'], cache=cache, tally=tally, summary_304=summary_304, now=now)
    hosts = {p['name']: Host(p) for p in launched(cfg) if p['name'] in names}
    state = new_state()

    def flush_on_exit():
        summary_304.flush(force=True)

    atexit.register(flush_on_exit)
    prev_sigterm = None
    sigterm_installed = False
    try:
        prev_sigterm = signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        sigterm_installed = True
    except ValueError:
        pass
    try:
        while True:
            try:
                dispatch_pass(cfg, gh, hosts, state)
            except (*TROUBLE, HostError) as e:
                _send_journal({'t': now(), 'k': 'dispatch-error', 'u': 'fleet'})
                say_stopped(state, e, args.token_file, now())
                if args.once:
                    return 1
            else:
                say_through(state)
            summary_304.flush(force=False, t=now())
            say_calls(tally, cache, names, now())
            if args.once:
                return 0
            sleep(cfg['dispatch']['every_seconds'])
            now_marks = file_marks(watched)
            if now_marks != marks:
                changed = [path for path, a, b in zip(watched, marks, now_marks) if a != b]
                say(f'fork-fleet: {", ".join(changed)} changed since this dispatcher started: it exits so that its unit '
                    '(Restart=always) starts it again with the new files')
                return 0
    finally:
        summary_304.flush(force=True, t=now())
        atexit.unregister(flush_on_exit)
        if sigterm_installed:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except ValueError:
                pass
        for fd in locks:
            try:
                os.close(fd)
            except OSError:
                pass


# ---------------------------------------------------------------- main

def main(argv=None, env=None):
    env = os.environ if env is None else env
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--config', default=CONFIG)
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('route').add_argument('--with-attempt', action='store_true',
                                         help="end each run label with -a<this attempt> (the job's runs-on does "
                                              "not). A job whose github.run_attempt is not the attempt output (a re-run "
                                              "of failed jobs) must use the fallback output instead")
    sub.add_parser('gate')
    sub.add_parser('watch').add_argument('--release', action='store_true',
                                         help="the release's watch: CONFIG's release.stuck_seconds, $FLEET_WANT jobs")
    sub.add_parser('sweep')
    sub.add_parser('route-release', help="the release's route job: which release jobs go to the release pool")
    sub.add_parser('rescue-release', help='re-run the failed jobs of release run $RELEASE_RUN_ID GitHub-hosted, when '
                                          'its release-pool jobs did not finish or GitHub had no '
                                          'hosted runner for a job (a push run\'s macOS jobs: from route, '
                                          'for the release pool when it has a free slot)')
    app = sub.add_parser('approval', help="the upstream sync's check of the approval list FILE at commit AT")
    for name in ('file', 'at', 'main', 'prepared', 'branch'):
        app.add_argument(name)
    sub.add_parser('macos-follow', help='start a macOS follow-up of the latest release while it waits for its macOS '
                                        'part, one at a time, with a limit (#2699); first waits for the follow-up '
                                        'run $FOLLOW_AFTER_RUN to complete, when set')
    sub.add_parser('biggest', help="print the biggest memory_mb of a job POOL holds (a host's per-job cap must cover "
                                   "it)").add_argument('--pool', required=True)
    dis = sub.add_parser('dispatch', allow_abbrev=False)   # --lock (one lock for all pools) is gone: no prefix match
    dis.add_argument('--pool', action='append', help='a pool this host serves (default: every pool)')
    dis.add_argument('--token-file', default='/etc/fork-fleet/token')
    dis.add_argument('--lock-dir', default='/run/fork-fleet',
                     help='where dispatch-<pool>.lock is taken, one per pool, and the GET answers every dispatcher on '
                          'the host shares (github-cache)')
    dis.add_argument('--once', action='store_true', help='one pass, then exit (1 when it stopped half-way)')
    args = ap.parse_args(argv)
    if args.cmd == 'approval':
        return cmd_approval(args.file, args.at, args.main, args.prepared, args.branch)
    cfg = load(args.config)
    if args.cmd == 'gate':
        return gate(cfg, env)
    if args.cmd == 'route':
        return cmd_route(cfg, env, args.with_attempt)
    if args.cmd == 'route-release':
        return cmd_route_release(cfg, env)
    if args.cmd == 'dispatch':
        return cmd_dispatch(cfg, args)
    if args.cmd == 'biggest':
        pool = next((p for p in cfg['pools'] + [release_pool(cfg)] if p and p.get('name') == args.pool), None)
        got = biggest_held(cfg, pool) if pool else None
        if got is None:
            why = f'no pool {args.pool}' if not pool else f'pool {args.pool} holds no job'
            print(f'fork-fleet: {why}', file=sys.stderr)   # stdout stays only the number, for $(...)
            return 1
        print(got)
        return 0
    gh = GitHub(env.get('GITHUB_TOKEN'), cfg['repository'])
    if args.cmd == 'rescue-release':
        return rescue_release(cfg, env, gh)
    if args.cmd == 'macos-follow':
        return macos_follow(cfg, env, gh)
    return watch(cfg, env, gh, release=args.release) if args.cmd == 'watch' else sweep(cfg, env, gh)


if __name__ == '__main__':
    gating = 'gate' in sys.argv[1:]
    try:
        sys.exit(main())
    except Exception as e:   # the gate refuses on anything unexpected: a gate that crashes open is no gate
        if gating:
            sys.exit(stop_job(f'the gate itself failed: {e.__class__.__name__}: {e}'))
        say(f'::error::fork-fleet: {e.__class__.__name__}: {e}')
        sys.exit(1)
