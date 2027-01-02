"""slot-filler: slot counting, caps, capacity, usage, ready-when, starts that stop half-way, quiet repeat runs, and
broken queue files. No network, no GitHub, no T3: a fake world (the route, gh, the capacity command, the clock).

  python3 -I -B fork-kit/slot-filler/tests/filler.test.py

RedCheck breaks each rule in a copy of bin/slot-filler and shows its test then fails.
"""
import base64, contextlib, datetime, functools, fcntl, hashlib, importlib.machinery, importlib.util, io, json, os, re, shutil
import subprocess, sys, tempfile, threading, time, unittest, urllib.parse, zlib
from unittest.mock import patch

# RedCheck loads a copied filler outside its normal kit directory.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'common'))

THIS = os.path.abspath(__file__)
KIT = os.path.dirname(os.path.dirname(THIS))
BIN = os.environ.get('SLOT_FILLER_BIN') or os.path.join(KIT, 'bin', 'slot-filler')
# The repository's own brief templates (.t3code/briefs/), each with sample vars for its test.
REPO_TEMPLATES = os.path.join(os.path.dirname(os.path.dirname(KIT)), '.t3code', 'briefs')
TEMPLATE_SAMPLES = {'writer': {'task': 'Retry the login', 'issues': '#1 S2'},
                    'design': {'task': 'Merge by auto-merge', 'issues': '#2 S7'},
                    'lens': {'pr': 3, 'head': 'a' * 40, 'lens': 'code'}}
UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 11, 21, 12, 0, 0, tzinfo=UTC)
HEAD = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678'
HEAD2 = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
HEAD3 = 'cccccccccccccccccccccccccccccccccccccccc'


def load():
    loader = importlib.machinery.SourceFileLoader('slot_filler', BIN)
    spec = importlib.util.spec_from_loader('slot_filler', loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


sf = load()
sf.hosted_jobs.COUNT_TTL_S = 0     # every pass counts again here (common/tests/hosted_jobs.test.py tests the cache)


class Crash(Exception):
    """The filler is killed at this point."""


REQUEST_ID = re.compile(r'[A-Za-z0-9._:-]{1,128}')     # the server's RequestId (fillerDelegate.ts)


class FakeApi:
    """The /api/fork/delegate route, in the server's order: a request id that started returns its task first, then
    refusals are checked, then one task per request id. `refuse_next` answers the next POSTs first, whatever they are
    (a refusal from a server that does not look the id up first)."""

    def __init__(self):
        self.live = []          # children the parent already has
        self.by_request = {}    # requestId -> taskId
        self.starts = []        # every POST body
        self.refuse = {}        # environmentId -> (code, message)
        self.refuse_next = []   # (code, message), one per POST
        self.refuse_target = {} # (providerInstanceId, model) or providerInstanceId -> (code, message)
        self.resolved_override = None  # optional callable(body) -> dict of resolved selection fields
        self.settled = False    # the parent was settled by hand
        self.down = False
        self.crash_after_start = False
        self.notified = []      # (parent, requestId, text) of every message sent
        self.notify_refuse = None   # None: sent; 'gone': this T3 has no notify route; else a refusal code
        self.steps = []         # the rows /api/fork/pr-steps answers
        self.steps_calls = []   # every steps request body
        self.steps_answer = None    # an answer given instead of the rows (a refusal)
        self.steps_down = False     # the route answers 502 (GitHub down there)
        self.steps_cut = False
        self.steps_contract = 2
        self.others = {}        # another parent's children (an old parent after a handover)
        self.own = {}           # parent -> its children: a live parent other than the config's (its starts go here)
        self.settled_ids = set()   # parents settled by hand (one of own, or the config's)
        self.gone = set()       # parents that are gone or archived (404 parent_missing, with own's children)
        self.link_status = {}   # environmentId -> 'unreachable' | 'expired' (others: reachable); None: no route
        self.links_asked = 0
        self.mem = None         # environmentId -> its memory answer; None: this T3 has no memory route
        self.mem_asked = []     # the environment ids of every memory call
        self.held, self.rooms_down, self.room_asks = {}, set(), []
        self.on_stop = lambda child: None

    def children(self, parent):
        if self.down:
            raise sf.ApiError('GET /api/fork/delegate: connection refused')
        if not parent or parent != parent.strip():
            raise sf.ApiError('GET /api/fork/delegate: HTTP 400')       # T3 decodes the id first
        if parent in self.gone:
            raise sf.ApiError(f'parent thread {parent}: parent_missing', 'parent_missing', list(self.own.get(parent, [])))
        if parent in self.others:
            return {'children': list(self.others[parent]), 'parentSettled': True}
        if parent in self.own:
            return {'children': list(self.own[parent]), 'parentSettled': parent in self.settled_ids}
        return {'children': list(self.live), 'parentSettled': self.settled or parent in self.settled_ids}

    def start(self, body):
        if self.down:
            raise sf.ApiError('POST /api/fork/delegate: connection refused')
        self.starts.append(body)
        if body.get('lookupOnly'):
            rid = body['requestId']
            if rid in self.by_request:
                return {'state': 'started', 'taskId': self.by_request[rid], 'childThreadId': 'thread-x'}
            return {'state': 'refused', 'code': 'not_found', 'message': 'nothing started under this id yet'}
        if self.refuse_next:
            code, msg = self.refuse_next.pop(0)
            return {'state': 'refused', 'code': code, 'message': msg}
        env = body['task']['target'].get('environmentId')
        rid = body['requestId']
        if rid in self.by_request:
            return {'state': 'started', 'taskId': self.by_request[rid], 'childThreadId': 'thread-' + self.by_request[rid]}
        if env in self.refuse:
            code, msg = self.refuse[env]
            return {'state': 'refused', 'code': code, 'message': msg}
        tgt = body['task'].get('target') or {}
        t_inst, t_model = tgt.get('providerInstanceId'), tgt.get('model')
        if (t_inst, t_model) in self.refuse_target:
            code, msg = self.refuse_target[(t_inst, t_model)]
            return {'state': 'refused', 'code': code, 'message': msg}
        if t_inst in self.refuse_target:
            code, msg = self.refuse_target[t_inst]
            return {'state': 'refused', 'code': code, 'message': msg}
        if rid not in self.by_request:
            self.by_request[rid] = f'task-{len(self.by_request) + 1}'
            self.own.get(body['parentThreadId'], self.live).append(
                {'taskId': self.by_request[rid], 'status': 'running', 'live': True, 'environmentId': env,
                 'providerInstanceId': t_inst})
        if self.crash_after_start:
            self.crash_after_start = False
            raise Crash()
        ans = {'state': 'started', 'taskId': self.by_request[rid], 'childThreadId': 'thread-' + self.by_request[rid]}
        if callable(self.resolved_override):
            extra = self.resolved_override(body)
            if isinstance(extra, dict):
                ans.update(extra)
        return ans


    def pr_steps(self, body):
        self.steps_calls.append(body)
        if self.down or self.steps_down:
            raise sf.ApiError('POST /api/fork/pr-steps: HTTP 502')
        if self.steps_answer is not None:
            return self.steps_answer
        return {'state': 'ok', 'contract': self.steps_contract, 'sweptAt': '2026-11-21T12:00:00Z',
                'cut': self.steps_cut, 'steps': list(self.steps)}

    def links(self):
        self.links_asked += 1
        if self.down or self.link_status is None:
            raise sf.ApiError('GET /api/fork/delegate/links: HTTP 404')
        return dict({'env-north': 'reachable'}, **self.link_status)

    def memory(self, parent, envs):
        self.mem_asked.append(list(envs))
        if self.down or self.mem is None:
            raise sf.ApiError('GET /api/fork/delegate/memory: HTTP 404')
        return {e: dict(environmentId=e, **self.mem[e]) for e in envs if e in self.mem}

    def room(self, body):
        """The machine-room route: `held` is environmentId -> who drained it, `rooms_down` the ones that do not answer."""
        self.room_asks.append(body)
        action = body['action']
        if action in ('stop', 'continue', 'first-turn'):
            child = next(c for kids in (self.live, *self.own.values()) for c in kids if c['taskId'] == body['taskId'])
            env = child['environmentId']
            if env in self.rooms_down:
                raise sf.ApiError('POST /api/fork/delegate/room: timed out')
            if action == 'first-turn':
                return {'state': child.get('firstTurn', 'started')}
            if action == 'stop':
                if not child['live']:
                    return {'state': 'not_running'}
                if child.get('keeps'):
                    return {'state': 'kept', 'why': child['keeps']}
                child.update(live=False, status='interrupted')
                self.on_stop(child)
                return {'state': 'stopped'}
            if not REQUEST_ID.fullmatch(body['requestId']):
                return {'state': 'refused', 'code': 'bad_request', 'message': 'body must be ...'}
            if body['parentThreadId'] in self.settled_ids:
                return {'state': 'refused', 'code': 'thread_not_sendable', 'message': 'settled'}
            if self.held.get(env):
                return {'state': 'refused', 'code': 'slots_full', 'message': 'drained'}
            if body['requestId'] not in self.by_request:
                self.by_request[body['requestId']] = body['taskId'] + '-on'
                self.live.append(dict(child, taskId=body['taskId'] + '-on', live=True, status='running'))
            return {'state': 'continued', 'taskId': self.by_request[body['requestId']]}
        env = body['environmentId']
        if env in self.rooms_down:
            return {'state': 'refused', 'code': 'unreachable', 'why': 'it did not answer in time'}
        if action == 'hold':
            self.held.setdefault(env, sf.ROOM_BY)
        if action == 'release' and self.held.get(env) == sf.ROOM_BY:
            del self.held[env]
        running = [{'title': c.get('title'), 'why': 'turn running'} for c in self.live
                   if c['live'] and c['environmentId'] == env]
        return dict({'state': 'held', 'by': self.held[env]} if env in self.held else {'state': 'open'}, running=running)

    def notify(self, parent, request_id, text):
        if self.down or self.notify_refuse == 'gone':
            raise sf.ApiError('POST /api/fork/delegate/notify: HTTP 404')
        if self.notify_refuse:
            return {'state': 'refused', 'code': self.notify_refuse, 'message': 'no slot to wake the parent'}
        if request_id.startswith('room') and not REQUEST_ID.fullmatch(request_id):   # make-room's own
            return {'state': 'refused', 'code': 'bad_request', 'message': 'body must be ...'}
        self.notified.append((parent, request_id, text))
        return {'state': 'sent'}


class FakeWorld:
    def __init__(self):
        self.api = FakeApi()
        self.prs = {}           # n -> {'state', 'headRefOid', 'checks': [..]} (the config's repo, and any other)
        self.repos = {}         # another repo (owner/name) -> its own {n -> PR}, read only when gh names it
        self.unreadable = set() # repos gh's token cannot read
        self.graphql_stale = {} # PR number -> what a cached (old) GraphQL answer says about it
        self.fresh_calls = []   # gh calls made past the gh cache (GH_CACHE=off)
        self.fresh_down = set() # PR numbers whose read past the gh cache fails
        self.issues = {}        # n -> {'title', 'labels'}: the open issues
        self.gh_calls = []
        self.gh_down = False
        self.files_down = False   # gh cannot list a pull request's files
        self.capacity = {}      # command tuple -> (rc, out)
        self.ran = []           # every capacity command asked, in order
        self.logs = {}          # job id -> its log text
        self.now = lambda: NOW
        # this machine's memory (read_local_memory's answer), or an exception it raises
        self.local_memory = {'availableMb': 64000, 'totalMb': 65536, 'swapFreeMb': 8000, 'swapTotalMb': 8192,
                             'pressure': 'none'}
        self.memory_reads = 0
        self.cpu_wait = lambda: 0.0   # the share of the last minute in which work here waited for a CPU
        self.learned = {}       # this machine's learned cost per start class (read_learned_costs's answer)
        self.learned_reads = 0
        self.token_scopes = ['repo']
        self.scope_reads = 0
        self.token_fp = 'sha256:aaaaaaaaaaaa'   # the token git pushes with here (None: git has no credential)
        self.gh_token_fp = 'same'               # gh's token ('same': the one git pushes with)
        self.system_name = 'linux'              # this machine's system (local_system's answer)
        self.probe_answer = None                # the push probe's answer (True, False, None: unknown)
        self.probes = []                        # the machine of every push probe
        self.refs = []                          # GitHub's recovery/* branches (matching-refs rows)
        self.runs = []                          # created times of the repository's Actions runs (the run cap: one
        #                                         hosted job each)
        self.runs_down = False                  # gh cannot list the runs (a str: its error text)

    def fingerprint(self):
        return self.token_fp

    def gh_fingerprint(self):
        return self.token_fp if self.gh_token_fp == 'same' else self.gh_token_fp

    def system(self):
        return self.system_name

    def learned_costs(self):
        self.learned_reads += 1
        return dict(self.learned)

    def push_probe(self, machine):
        self.probes.append(machine)
        return self.probe_answer

    pc_state = staticmethod(sf.pc_in_use.read)      # the real rule, on a real record file

    def memory(self):
        self.memory_reads += 1
        if isinstance(self.local_memory, Exception):
            raise self.local_memory
        return dict(self.local_memory)

    def scopes(self):
        self.scope_reads += 1
        return self.token_scopes

    def prs_of(self, args):
        """The PRs of the repo gh is asked about (`-R owner/name` or `repos/owner/name/...`)."""
        m = re.match(r'^repos/([^/]+/[^/]+)/', args[1]) if len(args) > 1 else None
        repo = args[args.index('-R') + 1] if '-R' in args else m.group(1) if m else ''
        if repo in self.unreadable:
            raise RuntimeError(f'gh: GraphQL: Could not resolve to a Repository with the name {repo!r}')
        return self.repos.get(repo, self.prs)

    def gh_fresh(self, args):
        self.fresh_calls.append(args)
        if len(args) > 2 and args[2].isdigit() and int(args[2]) in self.fresh_down:
            raise RuntimeError('gh: HTTP 502')
        return self.gh(args)

    def gh_partial(self, args, fresh=False):
        if fresh:
            self.fresh_calls.append(args)
        return self.gh(args, partial=True, fresh=fresh)

    def gh(self, args, partial=False, fresh=False):
        self.gh_calls.append(args)
        if self.gh_down:
            raise RuntimeError('gh: could not connect')
        if len(args) > 1 and '/git/matching-refs/heads/recovery/' in args[1]:
            return list(self.refs)
        if len(args) > 1 and '/actions/runs?head_sha=' in args[1]:
            # a head's workflow runs (fix-red: was the failed check's run cancelled and replaced?)
            return [r for p in self.prs_of(args).values() if f'head_sha={p["headRefOid"]}&' in args[1]
                    for r in p.get('workflowRuns', [])]
        if len(args) > 1 and '/actions/runs' in args[1]:
            # the run cap (common/hosted_jobs.py): each run has one finished hosted job, started when it was created
            path, query = args[1].split('?', 1)
            query = urllib.parse.parse_qs(query)
            size = query.get('per_page', [''])[0]
            size = min(int(size), 100) if size.isdigit() else 30    # GitHub ignores a value that is no number
            page = int(query.get('page', ['1'])[0])
            ids = {zlib.crc32(f'{n} {t}'.encode()): t for n, t in enumerate(self.runs)}   # a new list: new runs
            if path.endswith('/jobs'):
                return {'total_count': 1, 'jobs': [{'status': 'completed', 'conclusion': 'success',
                                                    'runner_group_name': 'GitHub Actions',
                                                    'started_at': ids[int(path.split('/')[-2])]}]}
            if self.runs_down:
                raise RuntimeError(self.runs_down if isinstance(self.runs_down, str) else 'gh: HTTP 502')
            since = query['created'][0].removeprefix('>=')
            got = sorted(((t, n) for n, t in ids.items() if t >= since), reverse=True)
            return {'total_count': len(got), 'workflow_runs': [
                {'id': n, 'created_at': t, 'status': 'completed', 'run_attempt': 1}
                for t, n in got[(page - 1) * size:page * size]]}
        if args[:2] == ['api', 'graphql']:     # the filler's pick-time read: PR state, head, draft, labels per repo
            query, data, errors = args[args.index('-f') + 1], {}, []
            parts = re.split(r'(r\d+): repository\(owner: "([^"]+)", name: "([^"]+)"\)', query)
            for alias, owner, name, body in zip(*[iter(parts[1:])] * 4):
                if f'{owner}/{name}' in self.unreadable:
                    data[alias] = None
                    errors.append(f'Could not resolve to a Repository with the name {owner}/{name}')
                    continue
                repo_prs, data[alias] = self.prs_of(['', f'repos/{owner}/{name}/']), {}
                for pa, n in re.findall(r'(p\d+): pullRequest\(number: (\d+)\)', body):
                    p = (not fresh and self.graphql_stale.get(int(n))) or repo_prs.get(int(n))
                    if p is None:       # GitHub: null node plus an error, and gh exits 1
                        data[alias][pa] = None
                        errors.append(f'Could not resolve to a PullRequest with the number of {n}')
                        continue
                    data[alias][pa] = {'state': p['state'], 'headRefOid': p['headRefOid'],
                                       'isDraft': p.get('draft', False),
                                       'labels': {'nodes': [{'name': x} for x in p.get('labels', [])]}}
            if errors and not partial:
                raise RuntimeError('gh: GraphQL: ' + errors[0])
            return {'data': data, 'errors': [{'message': e} for e in errors]} if errors else {'data': data}
        prs = self.prs_of(args)
        if args[0] == 'issue':
            rows = {n: {'number': n, 'title': i.get('title', f'Issue {n}'),
                        'labels': [{'name': x} for x in i.get('labels', [])]} for n, i in self.issues.items()}
            return list(rows.values()) if args[1] == 'list' else rows[int(args[2])]
        if args[:2] == ['pr', 'list']:
            want = {'open': ('OPEN',), 'closed': ('CLOSED', 'MERGED')}[args[args.index('--state') + 1]]
            rows = [{'number': n, 'state': p['state'], 'title': p.get('title', ''), 'body': p.get('body', '')}
                    for n, p in sorted(prs.items(), reverse=True) if p['state'] in want]
            if '--limit' in args:
                rows = rows[:int(args[args.index('--limit') + 1])]
            return rows
        if args[0] == 'pr':
            if self.files_down and 'files' in args:
                raise RuntimeError('gh: HTTP 502')
            p = prs[int(args[2])]
            return {'state': p['state'], 'headRefOid': p['headRefOid'], 'isDraft': p.get('draft', False),
                    'labels': [{'name': x} for x in p.get('labels', [])],
                    'files': [{'path': x} for x in p.get('files', [])]}
        if args[:2] == ['api', '-X']:
            return {}
        m = re.match(r'^repos/[^/]+/[^/]+/pulls/(\d+)$', args[1]) if len(args) > 1 else None
        if m:
            if int(m.group(1)) not in self.prs:
                raise RuntimeError('gh: HTTP 404')
            p = self.prs[int(m.group(1))]
            return {'state': 'open' if p['state'] == 'OPEN' else 'closed', 'merged': p['state'] == 'MERGED',
                    'draft': p.get('draft', False),
                    'head': {'sha': p['headRefOid'], 'repo': {'full_name': p.get('headRepo', 'example/app')}},
                    'base': {'repo': {'full_name': 'example/app'}},
                    'labels': [{'name': x} for x in p.get('labels', [])]}
        for n, p in prs.items():
            if f'/commits/{p["headRefOid"]}/' in args[1]:
                name = urllib.parse.parse_qs(urllib.parse.urlsplit(args[1]).query).get('check_name', [''])[0]
                return [c for c in p.get('checks', []) if c.get('name', 'fork-ci-result') == name]
        return []

    def gh_text(self, args):
        self.gh_calls.append(args)
        if self.gh_down:
            raise RuntimeError('gh: could not connect')
        return self.logs[args[1].split('/')[-2]]

    def run(self, args):
        self.ran.append(list(args))
        return self.capacity.get(tuple(args), (0, 'available=5000MB swapfree=4000MB\nOK\n'))


def green(head=HEAD):
    """An open pull request whose CI and body issue check passed on `head`. No head_check run: most projects' merge
    command judges the head and posts none."""
    return {'state': 'OPEN', 'headRefOid': head, 'checks': [
        {'id': 2, 'status': 'completed', 'conclusion': 'success'},
        {'id': 3, 'name': 'Issues named', 'status': 'completed', 'conclusion': 'success'}]}


class Base(unittest.TestCase):
    DAYTIME_GATE = False   # the other tests' lens items are no daytime starts; DaytimeReview turns the gate on

    def setUp(self):
        if not self.DAYTIME_GATE:
            p = patch.object(sf.Filler, 'daytime_problem', lambda _self, _it: None)
            p.start()
            self.addCleanup(p.stop)
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='slot-filler-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.q = os.path.join(self.tmp, 'queue')
        self.state = os.path.join(self.tmp, 'state')
        self.caches = os.path.join(self.tmp, 'caches')
        os.makedirs(self.q)
        os.makedirs(self.caches)
        self.rules = self.write('rules/lens-rules.md', 'Lens rules.\n')
        self.cfg = {
            'queueDir': self.q, 'stateDir': self.state, 'parentThreadId': 'thread-orch', 'repo': 'example/app',
            'lensRules': self.rules,
            'defaults': {'account': 'claudeAgent', 'model': 'claude-opus-5-5', 'effort': 'high'},
            'usage': {'maxUsedPercent': 95, 'maxAgeMinutes': 90, 'cacheDir': self.caches,
                      'remoteAccounts': {'env-north': {'claudeAgent': 'claude-north'}}},
            'machines': {
                'local': {'maxAgents': 3, 'maxWriters': 2,
                          'capacity': {'writer': {'command': ['cap', '3072']},
                                       'default': {'command': ['cap'],
                                                   'free': {'availableMb': 1024, 'swapfreeMb': 1024}}}},
                'north': {'environmentId': 'env-north', 'maxAgents': 2, 'maxWriters': 1},
            },
        }
        self.cfg['log'] = os.path.join(self.state, 'filler.log')
        self.w = FakeWorld()
        self.meter('claudeAgent', 40)
        self.meter('claude-north', 40)

    # --- helpers ---
    def pc_says(self, state, settled=True, **extra):
        """The record `pc-in-use receive` would hold now for the host `desk`, whose two machines the config has."""
        path = os.path.join(self.tmp, 'desk.json')
        if os.path.exists(path):
            os.unlink(path)
        r = sf.pc_in_use.Receiver(path)
        if not settled:
            r.line(json.dumps({'v': 1, 'state': 'in use', 'up': 1000}))
        r.line(json.dumps({'v': 1, 'state': state, 'up': 1000, **extra}))
        for m in self.cfg['machines'].values():
            m['host'] = 'desk'
        return path

    def write(self, rel, text):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(text)
        return path

    def meter(self, name, used, age_min=5, windows=None):
        checked = (NOW - datetime.timedelta(minutes=age_min)).strftime('%Y-%m-%dT%H:%M:%SZ')
        win = windows if windows is not None else [{'id': 'five_hour', 'kind': 'session', 'label': '5h',
                                                    'usedPercent': used, 'resetsAt': '2026-11-21T14:00:00Z',
                                                    'windowDurationMins': 300}]
        with open(os.path.join(self.caches, name + '.json'), 'w') as f:
            json.dump({'usageLimits': {'checkedAt': checked, 'windows': win}}, f)

    def frees_after(self, calls, *keys):
        """The capacity commands `keys` say OK from the (calls+1)th command on: memory comes free mid-pass."""
        real = self.w.run

        def run(args):
            out = real(args)
            if len(self.w.ran) == calls:
                self.w.capacity.update({k: (0, 'available=5000MB swapfree=4000MB\nOK\n') for k in keys})
            return out
        return patch.object(self.w, 'run', run)

    def item(self, iid, kind='writer', priority=0, mtime=None, folder=None, **extra):
        brief = self.write(f'briefs/{iid}.md', f'Brief for {iid}.\n')
        it = {'id': iid, 'title': f'Task {iid}', 'kind': kind, 'brief': brief, 'priority': priority}
        it.update(extra)
        os.makedirs(folder or self.q, exist_ok=True)
        path = os.path.join(folder or self.q, iid + '.json')
        with open(path, 'w') as f:
            json.dump(it, f)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def run_filler(self):
        return sf.run_once(self.cfg, self.w)

    def log_lines(self):
        try:
            with open(self.cfg['log']) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def started_ids(self):
        d = os.path.join(self.q, 'started')
        return sorted(n[:-5] for n in os.listdir(d)) if os.path.isdir(d) else []

    def snapshot(self):
        out = {}
        for root, _dirs, files in os.walk(self.tmp):
            for n in files:
                p = os.path.join(root, n)
                st = os.stat(p)
                with open(p, 'rb') as f:
                    out[p] = (f.read(), st.st_mtime_ns)
        return out


class DispatchCheck(Base):
    """fork issue #888 (review and context): one check before a lens or writer starts and before the ready label;
    each refusal is said once to the parent, never only logged."""

    def told(self):
        return [text for _, _, text in self.w.api.notified]

    def test_a_lens_on_a_merged_or_closed_pull_request_never_starts(self):   # no retro lens
        self.w.prs = {5: dict(green(), state='MERGED'), 6: dict(green(), state='CLOSED')}
        self.item('lens-5', kind='lens', pr=5)
        self.item('lens-6', kind='lens', prs=[6], readyWhen={'type': 'pr-merged', 'pr': 5})
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(len(self.told()), 1, self.told())   # one message for both, not every run
        self.assertIn('lens-5: PR #5 is merged: a lens never reads a merged or closed pull request', self.told()[0])
        self.assertIn('lens-6: PR #6 is closed', self.told()[0])

    def test_a_writer_waiting_for_a_merge_is_no_retro_lens(self):   # its readyWhen PR is not one it is for
        self.w.prs = {5: dict(green(), state='MERGED')}
        self.item('w1', readyWhen={'type': 'pr-merged', 'pr': 5})
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])

    def test_a_lens_waits_while_the_body_issue_check_fails_on_the_head(self):
        self.cfg['dispatchCheck'] = {'repos': {'Example/App': {'issueCheck': 'Issues named'}}}   # case ignored
        self.w.prs = {5: green()}
        self.w.prs[5]['checks'][1]['conclusion'] = 'failure'
        self.item('lens-5', kind='lens', pr=5)
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(len(self.told()), 1, self.told())
        self.assertIn("Issues named is failure on a1b2c3d: the gate refuses that head", self.told()[0])
        self.w.prs[5]['checks'][1]['conclusion'] = 'success'   # the body is fixed: it starts by itself
        self.run_filler()
        self.assertEqual(self.started_ids(), ['lens-5'])

    def test_a_lens_or_writer_past_the_round_cap_never_starts(self):
        self.cfg['dispatchCheck'] = {'roundCap': 2}
        self.w.prs = {5: green()}
        self.item('lens-r3', kind='lens', pr=5, round=3)
        self.item('fix-r3', pr=5, round=3)
        self.item('lens-r2', kind='lens', pr=5, round=2)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['lens-r2'])
        self.assertEqual([t.split('\n')[0] for t in self.told()],
                         ['[slot filler] not starting 2 items: fix-r3, lens-r3.'])
        self.assertIn('round 3, past the round cap 2', self.told()[0])
        self.cfg['dispatchCheck'] = {'roundCap': 2, 'repos': {'example/app': {'roundCap': 3}}}   # its own rounds.max
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-r3', 'lens-r2', 'lens-r3'])

    def test_no_check_name_or_round_cap_of_one_project_applies_to_another(self):
        # Check names and rounds.max are project facts: none by default, and a repos entry is that repository's only.
        self.w.prs = {5: green()}
        self.w.prs[5]['checks'][1]['conclusion'] = 'failure'
        self.cfg['dispatchCheck'] = {'repos': {'example/other': {'issueCheck': 'Issues named', 'roundCap': 2}}}
        self.item('lens-r3', kind='lens', pr=5, round=3)
        self.item('fix-r3', pr=5, round=3)
        self.run_filler()
        self.assertEqual((self.started_ids(), self.told()), (['fix-r3', 'lens-r3'], []))

    def test_a_lens_starts_with_its_role_profile_and_is_told_not_to_run_tests(self):
        self.cfg['roleProfiles'] = {'lens': 'review-readonly'}
        self.w.prs = {5: green()}
        self.item('lens-5', kind='lens', pr=5)
        self.item('w1')
        self.run_filler()
        by_id = {b['task']['title']: b['task'] for b in self.w.api.starts}
        self.assertEqual(by_id['Task lens-5'].get('narrowMcpProfile'), 'review-readonly')
        self.assertIn(sf.LENS_NO_TESTS, by_id['Task lens-5']['task'])
        self.assertNotIn('narrowMcpProfile', by_id['Task w1'])   # a writer keeps its tools
        self.assertNotIn(sf.LENS_NO_TESTS, by_id['Task w1']['task'])

    def test_a_bad_dispatch_check_or_role_profile_config_is_refused(self):
        for key, value in (('dispatchCheck', {'roundCap': 0}), ('dispatchCheck', {'issues': 'x'}),
                           ('roleProfiles', {'lens': ''}), ('roleProfiles', {'reviewer': 'x'})):
            with self.subTest(key=key, value=value):
                path = self.write('cfg.json', json.dumps(dict(self.cfg, **{key: value})))
                with self.assertRaises(sf.ConfigError):
                    sf.load_config(path)


class DaytimeReview(Base):
    """The owner's fast day (12-19): a lens or review item starts only for the nightly audit's open night or with the
    owner's own request; any other is held (not deleted), its parent told once (common/daytime_review.py)."""
    DAYTIME_GATE = True

    def test_a_daytime_lens_is_held_and_a_nightly_or_owner_asked_one_starts(self):
        self.w.prs = {5: green()}
        night = os.path.join(self.tmp, 'nightly')
        self.cfg['nightlyAuditStateDir'] = night
        self.write('nightly/app/state.json', json.dumps({'current': {'night': '2026-11-21', 'state': 'open'}}))
        self.item('lens-5', kind='lens', pr=5)
        self.item('na-app-20261121-g1-a', kind='lens', pr=5)
        self.item('asked-5', kind='lens', pr=5)
        self.write('briefs/asked-5.md', '[owner-asked-review] "please review #5 before it merges" (owner 11-21)\n')
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['asked-5', 'na-app-20261121-g1-a'])
        told = [text for _, _, text in self.w.api.notified]
        self.assertEqual(len(told), 1, told)   # once, not every run
        self.assertIn('not starting lens-5: Daytime PRs merge on green with no review; reviews run in the nightly '
                      'audit', told[0])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'lens-5.json')))   # held, not deleted

    def test_a_replaced_nights_lens_goes_aside_once_covered_and_refusals_reach_a_parent_once(self):
        self.w.prs = {5: green()}
        self.cfg['nightlyAuditStateDir'] = os.path.join(self.tmp, 'nightly')
        group = lambda key, units, items, **x: dict(key=key, units=units, items=items, queued=True, **x)  # noqa: E731
        self.write('nightly/app/nights/2026-11-19.json', json.dumps({'night': '2026-11-19', 'state': 'superseded',
            'groups': [group('g', ['pr5'], ['na-app-20261119-g-a']), group('h', ['pr6'], ['na-app-20261119-h-a']),
                       group('k', ['pr7'], ['na-app-20261119-k-a'])]}))
        self.write('nightly/app/state.json', json.dumps({'units': {}, 'current': {
            'night': '2026-11-21', 'state': 'open',
            'groups': [group('g', ['pr5'], ['na-app-20261121-g-a']),                  # pr5 queued afresh
                       group('k', ['pr7'], ['na-app-20261119-k-a'], kept=True)]}}))   # k kept: it starts
        for iid in ('na-app-20261119-g-a', 'na-app-20261119-h-a', 'na-app-20261119-k-a', 'lens-5', 'lens-6'):
            self.item(iid, kind='lens', pr=5, role='review')
        self.item('na-app-20261119-h-a-fix', pr=5, title='Nightly audit fix app h: fix the lens findings')
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['na-app-20261119-h-a-fix', 'na-app-20261119-k-a'])
        with open(os.path.join(self.tmp, 'retired', 'na-app-20261119-g-a.json')) as f:   # aside, not deleted
            self.assertEqual(json.load(f)['retiredReason'],
                             'night 2026-11-19 was replaced by 2026-11-21, which covers its changes')
        told = [text for _, _, text in self.w.api.notified]   # one message for three; the covered one is no news
        self.assertEqual(len(told), 1, told)
        self.assertTrue(told[0].startswith('[slot filler] not starting 3 items: lens-5, lens-6, na-app-20261119-h-a.'),
                        told[0])
        self.assertIn('night 2026-11-19 was replaced by 2026-11-21, which does not cover pr6', told[0])
        self.assertNotIn('keep it for the night', told[0])
        self.item('lens-7', kind='lens', pr=5, role='review')
        self.run_filler()
        told = [text for _, _, text in self.w.api.notified]   # a later run tells only what is new
        self.assertEqual(len(told), 2, told)
        self.assertTrue(told[1].startswith('[slot filler] not starting lens-7: '), told)


class SlotCounting(Base):
    def test_live_children_count_per_machine_and_settled_ones_do_not(self):
        f = sf.Filler(self.cfg, self.w)
        os.makedirs(os.path.join(self.q, 'started'))
        with open(os.path.join(self.q, 'started', 'lens-a.json'), 'w') as fh:
            json.dump({'id': 'lens-a', 'kind': 'lens', 'taskId': 't-lens'}, fh)
        with open(os.path.join(self.q, 'started', 'w-a.json'), 'w') as fh:
            json.dump({'id': 'w-a', 'kind': 'writer', 'taskId': 't-writer'}, fh)
        counts = f.count([
            {'taskId': 't-lens', 'status': 'running', 'live': True, 'environmentId': None},
            {'taskId': 't-writer', 'status': 'waiting', 'live': True, 'environmentId': None},
            {'taskId': 't-other', 'status': 'running', 'live': True, 'environmentId': 'env-north'},  # not ours
            {'taskId': 't-done', 'status': 'completed', 'live': False, 'environmentId': None},
            {'taskId': 't-gone', 'status': 'running', 'live': True, 'environmentId': 'env-unlinked'},
        ])
        self.assertEqual(counts['local'], {'agents': 2, 'writers': 1})
        self.assertEqual(counts['north'], {'agents': 1, 'writers': 1})   # unknown kind counts as a writer
        self.assertEqual(counts[None], {'agents': 1, 'writers': 1})      # an environment no machine names

    def test_a_child_woken_by_a_message_keeps_the_kind_of_its_newest_start(self):
        """#2685: the message starts a new task in the same thread; no record of the thread: a writer, as before."""
        f = sf.Filler(self.cfg, self.w)
        os.makedirs(os.path.join(self.q, 'started'))
        for name, rec in (('b', {'kind': 'lens', 'taskId': 't2', 'childThreadId': 'th', 'startedAt': '2026-12-02T00:00:00Z'}),
                          ('a', {'kind': 'writer', 'taskId': 't1', 'childThreadId': 'th', 'startedAt': '2026-12-01T00:00:00Z'}),
                          ('old', {'kind': 'lens', 'taskId': 't0', 'childThreadId': None})):
            with open(os.path.join(self.q, 'started', name + '.json'), 'w') as fh:
                json.dump(dict(rec, id=name), fh)
        live = {'status': 'running', 'live': True, 'environmentId': None}
        self.assertEqual(f.count([dict(live, taskId='sent', childThreadId='th')])['local'], {'agents': 1, 'writers': 0})
        self.assertEqual(f.count([dict(live, taskId='x', childThreadId='other'), dict(live, taskId='y')])['local'],
                         {'agents': 2, 'writers': 2})

    def test_children_already_running_take_their_slots(self):
        self.w.api.live = [{'taskId': f'x{i}', 'status': 'running', 'live': True, 'environmentId': None}
                           for i in range(3)]
        self.item('w1')
        self.cfg['machines']['north']['maxAgents'] = 0
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('waiting w1: no machine has room (local full (3/3 agents)' in l for l in self.log_lines()))


class Caps(Base):
    def test_an_account_window_opens_to_its_limit_then_the_next_priority_gets_the_freed_place(self):
        self.cfg['maxAgentsPerAccount'] = {'claudeAgent': 2}
        self.meter('claudeAgent', 0)
        self.meter('claude-north', 0)
        for i in range(4):
            self.item(f'w{i}', priority=i, machines=['north' if i == 3 else 'local'])
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w2', 'w3'])
        self.assertTrue(any('waiting for a place on account claudeAgent (2/2 agents)' in l for l in self.log_lines()))
        self.w.api.live[0].update(live=False, status='completed')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w2', 'w3'])

    def test_a_manual_child_of_another_project_uses_a_place_even_on_an_older_server(self):
        self.cfg['parents'] = [{'id': 'thread-other', 'repo': 'example/other'}]
        self.w.api.own['thread-other'] = [{'taskId': 'manual', 'live': True, 'environmentId': 'env-north',
                                          'providerInstanceId': 'claudeAgent'}]
        self.cfg['maxAgentsPerAccount'] = {'claudeAgent': 1}
        self.item('next', machines=['local'])
        self.run_filler()
        self.assertFalse(self.w.api.starts)
        del self.cfg['maxAgentsPerAccount']
        self.run_filler()
        self.assertEqual(self.started_ids(), ['next'])

    def test_an_unclear_answer_reserves_the_account_across_machines_and_runs(self):
        self.cfg['maxAgentsPerAccount'] = {'claudeAgent': 1}
        self.w.api.refuse_next = [('orchestration_error', 'no answer')]
        self.item('first', priority=2, machines=['north'])
        self.item('next', machines=['local'])
        self.run_filler()
        self.run_filler()
        self.assertEqual([b['task']['title'] for b in self.w.api.starts], ['Task first'])
        self.w.now = lambda: NOW + datetime.timedelta(minutes=2)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['first'])
        self.assertEqual(len({b['requestId'] for b in self.w.api.starts}), 1)

    def test_starts_by_priority_until_every_machine_is_full(self):
        for i, p in enumerate((5, 9, 1, 7)):
            self.item(f'w{i}', priority=p, mtime=1000 + i)
        self.item('l0', kind='lens', priority=0, mtime=1000)
        self.item('l1', kind='lens', priority=0, mtime=1001)
        self.run_filler()
        starts = [(b['task']['title'], b['task']['target'].get('environmentId')) for b in self.w.api.starts]
        # local: 2 writers (9, 7) + 1 lens; north: 1 writer (5) + 1 lens; the writer with priority 1 waits
        self.assertEqual(starts, [('Task w1', None), ('Task w3', None), ('Task w0', 'env-north'),
                                  ('Task l0', None), ('Task l1', 'env-north')])
        self.assertEqual(sorted(self.started_ids()), ['l0', 'l1', 'w0', 'w1', 'w3'])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w2.json')))
        self.assertEqual(len(self.w.api.starts), 5)
        self.assertTrue(any(l.endswith('waiting w2: no machine has room (local has no writer slot (2/2 writers); '
                                       'north has no writer slot (1/1 writers))') for l in self.log_lines()))

    def test_a_start_and_its_retries_have_no_message_for_the_parent(self):
        self.item('w1', machines=['north'])
        self.w.api.refuse_next = [('orchestration_error', 'Unable to record the delegated task.')]
        for minutes in (0, 2):
            self.w.now = lambda m=minutes: NOW + datetime.timedelta(minutes=m)
            self.run_filler()
        self.assertEqual([b.get('wake') for b in self.w.api.starts], [None, None])
        self.assertEqual(self.w.api.notified, [])
        self.assertTrue(any('started w1 on north' in l for l in self.log_lines()), self.log_lines())

    def test_the_run_cap_holds_writer_starts_while_the_repository_started_enough_hosted_jobs(self):
        # #1858, #2438: the hosted jobs of every workflow of the item's repository; a lens pushes nothing and never
        # waits for it
        def ago(minutes):
            return sf.iso(NOW - datetime.timedelta(minutes=minutes))
        for runs, cap, started, why in (
                ([], None, ['l1', 'w1', 'w2'], None),         # an empty runs list is full room
                ([ago(1)] * 71 + [ago(30)] * 100, None, ['l1', 'w1'],   # w1 takes 10 of the 9 left
                 'the writers started in the last 10 minutes take the room example/app has left'),
                ([ago(9)] * 80, None, ['l1'], 'example/app started 80 or more hosted jobs in the last 10 minutes'),
                ([ago(30)] * 320 + [ago(61)] * 9, None, ['l1'],
                 'example/app started 320 or more hosted jobs in the last hour'),
                ([ago(1)] * 5, {'maxHostedJobsPer10Minutes': 5}, ['l1'],
                 'example/app started 5 or more hosted jobs in the last 10 minutes')):
            with self.subTest(runs=len(runs), cap=cap):
                self.setUp()
                self.w.runs = runs
                if cap:
                    self.cfg['runCap'] = cap
                self.item('w1', priority=2)
                self.item('w2', priority=1)
                self.item('l1', kind='lens')
                self.run_filler()
                self.assertEqual(sorted(self.started_ids()), started)
                held = [l for l in self.log_lines() if 'waiting w2' in l]
                if why:
                    self.assertTrue(held and held[-1].endswith('waiting w2: the run cap holds writer starts: ' + why),
                                    held)
                else:
                    self.assertEqual(held, [])
                counts = [c for c in self.w.gh_calls if '/actions/runs?' in c[1] and c[1].endswith('&page=1')]
                self.assertEqual(len(counts), 1)          # one count a pass, only once a writer is ready
                self.assertTrue(counts[0][1].startswith('repos/example/app/actions/runs?'))

    def test_an_app_counts_only_its_repositories_and_never_falls_back_to_the_users_budget(self):
        self.cfg['hostedJobsGhAs'] = ['Example/App']
        self.cfg['runCap'] = {'maxHostedJobsPer10Minutes': 1}
        cfg = sf.load_config(self.write('cfg.json', json.dumps(self.cfg)))
        app_world = FakeWorld()
        app_world.runs = self.w.runs = [sf.iso(NOW)]
        calls = []

        def app(argv, **kwargs):
            calls.append(argv)
            if len(calls) == 2:    # interrupted between the list and the jobs
                return subprocess.CompletedProcess(argv, 1, '', 'HTTP 403')
            result = app_world.gh(argv[4:])
            return subprocess.CompletedProcess(argv, 0, json.dumps(result), '')

        with patch.object(sf.subprocess, 'run', side_effect=app):
            self.assertIn('HTTP 403', sf.Filler(cfg, self.w).run_room('example/app'))
            self.assertEqual(sf.Filler(cfg, self.w).run_room('example/app')[:3], [0, 1, 1])
            self.assertEqual(self.w.gh_calls, [])
            self.assertEqual(len(calls), 4)
            for cmd in calls:
                self.assertEqual(cmd[:5], ['/usr/local/bin/gh-as', '--repo', 'example/app', 'gh', 'api'])
                self.assertTrue(cmd[5].startswith('repos/example/app/actions/runs'))
            self.assertEqual(sf.Filler(cfg, self.w).run_room('other/repo')[:3], [0, 1, 1])
            self.assertEqual(len(self.w.gh_calls), 2)

    def test_the_run_cap_reads_independent_jobs_together_and_waits_for_both_before_starting(self):
        self.cfg['runCap'] = {'maxHostedJobsPer10Minutes': 2}
        self.w.runs = [sf.iso(NOW)] * 2
        self.item('w1')
        gh = self.w.gh
        both = threading.Barrier(2)

        def read(args):
            if '/jobs?' in args[1]:
                both.wait(timeout=3)   # a serial reader cannot finish the count
            return gh(args)

        self.w.gh = read
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('started 2 or more hosted jobs' in line for line in self.log_lines()), self.log_lines())

    def test_a_bundle_writer_neither_waits_for_nor_reserves_hosted_jobs(self):
        self.busy(0)
        self.item('push', priority=2)
        self.item('bundle', delivery='bundle')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['bundle'])
        self.assertNotIn('past', sf.read_json(os.path.join(self.state, 'run-cap.json')))
        self.cfg['runCap'] = {'maxHostedJobsPer10Minutes': 81}
        self.run_filler()
        self.assertEqual(self.started_ids(), ['bundle', 'push'])

    def test_a_10_minute_cap_above_30_holds_writer_starts(self):
        # 30 is GitHub's page size when per_page is not a number: the cap needs the full page of 100 (#1858)
        self.cfg['runCap'] = {'maxHostedJobsPer10Minutes': 40}
        self.w.runs = [sf.iso(NOW - datetime.timedelta(minutes=1))] * 52
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.started_ids(), [])

    def test_the_run_cap_counts_the_writers_started_in_the_last_10_minutes(self):
        # they push minutes later: a pass 15 s after the last one gets no fresh room (#1858)
        def count():
            return len([c for c in self.w.gh_calls if '/actions/runs?' in c[1]])
        self.cfg['runCap'] = {'maxHostedJobsPer10Minutes': 10}
        self.item('w1', priority=1)
        self.item('w2')
        self.run_filler()
        self.w.now = lambda: NOW + datetime.timedelta(minutes=9)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.w.now = lambda: NOW + datetime.timedelta(minutes=11)
        self.run_filler()
        self.assertEqual((self.started_ids(), count()), (['w1', 'w2'], 3))
        self.cfg['machines'] = {'local': dict(self.cfg['machines']['local'], maxWriters=0)}
        self.item('w3')
        self.run_filler()
        self.assertEqual(count(), 3)                      # no machine has a writer slot: GitHub is not asked

    def busy(self, minutes, runs=80):
        """The clock at NOW + minutes, with the 10-minute cap reached then."""
        now = NOW + datetime.timedelta(minutes=minutes)
        self.w.now = lambda: now
        self.w.runs = [sf.iso(now - datetime.timedelta(minutes=1))] * runs

    def held(self):
        path = os.path.join(self.state, 'run-cap.json')
        return sf.read_json(path).get('held', {}) if os.path.exists(path) else {}

    def status(self):
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        return out.getvalue()

    def test_a_writer_held_for_the_longest_hold_starts_anyway_one_every_5_minutes_the_oldest_first(self):
        self.cfg['machines']['local'].update(maxAgents=9, maxWriters=9)
        self.busy(0)
        self.item('w1')
        self.run_filler()
        self.busy(1)
        self.item('w2', priority=5)                       # a higher priority, held later
        self.item('w3', folder=os.path.join(self.tmp, 'backlog'))
        self.run_filler()
        self.assertEqual(self.held(), {'w1': '2026-11-21T12:00:00Z', 'w2': '2026-11-21T12:01:00Z',
                                       'w3': '2026-11-21T12:01:00Z'})
        self.busy(29)
        before = self.snapshot()
        self.run_filler()
        cache = os.path.join(self.state, sf.hosted_jobs.cache_name('example/app'))   # the count's own cache moves
        self.assertEqual((self.started_ids(), {p: v for p, v in self.snapshot().items() if p != cache}),
                         ([], {p: v for p, v in before.items() if p != cache}))     # still held: nothing else written
        self.assertIn('run cap: holds 3 writer(s) (last run), the oldest w1 for 29 minutes; after 30 minutes one '
                      'every 5 minutes starts anyway', self.status())
        self.busy(31)                                     # all three are due, the longest held goes first
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        # each busy() pass's runs stay counted for the hour (finished runs come from the count's cache)
        self.assertTrue(any('start of w1 sent although the run cap is reached (example/app: 160 hosted jobs in the last '
                            '10 minutes, at most 80; 320 in the last hour, at most 320; 0 writers started in the last '
                            '10 minutes, 10 jobs each): it was held 31 minutes' in l for l in self.log_lines()),
                        [l for l in self.log_lines() if 'start of w1' in l])
        self.assertEqual(sorted(self.held()), ['w2', 'w3'])
        self.assertIn('run cap: last start sent although the cap was reached: w1 at 2026-11-21T12:31:00Z\n',
                      self.status())
        self.busy(35)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])      # 4 minutes after the last one
        self.busy(36)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w2'])
        self.busy(41)
        self.run_filler()
        self.assertEqual((self.started_ids(), self.held()), (['w1', 'w2', 'w3'], {}))
        self.assertNotIn('run cap: holds', self.status())

    def test_the_writer_held_longest_goes_before_a_higher_priority(self):
        self.cfg['runCap'] = {'maxHoldMinutes': 5}
        for m, iid, priority in ((0, 'w1', 0), (1, 'w2', 9)):
            self.busy(m)
            self.item(iid, priority=priority)
            self.run_filler()
        self.busy(7)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])

    def test_a_hold_ends_when_there_is_room_or_the_item_is_gone(self):
        self.busy(0)
        self.item('w1')
        path = self.item('w2')
        self.run_filler()
        self.assertEqual(sorted(self.held()), ['w1', 'w2'])
        os.unlink(path)
        self.busy(11, runs=0)                             # room, but T3 refuses the start: no longer held by the cap
        self.w.api.refuse = {None: ('usage_pacing_hold', 'wait'), 'env-north': ('usage_pacing_hold', 'wait')}
        self.run_filler()
        self.assertEqual((self.started_ids(), self.held()), ([], {}))

    def test_an_unknown_hold_start_is_a_hold_that_starts_now(self):
        for broken in ('', '[]', '{"held": ["w1"]}', '{"held": {"w1": null}}', '{"held": {"w1": "2026-11-21"}}',
                       '{"held": {"w1": "2027-01-01T00:00:00Z"}, "past": 5}'):
            with self.subTest(broken=broken):
                self.setUp()
                self.busy(20)
                self.write('state/run-cap.json', broken)
                self.item('w1')
                self.run_filler()
                self.assertEqual((self.started_ids(), self.held()), ([], {'w1': '2026-11-21T12:20:00Z'}))
                self.busy(50)
                self.run_filler()
                self.assertEqual(self.started_ids(), ['w1'])

    def test_a_failed_count_holds_writers_but_the_longest_held_still_goes(self):
        # #2438: a count that keeps failing neither holds writers for good nor opens the cap
        self.w.runs_down = True
        self.item('w1', mtime=1000)
        self.item('w2', mtime=1001)
        self.run_filler()
        self.busy(29)
        self.run_filler()
        self.assertEqual((self.started_ids(), sorted(self.held())), ([], ['w1', 'w2']))
        self.busy(31)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])     # one, the others wait: the cap is not open
        self.assertTrue(any("start of w1 sent although its repository's hosted jobs could not be counted" in l
                            for l in self.log_lines()), self.log_lines())
        self.busy(36)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w2'])

    def test_an_uncertain_push_reserves_fallback_room_but_a_bundle_does_not(self):
        self.cfg['runCap'] = {'maxHostedJobsPer10Minutes': 20}
        self.assertEqual(sf.Filler(self.cfg, self.w).run_room('example/app')[0], 20)
        self.w.runs_down = True
        self.busy(3)
        for delivery in ('bundle', 'push'):
            self.write(f'state/inflight/{delivery}.json', json.dumps({'item': {'kind': 'writer', 'delivery': delivery}}))
        filler = sf.Filler(self.cfg, self.w)
        self.assertEqual(filler.run_room('example/app')[0], 10)
        self.busy(5)
        self.assertIn('could not count', filler.run_room('example/app'))

    def test_a_failed_refresh_reserves_starts_across_passes_and_expires_at_the_original_deadline(self):
        self.cfg['runCap'] = {'maxHostedJobsPerHour': 29}
        self.w.runs = [sf.iso(NOW - datetime.timedelta(minutes=20))] * 5
        self.item('w1')
        self.run_filler()    # complete count, then one start
        self.w.runs_down = True
        self.item('w2', priority=2)
        self.item('w3', priority=1)
        self.busy(3)
        self.run_filler()    # room for 14 more jobs, only one whole writer
        self.assertEqual(sorted(self.started_ids()), ['w1', 'w2'])
        self.assertIn('using the last complete count until 2026-11-21T12:05:00Z', self.status())
        self.busy(4)
        self.run_filler()    # the previous pass's start still counts
        self.assertEqual(sorted(self.started_ids()), ['w1', 'w2'])
        self.cfg['runCap'] = {'maxHostedJobsPerHour': 100}
        self.busy(5)
        self.run_filler()    # the old count would have room, but expired
        self.assertEqual(sorted(self.started_ids()), ['w1', 'w2'])
        self.assertEqual(len([l for l in self.log_lines() if 'could not count its hosted jobs' in l]), 2)
        self.w.runs_down = False
        self.busy(6, runs=0)
        self.run_filler()
        self.assertEqual(sorted(self.started_ids()), ['w1', 'w2', 'w3'])

    def test_a_failed_run_count_holds_writer_starts(self):
        self.w.runs_down = True
        self.item('w1')
        self.item('w2')
        self.item('l1', kind='lens')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])
        holds = [l for l in self.log_lines() if 'could not count its hosted jobs' in l]
        self.assertEqual(len(holds), 1)
        self.assertIn('example/app: could not count its hosted jobs (runs of example/app: gh: HTTP 502); '
                      'no complete count under 5 minutes old', holds[0])
        before = self.log_lines()
        self.w.runs_down = 'gh: HTTP 403\n(request id 7F:21)'    # another error text: the same hold, not logged again
        self.run_filler()
        self.assertEqual(self.log_lines(), before)
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('run cap: example/app: could not count its hosted jobs (runs of example/app: gh: HTTP 403 (request '
                      'id 7F:21)): writers wait\n', out.getvalue())

    def test_the_start_asks_for_the_model_effort_parent_and_machine(self):
        self.item('w1', machines=['north'], role='worker', isolation='worktree')
        self.run_filler()
        b = self.w.api.starts[0]
        self.assertEqual(b['parentThreadId'], 'thread-orch')
        self.assertEqual(b['task']['target'], {'providerInstanceId': 'claudeAgent', 'model': 'claude-opus-5-5',
                                               'options': [{'id': 'effort', 'value': 'high'}],
                                               'environmentId': 'env-north'})
        self.assertIn('Brief for w1.', b['task']['task'])   # another machine: the brief goes inline
        self.assertIn('at most five short lines', b['task']['task'])
        self.assertEqual((b['task']['role'], b['task']['isolation']), ('worker', 'worktree'))
        rec = json.load(open(os.path.join(self.q, 'started', 'w1.json')))
        self.assertEqual((rec['taskId'], rec['machine']), ('task-1', 'north'))
        self.assertFalse(os.path.exists(os.path.join(self.q, 'w1.json')))

    def test_the_start_names_the_items_issue_or_pr_for_the_pacing_gate(self):
        # fork issue #1638: T3's pacing gate reads that issue's labels; nothing is guessed from the brief.
        self.w.prs[41] = green()        # its files are readable: no workflow change, so any machine may take it
        self.item('w1', issue=1638, pr=41)
        self.item('w2', pr=41)
        self.item('w3', issue='1638')        # not a number, and no pr: nothing sent
        self.run_filler()
        sent = {b['task']['title']: b.get('issue') for b in self.w.api.starts}
        self.assertEqual(sent, {'Task w1': 1638, 'Task w2': 41, 'Task w3': None})

    def test_a_local_start_names_the_brief_and_a_long_inline_brief_is_refused(self):
        self.item('w1', machines=['local'])
        self.item('w2', machines=['north'])
        with open(os.path.join(self.tmp, 'briefs', 'w2.md'), 'w') as fh:
            fh.write('x' * (sf.MAX_INLINE + 1))
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        task = self.w.api.starts[0]['task']['task']
        self.assertIn(f'Read {os.path.join(self.tmp, "briefs", "w1.md")} fully', task)
        self.assertNotIn('Brief for w1.', task)
        self.assertTrue(any('refused w2 on north: brief' in l and 'is over 100000 characters' in l
                            for l in self.log_lines()))
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w2.json')))

    def test_writer_capacity_command_and_the_read_only_memory_rule(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.w.capacity[('cap', '3072')] = (1, 'available=2000MB swapfree=900MB\nNOT OK\n')
        self.w.capacity[('cap',)] = (1, 'reservations: none\navailable=1500MB swapfree=1100MB load=9\nNOT OK\n')
        self.item('w1')
        self.item('l1', kind='lens')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])   # rc 1, but available and swapfree >= 1024 MB
        self.assertTrue(any('local capacity NOT OK (cap 3072)' in l for l in self.log_lines()))
        self.w.capacity[('cap',)] = (0, 'available=900MB swapfree=3000MB\nOK\n')
        self.item('l2', kind='lens')
        self.run_filler()
        self.assertTrue(any('local low on memory (available=900MB' in l for l in self.log_lines()))
        self.assertEqual(self.started_ids(), ['l1'])

    def test_a_server_refusal_is_logged_once_and_the_item_kept(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.w.api.refuse['env-north'] = ('slots_full', 'north has no free slot')
        self.item('w1')
        self.run_filler()
        self.run_filler()
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        self.assertEqual(sum('refused w1 on north: slots_full' in l for l in self.log_lines()), 1)
        self.assertFalse(any('fix or remove' in line for line in self.log_lines()))
        self.assertTrue(any('retry on the next pass' in line for line in self.log_lines()))
        del self.w.api.refuse['env-north']
        self.run_filler()  # still inside the usual one-minute backoff
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(len(self.w.api.starts), 3)
        self.assertEqual(len({b['requestId'] for b in self.w.api.starts}), 1)

    def test_refusals_back_off_doubling_under_one_request_id(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.w.api.refuse['env-north'] = ('provider_unavailable', 'north is offline')
        self.item('w1')
        at = lambda s: (lambda: NOW + datetime.timedelta(seconds=s))
        for t in (0, 30, 61, 120, 181):
            self.w.now = at(t)
            self.run_filler()
        # tries at 0 s, 61 s (after 60 s) and 181 s (after 120 s); none between
        self.assertEqual(len(self.w.api.starts), 3)
        self.assertEqual(len({b['requestId'] for b in self.w.api.starts}), 1)
        req = json.load(open(os.path.join(self.state, 'requests', 'w1.json')))['machines']['north']
        self.assertEqual((req['refusals'], req['lastCode']), (3, 'provider_unavailable'))
        self.assertTrue(any('north backing off after 1 refusal(s) (last: provider_unavailable) until '
                            '2026-11-21T12:01:00Z' in l for l in self.log_lines()))
        self.w.api.refuse.clear()
        self.w.now = at(181 + 240)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertFalse(os.path.exists(os.path.join(self.state, 'requests', 'w1.json')))

    def test_a_request_id_refused_for_good_is_replaced(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.w.api.refuse_next = [('request_rejected', 'refused at its dispatch')]
        self.item('w1')
        self.run_filler()
        self.w.now = lambda: NOW + datetime.timedelta(minutes=1)
        self.run_filler()
        ids = [b['requestId'] for b in self.w.api.starts]
        self.assertEqual(len(ids), 2)
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual(self.started_ids(), ['w1'])

    def test_an_offline_machine_does_not_hold_back_a_free_one(self):
        # north keeps refusing; local is full until 2 minutes in, then has room: the item starts there at once
        self.w.api.refuse['env-north'] = ('provider_unavailable', 'north is offline')
        self.w.api.live = [{'taskId': f'old-{i}', 'status': 'running', 'live': True, 'environmentId': None}
                           for i in range(3)]
        self.item('w1', kind='other')
        for s in (0, 60):
            self.w.now = lambda s=s: NOW + datetime.timedelta(seconds=s)
            self.run_filler()
        self.w.api.live = []
        self.w.now = lambda: NOW + datetime.timedelta(seconds=120)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])

    def test_two_refusals_in_one_run_count_once_per_machine(self):
        self.w.api.refuse['env-north'] = ('usage_pacing_hold', 'paced')
        self.w.api.refuse[None] = ('usage_pacing_hold', 'paced')
        self.item('w1', kind='other')
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 2)
        self.w.now = lambda: NOW + datetime.timedelta(seconds=60)      # one refusal each: 60 s, both asked again
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 4)

    def test_a_wait_set_far_ahead_is_capped(self):
        # a refusal while the clock ran a year ahead, then the clock is set right: the wait is at most 15 minutes
        self.cfg['machines']['north']['maxAgents'] = 0
        self.item('w1')
        ahead = (NOW + datetime.timedelta(days=365)).timestamp()
        wait = {'refusals': 1, 'lastCode': 'usage_pacing_hold', 'nextAt': ahead}
        self.write('state/requests/w1.json', json.dumps(dict(wait, requestId='w1:1', machines={'local': wait})))
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.w.now = lambda: NOW + datetime.timedelta(minutes=15, seconds=1)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])

    def test_a_request_id_refused_for_good_keeps_its_backoff(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.w.api.refuse_next = [('provider_unavailable', 'offline'), ('provider_unavailable', 'offline'),
                                  ('request_rejected', 'refused at its dispatch')]
        self.item('w1')
        for s in (0, 60, 180):
            self.w.now = lambda s=s: NOW + datetime.timedelta(seconds=s)
            self.run_filler()
        req = json.load(open(os.path.join(self.state, 'requests', 'w1.json')))
        self.assertEqual(req['machines']['local']['refusals'], 3)          # the third wait: 4 minutes
        self.assertNotEqual(req['requestId'], self.w.api.starts[0]['requestId'])

    def test_each_item_starts_under_its_own_parent_and_a_settled_or_gone_one_stops_only_its_items(self):
        # item id -> (its parent fields, the parent its start names or None: kept, its log line). One pool of slots.
        rows = {
            'mine': ({'parentThreadId': 'thread-reviews'}, 'thread-reviews', 'started mine'),
            'plain': ({}, 'thread-orch', 'started plain'),                       # no field: the config's
            'stray': ({'parentThreadId': 'thread-x'}, None,
                      'refused stray.json: its parent thread thread-x is not in the config\'s "parents" list'),
            'held': ({'parentThreadId': 'thread-ops'}, None,
                     'waiting held: its parent thread thread-ops was settled (source unknown)'),
            'lost': ({'parentThreadId': 'thread-old'}, None, 'waiting lost: its parent thread thread-old is gone'),
            'far': ({'parentThreadId': 'thread-reviews', 'parentEnvironmentId': 'env-north'}, None,
                    'refused far.json: its parent thread lives on environment env-north'),
            'blank': ({'parentThreadId': ' '}, None, 'refused blank.json: "parentThreadId" must be a thread id'),
        }
        self.cfg['parents'] = [{'id': t, 'name': t[7:]} for t in ('thread-reviews', 'thread-ops', 'thread-old')]
        self.w.api.own = {'thread-reviews': [], 'thread-ops': []}
        self.w.api.settled_ids, self.w.api.gone = {'thread-ops'}, {'thread-old'}
        for iid, (fields, _, _) in rows.items():
            self.item(iid, **fields)
        self.assertEqual(self.run_filler(), 0)
        for iid, (_, parent, line) in rows.items():
            with self.subTest(iid):
                asked = [b['parentThreadId'] for b in self.w.api.starts if b['task']['title'] == f'Task {iid}']
                self.assertEqual(asked, [parent] if parent else [])
                self.assertEqual(os.path.exists(os.path.join(self.q, iid + '.json')), parent is None)
                self.assertTrue(any(line in l for l in self.log_lines()), line)
        with open(os.path.join(self.q, 'started', 'mine.json')) as f:
            self.assertEqual(json.load(f)['parentThreadId'], 'thread-reviews')
        self.assertEqual(len(self.w.api.own['thread-reviews']), 1)   # its child, counted in the shared pool
        # The config's parent settled: only items that fall back to it wait; another parent's start goes on.
        self.w.api.settled_ids.add('thread-orch')
        self.item('plain2')
        self.item('mine2', parentThreadId='thread-reviews')
        self.assertEqual(self.run_filler(), 0)
        self.assertIn('mine2', self.started_ids())
        self.assertNotIn('plain2', self.started_ids())
        self.assertTrue(any('waiting plain2: its parent thread thread-orch was settled (source unknown)' in l
                            for l in self.log_lines()))
        # thread-reviews archived and off the list: known only from started/, its two live writers still hold the
        # writer slots (with plain's, all three) until T3 shows them ended.
        self.w.api.settled_ids.discard('thread-orch')
        self.w.api.gone.add('thread-reviews')
        self.cfg['parents'] = [p for p in self.cfg['parents'] if p['id'] != 'thread-reviews']
        for done in ('far', 'plain2'):
            os.remove(os.path.join(self.q, done + '.json'))
        self.item('late')
        self.assertEqual(self.run_filler(), 0)
        self.assertNotIn('late', self.started_ids())
        for c in self.w.api.own['thread-reviews']:
            c.update(status='completed', live=False)
        self.assertEqual(self.run_filler(), 0)
        self.assertIn('late', self.started_ids())

    def test_closed_lead_alert_retries_then_names_all_held_jobs_once(self):
        for iid in ('first', 'second'):
            self.item(iid, parentThreadId='lead')
        self.w.api.own = {'lead': []}
        children = self.w.api.children

        def listed(parent):
            if parent == 'lead':
                return {'parentSettled': True, 'parentSettlement': 'explicit', 'children': []}
            return children(parent)

        self.w.api.children = listed
        self.w.api.notify_refuse = 'slots_full'
        self.run_filler()
        self.assertEqual(self.w.api.notified, [])
        self.w.api.notify_refuse = None
        self.run_filler()
        self.w.now = lambda: NOW + datetime.timedelta(hours=1)
        self.run_filler()
        [(to, _, text)] = self.w.api.notified
        self.assertEqual(to, 'thread-orch')
        self.assertIn('first, second', text)
        self.assertIn('lead was explicitly settled', text)
        self.assertEqual(self.w.api.starts, [])

        self.w.api.children = lambda parent: (dict(children(parent), parentSettlement='automatic-delegate')
                                             if parent == 'lead' else children(parent))
        self.run_filler()
        self.assertEqual(self.started_ids(), ['first', 'second'])

    def test_status_for_one_parent_lists_only_its_items_with_why_each_waits(self):
        self.cfg['parents'] = [{'id': 'thread-sub'}]
        self.w.api.own = {'thread-sub': []}
        self.item('mine-runs', priority=9, parentThreadId='thread-sub')
        self.item('mine-text', parentThreadId='thread-sub', waitsFor='after #12')
        self.item('mine-later', folder=os.path.join(self.tmp, 'backlog'), parentThreadId='thread-sub',
                  waitsFor='#13 merged')
        self.item('theirs', waitsFor='after #14')
        self.item('theirs-runs')
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['mine-runs', 'theirs-runs'])
        self.item('mine-held', folder=os.path.join(self.q, 'held'), parentThreadId='thread-sub')
        self.item('theirs-held', folder=os.path.join(self.q, 'held'))
        for iid, parent in (('mine-sent', 'thread-sub'), ('theirs-sent', 'thread-orch')):
            sf.write_json(os.path.join(self.state, 'inflight', iid + '.json'),
                          {'machine': 'north', 'requestId': 'r-' + iid, 'parentThreadId': parent, 'item': {'id': iid}})
        before = self.snapshot()

        def text():
            out = io.StringIO()
            self.assertEqual(sf.parent_status(self.cfg, 'thread-sub', self.w, out), 0)
            return out.getvalue()

        free = ('"waitsFor" is free text ({!r}): the filler cannot check it, so the item never starts; put the '
                'condition in readyWhen/waitsFor as data: [{{"type":"pr-merged","pr":<n>}}, ...]; kept')
        self.assertEqual(text().splitlines(), [
            'starting mine-sent on north: the start is sent, with no clear answer yet',
            'queued mine-text: refused mine-text.json: ' + free.format('after #12'),
            'backlog mine-later: refused backlog/mine-later.json: ' + free.format('#13 merged'),
            'held mine-held: outside the focus',
            'started mine-runs: task task-1 on local (running)',
        ])
        self.w.api.down = True
        self.assertIn('started: unread (T3: GET /api/fork/delegate: connection refused)', text())
        self.assertEqual(self.snapshot(), before)          # read-only
        self.assertEqual(sf.parent_status(self.cfg, 'thread-none', self.w, io.StringIO()), 0)
        out = io.StringIO()
        sf.parent_status(self.cfg, 'thread-none', self.w, out)
        self.assertEqual(out.getvalue(), 'nothing queued, held or started for this thread\n')

    def test_the_token_file_must_be_private(self):
        path = self.write('token', 'secret-token-value\n')
        api = sf.Api({'server': {'tokenFile': path}})
        os.chmod(path, 0o644)
        with self.assertRaises(sf.ApiError) as e:
            api._token()
        self.assertIn('can be read by group or others (mode 644); run chmod 600', str(e.exception))
        self.assertNotIn('secret-token-value', str(e.exception))
        os.chmod(path, 0o600)
        self.assertEqual(api._token(), 'secret-token-value')

    def test_a_parent_gone_at_its_start_keeps_its_items_and_the_others_start(self):
        self.w.api.refuse_next = [('parent_missing', 'no such thread')]
        self.w.api.own = {'thread-reviews': []}
        self.item('w1', priority=3)
        self.item('w2', priority=2)
        self.item('w3', priority=1, parentThreadId='thread-reviews')
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual([b['task']['title'] for b in self.w.api.starts], ['Task w1', 'Task w3'])   # w2 not asked
        self.assertEqual(self.started_ids(), ['w3'])
        self.assertTrue(any('waiting w2: its parent thread thread-orch is gone' in l for l in self.log_lines()))


class Usage(Base):
    def test_codex_uses_the_machines_mapped_instance_and_keeps_it_after_a_stop(self):
        self.meter('claudeAgent', 100)
        self.meter('claude-north', 100)
        self.item('legacy', machines=['local'])
        self.item('codex-item', machines=['local', 'north'], provider='codex', model='test-model', effort='xhigh')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])           # no Codex mapping, and Claude is full

        remote_hold = self.write('remote-hold', '')
        remote_check = self.write('remote-usage.py', (
            'import json, sys\n'
            'from pathlib import Path\n'
            'request = json.load(sys.stdin)\n'
            'assert request["instanceId"] in ("codex_north", "codex_replacement")\n'
            'print(json.dumps({"hold": Path(sys.argv[1]).read_text() or None}))\n'
        ))
        self.cfg['usage']['remoteCodexUsage'] = {'env-north': [sys.executable, '-I', remote_check, remote_hold]}
        self.cfg['machines']['north']['providers'] = {'codex': 'codex_north'}
        self.w.api.refuse_next = [('orchestration_error', 'stopped answering')]
        self.run_filler()
        self.cfg['machines']['north']['providers']['codex'] = 'codex_replacement'
        self.write('remote-hold', 'usage limit')
        self.w.now = lambda: NOW + datetime.timedelta(minutes=2)
        self.run_filler()                                      # the held launch has no known task yet
        before = self.snapshot()
        self.run_filler()
        with self.subTest(state='still held'):
            self.assertEqual(self.snapshot(), before)           # no repeat log or notes rewrite
        rid = self.w.api.starts[0]['requestId']
        self.w.api.by_request[rid] = 'task-1'                   # the linked task becomes visible
        self.run_filler()
        self.assertEqual([b.get('lookupOnly', False) for b in self.w.api.starts], [False, True, True, True])
        self.assertEqual({b['requestId'] for b in self.w.api.starts}, {rid})
        targets = [b['task']['target'] for b in self.w.api.starts]
        self.assertEqual(targets, [{
            'providerInstanceId': 'codex_north', 'environmentId': 'env-north',
            'model': 'test-model', 'options': [{'id': 'reasoningEffort', 'value': 'xhigh'}],
        }] * 4)
        self.assertEqual(len(self.w.api.by_request), 1)
        self.assertEqual(self.started_ids(), ['codex-item'])

    def codex_cache(self, home, instance, used, age_min=5, workspace='ws-1', email='dev@example.com', **limits):
        """One machine's T3 cache file of a Codex instance, below `home`/caches."""
        checked = (NOW - datetime.timedelta(minutes=age_min)).isoformat()
        week = {'id': 'primary', 'kind': 'weekly', 'label': 'Weekly', 'usedPercent': used,
                'windowDurationMins': 10080, 'resetsAt': '2026-11-27T12:00:00Z'}
        self.write(f'{home}/caches/{instance}.json', json.dumps({
            'driver': 'codex', 'auth': {'status': 'authenticated', 'email': email, 'workspaceId': workspace},
            'usageLimits': {'checkedAt': checked, 'windows': [week], **limits}}))

    def codex_reader(self, home, *drop):
        """The reader command of the machine at `home`; `drop`: answer keys an older copy does not send."""
        wrap = self.write('old-reader.py', (
            'import json, subprocess, sys\n'
            'out = json.loads(subprocess.run(sys.argv[2:], input=sys.stdin.read(), capture_output=True, text=True,'
            ' check=True).stdout)\n'
            'print(json.dumps({k: v for k, v in out.items() if k not in sys.argv[1].split(",")}))\n'))
        reader = [sys.executable, '-I', '-B', sf.t3_codex_usage.__file__, '--t3-home', os.path.join(self.tmp, home)]
        return [sys.executable, '-I', wrap, ','.join(drop), *reader] if drop else reader

    def shared_usage(self, **readers):
        """What one pass answers for `codex` on this machine (None) and on each machine in `readers`."""
        cfg = {**self.cfg['usage'], 'remoteCodexUsage': readers}
        shared = sf.t3_codex_usage.SharedUsage()
        return {env: shared.problem(cfg, env, 'codex', NOW) for env in (None, *readers)}

    def test_the_newest_reading_of_a_codex_account_decides_on_every_machine(self):
        """An early reset is seen first by the machine that reads the account; the others hold an old 97%."""
        self.codex_cache('.', 'codex', 97, age_min=60)
        self.codex_cache('north', 'codex_other_name', 1, age_min=2, email=' Dev@Example.com')
        self.codex_cache('north', 'codex', 97, age_min=80)
        north = self.codex_reader('north')
        self.assertEqual(self.shared_usage(north=north), {None: None, 'north': None})
        self.codex_cache('north', 'codex_other_name', 98, age_min=2)     # and a newer full reading holds them all
        self.codex_cache('.', 'codex', 1, age_min=60)
        full = 'codex is full (Weekly 98%)'
        self.assertEqual(self.shared_usage(north=north), {None: full, 'north': full})
        self.assertEqual(self.shared_usage(north=north), {None: full, 'north': full})   # runs again: the same

    def test_the_filler_starts_codex_where_only_the_machines_old_reading_is_full(self):
        self.codex_cache('.', 'codex', 1, age_min=2)
        self.codex_cache('north', 'codex', 97, age_min=60)
        self.cfg['usage']['remoteCodexUsage'] = {'env-north': self.codex_reader('north')}
        self.cfg['machines']['north']['providers'] = {'codex': 'codex'}
        self.item('codex-item', machines=['north'], provider='codex', model='test-model')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['codex-item'])

    def codex_accounts(self, first, second):
        """Only `local` runs items; it has two Codex accounts, used this much."""
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['machines']['local'].update(maxAgents=9, maxWriters=9, providers={'codex': ['codex_a', 'codex_b']})
        self.codex_cache('.', 'codex_a', first, email='a@example.com')
        self.codex_cache('.', 'codex_b', second, email='b@example.com')

    def started_as(self):
        return {b['task']['title'].split()[-1]: b['task']['target']['providerInstanceId'] for b in self.w.api.starts}

    def test_a_provider_item_runs_only_as_the_accounts_it_names(self):
        # Q: does a full named account wait, a list go on to its next one, and an item naming none use the machine's list?
        self.codex_accounts(1, 100)
        self.item('named', provider='codex', account='codex_b')
        self.item('listed', provider='codex', account=['codex_b', 'codex_a'])
        self.item('open', provider='codex')         # the config's default account is not the item's own
        self.run_filler()
        self.assertEqual(self.started_as(), {'listed': 'codex_a', 'open': 'codex_a'})
        line = [l for l in self.log_lines() if 'waiting named' in l][0]
        self.assertIn('codex_b is full (Weekly 100%)', line)
        self.assertNotIn('codex_a', line)
        before = self.log_lines()
        self.run_filler()                           # runs again: still waits, nothing new to say
        self.assertEqual(self.log_lines(), before)
        self.codex_accounts(1, 5)
        self.run_filler()
        self.assertEqual(self.started_as()['named'], 'codex_b')

    def test_a_provider_items_accounts_go_through_the_machines_map_and_stay_with_the_provider(self):
        # Q: is a mapped name run as its account there, and one that is null, absent or another provider's never started?
        self.codex_accounts(1, 1)
        self.cfg['machines']['local']['accounts'] = {'codex_far': 'codex_b', 'codex_off': None}
        self.item('mapped', provider='codex', account='codex_far')
        for iid, prov, acct in (('null', 'codex', 'codex_off'), ('absent', 'codex', 'codex_c'),
                                ('claude', 'codex', 'claudeAgent'), ('codex', 'claude', 'codex_a')):
            self.item(iid, provider=prov, account=acct)
        self.item('neon', kind='lens', provider='codex', account='antigravity')     # nor its usageFallback
        self.run_filler()
        self.assertEqual(self.started_as(), {'mapped': 'codex_b'})
        for iid, acct, label in (('null', 'codex_off', 'Codex'), ('absent', 'codex_c', 'Codex'),
                                 ('claude', 'claudeAgent', 'Codex'), ('codex', 'codex_a', 'Claude'),
                                 ('neon', 'antigravity', 'Codex')):
            self.assertTrue(any(f'waiting {iid}:' in l and f'none of its accounts ({acct}) is a {label} account on local'
                                in l for l in self.log_lines()), iid)

    def test_a_codex_account_named_without_a_provider_reads_its_meter(self):
        self.codex_accounts(1, 100)
        self.item('w1', account='codex_b', model='test-model')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('waiting w1' in l and 'codex_b is full (Weekly 100%)' in l for l in self.log_lines()))

    def test_codex_readings_not_shown_to_be_one_account_stay_per_machine(self):
        self.codex_cache('.', 'codex', 97, age_min=60)
        for label, login in (('another workspace', {'workspace': 'ws-2'}), ('no workspace', {'workspace': None}),
                             ('another email', {'email': 'ops@example.com'}), ('no email', {'email': None})):
            with self.subTest(label):
                self.codex_cache('north', 'codex', 1, age_min=2, **login)
                self.assertEqual(self.shared_usage(north=self.codex_reader('north')),
                                 {None: 'codex is full (Weekly 97%)', 'north': None})

    def test_an_unusable_codex_reading_holds_its_machine_and_decides_for_no_other(self):
        north = self.codex_reader('north')
        for label, limits, why in (
                ('future', {'checkedAt': '2026-11-21T12:10:00Z'}, 'ahead of clock'),
                ('no windows', {'windows': []}, 'no usage reading'),
                ('corrupt', {'windows': [{'id': 'primary', 'usedPercent': '1'}]}, 'corrupt usage reading'),
                ('failed probe', {'windows': [], 'unavailable': {'reason': 'probeFailed'}}, 'no usage reading')):
            with self.subTest(label):
                self.codex_cache('.', 'codex', 97, age_min=60)
                self.codex_cache('north', 'codex', 1, age_min=2, **limits)
                got = self.shared_usage(north=north)
                self.assertEqual(got[None], 'codex is full (Weekly 97%)')
                self.assertIn(why, got['north'])
                self.codex_cache('.', 'codex', 1, age_min=2)             # another machine's good one lifts no hold
                self.assertIn(why, self.shared_usage(north=north)['north'])
        for label, text in (('half-written', '{"driver": "codex", "usageLi'), ('empty', ''), ('missing', None)):
            with self.subTest(label):
                path = self.write('north/caches/codex.json', text or '')
                if text is None:
                    os.remove(path)
                got = self.shared_usage(north=north)
                self.assertEqual((got[None], got['north']), (None, 'no usage reading for codex'))

    def test_a_codex_reader_of_another_version_keeps_the_per_machine_answer(self):
        self.codex_cache('.', 'codex', 1, age_min=2)
        self.codex_cache('north', 'codex', 97, age_min=60)
        full = 'codex is full (Weekly 97%)'
        self.assertEqual(self.shared_usage(north=self.codex_reader('north', 'readings')), {None: None, 'north': full})
        # an old filler reads only `hold` of a new reader's answer
        self.assertEqual(sf.t3_codex_usage.usage_problem({'remoteCodexUsage': {'north': self.codex_reader('north')}},
                                                         'north', 'codex', NOW), full)

    def test_linked_reader_failures_hold_with_safe_diagnostics(self):
        cmd = ['/usr/bin/ssh', 'private.example']
        cfg = {'remoteCodexUsage': {'env-north': cmd}, 'remoteAntigravityUsage': {'env-north': cmd}}
        private = b'private.example dev@example.com secret-value'
        progress = b'usage-stage imports 0\nusage-stage instance 2001\nusage-stage query 2002\n'
        for result, reason in (
            (subprocess.TimeoutExpired(cmd, 5, output=b'{"hold":null}', stderr=progress + b'usage-stage cache 4'),
             'timeout after 5.0 s (elapsed 5.100 s, reader 2002 ms to query, slowest imports 2001 ms)'),
            (subprocess.CalledProcessError(255, cmd, stderr=b'Connection reset\n' + private + b': Connection refused'),
             'ssh exit 255: Connection refused'),
            (subprocess.CalledProcessError(1, cmd, stderr=private), 'ssh exit 1: stderr redacted'),
            (subprocess.CompletedProcess(cmd, 0, private, private), 'bad JSON'),
            (subprocess.CompletedProcess(cmd, 0, b'{"hold":false}', private), 'bad answer'),
        ):
            with self.subTest(reason=reason):
                filler = sf.Filler(self.cfg, self.w)
                with patch.object(subprocess, 'run', side_effect=[result, result]) as run, \
                        patch.object(time, 'monotonic', side_effect=[0, 5.1, 0, 5.1]):
                    hold, readings = sf.t3_codex_usage.usage_answer(cfg, 'env-north', 'codex', NOW)
                    other = filler.antigravity_usage_problem(cfg, 'north', 'antigravity', 'model')
                    self.assertEqual(filler.antigravity_usage_problem(cfg, 'north', 'antigravity', 'model'), other)
                self.assertEqual(run.call_count, 2)
                self.assertEqual(readings, [])
                for why in (hold, other):
                    self.assertIn(reason, why)
                    self.assertIn('elapsed 5.100 s', why)
                    self.assertNotRegex(why, 'private|example|secret')
                    self.assertEqual(sf.note_key(why), sf.note_key(why.replace('5.100', '5.200')))

    def test_a_machine_that_does_not_answer_is_asked_once_and_changes_no_other_answer(self):
        self.codex_cache('.', 'codex', 1, age_min=2)
        self.codex_cache('.', 'codex_b', 2, age_min=2)
        asked = os.path.join(self.tmp, 'asked')
        down = self.write('down.py', 'import sys\nopen(sys.argv[1], "a").write("x")\nsys.exit(255)\n')
        cfg = {**self.cfg['usage'], 'remoteCodexUsage': {'down': [sys.executable, '-I', down, asked]}}
        shared = sf.t3_codex_usage.SharedUsage()
        self.assertEqual([shared.problem(cfg, None, i, NOW) for i in ('codex', 'codex_b')], [None, None])
        with open(asked) as f:
            self.assertEqual(f.read(), 'x')

    def test_full_or_old_meters_skip_the_machine(self):
        self.meter('claudeAgent', 95)
        self.meter('claude-north', 10, age_min=91)
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        line = [l for l in self.log_lines() if 'waiting w1' in l][0]
        self.assertIn('claudeAgent is full (5h 95%)', line)
        self.assertIn('usage reading for claude-north is 91 min old', line)

    def test_windows_of_other_models_and_past_resets_do_not_count(self):
        self.meter('claudeAgent', 0, windows=[
            {'id': 'seven_day_fable', 'usedPercent': 100, 'resetsAt': '2026-11-25T00:00:00Z'},
            {'id': 'five_hour', 'usedPercent': 99, 'resetsAt': '2026-11-21T11:00:00Z'},
            {'id': 'seven_day', 'usedPercent': 60, 'resetsAt': '2026-11-25T00:00:00Z'}])
        self.item('w1', machines=['local'])
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.item('w2', machines=['local'], model='claude-fable-5-2')
        self.run_filler()
        self.assertTrue(any('waiting w2' in l and 'claudeAgent is full' in l for l in self.log_lines()))

    def test_a_missing_meter_or_mapping_skips_and_a_guard_config_is_read(self):
        os.remove(os.path.join(self.caches, 'claude-north.json'))
        self.cfg['usage']['remoteAccounts'] = {}
        self.cfg['machines']['local']['maxAgents'] = 0
        self.item('w1')
        self.run_filler()
        self.assertTrue(any('claudeAgent on north has no meter mapping' in l for l in self.log_lines()))
        guard = self.write('guard.json', json.dumps({'maxUsedPercent': 95, 'maxAgeMinutes': 90,
                                                     'cacheDir': self.caches,
                                                     'remoteAccounts': {'env-north': {'claudeAgent': 'claude-north'}}}))
        self.cfg['usage'] = {'guardConfig': guard}
        self.run_filler()
        self.assertTrue(any('no usage reading for claude-north' in l for l in self.log_lines()))
        self.meter('claude-north', 10)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])

    def test_reserve_mode_starts_only_important_items_and_ends_at_the_reset(self):
        log = os.path.join(self.tmp, 'reserve.jsonl')
        self.cfg['usage']['reserve'] = {'usedPercentByAccount': {'claudeAgent': 60}, 'log': log}
        week = lambda used, resets: [{'id': 'seven_day', 'usedPercent': used, 'resetsAt': resets}]  # noqa: E731
        self.meter('claudeAgent', 0, windows=week(62, '2026-11-21T12:10:00Z'))
        self.item('plain', machines=['local'], priority=9)
        self.item('red', machines=['local'],
                  important={'kind': 'red-main', 'reason': 'main CI red since run 12345678'})
        self.w.prs = {42: green(), 43: {'state': 'MERGED', 'headRefOid': HEAD}}
        self.item('fix', kind='lens', machines=['local'], pr=42)    # a review of its open PR
        self.item('done', kind='lens', machines=['local'], pr=43)   # its PR is merged: not important
        self.item('nice', machines=['local'], important={'kind': 'nice', 'reason': 'would be nice to have'})
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix', 'red'])
        for kept in ('plain', 'done', 'nice'):                       # kept, not dropped
            self.assertTrue(os.path.exists(os.path.join(self.q, kept + '.json')), kept)
        line = [l for l in self.log_lines() if 'waiting plain' in l][0]
        self.assertIn('reserve mode: claudeAgent at 38% left; only important items start', line)
        self.assertTrue(any('waiting nice' in l and 'kind nice is not one of' in l for l in self.log_lines()))
        self.assertTrue(any('waiting done' in l and 'PR #43 is merged' in l for l in self.log_lines()))
        with open(log) as f:
            self.assertEqual(sorted(json.loads(x)['item'] for x in f), ['fix', 'red'])
        self.run_filler()                                           # runs again: nothing new starts
        self.assertEqual(self.started_ids(), ['fix', 'red'])
        # a reserve config that cannot be trusted: usage unknown, an important item still starts, the rest wait
        self.cfg['usage']['reserve'] = {'usedPercentByAccount': {'claudeAgent': 60}, 'log': log, 'bogus': 1}
        self.item('red2', machines=['local'],
                  important={'kind': 'deploy', 'reason': 'live service down, see issue #77'})
        self.meter('claudeAgent', 0, windows=week(10, '2026-11-21T12:10:00Z'))
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix', 'red', 'red2'])
        self.assertTrue(any('waiting plain' in l and 'usage unknown (reserve has unknown key bogus' in l
                            for l in self.log_lines()))
        self.cfg['usage']['reserve'] = {'usedPercentByAccount': {'claudeAgent': 60}, 'log': log}
        self.meter('claudeAgent', 0, windows=week(62, '2026-11-21T12:10:00Z'))
        self.w.now = lambda: NOW + datetime.timedelta(minutes=20)  # the week reset: reserve ends by itself
        self.cfg['machines']['local'].update(maxAgents=4, maxWriters=3)   # one slot more than the three running
        self.run_filler()
        self.assertIn('plain', self.started_ids())
        self.assertNotIn('nice', self.started_ids())                # its slot went to plain (priority 9)

    def test_reserve_mode_starts_the_items_of_an_exempt_project(self):
        """reserve.exemptProjects: an item under a parent whose project (its repo) is exempt starts as if reserve mode
        were off; another project's item waits; a list that does not validate exempts nothing."""
        log = os.path.join(self.tmp, 'reserve.jsonl')
        reserve = {'usedPercentByAccount': {'claudeAgent': 60}, 'log': log,
                   'exemptProjects': [{'name': 'lib', 'repos': ['Example/Lib']}]}
        self.cfg['usage']['reserve'] = reserve
        self.meter('claudeAgent', 0, windows=[{'id': 'seven_day', 'usedPercent': 62,
                                               'resetsAt': '2026-11-21T12:10:00Z'}])
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['parents'] = [{'id': 'thread-lib', 'name': 'lib', 'repo': 'example/lib'}]
        self.w.api.own = {'thread-lib': []}
        self.item('w-app', machines=['local'], repo='example/lib')   # the config's parent (example/app): held
        self.item('w-lib', machines=['local'], repo='example/lib', parentThreadId='thread-lib')
        self.run_filler()
        self.run_filler()                                           # runs again: the same answer
        self.assertEqual(self.started_ids(), ['w-lib'])
        self.assertTrue(any('waiting w-app' in l and 'reserve mode' in l for l in self.log_lines()))
        with open(log) as f:
            self.assertEqual([(x['item'], x['kind'], x['reason']) for x in map(json.loads, f)],
                             [('w-lib', 'exempt-project', 'project lib')])
        self.cfg['usage']['reserve'] = dict(reserve, exemptProjects=[{'name': 'lib', 'repos': ['lib']}])
        self.item('w-lib2', machines=['local'], repo='example/lib', parentThreadId='thread-lib')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w-lib'])
        self.assertTrue(any('waiting w-lib2' in l and 'usage unknown (reserve.exemptProjects[0].repos' in l
                            for l in self.log_lines()))


class PerAccountCap(Base):
    """usage.maxUsedPercentByAccount {meterName: percent} sets a lower (or higher) cap for that meter; a meter not in
    it, or no map, uses maxUsedPercent."""

    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0
        self.meter('claudeAgent', 70)

    def test_a_reached_account_cap_holds_the_account_and_the_item_stays_queued(self):
        self.cfg['usage']['maxUsedPercentByAccount'] = {'claudeAgent': 70}
        self.item('w1')
        self.run_filler()
        self.assertEqual((self.w.api.starts, self.started_ids()), ([], []))
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))
        line = [l for l in self.log_lines() if 'waiting w1' in l][0]
        self.assertIn('claudeAgent is full (5h 70%)', line)

    def test_an_account_under_its_cap_starts(self):
        self.cfg['usage']['maxUsedPercentByAccount'] = {'claudeAgent': 80}
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])

    def test_a_meter_not_in_the_map_or_no_map_uses_max_used_percent(self):
        for caps in ({'claude-north': 50}, None):
            with self.subTest(caps=caps):
                if caps is None:
                    self.cfg['usage'].pop('maxUsedPercentByAccount', None)
                else:
                    self.cfg['usage']['maxUsedPercentByAccount'] = caps
                self.item('w-' + str(bool(caps)))
                self.run_filler()
        self.assertEqual(self.started_ids(), ['w-False', 'w-True'])

    def test_an_account_with_limit_0_is_closed_at_any_reading_and_for_every_provider(self):
        """The usage guard's rule (t3_codex_usage.closed_problem, #3303): 0 is closed, not full."""
        self.cfg['machines']['local']['providers'] = {'codex': ['codex_a', 'codex_b'], 'antigravity': 'antigravity'}
        u = self.cfg['usage']
        neon = [{'id': 'gemini-weekly', 'usedPercent': 0, 'resetsAt': '2026-11-25T00:00:00Z'}]
        for account, provider, model, windows in (('claudeAgent', 'claude', 'claude-opus-5-5', None),
                                                  ('codex_a', 'codex', 'test-model', None),
                                                  ('antigravity', 'antigravity', 'gemini-4-neon', neon)):
            for reading in ('fresh', 'stale', 'missing'):
                with self.subTest(account=account, reading=reading):
                    self.meter(account, 0, age_min=5 if reading == 'fresh' else 900, windows=windows)
                    if reading == 'missing':
                        os.unlink(os.path.join(self.caches, account + '.json'))
                    u['maxUsedPercentByAccount'] = {account: 0}
                    why = sf.Filler(self.cfg, self.w).usage('local', account, model, provider=provider)
                    self.assertIn(f'{account} is closed for agents', why)
                    u['maxUsedPercentByAccount'] = {}
                    why = sf.Filler(self.cfg, self.w).usage('local', account, model, provider=provider)
                    self.assertNotIn('closed', why or '')
                    self.assertEqual(why is None, reading == 'fresh')
        # The meter a linked machine's account maps to is the account; a Codex account is closed there by its own id.
        u['maxUsedPercentByAccount'] = {'claude-north': 0, 'codex_a': 0}
        north = sf.Filler(self.cfg, self.w)
        self.assertIn('claude-north is closed', north.usage('north', 'claudeAgent', 'claude-opus-5-5'))
        self.assertIn('codex_a is closed', north.usage('north', 'codex_a', 'test-model', provider='codex'))
        # Codex reports no windows for some plans: no reading to be full, closed all the same, also for a reader
        # that an older caller asks.
        self.write('caches/codex_a.json', json.dumps({'usageLimits': {'unavailable': {'reason': 'unsupported'}}}))
        for ask in (sf.t3_codex_usage.local_problem, lambda c, i, n: sf.t3_codex_usage.usage_problem(c, None, i, n)):
            self.assertIn('codex_a is closed', ask(u, 'codex_a', NOW))

    def test_a_project_limit_of_0_closes_the_account_for_its_items_and_100_opens_none(self):
        self.meter('claudeAgent', 10)
        self.cfg['parents'] = [{'id': 'thread-lib', 'name': 'lib', 'repo': 'example/lib'}]
        self.w.api.own = {'thread-lib': []}
        project = {'name': 'lib', 'repos': ['example/lib'], 'maxUsedPercent': {'claudeAgent': 0}}
        self.cfg['usage']['reserve'] = {'exemptProjects': [project]}
        self.item('w-app', machines=['local'])
        self.item('w-lib', machines=['local'], repo='example/lib', parentThreadId='thread-lib')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w-app'])
        self.assertTrue(any('waiting w-lib' in l and 'claudeAgent is closed for agents' in l
                            for l in self.log_lines()))
        self.cfg['usage']['maxUsedPercentByAccount'] = {'claudeAgent': 0}
        self.cfg['usage']['reserve'] = {'exemptProjects': [dict(project, maxUsedPercent=100)]}
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w-app'])

    def test_a_start_that_stopped_half_way_is_only_looked_up_once_its_account_is_closed(self):
        self.meter('claudeAgent', 10)
        self.item('w1', machines=['local'])
        with patch.object(self.w.api, 'start', side_effect=Crash()), self.assertRaises(Crash):
            self.run_filler()
        self.cfg['usage']['maxUsedPercentByAccount'] = {'claudeAgent': 0}
        marker = os.path.join(self.state, 'inflight', 'w1.json')
        intent = sf.read_json(marker)
        for saved in (intent, {k: v for k, v in intent.items() if k != 'target'}):   # and a marker from before targets
            with self.subTest(target='target' in saved):
                self.w.api.starts.clear()
                sf.write_json(marker, saved)
                self.run_filler()
                self.assertEqual([b.get('lookupOnly') for b in self.w.api.starts], [True])
                self.assertEqual(self.started_ids(), [])

    def test_the_map_is_read_from_the_guard_config(self):
        guard = self.write('guard.json', json.dumps({'maxUsedPercent': 95, 'maxAgeMinutes': 90,
                                                     'cacheDir': self.caches,
                                                     'maxUsedPercentByAccount': {'claudeAgent': 70}}))
        self.cfg['usage'] = {'guardConfig': guard}
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.started_ids(), [])


class EffortOptionIds(Base):
    """Providers name the effort option differently (antigravity: thought_level, Codex: reasoningEffort):
    defaults.effortOptionIds maps the account the item starts as to its option id; without a map the item sends its
    instance's provider's own id, and effort for an instance of no known provider."""

    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0

    def option_ids(self):
        return [o['id'] for b in self.w.api.starts for o in b['task']['target']['options']]

    def test_an_antigravity_item_sends_thought_level(self):
        self.cfg['defaults']['effortOptionIds'] = {'antigravity': 'thought_level'}
        self.item('n1', account='antigravity', model='gemini-4-neon')
        self.run_filler()
        self.assertEqual(self.w.api.starts[0]['task']['target']['options'], [{'id': 'thought_level', 'value': 'high'}])

    def test_a_claude_item_sends_effort_with_the_map(self):
        self.cfg['defaults']['effortOptionIds'] = {'antigravity': 'thought_level'}
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.option_ids(), ['effort'])

    def test_no_map_sends_the_providers_own_id(self):
        # #2062: an item named by account only (no `provider`) sends the id its instance's provider reads
        self.meter('codex', 40)
        self.item('c1', account='codex', model='gpt-test-codex', effort='high')
        self.run_filler()
        self.assertEqual(self.w.api.starts[0]['task']['target']['options'],
                         [{'id': 'reasoningEffort', 'value': 'high'}])


class HoldFiles(Base):
    """<stateDir>/holds/<account>.json {"until", "why"} holds that account on every machine until then, also an
    account no meter covers; an unreadable hold file holds too (fail closed)."""

    def hold(self, account, text):
        os.makedirs(os.path.join(self.state, 'holds'), exist_ok=True)
        with open(os.path.join(self.state, 'holds', account + '.json'), 'w') as f:
            f.write(text)

    def neon(self):
        self.item('n1', account='antigravity', model='gemini-4-neon')

    def test_a_future_hold_refuses_and_the_item_stays_queued(self):
        self.hold('antigravity', json.dumps({'until': '2026-11-21T13:00:00Z', 'why': 'quota reached'}))
        self.neon()
        self.run_filler()
        self.assertEqual((self.w.api.starts, self.started_ids()), ([], []))
        self.assertTrue(os.path.exists(os.path.join(self.q, 'n1.json')))
        line = [l for l in self.log_lines() if 'waiting n1' in l][0]
        self.assertIn('antigravity out of usage until 2026-11-21T13:00:00Z (hold file)', line)

    def test_a_held_neon_lens_runs_as_opus_high_and_other_kinds_still_wait(self):
        # owner 12-13: a review never waits for Neon's week to end; work Claude refused (a writer) still waits
        self.hold('antigravity', json.dumps({'until': '2026-11-21T13:00:00Z', 'why': 'quota reached'}))
        self.item('l1', kind='lens', account='antigravity', model='gemini-4-neon', effort='high')
        self.item('w1', account='antigravity', model='gemini-4-neon')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])
        target = self.w.api.starts[0]['task']['target']
        self.assertEqual((target['providerInstanceId'], target['model'], target['options']),
                         ('claudeAgent', 'claude-opus-5-5', [{'id': 'effort', 'value': 'high'}]))
        self.assertTrue(any('l1 runs as claudeAgent claude-opus-5-5/high: antigravity has no usage left' in l
                            for l in self.log_lines()))
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))
        self.cfg['usageFallback'] = {}                  # turned off: a lens waits as before
        self.item('l2', kind='lens', account='antigravity', model='gemini-4-neon')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])

    def test_only_offline_machines_with_the_account_do_not_count_as_no_usage_left(self):
        # Q: does a Neon lens wait for an offline machine that has Neon, and still fall back when Neon is held everywhere?
        self.cfg['machines']['local']['accounts'] = {'antigravity': None}
        self.cfg['machines']['north']['offline'] = True
        self.item('l1', kind='lens', account='antigravity', model='gemini-4-neon')
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertFalse([l for l in self.log_lines() if 'l1 runs as' in l])
        self.hold('antigravity', json.dumps({'until': '2026-11-21T13:00:00Z'}))
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])

    def test_a_fallback_keeps_the_items_machines_unless_it_lists_its_own(self):
        self.hold('antigravity', json.dumps({'until': '2026-11-21T13:00:00Z'}))
        envs = lambda: [b['task']['target'].get('environmentId') for b in self.w.api.starts]
        self.item('l1', kind='lens', account='antigravity', model='gemini-4-neon', machines=['north'])
        self.run_filler()
        self.assertEqual(envs(), ['env-north'])
        self.cfg['usageFallback'] = {'antigravity': dict(sf.DEFAULT_USAGE_FALLBACK['antigravity'], machines=['local'])}
        self.item('l2', kind='lens', account='antigravity', model='gemini-4-neon', machines=['north'])
        self.run_filler()
        self.assertEqual(envs(), ['env-north', None])

    def test_a_fallback_with_a_machine_that_is_no_name_is_a_config_error(self):
        for machines in ([['local']], ['south'], []):
            with self.subTest(machines=machines), self.assertRaises(sf.ConfigError):
                sf.load_config(self.write('cfg.json', json.dumps(dict(self.cfg, usageFallback={
                    'antigravity': dict(sf.DEFAULT_USAGE_FALLBACK['antigravity'], machines=machines)}))))

    def test_a_hold_also_stops_a_metered_account(self):
        self.hold('claudeAgent', json.dumps({'until': '2026-11-21T13:00:00Z'}))
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.started_ids(), [])

    def test_a_past_hold_does_not_refuse(self):
        self.hold('antigravity', json.dumps({'until': '2026-11-21T11:00:00Z', 'why': 'quota reached'}))
        self.neon()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['n1'])

    def test_an_unreadable_hold_refuses(self):
        for text in ('{not json', json.dumps({'why': 'no until'}), json.dumps({'until': '2026-11-21T13:00:00'})):
            with self.subTest(text=text):
                self.hold('antigravity', text)
                self.neon()
                self.run_filler()
                self.assertEqual((self.w.api.starts, self.started_ids()), ([], []))
                self.assertTrue(os.path.exists(os.path.join(self.q, 'n1.json')))
                self.assertTrue(any('antigravity hold file' in l and 'unreadable' in l for l in self.log_lines()))


class AccountFallback(Base):
    """An item (or the defaults) may name an ordered list of accounts: the first with usage left on that machine is
    used, by the same rules as the usage guard."""
    ACCTS = ['claude-anne', 'claudeAgent']

    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0
        self.meter('claude-anne', 40)

    def account_started(self, iid='w1'):
        with open(os.path.join(self.q, 'started', iid + '.json')) as f:
            return json.load(f)['account']

    def test_the_first_free_instance_after_machine_mapping_gets_the_job(self):
        self.cfg['maxAgentsPerAccount'] = {'claudeAgent': 0}
        self.cfg['machines']['local']['accounts'] = {'alias': 'claudeAgent'}
        self.item('w1', account=['alias', 'spare'])
        self.run_filler()
        self.assertEqual(self.account_started(), 'spare')

    def test_a_full_first_account_falls_back_to_the_second(self):
        self.meter('claude-anne', 95)
        self.item('w1', account=self.ACCTS)
        self.run_filler()
        self.assertEqual([b['task']['target']['providerInstanceId'] for b in self.w.api.starts], ['claudeAgent'])
        self.assertEqual(self.account_started(), 'claudeAgent')
        line = [l for l in self.log_lines() if 'started w1' in l][0]
        self.assertIn('on local as claudeAgent', line)
        self.assertIn('claude-anne is full (5h 95%)', line)

    def test_the_first_account_with_room_is_used_first(self):
        self.item('w1', account=self.ACCTS)
        self.run_filler()
        self.assertEqual(self.w.api.starts[0]['task']['target']['providerInstanceId'], 'claude-anne')
        self.assertEqual(self.account_started(), 'claude-anne')

    def test_both_full_waits_and_says_why_once(self):
        self.meter('claude-anne', 99)
        self.meter('claudeAgent', 95)
        self.item('w1', account=self.ACCTS)
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        line = [l for l in self.log_lines() if 'waiting w1' in l][0]
        self.assertIn('claude-anne is full (5h 99%)', line)
        self.assertIn('claudeAgent is full (5h 95%)', line)
        lines = self.log_lines()
        self.run_filler()                                   # runs again: nothing new, nothing written
        self.assertEqual(self.log_lines(), lines)
        self.meter('claudeAgent', 10)                       # the second frees up
        self.run_filler()
        self.assertEqual(self.account_started(), 'claudeAgent')

    def test_stale_or_missing_data_on_the_first_uses_the_second(self):
        self.meter('claude-anne', 10, age_min=91)
        self.item('w1', account=self.ACCTS)
        os.remove(os.path.join(self.caches, 'claude-anne.json'))
        self.item('w2', account=['claude-gone', 'claude-anne', 'claudeAgent'])
        self.meter('claude-anne', 10, age_min=91)
        self.run_filler()
        self.assertEqual([b['task']['target']['providerInstanceId'] for b in self.w.api.starts],
                         ['claudeAgent', 'claudeAgent'])

    def test_windows_of_another_family_or_past_resets_do_not_block_the_first(self):
        self.meter('claude-anne', 0, windows=[
            {'id': 'seven_day_fable', 'usedPercent': 100, 'resetsAt': '2026-11-25T00:00:00Z'},
            {'id': 'five_hour', 'usedPercent': 99, 'resetsAt': '2026-11-21T11:00:00Z'}])
        self.item('w1', account=self.ACCTS)
        self.run_filler()
        self.assertEqual(self.account_started(), 'claude-anne')

    def test_a_single_string_and_a_default_list_keep_working(self):
        self.item('w1', account='claudeAgent')
        self.run_filler()
        self.assertEqual(self.account_started(), 'claudeAgent')
        self.meter('claude-anne', 96)
        self.cfg['defaults']['account'] = self.ACCTS        # a machine default list; the item names none
        self.item('w2')
        self.run_filler()
        self.assertEqual(self.account_started('w2'), 'claudeAgent')
        self.meter('claude-anne', 10)
        self.item('w3', kind='other')                       # two writers already hold the writer slots
        self.run_filler()
        self.assertEqual(self.account_started('w3'), 'claude-anne')

    def test_a_remote_machine_skips_accounts_without_a_meter_there(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 2
        self.item('w1', account=self.ACCTS)
        self.run_filler()
        b = self.w.api.starts[0]['task']['target']
        self.assertEqual((b['providerInstanceId'], b['environmentId']), ('claudeAgent', 'env-north'))

    def test_bad_account_fields_are_refused(self):
        for iid, acct in (('a1', []), ('a2', 5), ('a3', ['claudeAgent', '']), ('a4', [None])):
            self.item(iid, account=acct)
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        for iid in ('a1', 'a2', 'a3', 'a4'):
            self.assertTrue(any(f'refused {iid}.json: "account" must be' in l for l in self.log_lines()), iid)
        cfg = dict(self.cfg, defaults={'account': []})
        path = self.write('cfg.json', json.dumps(cfg))
        with self.assertRaises(sf.ConfigError):
            sf.load_config(path)

    def test_a_start_cut_off_mid_way_asks_again_on_the_same_account(self):
        self.item('w1', account=self.ACCTS)
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.meter('claude-anne', 99)                       # the first fills while the answer was lost
        self.w.now = lambda: NOW + datetime.timedelta(minutes=1)
        self.run_filler()
        self.assertEqual(len(self.w.api.by_request), 1)     # never a second task on the other account
        self.assertEqual([b['task']['target']['providerInstanceId'] for b in self.w.api.starts],
                         ['claude-anne', 'claude-anne'])
        self.assertEqual(self.account_started(), 'claude-anne')

    def test_a_first_account_refused_by_the_server_moves_to_the_second_after_its_wait(self):
        self.item('w1', account=self.ACCTS)
        self.w.api.refuse_next = [('usage_pacing_hold', 'claude-anne filled since the last reading')]
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.meter('claude-anne', 99)
        self.w.now = lambda: NOW + datetime.timedelta(seconds=61)
        self.run_filler()
        self.assertEqual([b['task']['target']['providerInstanceId'] for b in self.w.api.starts],
                         ['claude-anne', 'claudeAgent'])
        self.assertEqual(self.account_started(), 'claudeAgent')

    def test_a_pacing_hold_on_the_first_moves_to_the_second_while_its_meter_is_low(self):
        # the server's pacing gate holds an account ahead of pace well under 95%: the meter here still reads 40%
        self.item('w1', account=self.ACCTS)
        self.w.api.refuse_next = [('usage_pacing_hold', 'claude-anne is ahead of pace; claudeAgent has room')]
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.w.now = lambda: NOW + datetime.timedelta(seconds=30)      # the next run, inside the first's wait
        self.run_filler()
        self.assertEqual([b['task']['target']['providerInstanceId'] for b in self.w.api.starts],
                         ['claude-anne', 'claudeAgent'])
        self.assertEqual(self.account_started(), 'claudeAgent')
        self.assertEqual(len({b['requestId'] for b in self.w.api.starts}), 1)   # one request id: no double start

    def test_a_held_account_is_tried_again_after_its_wait_and_doubles(self):
        self.item('w1', account=self.ACCTS)
        self.meter('claudeAgent', 99)
        self.w.api.refuse[None] = ('usage_pacing_hold', 'paced')
        at = lambda s: (lambda: NOW + datetime.timedelta(seconds=s))
        for t in (0, 30, 61, 120, 181):
            self.w.now = at(t)
            self.run_filler()
        self.assertEqual(len(self.w.api.starts), 3)                    # 0 s, 61 s, 181 s
        with open(os.path.join(self.state, 'requests', 'w1.json')) as f:
            req = json.load(f)
        self.assertEqual(req['accounts']['local']['claude-anne']['refusals'], 3)
        self.assertNotIn('local', req.get('machines') or {})           # the machine itself does not wait
        self.w.now = at(200)
        self.run_filler()
        line = [l for l in self.log_lines() if 'waiting w1' in l][-1]
        self.assertIn('claude-anne on local backing off after', line)
        self.assertIn('claudeAgent is full', line)

    def test_an_account_null_uses_the_default_as_on_main(self):
        self.item('w1', account=None)
        self.run_filler()
        self.assertEqual(self.account_started(), 'claudeAgent')

    def test_a_lens_watch_with_a_bad_account_is_refused_and_a_list_is_kept(self):
        self.w.prs[7] = green()
        self.write('queue/lens-watch/bad.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'code'}], 'account': []}))
        self.write('queue/lens-watch/good.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'tests'}],
                                                             'account': self.ACCTS}))
        self.run_filler()
        self.assertTrue(any('refused lens-watch/bad.json: "account" must be' in l for l in self.log_lines()))
        self.assertFalse(any(n.startswith('lens-7-code-') for n in os.listdir(self.q)))
        self.assertEqual(self.account_started('lens-7-tests-' + HEAD[:7]), 'claude-anne')

    def test_a_stale_reading_is_logged_once_while_only_its_age_grows(self):
        self.meter('claude-anne', 10, age_min=91)
        self.meter('claudeAgent', 10, age_min=95)
        self.item('w1', account=self.ACCTS)
        for m in (0, 1, 2):
            self.w.now = lambda m=m: NOW + datetime.timedelta(minutes=m)
            self.run_filler()
        self.assertEqual(len([l for l in self.log_lines() if 'waiting w1' in l]), 1)
        self.meter('claudeAgent', 96)                                   # a real change is logged again
        self.run_filler()
        self.assertEqual(len([l for l in self.log_lines() if 'waiting w1' in l]), 2)

    def test_an_old_marker_without_a_chosen_account_still_recovers(self):
        self.item('w1')
        os.makedirs(os.path.join(self.state, 'inflight'))
        with open(os.path.join(self.q, 'w1.json')) as f:
            it = json.load(f)
        sf.write_json(os.path.join(self.state, 'inflight', 'w1.json'),
                      {'requestId': 'w1:1', 'parentThreadId': 'thread-orch', 'machine': 'local',
                       'at': '2026-11-21T11:59:00Z', 'item': it})
        self.run_filler()
        self.assertEqual([b['requestId'] for b in self.w.api.starts], ['w1:1'])
        self.assertEqual(self.w.api.starts[0]['task']['target']['providerInstanceId'], 'claudeAgent')
        self.assertEqual(self.started_ids(), ['w1'])


class LinkedMachines(Base):
    def test_a_machine_with_a_project_id_sends_it_and_one_without_does_not(self):
        self.cfg['machines']['north']['projectId'] = 'project-north'
        self.item('w1', machines=['north'])
        self.item('w2', machines=['local'])
        self.run_filler()
        targets = {b['task']['title']: b['task']['target'] for b in self.w.api.starts}
        self.assertEqual((targets['Task w1']['environmentId'], targets['Task w1']['projectId']),
                         ('env-north', 'project-north'))
        self.assertNotIn('projectId', targets['Task w2'])

    def test_worktree_isolation_on_a_machine_without_it_is_refused_when_read(self):
        self.cfg['machines']['north']['worktreeIsolation'] = False            # not a git checkout either
        self.item('wt1', machines=['north'], isolation='worktree')
        self.cfg['machines']['local']['worktreeIsolation'] = False            # not a git checkout
        self.item('wt2', machines=['local'], isolation='worktree')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        lines = self.log_lines()
        for iid, name in (('wt1', 'north'), ('wt2', 'local')):
            self.assertEqual(len([l for l in lines if f'refused {iid}.json: "isolation": "worktree" cannot run on '
                                  f'{name}' in l]), 1, iid)
        self.run_filler()
        self.assertEqual(self.log_lines(), lines)                              # once, not every run
        self.assertTrue(os.path.exists(os.path.join(self.q, 'wt1.json')))     # kept

    def test_a_worktree_item_without_machines_runs_only_where_it_can(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['worktreeIsolation'] = False
        self.item('wt1', isolation='worktree')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        line = [l for l in self.log_lines() if 'waiting wt1' in l][0]
        self.assertIn('north has no worktree isolation', line)
        self.cfg['machines']['local']['maxAgents'] = 3
        self.run_filler()
        self.assertEqual([b['task']['target'].get('environmentId') for b in self.w.api.starts], [None])
        self.cfg['machines']['local']['worktreeIsolation'] = False             # no machine can: refused
        self.item('wt2', isolation='worktree')
        self.run_filler()
        self.assertTrue(any('refused wt2.json: "isolation": "worktree" cannot run on local, north' in l
                            for l in self.log_lines()))
        self.item('w3', kind='other', machines=['north'])                      # no isolation: fine there
        self.run_filler()
        self.assertIn('w3', self.started_ids())

    def test_a_writer_on_a_linked_machine_gets_its_own_worktree(self):
        # 12-19: two writers on a linked machine shared its project checkout; one switched the branch under the
        # other's uncommitted edits.
        self.cfg['machines']['north'].update(maxAgents=8, maxWriters=8)
        self.item('w1', machines=['north'])
        self.item('l1', kind='other', machines=['north'])
        self.item('w2', machines=['local'])
        self.item('w3', machines=['north'], isolation='shared')                # the owner's explicit choice stands
        self.run_filler()
        self.assertEqual({b['task']['title']: b['task'].get('isolation') for b in self.w.api.starts},
                         {'Task w1': 'worktree', 'Task l1': None, 'Task w2': None, 'Task w3': 'shared'})
        self.cfg['machines']['north']['worktreeIsolation'] = False             # no worktree there: no writer either
        self.item('w4', machines=['north'])
        self.item('l2', kind='lens', machines=['north'])
        self.run_filler()
        self.assertNotIn('w4', self.started_ids())
        self.assertIn('l2', self.started_ids())
        self.assertTrue(any('waiting w4' in l and 'north has no worktree isolation (a writer on a linked machine '
                            'needs its own worktree)' in l for l in self.log_lines()), self.log_lines())

    def test_a_writers_retry_asks_for_the_same_worktree_and_an_unpushed_parent_only_backs_off(self):
        self.item('w1', machines=['north'])
        self.w.api.refuse_next = [('orchestration_error', 'stopped answering'),
                                  ('parent_not_pushed', 'Isolation "worktree" on a linked machine starts the child '
                                   "from the parent's pushed commit.")]
        self.run_filler()                                  # unclear: pinned to north, asked again with the same id
        self.w.now = lambda: NOW + datetime.timedelta(seconds=61)
        self.run_filler()                                  # a clear refusal: nothing started, the slot kept
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        self.assertTrue(any('refused w1 on north: parent_not_pushed' in l for l in self.log_lines()))
        self.assertFalse(any('not keeping a slot on north for w1' in l for l in self.log_lines()))
        self.w.now = lambda: NOW + datetime.timedelta(minutes=20)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        bodies = self.w.api.starts
        self.assertEqual([b['task']['isolation'] for b in bodies], ['worktree'] * 3)
        self.assertEqual(bodies[0]['requestId'], bodies[1]['requestId'])


class OtherRepos(Base):
    """An item's own `repo` (owner/name, default: the config's): its PRs are read there, and a machine runs it only
    in its project for that repo, never in another project (the 12-05 writer that landed in an empty project)."""

    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['projects'] = {'example/app': 'project-app', 'example/lib': 'project-lib'}

    def test_an_item_without_repo_reads_the_configs_repo_as_before(self):
        self.w.prs[7] = green()
        self.item('w1', readyWhen={'type': 'pr-green', 'pr': 7})
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(self.w.gh_calls[0][:5], ['pr', 'view', '7', '-R', 'example/app'])
        self.assertTrue(self.w.gh_calls[1][1].startswith('repos/example/app/commits/'))

    def test_one_pr_number_in_two_repos_is_two_prs(self):
        self.w.prs[7] = red()                                    # example/app#7: red
        self.w.repos['example/lib'] = {7: green(HEAD2)}          # example/lib#7: green
        self.item('app7', readyWhen={'type': 'pr-green', 'pr': 7})
        self.item('lib7', readyWhen={'type': 'pr-green', 'pr': 7}, repo='Example/Lib')   # GitHub ignores case
        self.run_filler()
        self.assertEqual(self.started_ids(), ['lib7'])
        self.assertTrue(any('waiting app7: PR #7 fork-ci-result not green on a1b2c3d' in l for l in self.log_lines()))
        self.assertIn(['pr', 'view', '7', '-R', 'example/lib', '--json', 'state,headRefOid,isDraft,labels'],
                      self.w.gh_calls)

    def test_a_parents_ci_check_is_its_repos_check_and_a_missing_run_says_so(self):
        self.cfg['machines']['north']['maxAgents'] = 3
        self.cfg['parents'] = [{'id': 'thread-lib', 'name': 'lib', 'repo': 'example/lib', 'ciCheck': 'CI / test'}]
        named = lambda pr: dict(pr, checks=[dict(c, name='CI / test') for c in pr['checks']])  # noqa: E731
        self.w.prs[7] = green()                                  # example/app#7: fork-ci-result green
        self.w.repos['example/lib'] = {7: named(green(HEAD2))}
        self.w.repos['example/doc'] = {7: named(green())}        # no "parents" entry: fork-ci-result, none ran
        self.item('app7', readyWhen={'type': 'pr-green', 'pr': 7})
        self.item('lib7', readyWhen={'type': 'pr-green', 'pr': 7}, repo='Example/Lib')
        self.item('doc7', readyWhen={'type': 'pr-green', 'pr': 7}, repo='example/doc')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['app7', 'lib7'])
        asked = [a[1] for a in self.w.gh_calls if '/check-runs?' in a[1]]
        self.assertIn(f'repos/example/lib/commits/{HEAD2}/check-runs?check_name=CI%20%2F%20test&filter=latest'
                      '&per_page=20', asked)
        self.assertTrue(any(a.startswith('repos/example/app/') and 'check_name=fork-ci-result' in a for a in asked))
        self.assertTrue(any('waiting doc7: PR example/doc#7 has no fork-ci-result run on a1b2c3d yet (another name? '
                            'set "ciCheck" on the "parents" entry with "repo": "example/doc")' in l
                            for l in self.log_lines()))

    def test_a_repo_gh_cannot_read_holds_only_its_item_and_is_logged_once(self):
        self.w.unreadable.add('example/private')
        self.item('p1', readyWhen={'type': 'pr-merged', 'pr': 7}, repo='example/private')
        self.item('w1')
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['w1'])
        lines = self.log_lines()
        hold = [l for l in lines if 'waiting p1: PR example/private#7 unreadable (gh: GraphQL: Could not resolve' in l]
        self.assertEqual(len(hold), 1)
        self.assertIn("can gh's token here read example/private?", hold[0])
        self.assertEqual(self.run_filler(), 0)                    # runs again: nothing new
        self.assertEqual(self.log_lines(), lines)
        self.assertTrue(os.path.exists(os.path.join(self.q, 'p1.json')))

    def test_a_repo_that_is_not_owner_name_is_refused_and_kept(self):
        self.item('bad', repo='example')
        self.run_filler()
        self.assertTrue(any('refused bad.json: "repo" must be owner/name' in l for l in self.log_lines()))
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'bad.json')))

    def test_an_item_without_pr_goes_to_its_repos_project_on_a_linked_machine(self):
        self.cfg['machines']['north']['maxWriters'] = 2
        self.item('w-app', machines=['north'])                    # no pr, no repo: the config's repo
        self.item('w-lib', machines=['north'], repo='example/lib')
        self.run_filler()
        targets = {b['task']['title']: b['task']['target'] for b in self.w.api.starts}
        self.assertEqual(targets['Task w-app']['projectId'], 'project-app')
        self.assertEqual(targets['Task w-lib']['projectId'], 'project-lib')

    def test_a_linked_machine_without_the_repos_project_is_skipped_never_another_project(self):
        self.cfg['machines']['north']['projects'] = {'example/lib': 'project-lib'}   # nothing of example/app there
        self.cfg['machines']['local']['maxAgents'] = 0
        self.item('w-app', machines=['north'])
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('waiting w-app' in l and 'north has no project for example/app (its "projects")' in l
                            for l in self.log_lines()))

    def test_a_child_here_runs_only_for_its_parents_repo(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.item('w-lib', machines=['local'], repo='example/lib')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any("local runs a child in its parent thread's project (example/app), not one of example/lib"
                            in l for l in self.log_lines()))
        self.cfg['parents'] = [{'id': 'thread-lib', 'name': 'lib', 'repo': 'example/lib'}]
        self.w.api.own = {'thread-lib': []}
        self.item('w-lib2', machines=['local'], repo='example/lib', parentThreadId='thread-lib')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w-lib2'])
        self.assertNotIn('projectId', self.w.api.starts[0]['task']['target'])

    def test_an_old_linked_machine_sends_no_project_only_for_an_item_of_its_parents_repo(self):
        del self.cfg['machines']['north']['projects']             # an old entry: neither projects nor projectId
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['parents'] = [{'id': 'thread-lib', 'name': 'lib', 'repo': 'example/lib'}]
        self.w.api.own = {'thread-lib': []}
        # example/app's item under lib's parent: with no projectId T3 would run it in lib's checkout there
        self.item('w-app-lib', machines=['north'], parentThreadId='thread-lib')
        self.item('w-app', machines=['north'])                    # the config's parent: none sent, as before
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w-app'])
        self.assertNotIn('projectId', self.w.api.starts[0]['task']['target'])
        self.assertTrue(any('waiting w-app-lib' in l and 'north has no project for example/app (its "projects")'
                            in l for l in self.log_lines()))

    def test_the_servers_machine_sends_its_project_id_only_for_the_configs_repo(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['machines']['local'].update(projectId='project-app', maxAgents=2)
        self.cfg['parents'] = [{'id': 'thread-lib', 'name': 'lib', 'repo': 'example/lib'}]
        self.w.api.own = {'thread-lib': []}
        self.item('w-lib', machines=['local'], repo='example/lib', parentThreadId='thread-lib')
        self.item('w-app', machines=['local'])
        self.run_filler()
        targets = {b['task']['title']: b['task'].get('target') or {} for b in self.w.api.starts}
        self.assertNotIn('projectId', targets['Task w-lib'])      # T3 refuses another project for a local child
        self.assertEqual(targets['Task w-app'].get('projectId'), 'project-app')

    def test_the_pacing_gate_gets_no_pr_number_of_another_repo(self):
        self.w.prs[42] = green()
        self.w.repos['example/lib'] = {41: green()}
        self.item('lib', machines=['north'], repo='example/lib', pr=41)
        self.item('app', machines=['local'], pr=42)
        self.run_filler()
        bodies = {b['task']['title']: b for b in self.w.api.starts}
        self.assertNotIn('issue', bodies['Task lib'])
        self.assertEqual(bodies['Task app']['issue'], 42)

    def test_config_projects_only_on_a_linked_machine_and_owner_name_repos(self):
        for name, bad in (('local', {'projects': {'example/app': 'p'}}),     # a child here: its parent's project
                          ('north', {'projects': {'example': 'p'}}),
                          ('north', {'projects': {'example/app': ''}})):
            with self.subTest(bad=bad):
                cfg = json.loads(json.dumps(self.cfg))
                cfg['machines'][name].update(bad)
                with self.assertRaises(sf.ConfigError):
                    sf.load_config(self.write('cfg.json', json.dumps(cfg)))
        with self.assertRaises(sf.ConfigError):
            sf.load_config(self.write('cfg.json', json.dumps(dict(self.cfg, parents=[
                {'id': 'thread-lib', 'repo': 'lib'}]))))


class PickTime(Base):
    """An item made for one PR at one head (`pr` + `head`: the caretaker's and catch-up-rebase's writers) is checked
    against the live PR right before it starts: all such items' PRs in one GraphQL call."""

    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0

    def cancelled(self, iid):
        try:
            with open(os.path.join(self.tmp, 'cancelled', iid + '.json')) as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def test_a_merged_pr_is_dropped_and_one_call_reads_the_whole_batch(self):
        self.w.prs[7] = green()
        self.w.prs[8] = dict(green(), state='MERGED')
        self.w.repos['example/lib'] = {7: dict(green(), state='CLOSED')}   # another repo's #7: another PR
        self.item('care-7', pr=7, head=HEAD)
        self.item('care-8', pr=8, head=HEAD)
        self.item('care-lib-7', pr=7, head=HEAD, repo='example/lib')
        self.item('care-9.r2', pr=8, head=HEAD, retryOf='care-9')         # a retry: its own queue file goes
        self.run_filler()
        self.assertEqual(self.started_ids(), ['care-7'])
        for iid, why in (('care-8', 'PR #8 is merged'), ('care-lib-7', 'PR example/lib#7 is closed'),
                         ('care-9.r2', 'PR #8 is merged')):
            self.assertFalse(os.path.exists(os.path.join(self.q, iid + '.json')), iid)
            self.assertEqual(self.cancelled(iid)['cancelled']['by'], 'slot-filler')
            self.assertTrue(any(f'not starting {iid}: {why}; dropped at pick time' in l for l in self.log_lines()),
                            iid)
        reads = [a[:2] for a in self.w.gh_calls
                 if a[:2] == ['api', 'graphql'] or 'state,headRefOid,isDraft,labels' in a]
        # one batch for all four; only the drops are read again past the cache, once per PR
        self.assertEqual(reads[0], ['api', 'graphql'])
        self.assertEqual(reads.count(['api', 'graphql']), 1)
        self.assertEqual(sorted((a[2], a[4]) for a in self.w.fresh_calls), [('7', 'example/lib'), ('8', 'example/app')])
        self.assertEqual(len(reads), 3)

    def test_a_moved_head_is_dropped_never_on_an_old_cached_answer(self):
        self.w.prs[7] = green(HEAD2)
        self.w.prs[8] = green(HEAD3)
        self.w.graphql_stale[7] = green(HEAD)     # the cache still says the head the item's maker saw before
        self.item('care-7', pr=7, head=HEAD2)     # made for the new head: it starts
        self.item('rebase-8', pr=8, head=HEAD)    # its head moved: dropped
        self.item('bad-sha', pr=8, head='abc1234')
        self.item('no-pr', head=HEAD)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['care-7'])
        self.assertFalse(os.path.exists(os.path.join(self.q, 'rebase-8.json')))
        self.assertTrue(any(f'not starting rebase-8: PR #8 head moved from {HEAD[:7]} to {HEAD3[:7]}' in l
                            for l in self.log_lines()))
        for iid in ('bad-sha', 'no-pr'):
            self.assertTrue(any(f'refused {iid}.json: "head" must be the full 40-character sha' in l
                                for l in self.log_lines()), iid)
        # a run that stopped after the cancelled copy but before removing the queue file: dropped again
        with open(os.path.join(self.tmp, 'cancelled', 'rebase-8.json')) as f:
            back = {k: v for k, v in json.load(f).items() if k != 'cancelled'}
        with open(os.path.join(self.q, 'rebase-8.json'), 'w') as f:
            json.dump(back, f)
        self.run_filler()
        self.assertFalse(os.path.exists(os.path.join(self.q, 'rebase-8.json')))
        self.assertEqual(self.started_ids(), ['care-7'])

    def test_an_unreadable_pr_waits_and_one_bad_pr_spoils_no_batch(self):
        self.w.prs[8] = dict(green(), state='MERGED')
        self.w.prs[9] = green()
        self.w.graphql_stale[9] = dict(green(), state='MERGED')    # an old cached answer ...
        self.w.fresh_down = {9}                                    # ... that cannot be confirmed now
        self.item('care-6', pr=6, head=HEAD)      # GitHub has no #6 (null node, gh exits 1): read alone, unreadable
        self.item('care-8', pr=8, head=HEAD)
        self.item('care-9', pr=9, head=HEAD, priority=1)
        self.item('rebase-9', pr=9, head=HEAD, priority=1)
        self.item('l9', kind='lens', readyWhen={'type': 'pr-green', 'pr': 9})   # read after them: never retired
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        for iid in ('care-6', 'care-9', 'rebase-9', 'l9'):
            self.assertTrue(os.path.exists(os.path.join(self.q, iid + '.json')), iid)
            self.assertIsNone(self.cancelled(iid), iid)
            self.assertTrue(any(f'waiting {iid}: PR #{iid[-1]} unreadable' in l for l in self.log_lines()), iid)
        self.assertTrue(any('not starting care-8: PR #8 is merged' in l for l in self.log_lines()))
        self.assertEqual(sum(a[:2] == ['api', 'graphql'] for a in self.w.gh_calls), 1)
        self.assertEqual(sorted(a[2] for a in self.w.fresh_calls), ['8', '9'])    # a failed confirm: once a run
        # the partial answer was used for #8 (read again only past the cache, to confirm the drop), #6 read alone
        self.assertEqual(sorted(a[2] for a in self.w.gh_calls if 'state,headRefOid,isDraft,labels' in a), ['6', '8'])

    def test_a_pr_in_hand_waits_and_starts_once_free(self):
        self.w.prs[7] = green()
        self.w.prs[8] = green()
        self.w.api.live = [{'taskId': 'x1', 'status': 'running', 'live': True, 'environmentId': None,
                            'title': 'Fix review findings on #7'}]
        self.item('care-7', pr=7, head=HEAD, mtime=NOW.timestamp() - 1)
        self.item('care-8', pr=8, head=HEAD, priority=1)
        self.item('rebase-8', pr=8, head=HEAD, mtime=NOW.timestamp())    # care-8 may have started in this run
        self.w.api.refuse_next = [('orchestration_error', 'local did not answer.')]   # no clear answer for care-8
        self.run_filler()
        self.assertTrue(any('no clear answer for care-8' in l for l in self.log_lines()))
        self.assertEqual(self.started_ids(), [])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'care-7.json')))
        self.assertTrue(any('waiting care-7: PR #7 is in hand (live child "Fix review findings on #7")' in l
                            for l in self.log_lines()))
        self.assertTrue(any('waiting rebase-8: PR #8 is in hand (started care-8 in this run)' in l
                            for l in self.log_lines()))
        self.w.api.live = []
        self.run_filler()
        self.assertIn('care-7', self.started_ids())
        self.assertNotIn('rebase-8', self.started_ids())


class ReadyWhen(Base):
    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0

    def test_pr_green_on_its_current_head(self):
        self.w.prs[7] = {'state': 'OPEN', 'headRefOid': HEAD,
                         'checks': [{'id': 1, 'status': 'completed', 'conclusion': 'success'},
                                    {'id': 2, 'status': 'in_progress', 'conclusion': None}]}
        self.item('w1', readyWhen={'type': 'pr-green', 'pr': 7})
        self.run_filler()
        self.assertEqual(self.started_ids(), [])   # the newest run is still going
        self.assertTrue(any('waiting w1: PR #7 fork-ci-result not green on a1b2c3d' in l for l in self.log_lines()))
        self.w.prs[7] = green()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])

    def test_pr_merged_closed_and_unreadable(self):
        self.w.prs[8] = {'state': 'OPEN', 'headRefOid': HEAD}
        self.w.prs[9] = {'state': 'CLOSED', 'headRefOid': HEAD}
        self.item('m8', readyWhen={'type': 'pr-merged', 'pr': 8})
        self.item('m9', readyWhen={'type': 'pr-merged', 'pr': 9})
        self.item('g9', readyWhen={'type': 'pr-green', 'pr': 9})
        self.run_filler()
        lines = self.log_lines()
        self.assertTrue(any('waiting m8: PR #8 not merged yet' in l for l in lines))
        self.assertTrue(any('waiting m9: PR #9 is closed without a merge' in l for l in lines))
        self.assertTrue(any('waiting g9: PR #9 is closed' in l for l in lines))
        self.w.prs[8]['state'] = 'MERGED'
        self.run_filler()
        self.assertEqual(self.started_ids(), ['m8'])
        self.w.gh_down = True
        self.item('m10', readyWhen={'type': 'pr-merged', 'pr': 10})
        self.run_filler()
        self.assertTrue(any('waiting m10: PR #10 unreadable (gh: could not connect)' in l for l in self.log_lines()))

    def test_a_head_pinned_item_waits_when_the_head_moves(self):
        self.w.prs[7] = green(HEAD2)
        self.item('l1', kind='lens', readyWhen={'type': 'pr-green', 'pr': 7, 'head': HEAD})
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertTrue(any('PR #7 head moved from a1b2c3d to bbbbbbb' in l for l in self.log_lines()))

    def test_no_readiness_means_ready_and_gh_is_asked_once_per_pr(self):
        self.w.prs[7] = green()
        self.item('w1')
        self.item('l1', kind='lens', readyWhen={'type': 'pr-green', 'pr': 7})
        self.item('l2', kind='lens', readyWhen={'type': 'pr-green', 'pr': 7})
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1', 'l2', 'w1'])
        # one pr view and one CI read: no issue check is named (and the run cap's one count, as the writer is ready)
        self.assertEqual(len([c for c in self.w.gh_calls if '/actions/runs?' not in c[1]]), 2)



class WaitsFor(Base):
    """An item's dependencies are data the filler checks (`waitsFor`: every listed PR merged), or the item never
    starts. Seen 12-13: backlog items with a free-text "waitsFor" started before the PRs they waited for existed."""
    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0
        self.backlog = os.path.join(self.tmp, 'backlog')

    def dead_texts(self):
        return [t for _, _, t in self.w.api.notified if 'can not start any more' in t]

    def test_a_free_text_or_unread_dependency_is_refused_not_started(self):
        """Old items with free-text waitsFor, in the queue or the backlog, are refused (kept, logged once) and
        never start; so is a dependency under a name the filler does not read, or a waitsFor that is not data."""
        self.item('q-text', waitsFor='After A and #1968')
        self.item('b-text', folder=self.backlog, waitsFor='#1976 merged')
        self.item('q-alias', dependsOn=[{'type': 'pr-merged', 'pr': 7}])
        self.item('q-lower', readywhen={'type': 'pr-merged', 'pr': 7})
        for name, wf in (('w-empty', []), ('w-ids', [1968]), ('w-item', [{'type': 'item-done', 'id': 'w-x'}]),
                         ('w-extra', [{'type': 'pr-merged', 'pr': 7, 'note': 'after A'}]),
                         ('w-bad-pr', [{'type': 'pr-merged', 'pr': '7'}])):
            self.item(name, waitsFor=wf)
        self.item('plain')
        for _ in range(3):
            self.run_filler()
        self.assertEqual(self.started_ids(), ['plain'])
        lines = self.log_lines()
        free = [l for l in lines if 'refused q-text.json' in l]
        self.assertEqual(len(free), 1, lines)        # logged once, not every tick
        self.assertIn('"waitsFor" is free text (\'After A and #1968\')', free[0])
        self.assertIn('put the condition in readyWhen/waitsFor as data', free[0])
        self.assertEqual(len([l for l in lines if 'refused backlog/b-text.json' in l and 'free text' in l]), 1)
        self.assertTrue(any('refused q-alias.json: "dependsOn" is not a field the filler reads' in l for l in lines))
        self.assertTrue(any('refused q-lower.json: "readywhen" is not a field the filler reads' in l for l in lines))
        for name in ('w-empty', 'w-ids', 'w-item', 'w-extra', 'w-bad-pr'):
            self.assertTrue(any(f'refused {name}.json: "waitsFor" must be' in l for l in lines), name)
        self.assertTrue(os.path.isfile(os.path.join(self.q, 'q-text.json')))
        self.assertTrue(os.path.isfile(os.path.join(self.backlog, 'b-text.json')))

    def test_a_pr_merged_dependency_blocks_until_every_pr_merged(self):
        """Half done (one of two PRs merged) waits and is work, logged once; all merged starts it."""
        self.w.prs[7] = {'state': 'MERGED', 'headRefOid': HEAD}
        self.w.prs[8] = {'state': 'OPEN', 'headRefOid': HEAD}
        self.w.graphql_stale[8] = dict(green(), state='MERGED')
        self.item('w1', waitsFor=[{'type': 'pr-merged', 'pr': 7}, {'type': 'pr-merged', 'pr': 8}])
        self.w.prs[9] = dict(green(), state='MERGED')
        self.item('w2', waitsFor=[{'type': 'pr-merged', 'pr': 8}], readyWhen={'type': 'pr-merged', 'pr': 9})
        for _ in range(3):
            self.run_filler()
        reads = [a for a in self.w.gh_calls if a[:2] in (['api', 'graphql'], ['pr', 'view'])]
        self.assertEqual([a[:2] for a in reads], [['api', 'graphql']] * 3)
        self.assertEqual(reads, self.w.fresh_calls)
        self.assertEqual(reads[0][-1].count('pullRequest('), 3)
        self.assertEqual(self.started_ids(), [])
        waits = [l for l in self.log_lines() if 'waiting w1' in l]
        self.assertEqual(waits, [waits[0]])
        self.assertIn('waiting w1: waitsFor: PR #8 not merged yet', waits[0])
        self.assertEqual(self.dead_texts(), [])
        self.w.prs[8]['state'] = 'MERGED'
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w2'])

    def test_waits_for_holds_before_ready_when(self):
        self.w.prs[7] = green()
        self.w.prs[8] = {'state': 'OPEN', 'headRefOid': HEAD}
        self.item('w1', waitsFor=[{'type': 'pr-merged', 'pr': 8}], readyWhen={'type': 'pr-green', 'pr': 7})
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.w.prs[8]['state'] = 'MERGED'
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])

    def test_a_dependency_closed_without_a_merge_never_starts_and_is_told_once(self):
        self.w.prs[7] = {'state': 'MERGED', 'headRefOid': HEAD}
        self.w.prs[8] = {'state': 'CLOSED', 'headRefOid': HEAD}
        path = self.item('w1', waitsFor=[{'type': 'pr-merged', 'pr': 7}, {'type': 'pr-merged', 'pr': 8}])
        for _ in range(4):
            self.run_filler()
        self.assertEqual(self.started_ids(), [])
        waits = [l for l in self.log_lines() if 'waiting w1' in l]
        self.assertEqual(len(waits), 1, waits)
        self.assertIn('waitsFor: PR #8 is closed without a merge', waits[0])
        self.assertEqual(self.dead_texts(), [
            '[slot filler] w1 can not start any more: waitsFor: PR #8 is closed without a merge. Delete '
            f'{path}, or queue it again with another waitsFor.'])

    def test_the_backlog_idle_start_respects_it(self):
        """A free slot and an empty queue: the backlog item still waits for its dependency."""
        self.cfg['machines']['local']['maxAgents'] = 1
        self.w.prs[7] = {'state': 'OPEN', 'headRefOid': HEAD}
        self.item('b1', folder=self.backlog, waitsFor=[{'type': 'pr-merged', 'pr': 7}])
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(len([l for l in self.log_lines() if 'waiting b1: waitsFor: PR #7 not merged yet' in l]), 1)
        self.assertTrue(os.path.isfile(os.path.join(self.backlog, 'b1.json')))
        self.w.prs[7]['state'] = 'MERGED'
        self.run_filler()
        self.assertEqual(self.started_ids(), ['b1'])
        self.assertTrue(any('started b1 from the backlog on local' in l for l in self.log_lines()))

    def test_add_takes_it_and_refuses_free_text(self):
        f = sf.Filler(self.cfg, self.w)

        def spec(iid, **extra):
            return dict(id=iid, title=f'Task {iid}', kind='writer', brief=self.write(f'briefs/{iid}.md', 'Brief.\n'),
                        **extra)
        ok = spec('w1', waitsFor=[{'type': 'pr-merged', 'pr': 7}])
        self.assertEqual(f.check_item(ok, 'w1')[1], None)
        self.assertIsNone(sf.add_problem(f, ok, False))
        _, why = f.check_item(spec('w2', waitsFor='#1976 merged'), 'w2')
        self.assertIn('free text', why)


class IssueLabels(Base):
    def setUp(self):
        super().setUp()
        self.cfg['issueLabel'] = {'Example/App': 'status:in-progress'}
        self.path = os.path.join(self.state, 'issue-labels.json')
        self.w.gh_label = self.github
        self.present = set()
        self.calls = []
        self.failure = None
        self.closed = set()
        self.moved = set()

    def github(self, args):
        fields = dict(arg.split('=', 1) for arg in args if '=' in arg)
        if 'number' in fields:
            n = int(fields['number'])
            self.calls.append(('read', n))
            repo = 'other/app' if n in self.moved else fields['owner'] + '/' + fields['project']
            issue = {'__typename': 'Issue', 'number': n, 'id': str(n), 'closed': n in self.closed,
                     'repository': {'nameWithOwner': repo},
                     'labels': {'nodes': [{'id': 'L'}] if n in self.present else [], 'pageInfo': {'hasNextPage': False}}}
            label = {'id': 'L'} if fields['name'] == 'status:in-progress' else None
            return {'data': {'repository': {'issueOrPullRequest': issue, 'label': label}}}
        n = int(fields['issue'])
        add = 'addLabelsToLabelable' in fields['query']
        action = 'addLabelsToLabelable' if add else 'removeLabelsFromLabelable'
        self.calls.append(('add' if add else 'remove', n))
        if self.failure:
            raise RuntimeError(self.failure)
        if add:
            self.present.add(n)
        else:
            self.present.remove(n)
        return {'data': {action: {'labelable': {'id': str(n)}}}}

    def test_only_an_explicit_issue_in_an_enabled_repo_counts(self):
        del self.cfg['issueLabel']
        self.item('off', issue=1)
        self.run_filler()
        self.cfg['issueLabel'] = {'example/other': 'status:in-progress'}
        self.run_filler()
        self.w.api.live[0].update(status='completed', live=False)
        self.cfg['issueLabel'] = {'example/app': 'status:in-progress'}
        self.w.prs[41] = green()
        self.item('pr', pr=41)
        self.item('refused', issue=42, machines=['north'])
        self.w.api.refuse['env-north'] = ('slot_limit', 'full')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['off', 'pr'])
        self.assertEqual(self.calls, [])

    def test_only_first_start_and_last_settlement_touch_github(self):
        self.item('one', issue=7)
        self.item('two', issue=7)
        self.run_filler()
        self.run_filler()
        self.w.api.live[0].update(status='completed', live=False)
        self.run_filler()
        self.assertEqual(self.calls, [('read', 7), ('add', 7)])
        self.w.api.live[1].update(status='cancelled', live=False)
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.calls, [('read', 7), ('add', 7), ('read', 7), ('remove', 7)])
        self.assertFalse(self.present)

    def test_preexisting_closed_and_transferred_issues_are_left_alone(self):
        self.present.add(1)
        self.closed.add(2)
        self.moved.add(3)
        for n in (1, 2, 3):
            self.item(f'job{n}', issue=n)
        self.run_filler()
        for task in self.w.api.live:
            task.update(status='completed', live=False)
        self.run_filler()
        self.assertEqual(self.calls, [('read', 1), ('read', 2), ('read', 3)])
        self.assertEqual(self.present, {1})

    def stop_before_save(self):
        write = sf.write_json

        def stop(path, *args, **kwargs):
            if path == self.path:
                raise SystemExit
            write(path, *args, **kwargs)

        with patch.object(sf, 'write_json', stop), self.assertRaises(SystemExit):
            self.run_filler()

    def test_crash_after_add_loses_ownership_and_old_state_never_grants_it(self):
        self.item('job', issue=7)
        self.stop_before_save()
        self.assertEqual(self.present, {7})
        self.run_filler()
        self.w.api.live[0].update(status='completed', live=False)
        self.run_filler()
        self.assertEqual(self.calls, [('read', 7), ('add', 7), ('read', 7)])
        old = {'version': 0, 'issues': {'example/app#7': {'tasks': ['task-1'], 'owned': ['7', 'L']}}}
        sf.write_json(self.path, old)
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(sf.read_json(self.path), old)
        self.assertEqual(self.present, {7})

    def test_cleanup_rechecks_identity_and_recovers_a_crash_after_removal(self):
        for n in (1, 2):
            self.item(f'job{n}', issue=n)
        self.run_filler()
        self.closed.add(1)
        self.moved.add(2)
        for task in self.w.api.live:
            task.update(status='completed', live=False)
        self.stop_before_save()
        self.run_filler()
        self.assertEqual(self.present, {2})
        self.assertEqual([n for action, n in self.calls if action == 'remove'], [1])
        self.assertEqual(sf.read_json(self.path)['issues'], {})

    def test_even_a_custom_gh_runs_with_the_login_and_without_cached_answers(self):
        self.cfg['gh'] = [sys.executable, '-c', 'import os, json; print(json.dumps('
                          '[os.getenv(k) for k in ("GH_TOKEN", "GITHUB_TOKEN", "GH_CACHE")]))']
        with patch.dict(os.environ, GH_TOKEN='workflow', GITHUB_TOKEN='workflow'):
            self.assertEqual(sf.World(self.cfg).gh_label([]), [None, None, 'off'])

    def test_failed_writes_retry_and_a_requeued_job_waits_for_a_real_restart(self):
        self.item('job', issue=7, machines=['local'])
        self.failure = 'offline'
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['job'])
        self.assertFalse(self.present)
        self.failure = None
        self.run_filler()
        self.assertEqual(self.present, {7})
        self.w.api.live[0].update(status='failed', live=False, firstTurn='unstarted')
        self.failure = 'offline'
        self.assertEqual(self.run_filler(), 0)
        self.assertTrue(os.path.isfile(os.path.join(self.q, 'job.json')))
        self.failure = None
        self.run_filler()
        self.assertFalse(self.present)
        self.w.now = lambda: NOW + datetime.timedelta(minutes=16)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['job', 'job.r2'])
        self.assertEqual(self.present, {7})


class FailedStarts(Base):
    def setUp(self):
        super().setUp()
        self.cfg['idleAlarm'] = {'enabled': False}

    def fail(self, state='unstarted'):
        self.w.api.live[-1].update(status='failed', live=False, firstTurn=state)

    def test_an_unopened_provider_moves_the_job_to_another_machine_once(self):
        self.item('job')
        self.run_filler()
        self.fail()
        self.run_filler()
        self.run_filler()
        self.assertEqual([c['environmentId'] for c in self.w.api.live], [None, 'env-north'])
        self.assertEqual(self.started_ids(), ['job', 'job.r2'])
        self.assertEqual(sum('failed before its first turn' in line for line in self.log_lines()), 1)

    def test_a_failure_after_the_turn_began_is_final(self):
        path = self.item('job')
        self.run_filler()
        self.fail('started')
        self.run_filler()
        self.assertFalse(os.path.exists(path))
        self.assertEqual(len(self.w.api.starts), 1)

    def test_an_older_start_without_the_original_queue_item_is_left_alone(self):
        self.write('queue/started/job.json', json.dumps({'id': 'job', 'taskId': 'old', 'machine': 'local'}))
        self.w.api.live.append(dict(taskId='old', status='failed', live=False, environmentId=None))
        self.run_filler()
        self.assertEqual(self.w.api.room_asks, [])
        self.assertEqual(self.w.api.starts, [])

    def test_a_crash_either_side_of_publishing_the_retry_keeps_one_copy(self):
        path = self.item('job', machines=['local'])
        self.run_filler()
        self.fail()
        link = os.link
        for after in (False, True):
            def stop(src, dst):
                self.assertEqual(dst, path)
                if after:
                    link(src, dst)
                raise Crash()
            with patch.object(os, 'link', stop), self.assertRaises(Crash):
                self.run_filler()
        self.run_filler()
        self.assertEqual(sf.Filler(self.cfg, self.w).queue_files(), [path])
        self.assertEqual(len(self.w.api.starts), 1)
        self.w.now = lambda: NOW + datetime.timedelta(seconds=sf.BACKOFF_MAX_S)
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['job', 'job.r2'])
        self.assertFalse(os.path.exists(path))

    def test_a_manual_return_wins_and_can_use_the_next_account(self):
        self.item('job', machines=['local'])
        self.run_filler()
        self.fail()
        self.meter('claude-other', 40)
        self.item('job', machines=['local'], account=['claudeAgent', 'claude-other'])
        self.run_filler()
        self.run_filler()
        self.assertEqual([b['task']['target']['providerInstanceId'] for b in self.w.api.starts],
                         ['claudeAgent', 'claude-other'])

    def test_a_failed_task_on_an_unreachable_machine_waits_for_confirmation(self):
        path = self.item('job', machines=['north', 'local'])
        self.run_filler()
        self.fail()
        self.w.api.rooms_down.add('env-north')
        self.run_filler()
        self.assertFalse(os.path.exists(path))
        self.assertEqual(len(self.w.api.starts), 1)
        self.w.api.rooms_down.clear()
        self.run_filler()
        self.assertEqual([c['environmentId'] for c in self.w.api.live], ['env-north', None])

    def test_all_pairs_wait_then_retry_and_one_message_covers_the_streak(self):
        path = self.item('job')
        self.run_filler()
        for minute in (0, 15):
            self.w.now = lambda m=minute: NOW + datetime.timedelta(minutes=m)
            self.run_filler()
            for _ in range(2):
                self.fail()
                self.run_filler()
            self.assertTrue(os.path.exists(path))
        self.assertEqual(len(self.w.api.starts), 4)
        self.assertEqual(len(self.w.api.notified), 1)
        self.assertIn('Three starts', self.w.api.notified[0][2])


class StopsHalfWay(Base):
    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0

    def test_a_new_lower_limit_releases_only_confirmed_missing_starts_after_the_claim(self):
        self.w.api.refuse_next = [('orchestration_error', 'no answer')] * 2
        self.item('low')
        self.item('high', priority=2)
        self.run_filler()
        self.cfg['maxAgentsPerAccount'] = {'claudeAgent': 1}
        self.w.now = lambda: NOW + datetime.timedelta(seconds=sf.CLAIM_S - 1)
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.w.now = lambda: NOW + datetime.timedelta(seconds=sf.CLAIM_S)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['high'])

    def test_a_crash_after_dispatch_reconciles_by_lookup_even_when_the_account_is_full(self):
        self.cfg['maxAgentsPerAccount'] = {'claudeAgent': 1}
        self.item('first', priority=2)
        self.item('next')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['first'])
        self.assertTrue(self.w.api.starts[-1].get('lookupOnly'))
        self.assertEqual(len(self.w.api.by_request), 1)
        self.w.api.live[0].update(status='completed', live=False)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['first', 'next'])

    def test_a_crash_after_the_start_never_starts_twice(self):
        self.item('w1')
        children = self.w.api.children
        self.w.api.children = lambda parent: dict(children(parent), parentSettlement='automatic-delegate')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))   # not moved: no task id came back
        self.assertEqual(len(os.listdir(os.path.join(self.state, 'inflight'))), 1)
        self.w.now = lambda: NOW + datetime.timedelta(minutes=1)          # the next run, a minute later
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(len(self.w.api.by_request), 1)                    # one task in T3
        self.assertEqual({b['requestId'] for b in self.w.api.starts}, set(self.w.api.by_request))
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        self.assertEqual(json.load(open(os.path.join(self.q, 'started', 'w1.json')))['taskId'], 'task-1')

    def test_a_lost_answer_then_a_refused_retry_never_starts_twice(self):
        # The lenses' case: T3 started it, the answer was lost, the retry is refused (the parent is idle by then).
        self.item('w1')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.w.api.refuse_next = [('parent_not_active', 'no run')]
        for minutes in (1, 2, 5):
            self.w.now = lambda m=minutes: NOW + datetime.timedelta(minutes=m)
            self.run_filler()
        self.assertEqual(len(self.w.api.by_request), 1)                    # one task in T3
        self.assertEqual(len({b['requestId'] for b in self.w.api.starts}), 1)
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(json.load(open(os.path.join(self.q, 'started', 'w1.json')))['taskId'], 'task-1')

    def lose_remote_answer(self):
        """north launches the thread, then the link stops answering (no record here yet); asked again with the same
        request id, north answers with that thread (its launch dedupes on the request id)."""
        real = self.w.api.start
        launched = {}

        def start(body):
            env = body['task']['target'].get('environmentId')
            rid = body['requestId']
            if env == 'env-north' and not body.get('lookupOnly'):
                if rid not in launched:
                    launched[rid] = True
                    self.w.api.starts.append(body)
                    return {'state': 'refused', 'code': 'orchestration_error',
                            'message': 'The linked environment stopped answering.'}
                self.w.api.by_request.setdefault(rid, 'remote-task')
            return real(body)
        self.w.api.start = start
        return launched

    def test_an_unclear_remote_answer_never_starts_on_another_machine(self):
        # The code lens's case: 1 thread on north (unrecorded) + 1 local task. Now: one child, on north.
        self.cfg['machines']['north']['maxAgents'] = 2
        launched = self.lose_remote_answer()
        self.item('w1', kind='other', machines=['north', 'local'])
        self.run_filler()
        self.assertEqual([b['task']['target'].get('environmentId') for b in self.w.api.starts], ['env-north'])
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(len(os.listdir(os.path.join(self.state, 'inflight'))), 1)   # pinned to north
        self.assertTrue(any('no clear answer for w1 on north' in l for l in self.log_lines()))
        self.w.now = lambda: NOW + datetime.timedelta(seconds=30)                    # backing off: nothing asked
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 1)
        self.w.now = lambda: NOW + datetime.timedelta(seconds=61)
        self.run_filler()
        self.assertEqual(len(launched) + len([b for b in self.w.api.starts
                                              if b['task']['target'].get('environmentId') is None]), 1)
        self.assertEqual(json.load(open(os.path.join(self.q, 'started', 'w1.json')))['machine'], 'north')

    def test_an_unclear_answer_then_a_clear_refusal_moves_on(self):
        self.cfg['machines']['north']['maxAgents'] = 2
        self.w.api.refuse_next = [('orchestration_error', 'stopped answering'), ('slots_full', 'north is full')]
        self.item('w1', kind='other', machines=['north', 'local'])
        self.run_filler()
        self.w.now = lambda: NOW + datetime.timedelta(seconds=61)
        self.run_filler()       # north answers clearly (nothing started there), so local is tried in this run
        self.assertEqual([b['task']['target'].get('environmentId') for b in self.w.api.starts],
                         ['env-north', 'env-north', None])
        self.assertEqual(self.started_ids(), ['w1'])

    def test_an_idle_parent_wrapped_by_an_older_server_is_a_clear_refusal_named_parent_idle(self):
        # 11-28: an older server sent parent_not_active wrapped in orchestration_error, so the item stayed pinned
        # as "it may have started there" and the log read like a machine fault.
        self.cfg['machines']['north']['maxAgents'] = 2
        inner = json.dumps({'_tag': 'OrchestratorMcpFailure', 'code': 'parent_not_active',
                            'message': 'Delegated tasks require an active run owned by this MCP provider session.'})
        self.w.api.refuse_next = [('orchestration_error', inner)]
        self.item('w1', kind='other', machines=['north', 'local'])
        self.run_filler()
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])        # nothing pinned
        self.assertTrue(any('refused w1 on north: parent_not_active: parent idle' in l for l in self.log_lines()),
                        self.log_lines())
        self.assertFalse(any('no clear answer' in l or 'unreachable' in l for l in self.log_lines()))
        self.assertEqual([b['task']['target'].get('environmentId') for b in self.w.api.starts],
                         ['env-north', None])                                        # moved on to local
        self.assertEqual(self.started_ids(), ['w1'])

    def test_a_machine_that_did_not_answer_is_named_unreachable(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 2
        self.w.api.refuse_next = [('orchestration_error', 'north WSL did not answer at https://north:3773.')]
        self.item('w1')
        self.run_filler()
        self.assertTrue(any('no clear answer for w1 on north: orchestration_error: machine unreachable: north WSL '
                            'did not answer' in l for l in self.log_lines()), self.log_lines())
        self.assertFalse(any('parent idle' in l for l in self.log_lines()))

    def test_a_settled_parent_keeps_its_left_over_start_unasked(self):
        self.item('w1')
        real = self.w.api.start
        self.w.api.start = lambda body: (_ for _ in ()).throw(Crash())
        with self.assertRaises(Crash):
            self.run_filler()
        self.w.api.start = real
        self.w.api.settled = True
        self.assertEqual(self.run_filler(), 0)
        self.assertTrue(self.w.api.starts and all(b.get('lookupOnly') for b in self.w.api.starts))   # only looked up
        self.assertEqual(self.w.api.by_request, {})
        self.assertTrue(any('kept the intent for w1 on local: its parent thread thread-orch was settled' in l
                            for l in self.log_lines()))
        # Archived next: nothing can start under it. Once the claim ends with no task there, the intent goes, the item
        # waits.
        self.w.api.gone = {'thread-orch'}
        self.w.now = lambda: NOW + datetime.timedelta(seconds=sf.CLAIM_S)
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))
        self.assertTrue(all(b.get('lookupOnly') for b in self.w.api.starts))
        self.assertTrue(any('dropped the intent for w1 on local: its parent thread thread-orch is gone' in l
                            for l in self.log_lines()))

    def test_a_left_over_start_of_an_old_parent_is_only_looked_up(self):
        # started under thread-orch, answer lost, then the config names a new orchestrator
        self.item('w1')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.cfg['parentThreadId'] = 'thread-new'
        self.run_filler()
        self.assertEqual([(b['parentThreadId'], bool(b.get('lookupOnly'))) for b in self.w.api.starts],
                         [('thread-orch', False), ('thread-orch', True)])
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(len(self.w.api.by_request), 1)

    def test_an_unstarted_start_of_an_old_parent_is_never_started(self):
        # how its parent stopped being one that may start -> (the item's fields, the change, its log line)
        rows = {
            'handover': ({}, lambda: self.cfg.update(parentThreadId='thread-new'),
                         'under the old parent thread-orch'),
            'off the list': ({'parentThreadId': 'thread-reviews'},
                             lambda: self.cfg.update(parents=[{'id': 'thread-ops'}]),
                             'kept the intent for w1 on local: its parent thread thread-reviews is not in the '
                             'config\'s "parents" list'),
        }
        for case, (fields, change, line) in rows.items():
            with self.subTest(case):
                self.setUp()
                self.cfg['parents'] = [{'id': 'thread-reviews'}]
                self.w.api.own = {'thread-reviews': []}
                self.item('w1', **fields)
                real = self.w.api.start
                self.w.api.start = lambda body: (_ for _ in ()).throw(Crash())
                with self.assertRaises(Crash):
                    self.run_filler()
                self.w.api.start = real
                change()
                self.run_filler()
                self.run_filler()
                self.assertTrue(self.w.api.starts and all(b.get('lookupOnly') for b in self.w.api.starts))
                self.assertEqual(self.w.api.by_request, {})
                self.assertEqual(len(os.listdir(os.path.join(self.state, 'inflight'))), 1)
                self.assertTrue(any(line in l for l in self.log_lines()), self.log_lines())

    def test_a_crash_before_the_start_starts_it_once_later(self):
        self.item('w1')
        real = self.w.api.start
        self.w.api.start = lambda body: (_ for _ in ()).throw(Crash())
        with self.assertRaises(Crash):
            self.run_filler()
        self.w.api.start = real
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(len(self.w.api.starts), 1)

    def test_a_crash_after_the_record_finishes_without_asking(self):
        self.item('w1')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        intent = json.load(open(os.path.join(self.state, 'inflight', 'w1.json')))
        os.makedirs(os.path.join(self.q, 'started'))
        with open(os.path.join(self.q, 'started', 'w1.json'), 'w') as fh:
            json.dump(dict(intent['item'], taskId='task-1', requestId=intent['requestId']), fh)
        asks = len(self.w.api.starts)
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), asks)
        self.assertFalse(os.path.exists(os.path.join(self.q, 'w1.json')))
        self.assertTrue(any('finished w1: it was started and recorded before a stop' in l for l in self.log_lines()))

    def test_t3_down_keeps_the_marker_and_each_run_logs_why(self):
        self.item('w1')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.w.api.down = True
        self.assertEqual(self.run_filler(), 0)   # one missed answer is a skipped tick
        self.assertEqual(self.run_filler(), 1)   # the second in a row fails the run
        self.assertEqual(len(os.listdir(os.path.join(self.state, 'inflight'))), 1)
        self.assertEqual(sum('stopped this run: ' in l for l in self.log_lines()), 1)
        self.assertEqual(sum('stopped this run too, it exits 1: ' in l for l in self.log_lines()), 1)
        self.assertEqual(sum('asking again for w1' in l for l in self.log_lines()), 0)   # the parent check comes first
        self.w.api.down = False
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(sum('asking again for w1' in l for l in self.log_lines()), 1)
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertTrue(any(l.endswith('T3 answers again') for l in self.log_lines()))

    def test_a_queue_file_deleted_mid_start_drops_the_intent(self):
        self.item('w1')
        with patch.object(self.w.api, 'start', side_effect=Crash()), self.assertRaises(Crash):
            self.run_filler()
        os.remove(os.path.join(self.q, 'w1.json'))
        self.run_filler()                                  # T3 may still record its task: only looked up
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), ['w1.json'])
        self.w.now = lambda: NOW + datetime.timedelta(seconds=sf.CLAIM_S)
        self.run_filler()
        self.assertEqual({b.get('lookupOnly') for b in self.w.api.starts}, {True})
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        self.assertTrue(any('dropped the intent for w1' in l for l in self.log_lines()))
        self.assertEqual(os.listdir(os.path.join(self.state, 'requests')), [])

    def test_a_cancelled_item_whose_start_ran_is_found_and_its_id_never_starts_twice(self):
        path = self.item('w1')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        text = json.dumps(sf.read_json(path))
        os.remove(path)
        self.run_filler()
        self.assertEqual(sf.read_json(os.path.join(self.q, 'started', 'w1.json'))['taskId'], 'task-1')
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        out = io.StringIO()
        self.assertEqual(sf.add(self.cfg, text, world=self.w, out=out), 0)     # queued again: already started
        self.assertIn('already started', out.getvalue())
        self.run_filler()
        self.assertEqual(len(self.w.api.by_request), 1)

    def run_at(self, seconds):
        self.w.now = lambda: NOW + datetime.timedelta(seconds=seconds)
        self.meter('claudeAgent', 40, age_min=-seconds / 60)
        self.meter('claude-north', 40, age_min=-seconds / 60)
        self.run_filler()
        return os.listdir(os.path.join(self.state, 'inflight'))

    def test_a_cancelled_item_retried_after_15_minutes_keeps_its_claim(self):
        self.w.api.refuse_next = [('orchestration_error', 'stopped answering')] * 2
        path = self.item('w1')
        text = json.dumps(sf.read_json(path))
        self.assertEqual(self.run_at(0), ['w1.json'])
        self.assertEqual(self.run_at(1000), ['w1.json'])     # a real start again, as unclear as the first
        self.assertEqual([b.get('lookupOnly') for b in self.w.api.starts], [None, None])
        os.remove(path)
        self.assertEqual(self.run_at(1015), ['w1.json'])
        self.assertEqual(sf.add(self.cfg, text, world=self.w, out=io.StringIO(), err=io.StringIO()), 3)
        self.assertEqual(self.run_at(1000 + sf.CLAIM_S - 1), ['w1.json'])
        self.w.api.by_request[self.w.api.starts[0]['requestId']] = 'late-task'     # the launch records its task
        self.assertEqual(self.run_at(1000 + sf.CLAIM_S), [])
        self.assertEqual(sf.read_json(os.path.join(self.q, 'started', 'w1.json'))['taskId'], 'late-task')
        self.assertEqual(len({b['requestId'] for b in self.w.api.starts}), 1)

    def test_a_claim_outlives_its_archived_parent_so_the_id_never_starts_twice(self):
        for case in ('cancelled', 'still queued'):
            with self.subTest(case):
                self.setUp()
                self.w.api.refuse_next = [('orchestration_error', 'stopped answering')]
                path = self.item('w1')
                text = json.dumps(sf.read_json(path))
                self.assertEqual(self.run_at(0), ['w1.json'])
                self.w.api.gone, self.w.api.own = {'thread-orch'}, {'thread-new': []}
                self.cfg['parentThreadId'] = 'thread-new'            # a new request id would start it here
                if case == 'cancelled':
                    os.remove(path)
                self.assertEqual(self.run_at(15), ['w1.json'])
                sf.add(self.cfg, text, world=self.w, out=io.StringIO(), err=io.StringIO())
                self.assertEqual(self.run_at(sf.CLAIM_S - 1), ['w1.json'])
                self.w.api.by_request[self.w.api.starts[0]['requestId']] = 'late-task'     # the launch records its task
                self.assertEqual(self.run_at(sf.CLAIM_S), [])
                self.assertEqual(sf.read_json(os.path.join(self.q, 'started', 'w1.json'))['taskId'], 'late-task')
                self.assertEqual(list(self.w.api.by_request.values()), ['late-task'])

    def test_a_malformed_marker_of_a_cancelled_item_frees_its_slot_and_its_parent_is_told_once(self):
        for broken in ({'target': 'x'}, {'requestId': None}):
            with self.subTest(broken):
                self.setUp()
                self.cfg['machines']['local']['maxAgents'] = 1
                path = self.item('w1')
                with patch.object(self.w.api, 'start', side_effect=Crash()), self.assertRaises(Crash):
                    self.run_filler()
                os.remove(path)
                marker = os.path.join(self.state, 'inflight', 'w1.json')
                self.write('state/inflight/w1.json', json.dumps(dict(sf.read_json(marker), **broken)))
                self.item('w2')
                self.run_at(sf.CLAIM_S - 1)                   # its task may still show: the slot is kept
                self.assertEqual((self.started_ids(), self.w.api.notified), ([], []))
                for seconds in (sf.CLAIM_S, sf.CLAIM_S + 15, 2 * sf.CLAIM_S):
                    self.assertEqual(self.run_at(seconds), ['w1.json'])        # kept: its id stays taken
                self.assertEqual(self.started_ids(), ['w2'])
                self.assertEqual([(p, f'delete {marker}' in t) for p, _, t in self.w.api.notified],
                                 [('thread-orch', True)])

    def test_a_failed_lookup_after_the_claim_ends_keeps_the_marker(self):
        path = self.item('w1')
        with patch.object(self.w.api, 'start', side_effect=Crash()), self.assertRaises(Crash):
            self.run_filler()
        os.remove(path)
        failed = {'state': 'refused', 'code': 'orchestration_error', 'message': 'the lookup failed'}
        with patch.object(self.w.api, 'start', return_value=failed) as asked:
            for seconds in (sf.CLAIM_S, 3 * sf.CLAIM_S):
                self.assertEqual(self.run_at(seconds), ['w1.json'])
            self.assertEqual([c.args[0].get('lookupOnly') for c in asked.call_args_list], [True, True])
        self.assertFalse(any('has no task' in l for l in self.log_lines()))
        self.assertEqual(self.run_at(3 * sf.CLAIM_S + 15), [])        # a clear "not_found" ends it

    def test_the_claim_of_a_marker_without_a_usable_last_ask_counts_from_when_its_item_was_seen_gone(self):
        for asked in (None, 'x', '2027-11-21T12:00:00Z'):      # from before askedAt, broken, the clock was set back
            with self.subTest(asked):
                self.setUp()
                path = self.item('w1')
                with patch.object(self.w.api, 'start', side_effect=Crash()), self.assertRaises(Crash):
                    self.run_filler()
                os.remove(path)
                marker = os.path.join(self.state, 'inflight', 'w1.json')
                intent = {k: v for k, v in sf.read_json(marker).items() if k not in ('askedAt', 'at')}
                self.write('state/inflight/w1.json', json.dumps(dict(intent, askedAt=asked) if asked else intent))
                self.assertEqual(self.run_at(2000), ['w1.json'])
                self.assertEqual(self.run_at(2000 + sf.CLAIM_S - 1), ['w1.json'])
                self.assertEqual(self.run_at(2000 + sf.CLAIM_S), [])

    def test_a_crash_at_each_boundary_of_a_start_resumes_once_at_the_next_tick(self):
        real = {'replace': os.replace, 'remove': os.remove}
        at = 0
        while True:
            self.setUp()
            self.item('w1')
            left = [at]

            def step():
                left[0] -= 1
                if left[0] < 0:
                    raise Crash()
            start = self.w.api.start

            def asked(body):
                step()                              # killed before T3 got it
                ans = start(body)
                step()                              # killed before the answer was kept
                return ans
            with patch.object(os, 'replace', lambda *a: (step(), real['replace'](*a))), \
                    patch.object(os, 'remove', lambda *a: (step(), real['remove'](*a))), \
                    patch.object(self.w.api, 'start', asked):
                try:
                    sf.run_once(self.cfg, self.w, if_due=True)
                    break                           # past the last boundary
                except Crash:
                    pass
            for seconds in (15, 30, 45):
                self.w.now = lambda s=seconds: NOW + datetime.timedelta(seconds=s)
                sf.run_once(self.cfg, self.w, if_due=True)
            with self.subTest(boundary=at):
                self.assertEqual(len(self.w.api.by_request), 1)
                self.assertEqual(self.started_ids(), ['w1'])
                self.assertEqual([os.listdir(os.path.join(self.state, d)) for d in ('inflight', 'requests')], [[], []])
                self.assertFalse(os.path.exists(os.path.join(self.q, 'w1.json')))
            at += 1
        self.assertGreater(at, 8)

    def test_a_second_run_while_one_holds_the_lock_does_nothing(self):
        self.item('w1')
        os.makedirs(self.state, exist_ok=True)
        fd = os.open(os.path.join(self.state, 'filler.lock'), os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            self.assertEqual(self.run_filler(), 0)
        finally:
            os.close(fd)
        self.assertEqual(self.w.api.starts, [])


class IfDue(Base):
    """`run --if-due`, the timer's form: a tick asks no one until something changed or the time came."""

    def setUp(self):
        super().setUp()
        self.cfg['idleAlarm'] = {'enabled': False, 'passes': 1}
        self.ended = self.write('agent-ended.json', '{}')
        self.cfg['wake'] = {'files': [self.ended], 'waitSeconds': 60, 'reconcileSeconds': 300}
        self.asked = []
        children = self.w.api.children
        self.w.api.children = lambda parent: self.asked.append(parent) or children(parent)

    def tick(self, seconds):
        """Whether the tick that many seconds after NOW made a run."""
        self.w.now = lambda: NOW + datetime.timedelta(seconds=seconds)
        n = len(self.asked)
        sf.run_once(self.cfg, self.w, if_due=True)
        return len(self.asked) > n

    def touch(self, path):
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

    def test_an_empty_queue_runs_only_on_work_an_ended_child_or_the_slow_check(self):
        self.assertTrue(self.tick(0))
        before = self.snapshot()
        self.assertFalse(any(self.tick(s) for s in range(15, 300, 15)))
        self.assertEqual(self.snapshot(), before)
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('next run: at the latest 2026-11-21T12:05:00Z (nothing waits)', out.getvalue())
        self.assertTrue(self.tick(300))
        self.touch(self.ended)
        self.assertTrue(self.tick(315))
        self.assertFalse(self.tick(330))
        self.item('w1')
        self.assertTrue(self.tick(345))
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertFalse(self.tick(360))             # its own writes wake nothing
        self.assertTrue(self.tick(0))                # the clock was set back

    def test_a_change_while_a_run_goes_on_is_not_lost(self):
        children = self.w.api.children
        self.w.api.children = lambda parent: self.touch(self.ended) or children(parent)
        self.assertTrue(self.tick(0))
        self.w.api.children = children
        self.assertTrue(self.tick(15))
        self.assertFalse(self.tick(30))

    def test_a_declared_hold_waits_quietly_then_one_resume(self):
        self.cfg['wake']['waitSeconds'] = 7200
        hold = self.write('state/holds/claudeAgent.json', json.dumps({'until': '2026-11-21T13:00:00Z'}))
        self.item('w1')
        self.assertTrue(self.tick(0))
        self.assertFalse(self.tick(3585))
        self.meter('claudeAgent', 40, age_min=-59)
        self.assertTrue(self.tick(3600))             # it ends
        self.assertEqual((self.started_ids(), len(self.w.api.by_request)), (['w1'], 1))
        self.assertFalse(self.tick(3615))
        self.write('state/holds/claudeAgent.json', json.dumps({'until': '2026-11-21T16:00:00Z'}))
        self.item('w2')
        self.assertTrue(self.tick(3630))
        self.assertFalse(self.tick(3645))
        os.remove(hold)                              # or it is lifted early
        self.assertTrue(self.tick(3660))
        self.assertFalse(self.tick(3675))
        self.assertEqual((self.started_ids(), len(self.w.api.by_request)), (['w1', 'w2'], 2))

    def test_a_waiting_item_a_stopped_run_and_a_broken_record_are_due(self):
        self.w.prs[7] = dict(green(), checks=[])
        self.item('w1', readyWhen={'type': 'pr-green', 'pr': 7})
        self.assertTrue(self.tick(0))
        self.assertFalse(self.tick(45))
        self.w.prs[7] = green()
        self.assertTrue(self.tick(60))               # GitHub sends no event: the short gap finds it
        self.assertEqual(self.started_ids(), ['w1'])
        self.w.api.down = True
        self.assertTrue(self.tick(360))              # T3 down: nothing finished, so each tick tries
        self.assertTrue(self.tick(375))
        self.w.api.down = False
        self.assertTrue(self.tick(390))
        self.assertFalse(self.tick(405))
        for text in ('', '[]', '{"at": "x", "nextAt": 1, "marks": {}}'):
            self.write('state/wake.json', text)
            self.assertTrue(self.tick(405), text)

    def test_a_stopped_marker_keeps_the_slow_check_and_a_plain_run_leaves_no_record(self):
        self.write('state/inflight/w9.json', json.dumps({'item': {'id': 'w9'}, 'machine': 'local', 'stopped': {
            'code': sf.MALFORMED_MARKER, 'message': 'missing or invalid requestId', 'at': '2026-11-21T12:00:00Z'}}))
        self.assertTrue(self.tick(0))
        self.assertFalse(self.tick(60))              # only a person clears it: nothing waits on a run
        self.assertTrue(self.tick(300))
        sf.run_once(self.cfg, self.w)                # the unit went back to plain `run`
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertNotIn('next run:', out.getvalue())

    def test_a_run_that_stops_after_its_start_is_due_at_the_next_tick(self):
        self.assertTrue(self.tick(0))
        self.item('w1')
        with patch.object(sf.Filler, 'idle_check', side_effect=sf.ApiError('T3 stopped')):
            self.assertTrue(self.tick(15))
        self.assertEqual(self.started_ids(), ['w1'])         # its file and marker are gone: the old marks again
        self.assertTrue(self.tick(30))
        self.assertFalse(self.tick(45))

    def test_a_hold_that_ends_while_a_run_goes_on_is_due_at_the_next_tick(self):
        self.write('state/holds/claudeAgent.json', json.dumps({'until': '2026-11-21T12:00:10Z'}))
        self.item('w1')

        def slow(*_):
            self.w.now = lambda: NOW + datetime.timedelta(seconds=12)
        with patch.object(sf.Filler, 'idle_check', slow):
            self.assertTrue(self.tick(0))
        self.assertEqual(self.started_ids(), [])
        self.assertTrue(self.tick(15))
        self.assertEqual(self.started_ids(), ['w1'])

    def test_autostep_wakes_at_its_next_sweep(self):
        with patch.object(sf.Filler, 'autostep_cfg', return_value=({'everyMinutes': 2}, None)), \
                patch.object(sf.Filler, 'autostep'):
            self.assertTrue(self.tick(0))
            self.assertFalse(self.tick(105))
            self.assertTrue(self.tick(120))

    def test_a_repeating_item_wakes_at_its_next_run(self):
        self.cfg['wake']['reconcileSeconds'] = 3600
        self.item('sweep', kind='other', folder=os.path.join(self.tmp, 'backlog'), repeat=10)
        self.assertTrue(self.tick(0))
        self.w.api.live.clear()                      # that run ended
        self.touch(self.ended)
        self.assertTrue(self.tick(120))
        self.assertFalse(self.tick(585))
        self.assertTrue(self.tick(600))
        self.assertEqual(self.started_ids(), ['sweep.r1', 'sweep.r2'])


class OfflineMachines(Base):
    """A machine T3 already lists as unreachable, parked by hand, or gone from the config: nothing is asked
    there, its in-flight starts wait for it (never started elsewhere), and the log says so once each way."""

    def to_north(self):
        return [b for b in self.w.api.starts if b['task']['target'].get('environmentId') == 'env-north']

    def pin_to_north(self, iid='w1'):
        """A start on north with no clear answer (it stopped answering): the marker pins it there."""
        self.cfg['machines']['local']['maxAgents'] = 0
        self.w.api.refuse_next = [('orchestration_error', 'north did not answer at https://north:3773.')]
        self.item(iid, kind='other', machines=['north', 'local'])
        self.run_filler()
        self.assertEqual(len(self.to_north()), 1)
        self.assertEqual(sorted(os.listdir(os.path.join(self.state, 'inflight'))), [iid + '.json'])
        self.cfg['machines']['local']['maxAgents'] = 3

    def offline_lines(self):
        return [l for l in self.log_lines() if ' offline: ' in l or ' back online' in l]

    def test_offline_children_and_pinned_starts_count_for_one_grace_then_only_the_request_stays_pinned(self):
        self.cfg['maxAgentsPerAccount'] = {'claudeAgent': 2}
        self.pin_to_north()
        self.w.api.link_status = {'env-north': 'unreachable'}
        self.w.api.live = [{'taskId': 'manual', 'live': True, 'environmentId': 'env-north',
                            'providerInstanceId': 'claudeAgent'}]
        self.item('next', machines=['local'])
        for seconds in (0, sf.CLAIM_S - 1, sf.CLAIM_S):
            self.w.now = lambda: NOW + datetime.timedelta(seconds=seconds)
            self.run_filler()
            self.assertEqual(self.started_ids(), ['next'] if seconds == sf.CLAIM_S else [])
        self.assertEqual(len(self.to_north()), 1)
        self.w.api.link_status = {}
        self.run_filler()
        self.assertTrue(self.to_north()[-1].get('lookupOnly'))
        self.assertEqual(self.started_ids(), ['next'])

    def test_the_claim_of_a_cancelled_item_does_not_count_time_its_machine_is_offline(self):
        self.pin_to_north()
        os.remove(os.path.join(self.q, 'w1.json'))
        self.w.api.link_status = {'env-north': 'unreachable'}
        self.w.now = lambda: NOW + datetime.timedelta(seconds=2 * sf.CLAIM_S)
        self.run_filler()
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), ['w1.json'])
        self.w.api.link_status = {}
        self.run_filler()                             # back: the claim starts again, a late record can still come
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), ['w1.json'])
        self.w.now = lambda: NOW + datetime.timedelta(seconds=3 * sf.CLAIM_S + 1)
        self.run_filler()
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        self.assertEqual(self.started_ids(), [])

    def test_the_claim_of_a_still_queued_item_does_not_count_time_its_machine_is_offline(self):
        for case in ('parent archived', 'cancelled before it is back', 'stopped, then cancelled'):
            with self.subTest(case):
                self.setUp()
                self.pin_to_north()
                path, marker = os.path.join(self.q, 'w1.json'), os.path.join(self.state, 'inflight', 'w1.json')
                if case.startswith('stopped'):
                    self.write('state/inflight/w1.json', json.dumps(dict(sf.read_json(marker), stopped={
                        'code': 'bad_request', 'message': 'x', 'at': '2026-11-21T12:00:00Z'})))
                self.w.api.link_status = {'env-north': 'unreachable'}
                self.w.now = lambda: NOW + datetime.timedelta(seconds=2 * sf.CLAIM_S)
                self.run_filler()                             # offline, and the item still waits in its file
                if case == 'parent archived':
                    self.w.api.gone, self.w.api.own = {'thread-orch'}, {'thread-new': []}
                    self.cfg['parentThreadId'] = 'thread-new'
                else:
                    os.remove(path)
                self.w.api.link_status = {}
                self.w.now = lambda: NOW + datetime.timedelta(seconds=3 * sf.CLAIM_S - 1)
                self.run_filler()                             # back: no task yet, its late record can still come
                self.assertTrue(os.path.exists(marker))
                self.w.api.by_request[self.to_north()[0]['requestId']] = 'late-task'
                self.run_filler()
                self.assertEqual(sf.read_json(os.path.join(self.q, 'started', 'w1.json'))['taskId'], 'late-task')
                self.assertEqual(len({b['requestId'] for b in self.w.api.starts}), 1)

    def test_a_malformed_marker_whose_item_and_machine_are_gone_is_stopped_and_its_parent_is_told_once(self):
        self.pin_to_north()
        os.remove(os.path.join(self.q, 'w1.json'))
        del self.cfg['machines']['north']
        marker = os.path.join(self.state, 'inflight', 'w1.json')
        self.write('state/inflight/w1.json', json.dumps(dict(sf.read_json(marker), requestId=None)))
        self.run_filler()
        self.run_filler()
        self.assertEqual(sf.read_json(marker)['stopped']['code'], sf.MALFORMED_MARKER)      # kept: its id stays taken
        self.assertEqual([(p, f'delete {marker}' in t) for p, _, t in self.w.api.notified], [('thread-orch', True)])

    def test_an_unreachable_machine_is_not_asked_and_logged_once_each_way(self):
        self.pin_to_north()
        self.w.api.link_status = {'env-north': 'unreachable'}
        self.item('w2', kind='other', machines=['north'])
        for minutes in (2, 5, 20, 60):
            self.w.now = lambda m=minutes: NOW + datetime.timedelta(minutes=m)
            self.run_filler()
        self.assertEqual(len(self.to_north()), 1)                             # never asked again meanwhile
        self.assertEqual(len(os.listdir(os.path.join(self.state, 'inflight'))), 1)   # the marker stays
        self.assertEqual([b['task']['target'].get('environmentId') for b in self.w.api.starts], ['env-north'])
        self.assertEqual(self.started_ids(), [])                              # w1 never started elsewhere
        self.assertEqual(len(self.offline_lines()), 1, self.offline_lines())
        self.assertIn('north offline: unreachable', self.offline_lines()[0])
        # Back: the left-over start is looked up there by its request id, which resolves it; then w2 starts.
        rid = json.load(open(os.path.join(self.state, 'inflight', 'w1.json')))['requestId']
        self.w.api.by_request[rid] = 'remote-task'
        self.w.api.link_status = {}
        self.w.now = lambda: NOW + datetime.timedelta(minutes=90)
        self.meter('claude-north', 40, age_min=-85)                         # a fresh reading by then
        self.run_filler()
        self.assertEqual(self.to_north()[1]['requestId'], rid)
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        self.assertEqual(json.load(open(os.path.join(self.q, 'started', 'w1.json')))['taskId'], 'remote-task')
        self.assertEqual(self.started_ids(), ['w1', 'w2'])
        self.assertEqual(len(self.offline_lines()), 2)
        self.assertIn('north back online', self.offline_lines()[1])

    def test_an_offline_machine_is_left_out_of_the_idle_alarm(self):
        self.cfg['idleAlarm'] = {'passes': 1}
        self.cfg['machines']['local']['maxAgents'] = 0
        self.w.api.link_status = {'env-north': 'unreachable'}
        self.run_filler()
        self.assertEqual(self.w.api.notified, [])
        self.assertEqual(json.load(open(os.path.join(self.state, 'idle.json')))['machines'], {})
        self.w.api.link_status = {}
        self.run_filler()
        self.assertEqual(len(self.w.api.notified), 1)
        self.assertIn('north', self.w.api.notified[0][2])

    def test_a_machine_parked_by_hand_is_skipped_without_asking_t3(self):
        self.cfg['machines']['north']['offline'] = True
        self.cfg['machines']['local']['maxAgents'] = 0
        self.item('w1', kind='other', machines=['north'])
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertEqual(self.w.api.links_asked, 0)        # no linked machine left to ask about
        self.assertEqual(len(self.offline_lines()), 1)
        self.assertIn('north offline: parked by hand', self.offline_lines()[0])
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('north: offline (last run): parked by hand', out.getvalue())
        self.assertNotIn('north: 0/2 agents', out.getvalue())

    def test_a_machine_gone_from_the_config_keeps_its_starts_and_does_not_crash(self):
        self.pin_to_north()
        del self.cfg['machines']['north']
        self.item('w2', kind='other', machines=['local'])
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(len(self.to_north()), 1)
        self.assertEqual(sorted(os.listdir(os.path.join(self.state, 'inflight'))), ['w1.json'])   # kept
        self.assertEqual(self.started_ids(), ['w2'])                          # w2 ran on local; w1 waits
        self.assertEqual(len(self.offline_lines()), 1)
        self.assertIn('north offline: not in the config', self.offline_lines()[0])

    def test_a_t3_without_the_links_route_asks_every_machine_as_before(self):
        self.w.api.link_status = None
        self.cfg['machines']['local']['maxAgents'] = 0
        self.item('w1', kind='other', machines=['north'])
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(sum('link status unknown' in l for l in self.log_lines()), 1)


class Quiet(Base):
    def test_a_second_run_with_nothing_new_writes_nothing(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['machines']['local']['maxAgents'] = 1
        self.w.prs[7] = {'state': 'OPEN', 'headRefOid': HEAD, 'checks': []}
        self.item('w1', mtime=1000)
        self.item('w2', mtime=1001)
        self.item('w3', readyWhen={'type': 'pr-green', 'pr': 7})
        self.write('queue/bad.json', '{')
        self.write('queue/lens-watch/pr7.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'code'}]}))
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        before, lines = self.snapshot(), self.log_lines()
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.log_lines(), lines)
        self.assertEqual(self.snapshot(), before)

    def test_a_reason_that_changes_is_logged_again(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.w.prs[7] = {'state': 'OPEN', 'headRefOid': HEAD, 'checks': []}
        self.item('w1', readyWhen={'type': 'pr-merged', 'pr': 7})
        self.run_filler()
        self.w.prs[7]['state'] = 'CLOSED'
        self.run_filler()
        self.run_filler()
        waits = [l for l in self.log_lines() if 'waiting w1' in l]
        self.assertEqual(len(waits), 2)


class BrokenQueueFiles(Base):
    def test_a_cancelled_id_left_in_the_queue_is_moved_not_started(self):
        path = self.item('gone')
        self.item('kept')
        cancelled = os.path.join(self.tmp, 'cancelled', 'gone.json')
        os.makedirs(os.path.dirname(cancelled))
        shutil.copy(path, cancelled)
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['kept'])
        self.assertFalse(os.path.exists(path))
        self.assertTrue(os.path.exists(cancelled))
        self.assertEqual(sum('not starting gone: it was cancelled' in x for x in self.log_lines()), 1)

    def test_empty_broken_and_incomplete_files_are_refused_and_kept(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['machines']['local']['maxAgents'] = 1
        self.write('queue/empty.json', '')
        self.write('queue/notjson.json', '{"id": ')
        self.write('queue/list.json', '[1, 2]')
        with open(os.path.join(self.q, 'bad-encoding.json'), 'wb') as f:
            f.write(b'\xff')
        self.write('queue/wrongid.json', json.dumps({'id': 'other', 'title': 't', 'kind': 'writer', 'brief': '/x'}))
        self.write('queue/nokind.json', json.dumps({'id': 'nokind', 'title': 't', 'brief': self.rules}))
        self.write('queue/nobrief.json', json.dumps({'id': 'nobrief', 'title': 't', 'kind': 'writer',
                                                     'brief': os.path.join(self.tmp, 'gone.md')}))
        self.write('blank.md', '')
        self.write('queue/blankbrief.json', json.dumps({'id': 'blankbrief', 'title': 't', 'kind': 'writer',
                                                        'brief': os.path.join(self.tmp, 'blank.md')}))
        bad_fields = (
            ('a-ready-string', 'readyWhen', 'now'),
            ('a-ready-list', 'readyWhen', []),
            ('a-ready-null', 'readyWhen', None),
            ('bad-pr', 'readyWhen', {'type': 'pr-green', 'pr': True}),
            ('bad-head', 'readyWhen', {'type': 'pr-green', 'pr': 7, 'head': 123}),
            ('bad-machine', 'machines', ['south']),
            ('bad-machine-entry', 'machines', [{}]),
            ('bad-kind', 'kind', ['writer']),
            ('bad-target', 'target', 'worker'),
            ('bad-prompt', 'prompt', {}),
            ('bad-model', 'model', []),
            ('bad-parent', 'parentThreadId', '\ud800'),
            ('bad-priority', 'priority', float('nan')),
            ('bad-brief', 'brief', '/bad\x00path'),
        )
        for name, field, value in bad_fields:
            self.item(name, **{field: value})
        self.item('directory-brief', brief=os.path.dirname(self.rules))
        names = sorted(os.listdir(self.q))
        self.item('valid', readyWhen={'type': 'none'})
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['valid'])
        self.assertEqual(len(self.w.api.starts), 1)
        self.assertEqual(sorted(n for n in os.listdir(self.q) if n.endswith('.json')), names)
        reasons = [('empty', 'empty file'), ('notjson', 'not JSON'), ('list', 'not a JSON object'),
                   ('wrongid', '"id" must equal the file name'), ('nokind', '"kind" must be one of'),
                   ('nobrief', 'is missing'), ('blankbrief', 'is empty'),
                   ('bad-encoding', 'file is not valid text'), ('directory-brief', 'is not a regular file')]
        reasons.extend((name, f'"{field}" must') for name, field, _ in bad_fields)
        for name, why in reasons:
            refusals = [l for l in self.log_lines() if f'refused {name}.json: ' in l]
            self.assertEqual(len(refusals), 1, name)
            self.assertIn(why, refusals[0])
            self.assertTrue(refusals[0].endswith('; kept'))
        before = self.snapshot()
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.snapshot(), before)

    def test_invalid_inline_brief_is_refused_once_and_other_work_can_start(self):
        self.item('broken-brief', priority=10, machines=['north'])
        brief = os.path.join(self.tmp, 'briefs', 'broken-brief.md')
        with open(brief, 'wb') as f:
            f.write(b'\xff')
        self.item('valid', machines=['north'])
        for _ in range(2):
            self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['valid'])
        self.assertEqual(len([line for line in self.log_lines() if 'refused broken-brief on north' in line]), 1)
        self.assertTrue(os.path.isfile(os.path.join(self.q, 'broken-brief.json')))
        self.w.api.live.clear()
        self.write('briefs/broken-brief.md', 'Fixed brief.\n')
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['broken-brief', 'valid'])

    def test_a_deleted_item_during_collection_leaves_other_work_eligible(self):
        backlog = os.path.join(self.tmp, 'backlog')
        disappeared = {self.item('gone'), self.item('gone-backlog', folder=backlog)}
        self.item('valid')
        self.item('valid-backlog', folder=backlog)
        getmtime = os.path.getmtime

        def mtime(path):
            if path in disappeared:
                os.unlink(path)
            return getmtime(path)

        with patch.object(sf.os.path, 'getmtime', side_effect=mtime):
            self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['valid', 'valid-backlog'])

    def test_a_brief_deleted_after_queueing_is_refused_until_it_returns(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.item('w1')
        brief = os.path.join(self.tmp, 'briefs', 'w1.md')
        os.rename(brief, brief + '.away')
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        os.rename(brief + '.away', brief)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])

    def test_missing_queue_folder_and_bad_config(self):
        shutil.rmtree(self.q)
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.w.api.starts, [])
        cfg = self.write('cfg.json', '{"queueDir": "/q"}')
        with self.assertRaises(sf.ConfigError):
            sf.load_config(cfg)
        r = subprocess.run([sys.executable, '-I', '-B', BIN, '--config', cfg], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn('"stateDir" is required', r.stderr)
        lib = {'id': 'thread-lib', 'repo': 'example/lib', 'ciCheck': 'CI / test'}
        for bad in ({'parents': [{'name': 'no id'}]}, {'parents': 'thread-a'}, {'idleAlarm': {'to': 'thread-a'}},
                    {'parents': [{'id': 'thread-lib', 'ciCheck': 'CI / test'}]},             # a name without its repo
                    {'parents': [dict(lib, ciCheck=' ')]},
                    {'parents': [lib, dict(lib, id='thread-lib2', ciCheck='build')]},         # one repo, two names
                    {'parents': [dict(lib, repo='Example/App')]},                      # not the config's own name
                    {'hostedJobsGhAs': 'example/app'}, {'hostedJobsGhAs': ['*']},
                    {'runCap': 5}, {'runCap': {'maxHostedJobsPerHour': 0}},
                    {'runCap': {'maxHostedJobsPer10Minutes': 5001}}, {'runCap': {'hostedJobsPerWriter': 501}},
                    {'runCap': {'maxHostedJobsPerHour': '40'}}, {'runCap': {'perHour': 40}},
                    {'runCap': {'maxHoldMinutes': 0}}, {'runCap': {'maxHoldMinutes': 1441}},
                    {'runCap': {'maxHoldMinutes': True}}):
            with self.subTest(bad=bad):
                with self.assertRaises(sf.ConfigError):
                    sf.load_config(self.write('cfg.json', json.dumps(dict(self.cfg, **bad))))

    def test_an_item_whose_id_was_already_started_is_refused(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.item('w1')
        self.run_filler()
        self.item('w1')
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 1)
        self.assertTrue(any('refused w1.json: started/w1.json exists' in l for l in self.log_lines()))

    def test_a_queued_id_whose_started_task_failed_or_cancelled_starts_again_under_a_new_run_id(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['idleAlarm'] = {'enabled': False}
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        orig_rec = sf.read_json(os.path.join(self.q, 'started', 'w1.json'))

        # Task failed with no live child: re-queued id starts under a new run id, old record kept, queue file gone.
        self.w.api.live[0]['status'], self.w.api.live[0]['live'] = 'failed', False
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w1.r2'])
        self.assertFalse(os.path.exists(os.path.join(self.q, 'w1.json')))
        self.assertEqual(sf.read_json(os.path.join(self.q, 'started', 'w1.json')), orig_rec)
        r2_rec = sf.read_json(os.path.join(self.q, 'started', 'w1.r2.json'))
        self.assertEqual(r2_rec.get('retryOf'), 'w1')
        self.assertNotEqual(r2_rec['requestId'], orig_rec['requestId'])

        # Cancelled task + crash half-way during retry: recovers w1.r3, never starts w1.r4, removes queue/w1.json.
        self.w.api.live[1]['status'], self.w.api.live[1]['live'] = 'cancelled', False
        self.item('w1')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.assertTrue(os.path.exists(os.path.join(self.state, 'inflight', 'w1.r3.json')))
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w1.r2', 'w1.r3'])
        self.assertFalse(os.path.exists(os.path.join(self.q, 'w1.json')))
        self.assertEqual(len(self.w.api.by_request), 3)

        # Completed task: refused (never started again).
        self.w.api.live[2]['status'], self.w.api.live[2]['live'] = 'completed', False
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w1.r2', 'w1.r3'])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))
        os.remove(os.path.join(self.q, 'w1.json'))

        # Failed status but child still live: refused (never runs twice while live).
        self.item('w2')
        self.run_filler()
        self.w.api.live[-1]['status'], self.w.api.live[-1]['live'] = 'failed', True
        self.item('w2')
        self.run_filler()
        self.assertNotIn('w2.r2', self.started_ids())
        os.remove(os.path.join(self.q, 'w2.json'))

        # Started task unknown to T3 (not listed): fail closed, refused.
        self.w.api.live.clear()
        self.item('w3')
        self.run_filler()
        self.w.api.live.clear()
        self.item('w3')
        self.run_filler()
        self.assertNotIn('w3.r2', self.started_ids())

    def test_retry_fails_closed_on_t3_error_live_retry_corrupt_parent_and_normalizes_retry_id(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['idleAlarm'] = {'enabled': False}

        # Live retry (w1.r2 running while w1 failed) blocks w1.r3.
        self.item('w1')
        self.run_filler()
        self.w.api.live[0]['status'], self.w.api.live[0]['live'] = 'failed', False
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w1.r2'])
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w1.r2'])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))

        # T3 status-read error on a started/ collision aborts pass and never retries.
        self.w.api.live[1]['status'], self.w.api.live[1]['live'] = 'failed', False
        self.w.api.down = True
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['w1', 'w1.r2'])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))
        self.w.api.down = False
        os.remove(os.path.join(self.q, 'w1.json'))

        # Queueing a retry run id directly (w1.r2) normalizes to root id (w1.r3 with retryOf='w1', never w1.r2.r2).
        self.item('w1.r2')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w1.r2', 'w1.r3'])
        self.assertNotIn('w1.r2.r2', self.started_ids())
        self.assertEqual(sf.read_json(os.path.join(self.q, 'started', 'w1.r3.json')).get('retryOf'), 'w1')
        self.assertFalse(os.path.exists(os.path.join(self.q, 'w1.r2.json')))

        # Queueing w1.r2 when root w1 completed must refuse (checks full family).
        self.w.api.live[0]['status'], self.w.api.live[0]['live'] = 'completed', False
        self.w.api.live[2]['status'], self.w.api.live[2]['live'] = 'failed', False
        self.item('w1.r2')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w1.r2', 'w1.r3'])
        os.remove(os.path.join(self.q, 'w1.r2.json'))

        # Corrupt/malformed parentThreadId in started/ fails closed on that item without crashing the pass.
        self.write('queue/started/badp.json', json.dumps({'id': 'badp', 'taskId': 't-bad', 'parentThreadId': 123}))
        self.write('queue/started/badp2.json', json.dumps({'id': 'badp2', 'taskId': 't-bad2',
                                                           'parentThreadId': ' bad '}))
        self.item('badp')
        self.item('badp2')
        self.item('good')
        self.assertEqual(self.run_filler(), 0)
        self.assertIn('good', self.started_ids())
        self.assertNotIn('badp.r2', self.started_ids())
        self.assertNotIn('badp2.r2', self.started_ids())

        # Non-retry items whose manually chosen ids share a .r<n> stem (foo.r1 vs foo.r2) must not cross-match in
        # inflight_match(), add_problem(), or retry_run_id_for().
        f = sf.Filler(self.cfg, self.w)
        q_r1 = os.path.join(self.q, 'foo.r1.json')
        q_r2 = os.path.join(self.q, 'foo.r2.json')
        self.write('state/inflight/foo.r1.json', json.dumps({
            'item': {'id': 'foo.r1', 'kind': 'writer', 'title': 'Manual r1'},
            'machine': 'local', 'requestId': 'req-r1', 'parentThreadId': 'thread-orch', 'from': q_r1,
        }))
        self.assertIsNone(sf.inflight_match(f.inflight_dir, 'foo.r2', q_r2))
        self.assertIsNone(sf.inflight_match(f.inflight_dir, 'foo.r2'))
        self.assertIsNotNone(sf.inflight_match(f.inflight_dir, 'foo.r1'))
        self.assertEqual(f.retry_run_id_for('foo.r2', q_r2), 'foo.r2.r2')
        brief = self.write('briefs/foo-r2.md', 'Do work.\n')
        raw_r2 = json.dumps({'id': 'foo.r2', 'title': 'Manual r2', 'kind': 'writer', 'brief': brief,
                             'ownerChoices': {'type': 'none', 'reason': 'Retry.'}})
        self.assertEqual(sf.add(self.cfg, raw_r2, check=True, world=self.w, out=io.StringIO(), err=io.StringIO()), 0)
        # Explicit retryOf marker still matches its root id.
        self.write('state/inflight/bar.r2.json', json.dumps({
            'item': {'id': 'bar.r2', 'retryOf': 'bar', 'kind': 'writer', 'title': 'Retry of bar'},
            'machine': 'local', 'requestId': 'req-bar2', 'parentThreadId': 'thread-orch',
            'from': os.path.join(self.q, 'bar.json'),
        }))
        self.assertIsNotNone(sf.inflight_match(f.inflight_dir, 'bar'))
        os.remove(os.path.join(self.state, 'inflight', 'foo.r1.json'))
        os.remove(os.path.join(self.state, 'inflight', 'bar.r2.json'))


class RefusedFiles(Base):
    def test_a_refused_hand_written_file_is_told_once_per_content_to_its_parent(self):
        self.cfg['parents'] = [{'id': 'thread-sub'}]
        self.cfg['idleAlarm'] = {'enabled': False}
        self.w.api.own['thread-sub'] = []
        old = NOW.timestamp() - sf.REFUSED_TELL_S
        self.item('new', kind='writr', mtime=NOW.timestamp())        # may still be being written
        path = self.item('bad', kind='writr', parentThreadId='thread-sub', mtime=old)
        broken = self.write('queue/broken.json', '{"id": ')
        os.utime(broken, (old, old))
        self.run_filler()
        self.run_filler()
        self.assertEqual([(to, '"kind" must be one of' in text, 'not JSON' in text)
                          for to, _, text in self.w.api.notified],
                         [('thread-sub', True, False), ('thread-orch', False, True)])
        self.item('bad', kind='wrong', parentThreadId='thread-sub', mtime=old)
        self.run_filler()
        self.assertEqual(len(self.w.api.notified), 3)
        self.assertTrue(os.path.exists(path))

    def test_a_refused_file_with_a_time_far_ahead_is_told_at_once(self):
        self.cfg['idleAlarm'] = {'enabled': False}
        self.item('soon', kind='writr', mtime=NOW.timestamp() + 30)     # clocks differ a little: maybe being written
        self.item('ahead', kind='writr', mtime=NOW.timestamp() + 365 * 86400)
        self.run_filler()
        self.assertEqual(['ahead.json' in text for _, _, text in self.w.api.notified], [True])

    def test_a_refused_already_started_queue_file_is_told_to_its_parent(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['idleAlarm'] = {'enabled': False}
        self.item('w1')
        self.run_filler()
        self.w.api.live[0]['status'], self.w.api.live[0]['live'] = 'completed', False
        old = NOW.timestamp() - sf.REFUSED_TELL_S
        self.item('w1', mtime=old)
        self.run_filler()
        self.run_filler()
        self.assertEqual(len(self.w.api.notified), 1)
        self.assertIn('w1.json is refused', self.w.api.notified[0][2])
        self.assertIn('started/w1.json exists', self.w.api.notified[0][2])


class AddItem(Base):
    """`slot-filler add`: an item is checked with the timer's own rules when it is added, not later at a start."""

    def spec(self, iid, kind='writer', **extra):
        brief = self.write(f'briefs/{iid}.md', f'Brief for {iid}.\n')
        it = {'id': iid, 'title': f'Task {iid}', 'kind': kind, 'brief': brief,
              'ownerChoices': {'type': 'none', 'reason': 'Routine maintenance.'}}
        it.update(extra)
        return it

    def add(self, it, **kw):
        out, err = io.StringIO(), io.StringIO()
        text = it if isinstance(it, str) else json.dumps(it)
        rc = sf.add(self.cfg, text, world=self.w, out=out, err=err, **kw)
        return rc, out.getvalue(), err.getvalue()

    def queue_names(self, d=None):
        d = d or self.q
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def test_owner_choices_required_with_actionable_guidance(self):
        self.cfg['ownerChoicesGuidance'] = 'Ask about changes to membership.'
        it = self.spec('new')
        del it['ownerChoices']
        for bad in (it, dict(it, ownerChoices={'type': 'none', 'reason': ' '}),
                    dict(it, ownerChoices={'type': 'listed', 'entries': []}),
                    dict(it, ownerChoices={'type': 'ask-first', 'question': 'When?', 'options': ['Now'], 'pick': 'Now'})):
            rc, out, err = self.add(bad)
            self.assertEqual(rc, 3)
            for s in ('ownerChoices', 'none', 'listed', 'ask-first', 'money', 'membership', 'In doubt, ask'):
                self.assertIn(s, err)
        self.assertEqual(self.queue_names(), [])

    def test_owner_choices_old_files_run_and_status_counts_all_three_folders(self):
        for iid, folder in [('q', self.q), ('b', os.path.join(self.tmp, 'backlog')),
                            ('h', os.path.join(self.q, 'held'))]:
            self.item(iid, folder=folder)
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('without ownerChoices: 3', out.getvalue())
        self.run_filler()
        self.assertEqual(self.started_ids(), ['b', 'h', 'q'])

    def test_owner_choices_old_kit_retry_across_upgrade(self):
        for iid, title in [('na-demo-20261219-pr1-a', 'Nightly audit lens demo pr1'),
                           ('care-demo-red-1-aaaaaaa', 'red #1: Fix typo')]:
            it = self.spec(iid, title=title)
            del it['ownerChoices']
            rc, out, err = self.add(it)
            self.assertEqual(rc, 0, err)
            self.assertIn('upgrade', out)
            reason = ('Routine maintenance of existing work.' if iid.startswith('care-')
                      else 'Review or repair existing work.')
            self.assertEqual(self.add(dict(it, ownerChoices={'type': 'none', 'reason': reason}))[0], 0)

    def test_owner_choices_upgraded_kit_retries_file_written_before_upgrade(self):
        iid = 'na-demo-20261219-pr1-a'
        path = self.item(iid, kind='lens', title='Nightly audit lens demo pr1')
        old = sf.read_json(path)
        new = dict(old, ownerChoices={'type': 'none', 'reason': 'Review or repair existing work.'})
        self.assertEqual(self.add(new)[0], 0)
        self.assertEqual(sf.read_json(path), old)
        self.run_filler()
        self.assertEqual(self.add(new)[0], 0)
        self.assertEqual(self.queue_names(), ['started'])

    def test_owner_choices_empty_markdown_answer_or_reasked_question_still_waits(self):
        def answer(body):
            return dict(event='commented', body=body, author_association='MEMBER')
        self.assertIsNone(sf.owner_answer([answer('**Owner decision:**  ')]))
        newer = dict(event='labeled', actor={'type': 'User'}, label={'name': 'status:needs-owner-decision'})
        self.assertIsNone(sf.owner_answer([answer('Owner decision: first'), newer]))
        text = 'Owner decision 2026-12-19: second'
        self.assertEqual(sf.owner_answer([newer, answer(text)]), text)

    def test_owner_choices_guard_refuses_add_and_check_without_echoing_matched_text(self):
        it = self.owner_project()
        self.write('patterns', 'example-confidential\nre:secret[0-9]+\n')
        for bad in (dict(it, id='example-confidential'),
                    dict(it, ownerChoices={'type': 'ask-first', 'question': 'Use secret42?',
                                           'options': ['Yes', 'No'], 'pick': 'No'})):
            for check in (True, False):
                rc, out, err = self.add(bad, check=check, as_json=check)
                self.assertEqual(rc, 3)
                self.assertIn('leak-guard', out + err)
                self.assertNotIn('secret42', out + err)
                self.assertNotIn('example-confidential', out + err)
        self.assertEqual(self.queue_names(), [])

    def test_owner_choices_guard_private_exception_and_broken_file(self):
        it = self.owner_project()
        self.assertEqual(self.add(it, check=True)[0], 0)  # missing file
        self.write('patterns', 'rows\n')
        self.guard_settings['privateRepos'] = ['example/library']
        self.assertEqual(self.add(it, check=True)[0], 3)
        self.guard_settings['privateRepos'] = ['EXAMPLE/Lib']
        self.assertEqual(self.add(it, check=True)[0], 0)
        self.write('patterns', 're:[\n')
        self.assertEqual(self.add(it, check=True)[0], 3)  # broken even for a private repo

    def test_owner_choices_guard_holds_direct_question_and_tells_parent_once(self):
        it = self.owner_project()
        it['ownerChoices'] = {'type': 'ask-first', 'question': 'Store?', 'options': ['A', 'secret42'], 'pick': 'A'}
        self.write('patterns', 'secret42\n')
        self.write('queue/job.json', json.dumps(it))
        self.run_filler()
        self.later()
        self.assertEqual((self.issues, self.started_ids()), ([], []))
        self.assertTrue(any('leak-guard' in line for line in self.log_lines()))
        self.assertEqual([p for p, _, text in self.w.api.notified if 'leak-guard' in text], ['thread-lib'])
        self.assertNotIn('secret42', str(self.w.api.notified) + str(self.log_lines()))

    def test_owner_choices_guard_rechecks_saved_comment_immediately_before_post(self):
        it = self.owner_project()
        self.assertEqual(self.add(it)[0], 0)
        original = self.w.gh_fresh

        def changed(args):
            if '/comments?' in args[1]:
                self.write('patterns', 'Rows\n')
            return original(args)

        self.w.gh_fresh = changed
        self.run_filler()
        self.later()
        self.assertEqual(self.comments, [])
        self.assertEqual(self.started_ids(), ['job'])
        self.assertEqual([p for p, _, text in self.w.api.notified if 'leak-guard' in text], ['thread-lib'])
        self.w.gh_fresh = original
        self.write('patterns', '')
        self.later()
        self.assertEqual(len(self.comments), 1)

    def test_owner_choices_mentions_are_inert_in_issues_and_comments(self):
        it = self.owner_project()
        it['ownerChoices']['entries'][0]['pick'] = '@somebody'
        self.assertEqual(self.add(it)[0], 0)
        self.run_filler()
        self.assertNotIn('@somebody', self.comments[0]['body'])
        self.assertIn('@somebody', self.w.api.starts[0]['task']['task'])
        other = dict(it, id='ask', ownerChoices={'type': 'ask-first', 'question': 'Ask @somebody?',
                                                 'options': ['@somebody', 'Skip'], 'pick': 'Skip'})
        self.assertEqual(self.add(other)[0], 0)
        self.later()
        self.assertEqual(len(self.issues), 2)
        self.assertNotIn('@somebody', str(self.issues))

    def test_owner_choices_close_answered_question_once_after_lost_close_reply(self):
        it = self.owner_project()
        it['ownerChoices'] = {'type': 'ask-first', 'question': 'Store?', 'options': ['A', 'B'], 'pick': 'A'}
        self.assertEqual(self.add(it)[0], 0)
        self.run_filler()
        self.timeline.append(dict(event='commented', body='Owner decision: B', author_association='OWNER'))
        self.lose_close = True
        self.later()
        self.later()
        self.assertEqual(self.started_ids(), ['job'])
        self.assertEqual(self.closes, [1])

    def test_owner_choices_withdrawal_never_closes_an_unrelated_issue(self):
        it = self.owner_project()
        it['ownerChoices'] = {'type': 'ask-first', 'question': 'Store?', 'options': ['A', 'B'], 'pick': 'A'}
        self.assertEqual(self.add(it)[0], 0)
        self.run_filler()
        os.remove(os.path.join(self.q, 'job.json'))
        self.issues[0]['body'] = 'Another issue'
        self.later()
        self.assertEqual(self.closes, [])

    def test_owner_choices_close_withdrawn_question_after_lost_create_reply(self):
        it = self.owner_project()
        it['ownerChoices'] = {'type': 'ask-first', 'question': 'Store?', 'options': ['A', 'B'], 'pick': 'A'}
        self.assertEqual(self.add(it)[0], 0)
        self.lost_reply = True
        self.run_filler()
        os.remove(os.path.join(self.q, 'job.json'))
        self.later()
        self.later()
        self.assertEqual(self.closes, [1])
        self.assertEqual(len(self.issues), 1)
        self.assertEqual(self.started_ids(), [])

    def test_owner_choices_return_from_parking_reopens_only_filler_closed_unanswered_issue(self):
        for case in ('unanswered', 'backlog', 'held', 'lost close', 'answered', 'answered while parked', 'closed by hand'):
            with self.subTest(case=case):
                self.setUp()
                it = self.owner_project()
                it['ownerChoices'] = {'type': 'ask-first', 'question': 'Store?', 'options': ['A', 'B'], 'pick': 'A'}
                self.assertEqual(self.add(it)[0], 0)
                self.run_filler()
                issue = self.issues[0]
                decision = dict(event='commented', body='Owner decision: B', author_association='OWNER')
                if case == 'answered':
                    self.cfg['machines']['local']['maxAgents'] = 0
                    self.timeline.append(decision)
                    self.later()
                if case == 'closed by hand':
                    issue['state'] = 'closed'
                queued = os.path.join(self.q, 'job.json')
                parked = self.write('held-later/job.json', '')
                os.replace(queued, parked)
                self.lose_close = case == 'lost close'
                self.later()
                self.assertEqual(issue['state'], 'closed')
                issue['labels'] = []
                if case == 'answered while parked':
                    self.timeline.append(decision)
                self.lose_reopen = True
                self.cfg['machines']['local']['maxAgents'] = 3
                if case == 'held':
                    self.cfg['focus'] = ['ci']
                    queued = self.write('queue/held/job.json', '')
                elif case == 'backlog':
                    queued = self.write('backlog/job.json', '')
                os.replace(parked, queued)
                self.later()
                self.later()
                self.assertEqual(len(self.issues), 1)
                if case in ('unanswered', 'backlog', 'held', 'lost close'):
                    self.assertEqual(self.reopens, [1])
                    self.assertEqual(issue['state'], 'open')
                    self.assertIn({'name': sf.OWNER_LABEL}, issue['labels'])
                else:
                    self.assertEqual(self.reopens, [])
                    self.assertEqual(issue['state'], 'closed')
                self.assertEqual(self.started_ids(), ['job'] if case.startswith('answered') else [])

    def test_owner_choices_answer_survives_a_pass_without_a_slot(self):
        it = self.owner_project()
        it['ownerChoices'] = {'type': 'ask-first', 'question': 'Store?', 'options': ['A', 'B'], 'pick': 'A'}
        self.assertEqual(self.add(it)[0], 0)
        self.run_filler()
        self.cfg['machines']['local']['maxAgents'] = 0
        self.timeline.append(dict(event='commented', body='Owner decision: B', author_association='OWNER'))
        self.later()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(self.closes, [1])
        self.owner_calls.clear()
        self.offline = True
        self.cfg['machines']['local']['maxAgents'] = 3
        self.run_filler()
        self.assertEqual(self.started_ids(), ['job'])
        self.assertIn('Owner decision: B', self.w.api.starts[0]['task']['task'])
        self.assertEqual(self.owner_calls, [])

    def owner_project(self):
        with patch.object(sys, 'path', [os.path.join(os.path.dirname(KIT), 'agent-guards', 'lib'), *sys.path]):
            from agent_guards import config
        self.guard_settings = {'patternsFile': os.path.join(self.tmp, 'patterns'), 'privateRepos': []}
        guard = patch.object(config, '_section', return_value=({'leakGuard': self.guard_settings}, None))
        guard.start()
        self.addCleanup(guard.stop)
        self.closes, self.lose_close = [], False
        self.reopens, self.lose_reopen = [], False
        self.cfg['parents'] = [{'id': 'thread-lib', 'repo': 'example/lib'}]
        self.w.api.own = {'thread-lib': []}
        self.issues, self.comments, self.timeline = [], [], []
        self.owner_calls = []
        self.offline = self.lost_reply = False

        def gh(args):
            self.assertEqual(args[0], 'api')
            endpoint = args[1].split('?')[0]
            self.assertTrue(endpoint.startswith('repos/example/lib/issues'), args)
            self.owner_calls.append(endpoint)
            if self.offline:
                raise RuntimeError('offline')
            if endpoint.endswith('/timeline'):
                return self.timeline
            rows = self.comments if endpoint.endswith('/comments') else self.issues
            if 'PATCH' in args:
                n = int(endpoint.split('/')[-1])
                if 'state=open' in args:
                    self.reopens.append(n)
                    self.issues[n-1]['state'] = 'open'
                    if self.lose_reopen:
                        self.lose_reopen = False
                        raise RuntimeError('lost reply')
                else:
                    self.assertIn('state=closed', args)
                    self.closes.append(n)
                    self.issues[n-1]['state'] = 'closed'
                    if self.lose_close:
                        self.lose_close = False
                        raise RuntimeError('lost reply')
                return self.issues[n-1]
            if endpoint.endswith('/labels'):
                self.assertIn('labels[]=' + sf.OWNER_LABEL, args)
                labels = self.issues[int(endpoint.split('/')[-2])-1]['labels']
                labels.append({'name': sf.OWNER_LABEL})
                return labels
            if 'POST' not in args:
                last = endpoint.split('/')[-1]
                return self.issues[int(last)-1] if last.isdigit() else rows
            fields = dict(x.split('=', 1) for x in args if '=' in x)
            row = dict(fields, id=len(rows)+1, number=len(rows)+1, state='open', created_at=sf.iso(self.w.now()),
                       repository_url='https://api.github.com/repos/example/lib')
            rows.append(row)
            if self.lost_reply and (rows is self.comments or 'labels[]' in fields):
                self.lost_reply = False
                raise RuntimeError('lost reply')
            return row

        self.w.gh_fresh = gh
        return self.spec('job', machines=['local'], parentThreadId='thread-lib', repo='example/lib',
                         ownerChoices={'type': 'listed', 'entries': [
                             {'choice': 'Default view', 'options': ['Grid', 'Rows'], 'pick': 'Rows'}]})

    def later(self):
        now = self.w.now() + datetime.timedelta(minutes=6)
        self.w.now = lambda: now
        self.run_filler()

    def test_owner_choices_list_survives_queue_only_restart_and_outage_after_start(self):
        it = self.owner_project()
        self.item('job', **{k: v for k, v in it.items() if k != 'id'})  # only the queue write survived
        self.offline = True
        self.run_filler()
        self.assertEqual(self.started_ids(), ['job'])
        self.offline = False
        self.later()
        self.assertEqual(len(self.comments), 1)

    def test_owner_choices_waiting_job_publishes_once_without_polling_each_tick(self):
        it = self.owner_project()
        self.cfg['machines']['local']['maxAgents'] = 0
        self.assertEqual(self.add(it)[0], 0)
        self.run_filler()
        self.assertEqual(len(self.comments), 1)
        self.owner_calls.clear()
        self.run_filler()
        self.assertEqual(self.owner_calls, [])

    def test_owner_choices_asks_while_a_separate_pr_dependency_still_holds(self):
        it = self.owner_project()
        it['ownerChoices'] = {'type': 'ask-first', 'question': 'Which store?', 'options': ['A', 'B'], 'pick': 'A'}
        it['readyWhen'] = {'type': 'pr-merged', 'pr': 7}
        self.w.repos['example/lib'] = {7: green()}
        self.assertEqual(self.add(it)[0], 0)
        self.run_filler()
        self.assertEqual(len(self.issues), 1)
        self.timeline.append(dict(event='commented', body='Owner decision: B', author_association='OWNER'))
        self.later()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(self.closes, [1])
        self.w.repos['example/lib'][7]['state'] = 'MERGED'
        self.later()
        self.assertEqual(self.started_ids(), ['job'])

    def test_owner_choices_question_outage_keeps_job_and_backs_off(self):
        it = self.owner_project()
        it['ownerChoices'] = {'type': 'ask-first', 'question': 'Which store?', 'options': ['A', 'B'], 'pick': 'A'}
        self.assertEqual(self.add(it)[0], 0)
        self.offline = True
        self.run_filler()
        self.owner_calls.clear()
        self.run_filler()
        self.assertEqual(self.owner_calls, [])
        self.offline = False
        self.later()
        self.assertEqual(len(self.issues), 1)
        self.assertEqual(self.started_ids(), [])

    def test_owner_choices_list_replay_after_lost_reply_and_change_delivery(self):
        it = self.owner_project()
        self.lost_reply = True
        for _ in range(2):
            self.assertEqual(self.add(it)[0], 0)
        self.assertFalse(self.issues)  # no network under add
        self.run_filler()
        self.assertEqual(self.started_ids(), ['job'])
        self.assertIn('Rows', self.w.api.starts[0]['task']['task'])
        self.later()
        self.assertEqual(len(self.issues), 1)
        self.assertEqual(len(self.comments), 1)
        for word in ('2026-11-21', 'Default view', 'Grid', 'Rows', 'job'):
            self.assertIn(word, self.comments[0]['body'])
        self.comments.extend([dict(id=i, body='Change job: use Grid', author_association=who,
                                   created_at=sf.iso(self.w.now())) for i, who in [(2, 'NONE'), (3, 'OWNER')]])
        self.w.api.notify_refuse = 'busy'
        self.later()
        self.w.api.notify_refuse = None
        self.later()
        self.later()
        self.assertEqual([p for p, _, text in self.w.api.notified if 'use Grid' in text], ['thread-lib'])

    def test_owner_choices_reject_cross_project_publication(self):
        it = self.owner_project()
        del it['repo']
        self.assertEqual(self.add(it)[0], 3)
        self.assertEqual(self.add(dict(it, repo='example/app'))[0], 3)

    def test_owner_choices_question_replay_closed_unanswered_and_trusted_decision(self):
        it = self.owner_project()
        it['ownerChoices'] = {'type': 'ask-first', 'question': 'Which store?', 'options': ['A', 'B'], 'pick': 'A'}
        for _ in range(2):
            self.assertEqual(self.add(it)[0], 0)
        self.lost_reply = True
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(self.issues[0]['labels[]'], 'status:needs-owner-decision')
        self.issues[0]['state'] = 'closed'
        self.timeline.extend([dict(event='commented', body='Owner decision: A', author_association='NONE'),
                              dict(event='commented', body='Owner decision: ', author_association='OWNER')])
        self.later()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(len(self.issues), 1)
        self.timeline.append(dict(event='commented', body='**Owner decision:** B instead', author_association='OWNER',
                                  created_at=sf.iso(self.w.now())))
        self.later()
        self.assertEqual(self.started_ids(), ['job'])
        self.assertIn('B instead', self.w.api.starts[0]['task']['task'])
        self.assertEqual(len(self.issues), 1)

    def test_a_good_item_is_written_as_given_and_the_timer_starts_it(self):
        it = self.spec('w1', priority=3, machines=['local', 'north'], readyWhen={'type': 'none'}, delivery='bundle')
        rc, out, err = self.add(it)
        self.assertEqual((rc, err), (0, ''))
        self.assertIn('w1: added to the queue', out)
        self.assertEqual(sf.read_json(os.path.join(self.q, 'w1.json')), it)
        self.assertEqual(self.queue_names(), ['w1.json'])     # no temporary file left
        self.cfg['machines']['north']['maxAgents'] = 0
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])

    def test_add_names_each_machine_that_cannot_read_the_brief_and_allows_an_explicit_exception(self):
        self.cfg['serverOnlyPaths'] = [self.tmp]
        self.cfg['machines']['east'] = {'environmentId': 'env-east'}
        it = self.spec('w1', machines=['local', 'north', 'east'])
        self.write('briefs/w1.md', f'Read {self.rules}.\n')
        rc, out, err = self.add(it)
        self.assertEqual((rc, out), (3, ''))
        for detail in ('north', 'east', self.rules, '--allow-brief-refusal'):
            self.assertIn(detail, err)
        self.assertEqual(self.queue_names(), [])
        self.assertEqual(self.add(dict(it, id='here', machines=['local']))[0], 0)
        rc, out, err = self.add(it, allow_brief_refusal=True, as_json=True)
        self.assertEqual((rc, err), (0, ''))
        self.assertIn(self.rules, json.loads(out)['warning'])
        self.assertEqual(sf.read_json(os.path.join(self.q, 'w1.json')), it)
        rc, out, err = self.add(it)
        self.assertEqual((rc, err), (0, ''))
        self.assertIn('already in the queue', out)
        self.assertIn(self.rules, out)
        self.cfg['machines']['local']['maxAgents'] = 0
        self.run_filler()
        self.assertEqual(self.w.api.starts, [], 'it waits for the machine that takes its brief')
        self.cfg['machines']['local']['maxAgents'] = 3
        self.run_filler()
        self.assertEqual(self.started_ids(), ['here', 'w1'])
        self.assertEqual([b['task']['target'].get('environmentId') for b in self.w.api.starts], [None, None])

    def test_an_allowed_brief_refusal_still_needs_one_machine_that_can_run_the_item(self):
        self.cfg['serverOnlyPaths'] = [self.tmp]
        self.cfg['machines']['east'] = {'environmentId': 'env-east'}
        self.write('briefs/w1.md', 'x')
        it = self.spec('w1', machines=['north', 'east'])
        self.write('briefs/w1.md', f'Read {self.rules}.\n')
        cases = ((it, {}),                                                      # every listed machine refuses it
                 (dict(it, machines=['local', 'north']), {'kinds': ['lens']}),  # the one that reads it takes no writer
                 (dict(it, machines=['local', 'north']), {'accounts': {'claudeAgent': None}}))     # or has no account
        local = self.cfg['machines']['local']
        for item, change in cases:
            with self.subTest(change=change), patch.dict(local, change):
                rc, out, _ = self.add(item, allow_brief_refusal=True, as_json=True)
                no = json.loads(out)
                self.assertEqual((rc, no['id'], no['state']), (3, 'w1', 'refused'))
                self.assertIn('north refuses the brief', no['why'])
                self.assertNotIn('--allow-brief-refusal', no['why'])
                self.assertEqual(self.queue_names(), [])

    def test_the_item_fields_the_timer_takes_are_known_to_add(self):
        it = self.spec('w2', parentThreadId='thread-sub', excludeFamilies=['openai'], soleReviewer=True,
                       needs=['workflowPush'], important={'kind': 'red-main', 'reason': 'main red since run 12345678'})
        rc, out, err = self.add(it)
        self.assertEqual((rc, err), (0, ''))
        self.assertEqual(sf.read_json(os.path.join(self.q, 'w2.json')), it)

    def test_bad_fields_are_refused_at_once_and_nothing_is_written(self):
        missing = os.path.join(self.tmp, 'gone.md')
        cases = (
            ('{"id": ', 'not JSON'),
            ('[1]', 'not a JSON object'),
            ({'title': 't'}, '"id" is required'),
            ({'id': 'a/b', 'title': 't'}, '"id" is required'),
            (dict(self.spec('k1'), kind='writr'), '"kind" must be one of'),
            (dict(self.spec('b1'), brief=missing), 'is missing'),
            (dict(self.spec('b2'), brief='rel/brief.md'), '"brief" must be a valid absolute path'),
            (self.spec('m1', machines=['south']), '"machines" must list'),
            (self.spec('c1', capacityMb=0), '"capacityMb" must be'),
            (self.spec('r1', readyWhen={'type': 'pr-green'}), '"readyWhen" must be'),
            (self.spec('u1', machine=['north']), 'unknown field machine'),
            (self.spec('u2', repeat=30), 'unknown field repeat'),       # a backlog field, in the queue
            (self.spec('u3', fixRed={'pr': 1}), 'unknown field fixRed'),
            (self.spec('e1', effort=''), '"effort" must be a non-empty string'),
            (self.spec('e2', model=5), '"model" must be a string'),
            (self.spec('d1', delivery='bundel'), '"delivery" must be "push" or "bundle"'),
            (self.spec('d2', delivery='bundle', needs=['workflowPush']), 'cannot be combined with "workflowPush"'),
            (self.spec('i1', isolation='own'), '"isolation" must be "shared" or "worktree"'),
            (self.spec('p1', important={'kind': 'nice', 'reason': 'it would be nice'}), 'kind nice is not one of'),
            (self.spec('p2', important='red-main'), '"important" must be {"kind"'),
        )
        for it, why in cases:
            with self.subTest(why=why):
                rc, out, err = self.add(it)
                self.assertEqual(rc, 3, err)
                self.assertIn(why, err)
                self.assertTrue(err.rstrip().endswith('nothing written'), err)
                self.assertEqual(out, '')
        self.assertEqual(self.queue_names(), [])

    def test_a_template_item_is_checked_against_its_template_at_add(self):
        it = {'id': 't1', 'title': 'Task t1', 'kind': 'writer', 'template': 'writer', 'vars': {'issues': '#1'},
              'ownerChoices': {'type': 'none', 'reason': 'Routine maintenance.'}}
        self.cfg['briefTemplates'] = os.path.join(self.tmp, 'tpl')
        rc, _, err = self.add(it)
        self.assertEqual(rc, 3)
        self.assertIn(os.path.join(self.tmp, 'tpl', 'writer.md'), err)    # no template folder: the path it reads
        self.write('tpl/writer.md', 'Fix {issues}.\n')
        cases = (
            (dict(it, vars={}), 'template writer needs vars: issues'),
            (dict(it, vars={'issues': '#1', 'pr': 5}), 'template writer does not use vars: pr'),
            (dict(it, vars={'issues': ['#1']}), '"vars" must map names to text or whole numbers'),
            (dict(it, template='design'), 'no template design'),
            (dict(it, brief=self.write('briefs/t1.md', 'Brief.\n')), 'give "brief" or "template", not both'),
        )
        for bad, why in cases:
            with self.subTest(why=why):
                rc, out, err = self.add(bad)
                self.assertEqual((rc, out), (3, ''), err)
                self.assertIn(why, err)
        self.assertEqual(self.queue_names(), [])
        self.cfg['serverOnlyPaths'] = [self.tmp]
        rc, _, err = self.add(dict(it, vars={'issues': self.rules}), check=True)
        self.assertEqual(rc, 3)
        self.assertIn(self.rules, err)
        self.assertEqual(self.queue_names(), [])
        self.assertEqual(self.add(it)[0], 0)
        self.assertEqual(sf.read_json(os.path.join(self.q, 't1.json')), it)

    def test_a_brief_that_gates_on_a_load_condition_is_refused(self):
        """#2387: work is gated on the capacity check only (common/load_gate.py, which rule-guard uses for
        delegate_task too): a brief file, a prompt or a rendered template with a load condition of its own."""
        gate = 'Run the suite only when the load average is under 2.'
        self.cfg['briefTemplates'] = os.path.join(self.tmp, 'tpl')
        self.write('tpl/writer.md', 'Fix {issues}. {when}\n')
        cases = (dict(self.spec('g1'), brief=self.write('briefs/g1.md', f'Fix #1.\n\n{gate}\n')),
                 self.spec('g2', prompt=f'Fix #2. {gate}'),
                 {'id': 'g3', 'title': 'Task g3', 'kind': 'writer', 'template': 'writer',
                  'vars': {'issues': '#3', 'when': gate}})
        for it in cases:
            with self.subTest(id=it['id']):
                rc, out, err = self.add(it)
                self.assertEqual((rc, out), (3, ''), err)
                self.assertIn('Gate work only on the capacity check', err)
                self.assertIn('only when the load average', err)
        self.assertEqual(self.queue_names(), [])
        ok = dict(self.spec('g4'), brief=self.write('briefs/g4.md', 'Run `t3-capacity 3072 && vp test run a.test.ts`.\n'))
        self.assertEqual(self.add(ok)[0], 0)

    def test_the_repo_templates_render_with_their_sample_vars(self):
        self.cfg['briefTemplates'] = REPO_TEMPLATES
        self.assertEqual(sorted(n[:-3] for n in os.listdir(REPO_TEMPLATES) if n.endswith('.md')),
                         sorted(TEMPLATE_SAMPLES))
        f = sf.Filler(self.cfg, self.w)
        for name, given in TEMPLATE_SAMPLES.items():
            with self.subTest(template=name):
                it, why = f.check_item({'id': name, 'title': name, 'kind': 'lens' if name == 'lens' else 'writer',
                                        'template': name, 'vars': given}, name)
                self.assertIsNone(why)            # a {field} without a sample var (or a sample it lacks) is refused
                with open(it['brief']) as fh:
                    self.assertIsNone(sf.TEMPLATE_FIELD_RE.search(fh.read()))

    def test_a_kind_no_allowed_machine_takes_is_refused(self):
        self.cfg['machines']['local']['kinds'] = ['lens', 'other']
        self.cfg['machines']['north']['kinds'] = ['writer']
        rc, _, err = self.add(self.spec('w1', machines=['local']))
        self.assertEqual(rc, 3)
        self.assertIn('no machine of local takes "writer" items', err)
        self.assertEqual(self.add(self.spec('w2'))[0], 0)          # north takes writers
        self.cfg['machines']['north']['kinds'] = ['lens']
        rc, _, err = self.add(self.spec('w3'))
        self.assertIn('no machine of local, north takes "writer" items', err)
        self.assertEqual(self.queue_names(), ['w2.json'])

    def test_an_id_that_is_taken_is_refused_and_the_same_item_again_is_fine(self):
        it = self.spec('w1')
        self.assertEqual(self.add(it)[0], 0)
        before = self.snapshot()
        rc, out, err = self.add(it)                                # runs again: the same item
        self.assertEqual((rc, err), (0, ''))
        self.assertIn('already in the queue, the same item', out)
        rc, _, err = self.add(dict(it, title='Another task'))
        self.assertEqual(rc, 3)
        self.assertIn('exists with other content', err)
        self.assertEqual(self.snapshot(), before)                  # nothing was replaced
        self.cfg['machines']['north']['maxAgents'] = 0
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        before = self.snapshot()
        rc, out, err = self.add(it)                                # a retry after the start: the same item
        self.assertEqual((rc, err), (0, ''))
        self.assertIn('w1: already started, the same item', out)
        self.assertEqual(self.snapshot(), before)                  # nothing written, nothing starts again
        rc, _, err = self.add(dict(it, title='Another task'))      # other content: a new id is needed
        self.assertEqual(rc, 3)
        self.assertIn('started/w1.json exists (already started): use a new id', err)
        self.write('state/inflight/w2.json', '{}')
        rc, _, err = self.add(self.spec('w2'))
        self.assertEqual(rc, 3)
        self.assertIn('a start of w2 is in flight', err)
        self.assertIn('for the same work wait until that file is gone', err)
        self.assertEqual(self.queue_names(), ['started'])

    def test_a_retry_while_its_start_is_in_flight_is_the_same_item(self):
        # Q: is a retried add of the same item fine (exit 0, nothing written) while its start is in flight, and
        # other content under that id still refused?
        it = self.spec('w9')
        self.assertEqual(self.add(it)[0], 0)
        self.write('state/inflight/w9.json', '{}')         # T3's answer was unclear: queue file and marker both stay
        before = self.snapshot()
        rc, out, err = self.add(it)
        self.assertEqual((rc, err), (0, ''))
        self.assertIn('w9: a start of it is in flight, the same item', out)
        self.assertEqual(self.snapshot(), before)
        rc, out, err = self.add(dict(it, title='Another task'))
        self.assertEqual((rc, out), (3, ''))
        self.assertIn('a start of w9 is in flight', err)
        self.assertEqual(self.snapshot(), before)

    def test_a_retry_after_a_usage_fallback_start_is_the_same_item(self):
        # Q: is a retried add fine after its item started as the usage fallback (also when that start first had no
        # clear answer and was asked again from its marker), and is other content under that id still refused?
        self.write('state/holds/antigravity.json', json.dumps({'until': '2026-11-21T13:00:00Z'}))
        self.cfg['usageFallback'] = {'antigravity': dict(sf.DEFAULT_USAGE_FALLBACK['antigravity'], machines=['local'])}
        self.cfg['machines']['north']['providers'] = {'antigravity': 'antigravity'}
        cases = (('f1', {'account': 'antigravity'}, False), ('f2', {'account': ['antigravity']}, True),
                 ('f3', {'provider': 'antigravity'}, False))
        for iid, names, unclear in cases:
            with self.subTest(iid=iid):
                it = self.spec(iid, kind='lens', model='gemini-4-neon', effort='high', machines=['north'], **names)
                self.assertEqual(self.add(it)[0], 0)
                if unclear:
                    self.w.api.refuse_next = [('orchestration_error', 'no answer')]
                    self.run_filler()
                    self.assertNotIn(iid, self.started_ids())
                    self.assertTrue(os.path.exists(os.path.join(self.state, 'inflight', iid + '.json')))
                    self.assertEqual(self.add(it)[0], 0)               # in flight: the same item
                    self.w.now = lambda: NOW + datetime.timedelta(minutes=5)      # past its backoff
                self.run_filler()
                self.assertIn(iid, self.started_ids())
                rec = sf.read_json(os.path.join(self.q, 'started', iid + '.json'))
                self.assertEqual((rec['account'], rec['chosenModel']['model'], rec['machine'], rec['fellBackFrom']),
                                 ('claudeAgent', 'claude-opus-5-5', 'local', 'antigravity'))    # what ran
                before, starts = self.snapshot(), len(self.w.api.starts)
                rc, out, err = self.add(it)
                self.assertEqual((rc, err), (0, ''))
                self.assertIn(f'{iid}: already started, the same item', out)
                for changed in (dict(it, model='claude-opus-5-5'), dict(it, account='claudeAgent'),
                                dict(it, machines=['local']), dict(it, title='Another task')):
                    self.assertEqual(self.add(changed)[0], 3)
                self.run_filler()
                self.assertEqual(len(self.w.api.starts), starts)       # no second review
                self.assertEqual(self.snapshot().keys(), before.keys())

    def test_a_retry_after_its_start_must_ask_for_the_same_provider_model_and_effort(self):
        # Q: after a start, is an add that asks for another model or effort under that id refused, while the same
        # item is still fine when T3 answered with a model and effort of its own?
        it = self.spec('w8', model='claude-opus-5-5', effort='high')
        self.assertEqual(self.add(it)[0], 0)
        self.cfg['machines']['north']['maxAgents'] = 0
        self.w.api.resolved_override = lambda _body: {
            'providerInstanceId': 'claudeAgent', 'driverKind': 'claudeAgent', 'model': 'claude-opus-5-5-resolved',
            'options': [{'id': 'effort', 'value': 'medium'}]}
        self.run_filler()
        self.w.api.resolved_override = None
        self.assertEqual(self.started_ids(), ['w8'])
        done = os.path.join(self.q, 'started', 'w8.json')
        rec = sf.read_json(done)
        self.assertEqual((rec['model'], rec['effort']), ('claude-opus-5-5-resolved', 'medium'))  # T3's picks
        before = self.snapshot()
        rc, out, err = self.add(it)                                # the same item: T3's picks are not its own
        self.assertEqual((rc, err), (0, ''))
        self.assertIn('w8: already started, the same item', out)
        other = {k: v for k, v in it.items() if k != 'effort'}
        for changed in (dict(it, model='other-model'), dict(it, effort='low'), other, dict(it, provider='claude')):
            with self.subTest(item=changed):
                rc, out, err = self.add(changed)
                self.assertEqual((rc, out), (3, ''), err)
                self.assertIn('started/w8.json exists (already started): use a new id', err)
        self.assertEqual(self.snapshot(), before)
        rec.pop('itemAsked')                                       # a record from before itemAsked: picks skipped
        sf.write_json(done, rec)
        self.assertEqual(self.add(dict(it, model='other-model'))[0], 0)

    def test_an_item_of_a_repo_no_machine_has_a_project_for_is_refused(self):
        rc, out, err = self.add(self.spec('lib1', repo='example/lib'))
        self.assertEqual((rc, out), (3, ''))
        self.assertIn('no machine can run an item of example/lib: local runs a child in its parent thread', err)
        self.assertIn('north has no project for example/lib', err)
        self.cfg['machines']['north']['projects'] = {'example/lib': 'project-lib'}
        self.assertEqual(self.add(self.spec('lib2', repo='example/lib'))[0], 0)

    def test_an_item_no_allowed_machine_can_run_is_refused(self):
        # Q: is an item refused at add when its provider, jobKind or needs leave no allowed machine that could run
        # it (the timer would wait for ever), and taken once one machine could?
        rc, out, err = self.add(self.spec('p1', provider='codex'))
        self.assertEqual((rc, out), (3, ''))
        self.assertIn('no machine of local, north can run it: no "codex" account there', err)
        self.cfg['machines']['north']['providers'] = {'codex': 'codex_north'}
        self.assertEqual(self.add(self.spec('p2', provider='codex'))[0], 0)
        rc, _, err = self.add(self.spec('p3', provider='codex', machines=['local']))
        self.assertIn('no machine of local can run it', err)
        rc, _, err = self.add(self.spec('p4', provider='codex', account='claudeAgent'))
        self.assertEqual(rc, 3)
        self.assertIn('none of its accounts (claudeAgent) is a "codex" account there', err)
        self.cfg['modelTiers'] = {'cx': [{'provider': 'codex', 'model': 'gpt-test-codex', 'effort': 'high',
                                          'family': 'openai'}]}
        rc, _, err = self.add(self.spec('j1', jobKind='cx', machines=['local']))
        self.assertEqual(rc, 3)
        self.assertIn('no model of jobKind "cx" it may use has an account there', err)
        self.assertEqual(self.add(self.spec('j2', jobKind='cx'))[0], 0)            # north has a codex account
        self.write('state/capabilities.json', json.dumps({'local': {'scopes': ['repo'],    # old: scopes only
                                                                    'at': self.w.now().timestamp()}}))
        self.assertEqual(self.add(self.spec('n0', needs=['workflowPush'], machines=['local']))[0], 0)
        self.write('state/capabilities.json', json.dumps({'local': {
            'canPushWorkflows': False, 'how': 'token scopes', 'token': 'sha256:aaaaaaaaaaaa',
            'at': self.w.now().timestamp()}}))
        rc, _, err = self.add(self.spec('n1', needs=['workflowPush'], machines=['local']))
        self.assertEqual(rc, 3)
        self.assertIn('it needs workflowPush, and no machine of local can push workflow files', err)
        self.assertEqual(self.add(self.spec('n2', needs=['workflowPush']))[0], 0)   # north's facts: not read here
        self.write('state/capabilities.json', json.dumps({'local': {'scopes': ['repo', 'workflow'],
                                                                    'at': self.w.now().timestamp()}}))
        self.assertEqual(self.add(self.spec('n3', needs=['workflowPush'], machines=['local']))[0], 0)
        self.write('state/capabilities.json', json.dumps({'local': {         # a no for another token: not known
            'canPushWorkflows': False, 'how': 'push probe', 'token': 'sha256:0000ffff0000', 'at': self.w.now().timestamp()}}))
        self.assertEqual(self.add(self.spec('n4', needs=['workflowPush'], machines=['local']))[0], 0)
        rc, _, err = self.add(self.spec('o1', needs=['os:windows'], machines=['local']))
        self.assertEqual(rc, 3)
        self.assertIn('it needs os:windows, and no machine of local runs windows (this machine runs linux', err)
        self.assertEqual(self.add(self.spec('o2', needs=['os:windows']))[0], 0)    # north's facts: not read here
        self.assertEqual(self.queue_names(), ['j2.json', 'n0.json', 'n2.json', 'n3.json', 'n4.json', 'o2.json',
                                              'p2.json'])

    def test_check_writes_nothing(self):
        it = self.spec('w1')
        before = self.snapshot()
        rc, out, _ = self.add(it, check=True)
        self.assertEqual(rc, 0)
        self.assertIn('w1: ok, would be added to the queue', out)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(self.state))               # no state folder, no lock file
        self.assertEqual(self.queue_names(), [])
        rc, _, err = self.add(dict(it, kind='nope'), check=True)
        self.assertEqual(rc, 3)
        self.assertIn('"kind" must be one of', err)
        self.assertEqual(self.snapshot(), before)

    def test_a_file_written_meanwhile_is_never_replaced(self):
        it = self.spec('w1')
        other = dict(it, title='Written by hand meanwhile')
        real_link = os.link

        def link_after_another_writer(src, dst):
            with open(dst, 'w') as f:
                json.dump(other, f)
            return real_link(src, dst)

        sf.os.link = link_after_another_writer
        try:
            rc, _, err = self.add(it)
        finally:
            sf.os.link = real_link
        self.assertEqual(rc, 3)
        self.assertIn('was written meanwhile with other content', err)
        self.assertEqual(sf.read_json(os.path.join(self.q, 'w1.json')), other)
        self.assertEqual(self.queue_names(), ['w1.json'])

    def test_a_stopped_add_leaves_no_item_and_the_next_add_cleans_it(self):
        old = self.write('queue/w0.json.tmp-123', '{"id": "w0", "tit')     # cut short by a stop
        new = self.write('queue/w9.json.tmp-456', '{"id": "w9"}')          # another add, still writing
        t = time.time() - sf.TMP_STALE_S - 60
        os.utime(old, (t, t))
        self.cfg['machines']['north']['maxAgents'] = 0
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])                            # never read as an item
        self.assertEqual(self.add(self.spec('w1'))[0], 0)
        self.assertEqual(self.queue_names(), ['w1.json', 'w9.json.tmp-456'])

    def test_a_running_filler_holds_the_add_until_it_ends(self):
        os.makedirs(self.state, exist_ok=True)
        fd = os.open(os.path.join(self.state, 'filler.lock'), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        out, err = io.StringIO(), io.StringIO()

        def end_the_run(_seconds):
            self.assertEqual((self.queue_names(), out.getvalue()), ([], ''))
            self.assertIn('waiting for the filler run that holds the lock', err.getvalue())
            self.assertIn('not written', err.getvalue())
            self.assertIn('retry', err.getvalue())
            fcntl.flock(fd, fcntl.LOCK_UN)

        with patch.object(sf.time, 'sleep', side_effect=end_the_run) as wait:
            rc = sf.add(self.cfg, json.dumps(self.spec('w1')), world=self.w, out=out, err=err, as_json=True)
        wait.assert_called_once()
        self.assertEqual((rc, json.loads(out.getvalue())['state']), (0, 'queued'))
        self.assertEqual(self.queue_names(), ['w1.json'])

    def test_backlog_items_and_ids_shared_with_the_queue(self):
        rc, out, err = self.add(self.spec('daily', repeat=60, expires='2026-12-01T00:00:00Z'), backlog=True)
        self.assertEqual((rc, err), (0, ''))
        self.assertIn('added to the backlog', out)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, 'backlog', 'daily.json')))
        rc, _, err = self.add(self.spec('bad', repeat=-1), backlog=True)
        self.assertIn('"repeat" must be', err)
        rc, _, err = self.add(self.spec('daily'))                          # the queue: same id as a backlog item
        self.assertIn('the backlog has an item with the id daily', err)
        self.assertEqual(self.add(self.spec('w1'))[0], 0)
        rc, _, err = self.add(self.spec('w1'), backlog=True)
        self.assertIn('the queue has an item with the id w1', err)

    def timer_refuses_runs_of(self, bid):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.run_filler()
        return any(f'refused backlog/{bid}.json: another item is named like its runs' in l for l in self.log_lines())

    def test_an_id_named_like_the_runs_of_a_repeating_backlog_item_is_refused(self):
        self.assertEqual(self.add(self.spec('foo', repeat=30), backlog=True)[0], 0)
        self.assertEqual(self.add(self.spec('once'), backlog=True)[0], 0)          # a one-off: no runs named .r<n>
        for it, backlog in ((self.spec('foo.r3'), False), (self.spec('foo.r1', repeat=5), True)):
            with self.subTest(id=it['id'], backlog=backlog):
                rc, out, err = self.add(it, backlog=backlog)
                self.assertEqual((rc, out), (3, ''), err)
                self.assertIn(f'{it["id"]} is named like the runs of the repeating backlog item foo', err)
        self.assertEqual(self.queue_names(), [])
        self.assertEqual(self.add(self.spec('once.r1'))[0], 0)
        self.assertEqual(self.add(self.spec('foo.rx'))[0], 0)                      # not <id>.r<n>
        self.assertFalse(self.timer_refuses_runs_of('foo'))                        # the standing item still runs
        self.item('foo.r3')                                                        # the refused one, by hand
        self.assertTrue(self.timer_refuses_runs_of('foo'))                         # the timer refuses the same clash

    def test_a_repeating_backlog_item_whose_runs_an_item_is_named_like_is_refused(self):
        self.assertEqual(self.add(self.spec('bar.r1'))[0], 0)
        self.assertEqual(self.add(self.spec('baz.r2'), backlog=True)[0], 0)
        for bid, other in (('bar', 'bar.r1'), ('baz', 'baz.r2')):
            with self.subTest(id=bid):
                rc, out, err = self.add(self.spec(bid, repeat=30), backlog=True)
                self.assertEqual((rc, out), (3, ''), err)
                self.assertIn(f'its runs would be named like {other}', err)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'backlog', 'bar.json')))
        self.assertEqual(self.add(self.spec('bar'), backlog=True)[0], 0)           # a one-off: no runs
        os.remove(os.path.join(self.tmp, 'backlog', 'bar.json'))
        self.item('bar', folder=os.path.join(self.tmp, 'backlog'), repeat=30)     # the refused one, by hand
        self.assertTrue(self.timer_refuses_runs_of('bar'))                         # the timer refuses the same clash

    def test_json_gives_one_receipt_or_one_refusal(self):
        def add(it, **kw):
            rc, out, err = self.add(it, as_json=True, **kw)
            self.assertEqual(err, '')
            return rc, json.loads(out)
        it, path = self.spec('w1'), os.path.join(self.q, 'w1.json')
        self.assertEqual(add(it, check=True), (0, {'id': 'w1', 'state': 'ok', 'path': path, 'where': 'queue'}))
        for _ in range(2):
            self.assertEqual(add(it), (0, {'id': 'w1', 'state': 'queued', 'path': path, 'where': 'queue'}))
        rc, no = add(dict(it, kind='nope'))
        self.assertEqual((rc, no['id'], no['state'], '"kind" must be one of' in no['why']), (3, 'w1', 'refused', True))
        self.assertEqual(add('{')[1]['state'], 'refused')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.assertEqual(add(it), (0, {'id': 'w1', 'state': 'inFlight', 'path': path}))
        self.run_filler()
        rc, done = add(it)
        self.assertEqual((rc, done['state'], done['taskId']), (0, 'started', 'task-1'))
        self.assertEqual(done['requestId'], self.w.api.starts[0]['requestId'])

    def test_add_from_the_command_line(self):
        path = self.write('cfg.json', json.dumps(self.cfg))
        it = self.spec('w1')
        r = subprocess.run([sys.executable, '-I', '-B', BIN, 'add', '-', '--config', path], input=json.dumps(it),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sf.read_json(os.path.join(self.q, 'w1.json')), it)
        self.cfg['machines']['north']['inlinePreamble'] = {'writer': self.write('pre.md', 'x' * sf.MAX_INLINE)}
        self.write('cfg.json', json.dumps(self.cfg))
        cmd = [sys.executable, '-I', '-B', BIN, 'add', '-', '--config', path, '--check']
        for flags, expected in (([], 3), (['--allow-brief-refusal'], 0)):
            r = subprocess.run(cmd + flags, input=json.dumps(self.spec('long')), capture_output=True, text=True,
                               timeout=60)
            self.assertEqual(r.returncode, expected, r.stderr)
            self.assertIn(f'over {sf.MAX_INLINE} characters for north', r.stderr or r.stdout)
        self.assertEqual(self.queue_names(), ['w1.json'])
        f = self.write('item.json', json.dumps(dict(self.spec('w2'), kind='nope')))
        r = subprocess.run([sys.executable, '-I', '-B', BIN, 'add', f, '--config', path], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 3)
        self.assertIn('"kind" must be one of', r.stderr)
        r = subprocess.run([sys.executable, '-I', '-B', BIN, 'add', '--config', path], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn('add takes one FILE', r.stderr)


class ItemCapacity(Base):
    """An item's own capacityMb: the machine's capacity rule asked with that number in place of the kind's."""

    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['machines']['local']['capacity']['writer'] = {'command': ['cap', '1536'], 'mbArg': True}

    def test_an_item_with_capacity_mb_waits_while_that_number_is_refused_and_starts_when_it_passes(self):
        self.w.capacity[('cap', '3072')] = (1, 'available=2000MB swapfree=900MB\nNOT OK\n')
        self.item('w1', capacityMb=3072)
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertEqual(self.w.ran, [['cap', '3072']])          # the item's number, not the kind's 1536
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))
        self.assertFalse(os.listdir(os.path.join(self.state, 'inflight'))
                         if os.path.isdir(os.path.join(self.state, 'inflight')) else [])
        waiting = [l for l in self.log_lines() if 'waiting w1:' in l]
        self.assertEqual(len(waiting), 1)
        self.assertIn('waiting for 3072 MB on local: local capacity NOT OK (cap 3072)', waiting[0])
        self.run_filler()                                         # nothing new: logged once
        self.assertEqual(sum('waiting w1:' in l for l in self.log_lines()), 1)
        self.w.capacity[('cap', '3072')] = (0, 'available=4000MB swapfree=900MB\nOK\n')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(self.w.ran[-1], ['cap', '3072'])

    def test_a_full_account_cannot_keep_memory_from_another_account(self):
        # #3220: one slot, and only the later item's rule would pass for the same 1536 MB.
        self.cfg['machines']['local']['maxAgents'] = 1
        self.cfg['modelTiers'] = {'writer': [{'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'high'}]}
        self.cfg['backlogDir'] = os.path.join(self.tmp, 'backlog')
        self.meter('claudeAgent', 99)
        self.meter('claude_free', 10)
        self.w.capacity[('cap', '1536')] = (1, 'NOT OK\n')
        self.w.capacity[('cap',)] = (0, 'available=1536MB swapfree=1100MB\nOK\n')
        self.item('plain', account='claudeAgent', priority=2)
        self.item('tiered', jobKind='writer', priority=1)
        self.item('next', kind='other', account=['claudeAgent', 'claude_free'], capacityMb=1536,
                  folder=self.cfg['backlogDir'])
        self.run_filler()
        lines = self.log_lines()
        self.assertEqual(self.started_ids(), ['next'], lines)
        for iid in ('plain', 'tiered'):
            self.assertTrue(any(f'waiting {iid}:' in l and 'claudeAgent is full' in l for l in lines), lines)

    def test_a_later_item_asking_as_much_never_takes_memory_an_earlier_one_was_refused(self):
        # #2695, one pass: priority 100 (3072 MB) and 99 (1536 MB) refused NOT OK, then memory came free and the
        # priority 30 writer (3072 MB) took the slot 11 s later
        self.w.capacity[('cap', '3072')] = (1, 'NOT OK\n')
        # the rule charges a writer its learned peak, more than the 1536 asked: both lines say so (12-27)
        self.w.capacity[('cap', '1536')] = (1, 'NOT OK: writer: budget (free=2970MB need=3072MB available=19483MB)\n')
        self.item('fleet', capacityMb=3072, priority=100)
        self.item('body', capacityMb=1536, priority=99)
        self.item('sweep', capacityMb=3072, priority=30)
        with self.frees_after(2, ('cap', '3072'), ('cap', '1536')):
            self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertEqual(self.w.ran, [['cap', '3072'], ['cap', '1536']])     # sweep is not asked
        self.assertTrue(any('waiting sweep:' in l and 'local keeps its memory for body (refused 1536 MB there this '
                            'pass, the rule charges 3072 MB)' in l for l in self.log_lines()), self.log_lines())
        self.assertTrue(any('waiting body:' in l and 'local capacity NOT OK (cap 1536; the rule charges 3072 MB)' in l
                            for l in self.log_lines()), self.log_lines())
        self.run_filler()                                         # the next pass asks in priority order again:
        self.assertEqual(self.started_ids(), ['body', 'fleet'])   # local's two writer slots

    def test_a_smaller_item_starts_while_the_refused_mb_do_not_fit_and_waits_when_they_come_free(self):
        self.w.capacity[('cap', '3072')] = (1, 'NOT OK\n')
        self.w.capacity[('cap',)] = (0, 'available=1500MB swapfree=1100MB\nOK\n')
        self.item('big', capacityMb=3072, priority=2)
        self.item('l1', kind='lens', priority=1, mtime=1000)
        self.item('l2', kind='lens', priority=1, mtime=1001)
        self.item('w9', capacityMb=1536)                          # 1536 < 3072: asked as before, and starts
        with self.frees_after(4, ('cap', '3072')):                # big, l1 and its look at 3072, l2
            self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])              # 3072 still did not fit when l1 asked
        lines = self.log_lines()
        self.assertTrue(any('waiting l2:' in l and 'local has 3072 MB again for big, which goes first next pass' in l
                            for l in lines), lines)
        self.assertTrue(any('waiting w9:' in l and 'local has 3072 MB again for big' in l for l in lines), lines)
        self.run_filler()
        self.assertIn('big', self.started_ids())

    def test_an_item_without_capacity_mb_is_checked_with_the_kind_number_as_before(self):
        self.w.capacity[('cap', '3072')] = (1, 'NOT OK\n')
        self.item('w0')
        self.run_filler()
        self.assertEqual(self.w.ran, [['cap', '1536']])
        self.assertEqual(self.started_ids(), ['w0'])
        self.w.capacity[('cap', '1536')] = (1, 'NOT OK\n')
        self.item('w2')
        self.run_filler()
        self.assertTrue(any('waiting w2: no machine has room (' in l and 'local capacity NOT OK (cap 1536)' in l
                            for l in self.log_lines()))
        self.assertFalse(any('MB on local' in l for l in self.log_lines()))

    def test_a_free_rule_takes_the_number_as_its_available_mb(self):
        # the default rule: ['cap'] (no number to replace) with free availableMb 1024, swapfreeMb 1024
        self.w.capacity[('cap',)] = (1, 'available=1500MB swapfree=1100MB\nNOT OK\n')
        self.item('l1', kind='lens', capacityMb=2048)
        self.item('l0', kind='lens')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l0'])              # 1500 >= 1024: the kind's rule passes
        self.assertTrue(any('waiting l1:' in l and 'waiting for 2048 MB on local: local low on memory '
                            '(available=1500MB' in l for l in self.log_lines()))
        self.w.capacity[('cap',)] = (1, 'available=2100MB swapfree=500MB\nNOT OK\n')
        self.w.local_memory['pressure'] = None
        self.run_filler()                                         # swapfree keeps the rule's own 1024 ...
        self.assertEqual(self.started_ids(), ['l0'])
        self.w.local_memory['pressure'] = 'none'                  # ... but low swap counts only with pressure
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l0', 'l1'])

    def test_a_free_rule_counts_low_swap_by_the_capacity_rules_level(self):
        self.w.local_memory['pressure'] = None                    # this machine's level unknown: swap counts ...
        self.w.capacity[('cap',)] = (1, 'available=2100MB swapfree=500MB level=ok tier=full\nNOT OK\n')
        self.item('l1', kind='lens')
        self.run_filler()                                         # ... unless t3-capacity's level= says ok
        self.assertEqual(self.started_ids(), ['l1'])
        self.w.local_memory['pressure'] = 'none'
        self.w.capacity[('cap',)] = (1, 'available=2100MB swapfree=500MB level=elevated tier=full\nNOT OK\n')
        self.item('l2', kind='lens')
        self.run_filler()                                         # level= decides over the reading
        self.assertEqual(self.started_ids(), ['l1'])
        self.w.local_memory.update(pressure=None, swapTotalMb=False, swapFreeMb=0)  # a garbled SwapTotal is no
        self.w.capacity[('cap',)] = (1, 'available=2100MB swapfree=0MB\nNOT OK\n')        # machine without swap
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])
        self.w.local_memory.update(pressure=None, swapTotalMb=0, swapFreeMb=0)   # a machine without swap
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1', 'l2'])

    def test_a_free_rule_beside_t3_capacity_never_passes_what_t3_capacity_refuses(self):
        # #882 S7, 12-22 02:35Z: the filler counted 14074 MB available for an 8192 MB item, and in that child
        # t3-capacity 8192 said NOT OK (free -2758 MB): one answer now, the command's
        cap = '/usr/local/bin/t3-capacity'
        self.cfg['machines']['local']['capacity']['default'] = {
            'command': [cap, '1024'], 'free': {'availableMb': 1024, 'swapfreeMb': 0}}
        line = 'free=-2758MB need=8192MB available=14074MB swapfree=82MB disk=140GB'
        self.w.capacity[(cap, '8192')] = (1, f'NOT OK: 8192 MB: budget ({line})\n')
        self.item('l1', kind='lens', capacityMb=8192)
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('waiting l1:' in l and f'waiting for 8192 MB on local: local capacity NOT OK ({cap} 8192)'
                            in l for l in self.log_lines()), self.log_lines())
        self.w.capacity[(cap, '8192')] = (0, 'OK: free=9000MB need=8192MB available=14074MB swapfree=82MB\n')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])
        # the free rule still refuses more: less available than it asks for
        self.cfg['machines']['local']['capacity']['default']['free']['availableMb'] = 20000
        self.w.capacity[(cap, '1024')] = (0, 'OK: free=9000MB need=1024MB available=14074MB swapfree=82MB\n')
        self.item('l2', kind='lens')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])
        self.assertTrue(any('local low on memory' in l for l in self.log_lines()))

    def test_a_smaller_capacity_mb_never_lowers_the_rule_number(self):
        self.w.capacity[('cap', '1536')] = (1, 'NOT OK\n')
        self.w.capacity[('cap',)] = (1, 'available=600MB swapfree=1100MB\nNOT OK\n')
        self.item('w1', capacityMb=256, mtime=1000)
        self.item('l1', kind='lens', capacityMb=512, mtime=1001)
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])                   # the rule's 1536 and 1024 are the floor
        self.assertIn(['cap', '1536'], self.w.ran)
        self.assertNotIn(['cap', '256'], self.w.ran)
        lines = self.log_lines()
        self.assertTrue(any('waiting w1:' in l and 'waiting for 1536 MB on local: local capacity NOT OK (cap 1536)'
                            in l for l in lines))
        self.assertTrue(any('waiting l1:' in l and 'waiting for 1024 MB on local: local low on memory' in l
                            for l in lines))
        self.w.capacity[('cap', '1536')] = (0, 'OK\n')
        self.w.capacity[('cap',)] = (1, 'available=1100MB swapfree=1100MB\nNOT OK\n')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1', 'w1'])

    def test_a_trailing_number_is_replaced_only_when_the_rule_says_it_is_mb(self):
        self.cfg['machines']['local']['capacity']['writer'] = {'command': ['memcheck', '--timeout', '30']}
        self.item('w1', capacityMb=3072, priority=1)
        self.item('w0')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w0'])
        self.assertEqual(self.w.ran, [['memcheck', '--timeout', '30']])   # for w0 only, and never --timeout 3072
        self.assertTrue(any('waiting w1:' in l and 'waiting for 3072 MB on local: its capacity rule (memcheck '
                            '--timeout 30) does not end in an MB number to replace' in l for l in self.log_lines()))
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))

    def test_a_t3_capacity_rule_needs_no_change_and_mb_arg_false_turns_it_off(self):
        self.cfg['machines']['local']['capacity']['writer'] = {'command': ['/usr/local/bin/t3-capacity', '1536']}
        self.item('w1', capacityMb=3072)
        self.run_filler()
        self.assertEqual(self.w.ran, [['/usr/local/bin/t3-capacity', '3072']])
        self.assertEqual(self.started_ids(), ['w1'])
        self.cfg['machines']['local']['capacity']['writer'] = {'command': ['t3-capacity', '1536'], 'mbArg': False}
        self.item('w2', capacityMb=3072)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertTrue(any('waiting w2:' in l and 'does not end in an MB number to replace' in l
                            for l in self.log_lines()))

    def test_a_command_that_is_only_a_number_is_not_replaced(self):
        self.cfg['machines']['local']['capacity']['writer'] = {'command': ['1536'], 'mbArg': True}
        self.item('w1', capacityMb=3072)
        self.run_filler()
        self.assertEqual(self.w.ran, [])                          # the program itself is never swapped
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('waiting w1:' in l and 'does not end in an MB number to replace' in l
                            for l in self.log_lines()))

    def test_a_rule_with_no_number_to_replace_never_passes_for_it(self):
        self.cfg['machines']['local']['capacity']['writer'] = {'command': ['sh', '-c', 'cap 1536']}
        self.item('w1', capacityMb=3072, priority=1)
        self.item('w0')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w0'])
        self.assertEqual(self.w.ran, [['sh', '-c', 'cap 1536']])  # asked once, for w0 only
        self.assertTrue(any('waiting w1:' in l and 'waiting for 3072 MB on local: its capacity rule (sh -c cap '
                            '1536) does not end in an MB number to replace' in l for l in self.log_lines()))
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))

    def test_a_machine_without_a_capacity_rule_checks_nothing_for_it_as_for_any_item(self):
        self.cfg['machines']['north']['maxAgents'] = 2
        self.item('w1', capacityMb=3072, machines=['north'])
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertFalse([c for c in self.w.ran if c[0] == 'cap' and len(c) > 1])   # local's writer rule: not asked

    def test_a_backlog_item_asks_for_its_own_number_too(self):
        backlog = os.path.join(self.tmp, 'backlog')
        self.cfg['backlogDir'] = backlog
        self.w.capacity[('cap', '4096')] = (1, 'NOT OK\n')
        self.item('b1', capacityMb=4096, folder=backlog)
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('waiting for 4096 MB on local' in l for l in self.log_lines()))

    def test_a_bad_capacity_mb_is_refused_with_a_message_and_kept(self):
        for name, val in (('zero', 0), ('neg', -512), ('text', '3072'), ('flag', True), ('half', 1536.5),
                          ('list', [3072])):
            self.item(name, capacityMb=val)
        self.write('queue/inf.json', '{"id": "inf", "title": "t", "kind": "writer", "brief": "%s", '
                   '"capacityMb": Infinity}' % self.rules)
        self.item('whole', capacityMb=2048.0)
        self.w.capacity[('cap', '2048')] = (0, 'OK\n')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['whole'])
        self.assertEqual(self.w.ran, [['cap', '2048']])
        lines = self.log_lines()
        for name in ('zero', 'neg', 'text', 'flag', 'half', 'list', 'inf'):
            self.assertTrue(any(f'refused {name}.json: "capacityMb" must be a whole number of MB above 0' in l
                                and l.endswith('; kept') for l in lines), name)
            self.assertTrue(os.path.exists(os.path.join(self.q, name + '.json')))
        self.run_filler()
        self.assertEqual(self.log_lines(), lines)

    def test_a_whole_float_available_mb_is_read_like_capacity_mb(self):
        # 1024.0 is 1024, as capacityMb 2048.0 is 2048: the item's larger number still goes in its place
        self.cfg['machines']['local']['capacity']['default']['free']['availableMb'] = 1024.0
        self.w.capacity[('cap',)] = (1, 'available=1500MB swapfree=1100MB\nNOT OK\n')
        self.item('l1', kind='lens', capacityMb=3072, priority=1)
        self.item('l0', kind='lens')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l0'])              # 1500 >= 1024; 1500 < 3072
        self.assertTrue(any('waiting l1:' in l and 'waiting for 3072 MB on local: local low on memory '
                            '(available=1500MB' in l for l in self.log_lines()))
        self.w.capacity[('cap',)] = (1, 'available=3100MB swapfree=1100MB\nNOT OK\n')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l0', 'l1'])

    def test_an_unreadable_available_mb_makes_the_item_wait_and_the_run_goes_on(self):
        # the default rule (['cap'], no MB argument) with a free part whose availableMb is not a whole number
        for bad in ('1k', 1536.5, True, [1024], None):
            with self.subTest(bad=bad):
                self.setUp()
                self.cfg['machines']['local']['capacity']['default']['free']['availableMb'] = bad
                self.w.capacity[('cap',)] = (0, 'available=1500MB swapfree=1100MB\nOK\n')
                self.w.capacity[('cap', '1536')] = (0, 'OK\n')
                self.item('l1', kind='lens', capacityMb=3072, priority=1)
                self.item('w1')
                self.run_filler()                                 # does not raise
                self.assertEqual(self.started_ids(), ['w1'])      # the run goes on to the next item
                self.assertNotIn(['cap'], self.w.ran)             # the check is not run on a number it cannot read
                self.assertTrue(any('waiting l1:' in l and 'waiting for 3072 MB on local: local capacity unreadable '
                                    '(free.availableMb' in l for l in self.log_lines()), self.log_lines())
                self.assertTrue(os.path.exists(os.path.join(self.q, 'l1.json')))

    def test_the_config_loader_refuses_a_free_value_that_is_not_a_whole_number(self):
        path = os.path.join(self.tmp, 'config.json')
        free = self.cfg['machines']['local']['capacity']['default']['free']
        for key in ('availableMb', 'swapfreeMb'):
            for bad in ('1k', '1024', 1536.5, True, -1, [1024], None):
                with self.subTest(key=key, bad=bad):
                    free[key] = bad
                    with open(path, 'w') as fh:
                        json.dump(self.cfg, fh)
                    with self.assertRaises(sf.ConfigError) as e:
                        sf.load_config(path)
                    self.assertIn(f'"machines.local.capacity.default.free.{key}" must be a whole number of MB',
                                  str(e.exception))
            free[key] = 1024.0                                    # a whole float loads
            with open(path, 'w') as fh:
                json.dump(self.cfg, fh)
            sf.load_config(path)
        self.cfg['machines']['local']['capacity']['default']['free'] = [1024]
        with open(path, 'w') as fh:
            json.dump(self.cfg, fh)
        with self.assertRaises(sf.ConfigError) as e:
            sf.load_config(path)
        self.assertIn('"machines.local.capacity.default.free" must be an object', str(e.exception))


class Lenses(Base):
    def setUp(self):
        super().setUp()
        self.cfg['machines']['local']['maxAgents'] = 10
        self.cfg['machines']['north']['maxAgents'] = 0
        self.write('queue/lens-watch/pr7.json', json.dumps(
            {'pr': 7, 'lenses': [{'lens': 'code', 'focus': 'the state question'}, {'lens': 'security'}],
             'priority': 3}))

    def test_green_ci_renders_and_starts_one_lens_item_per_lens(self):
        self.w.prs[7] = {'state': 'OPEN', 'headRefOid': HEAD, 'checks': []}
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.w.prs[7] = green()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['lens-7-code-a1b2c3d', 'lens-7-security-a1b2c3d'])
        body = self.w.api.starts[0]['task']
        self.assertEqual(body['role'], 'review')
        brief = open(os.path.join(self.q, 'briefs', 'lens-7-code-a1b2c3d.md')).read()
        self.assertIn(f'PR #7 at head {HEAD}, lens code. Focus: the state question.', brief)
        self.assertIn('---- lens rules ----\nLens rules.\n', brief)     # the rules' text, not their path
        self.assertNotIn(self.rules, brief)
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 2)

    def test_a_new_head_is_a_new_round_and_rounds_stop_at_the_limit(self):
        for h in (HEAD, HEAD2, HEAD3):
            self.w.prs[7] = green(h)
            self.run_filler()
        self.assertEqual(self.started_ids(), ['lens-7-code-a1b2c3d', 'lens-7-code-bbbbbbb',
                                              'lens-7-security-a1b2c3d', 'lens-7-security-bbbbbbb'])
        self.assertTrue(any('not rendering lens-7-code-ccccccc: 2 rounds' in l for l in self.log_lines()))

    def test_an_entrys_own_max_rounds_wins_over_the_round_cap(self):
        self.cfg['dispatchCheck'] = {'roundCap': 2}
        self.write('queue/lens-watch/pr7.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'code'}], 'maxRounds': 3}))
        for h in (HEAD, HEAD2, HEAD3):
            self.w.prs[7] = green(h)
            self.run_filler()
        self.assertEqual(self.started_ids(), ['lens-7-code-a1b2c3d', 'lens-7-code-bbbbbbb', 'lens-7-code-ccccccc'])

    def test_a_broken_watch_file_or_missing_rules_is_refused(self):
        self.write('queue/lens-watch/bad.json', '{"pr": "seven"}')
        os.remove(self.rules)
        self.w.prs[7] = green()
        self.run_filler()
        lines = self.log_lines()
        self.assertTrue(any('refused lens-watch/bad.json' in l for l in lines))
        self.assertTrue(any('waiting lens-watch/pr7.json: the lens rules file' in l for l in lines))
        self.assertEqual(self.started_ids(), [])

    def test_every_lens_task_ends_with_its_repositorys_post_format_once(self):
        fmt = self.write('fmt/lens-post.md', 'lens: <name> · read at: <sha>\nblocker: none\nmajor: none\n')
        self.cfg['lensPostFormat'] = {'Example/App': fmt, 'other/repo': self.write('fmt/other.md', 'OTHER\n')}
        with open(self.rules, 'w') as f:        # the lens-watch brief carries the format in its rules, rewrapped
            f.write('Lens rules.\nlens: <name> · read at: <sha>\n  blocker: none\nmajor: none\n')
        self.item('hand', kind='lens', priority=9)
        self.item('mine', kind='writer', priority=8)
        self.w.prs[7] = green()
        self.run_filler()
        tasks = {s['task']['title']: s['task']['task'] for s in self.w.api.starts}
        self.assertTrue(tasks['Task hand'].endswith('\n\nlens: <name> · read at: <sha>\nblocker: none\nmajor: none\n'),
                        tasks['Task hand'])
        for title in ('Task mine', 'lens code #7 a1b2c3d'):
            self.assertNotIn('blocker: none', tasks[title])
        self.assertNotIn('OTHER', ''.join(tasks.values()))
        self.assertEqual(sf.Filler(self.cfg, self.w).lens_post_format({'kind': 'lens', 'repo': 'third/repo'}), '')

    def test_a_missing_or_empty_post_format_keeps_lens_items_queued(self):
        self.cfg['lensPostFormat'] = os.path.join(self.tmp, 'fmt/none.md')
        self.item('hand', kind='lens')
        self.item('mine', kind='writer')
        self.w.prs[7] = green()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['mine'])
        self.write('fmt/none.md', '\n  \n')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['mine'])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'hand.json')))
        lines = self.log_lines()
        self.assertTrue(any('waiting hand: the lens post format file' in l and 'cannot be read' in l for l in lines))
        self.assertTrue(any('waiting hand: the lens post format file' in l and 'is empty' in l for l in lines))
        for bad in (5, '', {}, {'not a repo': '/x'}, {'a/b': ''}):
            self.cfg['lensPostFormat'] = bad
            path = os.path.join(self.tmp, 'config.json')
            with open(path, 'w') as fh:
                json.dump(self.cfg, fh)
            with self.subTest(bad=bad), self.assertRaises(sf.ConfigError):
                sf.load_config(path)

    def test_retried_lens_watch_item_does_not_double_count_against_max_rounds(self):
        # Round 1 on HEAD failed and retried as .r2: both started/ files belong to round 1, so round 2 on HEAD2
        # still renders with round == 2 instead of exhausting default maxRounds (2) or inflating round to 3.
        self.w.prs[7] = green(HEAD)
        self.run_filler()
        iid1 = f'lens-7-code-{HEAD[:7]}'
        self.assertIn(iid1, self.started_ids())
        t1 = sf.read_json(os.path.join(self.q, 'started', iid1 + '.json'))['taskId']
        for c in self.w.api.live:
            if c['taskId'] == t1:
                c['status'], c['live'] = 'failed', False
        # Re-queue round 1 so filler retries it as .r2.
        self.item(iid1, kind='lens', lens='code', pr=7, readyWhen={'type': 'pr-green', 'pr': 7, 'head': HEAD})
        self.run_filler()
        self.assertIn(iid1 + '.r2', self.started_ids())
        for c in self.w.api.live:
            c['status'], c['live'] = 'completed', False
        # Head moves to HEAD2: round 2 must still be rendered with round == 2.
        self.w.prs[7] = green(HEAD2)
        self.run_filler()
        iid2 = f'lens-7-code-{HEAD2[:7]}'
        self.assertIn(iid2, self.started_ids())
        rec2 = sf.read_json(os.path.join(self.q, 'started', iid2 + '.json'))
        self.assertEqual(rec2.get('round'), 2)


class Backlog(Base):
    """Standing work in backlog/ next to the queue folder: started only into slots no ready queue item fits."""

    def setUp(self):
        super().setUp()
        self.backlog = os.path.join(self.tmp, 'backlog')
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['machines']['local']['maxAgents'] = 1

    def standing(self, iid, **extra):
        return self.item(iid, folder=self.backlog, **extra)

    def settle_all(self):
        for c in self.w.api.live:
            c['status'], c['live'] = 'completed', False

    def test_invalid_repeat_intervals_do_not_block_other_work(self):
        filler = sf.Filler(self.cfg, self.w)
        for minutes in (float('nan'), float('inf'), 1e15, 10**400):
            with self.subTest(minutes=minutes):
                path = self.standing('invalid', repeat=minutes)
                _, why = filler.read_item(path, backlog=True)
                self.assertIsNotNone(why)
        self.standing('invalid', repeat=1e15)
        self.standing('date-overflow', repeat=4_300_000_000)
        for name in ('invalid', 'date-overflow'):
            self.write(f'queue/started/{name}.r1.json', json.dumps({'startedAt': NOW.isoformat()}))
        self.standing('valid')
        self.assertEqual(self.run_filler(), 0)
        self.assertIn('valid', self.started_ids())
        self.assertEqual(len([line for line in self.log_lines() if 'refused backlog/' in line]), 2)

    def test_queue_items_go_before_backlog_items(self):
        self.standing('b1', priority=99)
        self.item('w1', priority=0)
        self.run_filler()
        self.assertEqual([b['task']['title'] for b in self.w.api.starts], ['Task w1'])
        self.assertTrue(os.path.exists(os.path.join(self.backlog, 'b1.json')))
        self.settle_all()                                   # w1 is done: its slot is free, the queue is empty
        self.run_filler()
        self.assertEqual(self.started_ids(), ['b1', 'w1'])
        rec = json.load(open(os.path.join(self.q, 'started', 'b1.json')))
        self.assertEqual(rec['backlog'], 'b1')
        self.assertFalse(os.path.exists(os.path.join(self.backlog, 'b1.json')))   # a one-off moves like a queue item
        self.assertTrue(any('started b1 from the backlog on local' in l for l in self.log_lines()))

    def test_a_queue_item_that_cannot_run_does_not_hold_back_the_backlog(self):
        self.item('w1', machines=['north'])                 # north has no slots: the queue has nothing for local
        self.item('w2', readyWhen={'type': 'pr-merged', 'pr': 7})
        self.w.prs[7] = {'state': 'OPEN', 'headRefOid': HEAD, 'checks': []}
        self.standing('b1')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['b1'])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))

    def test_a_backlog_item_killed_half_way_is_never_started_twice(self):
        self.standing('b1')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.w.now = lambda: NOW + datetime.timedelta(minutes=1)
        self.run_filler()                                   # asks again with the same request id: the same task
        self.settle_all()
        self.run_filler()
        self.run_filler()
        self.assertEqual(len(self.w.api.by_request), 1)
        self.assertEqual(self.started_ids(), ['b1'])
        self.assertFalse(os.path.exists(os.path.join(self.backlog, 'b1.json')))

    def test_a_repeating_item_runs_again_only_after_its_last_run_and_gap(self):
        self.standing('r', repeat=30)
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.run_filler()                                   # killed half-way: finished, not started again
        self.assertEqual((len(self.w.api.by_request), self.started_ids()), (1, ['r.r1']))
        self.cfg['machines']['local']['maxAgents'] = 3
        self.run_filler()                                   # room, but r.r1 is still live
        self.assertEqual(len(self.w.api.by_request), 1)
        self.assertTrue(any('waiting backlog/r.json: its last run r.r1 is still live' in l for l in self.log_lines()))
        self.settle_all()
        self.w.now = lambda: NOW + datetime.timedelta(minutes=29)
        self.run_filler()
        self.assertEqual(len(self.w.api.by_request), 1)
        self.assertTrue(any('repeats every 30 min, next after 2026-11-21T12:30:00Z' in l for l in self.log_lines()))
        self.w.now = lambda: NOW + datetime.timedelta(minutes=31)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['r.r1', 'r.r2'])
        self.assertEqual(len({b['requestId'] for b in self.w.api.starts}), 2)
        self.assertTrue(os.path.exists(os.path.join(self.backlog, 'r.json')))     # standing: it stays

    def test_expired_broken_and_clashing_backlog_items_are_refused_and_kept(self):
        self.standing('old', expires='2026-11-21T11:00:00Z')
        self.standing('bad', repeat=-1)
        self.standing('badexp', expires='tomorrow')
        self.standing('w1')
        self.item('w1', machines=['north'])
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        lines = self.log_lines()
        for frag in ('not starting backlog/old.json: it expired at 2026-11-21T11:00:00Z',
                     'refused backlog/bad.json: "repeat" must be', 'refused backlog/badexp.json: "expires" must be',
                     'refused backlog/w1.json: the queue has an item with the same id'):
            self.assertTrue(any(frag in l for l in lines), frag)
        self.assertEqual(sorted(os.listdir(self.backlog)), ['bad.json', 'badexp.json', 'old.json', 'w1.json'])
        self.run_filler()
        self.assertEqual(self.log_lines(), lines)           # once, not every run
        self.standing('later', expires='2026-11-22T00:00:00Z')
        self.run_filler()
        self.assertIn('later', self.started_ids())

    def test_an_old_config_without_a_backlog_folder_or_alarm_settings_works(self):
        cfg = {k: v for k, v in self.cfg.items() if k not in ('backlogDir', 'idleAlarm')}
        path = self.write('old-cfg.json', json.dumps(cfg))
        loaded = sf.load_config(path)
        self.assertEqual(loaded['backlogDir'], self.backlog)                       # next to the queue folder
        self.assertFalse(os.path.exists(self.backlog))
        self.item('w1')
        self.assertEqual(sf.run_once(loaded, self.w), 0)
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertFalse(os.path.exists(self.backlog))                             # never made by the filler

    def test_a_repeat_still_live_under_the_old_parent_is_not_run_again_after_a_handover(self):
        self.standing('r', repeat=30)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['r.r1'])
        old = self.w.api.live
        self.w.api.live, self.w.api.others = [], {'thread-orch': old}   # r.r1 runs on under the old parent
        self.cfg['parentThreadId'] = 'thread-new'
        self.w.now = lambda: NOW + datetime.timedelta(minutes=31)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['r.r1'])
        self.assertTrue(any('waiting backlog/r.json: its last run r.r1 is still live' in l for l in self.log_lines()))
        self.settle_all()
        for c in old:
            c['status'], c['live'] = 'completed', False
        self.run_filler()
        self.assertEqual(self.started_ids(), ['r.r1', 'r.r2'])

    def test_a_repeat_whose_old_parent_is_gone_runs_again(self):
        self.standing('r', repeat=30)
        self.run_filler()
        self.w.api.live, self.w.api.gone = [], {'thread-orch'}          # the old parent was archived
        self.cfg['parentThreadId'] = 'thread-new'
        self.w.now = lambda: NOW + datetime.timedelta(minutes=31)
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['r.r1', 'r.r2'])

    def test_a_queue_item_backing_off_keeps_its_slot_from_the_backlog(self):
        self.item('w1')
        self.standing('b1')
        self.w.api.refuse_next = [('parent_not_active', 'no run')]
        self.run_filler()                                   # w1 refused: 60 s backoff on local
        self.assertEqual(self.started_ids(), [])
        self.w.now = lambda: NOW + datetime.timedelta(seconds=30)
        self.run_filler()                                   # still backing off: the slot stays w1's
        self.assertEqual(self.started_ids(), [])
        self.w.now = lambda: NOW + datetime.timedelta(seconds=61)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])

    def test_a_queue_item_refused_for_good_keeps_no_slot_and_says_so_once(self):
        self.item('w1')
        self.standing('b1')
        self.standing('b2', priority=-1)
        self.w.api.refuse_next = [('model_unavailable', 'no such model')]
        self.run_filler()                                   # w1 refused for a reason that never clears
        self.assertEqual(self.started_ids(), ['b1'])        # the backlog takes the slot in the same run
        self.settle_all()
        self.w.now = lambda: NOW + datetime.timedelta(seconds=30)
        self.run_filler()                                   # w1 still backs off: no slot kept for it
        self.assertEqual(self.started_ids(), ['b1', 'b2'])
        lines = [l for l in self.log_lines() if 'not keeping a slot on local for w1: refused model_unavailable' in l]
        self.assertEqual(len(lines), 1)
        self.assertFalse(any('keeping a slot on local for w1' in l and 'not' not in l for l in self.log_lines()))

    def test_a_queue_item_refused_for_usage_keeps_no_slot_in_the_same_run(self):
        self.meter('claude-anne', 40)
        self.item('w1', account=['claude-anne'])
        self.standing('b1')
        self.w.api.refuse_next = [('usage_pacing_hold', 'claude-anne is ahead of pace')]
        self.run_filler()
        self.assertEqual(self.started_ids(), ['b1'])        # only the account backs off; the slot is free
        self.assertFalse(any('keeping a slot' in l for l in self.log_lines()))   # neither kept nor "not kept"

    def test_a_queue_item_named_like_a_repeat_run_is_refused_not_overwritten(self):
        self.cfg['machines']['local']['maxAgents'] = 3
        self.standing('r', repeat=30)
        self.item('r.r1')
        self.run_filler()
        self.assertEqual(len(self.w.api.by_request), 1)
        rec = json.load(open(os.path.join(self.q, 'started', 'r.r1.json')))
        self.assertNotIn('backlog', rec)                    # the queue item's record is not overwritten
        self.assertTrue(any('refused backlog/r.json: another item is named like its runs (r.r1)' in l
                            for l in self.log_lines()))

    def test_old_runs_of_a_repeating_item_are_pruned(self):
        self.standing('r', repeat=0)
        for i in range(8):
            self.w.now = lambda i=i: NOW + datetime.timedelta(minutes=i)
            self.run_filler()
            self.settle_all()
        self.assertEqual(self.started_ids(), ['r.r4', 'r.r5', 'r.r6', 'r.r7', 'r.r8'])   # the last 5 runs
        self.w.now = lambda: NOW + datetime.timedelta(minutes=9)
        self.run_filler()
        self.assertIn('r.r9', self.started_ids())

    def test_a_backlog_start_without_a_clear_answer_keeps_its_backoff_after_its_item_expires(self):
        self.standing('b1', expires='2026-11-21T12:00:30Z')
        self.w.api.refuse_next = [('orchestration_error', 'the machine stopped answering')]
        self.run_filler()                                   # unclear: the marker stays, backoff until 12:01:00
        asked = len(self.w.api.starts)
        for s in (40, 45, 50):                              # expired now, the backoff still holds
            self.w.now = lambda s=s: NOW + datetime.timedelta(seconds=s)
            self.run_filler()
        self.assertEqual(len(self.w.api.starts), asked)
        self.w.now = lambda: NOW + datetime.timedelta(seconds=61)
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), asked + 1)
        self.assertEqual(self.w.api.starts[-1]['requestId'], self.w.api.starts[0]['requestId'])


class Retired(Base):
    """A waiting item that can never start, or waited too long, moves to retired/ with its reason (fork-kit: stale
    held lenses of merged PRs piled up for weeks)."""

    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0
        self.retired = os.path.join(self.tmp, 'retired')
        self.parked = os.path.join(self.tmp, 'parked')
        self.cfg['retire'] = {'dirs': [self.parked]}

    def gone(self, iid):
        return sf.read_json(os.path.join(self.retired, iid + '.json'))

    def test_a_closed_pr_retires_its_waiting_items_once(self):
        self.w.prs[7] = dict(pending(), state='CLOSED')
        q = self.item('g7', kind='lens', readyWhen={'type': 'pr-green', 'pr': 7})
        self.item('m7', readyWhen={'type': 'pr-merged', 'pr': 7})
        p = self.item('p7', kind='lens', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 7})
        self.run_filler()
        self.assertEqual(sorted(os.listdir(self.retired)), ['g7.json', 'm7.json', 'p7.json'])
        self.assertEqual({k: self.gone('g7')[k] for k in ('retiredReason', 'retiredAt', 'retiredFrom')},
                         {'retiredReason': 'PR #7 is closed', 'retiredAt': '2026-11-21T12:00:00Z',
                          'retiredFrom': self.q})
        self.assertEqual(self.gone('m7')['retiredReason'], 'PR #7 is closed without a merge')
        self.assertEqual(self.gone('p7')['retiredFrom'], self.parked)
        self.assertFalse(os.path.exists(q) or os.path.exists(p))
        self.assertEqual(sorted(n[1].split(':')[1] for n in self.w.api.notified if n[1].startswith('retired:')),
                         ['g7', 'm7'])     # parked items were put there by hand: logged only
        before = (sorted(os.listdir(self.retired)), len(self.w.api.notified))
        self.run_filler()                  # runs again: nothing left to move, nobody told twice
        self.assertEqual((sorted(os.listdir(self.retired)), len(self.w.api.notified)), before)

    def test_a_merged_pr_retires_what_waits_for_its_ci_and_starts_what_waits_for_its_merge(self):
        self.w.prs[7] = dict(pending(), state='MERGED')
        self.item('g7', kind='lens', readyWhen={'type': 'pr-green', 'pr': 7})
        self.item('m7', readyWhen={'type': 'pr-merged', 'pr': 7})
        self.item('p7', folder=self.parked, readyWhen={'type': 'pr-merged', 'pr': 7})     # held by hand: stays
        self.item('w7', folder=self.parked, pr=7, lenses=[{'lens': 'code'}])               # a lens-watch file
        self.run_filler()
        self.assertEqual(self.started_ids(), ['m7'])
        self.assertEqual(sorted(os.listdir(self.retired)), ['g7.json', 'w7.json'])
        self.assertEqual(self.gone('w7')['retiredReason'], 'PR #7 is merged')
        self.assertEqual(os.listdir(self.parked), ['p7.json'])

    def test_an_open_pr_keeps_its_waiting_items_and_parked_folders_cost_one_gh_list_per_repo(self):
        self.w.prs[7] = pending()
        self.w.prs[8] = dict(pending(), state='MERGED')
        for i in range(3):
            self.item(f'p{i}', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 7})
        self.item('q7', kind='lens', readyWhen={'type': 'pr-green', 'pr': 7})
        self.item('p8', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 8})
        self.run_filler()
        self.run_filler()
        self.assertEqual(sorted(os.listdir(self.parked)), ['p0.json', 'p1.json', 'p2.json'])
        self.assertEqual(os.listdir(self.retired), ['p8.json'])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'q7.json')))
        self.assertEqual(len([c for c in self.w.gh_calls if c[:2] == ['pr', 'list']]), 1)   # kept between runs
        self.w.gh_down = True                       # unreadable is not closed: kept, the log says why
        shutil.rmtree(self.retired)
        self.item('p9', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 9})
        os.remove(os.path.join(self.state, 'closed-prs.json'))
        self.run_filler()
        self.assertFalse(os.path.exists(self.retired))
        self.assertTrue(any('retire: closed PRs of example/app unreadable' in l for l in self.log_lines()))

    def test_an_item_waiting_longer_than_after_days_is_retired(self):
        self.w.prs[7] = pending()
        old = (NOW - datetime.timedelta(days=8)).timestamp()
        self.item('q-old', kind='lens', mtime=old, readyWhen={'type': 'pr-green', 'pr': 7})
        self.item('q-new', kind='lens', mtime=(NOW - datetime.timedelta(days=6)).timestamp(),
                  readyWhen={'type': 'pr-green', 'pr': 7})
        self.item('p-old', folder=self.parked, mtime=old)
        self.item('p-repeat', folder=self.parked, mtime=old, repeat=60)        # standing work: never
        self.item('p-back', folder=self.parked, mtime=old, retiredReason='x',  # moved back from retired/ 2 days ago
                  retiredAt=sf.iso(NOW - datetime.timedelta(days=2)))
        self.run_filler()
        self.assertEqual(sorted(os.listdir(self.retired)), ['p-old.json', 'q-old.json'])
        self.assertEqual(self.gone('q-old')['retiredReason'],
                         'waited over 7 days (PR #7 fork-ci-result not green on a1b2c3d)')
        self.assertEqual(self.gone('p-old')['retiredReason'], 'parked over 7 days')
        self.cfg['retire']['afterDays'] = 0         # off
        self.item('p-old2', folder=self.parked, mtime=old)
        self.run_filler()
        self.assertIn('p-old2.json', os.listdir(self.parked))

    def test_a_retire_stopped_half_way_finishes_once_and_never_writes_over_another_item(self):
        self.w.prs[7] = dict(pending(), state='CLOSED')
        p = self.item('p7', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 7})
        same = dict(sf.read_json(p), retiredReason='older', retiredAt='2026-11-01T00:00:00Z')
        sf.write_json(os.path.join(self.retired, 'p7.json'), same)     # copied, the source not yet removed
        self.item('p8', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 7})
        sf.write_json(os.path.join(self.retired, 'p8.json'), {'id': 'p8', 'title': 'another item'})
        self.run_filler()
        self.assertEqual(sorted(os.listdir(self.retired)), ['p7.json', 'p8.2.json', 'p8.json'])
        self.assertEqual(self.gone('p7')['retiredReason'], 'PR #7 is closed')
        self.assertEqual(self.gone('p8'), {'id': 'p8', 'title': 'another item'})
        self.assertEqual(os.listdir(self.parked), [])
        self.cfg['retire']['dirs'].append(self.retired)   # its own folder is never swept
        self.run_filler()
        self.assertEqual(sorted(os.listdir(self.retired)), ['p7.json', 'p8.2.json', 'p8.json'])

    def test_retire_waiting_keeps_queue_file_until_notify_delivers_and_uses_readywhen_reason(self):
        # 1. Refused notify keeps queue/<id>.json until notify succeeds (no lost parent note); crash after notify
        # before retire finishes on next run without sending a duplicate notification.
        self.w.prs[7] = dict(pending(), state='CLOSED')
        self.w.prs[10] = pending()
        # Open waitsFor + closed readyWhen: retiredReason must name the closed readyWhen PR (#7), not waitsFor (#10).
        q = self.item('g7', kind='lens', waitsFor=[{'type': 'pr-merged', 'pr': 10}],
                      readyWhen={'type': 'pr-green', 'pr': 7})
        self.w.api.notify_refuse = 'slots_full'
        self.run_filler()
        self.assertTrue(os.path.exists(q))
        self.assertFalse(os.path.exists(self.retired))
        self.assertEqual(self.w.api.notified, [])
        # Notify now succeeds, but crash right inside retire() before moving the file.
        self.w.api.notify_refuse = None
        real_retire = sf.Filler.retire
        sf.Filler.retire = lambda *a, **kw: (_ for _ in ()).throw(Crash())
        try:
            with self.assertRaises(Crash):
                self.run_filler()
        finally:
            sf.Filler.retire = real_retire
        self.assertTrue(os.path.exists(q))
        self.assertEqual(len(self.w.api.notified), 1)
        # Next run sees the request id in told.json, does not notify again, and completes the move with PR #7's reason.
        self.run_filler()
        self.assertFalse(os.path.exists(q))
        self.assertEqual(len(self.w.api.notified), 1)
        self.assertEqual(self.gone('g7')['retiredReason'], 'PR #7 is closed')

    def test_retire_parked_skips_held_duplicates_autostep_and_falls_back_past_1000_closed_prs(self):
        # Keep items in held/ outside focus so hold_unfocused() does not move them back to queue/.
        self.cfg['focus'] = ['ci']
        self.cfg['areas'] = {'ci': ['.github/**'], 'app': ['src/**']}
        # 1. Listing held/ in retire.dirs must not sweep held/ twice with aged=True.
        held = os.path.join(self.q, 'held')
        old = (NOW - datetime.timedelta(days=8)).timestamp()
        self.w.prs[2050] = pending()
        h_old = self.item('h-old', folder=held, mtime=old, area='app', readyWhen={'type': 'pr-green', 'pr': 2050})
        self.cfg['retire']['dirs'].append(held)
        # 2. Autostep item in held/ is skipped by retire_parked while autostep is on (cancel_stale owns it; steps_cut
        # keeps cancel_stale from cancelling it so this proves retire_parked skips it).
        self.cfg['autostep'] = {'enabled': True, 'repository': 'example/app', 'cancelledDir': os.path.join(self.tmp, 'can')}
        self.w.api.steps_cut = True
        self.w.prs[500] = dict(pending(), state='CLOSED')
        self.w.prs[501] = dict(pending(), state='CLOSED')
        for n in range(1001, 2001):
            self.w.prs[n] = dict(pending(), state='MERGED')
        h_auto = self.item('auto-501', folder=held, area='app', readyWhen={'type': 'pr-green', 'pr': 501},
                           autostep={'pr': 501, 'head': HEAD, 'key': f'501:{HEAD}:fix'})
        # 3. Older closed PR (#500, outside newest 1000 closed PRs #1001..#2000) in held/ falls back to gh pr view,
        # while recent open PR (#2050 >= oldest 1001) makes no gh pr view call.
        h_500 = self.item('h-500', folder=held, area='app', readyWhen={'type': 'pr-green', 'pr': 500})
        self.run_filler()
        self.assertTrue(os.path.exists(h_old))
        self.assertTrue(os.path.exists(h_auto))
        self.assertFalse(os.path.exists(h_500))
        self.assertEqual(self.gone('h-500')['retiredReason'], 'PR #500 is closed')
        views = [c for c in self.w.gh_calls if c[:2] == ['pr', 'view']]
        self.assertTrue(any('500' in c for c in views))
        self.assertFalse(any('2050' in c for c in views))

    def test_retire_parked_per_pr_error_does_not_block_repo_and_handles_bad_oldest(self):
        self.cfg['focus'] = ['ci']
        self.cfg['areas'] = {'ci': ['.github/**'], 'app': ['src/**']}
        held = os.path.join(self.q, 'held')
        for n in range(1001, 2001):
            self.w.prs[n] = dict(pending(), state='MERGED')
        self.w.prs[500] = dict(pending(), state='CLOSED')
        # PR #100 is absent from self.w.prs so gh pr view 100 raises (deleted PR / issue number).
        # Alphabetically 'a-bad' runs before 'b-500' and 'c-1500' in held/ and before parked/ items.
        h_bad = self.item('a-bad', folder=held, area='app', readyWhen={'type': 'pr-green', 'pr': 100})
        h_500 = self.item('b-500', folder=held, area='app', readyWhen={'type': 'pr-green', 'pr': 500})
        h_1500 = self.item('c-1500', folder=held, area='app', readyWhen={'type': 'pr-green', 'pr': 1500})
        p_1600 = self.item('p-1600', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 1600})
        p_bad2 = self.item('p-bad2', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 100})
        self.run_filler()
        self.assertTrue(os.path.exists(h_bad))
        self.assertTrue(os.path.exists(p_bad2))
        self.assertFalse(os.path.exists(h_500))
        self.assertFalse(os.path.exists(h_1500))
        self.assertFalse(os.path.exists(p_1600))
        self.assertEqual(self.gone('b-500')['retiredReason'], 'PR #500 is closed')
        self.assertEqual(self.gone('c-1500')['retiredReason'], 'PR #1500 is merged')
        self.assertEqual(self.gone('p-1600')['retiredReason'], 'PR #1600 is merged')
        # Per-PR note logged once, repo-wide unread note NOT logged, and #100 only queried once this run.
        pr100_notes = [l for l in self.log_lines() if 'retire: PR #100 unreadable' in l]
        self.assertEqual(len(pr100_notes), 1)
        self.assertFalse(any('closed PRs of example/app unreadable' in l for l in self.log_lines()))
        views_100 = [c for c in self.w.gh_calls if c[:3] == ['pr', 'view', '100']]
        self.assertEqual(len(views_100), 1)
        # Running again does not duplicate the per-PR note and still retires new parked items.
        p_1700 = self.item('p-1700', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 1700})
        self.run_filler()
        self.assertFalse(os.path.exists(p_1700))
        self.assertEqual(len([l for l in self.log_lines() if 'retire: PR #100 unreadable' in l]), 1)

        # Repo-wide closed_prs_row failure still lands in unread[repo] and notes once.
        self.w.unreadable = {'other/repo'}
        p_other = self.item('p-other', folder=self.parked, repo='other/repo', readyWhen={'type': 'pr-green', 'pr': 10})
        self.run_filler()
        self.assertTrue(os.path.exists(p_other))
        self.assertTrue(any('closed PRs of other/repo unreadable' in l for l in self.log_lines()))
        self.w.unreadable = set()
        os.remove(p_other)
        os.remove(h_bad)
        os.remove(p_bad2)

        # Corrupted closed-prs.json: missing oldest with no digit keys must not raise ValueError.
        closed_path = os.path.join(self.state, 'closed-prs.json')
        sf.write_json(closed_path, {'example/app': {'at': sf.iso(NOW), 'prs': {'bad': 'CLOSED'}, 'cut': True}})
        p_nodigit = self.item('p-nodigit', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 500})
        self.run_filler()
        self.assertFalse(os.path.exists(p_nodigit))
        self.assertEqual(self.gone('p-nodigit')['retiredReason'], 'PR #500 is closed')

        # Corrupted closed-prs.json: bool oldest must be ignored and inferred from digit keys in prs.
        self.w.gh_calls.clear()
        self.w.prs[2050] = pending()
        sf.write_json(closed_path, {
            'example/app': {'at': sf.iso(NOW), 'prs': {'1001': 'MERGED', '1002': 'MERGED'}, 'cut': True, 'oldest': True}
        })
        p_bool_old = self.item('p-bool-old', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 500})
        p_bool_new = self.item('p-bool-new', folder=self.parked, readyWhen={'type': 'pr-green', 'pr': 2050})
        self.run_filler()
        self.assertFalse(os.path.exists(p_bool_old))
        self.assertTrue(os.path.exists(p_bool_new))
        self.assertFalse(any(c[:3] == ['pr', 'view', '2050'] for c in self.w.gh_calls))


class IdleAlarm(Base):
    """Free slots with nothing ready for them: one message to the parent after 3 runs in a row, at most every 15
    minutes; never when the slots are full or no account has usage left there."""

    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0

    def at(self, minutes):
        self.w.now = lambda: NOW + datetime.timedelta(minutes=minutes)

    def runs(self, n, start=0.0):
        for i in range(n):
            self.at(start + i)
            self.assertEqual(self.run_filler(), 0)

    def alarm_lines(self):
        return [l for l in self.log_lines() if 'idle alarm' in l]

    def test_three_idle_runs_send_one_message_per_idle_streak(self):
        self.runs(2)
        self.assertEqual(self.w.api.notified, [])
        self.runs(1, start=2)
        self.assertEqual(len(self.w.api.notified), 1)
        parent, rid, text = self.w.api.notified[0]
        self.assertEqual(parent, 'thread-orch')
        self.assertRegex(rid, r'^idle-alarm:[0-9a-f]{16}$')
        self.assertIn('slots idle: local 3/3 agents (2/2 writers) free since 2026-11-21T12:00:00Z', text)
        self.assertIn('queue+backlog empty for those machines', text)
        self.assertNotIn('north', text)
        self.runs(40, start=3)                              # still idle: the same streak, no second message
        self.assertEqual(len(self.w.api.notified), 1)
        self.busy_run(43)
        self.runs(3, start=44)                              # a new streak: one more, with its own request id
        self.assertEqual(len(self.w.api.notified), 2)
        self.assertNotEqual(self.w.api.notified[1][1], rid)
        self.busy_run(47)
        self.runs(4, start=48)                              # another one at once: 15 minutes between two alarms
        self.assertEqual(len(self.w.api.notified), 2)
        self.assertEqual(len(self.alarm_lines()), 2)        # every alarm is logged
        self.assertTrue(all('idle alarm sent to thread-orch' in l for l in self.alarm_lines()))
        # idleAlarm.to: each parent named there gets it; a settled one is skipped, and the log says so
        self.cfg['idleAlarm'] = {'to': ['thread-orch', 'thread-reviews']}
        self.w.api.own, self.w.api.settled_ids = {'thread-reviews': []}, {'thread-orch'}
        self.runs(1, start=62)
        self.assertEqual([n[0] for n in self.w.api.notified[2:]], ['thread-reviews'])
        self.assertTrue(any('idle alarm NOT sent to thread-orch: its parent thread thread-orch was settled' in l
                            for l in self.alarm_lines()))

    def busy_run(self, minute):
        self.w.api.live = [{'taskId': f't{i}', 'status': 'running', 'live': True, 'environmentId': None}
                           for i in range(3)]
        self.runs(1, start=minute)
        self.w.api.live = []

    def test_an_item_that_is_queued_but_not_ready_is_work_for_its_machines(self):
        self.w.prs[7] = pending()
        for ready in ({'type': 'pr-green', 'pr': 7}, {'type': 'pr-merged', 'pr': 7}):
            with self.subTest(ready=ready):
                path = self.item('w1', readyWhen=ready)
                self.runs(5)
                self.assertEqual((self.w.api.notified, self.started_ids()), ([], []))
                os.remove(path)
        self.item('w2', machines=['north'], readyWhen={'type': 'pr-green', 'pr': 7})   # no work for local
        self.runs(3, start=5)
        self.assertEqual(len(self.w.api.notified), 1)
        self.assertIn('slots idle: local', self.w.api.notified[0][2])

    def test_an_item_that_can_never_start_does_not_silence_the_alarm_in_600_runs(self):
        closed = dict(green(), state='CLOSED')
        self.cfg['usage']['maxAgeMinutes'] = 10000
        for name, ready, pr, why, alarms in (
                ('merged-closed', {'type': 'pr-merged', 'pr': 7}, closed, 'PR #7 is closed without a merge', 1),
                ('green-closed', {'type': 'pr-green', 'pr': 7}, closed, 'PR #7 is closed', 1),
                ('green-merged', {'type': 'pr-green', 'pr': 7}, dict(green(), state='MERGED'), 'PR #7 is merged', 1),
                ('head-moved', {'type': 'pr-green', 'pr': 7, 'head': HEAD}, green(HEAD2),
                 'PR #7 head moved from a1b2c3d to bbbbbbb', 1),
                ('still-red', {'type': 'pr-green', 'pr': 7}, red(), None, 0)):      # a rerun may turn it green
            with self.subTest(name):
                shutil.rmtree(self.state, True)
                self.w.api.notified.clear()
                self.w.prs[7] = pr
                path = self.item(name, readyWhen=ready)
                self.runs(600)
                texts = [t for _, _, t in self.w.api.notified]
                self.assertEqual(len([t for t in texts if 'slots idle: local' in t]), alarms)
                gone = pr['state'] != 'OPEN'      # closed or merged: retired, told once; a moved head: told, kept
                dest = os.path.join(self.tmp, 'retired', name + '.json')
                self.assertEqual([t for t in texts if 'slots idle' not in t], [
                    f'[slot filler] {name} retired: {why}. Moved to {dest}; to queue it again, move it back with '
                    'another readyWhen.' if gone else
                    f'[slot filler] {name} can not start any more: {why}. Delete {path}, or queue it again with '
                    'another readyWhen.'] if why else [])
                self.assertEqual((os.path.exists(path), os.path.exists(dest)), (not gone, gone))
                if os.path.exists(path):
                    os.remove(path)

    def test_a_dead_item_is_told_once_to_its_parent_and_is_work_again_when_its_pr_reopens(self):
        self.w.api.own = {'thread-reviews': []}
        self.w.prs[7] = green(HEAD2)
        self.item('w1', parentThreadId='thread-reviews', readyWhen={'type': 'pr-green', 'pr': 7, 'head': HEAD})
        self.runs(1)
        self.w.prs[7] = green(HEAD3)                        # moved again: no news
        self.runs(2, start=1)
        self.assertEqual([n[:2] for n in self.w.api.notified if n[1].startswith('dead:')],
                         [('thread-reviews', 'dead:w1:7:a1b2c3d')])
        self.assertEqual(len(self.w.api.notified), 2)       # and the idle alarm
        self.w.prs[7] = pending()                           # opened again, at its head
        self.runs(1, start=3)
        self.assertEqual(sf.read_json(os.path.join(self.state, 'idle.json'))['machines'], {})
        self.w.gh_down = True                               # unreadable is not dead
        self.runs(4, start=4)
        self.assertEqual(len(self.w.api.notified), 2)

    def test_a_waiting_writer_is_work_for_a_machine_whose_writer_slots_are_taken(self):
        self.w.prs[7] = pending()
        self.w.api.live = [{'taskId': f't{i}', 'status': 'running', 'live': True, 'environmentId': None}
                           for i in range(2)]               # 2 writers: the last slot takes only a lens or other
        self.item('w1', readyWhen={'type': 'pr-green', 'pr': 7})
        self.runs(3)
        self.assertEqual(self.w.api.notified, [])

    def test_a_lost_answer_never_drops_the_alarm_of_a_machine_that_joined_since(self):
        self.cfg['machines']['north']['maxAgents'] = 2
        north = [{'taskId': f'n{i}', 'status': 'running', 'live': True, 'environmentId': 'env-north'}
                 for i in range(2)]
        self.w.api.live, taken, sent = north, {}, self.w.api.notify

        def lost(parent, rid, text):                        # T3 takes one message per id; the answer is lost
            taken.setdefault(rid, text)
            raise sf.ApiError('POST /api/fork/delegate/notify: timed out')
        self.w.api.notify = lost
        self.runs(5)
        self.assertEqual(len(taken), 1)
        self.runs(1, start=17)                              # the same machines: the same message
        self.assertEqual(len(taken), 1)
        self.w.api.live = []
        self.runs(5, start=18)
        self.w.api.notify = lambda p, rid, text: taken.setdefault(rid, text) and {'state': 'sent'}
        self.runs(1, start=33)
        self.w.api.notify = sent
        self.assertEqual(len(taken), 2)
        self.assertIn('; north 2/2 agents', list(taken.values())[1])
        self.runs(20, start=34)
        self.assertEqual(self.w.api.notified, [])

    def test_a_busy_run_restarts_the_count(self):
        self.runs(2)
        self.w.api.live = [{'taskId': f't{i}', 'status': 'running', 'live': True, 'environmentId': None}
                           for i in range(3)]
        self.runs(1, start=2)                               # full now
        self.assertEqual(sf.read_json(os.path.join(self.state, 'idle.json'))['machines'], {})
        self.w.api.live = []
        self.runs(2, start=3)
        self.assertEqual(self.w.api.notified, [])
        self.runs(1, start=5)
        self.assertEqual(len(self.w.api.notified), 1)

    def test_never_when_the_slots_are_full(self):
        self.w.api.live = [{'taskId': f't{i}', 'status': 'running', 'live': True, 'environmentId': None}
                           for i in range(3)]
        self.runs(6)
        self.assertEqual(self.w.api.notified, [])
        self.assertEqual(self.alarm_lines(), [])

    def test_never_when_the_usage_guard_would_refuse_every_account(self):
        self.cfg['defaults']['account'] = ['claude-anne', 'claudeAgent']
        self.meter('claude-anne', 99)
        self.meter('claudeAgent', 96)
        self.runs(6)
        self.assertEqual(self.w.api.notified, [])
        self.meter('claudeAgent', 10, age_min=200)          # an old reading refuses too
        self.runs(4, start=6)
        self.assertEqual(self.w.api.notified, [])
        self.meter('claude-anne', 10)                       # one account has usage: idle slots are a bug again
        self.runs(3, start=10)
        self.assertEqual(len(self.w.api.notified), 1)

    def test_never_for_a_pc_in_use(self):
        path = self.pc_says('in use')
        self.cfg['hosts'] = {'desk': {'inUse': {'file': path}}}
        self.runs(6)
        self.assertEqual(self.w.api.notified, [])
        self.pc_says('free')
        self.runs(3, start=6)
        self.assertEqual(len(self.w.api.notified), 1)

    def test_a_ready_item_that_fits_is_waiting_not_idle_nor_writers_that_wait_for_a_writer_slot(self):
        self.cfg['machines']['local']['capacity'] = {}
        self.meter('claudeAgent', 99)                       # the item is ready and fits, its account is full
        self.cfg['defaults']['account'] = ['claudeAgent', 'claude-anne']
        self.meter('claude-anne', 99)
        self.item('w1', account='claudeAgent')
        self.runs(5)
        self.assertEqual(self.w.api.notified, [])
        os.remove(os.path.join(self.q, 'w1.json'))
        self.meter('claudeAgent', 10)
        self.w.api.live = [{'taskId': f't{i}', 'status': 'running', 'live': True, 'environmentId': None}
                           for i in range(2)]           # 2 writers: the last slot takes only a lens or other
        self.item('w2')
        self.runs(3, start=5)                               # writers wait for those slots: the last one is no idle
        self.assertEqual(self.w.api.notified, [])
        os.remove(os.path.join(self.q, 'w2.json'))          # nothing waits: the free slot is idle
        self.runs(3, start=8)
        self.assertEqual(len(self.w.api.notified), 1)
        self.assertIn('local 1/3 agents (0/2 writers) free', self.w.api.notified[0][2])

    def test_a_t3_without_the_route_is_logged_and_the_run_goes_on(self):
        self.w.api.notify_refuse = 'gone'
        self.runs(3)
        self.assertEqual(len(self.alarm_lines()), 1)
        self.assertIn('idle alarm NOT delivered (POST /api/fork/delegate/notify: HTTP 404', self.alarm_lines()[0])
        self.runs(5, start=3)                               # the 15 minutes hold for an undelivered alarm too
        self.assertEqual(len(self.alarm_lines()), 1)
        self.w.api.notify_refuse = 'slots_full'
        self.runs(1, start=17)
        self.assertEqual(len(self.alarm_lines()), 2)
        self.assertIn('idle alarm NOT delivered (slots_full', self.alarm_lines()[-1])
        self.item('w1')
        self.runs(1, start=18)
        self.assertEqual(self.started_ids(), ['w1'])

    def test_a_stop_during_the_alarm_never_sends_a_second_one_within_15_minutes(self):
        self.runs(2)
        sent = self.w.api.notify
        def crash(*a):
            sent(*a)
            raise Crash()
        self.w.api.notify = crash
        self.at(2)
        with self.assertRaises(Crash):
            self.run_filler()
        self.w.api.notify = sent
        self.runs(10, start=3)
        self.assertEqual(len(self.w.api.notified), 1)

    def test_idle_runs_go_quiet_and_status_shows_the_idle_line(self):
        self.runs(3)
        before, lines = self.snapshot(), self.log_lines()
        self.runs(3, start=3)                               # the count stops at 3: nothing written
        self.assertEqual((self.snapshot(), self.log_lines()), (before, lines))
        import io
        out = io.StringIO()
        self.assertEqual(sf.status(self.cfg, self.w, out), 0)
        text = out.getvalue()
        self.assertIn('local: 0/3 agents, 0/2 writers live (T3); 3 agent / 2 writer slots free', text)
        self.assertIn('queue: 0 item(s); backlog: 0 item(s)', text)
        self.assertIn('run cap: example/app started 0 hosted jobs in the last 10 minutes (at most 80) and 0 in the last '
                      'hour (at most 320), 0 writers started in the last 10 minutes (10 jobs each): writers start', text)
        self.assertIn('idle: local 3/3 agents (2/2 writers) free since 2026-11-21T12:00:00Z, 3/3 runs with nothing '
                      'ready for it; last alarm 2026-11-21T12:02:00Z', text)
        self.assertEqual(self.snapshot(), before)           # status writes nothing
        self.w.api.down = True
        out = io.StringIO()
        self.assertEqual(sf.status(self.cfg, self.w, out), 1)
        self.assertIn('T3: no answer', out.getvalue())
        self.assertIn('idle: local', out.getvalue())

    def test_the_alarm_says_that_a_failed_run_count_holds_the_ready_writers(self):
        self.runs(3)                                        # an empty queue was told before the writer came
        self.assertEqual(len(self.w.api.notified), 1)
        path = self.item('w1')
        self.w.runs_down = True
        self.runs(16, start=3)                              # a new streak: told once, 15 minutes after the last alarm
        self.assertEqual((len(self.w.api.notified), self.started_ids()), (2, []))
        self.assertNotEqual(self.w.api.notified[1][1], self.w.api.notified[0][1])
        text = self.w.api.notified[1][2]
        self.assertIn('free since 2026-11-21T12:03:00Z; the run cap holds writer starts: example/app: could not count '
                      'its hosted jobs (runs of example/app: gh: HTTP 502): check that gh can read its Actions; '
                      'nothing else ready', text)
        self.assertNotIn('queue+backlog empty', text)
        before = self.snapshot()
        self.runs(2, start=19)                              # the same streak: nothing sent, nothing written
        self.assertEqual((len(self.w.api.notified), self.snapshot()), (2, before))
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('3/3 runs with only writers whose runs could not be counted ready for it', out.getvalue())
        self.w.runs_down = False                            # a count that works, but holds: work, so no alarm
        self.cfg['runCap'] = {'maxHoldMinutes': 1440}
        self.w.runs = [sf.iso(NOW + datetime.timedelta(minutes=m)) for m in range(21, 61) for _ in range(9)]
        self.w.now = lambda: NOW + datetime.timedelta(minutes=60)
        for _ in range(4):
            self.run_filler()
        self.assertTrue(os.path.exists(path))
        self.assertEqual(len(self.w.api.notified), 2)

    def test_the_alarm_names_a_repeating_item_that_only_waits_for_its_gap(self):
        self.item('r', folder=os.path.join(self.tmp, 'backlog'), repeat=60)
        self.runs(1)                                        # r.r1 starts at 12:00
        for c in self.w.api.live:
            c['status'], c['live'] = 'completed', False
        self.runs(3, start=1)
        self.assertEqual(len(self.w.api.notified), 1)
        text = self.w.api.notified[0][2]
        self.assertNotIn('queue+backlog empty', text)
        self.assertIn('backlog/r.json repeats every 60 min, next after 2026-11-21T13:00:00Z', text)

    def test_a_blocked_queue_item_never_counts_as_queue_empty_in_the_idle_alarm(self):
        self.item('w1')
        self.runs(1)                                        # w1 starts at 12:00
        self.w.api.live[0]['status'], self.w.api.live[0]['live'] = 'completed', False
        self.item('w1', mtime=NOW.timestamp())              # refused: started/w1.json exists (completed)
        self.item('bad', kind='writr', mtime=NOW.timestamp())
        self.runs(3, start=1)
        alarms = [t for _, rid, t in self.w.api.notified if rid.startswith('idle-alarm:')]
        self.assertEqual(len(alarms), 1)
        self.assertNotIn('queue+backlog empty', alarms[0])
        self.assertIn('blocked', alarms[0])
        self.assertIn('w1', alarms[0])
        self.assertIn('bad', alarms[0])
        # Each blocked item is logged once with why it is blocked, and stays quiet on another run.
        before_snap, before_log = self.snapshot(), self.log_lines()
        self.assertEqual(len([l for l in before_log if 'refused w1.json:' in l]), 1)
        self.assertEqual(len([l for l in before_log if 'refused bad.json:' in l]), 1)
        self.runs(1, start=4)
        self.assertEqual((self.snapshot(), self.log_lines()), (before_snap, before_log))
        # Clearing the blocked queue files clears blocked.json too.
        os.remove(os.path.join(self.q, 'w1.json'))
        os.remove(os.path.join(self.q, 'bad.json'))
        self.runs(1, start=5)
        self.assertFalse(os.path.exists(os.path.join(self.state, 'blocked.json')))

    def test_blocked_text_when_no_item_fits_and_blocked_preserved_when_machines_full(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['idleAlarm'] = {'enabled': False}
        f = sf.Filler(self.cfg, self.w)
        f.blocked_queue = {'very-long-item-name.json': {'mtimeNs': 1, 'why': 'a very long blocking reason'}}
        tiny = f.blocked_text(room=40)
        self.assertNotIn(':  and', tiny)
        self.assertNotIn(': and', tiny)
        self.assertIn('blocked', tiny)
        # A dead queue item (pinned head moved) recorded in blocked.json stays there when all machines are full.
        self.w.prs[9] = green('2' * 40)
        self.item('dead9', readyWhen={'type': 'pr-green', 'pr': 9, 'head': '1' * 40})
        self.run_filler()
        blocked_path = os.path.join(self.state, 'blocked.json')
        self.assertIn('dead9.json', sf.read_json(blocked_path))
        # Fill all slots on local and add a higher-priority ready item so fill() hits full and breaks before dead9.
        self.cfg['machines']['local']['maxAgents'] = 1
        self.item('live1', priority=9)
        self.run_filler()
        self.assertIn('live1', self.started_ids())
        self.item('waiter2', priority=9)
        self.run_filler()
        self.assertTrue(os.path.exists(blocked_path))
        self.assertIn('dead9.json', sf.read_json(blocked_path))

        # A collect_queue() refusal (missing brief) clears from blocked.json once the brief is created without touching
        # the queue file's mtime, even while all machines remain full (whereas fill()-stage dead9.json stays preserved).
        missing_brief = os.path.join(self.tmp, 'briefs', 'appears-later.md')
        self.item('miss', brief=missing_brief, priority=1)
        self.run_filler()
        self.assertIn('miss.json', sf.read_json(blocked_path))
        self.write('briefs/appears-later.md', 'Now it exists.\n')
        self.run_filler()
        blocked_after = sf.read_json(blocked_path)
        self.assertNotIn('miss.json', blocked_after)
        self.assertIn('dead9.json', blocked_after)

    def test_status_from_the_command_line(self):
        self.cfg['server'] = {'url': 'http://127.0.0.1:9', 'tokenFile': self.write('tok', 'x'), 'timeoutSeconds': 2}
        os.chmod(self.cfg['server']['tokenFile'], 0o600)
        path = self.write('cfg.json', json.dumps(self.cfg))
        r = subprocess.run([sys.executable, '-I', '-B', BIN, 'status', '--config', path], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn('T3: no answer', r.stdout)
        self.assertIn('idle: none (last run); no alarm sent yet', r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.state, 'idle.json')))


H7 = HEAD[:7]
LENS1 = {'type': 'lens', 'round': 1, 'last': False, 'weight': 'normal', 'lenses': ['code'],
         'pairs': [{'lens': 'code', 'reviewer': None}]}


def critical(lenses, tags=('opus', 'neon'), round_=1):
    return {'type': 'lens', 'round': round_, 'last': False, 'weight': 'critical', 'lenses': list(lenses),
            'pairs': [{'lens': lens, 'reviewer': tag} for lens in lenses for tag in tags]}


def row(n, step, head=HEAD):
    return {'number': n, 'url': f'https://github.com/example/app/pull/{n}', 'title': f'Pull {n}', 'head': head,
            'step': step}


class Autostep(Base):
    """fork issue #862: the filler queues each open pull request's next step itself, from the steps route, once per
    pull request and head."""

    def setUp(self):
        super().setUp()
        self.wrules = self.write('rules/writer-rules.md', 'Writer rules.\n')
        self.cfg['autostep'] = {'enabled': True, 'writerRules': self.wrules}
        self.cancelled = os.path.join(self.tmp, 'cancelled')
        # GitHub as the rows say: an item checks its pull request again when it starts, a label right before it
        self.w.prs = {n: green() for n in range(7, 11)}

    def at(self, minutes):
        self.w.now = lambda: NOW + datetime.timedelta(minutes=minutes)

    def ids(self):
        """Item ids queued or started."""
        return sorted(set(self.started_ids()) | {n[:-5] for n in os.listdir(self.q) if n.endswith('.json')})

    def record(self, iid):
        for d in (self.q, os.path.join(self.q, 'started')):
            p = os.path.join(d, iid + '.json')
            if os.path.exists(p):
                return read(p)
        raise AssertionError(f'{iid} was not queued')

    def brief(self, iid):
        with open(self.record(iid)['brief']) as f:
            return f.read()

    def autostate(self):
        return read(os.path.join(self.state, 'autostep.json'))

    def label_calls(self):
        return [c for c in self.w.gh_calls if c[:3] == ['api', '-X', 'POST']]

    def test_a_fix_step_waits_while_another_pr_fixes_the_same_failure(self):
        self.cfg['repairs'] = {'project': 'app'}
        ask = ('gardener', 'repair', 'ask', '--project', 'app', '--pr', '7', '--head', HEAD, '--follower',
               'fork-ci-result')
        self.w.capacity[ask] = (3, '{"verdict": "held", "why": "#5 fixes it", "advice": []}')
        self.w.api.steps = [row(7, {'type': 'fix', 'failing': []})]
        self.run_filler()
        self.assertEqual(self.ids(), [])
        self.w.capacity[ask] = (0, '{"verdict": "go", "why": "", "advice": ["fix the cause"]}')
        self.at(10)
        self.run_filler()
        self.assertEqual(self.ids(), [f'auto-7-{H7}-fix'])
        self.assertIn('- fix the cause', self.brief(f'auto-7-{H7}-fix'))

    # --- the rules ---
    def test_off_unless_enabled(self):
        del self.cfg['autostep']
        self.w.api.steps = [row(7, LENS1)]
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.w.api.steps_calls, [])
        self.assertEqual(self.ids(), [])

    def test_an_automatically_queued_lens_waits_for_an_agent_outside_the_known_parents(self):
        self.cfg['maxAgentsPerAccount'] = {'claudeAgent': 1}
        self.w.api.steps = [row(7, LENS1)]
        children = self.w.api.children
        self.w.api.children = lambda parent: dict(children(parent), accountAgents=[
            {'providerInstanceId': 'claudeAgent', 'environmentId': 'env-north'}])
        self.run_filler()
        self.assertEqual(self.ids(), [f'auto-7-{H7}-lens-r1-code-opus'])
        self.assertFalse(self.w.api.starts)

    def test_a_green_head_without_a_lens_queues_one_opus_high_lens(self):
        self.w.api.steps = [row(7, LENS1)]
        self.cfg['autostep']['parentThreadId'] = 'thread-reviews'     # its items report to that thread
        self.w.api.own = {'thread-reviews': []}
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.w.api.steps_calls, [{
            'repository': 'example/app', 'configPath': '.github/fork-pr-queue.json',
            'labels': {'ready': 'fork:merge-ready', 'blocked': 'fork:merge-blocked', 'skip': ['do-not-touch']},
            'reviewers': {'critical': ['opus', 'neon'], 'normal': ['opus'], 'light': ['opus']}}])
        iid = f'auto-7-{H7}-lens-r1-code-opus'
        self.assertEqual(self.ids(), [iid])
        it = self.record(iid)
        self.assertEqual((it['kind'], it['role'], it['model'], it['effort']), ('lens', 'review', 'claude-opus-5-5',
                                                                               'high'))
        self.assertEqual((it['parentThreadId'], len(self.w.api.own['thread-reviews'])), ('thread-reviews', 1))
        self.assertIn(iid, self.started_ids())   # started in the same run
        b = self.brief(iid)
        self.assertIn(HEAD, b)
        self.assertIn('lens code, round 1', b)
        self.assertIn('Lens rules.', b)   # inlined: a child on another machine cannot read this file

    def test_a_critical_change_gets_opus_high_and_neon_high_on_every_lens(self):
        # normal's opus differs, so a critical lens that took normal's entry by its tag shows
        self.cfg['autostep']['reviewers'] = {'normal': [{'tag': 'opus', 'model': 'claude-opus-5-6', 'effort': 'high'}]}
        self.w.api.steps = [row(7, critical(['state', 'code']))]
        self.run_filler()
        self.assertEqual(self.ids(), sorted(f'auto-7-{H7}-lens-r1-{lens}-{tag}' for lens in ('state', 'code')
                                            for tag in ('opus', 'neon')))
        neon = self.record(f'auto-7-{H7}-lens-r1-state-neon')
        self.assertEqual((neon['account'], neon['model'], neon['effort']), ('antigravity', 'gemini-4-neon', 'high'))
        opus = self.record(f'auto-7-{H7}-lens-r1-state-opus')
        self.assertEqual((opus['model'], opus['effort']), ('claude-opus-5-5', 'high'))

    def test_a_red_head_queues_a_fix_writer_with_the_failed_log(self):
        self.w.logs['99'] = '\x1b[31mError: boom in thing.test.ts\x1b[0m\nall fine here\n'
        failing = [{'name': 'test (2)', 'url': 'https://github.com/example/app/actions/runs/1/job/99'},
                   {'name': 'outside', 'url': 'https://ci.example/x'}]
        self.w.api.steps = [row(7, {'type': 'fix', 'failing': failing})]
        self.cfg['autostep']['parentThreadId'] = 'thread-reviews'
        self.run_filler()
        iid = f'auto-7-{H7}-fix'
        self.assertEqual(self.ids(), [iid])
        self.assertEqual((self.record(iid)['kind'], self.record(iid)['parentThreadId']), ('writer', 'thread-reviews'))
        b = self.brief(iid)
        self.assertTrue(b.startswith('Writer rules.'))
        self.assertIn('Error: boom in thing.test.ts', b)
        self.assertNotIn('all fine here', b)
        self.assertNotIn('\x1b', b)
        self.assertIn('outside: no job log', b)
        self.assertEqual([c for c in self.w.gh_calls if c[1].endswith('/logs')],
                         [['api', 'repos/example/app/actions/jobs/99/logs']])

    def test_lens_findings_queue_a_fix_round_that_promises_no_label(self):
        findings = [{'lens': 'code', 'kind': 'major', 'line': 'the state file is read half-written',
                     'url': 'https://github.com/example/app/pull/7#c1', 'reviewer': 'neon'}]
        self.w.api.steps = [row(7, {'type': 'fixRound', 'round': 1, 'last': False, 'findings': findings})]
        self.run_filler()
        iid = f'auto-7-{H7}-fixround-r1'
        self.assertEqual(self.ids(), [iid])
        b = self.brief(iid)
        self.assertIn('code (neon) major: the state file is read half-written', b)
        self.assertNotIn('is labelled ready, with no further lens round', b)

    def test_a_conflicting_or_blocked_pull_request_queues_a_rebase_writer(self):
        self.w.api.steps = [row(7, {'type': 'rebase', 'why': 'conflicts with its base', 'conflicting': True}),
                            row(8, {'type': 'rebase', 'why': 'labelled fork:merge-blocked'}, head=HEAD2)]
        self.run_filler()
        # catch-up-rebase's id (#1268): one rebase writer per pull request and head, whoever queues it
        self.assertEqual(self.ids(), [f'rebase-7-{H7}', f'rebase-8-{HEAD2[:7]}'])
        b = self.brief(f'rebase-7-{H7}')
        self.assertIn('conflicts with its base', b)
        self.assertIn('merge-tree --write-tree --merge-base=', b)   # the replay, never a plain merge
        self.assertIn('fork-follow/pre-', b)
        self.assertIn('backup/main-pre-', b)   # a landing's backup tag is a fork point candidate too
        self.assertIn('--force-with-lease=refs/heads/<branch>:', b)
        self.assertIn('Do NOT merge', b)

    def test_a_clean_lens_on_a_green_mergeable_head_adds_the_ready_label_once(self):
        self.w.prs[7] = green()
        self.w.api.steps = [row(7, {'type': 'label', 'why': 'lens round 1 clean on this head'})]
        self.run_filler()
        self.assertEqual(self.label_calls(), [['api', '-X', 'POST', 'repos/example/app/issues/7/labels', '-f',
                                               'labels[]=fork:merge-ready']])
        self.assertEqual(self.ids(), [])
        self.at(10)
        self.run_filler()
        self.assertEqual(len(self.w.api.steps_calls), 2)
        self.assertEqual(len(self.label_calls()), 1)

    def test_no_label_until_the_gate_head_check_passed_on_the_head(self):   # #888: lens reads at the current head
        self.cfg['dispatchCheck'] = {'headCheck': 'head_check'}
        self.w.prs[7] = green()
        self.w.prs[7]['checks'].append({'id': 4, 'name': 'head_check', 'status': 'completed', 'conclusion': 'failure'})
        self.w.api.steps = [row(7, {'type': 'label', 'why': 'lens round 1 clean on this head'})]
        self.run_filler()
        self.at(10)
        self.run_filler()
        self.assertEqual(self.label_calls(), [])
        told = lambda: [text for _, rid, text in self.w.api.notified if rid.startswith('label:')]   # noqa: E731
        self.assertEqual(len(told()), 1, told())   # once per head, not every sweep
        self.assertIn('PR #7 not labelled fork:merge-ready on a1b2c3d: head_check is failure', told()[0])
        self.w.prs[7]['checks'][2]['status'] = 'in_progress'   # a run still going only waits, untold
        self.at(20)
        self.run_filler()
        self.assertEqual((self.label_calls(), len(told())), ([], 1))
        self.w.prs[7]['checks'][2].update(status='completed', conclusion='success')
        self.at(30)
        self.run_filler()
        self.assertEqual(len(self.label_calls()), 1)

    def test_a_check_that_passed_as_github_counts_it_lets_the_label_on(self):   # one rule with the lens start
        self.cfg['dispatchCheck'] = {'issueCheck': 'Issues named'}
        self.w.prs[7] = green()
        self.w.prs[7]['checks'][1]['conclusion'] = 'skipped'
        self.w.api.steps = [row(7, {'type': 'label', 'why': 'clean'})]
        self.run_filler()
        self.at(10)
        self.run_filler()
        self.assertEqual(len(self.label_calls()), 1)

    def test_a_label_waiting_for_a_check_nobody_posts_is_told_once_then_goes_on(self):   # never blocked silently
        self.w.prs[7] = green()
        self.w.api.steps = [row(7, {'type': 'label', 'why': 'clean'})]
        self.cfg['dispatchCheck'] = {'headCheck': 'head_check'}   # named, but this repository posts no such run
        self.run_filler()
        self.at(10)
        self.run_filler()
        told = [text for _, rid, text in self.w.api.notified if rid.startswith('label:')]
        self.assertEqual((self.label_calls(), len(told)), ([], 1), told)
        self.assertIn('head_check has no run on a1b2c3d', told[0])
        self.assertIn('"dispatchCheck": {"repos": {"example/app": {"headCheck": null}}}', told[0])
        del self.cfg['dispatchCheck']   # the default does not wait for one
        self.at(20)
        self.run_filler()
        self.assertEqual(len(self.label_calls()), 1)

    def test_a_label_that_fails_is_tried_again_next_sweep(self):
        self.w.prs[7] = green()
        self.w.api.steps = [row(7, {'type': 'label', 'why': 'clean'})]
        self.w.gh_down = True
        self.run_filler()
        self.assertTrue(any('GitHub could not be read' in x for x in self.log_lines()))
        self.assertEqual(self.label_calls(), [])   # GitHub not read again: no label on an unknown state
        self.w.gh_down = False
        self.at(10)
        self.run_filler()
        self.assertEqual(len(self.label_calls()), 1)

    def test_skips_and_waits_queue_nothing_and_are_logged_once(self):
        self.w.api.steps = [row(7, {'type': 'skip', 'why': 'draft'}),
                            row(8, {'type': 'wait', 'why': 'ci-result is pending'})]
        self.run_filler()
        self.at(10)
        self.run_filler()
        self.assertEqual(self.ids(), [])
        self.assertEqual(len([x for x in self.log_lines() if 'autostep #8: wait' in x]), 1)

    def test_the_request_names_the_repository_labels_and_config(self):
        self.cfg['autostep'].update(repository='acme/other', configPath='.github/q.json',
                                    labels={'ready': 'r', 'blocked': 'b', 'skip': ['hands-off']})
        self.run_filler()
        self.assertEqual(self.w.api.steps_calls[0]['repository'], 'acme/other')
        self.assertEqual(self.w.api.steps_calls[0]['configPath'], '.github/q.json')
        # do-not-touch always stays: a config adds hands-off labels, never drops it
        self.assertEqual(self.w.api.steps_calls[0]['labels'],
                         {'ready': 'r', 'blocked': 'b', 'skip': ['do-not-touch', 'hands-off']})

    # --- once per pull request and head ---
    def test_never_twice_for_the_same_pull_request_and_head(self):
        self.w.api.steps = [row(7, LENS1)]
        self.run_filler()
        self.w.api.live = []   # the lens finished; GitHub has not shown its report yet
        self.at(10)
        self.run_filler()
        self.assertEqual(self.ids(), [f'auto-7-{H7}-lens-r1-code-opus'])
        self.assertEqual(len(self.w.api.starts), 1)
        self.w.api.steps = [row(7, LENS1, head=HEAD2)]   # a new head is a new step
        self.at(20)
        self.run_filler()
        self.assertIn(f'auto-7-{HEAD2[:7]}-lens-r1-code-opus', self.ids())

    def test_sweeps_only_when_due(self):
        self.w.api.steps = [row(7, {'type': 'wait', 'why': 'x'})]
        for m in (0, 1, 4):
            self.at(m)
            self.run_filler()
        self.assertEqual(len(self.w.api.steps_calls), 1)
        self.at(5)
        self.run_filler()
        self.assertEqual(len(self.w.api.steps_calls), 2)

    def test_a_failed_sweep_is_logged_once_and_the_filling_goes_on(self):
        self.w.api.steps_down = True
        self.item('hand-1')
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['hand-1'])
        self.at(5)
        self.run_filler()
        self.assertEqual(len([x for x in self.log_lines() if 'no sweep this time' in x]), 1)
        self.w.api.steps_down = False
        self.w.api.steps_answer = {'state': 'refused', 'code': 'bad_request', 'message': 'repository must be owner/name'}
        self.at(10)
        self.run_filler()
        self.assertTrue(any('refused: bad_request' in x for x in self.log_lines()))

    # --- the state question ---
    def test_runs_again_after_a_lost_state_file_without_queueing_twice(self):
        self.w.api.steps = [row(7, LENS1)]
        self.run_filler()
        os.remove(os.path.join(self.state, 'autostep.json'))
        self.at(10)
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 1)
        self.assertIn(f'7@{HEAD}:lens:r1', self.autostate()['done'])   # written down again

    def test_a_run_stopped_half_way_queues_only_what_is_missing(self):
        self.w.api.steps = [row(7, critical(['code']))]
        first = f'auto-7-{H7}-lens-r1-code-opus'
        self.item(first, kind='lens', autostep={'pr': 7, 'head': HEAD, 'key': f'7@{HEAD}:lens:r1'})
        self.run_filler()
        self.assertEqual(self.ids(), [f'auto-7-{H7}-lens-r1-code-neon', first])
        self.assertEqual(self.record(first)['brief'], os.path.join(self.tmp, 'briefs', first + '.md'))   # kept

    def test_an_empty_or_broken_state_file_starts_again_empty(self):
        for text in ('', '{"done": ', '[]'):
            with self.subTest(text=text):
                self.write('state/autostep.json', text)
                self.w.api.steps = [row(7, LENS1)]
                self.assertEqual(self.run_filler(), 0)
                self.assertIn(f'7@{HEAD}:lens:r1', self.autostate()['done'])

    def test_a_newer_state_file_is_neither_swept_nor_written(self):
        path = self.write('state/autostep.json', '{"version": 2, "done": {}}')
        self.w.api.steps = [row(7, LENS1)]
        self.run_filler()
        self.assertEqual(self.w.api.steps_calls, [])
        with open(path) as f:
            self.assertEqual(f.read(), '{"version": 2, "done": {}}')

    def test_old_done_steps_are_dropped(self):
        old = {'version': 1, 'lastSweepAt': '2026-10-01T00:00:00Z',
               'done': {'5@x:fix': '2026-10-01T00:00:00Z', '6@x:fix': '2026-11-20T00:00:00Z', '7@x:fix': 'junk'}}
        self.write('state/autostep.json', json.dumps(old))
        self.run_filler()
        self.assertEqual(self.autostate()['done'], {'6@x:fix': '2026-11-20T00:00:00Z'})

    # --- hand work and stale items ---
    def test_work_queued_or_running_for_the_pull_request_holds_its_step(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 0
        self.item('lens-7-code-r1', kind='lens', title='#7 lens code r1')     # queued by hand
        self.w.api.live = [{'taskId': 'task-h', 'status': 'running', 'live': True, 'title': '#9 fix by hand'}]
        self.w.api.steps = [row(7, LENS1), row(8, LENS1), row(9, {'type': 'rebase', 'why': 'x', 'conflicting': True})]
        self.run_filler()
        self.assertEqual(self.ids(), [f'auto-8-{H7}-lens-r1-code-opus', 'lens-7-code-r1'])
        self.assertTrue(any('autostep #7: lens' in x and 'lens-7-code-r1' in x for x in self.log_lines()))
        self.assertNotIn(f'7@{HEAD}:lens:r1', self.autostate()['done'])

    def test_a_moved_head_or_a_hands_off_label_cancels_queued_items_but_not_same_head_work(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 0
        mark = lambda n, k: {'pr': n, 'head': HEAD, 'key': f'{n}@{HEAD}:{k}'}
        self.item(f'auto-7-{H7}-fix', autostep=mark(7, 'fix'), title='#7 auto fix')
        self.item(f'auto-8-{H7}-rebase', autostep=mark(8, 'rebase'), title='#8 auto rebase')
        self.item(f'auto-9-{H7}-lens-r1-code-neon', kind='lens', autostep=mark(9, 'lens:r1'), title='#9 auto lens')
        self.item(f'auto-10-{H7}-fix', autostep=mark(10, 'fix'), title='#10 auto fix')
        self.write('state/autostep.json', json.dumps({'version': 1, 'done': {
            f'7@{HEAD}:fix': '2026-11-21T11:00:00Z', f'8@{HEAD}:rebase': '2026-11-21T11:00:00Z'}}))
        self.w.api.steps = [row(7, {'type': 'wait', 'why': 'ci pending'}, head=HEAD2),
                            row(8, {'type': 'skip', 'why': 'labelled do-not-touch'}),
                            row(9, {'type': 'label', 'why': 'clean'})]
        self.run_filler()
        self.assertEqual(sorted(os.listdir(self.cancelled)),
                         [f'auto-10-{H7}-fix.json', f'auto-7-{H7}-fix.json', f'auto-8-{H7}-rebase.json'])
        self.assertEqual(self.ids(), [f'auto-9-{H7}-lens-r1-code-neon'])   # the second reviewer of this head stays
        self.assertEqual(self.label_calls(), [])                           # and the label waits for it
        self.assertEqual(self.autostate()['done'], {})   # cancelled steps are wanted again later

    def test_malformed_pr_metadata_does_not_stop_the_sweep(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 0
        self.w.api.steps = [row(7, LENS1), row(8, {'type': 'wait', 'why': 'ci pending'}, head=HEAD2)]
        queued = [self.item('bad-ready', readyWhen={'type': 'pr-merged', 'pr': []})]
        mark = {'pr': 8, 'head': HEAD, 'key': f'8@{HEAD}:fix'}
        for field, value in (('pr', {}), ('head', False), ('key', [])):
            queued.append(self.item(f'bad-{field}', autostep=dict(mark, **{field: value})))
        self.item('stale-review', autostep=mark)
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(os.listdir(self.cancelled), ['stale-review.json'])
        self.assertTrue(all(os.path.isfile(path) for path in queued))
        self.assertIn(f'auto-7-{H7}-lens-r1-code-opus', self.ids())

    def test_a_cut_sweep_cancels_nothing_for_pull_requests_it_did_not_reach(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 0
        self.item(f'auto-10-{H7}-fix', autostep={'pr': 10, 'head': HEAD, 'key': f'10@{HEAD}:fix'})
        self.w.api.steps_cut = True
        self.run_filler()
        self.assertEqual(self.ids(), [f'auto-10-{H7}-fix'])

    def test_a_missing_rules_file_queues_nothing_and_says_so(self):
        os.remove(self.wrules)
        self.w.api.steps = [row(7, {'type': 'rebase', 'why': 'x', 'conflicting': True})]
        self.run_filler()
        self.assertEqual(self.ids(), [])
        self.assertTrue(any('writer rules file' in x for x in self.log_lines()))
        self.assertEqual(self.autostate()['done'], {})

    # --- fix round 1 (security and merge-path lenses): each of these labelled, queued or started what it must not
    def label_row(self, n=7, head=HEAD):
        return row(n, {'type': 'label', 'why': 'lens round 1 clean on this head'}, head=head)

    def test_the_label_reads_the_pull_request_again_and_stops_on_any_change(self):
        cases = {
            'a moved head': dict(green(HEAD2)),
            'a draft': dict(green(), draft=True),
            'do-not-touch': dict(green(), labels=['do-not-touch']),
            'blocked': dict(green(), labels=['fork:merge-blocked']),
            'a red check': dict(green(), checks=[{'id': 3, 'status': 'completed', 'conclusion': 'failure'}]),
            'another repository': dict(green(), headRepo='someone/fork'),
            'closed': dict(green(), state='CLOSED'),
        }
        for name, now in cases.items():
            with self.subTest(case=name):
                self.setUp()
                self.w.prs[7] = now
                self.w.api.steps = [self.label_row()]
                self.run_filler()
                self.assertEqual(self.label_calls(), [], name)
                self.assertTrue(any('not labelled fork:merge-ready' in x for x in self.log_lines()), name)

    def test_a_lens_round_that_is_not_a_small_number_never_reaches_a_path(self):
        for bad in ('../../../escape', '1/../../x', 0, 100, True, None, 1.5):
            with self.subTest(round=bad):
                self.setUp()
                self.w.api.steps = [row(7, dict(LENS1, round=bad)), row(8, {'type': 'fixRound', 'round': bad,
                                                                            'findings': []}),
                                    row(9, LENS1)]   # a bad row never stops the others
                self.run_filler()
                self.assertEqual(self.ids(), [f'auto-9-{H7}-lens-r1-code-opus'])
                self.assertFalse(os.path.exists(os.path.join(self.tmp, 'escape')))
                self.assertTrue(any('cannot read' in x and 'round' in x for x in self.log_lines()))

    def test_a_lens_row_without_a_round_does_not_stop_the_sweep(self):
        self.w.api.steps = [row(7, {k: v for k, v in LENS1.items() if k != 'round'}), row(8, LENS1)]
        self.run_filler()
        self.assertEqual(self.ids(), [f'auto-8-{H7}-lens-r1-code-opus'])

    def test_an_unknown_weight_is_refused_never_read_as_normal(self):
        self.w.api.steps = [row(7, dict(LENS1, weight='heavy'))]
        self.run_filler()
        self.assertEqual(self.ids(), [])

    def test_a_config_cannot_give_critical_code_one_reviewer(self):
        self.cfg['autostep']['reviewers'] = {'critical': [{'tag': 'opus', 'model': 'claude-opus-5-5'}]}
        self.w.api.steps = [row(7, LENS1)]
        self.run_filler()
        self.assertEqual(self.w.api.steps_calls, [])
        self.assertTrue(any('critical' in x and 'two reviewers' in x for x in self.log_lines()))

    def test_hand_work_holds_by_every_pull_request_number_it_names(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 0
        self.item('w-fix-7-ci', title='Fix the CI')                           # by its id
        self.item('hand-8', title='#862 follow-up for PR 8')                  # not the first number
        self.item('hand-9', title='lenses #900/#9 batch', kind='lens')        # a later #n
        self.write('queue/lens-watch/10.json', json.dumps({'pr': 10, 'lenses': [{'lens': 'code'}]}))
        fail = {'type': 'fix', 'failing': []}
        self.w.api.steps = [row(7, fail), row(8, fail), row(9, LENS1), row(10, LENS1)]
        self.run_filler()
        self.assertEqual([i for i in self.ids() if i.startswith('auto-')], [])

    def test_hand_work_of_another_repository_holds_no_step(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 0
        self.item('w-fix-7-ci', title='Fix the CI of #7', pr=7, repo='example/lib')   # example/lib#7, not ours
        self.item('w-fix-8-ci', title='Fix the CI of #8', pr=8, repo='Example/App')   # ours, in other case
        self.w.api.live = [{'taskId': 'task-h', 'status': 'running', 'live': True,
                            'title': 'Fix the red CI of example/lib#9 (abc1234)'}]   # example/lib#9, not ours
        fail = {'type': 'fix', 'failing': []}
        self.w.api.steps = [row(7, fail), row(8, fail), row(9, fail)]
        self.run_filler()
        self.assertEqual([i for i in self.ids() if i.startswith('auto-')], [f'auto-7-{H7}-fix', f'auto-9-{H7}-fix'])

    def lib_autostep(self):
        """autostep sweeps example/lib, and its children report to a parent thread of example/lib's project."""
        self.cfg['autostep'].update(repository='example/lib', parentThreadId='thread-lib')
        self.cfg['parents'] = [{'id': 'thread-lib', 'name': 'lib', 'repo': 'example/lib'}]
        self.w.api.own = {'thread-lib': []}

    def test_an_item_reads_its_pull_request_again_in_autosteps_repository(self):
        self.lib_autostep()
        self.w.repos['example/lib'] = {7: green()}
        del self.w.prs[7]                                        # example/app has no #7
        self.w.api.steps = [row(7, LENS1)]
        self.run_filler()
        self.assertEqual(self.started_ids(), [f'auto-7-{H7}-lens-r1-code-opus'])

    def test_items_of_another_repository_carry_it_as_their_repo(self):
        self.cfg['autostep']['repository'] = 'example/lib'
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 0
        self.w.repos['example/lib'] = {7: green(), 8: green()}
        self.w.api.steps = [row(7, LENS1), row(8, {'type': 'fix', 'failing': []})]
        self.run_filler()
        self.assertEqual(self.record(f'auto-7-{H7}-lens-r1-code-opus').get('repo'), 'example/lib')
        self.assertEqual(self.record(f'auto-8-{H7}-fix').get('repo'), 'example/lib')

    def test_an_item_of_another_repository_an_in_thread_machine_refuses_by_its_parent_says_so_once(self):
        """autostep.parentThreadId is no parent of example/lib's project: local (in-thread) never starts its items."""
        self.cfg['autostep']['repository'] = 'example/lib'          # its items report to the config's parent (app)
        self.cfg['machines']['north']['maxAgents'] = 0
        self.w.repos['example/lib'] = {7: green()}
        self.w.api.steps = [row(7, LENS1)]
        said = lambda: [ln for ln in self.log_lines() if 'autostep: local starts none of the example/lib items' in ln]  # noqa: E731
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(len(said()), 1, self.log_lines())
        self.assertIn('parent thread thread-orch is in the example/app project', said()[0])
        self.assertIn('"parents" entry with "repo": "example/lib"', said()[0])
        self.at(1)
        self.run_filler()
        self.assertEqual(len(said()), 1, 'said again while nothing changed')

    def test_the_in_thread_line_lasts_through_a_sweep_the_machine_is_offline(self):
        """Read each sweep whatever else holds the machine: offline for one sweep is no change, so no new line. (A
        run between two due sweeps keeps the autostep notes as they are: these runs are each a due sweep.)"""
        self.cfg['autostep']['repository'] = 'example/lib'
        self.cfg['machines']['north']['maxAgents'] = 0
        self.w.repos['example/lib'] = {7: green()}
        self.w.api.steps = [row(7, LENS1)]
        said = lambda: [ln for ln in self.log_lines() if 'autostep: local starts none of the example/lib items' in ln]  # noqa: E731
        self.run_filler()
        self.cfg['machines']['local']['offline'] = True
        self.at(sf.AUTOSTEP_EVERY_MIN)
        self.run_filler()
        del self.cfg['machines']['local']['offline']
        self.at(2 * sf.AUTOSTEP_EVERY_MIN)
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(len(said()), 1, self.log_lines())

    def test_a_malformed_item_is_skipped_by_the_in_thread_check_with_a_line_and_the_rest_are_read(self):
        """The item check refuses `"machines": 5`; one that gets past it all the same (a field the check does not
        know yet) costs its own line, never the sweep: the next item is read as before."""
        self.cfg['autostep']['repository'] = 'example/lib'
        mark = {'pr': 7, 'head': HEAD, 'key': 'lens'}
        bad = {'id': 'auto-bad', 'autostep': mark, 'repo': 'example/lib', 'machines': 5}
        good = {'id': 'auto-good', 'autostep': mark, 'repo': 'example/lib'}
        f = sf.Filler(self.cfg, self.w)
        f.warn_in_thread([(bad, 0, 'item/auto-bad.json', None, False), (good, 0, 'item/auto-good.json', None, False)])
        lines = self.log_lines()
        self.assertEqual(len([ln for ln in lines if 'in-thread check skipped item/auto-bad.json' in ln]), 1, lines)
        self.assertTrue(any('TypeError' in ln for ln in lines), lines)
        self.assertEqual(len([ln for ln in lines if 'autostep: local starts none of the example/lib items' in ln]),
                         1, lines)

    def test_an_item_of_another_repository_a_linked_machine_takes_says_nothing_of_the_in_thread_one(self):
        """local refuses it by its parent, but north has a project for example/lib and takes it in the same pass."""
        self.cfg['autostep']['repository'] = 'example/lib'
        self.cfg['machines']['north']['projects'] = {'example/lib': 'project-lib'}
        self.w.repos['example/lib'] = {7: green()}
        self.w.api.steps = [row(7, LENS1)]
        self.run_filler()
        self.assertEqual(self.started_ids(), [f'auto-7-{H7}-lens-r1-code-opus'])
        self.assertEqual([ln for ln in self.log_lines() if 'starts none' in ln], [])

    def test_an_item_of_another_repository_reads_it_after_autostep_is_turned_off(self):
        self.lib_autostep()
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 0
        self.w.repos['example/lib'] = {7: green()}
        del self.w.prs[7]                                        # example/app has no #7
        self.w.api.steps = [row(7, LENS1)]
        self.run_filler()                                        # queued, no room yet
        self.cfg['autostep']['enabled'] = False
        self.cfg['machines']['local']['maxAgents'] = 3
        self.at(1)
        self.run_filler()
        self.assertEqual(self.started_ids(), [f'auto-7-{H7}-lens-r1-code-opus'])

    def test_a_catch_up_rebase_writer_holds_the_autostep_rebase_and_the_reverse(self):
        rebase = {'type': 'rebase', 'why': 'conflicts with its base', 'conflicting': True}
        # catch-up-rebase queued and ran its writer for this head already (#1268): no second writer
        self.item(f'rebase-7-{H7}', title='Rebase #7 onto main', pr=7, folder=os.path.join(self.q, 'started'))
        self.w.api.steps = [row(7, rebase)]
        self.run_filler()
        self.assertEqual(self.ids(), [f'rebase-7-{H7}'])
        self.assertEqual(len(self.w.api.starts), 0)
        # autostep's own rebase item carries catch-up's id, title and `pr`: catch-up finds it the same way
        self.w.api.steps = [row(8, rebase)]
        self.at(10)
        self.run_filler()
        it = self.record(f'rebase-8-{H7}')
        self.assertEqual((it['title'], it['pr']), ('Rebase #8 onto its base', 8))

    def test_an_item_does_not_start_when_its_pull_request_moved_since_the_sweep(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 0
        self.w.api.steps = [row(7, {'type': 'fix', 'failing': []})]
        self.run_filler()                  # queued, no room yet
        self.assertEqual(self.ids(), [f'auto-7-{H7}-fix'])
        self.cfg['machines']['local']['maxAgents'] = 3
        for now in (green(HEAD2), dict(green(), state='CLOSED'), dict(green(), draft=True),
                    dict(green(), labels=['do-not-touch'])):
            with self.subTest(now=now):
                self.w.prs[7] = now
                self.at(1)                 # a minute later: no sweep, a fill
                self.run_filler()
                self.assertEqual(self.w.api.starts, [])

    def test_a_reviewer_that_never_reports_is_asked_once_more_then_the_filler_stops(self):
        self.w.api.steps = [row(7, critical(['code'], tags=('neon',)))]
        neon = f'auto-7-{H7}-lens-r1-code-neon'
        self.run_filler()
        self.assertEqual(self.started_ids(), [neon])
        self.w.api.live = []               # the Neon run failed or was dropped: no report on the head
        for minute in (10, 20):            # seen settled, then a whole sweep later still asked: once more
            self.at(minute)
            self.run_filler()
        self.assertEqual(self.started_ids(), [neon, neon + '-again'])
        self.w.api.live = []
        for minute in (30, 40, 50):
            self.at(minute)
            self.run_filler()
        self.assertEqual(self.started_ids(), [neon, neon + '-again'])   # never a third, never a label
        self.assertEqual(self.label_calls(), [])
        self.assertTrue(any('ran twice on this head' in x for x in self.log_lines()))

    def test_an_answer_of_another_contract_is_refused_whole(self):
        self.w.prs[7] = green()
        for contract in (None, 1, 3):
            with self.subTest(contract=contract):
                self.w.api.steps_contract = contract
                self.w.api.steps = [self.label_row(), row(8, {'type': 'fix', 'failing': []})]
                self.write('state/autostep.json', '')
                self.run_filler()
                self.assertEqual(self.label_calls(), [])
                self.assertEqual(self.ids(), [])
        self.assertTrue(any('contract' in x for x in self.log_lines()))

    def test_unlabel_and_unblock_take_the_label_off(self):
        self.w.api.steps = [row(7, {'type': 'unlabel', 'why': 'its own change moved'}),
                            row(8, {'type': 'unblock', 'why': 'a newer head merges'})]
        self.run_filler()
        deletes = [c for c in self.w.gh_calls if c[:3] == ['api', '-X', 'DELETE']]
        self.assertEqual(deletes, [['api', '-X', 'DELETE', 'repos/example/app/issues/7/labels/fork%3Amerge-ready'],
                                   ['api', '-X', 'DELETE', 'repos/example/app/issues/8/labels/fork%3Amerge-blocked']])

    def test_a_running_child_of_a_moved_head_is_called_stale(self):
        self.w.api.steps = [row(7, {'type': 'fix', 'failing': []})]
        self.run_filler()
        self.w.api.steps = [row(7, {'type': 'wait', 'why': 'ci pending'}, head=HEAD2)]
        self.at(10)
        self.run_filler()
        self.assertTrue(any(f'auto-7-{H7}-fix still runs' in x and 'stale' in x for x in self.log_lines()))

    def test_a_lens_brief_names_the_header_with_the_reviewer_tag(self):
        self.w.api.steps = [row(7, critical(['code']))]
        self.run_filler()
        self.assertIn(f'lens: code · reviewer: neon · read at: {HEAD}', self.brief(f'auto-7-{H7}-lens-r1-code-neon'))

    def test_a_fix_round_brief_lists_at_most_forty_findings(self):
        findings = [{'lens': 'code', 'kind': 'major', 'line': f'finding {i}', 'url': None} for i in range(100)]
        self.w.api.steps = [row(7, {'type': 'fixRound', 'round': 1, 'findings': findings})]
        self.run_filler()
        b = self.brief(f'auto-7-{H7}-fixround-r1')
        self.assertIn('finding 39', b)
        self.assertNotIn('finding 40\n', b)
        self.assertIn('and 60 more', b)

    def test_a_live_retried_writer_counts_as_busy_in_autostep(self):
        # Live retried writer identified only by id (w-fix-7.r2, no pr field or #7 in title/brief) blocks autostep.
        brief = self.write('briefs/w-fix-7.md', 'Fix the bug.\n')
        self.write('queue/started/w-fix-7.r2.json', json.dumps({
            'id': 'w-fix-7.r2', 'retryOf': 'w-fix-7', 'title': 'Writer retry', 'kind': 'writer',
            'brief': brief, 'taskId': 't-retry', 'parentThreadId': 'thread-orch', 'machine': 'local',
        }))
        self.w.api.live.append({'taskId': 't-retry', 'status': 'running', 'live': True, 'title': 'Writer retry'})
        self.w.api.steps = [row(7, {'type': 'fix', 'failing': []})]
        self.run_filler()
        self.assertNotIn(f'auto-7-{H7}-fix', self.ids())

    def test_inflight_retry_marker_blocks_cancel_stale(self):
        # In-flight retry marker (auto-7-<H7>-fix.r2.json) prevents cancel_stale from cancelling queue/auto-7-<H7>-fix.json.
        iid = f'auto-7-{H7}-fix'
        qpath = self.item(iid, autostep={'pr': 7, 'head': HEAD, 'key': f'7:{HEAD}:fix'})
        self.write(f'queue/started/{iid}.json', json.dumps({
            'id': iid, 'kind': 'writer', 'taskId': 't-old', 'parentThreadId': 'thread-orch',
        }))
        self.w.api.live.append({'taskId': 't-old', 'status': 'failed', 'live': False})
        self.write(f'state/inflight/{iid}.r2.json', json.dumps({
            'item': {'id': iid + '.r2', 'retryOf': iid, 'kind': 'writer', 'title': 'Retry'},
            'machine': 'north', 'requestId': 'req-r2', 'parentThreadId': 'thread-orch', 'from': qpath,
        }))
        self.cfg['machines']['north']['environmentId'] = 'env-north'
        self.w.api.link_status = {'env-north': 'unreachable'}
        self.w.api.steps = [row(7, {'type': 'wait', 'why': 'ci pending'}, head=HEAD2)]
        self.at(10)
        self.run_filler()
        self.assertTrue(os.path.exists(qpath))
        self.assertFalse(os.path.exists(os.path.join(self.cancelled, iid + '.json')))

    def test_lens_attempt_waits_every_minutes_after_a_retried_lens_settles(self):
        iid = f'auto-7-{H7}-lens-r1-code-opus'
        self.write(f'queue/started/{iid}.json', json.dumps({
            'id': iid, 'kind': 'lens', 'taskId': 't1', 'parentThreadId': 'thread-orch',
        }))
        self.write(f'queue/started/{iid}.r2.json', json.dumps({
            'id': iid + '.r2', 'retryOf': iid, 'kind': 'lens', 'taskId': 't2', 'parentThreadId': 'thread-orch',
        }))
        self.w.api.live = [
            {'taskId': 't1', 'status': 'failed', 'live': False},
            {'taskId': 't2', 'status': 'completed', 'live': False},
        ]
        # Base attempt already settled long ago, but retry .r2 just settled now: must NOT queue -again immediately.
        self.write('state/autostep.json', json.dumps({
            'done': {}, 'settled': {iid: sf.iso(NOW - datetime.timedelta(hours=1))},
        }))
        self.w.api.steps = [row(7, critical(['code'], tags=('opus',)))]
        self.run_filler()
        self.assertNotIn(iid + '-again', self.ids())
        self.assertNotIn(iid + '-again', self.started_ids())

    def test_retried_autostep_lens_does_not_hold_back_sibling_lens(self):
        code_id = f'auto-7-{H7}-lens-r1-code-opus'
        state_id = f'auto-7-{H7}-lens-r1-state-opus'
        self.write(f'queue/started/{code_id}.json', json.dumps({
            'id': code_id, 'kind': 'lens', 'taskId': 't1', 'parentThreadId': 'thread-orch',
        }))
        self.write(f'queue/started/{code_id}.r2.json', json.dumps({
            'id': code_id + '.r2', 'retryOf': code_id, 'kind': 'lens', 'pr': 7,
            'taskId': 't2', 'parentThreadId': 'thread-orch',
        }))
        self.w.api.live = [
            {'taskId': 't1', 'status': 'failed', 'live': False},
            {'taskId': 't2', 'status': 'running', 'live': True},
        ]
        self.w.api.steps = [row(7, critical(['code', 'state'], tags=('opus',)))]
        self.run_filler()
        self.assertIn(state_id, self.started_ids())


def read(path):
    with open(path) as f:
        return json.load(f)


class AnyMachine(Base):
    """Fork #862 fix 3: lens (and other) items run on every machine that can run them. A machine's `accounts` map
    runs a server-only account as the account that machine has, `kinds` says what it takes, and an inlined brief
    carries everything it needs: a machine preamble, the lens rules' text, and no path to a file only the server
    has."""

    def setUp(self):
        super().setUp()
        self.cfg['defaults']['account'] = 'claude-anne'          # an account only the server machine has
        self.meter('claude-anne', 40)
        self.cfg['machines']['north']['accounts'] = {'claude-anne': 'claudeAgent'}
        home = os.environ.get('HOME')                            # this machine's home folder is the test folder
        os.environ['HOME'] = self.tmp
        self.addCleanup(lambda: os.environ.pop('HOME') if home is None else os.environ.update(HOME=home))

    def started(self, iid):
        with open(os.path.join(self.q, 'started', iid + '.json')) as f:
            return json.load(f)

    def test_a_server_only_account_runs_as_the_machine_account_there(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.item('l1', kind='lens')                              # names no account: the default
        self.item('l2', kind='lens', account='claude-anne')       # names the server-only account itself
        self.run_filler()
        self.assertEqual([(b['task']['target']['providerInstanceId'], b['task']['target'].get('environmentId'))
                          for b in self.w.api.starts], [('claudeAgent', 'env-north')] * 2)
        self.assertEqual((self.started('l1')['account'], self.started('l1')['machine']), ('claudeAgent', 'north'))
        self.assertTrue(any('started l2 on north as claudeAgent' in l for l in self.log_lines()))

    def test_on_the_server_the_account_is_kept(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.item('l1', kind='lens')
        self.run_filler()
        self.assertEqual(self.started('l1')['account'], 'claude-anne')

    def test_an_account_mapped_to_null_never_runs_there(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['accounts']['neon'] = None
        self.item('n1', kind='lens', account='neon')
        self.item('n2', kind='lens', account=['neon', 'claude-anne'])
        self.run_filler()
        self.assertEqual(self.started_ids(), ['n2'])
        self.assertEqual(self.started('n2')['account'], 'claudeAgent')
        self.assertTrue(any('waiting n1: no machine has room (local full (0/0 agents); no account of n1 runs on '
                            'north' in l for l in self.log_lines()))

    def test_a_machine_takes_only_its_kinds(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['kinds'] = ['lens']
        self.item('w1', mtime=1000)                               # w1 goes first: local is not yet marked full
        self.item('l1', kind='lens', mtime=1001)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])
        self.assertTrue(any('waiting w1: no machine has room (local full (0/0 agents); north takes no writer items)'
                            in l for l in self.log_lines()))

    def test_a_rendered_lens_runs_on_a_linked_machine_with_the_rules_inline(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.write('queue/lens-watch/pr7.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'code'}]}))
        self.w.prs[7] = green()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['lens-7-code-a1b2c3d'])
        task = self.w.api.starts[0]['task']
        self.assertEqual(task['target'].get('environmentId'), 'env-north')
        self.assertIn('Lens rules.', task['task'])
        self.assertNotIn(self.rules, task['task'])

    def test_an_inline_brief_naming_a_server_file_is_refused_there_and_runs_where_it_can(self):
        self.item('w1', machines=['north', 'local'], mtime=1000)
        with open(os.path.join(self.tmp, 'briefs', 'w1.md'), 'w') as fh:
            fh.write(f'Read {self.rules}, then go.\n')
        self.item('w2', machines=['north'], mtime=1001)
        with open(os.path.join(self.tmp, 'briefs', 'w2.md'), 'w') as fh:   # no file here: fine there
            fh.write(f'Clone into {self.tmp}/work/<name>, see https://example.com/a/b and /no/such/file.md.\n')
        before = self.snapshot()
        for show in (sf.status, lambda cfg, w, out: sf.parent_status(cfg, 'thread-orch', w, out)):
            out = io.StringIO()
            self.assertEqual(show(self.cfg, self.w, out), 0)
            warnings = [line for line in out.getvalue().splitlines() if self.rules in line]
            self.assertEqual(len(warnings), 1)
            self.assertIn('w1', warnings[0])
            self.assertIn('north', warnings[0])
        self.assertEqual(self.snapshot(), before)
        self.run_filler()
        self.assertEqual([(b['task']['title'], b['task']['target'].get('environmentId')) for b in self.w.api.starts],
                         [('Task w1', None), ('Task w2', 'env-north')])
        self.assertTrue(any(f'refused w1 on north: brief' in l and f'names files only this machine has ({self.rules})'
                            in l for l in self.log_lines()))
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])

    def brief(self, iid, text):
        with open(os.path.join(self.tmp, 'briefs', iid + '.md'), 'w') as fh:
            fh.write(text)

    def test_system_paths_every_machine_has_are_not_server_files(self):
        # /usr/bin/env and /bin/sh are files here, but every machine has them: only this machine's own folders count
        self.cfg['machines']['north']['maxWriters'] = 2
        self.item('w1', machines=['north'])
        self.brief('w1', 'Run `/usr/bin/env python3 x.py` under /bin/sh.\n')
        self.item('w2', machines=['north'])
        self.brief('w2', f'Read ~/rules/lens-rules.md and {self.q}/w2.json.\n')
        self.run_filler()
        self.assertEqual([b['task']['title'] for b in self.w.api.starts], ['Task w1'])
        self.assertIn('/usr/bin/env python3', self.w.api.starts[0]['task']['task'])
        self.assertTrue(any('refused w2 on north: brief' in l and 'names files only this machine has '
                            f'(~/rules/lens-rules.md, {self.q}/w2.json)' in l for l in self.log_lines()))

    def test_server_only_paths_can_be_configured(self):
        srv = self.write('srv/notes.md', 'notes\n')
        self.cfg['serverOnlyPaths'] = [os.path.dirname(srv)]     # in place of the home, queue and state folders
        self.cfg['machines']['north']['maxWriters'] = 2
        self.item('w1', machines=['north'])
        self.brief('w1', f'Read {self.rules}.\n')                # under the home folder, which the list leaves out
        self.item('w2', machines=['north'])
        self.brief('w2', f'Read {srv}.\n')
        self.run_filler()
        self.assertEqual([b['task']['title'] for b in self.w.api.starts], ['Task w1'])
        self.assertTrue(any('refused w2 on north: brief' in l for l in self.log_lines()))
        for bad in ('/srv', ['', '/srv'], [5]):
            with self.subTest(bad=bad):
                self.cfg['serverOnlyPaths'] = bad
                with self.assertRaises(sf.ConfigError):
                    sf.load_config(self.cfg_file())

    def test_a_retry_from_a_left_over_marker_is_not_refused_for_its_brief(self):
        # The first try may have made the task: a retry asks again with the same id, only on the marker's machine,
        # whatever the brief names now (an old marker from before the check, or a brief edited since).
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['inlinePreamble'] = {'default': self.write('pre/any.md', 'REMOTE RULES.\n')}
        self.item('w1', machines=['north'])
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.brief('w1', f'Read {self.rules}, then go.\n')
        os.remove(os.path.join(self.tmp, 'pre', 'any.md'))
        self.cfg['machines']['local']['maxAgents'] = 3           # room here too: the retry still goes only to north
        for minutes in (1, 2):
            self.w.now = lambda m=minutes: NOW + datetime.timedelta(minutes=m)
            self.run_filler()
        self.assertEqual(len(self.w.api.by_request), 1)          # one task in T3, recorded
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(self.started('w1')['machine'], 'north')
        self.assertEqual({b['task']['target'].get('environmentId') for b in self.w.api.starts}, {'env-north'})
        self.assertEqual(len({b['requestId'] for b in self.w.api.starts}), 1)
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        self.assertFalse(any('refused w1' in l for l in self.log_lines()))

    def test_a_retry_from_a_left_over_marker_is_not_refused_for_its_length_with_a_new_preamble(self):
        # A brief that fit on its first try, then a preamble added before the retry: the two together are over the
        # limit, but the first start passed the check, and a refusal now would leave its task unrecorded.
        self.cfg['machines']['local']['maxAgents'] = 0
        self.item('w1', machines=['north'])
        self.brief('w1', 'x' * (sf.MAX_INLINE - 10))
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.cfg['machines']['north']['inlinePreamble'] = {'default': self.write('pre/any.md', 'P' * 64 + '\n')}
        for minutes in (1, 2):
            self.w.now = lambda m=minutes: NOW + datetime.timedelta(minutes=m)
            self.run_filler()
        self.assertEqual(len(self.w.api.by_request), 1)          # one task in T3, recorded
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        self.assertFalse(any('refused w1' in l for l in self.log_lines()))
        self.cfg['machines']['north']['maxWriters'] = 2
        self.item('w2', machines=['north'])                       # a new start is still checked
        self.brief('w2', 'x' * (sf.MAX_INLINE - 10))
        self.run_filler()
        self.assertTrue(any('refused w2 on north: brief' in l and 'is over 100000 characters' in l
                            for l in self.log_lines()))
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w2.json')))

    def test_every_form_of_a_home_path_and_a_link_to_a_server_file_are_refused(self):
        self.write('notes.md', 'notes\n')                        # a file at the top of the home folder
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north'].update(maxAgents=9, maxWriters=9)
        link = os.path.join(tempfile.mkdtemp(prefix='slot-filler-link-'), 'x.md')
        self.addCleanup(shutil.rmtree, os.path.dirname(link), True)
        os.symlink(self.rules, link)                              # outside the home folder, to a file in it
        forms = {'w1': '$HOME/rules/lens-rules.md', 'w2': '${HOME}/rules/lens-rules.md', 'w3': '~/notes.md',
                 'w4': '$HOME/notes.md', 'w5': link}
        for iid, path in forms.items():
            self.item(iid, machines=['north'])
            self.brief(iid, f'Read {path}, then go.\n')
        self.item('ok', machines=['north'])                       # not files here, or not this machine's: fine
        self.brief('ok', f'Clone into $HOME/work/x, ~/nothing.md, ${{HOME}}/no/such.md, $HOMEX/rules/lens-rules.md, '
                         'see https://example.com/a/b, run /usr/bin/env.\n')
        self.run_filler()
        self.assertEqual([b['task']['title'] for b in self.w.api.starts], ['Task ok'])
        for iid, path in forms.items():
            with self.subTest(iid=iid):
                self.assertTrue(any(f'refused {iid} on north: brief' in l
                                    and f'names files only this machine has ({path})' in l for l in self.log_lines()))

    def lose_post_once(self):
        """The next new POST is lost before it reaches the server (no answer: the marker stays, nothing started)."""
        real, lost = self.w.api.start, []

        def start(body):
            if not body.get('lookupOnly') and not lost:
                lost.append(body)
                raise sf.ApiError('POST /api/fork/delegate: connection reset')
            return real(body)
        self.w.api.start = start
        return lost

    def server_limit(self):
        """The real route: the 120,000-character prompt limit is checked while the body is decoded, before the
        request id is looked up."""
        real = self.w.api.start

        def start(body):
            if len(body['task']['task']) > 120_000:
                self.w.api.starts.append(body)
                return {'state': 'refused', 'code': 'bad_request', 'message': 'task: longer than 120000 characters'}
            return real(body)
        self.w.api.start = start

    def inflight(self):
        d = os.path.join(self.state, 'inflight')
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def test_a_retry_resends_the_prompt_its_first_try_checked(self):
        # The code lens's repro: the first POST is lost, then the brief is edited to name a home file and to be over
        # the limit (or the item is queued again with the same id and brief). The retry sends what was checked.
        self.write('notes.md', 'notes\n')
        self.cfg['machines']['local']['maxAgents'] = 0
        self.item('w1', machines=['north'])
        self.brief('w1', 'short brief\n')
        lost = self.lose_post_once()
        self.run_filler()
        self.assertEqual(self.inflight(), ['w1.json'])
        self.brief('w1', 'Read ~/notes.md.\n' + 'x' * (sf.MAX_INLINE + 5000))
        self.cfg['machines']['north']['inlinePreamble'] = {'default': self.write('pre/any.md', 'NEW RULES.\n')}
        self.w.now = lambda: NOW + datetime.timedelta(minutes=1)
        self.run_filler()
        sent = [b['task']['task'] for b in self.w.api.starts if not b.get('lookupOnly')]
        self.assertEqual(sent, [lost[0]['task']['task']])                  # the first try's text, unchanged
        self.assertIn('short brief', sent[0])
        self.assertNotIn('notes.md', sent[0])
        self.assertNotIn('NEW RULES', sent[0])
        self.assertEqual(len(self.w.api.by_request), 1)
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(self.inflight(), [])

    def test_a_retry_is_never_bigger_than_its_first_try(self):
        self.check_retry_size(sf.RESULT_RULE + sf.writer_safety('w1'))

    def test_a_bundle_retry_fits_the_server_limit(self):
        self.check_retry_size(sf.BUNDLE_DELIVERY, delivery='bundle')

    def check_retry_size(self, footer, **fields):
        # The first try made the task and its answer was lost; then a 30k preamble is added and the brief grows.
        # The retry resends the same text, so the server's 120,000 limit (checked before the id) never refuses it.
        self.cfg['machines']['local']['maxAgents'] = 0
        self.server_limit()
        self.item('w1', machines=['north'], **fields)
        self.brief('w1', 'x' * sf.MAX_INLINE)
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.cfg['machines']['north']['inlinePreamble'] = {'default': self.write('pre/any.md', 'P' * 30_000 + '\n')}
        self.brief('w1', 'x' * (sf.MAX_INLINE * 2))
        self.w.now = lambda: NOW + datetime.timedelta(minutes=1)
        self.run_filler()
        sent = [b['task']['task'] for b in self.w.api.starts if not b.get('lookupOnly')]
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0], sent[1])
        self.assertTrue(sent[1].endswith(footer))
        self.assertLessEqual(len(sent[1]), sf.MAX_INLINE + len(sf.INLINE_TASK) + len(footer) + 200)
        self.assertEqual(len(self.w.api.by_request), 1)
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(self.inflight(), [])

    def test_a_bad_request_on_a_retry_keeps_the_marker_and_stops_asking(self):
        # The server checks the body before it looks the request id up: the first try's task may exist.
        self.cfg['machines']['local']['maxAgents'] = 0
        self.item('w1', machines=['north'])
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.w.api.refuse_next = [('bad_request', 'task: Expected a string')]
        self.cfg['machines']['local']['maxAgents'] = 3           # room here too: it is never started elsewhere
        for minutes in (1, 2, 30):
            self.w.now = lambda m=minutes: NOW + datetime.timedelta(minutes=m)
            self.run_filler()
        self.assertEqual(len([b for b in self.w.api.starts if not b.get('lookupOnly')]), 2)   # asked once again
        self.assertEqual(self.inflight(), ['w1.json'])
        with open(os.path.join(self.state, 'inflight', 'w1.json')) as f:
            self.assertEqual(json.load(f)['stopped']['code'], 'bad_request')
        self.assertEqual(self.started_ids(), [])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'w1.json')))
        self.assertEqual(len([l for l in self.log_lines() if 'stopped asking for w1 on north' in l]), 1)
        self.assertFalse(any('fix or remove the queue item' in l for l in self.log_lines()))

    def stop_w1(self, made_task=False, minutes=1):
        """w1's first try on north is lost (made_task: it made the task and only the answer was lost), then its
        retry is refused bad_request: the marker is `stopped`."""
        self.item('w1', machines=['north'])
        if made_task:
            self.w.api.crash_after_start = True
            with self.assertRaises(Crash):
                self.run_filler()
        else:
            self.lose_post_once()
            self.run_filler()
        self.w.api.refuse_next = [('bad_request', 'task: Expected a string')]
        self.w.now = lambda: NOW + datetime.timedelta(minutes=minutes)
        self.run_filler()
        with open(os.path.join(self.state, 'inflight', 'w1.json')) as f:
            self.assertEqual(json.load(f)['stopped']['code'], 'bad_request')
        return os.path.join(self.state, 'inflight', 'w1.json')

    def test_a_stopped_marker_holds_no_slot(self):
        # The code lens's repro: north takes 1, w1's first POST is lost, its retry is refused (stopped), and T3 has
        # no task for it. The server has answered, so a task the first try made would show in T3 as a live child.
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 1
        self.stop_w1()
        self.item('w2', machines=['north'])
        self.w.now = lambda: NOW + datetime.timedelta(minutes=2)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w2'])
        self.assertEqual(self.inflight(), ['w1.json'])           # still kept for a person, never asked again
        self.assertFalse(any('north full' in l for l in self.log_lines()))

    def test_a_stopped_marker_whose_task_shows_in_t3_is_counted_once(self):
        # The first try made the task (its answer was lost): T3 counts it as a live child on north, the marker not.
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north'].update(maxAgents=2, maxWriters=2)
        self.stop_w1(made_task=True)
        self.item('w2', machines=['north'], mtime=1000)
        self.item('w3', machines=['north'], mtime=1001)
        self.w.now = lambda: NOW + datetime.timedelta(minutes=2)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w2'])
        self.assertTrue(any('waiting w3: no machine has room (north full (2/2 agents))' in l
                            for l in self.log_lines()), self.log_lines())

    def test_status_shows_a_stopped_marker_with_its_reason_and_file(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        mk = self.stop_w1()
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        text = out.getvalue()
        self.assertIn('in flight: none', text)
        self.assertIn(f'stopped: w1 on north: its retry was refused bad_request: task: Expected a string; check '
                      f'north\'s children, then delete {mk}', text)

    def test_a_new_stopped_marker_is_told_once_and_logged_again_each_day(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 1
        self.w.api.notify_refuse = 'slots_full'
        mk = self.stop_w1()
        self.assertTrue(any('NOT delivered to thread-orch' in l and 'w1 on north' in l for l in self.log_lines()))
        self.w.api.notify_refuse = None
        for m in (2, 3, 4, 5):                                    # tried again until T3 takes it, then never again
            self.w.now = lambda m=m: NOW + datetime.timedelta(minutes=m)
            self.run_filler()
        self.assertEqual(len(self.w.api.notified), 1)             # and no idle alarm: w1 is work for north
        parent, rid, text = self.w.api.notified[0]
        self.assertEqual((parent, rid), ('thread-orch', f'stopped:w1:{int(NOW.timestamp()) + 60}'))
        self.assertIn('[slot filler] w1 on north: its retry was refused bad_request', text)
        self.assertIn(f'then delete {mk}', text)
        lines = lambda: [l for l in self.log_lines() if 'stopped asking for w1 on north' in l]
        self.assertEqual(len(lines()), 1)
        for m in (60, 600):                                       # the same day: no new line
            self.w.now = lambda m=m: NOW + datetime.timedelta(minutes=m)
            self.run_filler()
        self.assertEqual(len(lines()), 1)
        self.w.now = lambda: NOW + datetime.timedelta(days=1, minutes=1)
        self.run_filler()
        self.assertEqual(len(lines()), 2)                         # once a day while it stays
        self.assertIn('still stopped since 2026-11-21T12:01:00Z', lines()[-1])

    def test_a_marker_left_half_written_is_no_agent_and_is_cleaned_once_old(self):
        # A filler killed inside write_json leaves inflight/<id>.json.tmp-<pid>, whole JSON, never renamed: no start
        # was asked for it yet. It holds no slot on its machine, status leaves it out, and an old one is removed.
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 1
        d = os.path.join(self.state, 'inflight')
        os.makedirs(d, exist_ok=True)
        ghost = {'item': {'id': 'ghost', 'kind': 'writer'}, 'machine': 'north', 'requestId': 'ghost:1'}
        old, fresh = os.path.join(d, 'ghost.json.tmp-4242'), os.path.join(d, 'ghost2.json.tmp-4343')
        for path in (old, fresh):
            with open(path, 'w') as f:
                json.dump(ghost, f)
        t = time.time() - sf.TMP_STALE_S - 60
        os.utime(old, (t, t))
        self.assertEqual(sf.Filler(self.cfg, self.w).pinned(), {})
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('in flight: none', out.getvalue())
        self.item('w2', machines=['north'])
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w2'])                 # north's one slot was free
        self.assertFalse(os.path.exists(old))                         # old: a stopped write, removed
        self.assertTrue(os.path.exists(fresh))                        # may be a write still going on: kept
        self.assertTrue(any('removed a half-written marker ghost.json.tmp-4242' in l for l in self.log_lines()))

    def test_an_id_that_looks_like_a_tmp_name_keeps_its_marker(self):
        # Ids may hold ".": the marker of pr-1.json.tmp-7 is inflight/pr-1.json.tmp-7.json. Once old (an unclear
        # start still waiting) it is a real marker: it holds its slot and is asked again, never cleaned as a tmp.
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 1
        iid = 'pr-1.json.tmp-7'
        self.item(iid, machines=['north'])
        self.lose_post_once()
        self.run_filler()
        d = os.path.join(self.state, 'inflight')
        mk, tmp = os.path.join(d, iid + '.json'), os.path.join(d, iid + '.json.tmp-99')
        shutil.copy(mk, tmp)                                          # a stopped write of that same marker
        t = time.time() - sf.TMP_STALE_S - 60
        for path in (mk, tmp):
            os.utime(path, (t, t))
        f = sf.Filler(self.cfg, self.w)
        f.clean_tmp()
        self.assertTrue(os.path.exists(mk))                           # a marker: kept
        self.assertFalse(os.path.exists(tmp))                         # its old tmp: removed
        self.assertEqual(f.pinned(), {iid: 'north'})
        self.w.now = lambda: NOW + datetime.timedelta(minutes=6)
        self.run_filler()
        self.assertTrue(any(f'asking again for {iid} on north' in l for l in self.log_lines()))
        self.assertEqual(self.started_ids(), [iid])
        self.assertFalse(any(f'removed a half-written marker {iid}.json ' in l or l.endswith(f'marker {iid}.json')
                             for l in self.log_lines()))

    def test_a_start_that_times_out_holds_back_only_its_machine(self):
        # 12-22 (#2549): starts on one slow linked machine timed out, each ended the run (four runs exited 1), and
        # for 14 minutes nothing else started anywhere. Now that item and that machine wait; the rest go on.
        self.cfg['machines']['north']['maxWriters'] = 2
        self.item('w-north', priority=5, machines=['north'])
        self.item('w-north2', priority=4, machines=['north'])
        self.item('w-local', machines=['local'])
        real, asked = self.w.api.start, []

        def start(body):
            if ((body.get('task') or {}).get('target') or {}).get('environmentId') == 'env-north':
                asked.append((body['task']['title'], body['requestId']))
                if len(asked) <= 2:
                    raise sf.ApiError('POST /api/fork/delegate: timed out', transient=True, timeout=True)
            return real(body)
        self.w.api.start = start
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['w-local'])
        self.assertEqual(self.inflight(), ['w-north.json'])            # may have started there: pinned to north
        self.assertEqual(asked, [('Task w-north', asked[0][1])])        # nothing else asked on north this run
        self.w.now = lambda: NOW + datetime.timedelta(minutes=1)
        self.assertEqual(self.run_filler(), 0)                          # timed out again: still no failed unit
        self.w.now = lambda: NOW + datetime.timedelta(minutes=2)
        self.assertEqual(self.run_filler(), 0)                          # north answers again
        self.assertEqual(asked[:3], [('Task w-north', asked[0][1])] * 3)   # the same request id, never elsewhere
        self.assertEqual(self.started_ids(), ['w-local', 'w-north', 'w-north2'])
        self.w.api.down = True                                          # this T3 itself does not answer: stops
        self.item('w-more', machines=['local'])
        self.w.now = lambda: NOW + datetime.timedelta(minutes=3)
        self.run_filler()
        self.w.now = lambda: NOW + datetime.timedelta(minutes=4)
        self.assertEqual(self.run_filler(), 1)

    def test_the_idle_alarm_points_below_only_when_a_repeat_is_shown(self):
        # One repeat is always kept room for after the idle line, before the stopped markers. When even that does
        # not fit, the alarm says the repeats were cut and where they are named, never "below".
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 1
        mk = self.stop_w1()
        d = os.path.dirname(mk)
        with open(mk) as fh:
            intent = json.load(fh)
        for i in range(40):
            iid = f'stopped-item-with-a-long-name-{i:02d}'
            with open(os.path.join(d, iid + '.json'), 'w') as fh:
                json.dump(dict(intent, item=dict(intent['item'], id=iid)), fh)
        long_wait = 'its last run is still live ' + 'x' * 400               # longer than any stopped entry
        for repeats, shown in (([('backlog/r0.json', [], long_wait), ('backlog/r1.json', [], long_wait)], True),
                               ([('backlog/' + 'r' * 1400 + '.json', [], long_wait)], False)):
            with self.subTest(shown=shown):
                self.w.api.notified.clear()
                try:
                    os.remove(os.path.join(self.state, 'idle.json'))
                except FileNotFoundError:
                    pass
                f = sf.Filler(self.cfg, self.w)
                f.waiting_repeats = repeats
                for _ in range(3):
                    f.idle_check({}, {})
                self.assertEqual(len(self.w.api.notified), 1)
                text = self.w.api.notified[0][2]
                self.assertLessEqual(len(text), sf.NOTIFY_MAX)
                self.assertIn('Queue work (queue/ or backlog/ of the slot filler) or lower their caps.', text)
                self.assertIn('41 stopped (a person looks): ', text)
                if shown:
                    self.assertIn('(repeats waiting below)', text)
                    self.assertIn(f' Repeats waiting: backlog/r0.json {long_wait}', text)  # the first one, whole
                    self.assertLess(text.index('41 stopped'), text.index('Repeats waiting'))
                else:
                    self.assertNotIn('below', text)
                    self.assertNotIn('Repeats waiting', text)
                    self.assertIn('nothing else ready for those machines (1 repeating item waits, cut here: the '
                                  'slot filler log names it)', text)

    def test_the_idle_alarm_puts_what_a_person_does_first_when_cut(self):
        # Many stopped markers and long repeat waits: the message is cut, never the idle line or the action, and
        # each stopped marker it names is whole; the rest are counted.
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['maxAgents'] = 1
        mk = self.stop_w1()
        d = os.path.dirname(mk)
        with open(mk) as f:
            intent = json.load(f)
        for i in range(40):
            iid = f'stopped-item-with-a-long-name-{i:02d}'
            with open(os.path.join(d, iid + '.json'), 'w') as f:
                json.dump(dict(intent, item=dict(intent['item'], id=iid)), f)
        self.w.api.notified.clear()
        f = sf.Filler(self.cfg, self.w)
        f.waiting_repeats = [(f'backlog/r{i}.json', [], 'repeats every 60 min, next after 2026-11-21T13:00:00Z')
                             for i in range(40)]
        f.idle_check({}, {})
        f.idle_check({}, {})
        f.idle_check({}, {})
        self.assertEqual(len(self.w.api.notified), 1)
        text = self.w.api.notified[0][2]
        self.assertLessEqual(len(text), sf.NOTIFY_MAX)
        self.assertTrue(text.startswith('[slot filler] slots idle: north 1/1 agents'), text[:200])
        self.assertIn('Queue work (queue/ or backlog/ of the slot filler) or lower their caps.', text)
        self.assertIn('41 stopped (a person looks): ', text)
        named = re.findall(r'(\S+) on north, retry refused bad_request; delete (\S+?\.json)', text)
        self.assertGreater(len(named), 3)
        for iid, path in named:
            self.assertEqual(path, os.path.join(d, iid + '.json'))    # each one named is whole
        self.assertIn(f'and {41 - len(named)} more (slot-filler status lists them all)', text)

    def test_stopped_marker_state(self):
        # A marker written before `stopped` existed (an unclear start) still holds its slot; one deleted by hand
        # starts the item again with the same request id, and a task the first try made is found, not doubled.
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north'].update(maxAgents=2, maxWriters=2)   # room beside the first try's task
        mk = self.stop_w1(made_task=True)
        with open(mk) as f:
            rid = json.load(f)['requestId']
        os.remove(mk)
        self.w.now = lambda: NOW + datetime.timedelta(minutes=2)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(len(self.w.api.by_request), 1)
        self.assertEqual(self.started('w1')['requestId'], rid)
        self.assertEqual(self.inflight(), [])
        # an old unclear marker (no `stopped`, or a `stopped` that is not a record) still holds its slot
        for c in self.w.api.live:
            c['status'], c['live'] = 'completed', False
        self.cfg['machines']['north']['maxAgents'] = 1
        self.w.api.refuse['env-north'] = ('orchestration_error', 'north did not answer at https://north:3773.')
        for n, stopped in enumerate((None, True, 'bad_request')):
            with self.subTest(stopped=stopped):
                iid = f'o{n}'
                self.item(iid, machines=['north'])
                self.w.now = lambda n=n: NOW + datetime.timedelta(minutes=10 + 3 * n)
                self.run_filler()
                path = os.path.join(self.state, 'inflight', iid + '.json')
                if stopped is not None:
                    with open(path) as f:
                        intent = json.load(f)
                    intent['stopped'] = stopped
                    with open(path, 'w') as f:
                        json.dump(intent, f)
                self.item('x' + iid, machines=['north'])
                self.w.now = lambda n=n: NOW + datetime.timedelta(minutes=11 + 3 * n)
                self.run_filler()
                self.assertTrue(any(f'waiting x{iid}: no machine has room (north full (1/1 agents))' in l
                                    for l in self.log_lines()), self.log_lines()[-5:])
                os.remove(path)
                os.remove(os.path.join(self.q, iid + '.json'))
                os.remove(os.path.join(self.q, 'x' + iid + '.json'))

    def test_an_old_marker_without_its_prompt_is_checked_as_a_new_start(self):
        self.write('notes.md', 'notes\n')
        self.cfg['machines']['local']['maxAgents'] = 0
        self.item('w1', machines=['north'])
        self.lose_post_once()
        self.run_filler()
        mk = os.path.join(self.state, 'inflight', 'w1.json')
        with open(mk) as f:
            intent = json.load(f)
        intent.pop('prompt', None)                                # as written before the prompt was kept
        with open(mk, 'w') as f:
            json.dump(intent, f)
        self.brief('w1', 'Read ~/notes.md.\n')
        self.w.now = lambda: NOW + datetime.timedelta(minutes=1)
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('refused w1 on north: brief' in l and '(~/notes.md)' in l for l in self.log_lines()))
        self.assertEqual(self.inflight(), ['w1.json'])           # kept: asked only there again
        self.brief('w1', 'Fixed brief.\n')
        self.w.now = lambda: NOW + datetime.timedelta(minutes=2)
        self.run_filler()
        self.assertEqual([b['requestId'] for b in self.w.api.starts], [intent['requestId']])
        self.assertIn('Fixed brief.', self.w.api.starts[0]['task']['task'])
        self.assertEqual(self.started_ids(), ['w1'])

    def test_quoted_home_paths_and_paths_with_spaces_are_server_files(self):
        self.write('notes.md', 'notes\n')
        self.write('my notes.md', 'notes\n')
        self.write('my dir/more notes.md', 'notes\n')
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north'].update(maxAgents=9, maxWriters=9)
        forms = {'q1': ('"$HOME"/notes.md', '$HOME/notes.md'),
                 'q2': ("'${HOME}'/rules/lens-rules.md", '${HOME}/rules/lens-rules.md'),
                 's1': ('$HOME/my notes.md', '$HOME/my notes.md'),
                 's2': ('"~/my dir/more notes.md"', '~/my dir/more notes.md'),
                 's3': (f'{self.tmp}/my notes.md', f'{self.tmp}/my notes.md')}
        for iid, (written, _) in forms.items():
            self.item(iid, machines=['north'])
            self.brief(iid, f'Read {written}, then go.\n')
        self.item('ok', machines=['north'])                       # no such files: fine
        self.brief('ok', 'Clone into "$HOME"/work/x, read $HOME/my other notes.md and "$HOMEX"/notes.md.\n')
        self.run_filler()
        self.assertEqual([b['task']['title'] for b in self.w.api.starts], ['Task ok'])
        for iid, (_, shown) in forms.items():
            with self.subTest(iid=iid):
                self.assertTrue(any(f'refused {iid} on north: brief' in l
                                    and f'names files only this machine has ({shown})' in l
                                    for l in self.log_lines()), self.log_lines())

    def test_a_relative_server_only_path_is_refused_in_the_config(self):
        for bad in (['srv'], ['./srv'], ['/srv', 'state/x'], ['$NO_SUCH_SLOT_FILLER_VAR/x']):
            with self.subTest(bad=bad):
                self.cfg['serverOnlyPaths'] = bad
                with self.assertRaises(sf.ConfigError) as e:
                    sf.load_config(self.cfg_file())
                self.assertIn('is not an absolute path', str(e.exception))
        self.cfg['serverOnlyPaths'] = ['/srv', '~', '$HOME/work', '~/.local/state']
        sf.load_config(self.cfg_file())

    def idle_runs(self, n=3):
        for i in range(n):
            self.w.now = lambda m=i: NOW + datetime.timedelta(minutes=m)
            self.assertEqual(self.run_filler(), 0)

    def test_an_item_with_no_account_there_is_not_waiting_work_for_the_idle_alarm(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['accounts']['neon'] = None
        self.item('n1', account='neon', machines=['north'])
        self.idle_runs()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(len(self.w.api.notified), 1)
        self.assertIn('slots idle: north 2/2 agents', self.w.api.notified[0][2])

    def test_an_item_refused_there_for_its_brief_is_not_waiting_work_for_the_idle_alarm(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.item('w1', machines=['north'])
        self.brief('w1', f'Read {self.rules}, then go.\n')
        self.idle_runs()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(len(self.w.api.notified), 1)
        self.assertIn('slots idle: north 2/2 agents', self.w.api.notified[0][2])

    def test_the_account_map_is_followed_to_its_end(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north']['accounts'] = {'claude-anne': 'neon', 'neon': None, 'old': 'claude-anne'}
        self.item('a1', account='claude-anne')                   # runs as neon, which never runs there
        self.item('a2', account='old')                           # old -> claude-anne -> neon -> never
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('no account of a1 runs on north' in l for l in self.log_lines()))
        self.assertTrue(any('no account of a2 runs on north' in l for l in self.log_lines()))
        self.cfg['machines']['north']['accounts'] = {'old': 'claude-anne', 'claude-anne': 'claudeAgent',
                                                     'claudeAgent': 'claudeAgent'}   # itself: the end
        self.assertEqual(sf.Filler(sf.load_config(self.cfg_file()), self.w).accounts_on('north', {'account': 'old'}),
                         ['claudeAgent'])

    def test_a_cycle_in_the_account_map_is_refused_in_the_config(self):
        self.cfg['machines']['north']['accounts'] = {'a': 'b', 'b': 'c', 'c': 'a'}
        with self.assertRaises(sf.ConfigError) as e:
            sf.load_config(self.cfg_file())
        self.assertIn('"machines.north.accounts" has a cycle: a -> b -> c -> a', str(e.exception))

    def test_a_preamble_by_kind_goes_before_an_inlined_brief(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.cfg['machines']['north'].update(maxAgents=3, maxWriters=2)
        self.cfg['machines']['north']['inlinePreamble'] = {
            'lens': self.write('pre/lens.md', 'REMOTE LENS RULES.\n'),
            'default': self.write('pre/any.md', 'REMOTE RULES.')}
        self.item('l1', kind='lens')
        self.item('w1')
        self.run_filler()
        tasks = {b['task']['title']: b['task']['task'] for b in self.w.api.starts}
        self.assertIn('REMOTE LENS RULES.\n\nBrief for l1.', tasks['Task l1'])
        self.assertIn('REMOTE RULES.\n\nBrief for w1.', tasks['Task w1'])
        os.remove(os.path.join(self.tmp, 'pre', 'lens.md'))       # a preamble that is gone: refused there, kept
        self.item('l2', kind='lens')
        self.run_filler()
        self.assertTrue(any('refused l2 on north:' in l for l in self.log_lines()))
        self.assertTrue(os.path.exists(os.path.join(self.q, 'l2.json')))

    def test_a_template_item_gets_the_preamble_of_the_machine_it_starts_on_and_the_same_body(self):
        self.cfg['briefTemplates'] = os.path.dirname(self.write('tpl/writer.md', 'Fix {issues}.\nShell ${HOME} stays.\n'))
        self.cfg['machines']['local']['inlinePreamble'] = {'default': self.write('pre/local.md', 'LOCAL FACTS.\n')}
        self.cfg['machines']['north']['inlinePreamble'] = {'default': self.write('pre/north.md', 'NORTH FACTS.\n')}
        for iid, machine in (('t1', 'local'), ('t2', 'north')):
            self.write(f'queue/{iid}.json', json.dumps({'id': iid, 'title': f'Task {iid}', 'kind': 'writer',
                                                        'template': 'writer', 'vars': {'issues': '#991 S2'},
                                                        'machines': [machine]}))
        self.run_filler()
        tasks = {b['task']['title']: b['task']['task'] for b in self.w.api.starts}
        body = 'Fix #991 S2.\nShell ${HOME} stays.'
        self.assertIn('LOCAL FACTS.\n\n' + body, tasks['Task t1'])     # the server's own machine too
        self.assertIn('NORTH FACTS.\n\n' + body, tasks['Task t2'])
        self.assertNotIn('LOCAL FACTS', tasks['Task t2'])
        self.assertNotIn(os.path.join(self.q, 'briefs'), tasks['Task t1'])   # no file to read: the text is there

    def test_the_idle_alarm_uses_the_machine_accounts(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        f = sf.Filler(sf.load_config(self.cfg_file()), self.w)
        self.assertIsNone(f.startable('north'))                   # claude-anne runs as claudeAgent there
        self.cfg['machines']['north']['accounts'] = {'claude-anne': None, 'claudeAgent': None}
        f = sf.Filler(sf.load_config(self.cfg_file()), self.w)
        self.assertTrue(f.startable('north'))                     # no account can run there: never idle

    def test_bad_machine_fields_are_refused_in_the_config(self):
        for field, value in (('noKitByDesign', 'true'), ('noKitByDesign', 1), ('noKitByDesign', None),
                             ('accounts', ['claudeAgent']), ('accounts', {'a': 5}), ('kinds', ['lenses']),
                             ('kinds', []), ('inlinePreamble', {'lens': ''}), ('inlinePreamble', {'x': '/a'})):
            with self.subTest(field=field, value=value):
                self.cfg['machines']['north'][field] = value
                with self.assertRaises(sf.ConfigError):
                    sf.load_config(self.cfg_file())
                del self.cfg['machines']['north'][field]
        self.cfg['machines']['north']['accounts'] = {'claude-anne': 'claudeAgent', 'neon': None}
        self.cfg['machines']['north']['noKitByDesign'] = True
        sf.load_config(self.cfg_file())
        self.cfg['machines']['local']['noKitByDesign'] = True
        with self.assertRaisesRegex(sf.ConfigError, 'noKitByDesign'):
            sf.load_config(self.cfg_file())

    def cfg_file(self):
        path = os.path.join(self.tmp, 'config.json')
        with open(path, 'w') as fh:
            json.dump(self.cfg, fh)
        return path


def red(head=HEAD, conclusion='failure'):
    return {'state': 'OPEN', 'headRefOid': head,
            'checks': [{'id': 3, 'status': 'completed', 'conclusion': conclusion}]}


def pending(head=HEAD):
    return {'state': 'OPEN', 'headRefOid': head, 'checks': [{'id': 4, 'status': 'in_progress', 'conclusion': None}]}


class FixRed(Base):
    """A PR that an item waits on (pr-green) whose CI check failed on its head, and nobody works on: one fix-red
    writer per head, on the waiting items' machines, above lenses; listed in status after maxRuns red heads."""

    def setUp(self):
        super().setUp()
        self.cfg['machines']['local'].update(maxAgents=10, maxWriters=4)
        self.cfg['machines']['north']['maxAgents'] = 0
        self.template = self.write('rules/fix-red.md', 'Fix the red CI of PR #{pr} at head {head} ({head7}, '
                                   '{check}: {conclusion}) in {repo}. Waiting on it: {waiting}. Runs so far: '
                                   '{runs}.\n')
        self.cfg['fixRed'] = {'brief': self.template, 'maxRuns': 2}
        self.item('l7', kind='lens', priority=3, machines=['local'], readyWhen={'type': 'pr-green', 'pr': 7})

    def queued_ids(self):
        return sorted(n[:-5] for n in os.listdir(self.q) if n.endswith('.json'))

    def cancelled_ids(self):
        d = os.path.join(self.tmp, 'cancelled')
        return sorted(n[:-5] for n in os.listdir(d)) if os.path.isdir(d) else []

    def started(self, iid):
        with open(os.path.join(self.q, 'started', iid + '.json')) as f:
            return json.load(f)

    def text(self, path):
        with open(path) as f:
            return f.read()

    def settle_all(self):
        for c in self.w.api.live:
            c['live'], c['status'] = False, 'completed'

    def status_text(self):
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        return out.getvalue()

    def test_a_red_pr_that_an_item_waits_for_gets_one_fix_red_writer(self):
        self.w.prs[7] = red()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d'])     # l7 still waits for green
        rec = self.started('fix-red-7-a1b2c3d')
        self.assertEqual(rec['ownerChoices']['type'], 'none')
        self.assertEqual((rec['kind'], rec['pr'], rec['priority']), ('writer', 7, 4))
        self.assertNotIn('machines', rec)          # placed by memory like any item: no machine list (#882 d)
        self.assertEqual(rec['readyWhen'], {'type': 'pr-red', 'pr': 7, 'head': HEAD})
        brief = self.text(rec['brief'])
        self.assertEqual(brief, f'Fix the red CI of PR #7 at head {HEAD} (a1b2c3d, fork-ci-result: failure) in '
                                'example/app. Waiting on it: l7. Runs so far: 0.\n')
        self.assertTrue(any('queued fix-red-7-a1b2c3d: PR #7 fork-ci-result failure on a1b2c3d' in l and 'l7' in l
                            for l in self.log_lines()))
        self.run_filler()
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 1)
        self.assertEqual(self.queued_ids(), ['l7'])

    def test_a_failure_of_a_cancelled_run_a_newer_run_replaced_is_not_red(self):
        # #2061: fork:merge-ready starts the full run and cancels the cheap one; its result job still fails
        self.w.prs[7] = red()
        self.w.prs[7]['checks'][0]['suite'] = 11
        self.w.prs[7]['workflowRuns'] = [{'id': 101, 'conclusion': None, 'suite': 12, 'workflow': 5},
                                         {'id': 100, 'conclusion': 'cancelled', 'suite': 11, 'workflow': 5}]
        self.run_filler()
        self.assertEqual((self.w.api.starts, self.queued_ids()), ([], ['l7']))

    def repair_says(self, code, out):
        self.cfg['repairs'] = {'gardener': '/usr/local/bin/gardener', 'project': 'app'}
        self.w.capacity[('/usr/local/bin/gardener', 'repair', 'ask', '--project', 'app', '--pr', '7', '--head', HEAD,
                         '--follower', 'fork-ci-result')] = (code, out)

    def test_a_red_pr_whose_failure_another_pr_fixes_gets_no_writer_until_that_hold_ends(self):
        self.w.prs[7] = red()
        self.repair_says(3, '{"verdict": "held", "why": "#5 fixes app > starts", "advice": []}')
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertIn('held: #5 fixes app > starts', self.status_text())
        self.assertEqual(sum('not queueing a fix-red writer' in x for x in self.log_lines()), 1)
        self.repair_says(0, '{"verdict": "go", "why": "", "advice": ["fixed by #5: bring the base branch in"]}')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d'])
        self.assertIn('- fixed by #5: bring the base branch in', self.text(self.started('fix-red-7-a1b2c3d')['brief']))

    def test_no_answer_from_the_repair_record_holds_nothing(self):
        self.w.prs[7] = red()
        self.repair_says(3, 'Traceback')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d'])

    def test_boolean_prs_are_ignored_in_queue_and_lens_watch(self):
        self.item('bad-pr', kind='lens', readyWhen={'type': 'pr-green', 'pr': True})
        self.write('queue/lens-watch/bad-pr.json', json.dumps({'pr': True, 'lenses': [{'lens': 'code'}]}))
        self.w.prs[1] = red()
        self.w.prs[7] = red()
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d'])
        self.assertFalse(any(call[:2] == ['pr', 'view'] and call[2] in ('1', 'True') for call in self.w.gh_calls))

    def test_nonfinite_lens_priorities_do_not_poison_a_fix_red_writer(self):
        self.item('bad-priority', kind='lens', priority=float('inf'))
        self.write('queue/lens-watch/pr7.json',
                   json.dumps({'pr': 7, 'priority': float('nan'), 'lenses': [{'lens': 'code'}]}))
        self.w.prs[7] = red()
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started('fix-red-7-a1b2c3d')['priority'], 4)

    def test_fix_red_does_not_inherit_an_invalid_parent(self):
        self.item('l7', kind='lens', priority=3, parentThreadId=' invalid ',
                  readyWhen={'type': 'pr-green', 'pr': 7})
        self.write('queue/lens-watch/pr7.json',
                   json.dumps({'pr': 7, 'parentThreadId': ' invalid ', 'lenses': [{'lens': 'code'}]}))
        self.w.prs[7] = red()
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d'])
        self.assertEqual(self.w.api.starts[0]['parentThreadId'], 'thread-orch')

    def test_pending_green_or_no_waiter_queues_nothing(self):
        self.w.prs[7] = pending()
        self.w.prs[8] = red()                    # red, but no item waits on it
        self.item('w8', readyWhen={'type': 'pr-merged', 'pr': 8})
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(self.queued_ids(), ['l7', 'w8'])
        self.w.prs[7] = green()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l7'])
        self.w.prs[7] = red(HEAD2)               # a head the waiting item is not pinned to
        self.item('l7b', kind='lens', readyWhen={'type': 'pr-green', 'pr': 7, 'head': HEAD})
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l7'])

    def test_a_queued_or_live_writer_on_the_pr_holds_it_back(self):
        self.w.prs[7] = red()
        self.item('w-fix-7')                     # a writer for the PR, ready now
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w-fix-7'])
        self.assertTrue(any('not queueing a fix-red writer for PR #7: queued w-fix-7 works on it' in l
                            for l in self.log_lines()))
        self.run_filler()                        # its task is live: still held back
        self.assertEqual(self.started_ids(), ['w-fix-7'])
        self.settle_all()
        self.w.api.live.append({'taskId': 'task-by-hand', 'status': 'running', 'live': True,
                                'title': 'Look at the CI of #7'})   # a child the orchestrator started itself
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w-fix-7'])
        self.assertTrue(any('live child "Look at the CI of #7" works on it' in l for l in self.log_lines()))
        self.settle_all()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d', 'w-fix-7'])

    def test_a_live_retried_writer_holds_fix_red_back(self):
        # Live retried writer identified only by id (w-fix-7.r2, no pr field or #7 in title/brief) holds fix-red back.
        self.w.prs[7] = red()
        brief = self.write('briefs/w-fix-7.md', 'Fix the bug.\n')
        self.write('queue/started/w-fix-7.r2.json', json.dumps({
            'id': 'w-fix-7.r2', 'retryOf': 'w-fix-7', 'title': 'Writer retry', 'kind': 'writer',
            'brief': brief, 'taskId': 't-retry', 'parentThreadId': 'thread-orch', 'machine': 'local',
        }))
        self.w.api.live.append({'taskId': 't-retry', 'status': 'running', 'live': True, 'title': 'Writer retry'})
        self.run_filler()
        self.assertNotIn(f'fix-red-7-{HEAD[:7]}', self.started_ids())
        self.assertNotIn(f'fix-red-7-{HEAD[:7]}', self.queued_ids())

    def test_inflight_retry_marker_blocks_fix_red_cancel(self):
        # In-flight retry marker (fix-red-7-<H7>.r2.json) prevents queue_fix_red from cancelling the queue file.
        iid = f'fix-red-7-{HEAD[:7]}'
        qpath = self.item(iid, pr=7, fixRed={'pr': 7, 'head': HEAD, 'for': ['l7']},
                          readyWhen={'type': 'pr-red', 'pr': 7, 'head': HEAD})
        self.write(f'queue/started/{iid}.json', json.dumps({
            'id': iid, 'kind': 'writer', 'taskId': 't-old', 'parentThreadId': 'thread-orch',
        }))
        self.w.api.live.append({'taskId': 't-old', 'status': 'failed', 'live': False})
        self.write(f'state/inflight/{iid}.r2.json', json.dumps({
            'item': {'id': iid + '.r2', 'retryOf': iid, 'kind': 'writer', 'title': 'Retry'},
            'machine': 'north', 'requestId': 'req-r2', 'parentThreadId': 'thread-orch', 'from': qpath,
        }))
        self.cfg['machines']['north']['environmentId'] = 'env-north'
        self.w.api.link_status = {'env-north': 'unreachable'}
        self.w.prs[7] = green()
        self.run_filler()
        self.assertTrue(os.path.exists(qpath))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'cancelled', iid + '.json')))

    def test_a_red_pr_of_another_repo_gets_its_own_fix_red_writer_never_confused_with_ours(self):
        self.cfg['machines']['north'].update(maxAgents=2, projects={'example/lib': 'project-lib'})
        self.cfg['parents'] = [{'id': 'thread-lib', 'name': 'lib', 'repo': 'example/lib', 'ciCheck': 'build'}]
        self.w.prs[7] = green()                                  # example/app#7: green
        lib = red()
        lib['checks'][0]['name'] = 'build'                       # example/lib's own check name
        self.w.repos['example/lib'] = {7: lib}                   # example/lib#7: red
        self.item('lib7', readyWhen={'type': 'pr-green', 'pr': 7}, repo='example/lib')
        self.item('w-fix-7')                                     # works on example/app#7, not on example/lib#7
        self.run_filler()
        iid = 'fix-red-example.lib-7-a1b2c3d'
        self.assertIn(iid, self.started_ids())
        rec = self.started(iid)
        self.assertEqual((rec['repo'], rec['pr'], rec['title']),
                         ('example/lib', 7, 'Fix the red CI of example/lib#7 (a1b2c3d)'))
        self.assertIn('a1b2c3d, build: failure) in example/lib.', self.text(rec['brief']))
        start = [b for b in self.w.api.starts if b['task']['title'] == rec['title']][0]
        self.assertEqual(start['task']['target']['projectId'], 'project-lib')
        self.assertNotIn('issue', start)                         # #7 of the parent's repo is another PR
        self.run_filler()
        self.run_filler()                                        # runs again: never a second one
        self.assertEqual([i for i in self.started_ids() if i.startswith('fix-red')], [iid])

    def test_a_writer_holds_back_only_the_fix_red_of_its_own_repo(self):
        self.cfg['machines']['north'].update(maxAgents=2, projects={'example/lib': 'project-lib'})
        self.w.prs[7] = red()
        self.w.repos['example/lib'] = {7: red()}
        self.item('lib7', readyWhen={'type': 'pr-green', 'pr': 7}, repo='example/lib')
        self.item('w-fix-7', repo='example/lib')                 # works on example/lib#7 only
        self.run_filler()
        self.assertIn('fix-red-7-a1b2c3d', self.started_ids())
        self.assertFalse(any(i.startswith('fix-red-example.lib') for i in self.queued_ids() + self.started_ids()))
        self.assertTrue(any('not queueing a fix-red writer for PR example/lib#7: queued w-fix-7 works on it' in l
                            for l in self.log_lines()))

    def test_a_live_child_named_owner_name_n_holds_back_only_that_repos_pr(self):
        self.cfg['machines']['north']['projects'] = {'example/app': 'project-app', 'example/lib': 'project-lib'}
        self.w.prs[7] = red()
        self.w.api.live.append({'taskId': 'task-lib', 'status': 'running', 'live': True,
                                'title': 'Fix the red CI of example/lib#7 (abc1234)'})   # not example/app#7
        self.run_filler()
        self.assertIn('fix-red-7-a1b2c3d', self.started_ids())

    def test_the_known_repositories_are_read_once_per_run_for_every_red_pr(self):
        self.item('l8', kind='lens', priority=3, machines=['local'], readyWhen={'type': 'pr-green', 'pr': 8})
        self.w.prs[7] = red()
        self.w.prs[8] = red()
        reads, busy = [], []
        read, ask = sf.Filler.read_known_repos, sf.Filler.fix_red_busy
        with patch.object(sf.Filler, 'read_known_repos', autospec=True,
                          side_effect=lambda f: reads.append(id(f)) or read(f)), \
                patch.object(sf.Filler, 'fix_red_busy', autospec=True,
                             side_effect=lambda f, *a: busy.append(id(f)) or ask(f, *a)):
            self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d', 'fix-red-8-a1b2c3d'])
        for f in set(busy):
            self.assertEqual(reads.count(f), 1, f'{busy.count(f)} red pull requests asked; read {reads.count(f)} times')
        self.assertGreater(len(busy), len(set(busy)), 'one run asked for one red pull request only')

    def test_only_a_known_other_repos_owner_name_n_is_another_repos(self):
        known = {'example/app', 'example/lib'}
        self.assertTrue(sf.title_names_pr('ci/lint#7 tidy', 7, 'example/app', known))     # ours, glued to a path
        self.assertTrue(sf.title_names_pr('fix x.example/app#7', 7, 'example/app', known))
        self.assertFalse(sf.title_names_pr('Fix example/lib#7', 7, 'example/app', known))
        self.assertTrue(sf.title_names_pr('example/lib#7 and #7', 7, 'example/app', known))

    def test_two_items_waiting_on_one_pr_get_one_writer_on_their_machines_above_every_lens(self):
        self.w.prs[7] = red()
        self.w.prs[8] = pending(HEAD2)
        self.cfg['fixRed']['priority'] = 2
        self.w.api.own = {'thread-reviews': []}            # the waiters' own parent gets the writer's result
        mine = {'parentThreadId': 'thread-reviews'}
        self.item('l7', kind='lens', priority=3, machines=['local'], readyWhen={'type': 'pr-green', 'pr': 7}, **mine)
        self.item('w7', priority=1, machines=['north', 'local'], pr=7, readyWhen={'type': 'pr-green', 'pr': 7},
                  **mine)
        self.write('queue/lens-watch/pr7.json', json.dumps(dict({'pr': 7, 'lenses': [{'lens': 'code'}], 'priority': 5,
                                                                 'machines': ['north']}, **mine)))
        self.item('l8', kind='lens', priority=9, readyWhen={'type': 'pr-green', 'pr': 8})
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d'])
        rec = self.started('fix-red-7-a1b2c3d')
        self.assertNotIn('machines', rec)        # goes wherever it fits, not only where its waiters may run
        self.assertEqual(rec['priority'], 10)                    # above every lens (l8: 9)
        self.assertIn('Waiting on it: l7, lens-watch/pr7.json, w7.', self.text(rec['brief']))
        self.assertEqual(len(self.w.api.starts), 1)
        self.assertEqual((rec['parentThreadId'], self.w.api.starts[0]['parentThreadId']), ('thread-reviews',) * 2)

    def test_one_per_head_a_new_head_gets_another_and_two_red_runs_are_listed_in_status(self):
        self.w.prs[7] = red()
        self.run_filler()
        self.settle_all()
        self.run_filler()                        # it ran, the head is still red: not again for this head
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d'])
        self.assertEqual(self.queued_ids(), ['l7'])
        self.assertIn('fix-red: PR #7 red on a1b2c3d: fix-red-7-a1b2c3d ran on this head and it is still red',
                      self.status_text())
        self.w.prs[7] = red(HEAD2)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d', 'fix-red-7-bbbbbbb'])
        self.assertIn('Runs so far: 1.', self.text(self.started('fix-red-7-bbbbbbb')['brief']))
        self.assertNotIn('fix-red: PR #7', self.status_text())
        self.settle_all()
        self.w.prs[7] = red(HEAD3)
        self.run_filler()
        lines = self.log_lines()
        self.run_filler()
        self.assertEqual(self.log_lines(), lines)        # said once
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d', 'fix-red-7-bbbbbbb'])
        self.assertEqual(self.queued_ids(), ['l7'])
        self.assertTrue(any('not queueing a fix-red writer for PR #7' in l and '2 fix-red runs' in l for l in lines))
        self.assertIn('fix-red: PR #7 red on ccccccc: 2 fix-red runs on red heads already (fix-red-7-a1b2c3d, '
                      'fix-red-7-bbbbbbb); not queued again: look at it by hand', self.status_text())
        self.w.prs[7] = pending('d' * 40)                # fixed by hand: no news until that head is red too
        self.run_filler()
        self.assertEqual(len(self.w.api.notified), 1)
        self.w.prs[7] = red('d' * 40)
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.w.api.notified, [
            ('thread-orch', f'fix-red-max:7:2:{h}', f'[slot filler] PR #7: fork-ci-result failed on {h} after 2 '
             'fix-red runs (the most, fixRed.maxRuns), so no other is queued. Look at it by hand.')
            for h in ('ccccccc', 'ddddddd')])

    def test_a_rerun_keeps_it_waiting_and_green_or_a_new_head_or_a_closed_pr_cancels_it(self):
        self.cfg['machines']['local']['maxWriters'] = 0      # nothing starts: the item stays queued
        self.w.prs[7] = red()
        self.run_filler()
        self.assertEqual(self.queued_ids(), ['fix-red-7-a1b2c3d', 'l7'])
        self.w.prs[7] = pending()                            # a rerun of the check
        self.run_filler()
        self.assertEqual(self.queued_ids(), ['fix-red-7-a1b2c3d', 'l7'])
        self.assertTrue(any('waiting fix-red-7-a1b2c3d: PR #7 fork-ci-result not failed on a1b2c3d' in l
                            for l in self.log_lines()))
        self.w.prs[7] = red(HEAD2)
        self.run_filler()
        self.assertEqual(self.queued_ids(), ['fix-red-7-bbbbbbb', 'l7'])
        self.assertEqual(self.cancelled_ids(), ['fix-red-7-a1b2c3d'])
        self.assertTrue(any('cancelled fix-red-7-a1b2c3d: PR #7 head moved to bbbbbbb' in l
                            for l in self.log_lines()))
        self.w.prs[7] = green(HEAD2)
        self.cfg['machines']['local']['maxWriters'] = 4
        self.run_filler()
        self.assertEqual(self.cancelled_ids(), ['fix-red-7-a1b2c3d', 'fix-red-7-bbbbbbb'])
        self.assertEqual(self.started_ids(), ['l7'])
        self.w.prs[9] = red()
        self.item('l9', kind='lens', readyWhen={'type': 'pr-green', 'pr': 9})
        self.cfg['machines']['local']['maxWriters'] = 0
        self.run_filler()
        self.assertIn('fix-red-9-a1b2c3d', self.queued_ids())
        self.w.prs[9]['state'] = 'CLOSED'
        self.run_filler()
        self.assertNotIn('fix-red-9-a1b2c3d', self.queued_ids())
        self.assertIn('fix-red-9-a1b2c3d', self.cancelled_ids())

    def test_a_start_in_flight_or_unreadable_github_is_never_cancelled(self):
        self.cfg['machines']['local']['maxWriters'] = 0
        self.w.prs[7] = red()
        self.run_filler()
        os.makedirs(os.path.join(self.state, 'inflight'), exist_ok=True)
        with open(os.path.join(self.state, 'inflight', 'fix-red-7-a1b2c3d.json'), 'w') as f:
            json.dump({'requestId': 'r1', 'machine': 'local', 'parentThreadId': 'thread-orch',
                       'item': {'id': 'fix-red-7-a1b2c3d', 'title': 't', 'kind': 'writer',
                                'brief': self.template}}, f)
        self.w.prs[7] = green()
        self.w.api.refuse_next = [('orchestration_error', 'the machine stopped answering')]
        self.run_filler()
        self.assertIn('fix-red-7-a1b2c3d', self.queued_ids())   # being started: left alone
        os.remove(os.path.join(self.state, 'inflight', 'fix-red-7-a1b2c3d.json'))
        self.w.gh_down = True
        self.run_filler()
        self.assertIn('fix-red-7-a1b2c3d', self.queued_ids())   # GitHub unreadable: nothing is known

    def test_old_missing_and_half_written_state(self):
        self.w.prs[7] = red()
        del self.cfg['fixRed']                                   # an old config: off
        self.run_filler()
        self.assertEqual((self.started_ids(), self.queued_ids()), ([], ['l7']))
        self.cfg['fixRed'] = {'brief': os.path.join(self.tmp, 'rules', 'gone.md')}
        self.run_filler()
        self.run_filler()
        self.assertEqual(sum('fixRed.brief' in l and 'missing' in l for l in self.log_lines()), 1)
        self.assertEqual(self.started_ids(), [])
        self.cfg['fixRed'] = {'brief': self.template}
        self.write('queue/broken.json', '{')                     # a broken queue file is skipped, not fatal
        self.write('queue/briefs/fix-red-7-a1b2c3d.md', 'half')  # a stop after the brief, before the item
        os.makedirs(os.path.join(self.q, 'started'), exist_ok=True)
        with open(os.path.join(self.q, 'started', 'old-1.json'), 'w') as f:   # an old record: no kind
            json.dump({'id': 'old-1', 'title': 'Fix #7 by hand', 'taskId': 'task-old'}, f)
        self.w.api.live.append({'taskId': 'task-old', 'status': 'running', 'live': True})
        self.run_filler()
        self.assertEqual(self.started_ids(), ['old-1'])
        self.assertTrue(any('started old-1 works on it' in l for l in self.log_lines()))
        self.settle_all()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d', 'old-1'])
        self.assertTrue(self.text(self.started('fix-red-7-a1b2c3d')['brief']).startswith('Fix the red CI'))
        self.cfg['fixRed']['enabled'] = False
        self.w.prs[7] = red(HEAD2)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d', 'old-1'])

    def cancelled(self, iid):
        with open(os.path.join(self.tmp, 'cancelled', iid + '.json')) as f:
            return json.load(f)

    def test_a_fix_red_deleted_or_cancelled_by_hand_stays_dropped_for_that_head(self):
        self.cfg['machines']['local']['maxAgents'] = 0       # nothing starts: the items stay queued
        self.w.prs[7] = red()
        self.run_filler()
        os.remove(os.path.join(self.q, 'fix-red-7-a1b2c3d.json'))   # deleted by hand
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.queued_ids(), ['l7'])
        self.assertEqual(self.cancelled_ids(), ['fix-red-7-a1b2c3d'])   # recorded as dropped by hand
        self.assertNotIn('cancelled', self.cancelled('fix-red-7-a1b2c3d'))
        self.assertEqual(sum('not queueing a fix-red writer for PR #7: fix-red-7-a1b2c3d was dropped by hand' in l
                             for l in self.log_lines()), 1)
        self.assertIn('fix-red: PR #7 red on a1b2c3d: fix-red-7-a1b2c3d was dropped by hand', self.status_text())
        self.w.prs[7] = red(HEAD2)                           # a new head gets one again
        self.run_filler()
        self.assertEqual(self.queued_ids(), ['fix-red-7-bbbbbbb', 'l7'])
        os.replace(os.path.join(self.q, 'fix-red-7-bbbbbbb.json'),     # moved to cancelled/ by hand
                   os.path.join(self.tmp, 'cancelled', 'fix-red-7-bbbbbbb.json'))
        self.run_filler()
        self.assertEqual(self.queued_ids(), ['l7'])
        self.assertNotIn('cancelled', self.cancelled('fix-red-7-bbbbbbb'))
        self.w.prs[7] = red(HEAD3)
        self.run_filler()
        self.assertEqual(self.queued_ids(), ['fix-red-7-ccccccc', 'l7'])
        self.assertNotIn('fix-red: PR #7', self.status_text())
        self.w.prs[7] = green(HEAD3)                         # our own cancel is marked as ours ...
        self.run_filler()
        self.assertEqual(self.cancelled('fix-red-7-ccccccc')['cancelled']['by'], 'slot-filler')
        self.w.prs[7] = red(HEAD3)                           # ... so a rerun that fails again queues it again
        self.run_filler()
        self.assertEqual(self.queued_ids(), ['fix-red-7-ccccccc', 'l7'])

    def test_a_stop_during_our_cancel_and_old_unmarked_cancelled_files(self):
        self.cfg['machines']['local']['maxAgents'] = 0
        self.w.prs[7] = red()
        self.run_filler()
        with open(os.path.join(self.q, 'fix-red-7-a1b2c3d.json')) as f:
            it = json.load(f)
        os.makedirs(os.path.join(self.tmp, 'cancelled'))
        with open(os.path.join(self.tmp, 'cancelled', 'fix-red-7-a1b2c3d.json'), 'w') as f:
            json.dump(dict(it, cancelled={'by': 'slot-filler', 'why': 'green'}), f)   # a stop: marked copy written,
        self.w.prs[7] = green()                                                     # queue file not yet removed
        self.run_filler()
        self.assertEqual((self.queued_ids(), self.cancelled_ids()), (['l7'], ['fix-red-7-a1b2c3d']))
        self.w.prs[7] = red()
        self.run_filler()
        self.assertEqual(self.queued_ids(), ['fix-red-7-a1b2c3d', 'l7'])   # ours: not a drop
        self.w.prs[8] = red()                                 # a cancelled file from before the marker: a drop
        self.item('l8', kind='lens', readyWhen={'type': 'pr-green', 'pr': 8})
        with open(os.path.join(self.tmp, 'cancelled', 'fix-red-8-a1b2c3d.json'), 'w') as f:
            json.dump({'id': 'fix-red-8-a1b2c3d', 'fixRed': {'pr': 8, 'head': HEAD}}, f)
        self.run_filler()
        self.assertNotIn('fix-red-8-a1b2c3d', self.queued_ids())

    def test_a_hand_started_child_named_pr_n_or_pull_n_holds_it_back(self):
        self.w.prs[7] = red()
        for title in ('PR 7: fix CI', 'Look at example/app/pull/7'):
            self.w.api.live.append({'taskId': 'task-by-hand', 'status': 'running', 'live': True, 'title': title})
            self.run_filler()
            self.assertEqual(self.started_ids(), [])
            self.assertTrue(any(f'live child "{title}" works on it' in l for l in self.log_lines()))
            self.settle_all()
        self.w.api.live.append({'taskId': 'task-other', 'status': 'running', 'live': True, 'title': 'PR 70: x'})
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d'])

    def test_a_fix_red_writer_carries_no_machine_list_even_when_its_waiters_name_one(self):
        os.remove(os.path.join(self.q, 'l7.json'))
        self.write('queue/lens-watch/pr7.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'code'}],
                                                            'machines': ['north']}))
        self.w.prs[7] = red()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d'])
        self.assertNotIn('machines', self.started('fix-red-7-a1b2c3d'))
        self.assertFalse(any('not queueing a fix-red writer' in l for l in self.log_lines()))

    def test_a_fix_red_writer_for_a_workflow_change_needs_a_machine_that_can_push_workflows(self):
        os.remove(os.path.join(self.q, 'l7.json'))
        self.write('queue/lens-watch/pr7.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'code'}]}))
        self.w.prs[7] = dict(red(), files=['.github/workflows/ci.yml'])
        self.run_filler()
        self.assertEqual(self.started_ids(), [])          # neither token here can push a workflow change
        with open(os.path.join(self.q, 'fix-red-7-a1b2c3d.json')) as f:
            self.assertEqual(json.load(f)['needs'], ['workflowPush'])
        self.w.token_scopes = ['repo', 'workflow']
        self.w.now = lambda: NOW + datetime.timedelta(hours=7)
        self.meter('claudeAgent', 40, age_min=-415)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d'])

    def test_a_fix_red_writer_whose_pr_files_cannot_be_read_needs_workflow_push(self):
        os.remove(os.path.join(self.q, 'l7.json'))
        self.write('queue/lens-watch/pr7.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'code'}]}))
        self.w.prs[7] = red()
        self.w.files_down = True                          # unknown files: it may touch .github/workflows/
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        with open(os.path.join(self.q, 'fix-red-7-a1b2c3d.json')) as f:
            self.assertEqual(json.load(f)['needs'], ['workflowPush'])

    def test_a_guessed_workflow_push_need_is_asked_again_and_dropped_once_gh_reads_the_files(self):
        os.remove(os.path.join(self.q, 'l7.json'))
        self.write('queue/lens-watch/pr7.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'code'}]}))
        self.w.prs[7] = red()
        self.w.files_down = True                          # gh fails while the item is written: a guess
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        path = os.path.join(self.q, 'fix-red-7-a1b2c3d.json')
        with open(path) as f:
            self.assertTrue(json.load(f)['needsUnsure'])
        self.run_filler()                                 # gh still fails: the guess stands
        self.assertEqual(self.started_ids(), [])
        self.w.files_down = False                         # gh reads the files now: no workflow change
        self.run_filler()
        self.assertEqual(self.started_ids(), ['fix-red-7-a1b2c3d'])
        rec = self.started('fix-red-7-a1b2c3d')
        self.assertNotIn('needs', rec)
        self.assertNotIn('needsUnsure', rec)

    def test_a_guessed_workflow_push_need_that_gh_confirms_is_kept_for_good(self):
        os.remove(os.path.join(self.q, 'l7.json'))
        self.write('queue/lens-watch/pr7.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'code'}]}))
        self.w.prs[7] = dict(red(), files=['.github/workflows/ci.yml'])
        self.w.files_down = True
        self.run_filler()
        self.w.files_down = False
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        with open(os.path.join(self.q, 'fix-red-7-a1b2c3d.json')) as f:
            d = json.load(f)
        self.assertEqual(d['needs'], ['workflowPush'])
        self.assertNotIn('needsUnsure', d)                # gh said so: not asked again
        asked = sum('files' in a for a in self.w.gh_calls)
        self.run_filler()
        self.assertEqual(sum('files' in a for a in self.w.gh_calls), asked)

    def test_the_ready_when_refusal_names_pr_red(self):
        self.item('bad', readyWhen={'type': 'pr-red'})
        self.run_filler()
        self.assertTrue(any('refused bad.json' in l and '"pr-red"' in l for l in self.log_lines()))


MUTATIONS = {
    'dispatch: a lens never starts on a merged or closed pull request': (
        "            if p['state'] != 'OPEN':\n                state = str(p['state']).lower()",
        "            if False:\n                state = str(p['state']).lower()",
        'DispatchCheck.test_a_lens_on_a_merged_or_closed_pull_request_never_starts'),
    'dispatch: a lens waits while the body issue check fails': (
        "and newest.get('conclusion') not in CHECK_PASSED:",
        "and newest.get('conclusion') == 'never':",
        'DispatchCheck.test_a_lens_waits_while_the_body_issue_check_fails_on_the_head'),
    'dispatch: the round cap': (
        'and not isinstance(rnd, bool) and rnd > cap:', 'and not isinstance(rnd, bool) and rnd > cap + 9:',
        'DispatchCheck.test_a_lens_or_writer_past_the_round_cap_never_starts'),
    'dispatch: no label before the gate head check passed': (
        "for name in (dc['issueCheck'], dc['headCheck']):", 'for name in ():',
        'Autostep.test_no_label_until_the_gate_head_check_passed_on_the_head'),
    'dispatch: no head check is waited for unless the config names one': (
        "'headCheck': None, 'roundCap': None}", "'headCheck': 'head_check', 'roundCap': None}",
        'Autostep.test_a_clean_lens_on_a_green_mergeable_head_adds_the_ready_label_once'),
    'dispatch: no issue check or round cap unless the config names one': (
        "{'issueCheck': None, 'headCheck'", "{'issueCheck': 'Issues named', 'headCheck'",
        'DispatchCheck.test_no_check_name_or_round_cap_of_one_project_applies_to_another'),
    'dispatch: a repository\'s own entry wins': (
        '            out.update(v)', '            pass',
        'DispatchCheck.test_a_lens_or_writer_past_the_round_cap_never_starts'),
    'dispatch: a check passed as GitHub counts it lets the label on': (
        "            if newest.get('conclusion') not in CHECK_PASSED:", "            if newest.get('conclusion') != 'success':",
        'Autostep.test_a_check_that_passed_as_github_counts_it_lets_the_label_on'),
    'dispatch: a check with no run is told, never only logged': (
        "the label goes on by itself once the check passes or is off'), True",
        "the label goes on by itself once the check passes or is off'), False",
        'Autostep.test_a_label_waiting_for_a_check_nobody_posts_is_told_once_then_goes_on'),
    'dispatch: lens-watch maxRounds wins over the round cap': (
        "if 'maxRounds' not in lw:", 'if True:',
        'Lenses.test_an_entrys_own_max_rounds_wins_over_the_round_cap'),
    'dispatch: a lens starts with its role profile': (
        "task['narrowMcpProfile'] = profile", 'pass',
        'DispatchCheck.test_a_lens_starts_with_its_role_profile_and_is_told_not_to_run_tests'),
    'run cap: the longest hold ends': (
        "if self.overdue(it['id']) and not self.past_cap_lately():", "if False:",
        'Caps.test_a_writer_held_for_the_longest_hold_starts_anyway_one_every_5_minutes_the_oldest_first'),
    'run cap: one writer every 5 minutes goes past it': (
        "if self.overdue(it['id']) and not self.past_cap_lately():", "if self.overdue(it['id']):",
        'Caps.test_a_writer_held_for_the_longest_hold_starts_anyway_one_every_5_minutes_the_oldest_first'),
    'run cap: the writer held longest goes first': (
        "if self.overdue(x[0]['id']) else (1, 0)", "if False else (1, 0)",
        'Caps.test_the_writer_held_longest_goes_before_a_higher_priority'),
    'run cap: a failed count still lets the longest held through, one at a time': (
        "        if self.overdue(it['id']) and not self.past_cap_lately():\n            return None\n"
        "        if isinstance(room, str):\n            return f'the run cap holds writer starts: {repo}: {room}'\n",
        "        if isinstance(room, str):\n            return f'the run cap holds writer starts: {repo}: {room}'\n"
        "        if self.overdue(it['id']) and not self.past_cap_lately():\n            return None\n",
        'Caps.test_a_failed_count_holds_writers_but_the_longest_held_still_goes'),
    'run cap: one past a failed count every 5 minutes': (
        "        elif isinstance(room, str) and self.overdue(it['id']):\n            self.past_cap = ",
        "        elif isinstance(room, str) and self.overdue(it['id']):\n            _ = ",
        'Caps.test_a_failed_count_holds_writers_but_the_longest_held_still_goes'),
    'run cap: room ends a hold': (
        "            self.holds.pop(it['id'], None)\n", "",
        'Caps.test_a_hold_ends_when_there_is_room_or_the_item_is_gone'),
    'run cap: a writer started in the last 10 minutes takes room': (
        "- begun * cap['hostedJobsPerWriter'], recent", "- 0, recent",
        'Caps.test_the_run_cap_counts_the_writers_started_in_the_last_10_minutes'),
    'run cap: a writer held by a failed count is no work for the idle alarm': (
        "if why and isinstance(self.run_rooms[self.item_repo(it)], str) else [])", "if False else [])",
        'IdleAlarm.test_the_alarm_says_that_a_failed_run_count_holds_the_ready_writers'),
    'waitsFor: every listed PR merged before a start': (
        "                return f'waitsFor: {why}'\n", "                pass\n",
        'WaitsFor.test_a_pr_merged_dependency_blocks_until_every_pr_merged'),
    'waitsFor: free text is refused': (
        "        why = waits_for_problem(it)\n        if why:\n            return None, why\n", "",
        'WaitsFor.test_a_free_text_or_unread_dependency_is_refused_not_started'),
    'repos: one PR number in two repos is two PRs': (
        'key = (repo.lower(), n)', 'key = n', 'OtherRepos.test_one_pr_number_in_two_repos_is_two_prs'),
    'repos: a machine without the project of the repo is skipped': (
        "        _, why = self.project_on(name, it)\n        if why:\n            return why\n", "",
        'OtherRepos.test_a_linked_machine_without_the_repos_project_is_skipped_never_another_project'),
    'repos: the pacing gate gets only numbers of the parent repo': (
        ' and same_repo(self.item_repo(it), self.parent_repo(parent))', '',
        'OtherRepos.test_the_pacing_gate_gets_no_pr_number_of_another_repo'),
    'repos: an old linked machine sends no project only for its parent\'s repo': (
        "if config_repo and 'projects' not in m and same_repo(repo, own):", "if config_repo and 'projects' not in m:",
        'OtherRepos.test_an_old_linked_machine_sends_no_project_only_for_an_item_of_its_parents_repo'),
    'repos: the server\'s machine sends its projectId only for the config\'s repo': (
        "(m.get('projectId') if config_repo else None)", "m.get('projectId')",
        'OtherRepos.test_the_servers_machine_sends_its_project_id_only_for_the_configs_repo'),
    'repos: a child named owner/name#n holds back only that repo\'s fix-red': (
        "title_names_pr(title, n, repo, known):", "title_names_pr(title, n):",
        'FixRed.test_a_live_child_named_owner_name_n_holds_back_only_that_repos_pr'),
    'repos: a child named owner/name#n holds back only that repo\'s step': (
        "PR_REF_RE.findall(without_other_repos(it.get('title'), repo, known))",
        "PR_REF_RE.findall(str(it.get('title') or ''))",
        'Autostep.test_hand_work_of_another_repository_holds_no_step'),
    'autostep: an item reads its pull request in autostep\'s repository': (
        "return self.item_repo(it) if it.get('repo') else (self.autostep_cfg()[0] or {}).get('repository')",
        "return None", 'Autostep.test_an_item_reads_its_pull_request_again_in_autosteps_repository'),
    'autostep: an item it wrote carries autostep\'s repository as its repo': (
        "it['repo'] = a['repository']", "pass", 'Autostep.test_items_of_another_repository_carry_it_as_their_repo'),
    'autostep: an item reads its own repo when autostep is off': (
        "return self.item_repo(it) if it.get('repo') else (self.autostep_cfg()[0] or {}).get('repository')",
        "return (self.autostep_cfg()[0] or {}).get('repository')",
        'Autostep.test_an_item_of_another_repository_reads_it_after_autostep_is_turned_off'),
    'repos: the known repositories are read once per run': (
        '        if self.known_repos_cache is None:\n', '        if True:\n',
        'FixRed.test_the_known_repositories_are_read_once_per_run_for_every_red_pr'),
    'autostep: an in-thread machine that refuses an item by its parent says so': (
        '        self.warn_in_thread(queue + backlog)\n', '',
        'Autostep.test_an_item_of_another_repository_an_in_thread_machine_refuses_by_its_parent_says_so_once'),
    'autostep: the in-thread line is read whatever holds the machine': (
        "            if not self.cfg['machines'][name].get('environmentId'):\n",
        "            if not self.cfg['machines'][name].get('environmentId') and name not in self.offline:\n",
        'Autostep.test_the_in_thread_line_lasts_through_a_sweep_the_machine_is_offline'),
    'autostep: no in-thread line when a linked machine has a project for the repository': (
        "        if any(self.cfg['machines'][n].get('environmentId') and not self.project_on(n, it)[1] for n in allowed):\n",
        '        if False:\n',
        'Autostep.test_an_item_of_another_repository_a_linked_machine_takes_says_nothing_of_the_in_thread_one'),
    'autostep: a malformed item is skipped by the in-thread check, the sweep goes on': (
        '            except Exception as e:  # noqa: BLE001 - a malformed item: skipped, the sweep goes on\n',
        '            except OSError as e:\n',
        'Autostep.test_a_malformed_item_is_skipped_by_the_in_thread_check_with_a_line_and_the_rest_are_read'),
    'repos: only a known other repo\'s owner/name#n is dropped': (
        "' ' if m.group(1).lower() in other else m.group(0)", "m.group(0) if same_repo(m.group(1), repo) else ' '",
        'FixRed.test_only_a_known_other_repos_owner_name_n_is_another_repos'),
    'repos: a writer holds back only the fix-red of its own repo': (
        "if self.item_repo(it) != repo or it.get('kind') == 'lens' or (", "if it.get('kind') == 'lens' or (",
        'FixRed.test_a_red_pr_of_another_repo_gets_its_own_fix_red_writer_never_confused_with_ours'),
    'memory: no count cap without maxAgents': (
        "if 'maxAgents' in m and c['agents'] >= int(m['maxAgents']):", "if c['agents'] >= int(m.get('maxAgents', 0)):",
        'Memory.test_no_count_cap_without_max_agents'),
    'memory: the most room first': (
        "                ranked.sort(key=lambda x: (-x[0], x[1]))\n", "                pass\n",
        'Memory.test_fills_until_nothing_fits_on_the_machine_with_the_most_room_rereading_after_each_start'),
    'memory: pending starts count': (
        "left = int(r['availableMb']) - pend - cost - floor", "left = int(r['availableMb']) - cost - floor",
        'Memory.test_a_reservation_counts_until_it_settles_and_a_crash_left_one_expires'),
    'memory: this machine is read again after a start here': (
        "                self.readings.pop(n, None)\n", "                pass\n",
        'Memory.test_fills_until_nothing_fits_on_the_machine_with_the_most_room_rereading_after_each_start'),
    'windows: only a fresh reading passes': (
        "            return self.stale_reading(name, r)\n", "            return None\n",
        'Memory.test_a_windows_machine_without_a_fresh_memory_reading_takes_nothing_that_needs_memory'),
    'windows: a reading with no memory is no older T3': (
        "a.get('noMemory') is True and a.get('capacityTier') is None", "a.get('noMemory') is True",
        'Memory.test_a_windows_machine_without_a_fresh_memory_reading_takes_nothing_that_needs_memory'),
    'memory: a reservation expires': (
        "age is not None and age < settle", "age is not None",
        'Memory.test_a_reservation_counts_until_it_settles_and_a_crash_left_one_expires'),
    'memory: a start cut off before its record still counts': (
        "isinstance(intent.get('item'), dict) and young(intent.get('at'))):", "False):",
        'Memory.test_a_start_with_no_clear_answer_counts_as_pending_on_its_machine'),
    'memory: a live start counts until its task ends': (
        "if (age is not None and age < settle) or live(rec):", "if age is not None and age < settle:",
        'Memory.test_a_live_writer_past_settle_still_reserves_its_cost_until_its_task_ends'),
    'memory: only settled starts are left to the kit': (
        "at is not None and taken - at >= settle", "True",
        'Memory.test_local_gate_covers_only_settled_children_of_any_provider'),
    'memory: a kept reading is only for a short time': (
        "if rec is None or not 0 <= self.reading_age(rec) <= READING_MAX_AGE_S or self.stale_reading(name, rec['reading']):",
        "if rec is None:",
        'Memory.test_a_slow_machine_is_placed_by_its_last_good_reading_only_while_that_is_fresh'),
    'memory: a kept reading does not hold what started just before it': (
        "taken = min(taken, r['sampledAt'] / 1000)", "pass",
        'Memory.test_a_kept_reading_does_not_yet_hold_a_child_that_started_just_before_it'),
    'memory: a slow machine is asked again later in the pass': (
        "if light and not self.ask_later(name):", "if light:",
        'Memory.test_a_slow_answer_is_asked_again_at_once_and_later_in_the_pass'),
    'memory: an item that starts elsewhere keeps none here': (
        "                self.drop_bars(it)\n                got = self.start(it, name, account,",
        "                got = self.start(it, name, account,",
        'Memory.test_an_item_that_starts_elsewhere_keeps_no_memory_here'),
    'a machine short of CPU comes last': (
        "            ranked.sort(key=lambda x: self.cpu_busy(x[2]))", "            pass",
        'Memory.test_work_goes_first_to_a_machine_with_cpu_left'),
    'memory: only a local kit of tier full covers settled children': (
        "r.get('kitTier') == 'full' and cap.get", "cap.get",
        'Memory.test_local_gate_covers_only_settled_children_of_any_provider'),
    'memory: one shared allowance without a linked gate': (
        "shared = max(shared, cost)", "shared += cost",
        'Memory.test_linked_children_share_one_allowance_only_while_the_reading_is_fresh'),
    'memory: an older linked T3 with no memory is placed by its count': (
        "elif a.get('noMemory') is True and a.get('capacityTier') is None:", "elif False:",
        'Memory.test_an_older_linked_t3_that_reports_no_memory_is_placed_by_its_count'),
    'workflowPush: unknown pull request files need it': (
        "        if t is not False:\n            it['needs'] = ['workflowPush']\n",
        "        if t:\n            it['needs'] = ['workflowPush']\n",
        'FixRed.test_a_fix_red_writer_whose_pr_files_cannot_be_read_needs_workflow_push'),
    'workflowPush: a guessed need is asked again': (
        "        self.settle_workflow_push(it)\n", "",
        'FixRed.test_a_guessed_workflow_push_need_is_asked_again_and_dropped_once_gh_reads_the_files'),
    'workflowPush: a confirmed guess is no longer asked': (
        "            d.pop('needsUnsure', None)\n", "",
        'FixRed.test_a_guessed_workflow_push_need_that_gh_confirms_is_kept_for_good'),
    'memory: this machine\'s pressure is the capacity rule\'s level': (
        "'pressure': pressure, 'kitTier': tier}", "'pressure': 'none', 'kitTier': tier}",
        'Memory.test_this_machine_is_read_from_meminfo_and_the_capacity_rules_level'),
    'memory: the level is the agent group\'s': (
        "[path, 'facts', '--kind', HEAVY_KINDS['writer']]", "[path, 'facts']",
        'Memory.test_this_machines_level_is_the_agent_groups_not_a_jobs'),
    'memory: a kit that could not answer gives no level': (
        "    if r.returncode not in (0, 75):\n        return None, None\n", "",
        'Memory.test_this_machine_is_read_from_meminfo_and_the_capacity_rules_level'),
    'memory: no level from the kit reads this machine\'s PSI': (
        "        r['pressure'] = psi_level(psi)\n", "        pass\n",
        'Memory.test_a_kit_without_a_level_and_machine_pressure_starts_nothing_here'),
    'memory: PSI some at the rule\'s limit is elevated': (
        "some >= PSI_ELEVATED_SOME or", "some > 100 or",
        'Memory.test_this_machines_psi_is_read_by_the_capacity_rules_own_psi_limits'),
    'memory: a linked machine\'s none is not calm': (
        "        if self.cfg['machines'][name].get('environmentId'):\n            return True\n", "",
        'Memory.test_a_linked_machines_pressure_none_never_passes_low_swap_as_calm'),
    'memory: level= decides on a linked machine too': (
        "        if level is not None:\n            return level != 'ok'\n"
        "        if self.cfg['machines'][name].get('environmentId'):\n            return True\n",
        "        if self.cfg['machines'][name].get('environmentId'):\n            return True\n"
        "        if level is not None:\n            return level != 'ok'\n",
        'Memory.test_a_linked_machines_pressure_none_never_passes_low_swap_as_calm'),
    'memory: level= decides a free rule\'s swap': (
        "            return level != 'ok'\n", "            return True\n",
        'ItemCapacity.test_a_free_rule_counts_low_swap_by_the_capacity_rules_level'),
    'gate: a linked machine whose capacity gate cannot pass takes no writer': (
        "        if tier is None or tier in GATE_TIERS:\n", "        if True:\n",
        'Memory.test_a_writer_or_capacity_item_goes_only_where_the_machines_own_capacity_gate_can_pass'),
    'memory: a machine without swap never holds on swap': (
        "if isinstance(r, dict) and whole_mb(r.get('swapTotalMb')) == 0:", "if False:",
        'ItemCapacity.test_a_free_rule_counts_low_swap_by_the_capacity_rules_level'),
    'memory: pressure brakes': (
        "if r.get('pressure') in ('elevated', 'severe'):", "if False:",
        'Memory.test_memory_pressure_and_low_swap_brake_a_machine'),
    'memory: low swap brakes': (
        "and sf < min(floor, st // 2)):", "and sf < 0):", 'Memory.test_memory_pressure_and_low_swap_brake_a_machine'),
    'memory: low swap counts only with pressure': (
        "return not (isinstance(r, dict) and r.get('pressure') == 'none')", "return True",
        'Memory.test_low_swap_without_memory_pressure_starts'),
    'memory: a failed linked reading is skipped': (
        "elif a.get('error') or whole_mb(a.get('availableMb')) is None:", "elif False:",
        'Memory.test_a_linked_machine_whose_reading_fails_is_skipped_for_the_pass'),
    'memory: an older T3 places only a capped machine': (
        "return None, None if self.capped(name) else (", "return None, None if True else (",
        'Memory.test_an_older_t3_without_the_memory_route_waits_unless_it_keeps_a_count'),
    'memory: a learned cost only raises the fallback cost': (
        'base = max(learned or 0,', 'base = (lambda a, b: a or b)(learned,',
        'Memory.test_a_learned_cost_below_the_cold_one_never_lowers_it'),
    'memory: a config cost is a floor under the learned one': (
        'base = max(learned or 0,', 'base = (lambda a, b: a or b)(learned,',
        'Memory.test_a_config_cost_is_a_floor_a_learned_one_only_raises_it'),
    'memory: the kit is read once per run': (
        '        if self._learned is None:\n            self._learned = read_learned_costs()\n        return self._learned',
        '        return read_learned_costs()', 'Memory.test_the_kit_is_read_once_per_run_however_many_passes'),
    'memory: a deeply nested kit answer falls back': (
        'AttributeError, RecursionError)', 'AttributeError)',
        'Memory.test_a_broken_kit_answer_falls_back_to_the_cold_cost'),
    'memory: a non-integer kit cost falls back': (
        'if type(mb) is int and mb > 0:', 'if mb:',
        'Memory.test_a_cost_that_is_not_a_whole_number_above_0_falls_back_to_the_cold_cost'),
    'workflowPush: only a token with the workflow scope': (
        "can, how = 'workflow' in scopes, 'token scopes'", "can, how = True, 'token scopes'",
        'Memory.test_a_workflow_writer_goes_only_where_the_token_can_push_workflows'),
    'workflowPush: scopes are kept, not asked every pass': (
        "ttl = CAPS_TTL_S if c.get('canPushWorkflows') in (True, False) else CAPS_RETRY_S", "ttl = 0",
        'Memory.test_a_workflow_writer_goes_only_where_the_token_can_push_workflows'),
    'recovery: a writer on another machine gets the push-safety text': (
        "                prompt += writer_safety(it['id'])\n", "                pass\n",
        'Memory.test_a_writer_on_another_machine_is_told_to_push_early_and_how_to_save_refused_work'),
    'recovery: a refused machine takes no workflow item while its token is the same': (
        "and c.get('refusedToken') == tok):", "and False):",
        'Memory.test_a_recovery_branch_tells_the_parent_once_and_keeps_workflow_items_off_that_machine'),
    'recovery: a branch tip marks its machine refused once': (
        "            if seen.get(iid) != sha and machine in self.cfg['machines']:\n",
        "            if machine in self.cfg['machines']:\n",
        'Memory.test_a_recovery_branch_tells_the_parent_once_and_keeps_workflow_items_off_that_machine'),
    'workflowPush: a brief that names .github/workflows/ needs it': (
        "        if WORKFLOWS_PATH.rstrip('/') in text:\n", "        if False:\n",
        'Memory.test_a_writer_whose_brief_names_workflows_skips_a_machine_that_cannot_and_lands_on_one_that_can'),
    'workflowPush: an item whose PR changes workflows needs it': (
        "            if self.workflow_answer(n, self.item_repo(it)) is not False:\n", "            if False:\n",
        'Memory.test_a_writer_whose_pr_changes_workflows_waits_while_no_machine_can_push_them'),
    'workflowPush: a new token is measured again': (
        "c.get('token') == fp and isinstance(at", "isinstance(at",
        'Memory.test_a_new_token_or_an_old_record_without_the_answer_is_measured_again'),
    'workflowPush: a token without scopes takes the push probe': (
        "can, how = w.push_probe(name), 'push probe'", "can, how = True, 'push probe'",
        'Memory.test_a_token_without_scopes_is_measured_by_the_push_probe'),
    'workflowPush: the scope label only while the measured token\'s yes is kept': (
        "if fp and fresh and c.get('canPushWorkflows') is True:\n", "if fp and c.get('canPushWorkflows') is True:\n",
        'Memory.test_probe_workflows_label_prints_the_fingerprint_and_the_scope_only_for_the_measured_token'),
    'workflowPush: add ignores a no measured for another token or an old scopes-only record': (
        "    if c.get('token') is None or c.get('token') != f.w.fingerprint():   # old (scopes only), or another token\n"
        "        return False\n", "",
        'AddItem.test_an_item_no_allowed_machine_can_run_is_refused'),
    'workflowPush: gh scopes say only for the token git pushes with': (
        "if fp and fp == w.gh_fingerprint() else None", "if fp else None",
        'Memory.test_git_pushing_with_another_credential_than_gh_is_measured_by_the_push_probe'),
    'workflowPush: probe-workflows measures a kept answer again before its age': (
        "c, fresh = workflow_record(caps, name, w, refresh=CAPS_REFRESH_S)", "c, fresh = workflow_record(caps, name, w)",
        'Memory.test_probe_workflows_measures_a_kept_answer_again_before_its_age_drops_the_label'),
    'workflowPush: a refused restore push marks the machine refused': (
        "                    if on_refused and workflow_refusal(r.stderr):\n                        on_refused()\n", "",
        'Recovery.test_a_restore_push_refused_for_workflows_marks_this_machine_refused'),
    'fix-red: a cancelled run a newer run replaced is not red': (
        "            if p['replaced']:\n                return None\n", "",
        'FixRed.test_a_failure_of_a_cancelled_run_a_newer_run_replaced_is_not_red'),
    'effort: an account-only item sends its provider\'s own option id': (
        "'options': [{'id': self.effort_option_id(acct, inst_prov),", "'options': [{'id': 'effort',",
        'EffortOptionIds.test_no_map_sends_the_providers_own_id'),
    'workflowPush: a fix-red writer for a workflow change needs it': (
        "            self.mark_workflow_push(item, n)\n", "",
        'FixRed.test_a_fix_red_writer_for_a_workflow_change_needs_a_machine_that_can_push_workflows'),
    'a refused machine keeps its words every pass': (
        "                        self.full_why.setdefault(name, light)\n", "                        pass\n",
        'Quiet.test_a_second_run_with_nothing_new_writes_nothing'),
    'an item written during a pass gets another pass': (
        "            if n == RERUNS or not f.arrived():", "            if True:",
        'Memory.test_an_item_written_while_a_pass_runs_gets_another_pass_at_once'),
    'add never writes over a file': (
        "            os.link(tmp, path)       # never over a file", "            os.replace(tmp, path)       # x",
        'AddItem.test_a_file_written_meanwhile_is_never_replaced'),
    'add holds the run lock': (
        "                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n                break\n",
        "                break\n",
        'AddItem.test_a_running_filler_holds_the_add_until_it_ends'),
    'add refuses a field it does not know': (
        "    if odd:\n", "    if False:\n", 'AddItem.test_bad_fields_are_refused_at_once_and_nothing_is_written'),
    'add refuses an id named like the runs of a repeating backlog item': (
        "bid in queue_ids or not f.runs_named_like(bid, {iid}):", "True:",
        'AddItem.test_an_id_named_like_the_runs_of_a_repeating_backlog_item_is_refused'),
    'add refuses a repeating backlog item an item is named like the runs of': (
        "        clash = f.runs_named_like(iid, queue_ids | backlog_ids)\n", "        clash = []\n",
        'AddItem.test_a_repeating_backlog_item_whose_runs_an_item_is_named_like_is_refused'),
    'the timer refuses a repeating backlog item an item is named like the runs of': (
        "            clash = self.runs_named_like(bid, others) if rep is not None else []\n", "            clash = []\n",
        'AddItem.test_a_repeating_backlog_item_whose_runs_an_item_is_named_like_is_refused'),
    'add of the same item after its start is fine': (
        "is None) and same_started(done, it):", "is None) and False:",
        'AddItem.test_an_id_that_is_taken_is_refused_and_the_same_item_again_is_fine'),
    'add of the same item while its start is in flight is fine': (
        "if not why and marker and same_item(path, raw, retry=True):", "if False:",
        'AddItem.test_a_retry_while_its_start_is_in_flight_is_the_same_item'),
    'add after a start compares what the item asked for': (
        "    if isinstance(asked, dict) and any(", "    if False and any(",
        'AddItem.test_a_retry_after_its_start_must_ask_for_the_same_provider_model_and_effort'),
    'a start records what the item asked for': (
        "        rec[ITEM_ASKED] = {k: it[k] for k in ITEM_ASKED_FIELDS if k in it}\n", "",
        'AddItem.test_a_retry_after_its_start_must_ask_for_the_same_provider_model_and_effort'),
    'a usage fallback start keeps the item as it was queued': (
        "                intent['askedItem'] = asked\n", "                pass\n",
        'AddItem.test_a_retry_after_a_usage_fallback_start_is_the_same_item'),
    'an offline machine with the account is not one without usage': (
        "                    offline = True\n", "                    pass\n",
        'HoldFiles.test_only_offline_machines_with_the_account_do_not_count_as_no_usage_left'),
    'a usage fallback keeps the machines of its item': (
        "        out = {k: v for k, v in it.items() if k != 'provider'}\n",
        "        out = {k: v for k, v in it.items() if k not in ('provider', 'machines')}\n",
        'HoldFiles.test_a_fallback_keeps_the_items_machines_unless_it_lists_its_own'),
    'add refuses an item no allowed machine has an account for': (
        "    runs = [m for m in takers if f.accounts_on(m, it)]\n", "    runs = takers\n",
        'AddItem.test_an_item_no_allowed_machine_can_run_is_refused'),
    'add refuses workflowPush no allowed machine has': (
        "and all(lacks_workflow_known(f, m) for m in runs):", "and False:",
        'AddItem.test_an_item_no_allowed_machine_can_run_is_refused'),
    'add --check takes no lock': (
        "    if check:\n        return add_locked(", "    if False:\n        return add_locked(",
        'AddItem.test_check_writes_nothing'),
    'a later item asking as much is not asked after an earlier refusal there': (
        "        if bar and need is not None and need >= bar[0]:\n", "        if False:\n",
        'ItemCapacity.test_a_later_item_asking_as_much_never_takes_memory_an_earlier_one_was_refused'),
    'a smaller item waits when the refused MB come free': (
        "        if bar and not self.capacity(name, bar[2], bar[0]):\n", "        if False:\n",
        'ItemCapacity.test_a_smaller_item_starts_while_the_refused_mb_do_not_fit_and_waits_when_they_come_free'),
    'an item asks for its own capacityMb': (
        "            command[-1] = str(max(mb, int(command[-1])))\n", "            pass\n",
        'ItemCapacity.test_an_item_with_capacity_mb_waits_while_that_number_is_refused_and_starts_when_it_passes'),
    'a smaller capacityMb never lowers the rule number': (
        "            command[-1] = str(max(mb, int(command[-1])))\n", "            command[-1] = str(mb)\n",
        'ItemCapacity.test_a_smaller_capacity_mb_never_lowers_the_rule_number'),
    'a free rule takes the item capacityMb': (
        "            free['availableMb'] = max(mb, free['availableMb'])\n", "            pass\n",
        'ItemCapacity.test_a_free_rule_takes_the_number_as_its_available_mb'),
    'a smaller capacityMb never lowers the free rule availableMb': (
        "            free['availableMb'] = max(mb, free['availableMb'])\n",
        "            free['availableMb'] = mb\n",
        'ItemCapacity.test_a_smaller_capacity_mb_never_lowers_the_rule_number'),
    'a trailing number is replaced only when the rule says it is MB': (
        "        mb_arg = rule['mbArg'] is True if 'mbArg' in rule else os.path.basename(command[0]) == 't3-capacity'\n",
        "        mb_arg = True\n",
        'ItemCapacity.test_a_trailing_number_is_replaced_only_when_the_rule_says_it_is_mb'),
    'a t3-capacity rule says its trailing number is MB': (
        "        mb_arg = rule['mbArg'] is True if 'mbArg' in rule else os.path.basename(command[0]) == 't3-capacity'\n",
        "        mb_arg = rule.get('mbArg') is True\n",
        'ItemCapacity.test_a_t3_capacity_rule_needs_no_change_and_mb_arg_false_turns_it_off'),
    'a command that is only a number is not replaced': (
        "        swapped = mb_arg and len(command) > 1 and re.fullmatch",
        "        swapped = mb_arg and re.fullmatch",
        'ItemCapacity.test_a_command_that_is_only_a_number_is_not_replaced'),
    'capacityMb 2048.0 is the whole number 2048': (
        "    if isinstance(v, float) and v.is_integer():\n        return int(v)\n",
        "    if False:\n        return int(v)\n",
        'ItemCapacity.test_a_bad_capacity_mb_is_refused_with_a_message_and_kept'),
    'availableMb 1024.0 is read as capacityMb is (the whole number 1024)': (
        "    if isinstance(v, float) and v.is_integer():\n        return int(v)\n",
        "    if False:\n        return int(v)\n",
        'ItemCapacity.test_a_whole_float_available_mb_is_read_like_capacity_mb'),
    'an unreadable availableMb makes the item wait without running the check': (
        "            if bad:\n                why = f'{name} capacity unreadable",
        "            if False:\n                why = f'{name} capacity unreadable",
        'ItemCapacity.test_an_unreadable_available_mb_makes_the_item_wait_and_the_run_goes_on'),
    'the config loader refuses a free value that is not a whole number': (
        "                if k in free and (whole_mb(free[k]) is None or free[k] < 0):\n",
        "                if False:\n",
        'ItemCapacity.test_the_config_loader_refuses_a_free_value_that_is_not_a_whole_number'),
    'the config loader refuses a free part that is not an object': (
        "            if not isinstance(free, dict):\n                raise ConfigError",
        "            if False:\n                raise ConfigError",
        'ItemCapacity.test_the_config_loader_refuses_a_free_value_that_is_not_a_whole_number'),
    'no number to replace fails closed': (
        "        if mb is not None and not swapped and not free:\n", "        if False:\n",
        'ItemCapacity.test_a_rule_with_no_number_to_replace_never_passes_for_it'),
    'capacityMb is checked when read': (
        "        if raw is not None and not (mb is not None and mb > 0):\n",
        "        if False:\n",
        'ItemCapacity.test_a_bad_capacity_mb_is_refused_with_a_message_and_kept'),
    'autostep: a step is done once per pull request and head': (
        "            if t != 'lens' and key in st['done']:\n                continue", "            if False:\n                continue",
        'Autostep.test_a_clean_lens_on_a_green_mergeable_head_adds_the_ready_label_once'),
    'autostep: only the missing items of a step are queued': (
        "missing = [(it, brief) for it, brief in items if not self.item_exists(it['id'])]", "missing = list(items)",
        'Autostep.test_a_run_stopped_half_way_queues_only_what_is_missing'),
    'autostep: other work for the pull request holds its step': (
        "            if others:", "            if False:",
        'Autostep.test_work_queued_or_running_for_the_pull_request_holds_its_step'),
    'autostep: a moved head cancels its queued items': (
        "elif now[0] != head:", "elif False:",
        'Autostep.test_a_moved_head_or_a_hands_off_label_cancels_queued_items_but_not_same_head_work'),
    'autostep: one sweep per everyMinutes': (
        "(now - last).total_seconds() < a['everyMinutes'] * 60", "(now - last).total_seconds() < 0",
        'Autostep.test_sweeps_only_when_due'),
    'autostep: a newer state file is left alone': (
        "if v != AUTOSTEP_VERSION:", "if False:", 'Autostep.test_a_newer_state_file_is_neither_swept_nor_written'),
    'autostep: reviewers by weight': (
        "        for w in (weight,) + tuple(x for x in WEIGHTS if x != weight):",
        "        for w in ('normal',) + WEIGHTS:",
        'Autostep.test_a_critical_change_gets_opus_high_and_neon_high_on_every_lens'),
    'autostep: the label reads GitHub again first': (
        "                why = self.label_problem(a, n, head)\n", "                why = None\n",
        'Autostep.test_the_label_reads_the_pull_request_again_and_stops_on_any_change'),
    'autostep: a round is a small whole number': (
        "    if t in ('lens', 'fixRound') and not small_int(step.get('round'), ROUND_MAX):",
        "    if False:", 'Autostep.test_a_lens_round_that_is_not_a_small_number_never_reaches_a_path'),
    'autostep: a reviewer is asked once more, then it stops': (
        "        if second in ('none', 'queued', 'running'):\n            return again, None",
        "        if True:\n            return again, None",
        'Autostep.test_a_reviewer_that_never_reports_is_asked_once_more_then_the_filler_stops'),
    'autostep: an item checks its pull request when it starts': (
        "            why = self.still_wanted(mark, it)\n", "            why = None\n",
        'Autostep.test_an_item_does_not_start_when_its_pull_request_moved_since_the_sweep'),
    'autostep: hand work holds by every number it names': (
        "            for x in item_id_variants(iid or it.get('id'), it):\n                got.update(int(m) for m in ID_NUM_RE.findall(x))",
        "            pass", 'Autostep.test_hand_work_holds_by_every_pull_request_number_it_names'),
    'pick time: a merged or closed PR drops its item': (
        "return f'{pr} is {p[\"state\"].lower()}', True", "return None, False",
        'PickTime.test_a_merged_pr_is_dropped_and_one_call_reads_the_whole_batch'),
    'pick time: a moved head drops its item': (
        "return f'{pr} head moved from {head[:7]} to {p[\"head\"][:7]}', True", "return None, False",
        'PickTime.test_a_moved_head_is_dropped_never_on_an_old_cached_answer'),
    'pick time: a drop is confirmed past the gh cache': (
        "p = self.pr(n, repo, fresh=True)", "pass",
        'PickTime.test_a_moved_head_is_dropped_never_on_an_old_cached_answer'),
    'pick time: a failed confirm leaves the PR unreadable for the run': (
        "self.unconfirmed_prs[key] = str(e)[:120]", "pass",
        'PickTime.test_an_unreadable_pr_waits_and_one_bad_pr_spoils_no_batch'),
    'pick time: a PR in hand holds its writer': (
        "return f'{pr} is in hand ({\"; \".join(who[:3])})', False", "return None, False",
        'PickTime.test_a_pr_in_hand_waits_and_starts_once_free'),
    'pick time: a start in this run owns its PR': (
        "self.started_prs.setdefault((str(self.item_repo(it)).lower(), it['pr']), it['id'])", "pass",
        'PickTime.test_a_pr_in_hand_waits_and_starts_once_free'),
    'pick time: one GraphQL call reads the whole batch': (
        "self.prefetch_prs(list(batch) or [it])", "self.prefetch_prs([it])",
        'PickTime.test_a_merged_pr_is_dropped_and_one_call_reads_the_whole_batch'),
    'settled children free their slot': (
        "if not c.get('live', c.get('status') not in SETTLED):", "if False:",
        'SlotCounting.test_live_children_count_per_machine_and_settled_ones_do_not'),
    'writer cap': (
        "if kind == 'writer' and max_w is not None and c['writers'] >= int(max_w):", "if False:",
        'Caps.test_starts_by_priority_until_every_machine_is_full'),
    'priority order': (
        "-x[0]['priority'], x[1], x[0]['id']))", "x[1], x[0]['id']))",
        'Caps.test_starts_by_priority_until_every_machine_is_full'),
    'usage full': (
        "if w['usedPercent'] >= maxp:", "if w['usedPercent'] > 200:",
        'Usage.test_full_or_old_meters_skip_the_machine'),
    'usage age': (
        "        if age > max_age:\n            return f'usage reading for {meter} is {age:.0f} min old'\n        return None\n\n    def provider_instances_on",
        "        if age > 100000:\n            return f'usage reading for {meter} is {age:.0f} min old'\n        return None\n\n    def provider_instances_on",
        'Usage.test_full_or_old_meters_skip_the_machine'),
    'green on the newest run': (
        "p['green'] = bool(newest and newest.get('status') == 'completed' and newest.get('conclusion') == 'success')",
        "p['green'] = any(r.get('conclusion') == 'success' for r in runs)",
        'ReadyWhen.test_pr_green_on_its_current_head'),
    'one request id per item': (
        "        req = self.read_request(iid)\n        if req is None or", "        req = None\n        if req is None or",
        'StopsHalfWay.test_a_lost_answer_then_a_refused_retry_never_starts_twice'),
    'refusals back off': (
        "wait = min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2 ** (n - 1))", "wait = 0",
        'Caps.test_refusals_back_off_doubling_under_one_request_id'),
    'request_rejected gets a new id': (
        "        if code == 'request_rejected':\n            req['requestId']", "        if False:\n            req['requestId']",
        'Caps.test_a_request_id_refused_for_good_is_replaced'),
    'an unclear answer pins the machine': (
        "        if code in DEFINITE:\n", "        if True:\n",
        'StopsHalfWay.test_an_unclear_remote_answer_never_starts_on_another_machine'),
    'a clear refusal frees the item': (
        "    'usage_pacing_hold', 'slots_full',", "    'usage_pacing_hold',",
        'StopsHalfWay.test_an_unclear_answer_then_a_clear_refusal_moves_on'),
    'an old parent is only looked up': (
        "        look_only = parent != current or bool(hold)\n", "        look_only = bool(hold)\n",
        'StopsHalfWay.test_an_unstarted_start_of_an_old_parent_is_never_started'),
    'settled before recovery': (
        "                hold = self.parent_problem(intent['item']) or self.parent_hold(parent)\n",
        "                hold = self.parent_problem(intent['item'])\n",
        'StopsHalfWay.test_a_settled_parent_keeps_its_left_over_start_unasked'),
    'a far wait is capped': (
        "        if nxt - now > BACKOFF_MAX_S:\n", "        if False:\n",
        'Caps.test_a_wait_set_far_ahead_is_capped'),
    'backoff per machine': (
        "                backoff = self.waiting_on(it['id'], name)\n",
        "                backoff = self.waiting_on(it['id'], 'local') or self.waiting_on(it['id'], 'north')\n",
        'Caps.test_an_offline_machine_does_not_hold_back_a_free_one'),
    # 'token file mode': the token file is read by fork-kit/common/t3_api.py, tested in common/tests/t3_api.test.py
    'settled parent stops only its items': (
        "            hold = self.parent_hold(self.parent_of(it))\n", "            hold = None\n",
        'Caps.test_each_item_starts_under_its_own_parent_and_a_settled_or_gone_one_stops_only_its_items'),
    'notes stay quiet': (
        "        if note_key(self.notes.get(key) or '') != note_key(line):\n", "        if True:\n",
        'Quiet.test_a_second_run_with_nothing_new_writes_nothing'),
    'broken files are refused': (
        "        if not text.strip():\n            return None, 'empty file'\n", "",
        'BrokenQueueFiles.test_empty_broken_and_incomplete_files_are_refused_and_kept'),
    'account fallback': (
        "            if r is None:\n                return account, '; '.join(skipped) or None\n",
        "            if True:\n                return account, None\n",
        'AccountFallback.test_a_full_first_account_falls_back_to_the_second'),
    'worktree isolation is checked': (
        "        return bool(self.cfg['machines'][name].get('worktreeIsolation', True))\n",
        "        return True\n",
        'LinkedMachines.test_worktree_isolation_on_a_machine_without_it_is_refused_when_read'),
    'a writer on a linked machine gets its own worktree': (
        "        return 'worktree' if it['kind'] == 'writer' and self.cfg['machines'][name].get('environmentId') else None\n",
        "        return None\n",
        'LinkedMachines.test_a_writer_on_a_linked_machine_gets_its_own_worktree'),
    'an unpushed parent is a clear refusal': (
        "'bad_request', 'parent_not_pushed'))", "'bad_request'))",
        'LinkedMachines.test_a_writers_retry_asks_for_the_same_worktree_and_an_unpushed_parent_only_backs_off'),
    'a usage refusal holds only that account': (
        "        usage = bool(account) and code.startswith('usage_')\n", "        usage = False\n",
        'AccountFallback.test_a_pacing_hold_on_the_first_moves_to_the_second_while_its_meter_is_low'),
    'queue items go first': (
        "        backing = self.fill(queue, counts, pinned, full, wanted)     # queue items always go first,\n"
        "        self.hold(backing, counts)                                   # also while they back off\n"
        "        self.fill(backlog, counts, pinned, full, wanted)",
        "        self.fill(backlog, counts, pinned, full, wanted)     # swapped\n"
        "        backing = self.fill(queue, counts, pinned, full, wanted)\n"
        "        self.hold(backing, counts)",
        'Backlog.test_queue_items_go_before_backlog_items'),
    'a repeat waits for its live run': (
        "                if last is not None and self.run_live(last):\n",
        "                if False:\n",
        'Backlog.test_a_repeating_item_runs_again_only_after_its_last_run_and_gap'),
    'a one-off backlog item moves to started': (
        "                run, keep = dict(it, backlog=bid), False\n", "                run, keep = dict(it, backlog=bid), True\n",
        'Backlog.test_a_backlog_item_killed_half_way_is_never_started_twice'),
    'known_parents reads started/ and the markers': (
        "        for d in (self.q, self.backlog_dir, self.started_dir):\n", "        for d in (self.q, self.backlog_dir):\n",
        'Caps.test_each_item_starts_under_its_own_parent_and_a_settled_or_gone_one_stops_only_its_items'),
    'a gone old parent shows no live runs': (
        "                if e.code != 'parent_missing':\n", "                if True:\n",
        'Backlog.test_a_repeat_whose_old_parent_is_gone_runs_again'),
    'a backing-off queue item keeps its slot': (
        "        self.hold(backing, counts)                                   # also while they back off\n", "",
        'Backlog.test_a_queue_item_backing_off_keeps_its_slot_from_the_backlog'),
    'a refusal that never clears keeps no slot': (
        "        return code not in DEFINITE or code in CLEARS\n", "        return True\n",
        'Backlog.test_a_queue_item_refused_for_good_keeps_no_slot_and_says_so_once'),
    'a usage refusal keeps no slot': (
        "        if code and code.startswith('usage_'):\n            return None                   # quiet",
        "        if False:\n            return None                   # quiet",
        'Backlog.test_a_queue_item_refused_for_usage_keeps_no_slot_in_the_same_run'),
    'repeat run ids may not clash': (
        "            if clash:\n", "            if False:\n",
        'Backlog.test_a_queue_item_named_like_a_repeat_run_is_refused_not_overwritten'),
    'old runs are pruned': (
        "            self.prune_runs(it['backlog'])\n", "            pass\n",
        'Backlog.test_old_runs_of_a_repeating_item_are_pruned'),
    'an in-flight start keeps its backoff': (
        "keep = queued | backlog_ids | set(pinned)", "keep = queued | backlog_ids",
        'Backlog.test_a_backlog_start_without_a_clear_answer_keeps_its_backoff_after_its_item_expires'),
    'the alarm names waiting repeats': (
        "            text = alarm('; nothing else ready for those machines (repeats waiting below)' if waits\n",
        "            text = alarm('; nothing else ready for those machines (repeats waiting below)' if False\n",
        'IdleAlarm.test_the_alarm_names_a_repeating_item_that_only_waits_for_its_gap'),
    'the alarm waits for its runs': (
        "        ripe = [n for n, v in idle.items() if v['passes'] >= passes and not v.get('told')]\n",
        "        ripe = [n for n, v in idle.items() if not v.get('told')]\n",
        'IdleAlarm.test_three_idle_runs_send_one_message_per_idle_streak'),
    'one alarm per idle streak': (
        "if v['passes'] >= passes and not v.get('told')]\n", "if v['passes'] >= passes]\n",
        'IdleAlarm.test_three_idle_runs_send_one_message_per_idle_streak'),
    'an item that is not ready is work': (
        "                else:\n                    waits(it)\n", "",
        'IdleAlarm.test_an_item_that_is_queued_but_not_ready_is_work_for_its_machines'),
    'a dead item is no work': (
        "                if self.dead(it):\n", "                if False:\n",
        'IdleAlarm.test_an_item_that_can_never_start_does_not_silence_the_alarm_in_600_runs'),
    'a waiting item is work of its kind': (
        "it['kind']):\n                wanted.setdefault(name, set()).add(it['kind'])\n",
        "it['kind']):\n                wanted.setdefault(name, set()).add('waiting')\n",
        'IdleAlarm.test_a_waiting_writer_is_no_work_for_a_machine_with_no_writer_slot'),
    'an alarm for other machines is another message': (
        "for n in sorted(ripe)])\n", "for n in sorted(ripe)][:1])\n",
        'IdleAlarm.test_a_lost_answer_never_drops_the_alarm_of_a_machine_that_joined_since'),
    'fix-red: told per red head': (
        "f'{len(runs)}:{head[:7]}',", "f'{len(runs)}',",
        'FixRed.test_one_per_head_a_new_head_gets_another_and_two_red_runs_are_listed_in_status'),
    'a message is told once': (
        "        if rid in told:\n", "        if False:\n",
        'AnyMachine.test_a_new_stopped_marker_is_told_once_and_logged_again_each_day'),
    'fix-red: told past maxRuns': (
        "                if len(runs) >= max_runs:\n", "                if False:\n",
        'FixRed.test_one_per_head_a_new_head_gets_another_and_two_red_runs_are_listed_in_status'),
    'the alarm debounce': (
        "0 <= now.timestamp() - last < every", "False",
        'IdleAlarm.test_three_idle_runs_send_one_message_per_idle_streak'),
    'no start on a PC in use': (
        "        why = self.pc_refuses(name, it) or self.lacks_system(name, it) or self.lacks_gate(name, it)\n",
        "        why = self.lacks_system(name, it) or self.lacks_gate(name, it)\n",
        'Memory.test_a_pc_in_use_takes_no_writer_on_any_of_its_machines_and_light_agents_only_by_its_config'),
    'someone sat down during the pass': (
        "        if in_use and not retry:\n", "        if False:\n",
        'Memory.test_a_pc_that_someone_sits_down_at_during_the_pass_gets_no_start'),
    'an unclear start on a PC in use is only looked up': (
        "            hold = in_use\n", "",
        'Memory.test_an_unclear_start_on_a_pc_in_use_is_looked_up_never_started'),
    'a start in WSL leaves the floor of the whole PC': (
        "        on_host, why = self.host_room(name, it, pend)\n", "        on_host, why = None, None\n",
        'Memory.test_a_start_in_wsl_leaves_the_pcs_own_floor_free_and_its_file_cache_counts_as_free'),
    'make-room lets nothing start on its host': (
        "        why = self.room_holds(name)\n", "",
        'MakeRoom.test_stops_the_newest_jobs_until_enough_is_free_and_give_back_lets_them_go_on'),
    'give-back keeps the drain while the PC is in use': (
        "            if use and use[1] == pc_in_use.IN_USE:\n", "            if False:\n",
        'MakeRoom.test_give_back_starts_nothing_while_the_pc_is_in_use'),
    'a stopped job goes on only where a start may': (
        "                   self.pc_refuses(rec['machine'], recs.get(rec['taskId']) or {'kind': 'writer'})\n",
        "                   None\n",
        'MakeRoom.test_give_back_starts_nothing_while_the_pc_is_in_use'),
    'a stopped job still counts as live': (
        "            kids = [dict(c, live=True, status='waiting') if c.get('taskId') in stopped else c\n",
        "            kids = [c\n",
        'MakeRoom.test_stops_the_newest_jobs_until_enough_is_free_and_give_back_lets_them_go_on'),
    'a job is noted before it is stopped': (
        "        f.save_room(host, room)             # before the stop: a job nobody remembers would never go on\n", "",
        'MakeRoom.test_killed_between_the_note_and_the_stop_the_job_is_neither_lost_nor_told_to_go_on'),
    'a held machine is not forgotten over "no such route"': (
        "(on or (on is None and not older)):\n", "not older:\n",
        'MakeRoom.test_a_held_machine_is_not_forgotten_over_a_no_such_route'),
    'no idle alarm for a PC in use': (
        "            if self.pc_refuses(name, {'kind': 'other'}):\n", "            if False:\n",
        'IdleAlarm.test_never_for_a_pc_in_use'),
    'no alarm without usage': (
        "            if self.capacity(name, 'other') or self.startable(name):\n",
        "            if self.capacity(name, 'other'):\n",
        'IdleAlarm.test_never_when_the_usage_guard_would_refuse_every_account'),
    'no alarm when full': (
        "            if free_a == 0:\n                continue\n", "",
        'IdleAlarm.test_never_when_the_slots_are_full'),
    'a machine runs an account as its own': (
        "        named = list(dict.fromkeys(b for b in (run_as(m.get('accounts') or {}, a) for a in self.accounts(it)) if b))\n",
        "        named = self.accounts(it)\n",
        'AnyMachine.test_a_server_only_account_runs_as_the_machine_account_there'),
    'a provider item keeps to the accounts it names': (
        "        if there is not None and not it.get('account'):\n", "        if there is not None:\n",
        'Usage.test_a_provider_item_runs_only_as_the_accounts_it_names'),
    'a machine takes only its kinds': (
        "        return kinds is None or kind in kinds\n", "        return True\n",
        'AnyMachine.test_a_machine_takes_only_its_kinds'),
    'no server-only file in an inlined brief': (
        "            if local:\n                raise BriefTooLong(", "            if False:\n                raise BriefTooLong(",
        'AnyMachine.test_an_inline_brief_naming_a_server_file_is_refused_there_and_runs_where_it_can'),
    'a marker retry resends the text its first try checked': (
        "        kept = intent.get('prompt') if retry and isinstance(intent.get('prompt'), str) else None\n",
        '        kept = None\n',
        'AnyMachine.test_a_retry_resends_the_prompt_its_first_try_checked'),
    'the checked text is kept in the marker': (
        "            intent['prompt'] = body['task']['task']\n",
        '            pass\n',
        'AnyMachine.test_a_retry_is_never_bigger_than_its_first_try'),
    'a bad_request on a retry keeps the marker': (
        "        if retry and code == 'bad_request':\n",
        '        if False:\n',
        'AnyMachine.test_a_bad_request_on_a_retry_keeps_the_marker_and_stops_asking'),
    'a stopped marker is not asked again': (
        "            if isinstance(intent.get('stopped'), dict):\n",
        '            if False:\n',
        'AnyMachine.test_a_bad_request_on_a_retry_keeps_the_marker_and_stops_asking'),
    'a stopped marker holds no slot': (
        "        for iid, name in self.pinned(stopped=False).items():\n",
        "        for iid, name in self.pinned().items():\n",
        'AnyMachine.test_a_stopped_marker_holds_no_slot'),
    'status shows a stopped marker as stopped': (
        "    inflight = f.pinned(stopped=False)\n",
        "    inflight = f.pinned()\n",
        'AnyMachine.test_status_shows_a_stopped_marker_with_its_reason_and_file'),
    'the idle alarm names stopped markers': (
        "                return text + self.stopped_text(NOTIFY_MAX - len(text) - keep)\n",
        "                return text\n",
        'AnyMachine.test_the_idle_alarm_puts_what_a_person_does_first_when_cut'),
    'a half-written marker is no marker': (
        "        return self.queue_files(self.inflight_dir)\n",
        "        return [os.path.join(self.inflight_dir, n) for n in os.listdir(self.inflight_dir)]\n",
        'AnyMachine.test_a_marker_left_half_written_is_no_agent_and_is_cleaned_once_old'),
    'an old half-written marker is removed': (
        "        self.clean_tmp()\n", "",
        'AnyMachine.test_a_marker_left_half_written_is_no_agent_and_is_cleaned_once_old'),
    'a fresh half-written marker is kept': (
        "time.time() - os.stat(path).st_mtime > TMP_STALE_S:", "True:",
        'AnyMachine.test_a_marker_left_half_written_is_no_agent_and_is_cleaned_once_old'),
    'the stopped markers come before the waiting repeats': (
        "                text = (text + ' Repeats waiting: ' + '; '.join(waits) + '.')[:NOTIFY_MAX]\n",
        "                text = (text[:text.find('caps.') + 5] + ' Repeats waiting: ' + '; '.join(waits) + '.'"
        " + text[text.find('caps.') + 5:])[:NOTIFY_MAX]\n",
        'AnyMachine.test_the_idle_alarm_puts_what_a_person_does_first_when_cut'),
    'a marker whose id looks like a tmp name is no tmp': (
        "if TMP_RE.search(n) and", "if '.json.tmp' in n and",
        'AnyMachine.test_an_id_that_looks_like_a_tmp_name_keeps_its_marker'),
    'room is kept for the first waiting repeat': (
        "else '; queue+backlog empty for those machines', len(first))", "else '; queue+backlog empty for those machines', 0)",
        'AnyMachine.test_the_idle_alarm_points_below_only_when_a_repeat_is_shown'),
    '"repeats waiting below" only when one is shown': (
        "            if waits and len(text) + len(first) <= NOTIFY_MAX:\n", "            if waits:\n",
        'AnyMachine.test_the_idle_alarm_points_below_only_when_a_repeat_is_shown'),
    'each stopped marker named is whole': (
        "            if len(text) <= room or k == 0:\n", "            if True:\n",
        'AnyMachine.test_the_idle_alarm_puts_what_a_person_does_first_when_cut'),
    'a stopped marker is logged again each day': (
        "if daily and str(st.get('at') or '')[:10] != day else '')",
        "if False else '')",
        'AnyMachine.test_a_new_stopped_marker_is_told_once_and_logged_again_each_day'),
    'a stopped item is work for its machines': (
        "                waits(it)\n                continue      # never starts by itself",
        "                continue      # never starts by itself",
        'AnyMachine.test_a_new_stopped_marker_is_told_once_and_logged_again_each_day'),
    'every form of a home path is a path': (
        "((?:~|\\$HOME|\\$\\{HOME\\})(?:/[\\w.@+-]+)+|", "((?:~)(?:/[\\w.@+-]+){2,}|",
        'AnyMachine.test_every_form_of_a_home_path_and_a_link_to_a_server_file_are_refused'),
    'a quoted "$HOME"/x is a home path': (
        "    text = QUOTED_HOME_RE.sub(r'\\2', text)\n",
        '',
        'AnyMachine.test_quoted_home_paths_and_paths_with_spaces_are_server_files'),
    'a path is tried with the words after a space': (
        '        for _ in range(PATH_SPACES):\n',
        '        for _ in range(0):\n',
        'AnyMachine.test_quoted_home_paths_and_paths_with_spaces_are_server_files'),
    'a link to a server file is a server file': (
        "self.server_only_path(f(full)) for f in (os.path.normpath, os.path.realpath)):",
        "self.server_only_path(f(full)) for f in (os.path.normpath,)):",
        'AnyMachine.test_every_form_of_a_home_path_and_a_link_to_a_server_file_are_refused'),
    'a relative serverOnlyPaths entry is refused': (
        "        if not os.path.isabs(expand(x)):\n", "        if False:\n",
        'AnyMachine.test_a_relative_server_only_path_is_refused_in_the_config'),
    'only files in this machine\'s own folders are server files': (
        "if p not in out and os.path.isfile(full) and any(\n", "if p not in out and os.path.isfile(full) and (\n",
        'AnyMachine.test_system_paths_every_machine_has_are_not_server_files'),
    'the home, queue and state folders are this machine\'s own': (
        "        sp = ['~', self.q, self.state] if sp is None else sp\n", "        sp = [] if sp is None else sp\n",
        'AnyMachine.test_system_paths_every_machine_has_are_not_server_files'),
    'serverOnlyPaths replaces the default folders': (
        "        sp = ['~', self.q, self.state] if sp is None else sp\n",
        "        sp = ['~', self.q, self.state] + (sp or [])\n",
        'AnyMachine.test_server_only_paths_can_be_configured'),
    'no account there is not waiting work there': (
        " or not self.accounts_on(name, it):\n", ":\n",
        'AnyMachine.test_an_item_with_no_account_there_is_not_waiting_work_for_the_idle_alarm'),
    'a brief refused there is not waiting work there': (
        "            self.body(it, name, '', '', target={'providerInstanceId': 'check'} if job_kind_of(it) is not None else None)\n",
        "            pass\n",
        'AnyMachine.test_an_item_refused_there_for_its_brief_is_not_waiting_work_for_the_idle_alarm'),
    'the account map is followed to its end': (
        "    while account in amap:\n", "    if account in amap:\n",
        'AnyMachine.test_the_account_map_is_followed_to_its_end'),
    'a cycle in the account map is refused': (
        "        for a in amap or {}:\n            try:\n", "        for a in ():\n            try:\n",
        'AnyMachine.test_a_cycle_in_the_account_map_is_refused_in_the_config'),
    'no account left is not startable': (
        "        return '; '.join(why) or f'no account runs on {name} (its \"accounts\" map)'\n",
        "        return '; '.join(why)\n",
        'AnyMachine.test_the_idle_alarm_uses_the_machine_accounts'),
    'a wrapped refusal from an older server is read': (
        "    if code == 'orchestration_error' and isinstance(msg, str):\n",
        "    if False:\n",
        'StopsHalfWay.test_an_idle_parent_wrapped_by_an_older_server_is_a_clear_refusal_named_parent_idle'),
    'the log names a machine that did not answer': (
        "    if UNREACHABLE_RE.search(msg or ''):\n", "    if False:\n",
        'StopsHalfWay.test_a_machine_that_did_not_answer_is_named_unreachable'),
    'an offline machine is not asked': (
        "            if machine in self.offline:\n                continue", "            if False:\n                continue",
        'OfflineMachines.test_an_unreachable_machine_is_not_asked_and_logged_once_each_way'),
    'offline time does not count toward the claim of an item still queued': (
        "                self.claimed(path, intent)     # before every skip", "                pass     # before every skip",
        'OfflineMachines.test_the_claim_of_a_still_queued_item_does_not_count_time_its_machine_is_offline'),
    'offline is logged once each way': (
        "        if off != before:\n            write_json(self.offline_path, off)\n", "",
        'OfflineMachines.test_an_unreachable_machine_is_not_asked_and_logged_once_each_way'),
    'an offline machine is not idle': (
        "            if name in self.offline:\n                continue                                    # offline",
        "            if False:\n                continue                                    # offline",
        'OfflineMachines.test_an_offline_machine_is_left_out_of_the_idle_alarm'),
    'a machine gone from the config is skipped': (
        "            if name not in machines:\n                off[name]", "            if False:\n                off[name]",
        'OfflineMachines.test_a_machine_gone_from_the_config_keeps_its_starts_and_does_not_crash'),
    'lens rounds': (
        "if len(rounds) >= int(lw.get('maxRounds', 2)):", "if False:",
        'Lenses.test_a_new_head_is_a_new_round_and_rounds_stop_at_the_limit'),
    'fix-red: a writer on the PR holds it back': (
        "            if busy:\n                self.note(key, f'not queueing",
        "            if False:\n                self.note(key, f'not queueing",
        'FixRed.test_a_queued_or_live_writer_on_the_pr_holds_it_back'),
    'fix-red: an item that waits on the PR does not work on it': (
        "        rw.get('type') in ('pr-green', 'pr-merged') and rw.get('pr') == n):", "        False):",
        'FixRed.test_two_items_waiting_on_one_pr_get_one_writer_on_their_machines_above_every_lens'),
    'fix-red: one per head': (
        "(a new head gets a new one)' if iid in runs else", "(a new head gets a new one)' if False else",
        'FixRed.test_one_per_head_a_new_head_gets_another_and_two_red_runs_are_listed_in_status'),
    'fix-red: at most maxRuns red heads': (
        "'it by hand' if len(runs) >= max_runs else None)", "'it by hand' if False else None)",
        'FixRed.test_one_per_head_a_new_head_gets_another_and_two_red_runs_are_listed_in_status'),
    'fix-red: only a failed run, not a pending one': (
        "        return c if newest.get('status') == 'completed' and c in bad else None\n",
        "        return 'failure'\n",
        'FixRed.test_pending_green_or_no_waiter_queues_nothing'),
    'fix-red: a rerun makes it wait': (
        "return None if self.ci_failed(n, repo) else", "return None if True else",
        'FixRed.test_a_rerun_keeps_it_waiting_and_green_or_a_new_head_or_a_closed_pr_cancels_it'),
    'fix-red: green, moved or closed cancels ours': (
        "            if why:\n                self.cancel_fix_red(path, it, iid, why)\n", "",
        'FixRed.test_a_rerun_keeps_it_waiting_and_green_or_a_new_head_or_a_closed_pr_cancels_it'),
    'fix-red: a start in flight is never cancelled': (
        "if not ref or not isinstance(fx, dict) or iid in pinned or inflight_match(self.inflight_dir, iid, path):",
        "if not ref or not isinstance(fx, dict):",
        'FixRed.test_a_start_in_flight_or_unreadable_github_is_never_cancelled'),
    'fix-red: above every lens': (
        "priority = max(num(fr.get('priority')) or 0, max(prios) + 1 if prios else 0)",
        "priority = num(fr.get('priority')) or 0",
        'FixRed.test_two_items_waiting_on_one_pr_get_one_writer_on_their_machines_above_every_lens'),
    'fix-red: off without the config block': (
        "        return fr if isinstance(fr, dict) and fr.get('enabled', True) is not False else None\n",
        "        return fr if isinstance(fr, dict) else {'brief': '/nonexistent'}\n",
        'FixRed.test_old_missing_and_half_written_state'),
    'fix-red: a drop by hand holds that head back': (
        "            if dropped:\n", "            if False:\n",
        'FixRed.test_a_fix_red_deleted_or_cancelled_by_hand_stays_dropped_for_that_head'),
    'fix-red: a deleted queue item counts as a drop': (
        "        known = self.note_deleted_fix_red(old_known, pinned)\n", "        known = {}\n",
        'FixRed.test_a_fix_red_deleted_or_cancelled_by_hand_stays_dropped_for_that_head'),
    'fix-red: our own cancels are marked': (
        "dict(it, cancelled={'by': FIX_RED_BY, 'why': why, 'at': iso(self.w.now())})", "it",
        'FixRed.test_a_fix_red_deleted_or_cancelled_by_hand_stays_dropped_for_that_head'),
    'fix-red: a marked cancel is not a drop': (
        "        return None if isinstance(mark, dict) and mark.get('by') == FIX_RED_BY else path\n",
        "        return path\n",
        'FixRed.test_a_stop_during_our_cancel_and_old_unmarked_cancelled_files'),
    'fix-red: a child titled PR n or pull/n': (
        "    return re.search(rf'(#|\\bpull/|\\bPR\\s+#?){n}(?![0-9])', title) is not None\n",
        "    return re.search(rf'#{n}(?![0-9])', title) is not None\n",
        'FixRed.test_a_hand_started_child_named_pr_n_or_pull_n_holds_it_back'),
    'the readyWhen refusal names pr-red': (
        '"pr-green"|"pr-merged"|"pr-red","pr":<n>}', '"pr-green"|"pr-merged","pr":<n>}',
        'FixRed.test_the_ready_when_refusal_names_pr_red'),
    'the newest reading of a Codex account decides': (
        'self.shared_codex_usage.problem(u, env, account, self.w.now())',
        't3_codex_usage.usage_problem(u, env, account, self.w.now())',
        'Usage.test_the_filler_starts_codex_where_only_the_machines_old_reading_is_full'),
}


class Memory(Base):
    """Placement by memory (#882): no count caps, a live reading per machine, a cost per start that counts as
    pending until it settles, one floor, the machine with the most room first, fill until nothing fits."""

    def setUp(self):
        super().setUp()
        self.cfg['machines'] = {'local': {}, 'north': {'environmentId': 'env-north'}}
        self.cfg['memory'] = {'floorMb': 1024}
        self.w.local_memory = {'availableMb': 8000, 'totalMb': 16000, 'swapFreeMb': 4000, 'swapTotalMb': 4096,
                               'pressure': 'none'}
        self.w.api.mem = {'env-north': {'availableMb': 6000, 'totalMb': 8192, 'pressure': 'none'}}

    def machine_of(self, iid):
        with open(os.path.join(self.q, 'started', iid + '.json')) as f:
            return json.load(f)['machine']

    def old_record(self, iid, seconds_ago, task='task-old', kind='writer', machine='local', provider=None, **extra):
        at = NOW - datetime.timedelta(seconds=seconds_ago)
        rec = dict(id=iid, kind=kind, taskId=task, machine=machine, startedAt=sf.iso(at), **extra)
        if provider:
            rec['chosenModel'] = {'provider': provider}
        self.write(f'queue/started/{iid}.json', json.dumps(rec))

    def test_fills_until_nothing_fits_on_the_machine_with_the_most_room_rereading_after_each_start(self):
        for i in range(1, 9):
            self.item(f'w{i}', mtime=1000 + i)
        self.run_filler()
        # writer 1536 MB, 1024 MB kept free: local 8000 MB, north 6000 MB, each start pending on its machine
        self.assertEqual([self.machine_of(f'w{i}') for i in range(1, 8)],
                         ['local', 'local', 'north', 'local', 'north', 'local', 'north'])
        self.assertEqual(self.started_ids(), [f'w{i}' for i in range(1, 8)])
        self.assertTrue(any('waiting w8: no machine has room (' in l and 'local low on memory' in l
                            and 'north low on memory' in l for l in self.log_lines()))
        self.assertEqual(self.w.memory_reads, 5)          # once, then again after each of the 4 local starts
        self.assertEqual(self.w.api.mem_asked, [['env-north']])     # one call for the linked machines per pass

    def test_disk_floor_limits_live_agents_and_alerts_only_when_the_level_changes(self):
        self.cfg['idleAlarm'] = {'enabled': False}
        self.cfg['machines']['north']['diskFloor'] = {'mount': '/work', 'oneAgentMb': 4096, 'stopMb': 2048}
        r = self.w.api.mem['env-north']
        r.update(sampledAt=int(NOW.timestamp() * 1000), diskFreeMb={'/': 90000, '/work': 2048})
        for i in range(3):
            self.item(f'w{i}', machines=['north'], mtime=1000 + i)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w0'])
        self.assertIn('limited to one agent', self.w.api.notified[0][2])
        r['diskFreeMb']['/work'] = 3000
        self.run_filler()
        self.assertEqual(len(self.w.api.notified), 1)
        self.assertEqual(self.started_ids(), ['w0'])
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('0 more agents / 0 writers', out.getvalue())
        self.assertIn('one agent below 4096 MB, no starts below 2048 MB', out.getvalue())
        self.assertIn('3000 MB free, limited to one agent; slot taken, starts held', out.getvalue())
        r['diskFreeMb']['/work'] = 2047
        self.run_filler()
        self.assertTrue(self.w.api.live[0]['live'])
        self.assertEqual(self.w.api.room_asks, [])
        self.w.api.live[0]['live'] = False
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w0'])
        self.assertEqual(len(self.w.api.notified), 2)
        self.assertIn('below stop floor', self.w.api.notified[-1][2])
        r['diskFreeMb']['/work'] = 2048
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w0', 'w1'])
        r['diskFreeMb']['/work'] = 4096
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w0', 'w1', 'w2'])
        self.assertEqual(len(self.w.api.notified), 4)
        self.assertTrue(all('recovered' in text for _, _, text in self.w.api.notified[2:]))

    def test_disk_floor_needs_a_fresh_reading_of_the_requested_mount_even_with_a_count_cap(self):
        self.cfg['idleAlarm'] = {'enabled': False}
        m = self.cfg['machines']['north']
        m.update(maxAgents=3, diskFloor={'mount': '/work', 'oneAgentMb': 4096, 'stopMb': 2048})
        self.item('w1', machines=['north'])
        for age, disks, reason in ((0, None, 'missing or unreadable'), (0, {'/': 90000}, 'missing or unreadable'),
                                   (0, {'/work': 'bad'}, 'missing or unreadable'), (None, {'/work': 5000}, 'no time'),
                                   (121, {'/work': 5000}, 'last 120 s'), (-61, {'/work': 5000}, 'clock is wrong')):
            with self.subTest(age=age, disks=disks):
                self.windows_north(age=age, diskFreeMb=disks, capacityTier='full')
                self.run_filler()
                self.assertEqual(self.w.api.starts, [])
                out = io.StringIO()
                sf.status(self.cfg, self.w, out)
                line = next(l for l in out.getvalue().splitlines() if l.startswith('north:'))
                self.assertIn('0 agent / 0 writer slots free', line)
                self.assertIn(reason, line)
        self.w.api.mem = None
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        del m['diskFloor']
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(self.w.api.notified, [])

    def test_disk_hold_only_looks_up_an_interrupted_start_and_retries_the_alert(self):
        self.cfg['idleAlarm'] = {'enabled': False}
        self.cfg['machines']['north']['diskFloor'] = {'mount': '/work', 'oneAgentMb': 4096, 'stopMb': 2048}
        self.windows_north(age=120, diskFreeMb={'/work': 5000})
        self.item('w1', machines=['north'])
        with patch.object(self.w.api, 'start', side_effect=Crash), self.assertRaises(Crash):
            self.run_filler()
        self.write('state/disk.json', '')
        self.windows_north(diskFreeMb={'/work': 0})
        self.w.api.notify_refuse = 'busy'
        self.run_filler()
        self.assertTrue(self.w.api.starts[-1]['lookupOnly'])
        self.assertEqual(self.started_ids(), [])
        self.w.api.notify_refuse = None
        self.run_filler()
        self.windows_north(age=121, diskFreeMb={'/work': 5000})
        self.run_filler()
        self.assertEqual(len(self.w.api.notified), 1)
        self.assertEqual(self.started_ids(), [])
        self.windows_north(diskFreeMb={'/work': 5000})
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(len(self.w.api.notified), 2)

    def test_local_disk_floor_never_uses_the_volume_under_a_missing_mount(self):
        self.cfg['machines']['local']['diskFloor'] = {'mount': '/work', 'oneAgentMb': 4096, 'stopMb': 2048}
        self.item('w1', machines=['local'])
        with patch('os.path.ismount', return_value=False):
            self.run_filler()
        self.assertEqual(self.started_ids(), [])
        with patch('os.path.ismount', return_value=True), patch('shutil.disk_usage') as usage:
            usage.return_value.free = 2048 * 1024 * 1024 - 1
            self.run_filler()
            self.assertEqual(self.started_ids(), [])
            usage.return_value.free += 1
            self.run_filler()
            self.assertEqual(self.started_ids(), ['w1'])

    def test_a_start_in_wsl_leaves_the_pcs_own_floor_free_and_its_file_cache_counts_as_free(self):
        self.cfg['machines'] = {'wsl': {'environmentId': 'env-wsl', 'host': 'pc'},
                                'win': {'environmentId': 'env-win', 'host': 'pc', 'memoryFloorMb': 3072}}
        self.cfg['usage']['remoteAccounts'] = {e: {'claudeAgent': 'claude-north'} for e in ('env-wsl', 'env-win')}
        self.w.api.link_status = {'env-wsl': 'reachable', 'env-win': 'reachable'}
        wsl, win = {'availableMb': 9000, 'totalMb': 15872}, {'availableMb': 4000, 'totalMb': 32768,
                                                              'labels': ['os:windows']}

        def why(name, **cfg):
            self.cfg['hosts'] = {'pc': cfg}
            self.w.api.mem = {'env-wsl': wsl, 'env-win': win}
            f = sf.Filler(self.cfg, self.w)
            f.read_pending([])
            left, refused = f.mem_room(name, {'kind': 'writer'})
            self.assertEqual(left is None, refused is not None)
            return refused or left
        # a writer takes 1536 MB: 4000 - 1536 is below the PC's 3072 MB, though the distro itself has 9000 MB free
        self.assertIn('its computer is low on memory (win: 4000 MB available', why('wsl'))
        wsl['fileCacheMb'] = 7600       # an older T3 says none (above); this much the start takes from its own cache
        self.assertEqual(why('wsl'), 4000 - 3072)
        self.old_record('r0', 5, task='t0', machine='win')      # a start on the Windows side still to come
        self.assertIn('1536 MB pending', why('wsl'))
        win['availableMb'], wsl['availableMb'] = 8000, 3000
        self.assertEqual(why('wsl'), 3000 - 1536 - 1024)       # Windows starts do not use the distro's memory
        win['availableMb'], wsl['availableMb'] = 4000, 9000
        os.remove(os.path.join(self.q, 'started', 'r0.json'))
        self.assertIn('win low on memory', why('win'))          # Windows has nothing of that cache
        # which machine reads the whole PC: its label or tier (then a fresh reading), or memoryOf, which must give one
        win.update(labels=[], capacityTier=sf.WINDOWS_TIER, sampledAt=int(NOW.timestamp() * 1000))
        self.assertEqual(why('wsl'), 4000 - 3072)
        win['sampledAt'] -= 600_000
        self.assertIn('win memory reading is not from the last', why('wsl'))
        del win['capacityTier']
        self.assertEqual(why('wsl'), 9000 - 1536 - 1024)
        self.assertEqual(why('wsl', memoryOf='win'), 4000 - 3072)
        win.clear()
        win['error'] = 'unreachable'
        self.assertIn('the free memory of its computer is not known', why('wsl', memoryOf='win'))
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])

    def test_machines_of_one_host_share_its_memory_and_its_caps(self):
        for m in self.cfg['machines'].values():
            m['host'] = 'desk'
        self.w.api.mem['env-north']['availableMb'] = 8000     # both read the one computer's memory
        for i in range(1, 9):
            self.item(f'w{i}', mtime=1000 + i)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w2', 'w3', 'w4'])      # (8000 - 1024) / 1536, not twice that
        self.assertTrue(any('waiting w5' in l and 'local low on memory' in l and 'north low on memory' in l
                            for l in self.log_lines()))

        self.setUp()
        for m in self.cfg['machines'].values():
            m['host'] = 'desk'
        self.cfg['hosts'] = {'desk': {'maxAgents': 3, 'maxWriters': 1}}
        self.w.api.live = [{'taskId': 't0', 'status': 'running', 'live': True, 'environmentId': 'env-north'}]
        self.old_record('r0', 600, task='t0', kind='lens', machine='north')
        self.item('w1')
        self.item('w2', priority=-1)
        for i in (1, 2):
            self.item(f'o{i}', kind='other', priority=-2, mtime=1000 + i)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['o1', 'r0', 'w1'])            # 3 agents there, 1 of them a writer
        self.assertTrue(any('waiting w2' in l and 'its host desk has no writer slot' in l for l in self.log_lines()))

    def test_status_shows_which_rule_holds_the_host(self):
        path = self.pc_says('in use', why='GameWindow')
        self.cfg['hosts'] = {'desk': {'inUse': {'file': path}}}
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('host desk in use (GameWindow)', out.getvalue())

    def test_a_pc_in_use_takes_no_writer_on_any_of_its_machines_and_light_agents_only_by_its_config(self):
        path = self.pc_says('in use')
        self.cfg['hosts'] = {'desk': {'inUse': {'file': path, 'lightAgents': True}}}
        self.item('w1')
        self.item('big', kind='other', capacityMb=2000)      # not a writer, but heavy
        self.item('o1', kind='other', priority=-2)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['o1'])
        why = [l for l in self.log_lines() if 'waiting w1' in l]
        self.assertTrue('local: its host desk is in use' in why[0] and 'north: its host desk is in use' in why[0], why)
        self.windows_north(availableMb=60000)                  # a Windows machine's free memory never overrules it
        self.run_filler()
        self.assertNotIn('w1', self.started_ids())

        self.cfg['hosts']['desk']['inUse'] = {'file': path}    # lightAgents is off unless the config says so
        self.item('o2', kind='other')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['o1'])

        # nobody can tell (no report, a broken one) and free for a moment only: as in use, light agents too
        for spoil in (lambda: os.unlink(path), lambda: open(path, 'w').close(), lambda: self.pc_says('unknown'),
                      lambda: self.pc_says('free', settled=False)):
            spoil()
            self.run_filler()
            self.assertEqual(self.started_ids(), ['o1'])
        self.pc_says('free')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['big', 'o1', 'o2', 'w1'])

    def test_also_start_when_takes_the_named_states_and_never_in_use(self):
        path = self.pc_says('in use')
        self.item('w1')
        for also, says in ((['settling', 'unknown'], lambda: None), (['unknown'], lambda: self.pc_says('free', settled=False)),
                           (['settling'], lambda: self.pc_says('unknown'))):
            self.cfg['hosts'] = {'desk': {'inUse': {'file': path, 'alsoStartWhen': also}}}
            says()
            self.run_filler()
            self.assertEqual(self.started_ids(), [])
        self.cfg['hosts']['desk']['inUse']['alsoStartWhen'] = ['unknown']
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.item('w2')
        self.cfg['hosts']['desk']['inUse']['alsoStartWhen'] = ['settling']
        self.pc_says('free', settled=False)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w2'])

    def test_a_pc_that_someone_sits_down_at_during_the_pass_gets_no_start(self):
        path = self.pc_says('free')
        self.cfg['hosts'] = {'desk': {'inUse': {'file': path}}}
        self.item('w1')
        with patch.object(sf.Filler, 'gate', lambda f, name, it: self.pc_says('in use') and None):
            self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertFalse(os.path.exists(os.path.join(self.state, 'inflight', 'w1.json')))     # no marker: any machine next

    def test_an_unclear_start_on_a_pc_in_use_is_looked_up_never_started(self):
        path = self.pc_says('free')
        self.cfg['hosts'] = {'desk': {'inUse': {'file': path}}}
        self.w.api.refuse_next = [('orchestration_error', 'stopped answering')]
        self.item('w1')
        self.run_filler()
        self.pc_says('in use')
        self.w.now = lambda: NOW + datetime.timedelta(hours=1)      # past its backoff
        self.run_filler()
        self.assertEqual([bool(b.get('lookupOnly')) for b in self.w.api.starts], [False, True])
        self.assertEqual(self.started_ids(), [])
        self.pc_says('free')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(len({b['requestId'] for b in self.w.api.starts}), 1)      # one request: never twice

    def test_an_unclear_writer_takes_a_writer_slot_of_its_host(self):
        for m in self.cfg['machines'].values():
            m['host'] = 'desk'
        self.cfg['hosts'] = {'desk': {'maxWriters': 1}}
        self.w.api.refuse_next = [('orchestration_error', 'stopped answering')]
        self.item('w1', priority=1)
        self.item('w2')
        self.run_filler()
        self.run_filler()                                    # in the run that asked, and in the next one
        self.assertEqual([b['task']['title'] for b in self.w.api.starts], ['Task w1'])
        self.assertTrue(any('waiting w2' in l and 'its host desk has no writer slot' in l for l in self.log_lines()))

    def test_a_wrong_host_or_wake_setting_refuses_the_config(self):
        ok = dict(self.cfg, machines={'local': {'host': 'desk'}, 'north': {'environmentId': 'env-north'}},
                  hosts={'desk': {'maxWriters': 2, 'roomFloorMb': 8192, 'memoryOf': 'local'}},
                  wake={'files': ['~/ended.json']})
        path = self.write('cfg.json', json.dumps(ok))
        self.assertEqual(sf.load_config(path)['wake']['files'], [os.path.expanduser('~/ended.json')])
        for bad in ({'maxAgentsPerAccount': []}, {'maxAgentsPerAccount': {'bad id': 1}},
                    {'maxAgentsPerAccount': {'example': True}}, {'maxAgentsPerAccount': {'example': -1}},
                    {'maxAgentsPerAccount': {'example': 1.5}}, {'hosts': {'dsk': {'maxWriters': 2}}}, {'hosts': {'desk': {'maxWriter': 2}}},
                    {'hosts': {'desk': {'maxAgents': '2'}}}, {'hosts': {'desk': {'inUse': None}}},
                    {'hosts': {'desk': {'inUse': {'file': 'desk.json'}}}},
                    {'hosts': {'desk': {'roomFloorMb': '8192'}}}, {'hosts': {'desk': {'memoryOf': 'north'}}},
                    {'hosts': {'desk': {'inUse': {'file': '/x', 'alsoStartWhen': ['in use']}}}},
                    {'hosts': {'desk': {'inUse': {'file': '/x', 'lightAgent': True}}}}, {'machines': {'local': {'host': ''}}, 'hosts': {}},
                    {'wake': []}, {'wake': {'files': ['ended.json']}}, {'wake': {'waitSeconds': 0}}):
            with self.subTest(bad), self.assertRaises(sf.ConfigError):
                sf.load_config(self.write('cfg.json', json.dumps(dict(ok, **bad))))

    def test_each_machines_learned_cost_places_its_writers_this_ones_from_its_kit_a_linked_ones_from_its_reading(self):
        self.w.learned = {'writer': 2048}
        self.w.api.mem['env-north']['learnedCostMb'] = {'agent-writer': 2400}
        for i in range(1, 9):
            self.item(f'w{i}', mtime=1000 + i)
        self.run_filler()
        # local: 8000 - 1024 kept free fits 3 x 2048 (its kit); north: 6000 - 1024 fits 2 x 2400 (its reading),
        # its first start pending at 2400 too, not at the cold 1536
        self.assertEqual(sorted(self.machine_of(i) for i in self.started_ids()), ['local'] * 3 + ['north'] * 2)
        self.assertTrue(any('waiting w6:' in l and '2048 MB needed' in l and '2400 MB needed' in l
                            for l in self.log_lines()))
        self.assertEqual(self.w.learned_reads, 1)         # once per pass (the World keeps it for the run)

    def test_a_learned_cost_below_the_cold_one_never_lowers_it(self):
        # the kit's writer cost is the agent alone (768 MB cold, it can learn down to 384); the 1536 MB here is a
        # writer with its tests, which the kit counts as separate heavy jobs
        self.w.learned = {'writer': 384, 'light': 100}
        for i in range(1, 9):
            self.item(f'w{i}')
        self.run_filler()
        # local: 8000 - 1024 kept free fits 4 x 1536; north 6000 - 1024 fits 3 x 1536: as with no learned cost
        self.assertEqual(sorted(self.machine_of(i) for i in self.started_ids()), ['local'] * 4 + ['north'] * 3)

    def test_a_config_cost_is_a_floor_a_learned_one_only_raises_it(self):
        self.cfg['memory']['costMb'] = {'writer': 2000}
        self.w.learned = {'writer': 1024}
        for i in range(1, 9):
            self.item(f'w{i}')
        self.run_filler()
        # local: 6976 fits 3 x 2000 (config; not 6 x 1024 learned); north: 4976 fits 2 x 2000
        self.assertEqual(sorted(self.machine_of(i) for i in self.started_ids()), ['local'] * 3 + ['north'] * 2)
        self.w.learned = {'writer': 2500}
        f = sf.Filler(self.cfg, self.w)
        self.assertEqual(f.cost_mb({'kind': 'writer'}, 'local'), 2500)     # a higher learned cost raises it
        self.assertEqual(f.cost_mb({'kind': 'writer'}, 'north'), 2000)     # no reading there yet: the config
        # a linked machine's learned cost, from its reading: the same rule, and only a whole number above 0 counts
        for sent, cost in ((2500, 2500), (1024, 2000), (True, 2000), ('2600', 2000), (2600.5, 2000), (-1, 2000)):
            f.readings['north'] = {'availableMb': 6000, 'learnedCostMb': {'agent-writer': sent}}
            self.assertEqual(f.cost_mb({'kind': 'writer'}, 'north'), cost, sent)
        f.readings['north'] = {'availableMb': 6000, 'learnedCostMb': ['agent-writer', 2500]}
        self.assertEqual(f.cost_mb({'kind': 'writer'}, 'north'), 2000)

    def test_the_kit_is_read_once_per_run_however_many_passes(self):
        reads = []
        with patch.object(sf, 'read_learned_costs', lambda: reads.append(1) or {'writer': 2048}):
            w = sf.World(self.cfg)
            for _ in range(sf.RERUNS + 1):
                self.assertEqual(sf.Filler(self.cfg, w).cost_mb({'kind': 'writer'}, 'local'), 2048)
        self.assertEqual(len(reads), 1)       # a slow kit costs its timeout once under the lock, not once a pass

    def heavy(self, script):
        path = self.write('kit/heavy', '#!/bin/sh\n' + script)
        os.chmod(path, 0o755)
        return path

    def test_the_kits_learned_costs_are_read_per_kind_also_when_it_does_not_fit_now(self):
        heavy = self.heavy('[ "$1 $2" = "facts --kind" ] || exit 2\n'
                           'case "$3" in\n'
                           '  agent-writer) echo \'{"memory": {"costMb": 2048}}\'; exit 75 ;;\n'   # does not fit now
                           '  agent-light) echo \'{"memory": {"costMb": 384}}\' ;;\n'
                           'esac\n')
        self.assertEqual(sf.read_learned_costs(heavy), {'writer': 2048, 'light': 384})

    def test_a_slow_kit_falls_back_to_the_cold_cost(self):
        heavy = self.heavy('exec sleep 5\n')
        t = time.monotonic()
        self.assertEqual(sf.read_learned_costs(heavy, timeout=0.3), {})
        self.assertLess(time.monotonic() - t, 3)

    def test_a_broken_kit_answer_falls_back_to_the_cold_cost(self):
        deep = self.write('kit/deep.json', '[' * 200000)          # json raises RecursionError, not ValueError
        for body in ('echo not json', 'echo \'{"memory": {"costMb"\'', f'cat {deep}', 'echo []',
                     'echo \'{"memory": [1]}\'', 'exit 1'):
            with self.subTest(body):
                self.assertEqual(sf.read_learned_costs(self.heavy(body + '\n')), {})

    def test_a_cost_that_is_not_a_whole_number_above_0_falls_back_to_the_cold_cost(self):
        for cost in ('true', '"2048"', '2048.5', '0', '-512', 'null'):
            with self.subTest(cost):
                heavy = self.heavy(f"echo '{{\"memory\": {{\"costMb\": {cost}}}}}'\n")
                self.assertEqual(sf.read_learned_costs(heavy), {})

    def test_an_older_or_missing_kit_falls_back_to_the_cold_cost(self):
        heavy = self.heavy('echo \'{"kind": "agent-writer", "memory": {"availableMb": 8000}}\'\n')   # no costMb
        self.assertEqual(sf.read_learned_costs(heavy), {})
        self.assertEqual(sf.read_learned_costs(self.heavy("echo '{}'\n")), {})               # no memory at all
        self.assertEqual(sf.read_learned_costs(os.path.join(self.tmp, 'kit', 'gone')), {})

    def test_no_count_cap_without_max_agents(self):
        self.w.local_memory['availableMb'] = 64000
        self.w.api.mem = {}
        for i in range(1, 13):
            self.item(f'l{i}', kind='other')
        self.run_filler()
        self.assertEqual(len(self.started_ids()), 12)     # 12 light starts, more than any old cap

    def test_an_old_config_with_max_agents_keeps_its_count_and_memory_still_limits(self):
        self.cfg['machines']['local']['maxAgents'] = 1
        self.cfg['machines']['north']['maxAgents'] = 5
        self.w.api.mem['env-north']['availableMb'] = 3000     # one writer fits there by memory
        for i in range(1, 5):
            self.item(f'w{i}')
        self.run_filler()
        self.assertEqual(sorted(self.machine_of(i) for i in self.started_ids()), ['local', 'north'])
        self.assertTrue(any('local full (1/1 agents)' in l for l in self.log_lines()))

    def test_a_local_reading_that_fails_skips_only_this_machine_for_the_pass(self):
        self.w.local_memory = OSError('/proc/meminfo: no such file')
        for i in range(1, 5):
            self.item(f'w{i}', mtime=1000 + i)
        self.run_filler()
        self.assertEqual([self.machine_of(i) for i in self.started_ids()], ['north'] * 3)
        self.assertTrue(any('waiting w4: no machine has room (local memory unreadable' in l for l in self.log_lines()))
        self.w.local_memory = {'availableMb': 8000, 'swapFreeMb': 4000, 'swapTotalMb': 4096, 'pressure': 'none'}
        self.run_filler()
        self.assertEqual(self.machine_of('w4'), 'local')     # read again next pass, never taken as full after it

    def test_a_linked_machine_whose_reading_fails_is_skipped_for_the_pass_and_its_read_times_are_kept(self):
        self.w.local_memory['availableMb'] = 2000           # nothing fits here
        self.w.api.mem = {'env-north': {'error': 'no answer in 3 seconds', 'readMs': 3000}}
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('north memory unreadable (no answer in 3 seconds)' in l for l in self.log_lines()))
        self.assertEqual(self.w.api.mem_asked, [['env-north']] * 2)      # once more at once
        self.w.api.mem = {'env-north': {'availableMb': 6000, 'pressure': 'none', 'readMs': 400}}
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'north')
        # each pass's read time over the link is kept (an older T3 sends none: no line); status sums them, writes none
        path = os.path.join(self.state, 'link-latency.jsonl')
        with open(path) as f:
            rows = [json.loads(l) for l in f]
        self.assertEqual([(r['ms'], r.get('failed')) for r in rows],
                         [({'north': 3000}, ['north']), ({'north': 400}, None)])
        self.w.api.mem['env-north']['readMs'] = 450
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('link read 450 ms now, median 400 / p95 3000 / max 3000 ms over 2 passes (1 failed)',
                      out.getvalue())
        del self.w.api.mem['env-north']['readMs']
        self.run_filler()
        with open(path) as f:
            self.assertEqual(len(f.read().splitlines()), 2)
        # past its size the file keeps its newer half
        for n in range(6):
            sf.append_link_latency(path, {'at': str(n), 'ms': {'north': n}}, max_bytes=200)
        with open(path) as f:
            kept = [json.loads(l)['ms']['north'] for l in f]
        self.assertEqual(kept, list(range(6 - len(kept), 6)))    # the older passes went, the newest stay in order

    def slow_then(self, *answers):
        """The linked machine's answers in order; the last one repeats."""
        left, ask = list(answers), functools.partial(FakeApi.memory, self.w.api)

        def memory(parent, envs):
            self.w.api.mem = {'env-north': left.pop(0) if len(left) > 1 else left[0]}
            return ask(parent, envs)
        self.w.api.memory = memory

    def test_a_slow_answer_is_asked_again_at_once_and_later_in_the_pass(self):
        slow, good = {'error': 'no answer in 3s'}, {'availableMb': 6000, 'pressure': 'none'}
        self.item('w1', machines=['north'])
        self.slow_then(slow, good)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        # both first asks fail; a start here takes time, and the next item finds the machine again
        clock = [NOW + datetime.timedelta(minutes=5)]
        self.w.now = lambda: clock[0]
        start = self.w.api.start

        def slow_start(body):
            clock[0] += datetime.timedelta(seconds=sf.READ_AGAIN_S)
            return start(body)
        self.w.api.start = slow_start
        self.w.api.mem_asked.clear()
        self.slow_then(slow, slow, good)
        self.item('w2', priority=9)
        self.item('w3', priority=1, machines=['north'])
        self.run_filler()
        self.assertEqual((self.machine_of('w2'), self.machine_of('w3')), ('local', 'north'))
        self.assertEqual(len(self.w.api.mem_asked), 3)

    def test_a_slow_machine_is_placed_by_its_last_good_reading_only_while_that_is_fresh(self):
        path = os.path.join(self.state, 'readings.json')
        clock = [NOW]
        self.w.now = lambda: clock[0]
        self.w.api.mem['env-north'].update(availableMb=9000, sampledAt=int(NOW.timestamp() * 1000), capacityTier='full')
        self.item('w1', machines=['north'])
        self.run_filler()
        self.w.api.mem = {'env-north': {'error': 'no answer in 3s'}}
        self.item('w2', machines=['north'])
        clock[0] = NOW + datetime.timedelta(seconds=100)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w2'])
        with open(path) as f:
            kept = f.read()
        clock[0] = NOW + datetime.timedelta(seconds=121)
        self.item('w3', machines=['north'])
        self.run_filler()                                        # too old: nothing starts on it
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('last good reading 121 s ago (9000 MB available)', out.getvalue())
        self.assertIn('starts no writer now: north memory unreadable (no answer in 3s)', out.getvalue())
        self.assertIn('1 of 1 queued items may run there', out.getvalue())
        clock[0] = NOW + datetime.timedelta(seconds=100)
        for broken in (None, '', kept[:40], '[]', '{"north": 3}', '{"north": {"at": "x", "reading": {}}}'):
            with self.subTest(broken):
                if broken is None:
                    os.remove(path)
                else:
                    self.write(path, broken)
                self.run_filler()
                self.assertEqual(self.started_ids(), ['w1', 'w2'])

    def test_a_kept_reading_does_not_yet_hold_a_child_that_started_just_before_it(self):
        r = self.w.api.mem['env-north']
        r.update(capacityTier='full', sampledAt=int(NOW.timestamp() * 1000))
        self.old_record('a', 130, task='a', machine='north')
        self.w.api.live.append({'taskId': 'a', 'status': 'running', 'live': True})
        f = sf.Filler(self.cfg, self.w)
        f.read_pending(f.children())
        self.assertEqual(f.pending_mb('north'), 0)
        r['sampledAt'] -= 60_000                                 # 70 s after its start: not all of it is in there
        f = sf.Filler(self.cfg, self.w)
        f.read_pending(f.children())
        self.assertEqual(f.pending_mb('north'), 1536)

    def test_work_goes_first_to_a_machine_with_cpu_left(self):
        self.w.cpu_wait = lambda: 48.0                           # local has more memory, but no CPU to spare
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'north')
        self.w.api.mem['env-north']['cpuPercent'] = 97           # both busy: memory ranks them, as before
        self.item('w2')
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertEqual(out.getvalue().count('short of CPU'), 2)
        self.run_filler()
        self.assertEqual(self.machine_of('w2'), 'local')

    def test_the_cpu_wait_is_the_last_minutes_some_line(self):
        psi = self.write('proc/pressure/cpu', 'some avg10=63.00 avg60=47.59 avg300=46.48 total=1\n'
                         'full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n')
        self.assertEqual(sf.read_cpu_wait(psi), 47.59)
        self.assertIsNone(sf.read_cpu_wait(self.write('proc/pressure/cpu', 'odd\n')))
        self.assertIsNone(sf.read_cpu_wait(psi + '.gone'))

    def test_an_item_that_starts_elsewhere_keeps_no_memory_here(self):
        self.cfg['machines']['local']['capacity'] = {'writer': {'command': ['cap', '1536'], 'mbArg': True}}
        self.w.capacity[('cap', '1536')] = (1, 'NOT OK\n')
        self.item('w1', priority=9)                              # refused here, starts on north
        self.item('w2', priority=1, machines=['local'])
        with self.frees_after(1, ('cap', '1536')):
            self.run_filler()
        self.assertEqual((self.machine_of('w1'), self.machine_of('w2')), ('north', 'local'))

    def test_an_older_t3_without_the_memory_route_waits_unless_it_keeps_a_count(self):
        self.w.local_memory['availableMb'] = 2000
        self.w.api.mem = None                                # 404: that T3 has no memory route
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        lines = self.log_lines()
        self.assertTrue(any("linked machines' memory unknown" in l for l in lines))
        self.assertTrue(any('north has no memory reading' in l for l in lines))
        self.cfg['machines']['north']['maxAgents'] = 1
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'north')     # placed by its count, as before

    def test_an_older_linked_t3_that_reports_no_memory_is_placed_by_its_count(self):
        self.w.local_memory['availableMb'] = 2000
        self.w.api.mem = {'env-north': {'error': 'no memory in its answer', 'noMemory': True}}
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])               # no cap there: it waits
        self.assertTrue(any('north has no memory reading' in l for l in self.log_lines()))
        self.cfg['machines']['north']['maxAgents'] = 1
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'north')     # its count decides, as for an older parent server

    def test_a_live_writer_past_settle_still_reserves_its_cost_until_its_task_ends(self):
        self.w.api.mem = {}
        self.cfg['machines']['north']['offline'] = True
        for i in range(4):                                   # 4 writers started 130 s ago, still running
            self.old_record(f'old{i}', 130, task=f't-old{i}')
            self.w.api.live.append({'taskId': f't-old{i}', 'status': 'running', 'live': True,
                                    'environmentId': None})
        for i in range(1, 9):
            self.item(f'w{i}', mtime=1000 + i)
        self.run_filler()
        # 8000 MB available, 4 x 1536 MB still to come, 1024 MB kept free: no room for a fifth writer
        new = lambda: [i for i in self.started_ids() if not i.startswith('old')]
        self.assertEqual(new(), [])
        self.assertTrue(any('local low on memory (8000 MB available, 6144 MB pending' in l for l in self.log_lines()))
        for c in self.w.api.live[:2]:                       # two of them end: their cost is free again
            c.update(status='completed', live=False)
        self.run_filler()
        self.assertEqual(new(), ['w1', 'w2'])                # 8000 - 2 x 1536 - 1536 - 1024 = 2368, then 832

    def test_local_gate_covers_only_settled_children_of_any_provider(self):
        self.cfg['machines']['local']['capacity'] = {'writer': {'command': ['cap', '1536']}}
        self.w.api.live = [{'taskId': 'task-old', 'status': 'running', 'live': True}]
        for provider, ago, tier, kind, mb in (
            ('claude', 130, 'full', 'writer', 0),
            ('codex', 130, 'full', 'writer', 0),
            ('antigravity', 130, 'full', 'writer', 0),
            (None, 130, 'full', 'writer', 0),
            ('codex', 30, 'full', 'writer', 1536),
            ('claude', 130, None, 'writer', 1536),
            ('claude', 130, 'machine', 'writer', 1536),
            ('claude', 130, 'full', 'lens', 1536),
        ):
            with self.subTest(provider=provider, ago=ago, tier=tier, kind=kind):
                self.w.local_memory['kitTier'] = tier
                self.old_record('old', ago, provider=provider)
                f = sf.Filler(self.cfg, self.w)
                f.read_pending(f.children())
                self.assertEqual(f.pending_mb('local', kind), mb)
        self.write('queue/started/old.json', json.dumps({'machine': 'local', 'kind': 'writer', 'taskId': 'task-old'}))
        f = sf.Filler(self.cfg, self.w)
        f.read_pending(f.children())
        self.assertEqual(f.pending_mb('local'), 1536)  # no start time, so it cannot be known to have settled

    def test_linked_children_share_one_allowance_only_while_the_reading_is_fresh(self):
        self.cfg['machines']['north']['memoryFloorMb'] = 2048
        self.w.api.mem['env-north'].update(availableMb=5646, sampledAt=int(NOW.timestamp() * 1000))
        for task in ('a', 'b'):
            self.old_record(task, 130, task=task, machine='north')
            self.w.api.live.append({'taskId': task, 'status': 'running', 'live': True})

        def restart():
            f = sf.Filler(self.cfg, self.w)
            f.read_pending(f.children())
            return f

        f = restart()
        self.assertEqual(f.mem_room('north', {'kind': 'writer'}), (526, None))  # 5646 - 1536 - 1536 - 2048
        self.old_record('a', 130, task='a', machine='north', capacityMb=3072)
        self.old_record('new', 30, task='new', machine='north')
        self.assertEqual(restart().pending_mb('north'), 3072 + 1536)  # largest settled cost plus a recent start
        r = self.w.api.mem['env-north']
        r['capacityTier'] = 'full'
        self.assertEqual(restart().pending_mb('north'), 1536)
        self.cfg['machines']['north']['noKitByDesign'] = True
        r['capacityTier'] = 'none'
        self.assertEqual(restart().pending_mb('north'), 3072 + 1536)
        del r['capacityTier']
        self.assertEqual(restart().pending_mb('north'), 3072 + 1536)
        r.update(capacityTier='full', sampledAt=r['sampledAt'] - 600_000)
        self.assertEqual(restart().pending_mb('north'), 6144)
        del r['sampledAt']
        self.assertEqual(restart().pending_mb('north'), 6144)

    def test_linked_gate_uses_the_reading_for_all_settled_providers(self):
        self.cfg['machines']['north']['memoryFloorMb'] = 3072
        for task, cost in (('claude', 3072), ('codex', 1536), ('antigravity', 1536), ('other', 1536)):
            self.old_record(task, 130, task=task, machine='north', provider=task, capacityMb=cost)
            self.w.api.live.append({'taskId': task, 'status': 'running', 'live': True})
        for tier in sf.GATE_TIERS:
            with self.subTest(tier=tier):
                self.w.api.mem['env-north'].update(
                    availableMb=11471, capacityTier=tier, sampledAt=int(NOW.timestamp() * 1000)
                )
                f = sf.Filler(self.cfg, self.w)
                f.read_pending(f.children())
                self.assertEqual(f.mem_room('north', {'kind': 'writer'}), (6863, None))  # 11471 - 1536 - 3072

    def test_a_live_writer_under_the_old_parent_still_reserves_its_cost_after_a_handover(self):
        self.w.api.mem = {}
        self.cfg['machines']['north']['offline'] = True
        old = []
        for i in range(4):                                   # 4 writers started 130 s ago under the old parent
            self.old_record(f'old{i}', 130, task=f't-old{i}')
            rec = os.path.join(self.q, 'started', f'old{i}.json')
            with open(rec) as f:
                d = json.load(f)
            d['parentThreadId'] = 'old-parent'
            with open(rec, 'w') as f:
                json.dump(d, f)
            old.append({'taskId': f't-old{i}', 'status': 'running', 'live': True, 'environmentId': None})
        self.w.api.others = {'old-parent': old}
        for i in range(1, 9):
            self.item(f'w{i}', mtime=1000 + i)
        self.run_filler()
        # the same as under the current parent: 8000 MB, 4 x 1536 MB still to come, 1024 MB kept free
        new = lambda: [i for i in self.started_ids() if not i.startswith('old')]
        self.assertEqual(new(), [])
        self.assertTrue(any('local low on memory (8000 MB available, 6144 MB pending' in l for l in self.log_lines()))
        for c in old[:2]:                                    # two of them end: their cost is free again
            c.update(status='completed', live=False)
        self.run_filler()
        self.assertEqual(new(), ['w1', 'w2'])

    def test_a_reservation_counts_until_it_settles_and_a_crash_left_one_expires(self):
        self.w.local_memory['availableMb'] = 3000           # one writer: 3000 - 1536 - 1024 = 440
        self.w.api.mem = {}
        self.cfg['machines']['north']['offline'] = True
        cases = {'young': (30, 'task-old'),                  # started 30 s ago: not in the reading yet
                 'settled': (200, 'task-old'),               # older than settleSeconds (120): only real use counts
                 'future': (-600, 'task-old'),               # a wrong clock 10 min ahead never blocks for ever
                 'ended': (30, 'task-done')}                 # its task ended: its memory is free again
        for case, (ago, task) in cases.items():
            with self.subTest(case):
                shutil.rmtree(os.path.join(self.q, 'started'), True)
                self.old_record('old', ago, task=task)
                self.w.api.live = [{'taskId': 'task-done', 'status': 'completed', 'live': False}]
                self.item('w-' + case)
                self.run_filler()
                self.assertEqual('w-' + case in self.started_ids(), case != 'young')
                if case == 'young':
                    self.assertTrue(any('local low on memory (3000 MB available, 1536 MB pending' in l
                                        for l in self.log_lines()))
                    os.remove(os.path.join(self.q, 'w-young.json'))

    def test_a_start_cut_off_before_it_was_recorded_still_counts_as_pending(self):
        self.w.local_memory['availableMb'] = 3000
        self.w.api.mem = {}
        self.cfg['machines']['north']['offline'] = True
        self.item('w1')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.item('w2')
        self.w.now = lambda: NOW + datetime.timedelta(seconds=30)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])         # w1 found by its request id; its cost still pending
        self.assertEqual(len(self.w.api.by_request), 1)
        self.w.now = lambda: NOW + datetime.timedelta(seconds=200)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])         # w1's task still runs: its cost still counts
        for c in self.w.api.live:
            c['live'], c['status'] = False, 'completed'
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w2'])   # its task ended: the reading alone counts

    def test_a_start_with_no_clear_answer_counts_as_pending_on_its_machine(self):
        self.w.local_memory['availableMb'] = 3000
        self.w.api.mem = {}
        self.cfg['machines']['north']['offline'] = True
        self.item('w1')
        self.w.api.refuse_next = [('orchestration_error', 'local did not answer.')]
        self.run_filler()
        self.assertEqual(len(os.listdir(os.path.join(self.state, 'inflight'))), 1)    # its marker, no record
        self.item('w2')
        self.w.api.refuse_next = [('orchestration_error', 'local did not answer.')] * 3
        self.w.now = lambda: NOW + datetime.timedelta(seconds=30)
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertNotIn('w2', [b['task'].get('title', '')[-2:] for b in self.w.api.starts])
        self.assertTrue(any('waiting w2: no machine has room (local low on memory (3000 MB available, 1536 MB '
                            'pending' in l for l in self.log_lines()))

    def test_memory_pressure_and_low_swap_brake_a_machine(self):
        self.w.api.mem = {'env-north': {'availableMb': 60000, 'pressure': 'elevated'}}
        self.w.local_memory.update(swapFreeMb=300, pressure=None)     # low swap with pressure unknown waits
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        lines = self.log_lines()
        self.assertTrue(any('north memory pressure elevated' in l for l in lines))
        self.assertTrue(any('local low on swap (300 of 4096 MB free' in l for l in lines))

    def test_low_swap_without_memory_pressure_starts(self):
        # 12-18: full swap (cold pages of idle containers) beside plenty of available memory and no pressure held
        # every start; the machine rule counts swap only with memory pressure
        self.w.local_memory.update(swapFreeMb=0, pressure='none')
        self.w.api.mem = {'env-north': {'availableMb': 100, 'totalMb': 8192, 'pressure': 'none'}}   # no room there
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(self.machine_of('w1'), 'local')

    def test_a_linked_machines_pressure_none_never_passes_low_swap_as_calm(self):
        # a linked T3 reports 'none' also when it could not read PSI: only this machine's own 'none' is calm
        self.w.local_memory['availableMb'] = 100                                    # no room here
        self.cfg['machines']['north']['capacity'] = {
            'default': {'command': ['cap-north'], 'free': {'availableMb': 1024, 'swapfreeMb': 1024}}}
        self.w.capacity[('cap-north',)] = (1, 'available=6000MB swapfree=0MB\nNOT OK\n')
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('north low on memory (available=6000MB swapfree=0MB' in l for l in self.log_lines()))
        # t3-capacity's own level= there decides, on a linked machine too: ok is calm
        self.w.capacity[('cap-north',)] = (1, 'available=6000MB swapfree=0MB level=ok tier=full\nNOT OK\n')
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'north')

    def test_a_workflow_writer_goes_only_where_the_token_can_push_workflows(self):
        self.w.local_memory['availableMb'] = 60000          # local has the most room
        self.item('w1', needs=['workflowPush'])
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        lines = self.log_lines()
        self.assertTrue(any('local cannot push workflow files (its GitHub token has no workflow scope)' in l
                            for l in lines))
        self.assertTrue(any('north cannot push workflow files (no "github-scope:workflow" in its facts)' in l
                            for l in lines))
        self.w.api.mem['env-north']['labels'] = ['github-scope:workflow']
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'north')
        self.assertEqual(self.w.scope_reads, 1)              # measured once, then kept
        self.w.token_scopes = ['repo', 'workflow']
        self.item('w2', needs=['workflowPush'])
        self.w.now = lambda: NOW + datetime.timedelta(hours=7)   # past CAPS_TTL_S: asked again
        self.meter('claudeAgent', 40, age_min=-415)
        self.run_filler()
        self.assertEqual(self.machine_of('w2'), 'local')
        self.assertEqual(self.w.scope_reads, 2)

    def test_a_writer_or_capacity_item_goes_only_where_the_machines_own_capacity_gate_can_pass(self):
        self.w.local_memory['availableMb'] = 1500           # no room here: north is the only machine left
        self.w.api.mem['env-north']['capacityTier'] = 'none'     # its T3 reads no kit: its t3-capacity never says OK
        self.item('w1')
        self.item('o1', kind='other', capacityMb=2048)
        self.item('l1', kind='lens', machines=['north'])
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])         # a light item runs no gate: it goes as before
        self.assertTrue(any('waiting w1:' in l and "north's capacity gate cannot pass (its kit's tier: none)" in l
                            for l in self.log_lines()))
        self.assertTrue(any('waiting o1:' in l and "north's capacity gate cannot pass" in l for l in self.log_lines()))
        self.cfg['machines']['north'].update(noKitByDesign=True, maxAgents=5)
        r = self.w.api.mem['env-north']
        r.update(sampledAt=int(NOW.timestamp() * 1000))
        for tier in ('basic', 'unknown'):                    # never OK; or not read yet: it cannot say
            self.w.api.mem['env-north']['capacityTier'] = tier
            self.run_filler()
            self.assertEqual(self.started_ids(), ['l1'])
        r.update(capacityTier='none', sampledAt=r['sampledAt'] - 121_000)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])
        self.w.api.mem['env-north'] = {'capacityTier': 'none', 'noMemory': True, 'error': 'no memory'}
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1'])
        self.w.api.mem['env-north'] = r
        r.update(sampledAt=int(NOW.timestamp() * 1000))
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1', 'o1', 'w1'])
        r['capacityTier'] = 'macos'
        self.item('w2')
        r['availableMb'] = 10000
        self.run_filler()
        self.assertEqual({i: self.machine_of(i) for i in self.started_ids()}, {'l1': 'north', 'w1': 'north',
                                                                                'w2': 'north', 'o1': 'north'})

    def windows_north(self, **reading):
        """north runs Windows and says so; its memory was read `age` seconds ago (None: it does not say when)."""
        age = reading.pop('age', 5)
        at = {} if age is None else {'sampledAt': int((NOW.timestamp() - age) * 1000)}
        self.w.api.mem['env-north'] = dict({'availableMb': 6000, 'pressure': 'none', 'capacityTier': 'windows'}, **at,
                                           **reading)

    def test_a_windows_machine_takes_writers_and_measured_items_while_its_free_memory_lasts(self):
        # No memoryFloorMb there and no capacityMb on the writers: the default floor (1024) and writer cost (1536).
        self.windows_north(availableMb=1024 + 2 * 1536 + 700)
        for iid in ('w1', 'w2', 'w3'):
            self.item(iid, machines=['north'])
        self.item('o1', kind='other', capacityMb=701, priority=-1, machines=['north'])
        self.run_filler()                                    # one pass, one reading: both starts count
        self.assertEqual(self.started_ids(), ['w1', 'w2'])
        waits = {i: next(l for l in self.log_lines() if f'waiting {i}:' in l) for i in ('w3', 'o1')}
        self.assertIn('north low on memory (4796 MB available, 3072 MB pending, 1536 MB needed, 1024 MB kept free)',
                      waits['w3'])
        self.assertIn('3072 MB pending, 701 MB needed', waits['o1'])
        self.item('o2', kind='other', capacityMb=700, machines=['north'])
        self.run_filler()                                    # the next pass still counts both
        self.assertEqual(self.started_ids(), ['o2', 'w1', 'w2'])

    def test_a_windows_machine_without_a_fresh_memory_reading_takes_nothing_that_needs_memory(self):
        self.cfg['machines']['north']['maxAgents'] = 5       # a count cap never stands in for the reading
        self.item('w1', machines=['north'])
        self.item('o1', kind='other', capacityMb=700, machines=['north'])
        old = 'north memory reading is not from the last 120 s'
        for reading, why in (({'availableMb': 1700}, 'north low on memory (1700 MB available'), ({'age': 121}, old),
                             ({'age': -61}, old), ({'age': None}, 'north memory reading has no time'),
                             ({'availableMb': None}, 'north memory unreadable'),
                             ({'availableMb': None, 'noMemory': True, 'error': 'no memory in its answer'},
                              'north memory unreadable (no memory in its answer)')):
            with self.subTest(reading=reading):
                self.windows_north(**reading)
                self.run_filler()
                self.assertEqual(self.started_ids(), [])
                for iid in ('w1', 'o1'):
                    self.assertIn(why, [l for l in self.log_lines() if f'waiting {iid}:' in l][-1])
        self.windows_north(age=120)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['o1', 'w1'])

    def test_an_os_need_goes_only_where_the_measured_system_matches(self):
        self.w.local_memory['availableMb'] = 60000          # local has the most room, but runs linux
        self.item('m1', needs=['os:macos'])
        self.item('l1', needs=['os:linux'], machines=['north'])
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        lines = self.log_lines()
        self.assertTrue(any('local runs linux; the item needs macos' in l for l in lines))
        self.assertTrue(any('north does not say its system (no "os:" label in its facts); the item needs macos' in l
                            for l in lines))
        self.w.api.mem['env-north'] = {'error': 'no answer in 3s'}      # not read: its system is not the reason
        self.run_filler()
        self.assertTrue(any('waiting l1:' in l and 'north memory unreadable (no answer in 3s)' in l
                            and 'does not say its system' not in l for l in self.log_lines()))
        self.w.api.mem['env-north'] = {'availableMb': 6000, 'pressure': 'none', 'labels': ['os:macos']}
        self.run_filler()
        self.assertEqual(self.machine_of('m1'), 'north')
        self.assertFalse(os.path.exists(os.path.join(self.q, 'started', 'l1.json')))   # north says macos
        self.assertTrue(any('north runs macos; the item needs linux' in l for l in self.log_lines()))
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('; system linux', out.getvalue())
        self.assertIn('; system macos', out.getvalue())
        self.windows_north(labels=['os:windows'])            # a writer it has room for, but its brief needs linux
        self.item('w1', needs=['os:linux'], machines=['north'])
        self.run_filler()
        self.assertTrue(any('waiting w1:' in l and 'north runs windows; the item needs linux' in l
                            for l in self.log_lines()))
        self.assertEqual([sf.local_system(p) for p in ('linux', 'darwin', 'win32', 'sunos5')],
                         ['linux', 'macos', 'windows', None])

    def test_unknown_token_scopes_are_asked_again_in_minutes_not_hours(self):
        self.w.api.mem = {}
        self.w.token_scopes = None
        self.item('w1', needs=['workflowPush'])
        self.run_filler()
        self.assertTrue(any('local cannot say whether it can push workflow files (push probe: no answer)' in l
                            for l in self.log_lines()))
        self.w.token_scopes = ['workflow']
        self.w.now = lambda: NOW + datetime.timedelta(minutes=11)
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'local')
        self.assertEqual(self.w.scope_reads, 2)

    def test_a_writer_whose_brief_names_workflows_skips_a_machine_that_cannot_and_lands_on_one_that_can(self):
        self.w.local_memory['availableMb'] = 60000          # local has the most room, but cannot push workflows
        self.w.api.mem['env-north']['labels'] = ['github-scope:workflow']
        self.item('w1')
        self.write('briefs/w1.md', 'Fix the cache step in .github/workflows/ci.yml.\n')
        self.item('w2')
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'north')
        self.assertEqual(self.machine_of('w2'), 'local')    # a brief that names no workflow goes by room alone

    def test_a_writer_whose_pr_changes_workflows_waits_while_no_machine_can_push_them(self):
        self.w.prs[7] = dict(green(), files=['.github/workflows/ci.yml'])
        self.item('w1', pr=7)
        self.run_filler()
        self.assertEqual(self.started_ids(), [])            # waits: placed nowhere it must fail
        self.assertTrue(any('north cannot push workflow files' in l for l in self.log_lines()))
        self.w.token_scopes = ['repo', 'workflow']
        self.write('state/capabilities.json', '{}')         # measured again (as after a token change)
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'local')

    def test_a_new_token_or_an_old_record_without_the_answer_is_measured_again(self):
        self.w.api.mem = {}
        self.write('state/capabilities.json', json.dumps({'local': {'scopes': ['repo', 'workflow'],
                                                                    'at': NOW.timestamp()}}))
        self.item('w1', needs=['workflowPush'])
        self.run_filler()
        self.assertEqual(self.started_ids(), [])            # the old record said yes; measured again: no
        self.assertEqual(self.w.scope_reads, 1)
        self.w.token_scopes = ['repo', 'workflow']
        self.run_filler()
        self.assertEqual(self.started_ids(), [])            # same token: the record is kept, not asked again
        self.w.token_fp = 'sha256:bbbbbbbbbbbb'
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'local')    # another token: measured again at once
        self.assertEqual(self.w.scope_reads, 2)
        with open(os.path.join(self.state, 'capabilities.json')) as f:
            rec = json.load(f)['local']
        self.assertEqual(rec, {'canPushWorkflows': True, 'how': 'token scopes', 'token': 'sha256:bbbbbbbbbbbb',
                               'at': NOW.timestamp()})

    def test_a_token_without_scopes_is_measured_by_the_push_probe(self):
        self.w.api.mem = {}
        self.w.token_scopes = None                          # a fine-grained token: gh api -i / lists no scopes
        self.w.probe_answer = False
        self.item('w1', needs=['workflowPush'])
        self.run_filler()
        self.assertEqual(self.w.probes, ['local'])
        self.assertTrue(any('local cannot push workflow files (GitHub refused its probe push' in l
                            for l in self.log_lines()))
        self.w.probe_answer = True
        self.w.now = lambda: NOW + datetime.timedelta(hours=7)
        self.meter('claudeAgent', 40, age_min=-415)
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'local')
        self.w.token_fp = None                              # gh has no token: unknown, so it cannot
        self.item('w2', needs=['workflowPush'])
        self.run_filler()
        self.assertNotIn('w2', self.started_ids())
        self.assertEqual(self.w.probes, ['local', 'local'])

    def test_git_pushing_with_another_credential_than_gh_is_measured_by_the_push_probe(self):
        # #1657: gh's scopes say nothing about the credential git pushes with (e.g. a GitHub App's token)
        self.w.api.mem = {}
        self.w.token_scopes = ['repo', 'workflow']
        self.w.gh_token_fp = 'sha256:cccccccccccc'
        self.w.probe_answer = False
        self.item('w1', needs=['workflowPush'])
        self.run_filler()
        self.assertEqual((self.started_ids(), self.w.scope_reads, self.w.probes), ([], 0, ['local']))

    def test_probe_workflows_measures_a_kept_answer_again_before_its_age_drops_the_label(self):
        path = self.write('cfg.json', json.dumps({'stateDir': self.state, 'repo': 'example/app'}))
        self.w.token_scopes = None
        self.w.probe_answer = True
        sf.probe_workflows(path, world=self.w, out=io.StringIO())
        self.w.now = lambda: NOW + datetime.timedelta(hours=5, minutes=30)   # a timer tick before the 6 h age
        sf.probe_workflows(path, world=self.w, out=io.StringIO())
        self.assertEqual(self.w.probes, ['this', 'this'])
        self.w.now = lambda: NOW + datetime.timedelta(hours=6, minutes=10)
        out = io.StringIO()
        sf.probe_workflows(path, label=True, world=self.w, out=out)
        self.assertIn('github-scope:workflow', out.getvalue())

    def test_the_machine_list_shows_whether_each_machine_can_push_workflows(self):
        self.w.api.mem['env-north']['labels'] = ['github-scope:workflow', 'github-token:sha256:cccccccccccc']
        self.write('state/capabilities.json', json.dumps({'local': {
            'canPushWorkflows': False, 'how': 'push probe', 'token': 'sha256:aaaaaaaaaaaa', 'at': NOW.timestamp()}}))
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        text = out.getvalue()
        self.assertIn('workflow push no (push probe, token sha256:aaaaaaaaaaaa, measured 2026-11-21T12:00:00Z)', text)
        self.assertIn('workflow push yes (its facts, token sha256:cccccccccccc)', text)
        self.assertEqual(self.w.probes, [])                 # status measures nothing

    def test_probe_workflows_label_prints_the_fingerprint_and_the_scope_only_for_the_measured_token(self):
        path = self.write('cfg.json', json.dumps({'stateDir': self.state, 'repo': 'example/app'}))
        self.w.token_scopes = None
        self.w.probe_answer = True

        def probe(*args, **kw):
            out = io.StringIO()
            return sf.probe_workflows(path, *args, world=self.w, out=out, **kw), out.getvalue()
        self.assertEqual(probe(label=True), (0, 'github-token:sha256:aaaaaaaaaaaa\n'))   # not measured yet
        self.assertEqual(self.w.probes, [])
        rc, line = probe()
        self.assertEqual((rc, self.w.probes), (0, ['this']))
        self.assertIn('this: workflow push yes (push probe, token sha256:aaaaaaaaaaaa', line)
        self.assertEqual(probe(label=True)[1], 'github-token:sha256:aaaaaaaaaaaa\ngithub-scope:workflow\n')
        self.w.token_fp = 'sha256:bbbbbbbbbbbb'             # a new token: no scope label until measured again
        self.assertEqual(probe(label=True)[1], 'github-token:sha256:bbbbbbbbbbbb\n')
        self.w.token_fp = 'sha256:aaaaaaaaaaaa'
        self.w.now = lambda: NOW + datetime.timedelta(hours=7)   # the same token's yes, past its age: no scope label
        self.assertEqual(probe(label=True)[1], 'github-token:sha256:aaaaaaaaaaaa\n')

    def test_a_writer_on_another_machine_is_told_to_push_early_and_how_to_save_refused_work(self):
        self.item('w-far', machines=['north'])
        self.item('w-here', machines=['local'])
        self.item('lens-far', kind='lens', machines=['north'])
        self.run_filler()
        tasks = {b['task']['title']: b['task']['task'] for b in self.w.api.starts if not b.get('lookupOnly')}
        it = sf.read_json(os.path.join(self.q, 'started', 'w-far.json'))
        explicit = sf.Filler(self.cfg, self.w).body(dict(it, delivery='push'), 'north', 'req', 'parent')
        self.assertEqual(explicit['task']['task'], tasks['Task w-far'])
        self.assertIn(sf.RESULT_RULE, tasks['Task w-far'])
        self.assertIn('Push your branch early and often', tasks['Task w-far'])
        self.assertIn('git push --force-with-lease="refs/heads/recovery/w-far:$old"', tasks['Task w-far'])
        self.assertIn('slot-filler restore w-far', tasks['Task w-far'])
        self.assertNotIn('Push safety', tasks['Task w-here'])        # its disk is this one: nothing is lost
        self.assertNotIn('Push safety', tasks['Task lens-far'])      # a lens pushes nothing

    def test_bundle_delivery_replaces_push_and_pr_instructions_on_either_machine(self):
        self.cfg['machines']['local']['inlineBrief'] = True  # placement decides delivery, even with an inline brief
        self.item('far', machines=['north'], delivery='bundle')
        self.item('here', machines=['local'], delivery='bundle')
        self.run_filler()
        tasks = {b['task']['title']: b['task']['task'] for b in self.w.api.starts if not b.get('lookupOnly')}
        here, far = tasks['Task here'], tasks['Task far']
        for prompt in (here, far):
            self.assertIn('Do not push, open a PR or write to GitHub', prompt)
            for part in ('Push safety', 'git push', 'recovery/', 'slot-filler restore', 'five short lines'):
                self.assertNotIn(part, prompt)
        for part in ('checkout path', 'branch', 'head SHA', 'until the parent confirms'):
            self.assertIn(part, here)
        for part in ('git bundle', 'base64', 't3_thread_send_attachments'):
            self.assertNotIn(part, here)
        for part in ('After the first commit', 'larger step', 't3_attachment_prepare_upload',
                     't3_thread_send_attachments', 'environmentId', 'threadId', 'clientRequestId',
                     'base SHA', 'head SHA', 'file name', 'SHA-256', 'older server'):
            self.assertIn(part, far)
        self.w.refs = [{'ref': 'refs/heads/recovery/far', 'object': {'sha': HEAD}}]
        self.run_filler()
        self.assertFalse(any('matching-refs' in c[1] for c in self.w.gh_calls))
        self.old_record('other', 60, machine='north')
        self.run_filler()
        self.assertTrue(any('matching-refs' in c[1] for c in self.w.gh_calls))
        self.assertEqual(self.w.api.notified, [])
        self.assertFalse(os.path.exists(os.path.join(self.state, 'capabilities.json')))

    def test_only_push_delivery_needs_a_machine_that_can_push_workflows(self):
        self.w.prs[7] = dict(green(), files=['.github/workflows/ci.yml'])
        for iid, fields in [('default', {}), ('bundle', {'delivery': 'bundle'})]:
            self.item(iid, machines=['north'], **fields)
            self.write(f'briefs/{iid}.md', 'Fix .github/workflows/ci.yml.\n')
        self.item('by-pr', machines=['north'], delivery='bundle', pr=7)
        self.item('by-prompt', machines=['north'], delivery='bundle', prompt='.github/workflows/ci.yml')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['bundle', 'by-pr', 'by-prompt'])
        self.assertTrue(any('waiting default:' in l and 'cannot push workflow files' in l for l in self.log_lines()))

    def test_a_child_on_windows_is_told_the_kits_commands_are_not_there(self):
        gone, tests = 'the commands `t3-capacity` and `heavy` do not exist here', 'Run only the tests you touched, one'
        self.item('w-kit', machines=['north'])
        self.run_filler()
        self.windows_north()
        self.item('w-win', machines=['north'])
        self.item('lens-win', kind='lens', machines=['north'])
        self.run_filler()
        tasks = {b['task']['title']: b['task']['task'] for b in self.w.api.starts if not b.get('lookupOnly')}
        self.assertEqual({t: (gone in x, tests in x) for t, x in tasks.items()},
                         {'Task w-kit': (False, False), 'Task w-win': (True, True), 'Task lens-win': (True, False)})
        self.assertGreater(tasks['Task w-win'].index(gone), tasks['Task w-win'].index('Your whole brief follows'))

    def test_a_recovery_branch_tells_the_parent_once_and_keeps_workflow_items_off_that_machine(self):
        self.w.api.mem['env-north']['labels'] = ['github-scope:workflow', 'github-token:sha256:cccccccccccc']
        self.write('queue/started/odd.json', '[]')
        self.run_filler()
        self.assertTrue(any('started/odd.json is not a JSON object' in l for l in self.log_lines()))
        self.write('queue/started/w0.json', json.dumps({'id': 'w0', 'kind': 'writer', 'machine': 'north',
                                                        'taskId': 'task-0', 'parentThreadId': 'thread-sub',
                                                        'startedAt': '2026-11-21T11:00:00Z'}))
        self.w.refs = [{'ref': 'refs/heads/recovery/w0', 'object': {'sha': 'a' * 40}},
                       {'ref': 'refs/heads/recovery/not-ours', 'object': {'sha': 'b' * 40}}]
        self.item('w1', needs=['workflowPush'])
        self.w.api.notify_refuse = 'slots_full'
        self.run_filler()
        self.assertEqual(self.w.api.notified, [])        # T3 did not take it: told on the next run
        self.w.api.notify_refuse = None
        self.run_filler()
        self.assertEqual([(p, r) for p, r, _ in self.w.api.notified], [('thread-sub', 'recovery:w0:' + 'a' * 12)])
        self.assertIn('run `slot-filler restore w0`', self.w.api.notified[0][2])
        self.assertNotIn('w1', self.started_ids())       # north's push was refused with the token it still has
        self.assertTrue(any('north cannot push workflow files (a push of its writer was refused' in l
                            for l in self.log_lines()))
        self.w.now = lambda: NOW + datetime.timedelta(minutes=6)
        self.run_filler()
        self.assertEqual(len(self.w.api.notified), 1)    # the same tip: told once
        self.w.api.mem['env-north']['labels'] = ['github-scope:workflow', 'github-token:sha256:dddddddddddd']
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'north')  # a new token there, measured yes: it may go again

    def test_an_item_written_while_a_pass_runs_gets_another_pass_at_once(self):
        self.item('w1')
        start = self.w.api.start

        def start_and_write(body):
            if not body.get('lookupOnly') and not os.path.exists(os.path.join(self.q, 'w2.json')):
                self.item('w2')                          # a trigger fires now and finds the lock taken
            return start(body)
        self.w.api.start = start_and_write
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1', 'w2'])

    def test_a_machine_that_goes_offline_between_reading_and_start_backs_off_then_is_skipped(self):
        self.w.local_memory['availableMb'] = 2000
        self.w.api.refuse['env-north'] = ('provider_unavailable', 'north is offline')
        self.item('w1')
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertTrue(any('north refused provider_unavailable' in l for l in self.log_lines()))
        self.w.api.link_status = {'env-north': 'unreachable'}
        del self.w.api.refuse['env-north']
        self.w.now = lambda: NOW + datetime.timedelta(minutes=20)
        self.meter('claudeAgent', 40, age_min=-15)
        self.meter('claude-north', 40, age_min=-15)
        asked = len(self.w.api.mem_asked)
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(len(self.w.api.mem_asked), asked)    # an offline machine's memory is not asked
        self.w.api.link_status = {}
        self.run_filler()
        self.assertEqual(self.machine_of('w1'), 'north')

    def test_an_empty_queue_starts_nothing_and_the_idle_alarm_counts_room_by_memory(self):
        self.cfg['idleAlarm'] = {'passes': 1}
        self.w.api.mem = {}
        self.cfg['machines']['north']['offline'] = True
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.w.api.starts, [])
        self.assertEqual(len(self.w.api.notified), 1)
        with open(os.path.join(self.state, 'idle.json')) as f:
            self.assertIn('by memory', f.read())

    def test_status_shows_the_memory_part(self):
        self.old_record('old', 30)
        self.w.api.live = [{'taskId': 'task-old', 'status': 'running', 'live': True}]
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('local: 1 agents, 1 writers live (T3), no count cap', out.getvalue())
        self.assertIn('memory 8000 MB available, 1536 MB pending, 1024 MB kept free, pressure none', out.getvalue())
        self.assertIn('north: 0 agents', out.getvalue())
        self.assertIn('a writer fits', out.getvalue().splitlines()[0])
        self.cfg['machines']['local']['capacity'] = {'writer': {'command': ['cap', '1536'], 'mbArg': True}}
        self.w.capacity[('cap', '1536')] = (1, 'NOT OK\n')
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('starts no writer now: local capacity NOT OK (cap 1536)', out.getvalue().splitlines()[0])

    def test_this_machine_is_read_from_meminfo_and_the_capacity_rules_level(self):
        mi = self.write('proc/meminfo', 'MemTotal:       16384000 kB\nMemFree:  100 kB\nMemAvailable:    8192000 kB\n'
                        'SwapTotal:       4194304 kB\nSwapFree:        2097152 kB\n')
        heavy = self.heavy('[ "$*" = "facts --kind agent-writer" ] || exit 2\n'
                           'echo \'{"level": "ok", "tier": "full"}\'\n')
        self.assertEqual(sf.read_local_memory(mi, heavy), {'availableMb': 8000, 'totalMb': 16000, 'swapFreeMb': 2048,
                                                           'swapTotalMb': 4096, 'pressure': 'none',
                                                           'kitTier': 'full', 'fileCacheMb': 8000})
        for level in ('elevated', 'severe'):                  # heavy exits 75 when busy: its level still holds
            heavy = self.heavy(f"echo '{{\"level\": \"{level}\"}}'; exit 75\n")
            self.assertEqual(sf.read_local_memory(mi, heavy)['pressure'], level)
        # no level from the kit: this machine's own PSI read stands in; neither is unknown, never calm (an empty or
        # some-only PSI file is the rule's own unreadable, elevated)
        gone = os.path.join(self.tmp, 'kit', 'gone')
        psi = self.write('proc/pressure/memory', 'some avg10=12.00 avg60=1.00 avg300=0.00 total=9\n'
                         'full avg10=0.00 avg60=0.00 avg300=0.00 total=1\n')
        for body in ("echo '{}'", 'echo \'{"level": "calm"}\'', 'echo []', 'echo not json', 'exit 1',
                     'echo \'{"level": "ok", "tier": "full"}\'; exit 1'):     # 1: it could not answer
            with self.subTest(body):
                self.assertIsNone(sf.read_local_memory(mi, self.heavy(body + '\n'), gone)['kitTier'])
                self.assertIsNone(sf.read_local_memory(mi, self.heavy(body + '\n'), gone)['pressure'])
                self.assertEqual(sf.read_local_memory(mi, self.heavy(body + '\n'), psi)['pressure'], 'elevated')
        self.assertIsNone(sf.read_local_memory(mi, gone, gone)['pressure'])
        self.assertEqual(sf.read_local_memory(mi, gone, psi)['pressure'], 'elevated')
        heavy = self.heavy('exec sleep 5\n')                  # a slow kit (likeliest under pressure) is no answer
        t = time.monotonic()
        self.assertEqual(sf.read_local_memory(mi, heavy, psi, timeout=0.3)['pressure'], 'elevated')
        self.assertLess(time.monotonic() - t, 3)
        self.write('proc/meminfo', 'MemTotal: 16384000 kB\n')
        with self.assertRaises(KeyError):
            sf.read_local_memory(mi, heavy)                   # no MemAvailable: this machine is skipped

    def test_this_machines_level_is_the_agent_groups_not_a_jobs(self):
        # #2335: the level is per group; a job's (heavy.slice) can be calm while agent slices thrash, and the filler
        # starts agents
        mi = self.write('proc/meminfo', 'MemTotal: 16384000 kB\nMemAvailable: 8192000 kB\n')
        heavy = self.heavy('[ "$*" = "facts --kind agent-writer" ] && { echo \'{"level": "elevated"}\'; exit 75; }\n'
                           'echo \'{"level": "ok"}\'\n')
        self.assertEqual(sf.read_local_memory(mi, heavy)['pressure'], 'elevated')

    def test_this_machines_psi_is_read_by_the_capacity_rules_own_psi_limits(self):
        path = os.path.join(self.tmp, 'psi')

        def level(text):
            with open(path, 'w') as f:
                f.write(text)
            return sf.psi_level(path)
        line = 'some avg10={} avg60=0.00 avg300=0.00 total=1\nfull avg10={} avg60=0.00 avg300=0.00 total=1\n'
        for some, full, want in (('0.00', '0.00', 'none'), ('9.99', '1.99', 'none'), ('10.00', '0.00', 'elevated'),
                                 ('0.00', '2.00', 'elevated'), ('50.00', '9.99', 'elevated'),
                                 ('50.00', '10.00', 'severe'), ('100.00', '100.00', 'severe')):
            with self.subTest(some=some, full=full):
                self.assertEqual(level(line.format(some, full)), want)
        # unreadable: the rule counts it elevated, but where the kit gives no level this read only stands in, and an
        # odd file is not taken as calm either: unknown
        for odd in ('', 'some avg10=50.00 avg60=0.00 avg300=0.00 total=1\n', line.format('nan', '0.00'),
                    line.format('0.00', 'inf'), line.format('-1.00', '0.00'), line.format('100.01', '0.00'),
                    line.format('x', '0.00'), 'some\nfull\n', 'some 1 2\nfull 3 4\n'):
            with self.subTest(odd=odd):
                self.assertIsNone(level(odd))
        self.assertIsNone(sf.psi_level(os.path.join(self.tmp, 'no-psi')))
        rule = os.path.join(os.path.dirname(os.path.dirname(KIT)), 'packages', 'shared', 'src', 'capacity',
                            'capacity-rule.json')
        with open(rule) as f:
            p = json.load(f)['pressure']                      # the limits are the shipped rule's, one copy each
        self.assertEqual((sf.PSI_ELEVATED_SOME, sf.PSI_ELEVATED_FULL, sf.PSI_SEVERE_FULL),
                         (p['elevated']['psiSomeAvg10Pct'], p['elevated']['psiFullAvg10Pct'],
                          p['severe']['psiFullAvg10Pct']))

    def test_a_kit_without_a_level_and_machine_pressure_starts_nothing_here(self):
        # #2220: heavy facts failing or slow (likeliest under memory pressure) left this machine with no brake while
        # its swap was above the floor; the in-process PSI read brakes there as the rule's limits say
        mi = self.write('proc/meminfo', 'MemTotal: 16384000 kB\nMemAvailable: 8192000 kB\n'
                        'SwapTotal: 4194304 kB\nSwapFree: 4194304 kB\n')            # ample memory and swap
        psi = self.write('proc/pressure/memory', 'some avg10=25.00 avg60=9.00 avg300=2.00 total=9\n'
                         'full avg10=0.50 avg60=0.10 avg300=0.00 total=1\n')
        self.w.api.mem = {'env-north': {'availableMb': 100, 'totalMb': 8192, 'pressure': 'none'}}   # no room there
        self.item('w1')
        for name, heavy in (('exits 1', self.heavy('exit 1\n')), ('times out', self.heavy('exec sleep 5\n')),
                            ('missing', os.path.join(self.tmp, 'kit', 'gone'))):
            with self.subTest(name):
                self.w.memory = lambda: sf.read_local_memory(mi, heavy, psi, timeout=0.3)
                self.run_filler()
                self.assertEqual(self.w.api.starts, [])
                self.assertTrue(any('local memory pressure elevated' in l for l in self.log_lines()))
        self.write('proc/pressure/memory', 'some avg10=0.00 avg60=0.00 avg300=0.00 total=9\n'
                   'full avg10=0.00 avg60=0.00 avg300=0.00 total=1\n')
        self.run_filler()                                     # calm again: it starts
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(self.machine_of('w1'), 'local')

    def test_bad_memory_settings_and_needs_are_refused(self):
        for bad in ({'maxAgents': -1}, {'maxAgents': 'many'}, {'memoryFloorMb': 'x'}, {'diskFloor': {}},
                    {'diskFloor': {'mount': '/work', 'stopMb': 4000, 'oneAgentMb': 4000}},
                    {'diskFloor': {'mount': '/work', 'stopMb': True, 'oneAgentMb': 4000}}):
            with self.subTest(bad):
                cfg = json.loads(json.dumps(self.cfg))
                cfg['machines']['local'].update(bad)
                with self.assertRaises(sf.ConfigError):
                    sf.load_config(self.write('cfg.json', json.dumps(cfg)))
        cfg = json.loads(json.dumps(self.cfg))
        cfg['memory'] = {'floorMb': -5}
        with self.assertRaises(sf.ConfigError):
            sf.load_config(self.write('cfg.json', json.dumps(cfg)))
        for iid, needs in (('g1', ['gpu']), ('g2', ['os:amiga']), ('g3', ['os:linux', 'os:macos'])):
            self.item(iid, needs=needs)
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        for iid in ('g1', 'g2', 'g3'):
            self.assertTrue(any(f'refused {iid}.json' in l and 'needs' in l for l in self.log_lines()), iid)

    def test_a_lens_watch_with_machines_renders_items_with_none(self):
        self.w.prs[7] = green()
        self.write('queue/lens-watch/pr7.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'code'}],
                                                            'machines': ['north'], 'parentThreadId': 'thread-reviews'}))
        self.w.api.own = {'thread-reviews': []}
        self.run_filler()
        with open(os.path.join(self.q, 'started', f'lens-7-code-{HEAD[:7]}.json')) as f:
            rec = json.load(f)
        self.assertEqual(rec['ownerChoices']['type'], 'none')
        self.assertNotIn('machines', rec)
        self.assertEqual(rec['parentThreadId'], 'thread-reviews')     # its lenses report where the watch says


class MakeRoom(Base):
    """make-room and give-back on a computer with two machines: Windows (its whole memory) and a WSL distro in it."""

    def setUp(self):
        super().setUp()
        self.cfg['hosts'] = {'pc': {'roomFloorMb': 8192}}
        self.cfg['machines'].update({'win': {'environmentId': 'env-win', 'host': 'pc', 'memoryFloorMb': 3072},
                                     'wsl': {'environmentId': 'env-wsl', 'host': 'pc', 'memoryFloorMb': 3072}})
        self.cfg['usage']['remoteAccounts'].update({e: {'claudeAgent': 'claude-north'} for e in ('env-win', 'env-wsl')})
        self.w.api.link_status = {'env-win': 'reachable', 'env-wsl': 'reachable'}
        self.free, self.clock, self.on_sleep = 2000, NOW, lambda: None
        self.w.now = lambda: self.clock
        api, memory = self.w.api, self.w.api.memory

        def sleep(seconds):
            self.clock += datetime.timedelta(seconds=seconds)
            self.on_sleep()

        def read(parent, envs):
            api.mem = {'env-win': {'availableMb': self.free, 'totalMb': 32768, 'capacityTier': sf.WINDOWS_TIER,
                                   'sampledAt': int(self.clock.timestamp() * 1000)},
                       'env-wsl': {'availableMb': 9000, 'totalMb': 15872}, 'env-north': {'availableMb': 1, 'totalMb': 9}}
            return memory(parent, envs)
        self.w.sleep, api.memory = sleep, read
        api.live = [self.job('old', 1), self.job('new', 3), self.job('mid', 2, env='env-win'),
                    self.job('elsewhere', 4, env='env-north')]
        api.on_stop = lambda child: setattr(self, 'free', self.free + 4000)

    @staticmethod
    def tid(name):
        """A task id of T3's shape (IdAllocator delegatedTaskNode of the filler's own command id)."""
        return ('node:delegated-task:command%3Amcp%3Aslot_filler%253Athread%253A0b1c2d3e-4f50-4617-8293-a4b5c6d7e8f9'
                f'%3Aremote-delegate%3A{name}')

    def job(self, name, hour, env='env-wsl', **extra):
        return {'taskId': self.tid(name), 'title': f'job {name}', 'live': True, 'status': 'running', 'environmentId': env,
                'startedAt': f'2026-01-01T0{hour}:00:00.000Z', **extra}

    def room(self, command, *args, **kw):
        out = io.StringIO()
        code = command(self.cfg, *args, world=self.w, out=out, **kw)
        return code, out.getvalue()

    def saved(self, rel):
        with open(os.path.join(self.tmp, rel)) as f:
            return json.load(f)

    def make(self, host='pc', **kw):
        return self.room(sf.make_room, host, **kw)

    def back(self, host='pc'):
        return self.room(sf.give_back, host)

    def asked(self, action):
        return [a['taskId'].rsplit('%3A', 1)[1] if 'taskId' in a else a['environmentId']
                for a in self.w.api.room_asks if a['action'] == action]

    def test_stops_the_newest_jobs_until_enough_is_free_and_give_back_lets_them_go_on(self):
        self.write('queue/started/item-new.json', json.dumps({'id': 'item-new', 'title': 'job new', 'kind': 'writer',
                                                              'taskId': self.tid('new'), 'machine': 'wsl',
                                                              'pr': 7}))
        code, out = self.make()
        self.assertEqual((code, self.asked('hold'), self.asked('stop')), (0, ['env-win', 'env-wsl'], ['new', 'mid']))
        self.assertIn('stopped, to go on after give-back: job new; job mid', out)
        self.assertIn('still runs on wsl: job old', out)
        self.assertIn('pc: 10000 MB free, 8192 MB asked for', out)
        [(parent, _, text)] = self.w.api.notified
        self.assertEqual(parent, 'thread-orch')
        self.assertIn('job new; job mid', text)
        # again: nothing more to do, nobody told twice
        self.assertEqual(self.make()[0], 0)
        self.assertEqual((self.asked('stop'), len(self.w.api.notified)), (['new', 'mid'], 1))
        # meanwhile nothing starts there, and a stopped job still counts as live
        self.item('w1', kind='writer', machines=['win'])        # Windows takes writers (its tier), but not now
        self.run_filler()
        f = sf.Filler(self.cfg, self.w)
        self.assertEqual(self.w.api.starts, [])
        self.assertIn('make-room keeps its host pc free', '\n'.join(self.log_lines()))
        self.assertTrue(f.run_live({'taskId': self.tid('new')}))
        self.assertEqual((f.floor_mb('win'), f.floor_mb('north')), (8192, sf.FLOOR_MB))

        self.assertEqual(self.back()[0], 0)
        self.assertEqual((self.w.api.held, self.asked('continue')), ({}, ['new', 'mid']))
        self.assertEqual(self.saved('queue/started/item-new.json')['taskId'], self.tid('new') + '-on')
        self.assertEqual(self.saved('state/room.json'), {})
        self.free = 20000
        self.run_filler()
        self.assertEqual((len(self.w.api.starts), sf.Filler(self.cfg, self.w).floor_mb('win')), (1, 3072))
        self.assertEqual(self.back()[0], 0)
        self.assertEqual(self.asked('continue'), ['new', 'mid'])

    def test_give_back_starts_nothing_while_the_pc_is_in_use(self):
        self.cfg['hosts']['pc']['inUse'] = {'file': '/x'}
        state = ['in use', 'GameWindow']
        self.w.pc_state = lambda path: tuple(state)
        self.assertEqual(self.make()[0], 0)
        code, out = self.back()
        self.assertEqual((code, self.asked('release'), self.asked('continue')), (1, [], []))
        self.assertIn('win still starts nothing new: its host pc is in use', out)
        for state[0] in ('settling', 'unknown'):         # not in use: T3 opens, but the jobs wait as any writer does
            self.run_filler()
            self.assertEqual((self.w.api.held, self.asked('continue')), ({}, []))
        self.assertEqual([r['title'] for r in self.saved('state/room.json')['pc']['stopped']], ['job new', 'job mid'])
        state[0] = 'free'
        self.run_filler()
        self.assertEqual((self.asked('continue'), self.saved('state/room.json')), (['new', 'mid'], {}))

    def test_the_distros_cache_is_waited_for_before_any_job_stops(self):
        def drop():
            self.free = 9000
        self.on_sleep = drop
        self.assertEqual(self.make()[0], 0)
        self.assertEqual(self.asked('stop'), [])

    def test_a_job_that_would_lose_work_and_an_unread_memory_stop_nothing(self):
        for c in self.w.api.live:
            c['keeps'] = 'it waits for an answer, which a stop would lose'
        code, out = self.make()
        self.assertEqual(code, 1)
        self.assertIn('left running on wsl: job new: it waits for an answer', out)
        self.assertEqual(self.saved('state/room.json')['pc']['stopped'], [])
        self.w.api.memory = lambda parent, envs: {'env-win': {'error': 'unreachable'}}
        self.w.api.room_asks.clear()
        code, out = self.make()
        self.assertEqual((code, self.asked('stop')), (1, []))
        self.assertIn('pc: free memory unknown', out)

    def test_nothing_running_and_bad_calls(self):
        self.w.api.live, self.free = [], 9000
        self.assertEqual((self.make()[0], self.back()[0], self.back()[0]), (0, 0, 0))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual((self.make('mac')[0], self.back('mac')[0]), (2, 2))
            del self.cfg['hosts']
            self.assertEqual((self.make()[0], self.make(floor_mb=100)[0]), (2, 0))

    def test_killed_between_the_note_and_the_stop_the_job_is_neither_lost_nor_told_to_go_on(self):
        def crash(child):
            raise Crash()
        self.w.api.on_stop = crash          # T3 stopped it; the filler never heard
        self.assertRaises(Crash, self.make)
        self.assertEqual(self.back()[0], 0)
        self.assertEqual(self.asked('continue'), ['new'])
        room = {'held': True, 'floorMb': 8192, 'at': '2026-01-01T00:00:00Z', 'release': ['win', 'wsl'], 'stopped': [
            {'taskId': self.tid('old'), 'parentThreadId': 'thread-orch', 'machine': 'wsl', 'title': 'job old'}]}
        self.write('state/room.json', json.dumps({'pc': room}))     # died before it asked: that job runs on
        self.assertEqual(self.back()[0], 0)
        self.assertEqual(self.asked('continue'), ['new'])

    def test_a_machine_that_does_not_answer_is_named_and_each_run_goes_on_with_it(self):
        self.w.api.rooms_down = {'env-win'}
        code, out = self.make()
        self.assertEqual(code, 1)
        self.assertIn('win: NOT held', out)
        self.w.api.rooms_down = {'env-wsl'}
        code, out = self.back()
        self.assertEqual(code, 1)
        self.assertIn('wsl still starts nothing new', out)
        self.assertEqual(self.w.api.held, {'env-wsl': sf.ROOM_BY})
        self.w.api.rooms_down = set()
        self.run_filler()
        self.assertEqual((self.w.api.held, self.asked('continue')), ({}, ['new', 'old']))
        # No stop of this one was answered, so it is watched until it ends; it was never stopped.
        self.assertEqual([r['title'] for r in self.saved('state/room.json')['pc']['stopped']], ['job mid'])
        next(c for c in self.w.api.live if c['taskId'] == self.tid('mid')).update(live=False, status='completed')
        self.run_filler()
        self.assertEqual((self.asked('continue'), self.saved('state/room.json')), (['new', 'old'], {}))

    def test_the_owners_own_drain_stays_and_a_broken_file_starts_nothing(self):
        self.w.api.held, self.free = {'env-win': 'owner'}, 9000
        self.assertIn('drained by owner', self.make()[1])
        self.back()
        self.assertEqual(self.w.api.held, {'env-win': 'owner'})
        self.write('state/room.json', '{"pc": {"held": true}}')
        self.item('w1', kind='writer', machines=['north'])
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertIn('room.json is unreadable', '\n'.join(self.log_lines()))

    def refuse(self, action, env, **answer):
        """The route refuses this action for this machine, until the function it returns is called."""
        real = self.w.api.room

        def room(body):
            if body['action'] == action and body.get('environmentId') == env:
                return dict({'state': 'refused', 'why': 'no'}, **answer)
            return real(body)
        self.w.api.room = room
        return lambda: setattr(self.w.api, 'room', real)

    def test_a_held_machine_is_not_forgotten_over_a_no_such_route(self):
        self.assertEqual(self.make()[0], 0)
        mend = self.refuse('release', 'env-wsl', code='older')      # or a link an older T3 does not let in
        code, out = self.back()
        self.assertEqual((code, self.w.api.held), (1, {'env-wsl': sf.ROOM_BY}))
        self.assertIn('pc: not all machines given back', out)
        self.assertIn('link the machines again', out)
        mend()
        self.run_filler()
        self.assertEqual((self.w.api.held, self.saved('state/room.json')), ({}, {}))

    def test_an_older_t3_is_never_held_so_give_back_is_done_with_it(self):
        self.w.api.live, self.free = [], 9000
        self.refuse('hold', 'env-wsl', code='older')
        self.refuse('release', 'env-wsl', code='older')
        self.assertIn('wsl: NOT held', self.make()[1])
        self.assertEqual((self.back()[0], self.saved('state/room.json')), (0, {}))
        self.assertEqual(self.back()[0], 0)             # and with no record at all

    def test_a_make_room_killed_at_any_point_leaves_no_machine_held_that_nobody_names(self):
        self.w.api.live, self.free = [], 9000
        real, ask = sf.filler_lock, self.w.api.room

        def killed(*_):
            raise Crash()
        sf.filler_lock = killed
        self.addCleanup(setattr, sf, 'filler_lock', real)
        self.assertRaises(Crash, self.make)             # while a run has the lock
        self.assertEqual(self.w.api.held, {})
        sf.filler_lock = real

        def dies_at_wsl(body):
            answer = ask(body)
            if body.get('environmentId') == 'env-wsl':
                raise Crash()                           # held there, and killed before the answer
            return answer
        self.w.api.room = dies_at_wsl
        self.assertRaises(Crash, self.make)
        self.w.api.room = ask
        mend = self.refuse('release', 'env-wsl', code='older')
        self.assertEqual(self.back()[0], 1)
        mend()
        self.run_filler()
        self.assertEqual((self.w.api.held, self.saved('state/room.json')), ({}, {}))

    def test_a_give_back_under_way_does_not_open_what_make_room_just_held(self):
        self.w.api.live, self.free = [], 9000
        self.old_room(release=['win', 'wsl'])
        real = sf.filler_lock

        def after_a_run(cfg, *waits):
            self.run_filler()                           # the run that had the lock finishes an older give-back
            return real(cfg, *waits)
        sf.filler_lock = after_a_run
        self.addCleanup(setattr, sf, 'filler_lock', real)
        self.assertEqual(self.make()[0], 0)
        self.assertEqual(self.w.api.held, {'env-win': sf.ROOM_BY, 'env-wsl': sf.ROOM_BY})

    def test_a_machine_renamed_or_dropped_while_held_is_still_released(self):
        self.w.api.live, self.free = [self.job('new', 3)], 5000
        self.assertEqual(self.make()[0], 0)
        self.refuse('release', 'env-win', code='unreachable')
        self.cfg['machines']['wsl2'] = self.cfg['machines'].pop('wsl')
        del self.cfg['machines']['win']
        self.assertEqual(self.back()[0], 1)
        self.assertEqual(self.w.api.held, {'env-win': sf.ROOM_BY})
        room = self.saved('state/room.json')['pc']
        self.assertEqual((self.asked('continue'), room['stopped'], room['release']), (['new'], [], ['win']))
        self.assertEqual([(h['machine'], h['environmentId'], h['confirmed']) for h in room['holds']],
                         [('win', 'env-win', True)])

    def test_an_older_kits_room_keeps_each_id_and_names_a_machine_it_has_none_for(self):
        self.w.api.held = {'env-win': sf.ROOM_BY, 'env-wsl': sf.ROOM_BY, 'env-gone': sf.ROOM_BY}
        self.old_room(held=True, release=['gone', 'win', 'wsl'])
        self.run_filler()
        self.cfg['machines']['wsl2'] = self.cfg['machines'].pop('wsl')
        room = self.saved('state/room.json')
        room['pc']['held'] = False
        self.write('state/room.json', json.dumps(room))
        self.run_filler()
        self.assertEqual((self.w.api.held, self.saved('state/room.json')), ({'env-gone': sf.ROOM_BY}, {}))
        self.assertIn('give-back: gone is not in the config any more', '\n'.join(self.log_lines()))

    def test_make_room_says_that_its_file_is_broken_and_holds_nothing(self):
        self.w.api.live, self.free = [], 9000
        self.assertEqual(self.make()[0], 0)
        self.w.api.room_asks.clear()
        self.write('state/room.json', '{corrupt')
        code, out = self.make()
        self.assertEqual((code, self.w.api.room_asks), (1, []))
        self.assertIn('nothing was held or stopped', out)
        self.assertIn('room.json is unreadable', out)
        os.remove(os.path.join(self.tmp, 'state/room.json'))        # the way back it names
        self.assertEqual((self.back()[0], self.w.api.held), (0, {}))

    def lose_stops(self, *names, works=True):
        """The answer of the next stop of each job is lost; T3 did it, or (works=False) is still at it."""
        real, left = self.w.api.room, [self.tid(n) for n in names]

        def room(body):
            if body['action'] != 'stop' or body['taskId'] not in left:
                return real(body)
            left.remove(body['taskId'])
            if works:
                real(body)
            else:
                self.w.api.room_asks.append(body)
            raise sf.ApiError('POST /api/fork/delegate/room: timed out')
        self.w.api.room = room

    def test_a_stop_whose_answer_is_lost_stops_no_second_job_and_its_parent_is_told(self):
        self.w.api.on_stop = lambda child: setattr(self, 'free', self.free + 9000)
        self.lose_stops('new')
        code, out = self.make()
        self.assertEqual((code, set(self.asked('stop'))), (0, {'new'}))
        self.assertIn('stopped, to go on after give-back: job new\n', out)
        self.assertIn('job new', self.w.api.notified[0][2])

        self.w.api.room_asks.clear()
        self.free = 2000                            # a job that ended by itself meanwhile was not stopped
        self.w.api.on_stop = lambda child: (child.update(status='completed'), setattr(self, 'free', 20000))
        self.lose_stops('mid')
        self.assertEqual((self.make()[0], set(self.asked('stop')), len(self.w.api.notified)), (0, {'mid'}, 1))
        self.assertEqual([r['title'] for r in self.saved('state/room.json')['pc']['stopped']], ['job new'])

    def test_a_job_no_stop_can_reach_is_not_kept_as_stopped(self):
        real = self.w.api.room
        self.w.api.room = lambda body: ({'state': 'refused', 'code': 'link_refused', 'why': 'no'}
                                        if body['action'] == 'stop' else real(body))
        self.assertIn('left running on wsl: job new: no', self.make()[1])
        self.assertEqual(self.saved('state/room.json')['pc']['stopped'], [])

    def test_a_job_still_stopping_at_give_back_goes_on_once_it_has_ended(self):
        self.w.api.live = [self.job('new', 3)]
        self.lose_stops('new', 'new', works=False)
        self.assertEqual(self.make()[0], 1)
        code, out = self.back()
        self.assertEqual((code, self.asked('continue')), (1, []))
        self.assertIn('"job new" waits to go on: T3 still ends it', out)
        self.w.api.live[0].update(live=False, status='interrupted')
        self.run_filler()
        self.run_filler()
        self.assertEqual((self.asked('continue'), self.saved('state/room.json')), (['new'], {}))

    def old_room(self, *jobs, **room):
        """A room.json as the kit before `holds` wrote it: give-back was asked, and these jobs wait to go on."""
        stopped = [{'taskId': self.tid(n), 'parentThreadId': 'thread-orch', 'machine': 'wsl', 'title': f'job {n}',
                    'done': True} for n in jobs]
        self.write('state/room.json', json.dumps({'pc': {'held': False, 'floorMb': 8192, 'at': '2026-01-01T00:00:00Z',
                                                         'release': [], 'stopped': stopped, **room}}))

    def test_jobs_an_older_kit_could_not_continue_go_on_once_after_the_update(self):
        self.w.api.live = [self.job('new', 3, live=False, status='interrupted')]
        self.old_room('new')
        real = self.w.api.room

        def lost(body):             # T3 took the first message, but its answer never came
            self.w.api.room = real
            real(body)
            raise sf.ApiError('POST /api/fork/delegate/room: timed out')
        self.w.api.room = lost
        for _ in range(3):
            self.run_filler()
        self.assertEqual((self.asked('continue'), self.saved('state/room.json')), (['new', 'new'], {}))
        self.assertEqual([c['taskId'] for c in self.w.api.live if c['live']], [self.tid('new') + '-on'])

    def test_a_job_whose_parent_is_gone_or_settled_stays_until_the_orchestrator_is_told(self):
        self.old_room('new', 'mid')
        room = self.saved('state/room.json')
        for rec, parent in zip(room['pc']['stopped'], ('thread-gone', 'thread-settled')):
            rec.update(parentThreadId=parent, told=True)
        self.write('state/room.json', json.dumps(room))
        self.w.api.gone, self.w.api.settled_ids, self.w.api.notify_refuse = {'thread-gone'}, {'thread-settled'}, 'slots_full'
        self.w.api.own['thread-settled'] = [self.job('mid', 2, live=False, status='interrupted')]
        self.run_filler()
        self.assertEqual([r['title'] for r in self.saved('state/room.json')['pc']['stopped']], ['job new', 'job mid'])
        self.w.api.notify_refuse = None
        self.run_filler()
        self.run_filler()
        self.assertEqual([(to, text.split('its parent thread ')[1].split('.')[0]) for to, _, text in self.w.api.notified
                          if 'cannot go on' in text],
                         [('thread-orch', 'thread-gone is gone'), ('thread-orch', 'thread-settled is settled')])
        self.assertEqual(self.saved('state/room.json'), {})


class ModelTiers(Base):
    """Model-tier routing: ordered provider/model fallback, Antigravity usage fail-closed + recovery,
    review seat rules, crash-safe target preservation, config/item isolation, and run/finding ledger."""

    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0
        self.readings_dir = os.path.join(self.tmp, 'userdata', 'usage-readings')
        os.makedirs(self.readings_dir, exist_ok=True)
        self.cfg['usage']['usageReadingsDir'] = self.readings_dir
        self.cfg['machines']['local']['providers'] = {
            'claude': ['claudeAgent'],
            'codex': ['codex_a', 'codex_b'],
            'antigravity': ['antigravity_a', 'antigravity_b'],
        }

    def ag_windows(self, used_5h, used_weekly=20, reset_5h='2026-11-21T14:00:00Z', reset_weekly='2026-11-25T12:00:00Z'):
        return [
            {'id': 'gemini-5h', 'label': 'Gemini · 5-hour', 'kind': 'session', 'usedPercent': used_5h,
             'resetsAt': reset_5h, 'windowDurationMins': 300},
            {'id': 'gemini-weekly', 'label': 'Gemini · Weekly', 'kind': 'weekly', 'usedPercent': used_weekly,
             'resetsAt': reset_weekly, 'windowDurationMins': 10080},
        ]

    def ag_jsonl(self, name, payload):
        path = os.path.join(self.readings_dir, name + '.jsonl')
        with open(path, 'a', encoding='utf-8') as f:
            f.write(payload + '\n')
        return path

    def test_tier_families_lists_only_configured_candidates_without_starting_work(self):
        self.cfg['modelTiers'] = {'audit': [
            {'provider': 'codex', 'model': 'gpt-6.3-astra'},
            {'provider': 'antigravity', 'model': 'gemini-4-neon'},
            {'provider': 'codex', 'model': 'gpt-6.3-astra'},
        ], 'bad': []}
        cfg = self.write('cfg.json', json.dumps(self.cfg))
        with patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(sf.main(['tier-families', '--config', cfg]), 0)
        tiers = json.loads(out.getvalue())
        self.assertEqual(tiers['audit'], ['openai', 'google'])
        self.assertNotIn('bad', tiers)
        self.assertEqual(os.listdir(self.q), [])

    def test_family_choices_respect_the_lens_machine_list(self):
        self.cfg['machines']['north']['providers'] = {'codex': ['codex_c']}
        self.cfg['modelTiers'] = {'audit': [
            {'provider': 'antigravity', 'model': 'gemini-4-neon'},
            {'provider': 'codex', 'model': 'gpt-6.3-astra'},
        ]}
        cfg = self.write('cfg.json', json.dumps(self.cfg))
        with patch('sys.stdin', io.StringIO('{"machines":["north"]}')), patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(sf.main(['tier-families', '-', '--config', cfg]), 0)
        self.assertEqual(json.loads(out.getvalue())['audit'], ['openai'])

    def second_seat(self, used):
        self.cfg['modelTiers'] = {'audit-neon': [
            {'provider': 'antigravity', 'model': 'gemini-4-neon', 'effort': 'high'},
            {'provider': 'codex', 'model': 'gpt-6.3-astra', 'effort': 'high'}]}
        self.meter('codex_a', 10)
        self.meter('antigravity_a', used, windows=self.ag_windows(used))
        iid = 'na-demo-20261219-pr1-b'
        self.cfg['nightlyAuditStateDir'] = os.path.join(self.tmp, 'nightly')
        self.write('nightly/demo/state.json', json.dumps({'current': {'night': '2026-12-19', 'state': 'open',
                   'groups': [{'items': [iid], 'reports': {}}]}}))
        self.item(iid, kind='lens', jobKind='audit-neon', otherReviewerFamily='openai')
        self.write(f'briefs/{iid}.md', f'item: {iid}\n')
        self.cfg['machines']['local']['inlineBrief'] = True
        return iid

    def test_nightly_audit_skips_full_instances_and_waits_if_all_tiers_are_full(self):
        iid = self.second_seat(0)
        self.cfg['maxAgentsPerAccount'] = {'antigravity_a': 0, 'codex_a': 0}
        self.run_filler()
        self.assertFalse(self.w.api.starts)
        self.cfg['maxAgentsPerAccount']['codex_a'] = 1
        self.run_filler()
        self.assertEqual(self.started_ids(), [iid])
        self.assertEqual(self.w.api.starts[0]['task']['target']['providerInstanceId'], 'codex_a')

    def test_audit_prefers_another_family_but_can_use_the_same_family_when_neon_is_full(self):
        iid = self.second_seat(100)
        self.run_filler()
        self.assertEqual(self.started_ids(), [iid])
        self.assertEqual(self.w.api.starts[0]['task']['target']['model'], 'gpt-6.3-astra')

    def test_audit_replaces_a_started_quota_failure_even_if_the_old_watch_is_gone(self):
        iid = self.second_seat(10)
        self.run_filler()
        os.unlink(os.path.join(self.state, 'first-turn', iid + '.json'))
        self.w.api.live[-1].update(status='failed', live=False)
        self.meter('antigravity_a', 100, windows=self.ag_windows(100))
        self.run_filler()
        self.run_filler()
        self.assertEqual(self.started_ids(), [iid, iid + '.r2'])
        first, retry = self.w.api.starts
        self.assertNotEqual(first['requestId'], retry['requestId'])
        self.assertEqual(retry['task']['target']['model'], 'gpt-6.3-astra')
        self.assertIn('item: ' + iid + '\n', retry['task']['task'])
        self.assertIn('reviewer: gpt-6.3-astra', retry['task']['task'])
        cfg = self.write('cfg.json', json.dumps(self.cfg))
        with patch('sys.stdin', io.StringIO(json.dumps([iid]))), patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(sf.main(['audit-reviewers', '--config', cfg]), 0)
        self.assertEqual(json.loads(out.getvalue())[iid], dict(model='gpt-6.3-astra', family='openai', retry=True))

    def test_audit_tries_the_next_model_before_another_account_of_the_failed_model(self):
        iid = self.second_seat(10)
        self.meter('antigravity_b', 10, windows=self.ag_windows(10))
        self.run_filler()
        self.w.api.live[-1].update(status='failed', live=False)
        self.meter('antigravity_a', 100, windows=self.ag_windows(100))
        self.run_filler()
        self.assertEqual(self.started_ids(), [iid, iid + '.r2'])
        self.assertEqual(self.w.api.starts[-1]['task']['target']['model'], 'gpt-6.3-astra')

    def test_audit_waits_after_quota_exhaustion_and_resumes_only_when_a_tier_model_has_room(self):
        iid = self.second_seat(10)
        self.run_filler()
        self.w.api.live[-1].update(status='failed', live=False)
        self.write('state/holds/antigravity_a.json', json.dumps({'until': '2026-11-21T14:00:00Z'}))
        self.meter('codex_a', 100)
        for _ in range(3):
            self.run_filler()
        self.assertEqual(self.started_ids(), [iid])
        self.assertTrue(os.path.isfile(os.path.join(self.q, iid + '.json')))
        cfg = self.write('cfg.json', json.dumps(self.cfg))
        with patch('sys.stdin', io.StringIO(json.dumps([iid]))), patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(sf.main(['audit-reviewers', '--config', cfg]), 0)
        self.assertTrue(json.loads(out.getvalue())[iid]['waiting'])
        self.meter('codex_a', 10)
        self.run_filler()
        self.assertEqual(self.started_ids(), [iid, iid + '.r2'])

    def test_full_audit_tiers_wait_then_name_the_launch_model_in_the_lens_task(self):
        self.cfg['modelTiers'] = {
            'audit-first': [{'provider': 'codex', 'model': 'gpt-6.3-astra', 'effort': 'high'}],
            'audit-second': [{'provider': 'antigravity', 'model': 'gemini-4-neon', 'effort': 'high'}],
        }
        for acct in ('codex_a', 'codex_b'):
            self.meter(acct, 100)
        for acct in ('antigravity_a', 'antigravity_b'):
            self.meter(acct, 100, windows=self.ag_windows(100))
        self.item('na-demo-20261219-pr1-a', kind='lens', jobKind='audit-first')
        self.item('na-demo-20261219-pr1-b', kind='lens', jobKind='audit-second', account='antigravity')
        self.item('fix', kind='writer', jobKind='audit-first')
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.meter('codex_a', 10)
        self.meter('antigravity_a', 10, windows=self.ag_windows(10))
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 3)
        for start in self.w.api.starts:
            task = start['task']
            model = task['target']['model']
            self.assertIn(model, ('gpt-6.3-astra', 'gemini-4-neon'))
            if task['title'] != 'Task fix':
                self.assertIn('reviewer: ' + model, task['task'])

    def test_routes_best_first_across_providers_and_multi_instance_accounts_with_pacing(self):
        self.cfg['modelTiers'] = {
            'writer': [
                {'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'high', 'family': 'claude'},
                {'provider': 'codex', 'model': 'gpt-test-codex', 'effort': 'high', 'family': 'openai'},
            ],
        }
        self.cfg['usage']['pacing'] = {'enabled': True, 'reservePercent': 5}
        self.meter('claudeAgent', 100)
        # codex_a is under 95% cap but ahead of pace (5h window 60% elapsed -> 80% used > 65% target)
        self.meter('codex_a', 80)
        # codex_b is under both cap and pace line (30% used < 60% elapsed)
        self.meter('codex_b', 30)
        self.item('w-codex', kind='writer', jobKind='writer')
        self.item('r-claude-only', kind='lens', jobKind='normal-review')
        self.item('c-default', kind='writer', jobKind='claude-refused')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['c-default', 'w-codex'])
        by_title = {b['task']['title']: b['task']['target'] for b in self.w.api.starts}
        self.assertEqual(by_title['Task w-codex'], {
            'providerInstanceId': 'codex_b',
            'driverKind': 'codex',
            'model': 'gpt-test-codex',
            'options': [{'id': 'reasoningEffort', 'value': 'high'}],
        })
        # Default Codex tier entry pins explicit model, driverKind, and options (never inherits parent/catalog default)
        self.assertEqual(by_title['Task c-default']['driverKind'], 'codex')
        self.assertEqual(by_title['Task c-default']['providerInstanceId'], 'codex_b')
        self.assertTrue(isinstance(by_title['Task c-default'].get('model'), str) and by_title['Task c-default']['model'])
        self.assertEqual(by_title['Task c-default'].get('options'), [{'id': 'reasoningEffort', 'value': 'high'}])
        # Claude-only job waits and is never downgraded to Codex (stable wait state in notes.json)
        self.assertTrue(os.path.exists(os.path.join(self.q, 'r-claude-only.json')))
        self.assertNotIn('Task r-claude-only', by_title)
        with open(os.path.join(self.state, 'notes.json'), encoding='utf-8') as f:
            notes = json.load(f)
        self.assertIn('item/r-claude-only.json', notes)

        # Pace alignment table with T3's UsagePacer (burnFirstWindows, no duration inference, unknown/expired windows)
        session_ahead = {'id': 'five_hour', 'kind': 'session', 'label': '5h', 'usedPercent': 80,
                         'resetsAt': '2026-11-21T14:00:00Z', 'windowDurationMins': 300}
        weekly_ahead = {'id': 'seven_day', 'kind': 'weekly', 'label': '7d', 'usedPercent': 80,
                        'resetsAt': '2026-11-26T12:00:00Z', 'windowDurationMins': 10080}
        session_room = {'id': 'five_hour', 'kind': 'session', 'label': '5h', 'usedPercent': 20,
                        'resetsAt': '2026-11-21T14:00:00Z', 'windowDurationMins': 300}
        no_dur = {'id': 'five_hour', 'kind': 'session', 'label': '5h', 'usedPercent': 20,
                  'resetsAt': '2026-11-21T14:00:00Z'}
        expired = {'id': 'five_hour', 'kind': 'session', 'label': '5h', 'usedPercent': 10,
                   'resetsAt': '2026-11-21T11:00:00Z', 'windowDurationMins': 300}
        untimed_addon = {'id': 'monthly_spend', 'kind': 'monthly', 'label': 'Monthly', 'usedPercent': 10}
        pace_cases = [
            ('burnFirst empty list applies even pace', {'enabled': True, 'reservePercent': 5,
             'burnFirst': True, 'burnFirstWindows': []}, [session_ahead], True),
            ('burnFirst absent list burns all kinds first', {'enabled': True, 'reservePercent': 5,
             'burnFirst': True}, [session_ahead], False),
            ('burnFirst weekly only still paces session', {'enabled': True, 'reservePercent': 5,
             'burnFirst': True, 'burnFirstWindows': ['weekly']}, [session_ahead, weekly_ahead], True),
            ('burnFirst weekly allows ahead weekly when session has room', {'enabled': True, 'reservePercent': 5,
             'burnFirst': True, 'burnFirstWindows': ['weekly']}, [session_room, weekly_ahead], False),
            ('missing windowDurationMins fails closed without inferring', {'enabled': True, 'reservePercent': 5},
             [no_dur], True),
            ('expired window under pacing fails closed', {'enabled': True, 'reservePercent': 5},
             [expired, session_room], True),
            ('timed window with room plus untimed add-on passes', {'enabled': True, 'reservePercent': 5},
             [session_room, untimed_addon], False),
            ('reserve ceiling binds under burnFirst', {'enabled': True, 'reservePercent': 10,
             'burnFirst': True}, [dict(weekly_ahead, usedPercent=91)], True),
        ]
        for label, pacing_cfg, windows, expect_hold in pace_cases:
            with self.subTest(pace=label):
                why = sf.t3_codex_usage.pace_windows_problem({'pacing': pacing_cfg}, 'codex_a', windows, NOW)
                self.assertEqual(why is not None, expect_hold, f'{label}: got {why!r}')

    def test_antigravity_returns_and_missing_stale_corrupt_or_probe_failed_fail_closed(self):
        self.cfg['machines']['local']['providers'] = {'antigravity': ['antigravity_a']}
        self.cfg['modelTiers'] = {
            'ag-job': [{'provider': 'antigravity', 'model': 'gemini-4-neon', 'effort': 'high', 'family': 'google'}],
            'ag-argon': [{'provider': 'antigravity', 'model': 'gemini-4-argon', 'effort': 'high', 'family': 'google'}],
            'ag-3p': [{'provider': 'antigravity', 'model': 'claude-opus-5-5', 'effort': 'high', 'family': 'claude'}],
        }
        self.cfg['usage']['pacing'] = {'enabled': True, 'reservePercent': 5}
        self.item('ag1', kind='lens', jobKind='ag-job')
        cache_file = os.path.join(self.caches, 'antigravity_a.json')
        jsonl_file = os.path.join(self.readings_dir, 'antigravity_a.jsonl')

        def clear_ag():
            for p in (cache_file, jsonl_file):
                if os.path.exists(p):
                    os.remove(p)

        fresh = (NOW - datetime.timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%SZ')
        stale = (NOW - datetime.timedelta(minutes=95)).strftime('%Y-%m-%dT%H:%M:%SZ')
        future = (NOW + datetime.timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%SZ')
        expired_win = self.ag_windows(10, 10, reset_5h='2026-11-21T11:00:00Z', reset_weekly='2026-11-21T11:00:00Z')
        bad_used_win = [{'id': 'gemini-5h', 'label': 'Gemini · 5-hour', 'kind': 'session', 'usedPercent': '20',
                         'resetsAt': '2026-11-21T14:00:00Z', 'windowDurationMins': 300}]

        fail_cases = [
            ('missing', lambda: None),
            ('stale cache', lambda: self.meter('antigravity_a', 10, age_min=95, windows=self.ag_windows(10))),
            ('corrupt cache json', lambda: self.write('caches/antigravity_a.json', '{broken')),
            ('corrupt jsonl', lambda: self.ag_jsonl('antigravity_a', '{broken')),
            ('empty jsonl', lambda: self.write('userdata/usage-readings/antigravity_a.jsonl', '\n')),
            ('probeFailed cache with carried windows', lambda: self.write('caches/antigravity_a.json', json.dumps({
                'usageLimits': {'checkedAt': fresh, 'windows': self.ag_windows(10),
                                'unavailable': {'reason': 'probeFailed', 'message': 'timed out'}}
            }))),
            ('probeFailed jsonl', lambda: self.ag_jsonl('antigravity_a', json.dumps({
                'checkedAt': fresh, 'windows': self.ag_windows(10), 'unavailable': 'probeFailed'
            }))),
            ('stale jsonl', lambda: self.ag_jsonl('antigravity_a', json.dumps({
                'checkedAt': stale, 'windows': self.ag_windows(10)
            }))),
            ('ahead of clock', lambda: self.ag_jsonl('antigravity_a', json.dumps({
                'checkedAt': future, 'windows': self.ag_windows(10)
            }))),
            ('full 5h bucket', lambda: self.ag_jsonl('antigravity_a', json.dumps({
                'checkedAt': fresh, 'windows': self.ag_windows(95)
            }))),
            ('ahead of pace', lambda: self.ag_jsonl('antigravity_a', json.dumps({
                'checkedAt': fresh, 'windows': self.ag_windows(80)
            }))),
            ('all matching windows expired', lambda: self.ag_jsonl('antigravity_a', json.dumps({
                'checkedAt': fresh, 'windows': expired_win
            }))),
            ('non-numeric usedPercent', lambda: self.ag_jsonl('antigravity_a', json.dumps({
                'checkedAt': fresh, 'windows': bad_used_win
            }))),
        ]
        for label, setup_fn in fail_cases:
            with self.subTest(case=label):
                clear_ag()
                setup_fn()
                self.run_filler()
                self.assertEqual(self.started_ids(), [])
                self.assertEqual(self.w.api.starts, [])

        # T3's present history name and the older one both count, the newest reading wins; a meter that differs
        # only by case, or a file T3 set aside, is never read for this one.
        full = {'checkedAt': fresh, 'windows': self.ag_windows(95)}
        newer = (NOW - datetime.timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%M:%SZ')
        room = {'checkedAt': newer, 'windows': self.ag_windows(20, 15)}
        for name, old, new, held in (('antigravity_a', None, room, False), ('antigravity_a', room, full, False),
                                     ('antigravity_a', dict(full, checkedAt=newer), dict(room, checkedAt=fresh), True),
                                     ('Antigravity_A', room, room, True), ('antigravity_a.shared', room, None, True)):
            with self.subTest(name=name, old=old, new=new):
                clear_ag()
                paths = [self.ag_jsonl(n, json.dumps(r)) for n, r in (
                    (name, old), (re.sub('[A-Z]', lambda m: '~' + m.group().lower(), name) + '~', new)) if r]
                f, u = sf.Filler(self.cfg, self.w), dict(self.cfg['usage'])
                why = f._antigravity_usage_uncached(u, 'local', 'antigravity_a', 'gemini-4-neon')
                self.assertEqual(why is not None, held, why)
                self.assertEqual(f._has_antigravity_meter(u, 'local', 'antigravity_a'), name == 'antigravity_a')
                for p in paths:
                    os.remove(p)

        # Generic Gemini buckets alone must NOT satisfy Argon or 3P models; Neon starts on generic Gemini buckets
        clear_ag()
        self.item('ag-argon-1', kind='lens', jobKind='ag-argon')
        self.item('ag-3p-1', kind='lens', jobKind='ag-3p')
        self.ag_jsonl('antigravity_a', json.dumps({'checkedAt': fresh, 'windows': self.ag_windows(20, 15)}))
        self.run_filler()
        self.assertEqual(self.started_ids(), ['ag1'])
        self.assertEqual(self.w.api.starts[0]['task']['target'], {
            'providerInstanceId': 'antigravity_a',
            'driverKind': 'antigravity',
            'model': 'gemini-4-neon',
            'options': [{'id': 'thought_level', 'value': 'high'}],
        })
        self.assertTrue(os.path.exists(os.path.join(self.q, 'ag-argon-1.json')))
        self.assertTrue(os.path.exists(os.path.join(self.q, 'ag-3p-1.json')))

        # Fresh Argon bucket allows Argon while 3P still waits without a 3p-* bucket
        clear_ag()
        self.ag_jsonl('antigravity_a', json.dumps({'checkedAt': fresh, 'windows': [
            {'id': 'gemini-argon-5h', 'label': 'Gemini Argon · 5-hour', 'kind': 'session', 'usedPercent': 15,
             'resetsAt': '2026-11-21T14:00:00Z', 'windowDurationMins': 300},
        ]}))
        self.run_filler()
        self.assertEqual(self.started_ids(), ['ag-argon-1', 'ag1'])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'ag-3p-1.json')))

    def test_waiting_when_no_allowed_model_has_usage_stays_quiet_on_repeat_runs(self):
        self.meter('claudeAgent', 95)
        self.meter('codex_a', 95)
        self.meter('codex_b', 80)
        self.cfg['usage']['pacing'] = {'enabled': True, 'reservePercent': 5}
        self.cfg['modelTiers'] = {
            'writer': [
                {'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'high', 'family': 'claude'},
                {'provider': 'codex', 'model': 'gpt-test-codex', 'effort': 'high', 'family': 'openai'},
            ],
        }
        self.item('w1', kind='writer', jobKind='writer')
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        before = self.snapshot()
        self.run_filler()
        self.assertEqual(self.snapshot(), before)

        # Changing usage percentages under the same hold reason class must not rewrite notes.json or append log lines
        notes_path = os.path.join(self.state, 'notes.json')
        log_path = self.cfg['log']

        def file_sig(p):
            with open(p, 'rb') as fh:
                return fh.read(), os.stat(p).st_mtime_ns

        before_notes = file_sig(notes_path)
        before_log = file_sig(log_path)
        self.meter('claudeAgent', 96)
        self.meter('codex_a', 97)
        self.meter('codex_b', 82)
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(file_sig(notes_path), before_notes)
        self.assertEqual(file_sig(log_path), before_log)

    def test_review_seat_rules_exclude_families_and_block_non_sole_models(self):
        self.cfg['modelTiers'] = {
            'normal-review': {
                'soleReviewer': True,
                'models': [
                    {'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'medium',
                     'family': 'claude', 'soleReviewer': True},
                    {'provider': 'antigravity', 'model': 'gemini-4-neon', 'effort': 'high',
                     'family': 'google', 'soleReviewer': False},
                ],
            },
            'critical-review-second': {
                'soleReviewer': False,
                'requiresDifferentFamily': True,
                'models': [
                    {'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'high',
                     'family': 'claude', 'soleReviewer': True},
                    {'provider': 'antigravity', 'model': 'gemini-4-neon', 'effort': 'high',
                     'family': 'google', 'soleReviewer': False},
                    {'provider': 'codex', 'model': 'gpt-test-codex', 'effort': 'high',
                     'family': 'openai', 'soleReviewer': False},
                ],
            },
            'flex-review': {
                'soleReviewer': False,
                'models': [
                    {'provider': 'antigravity', 'model': 'gemini-4-neon', 'effort': 'high',
                     'family': 'google', 'soleReviewer': False},
                ],
            },
        }
        # Claude full, Antigravity has room: soleReviewer=false model must NOT fill sole-reviewer seat,
        # even if the item tries to relax soleReviewer to false; an item CAN tighten soleReviewer to true.
        self.meter('claudeAgent', 100)
        self.meter('antigravity_a', 10, windows=self.ag_windows(10))
        self.meter('codex_a', 10)
        self.item('sole1', kind='lens', jobKind='normal-review')
        self.item('sole-relax', kind='lens', jobKind='normal-review', soleReviewer=False)
        self.item('sole-tighten', kind='lens', jobKind='flex-review', soleReviewer=True)
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(self.w.api.starts, [])

        # Critical 2nd review: missing or empty family evidence MUST fail closed (never fall back to Claude);
        # aliases normalize to canonical families; arbitrary unknown family labels are rejected.
        self.cfg['machines']['local']['maxAgents'] = 10
        self.meter('claudeAgent', 10)
        self.item('crit-missing', kind='lens', jobKind='critical-review-second')
        self.item('crit-empty', kind='lens', jobKind='critical-review-second', excludeFamilies=[])
        self.item('crit-unknown', kind='lens', jobKind='critical-review-second', otherReviewerFamily='mystery-ai')
        self.item('crit-alias', kind='lens', jobKind='critical-review-second', otherReviewerFamily='Anthropic')
        self.item('crit-both', kind='lens', jobKind='critical-review-second', excludeFamilies=['Anthropic', 'Gemini'])
        self.item('crit-openai', kind='lens', jobKind='critical-review-second', otherReviewerFamily='ChatGPT')
        self.run_filler()
        by_title = {b['task']['title']: b['task']['target'] for b in self.w.api.starts}
        self.assertEqual(by_title['Task sole1']['providerInstanceId'], 'claudeAgent')
        self.assertEqual(by_title['Task sole-relax']['providerInstanceId'], 'claudeAgent')
        self.assertEqual(by_title['Task crit-alias']['providerInstanceId'], 'antigravity_a')
        self.assertEqual(by_title['Task crit-both']['providerInstanceId'], 'codex_a')
        self.assertEqual(by_title['Task crit-openai']['providerInstanceId'], 'claudeAgent')
        for held in ('sole-tighten', 'crit-missing', 'crit-empty', 'crit-unknown'):
            self.assertNotIn(f'Task {held}', by_title)
            self.assertTrue(os.path.exists(os.path.join(self.q, held + '.json')), held)

        # Round-2 Blocker: second-seat family must derive from model name first, reject explicit mismatches,
        # and hold unknown/ambiguous models on multi-family drivers (Antigravity) instead of defaulting to google.
        self.meter('antigravity_a', 10, windows=self.ag_windows(10) + [
            {'id': '3p-5h', 'label': '3P · 5-hour', 'kind': 'session', 'usedPercent': 10,
             'resetsAt': '2026-11-21T14:00:00Z', 'windowDurationMins': 300},
        ])
        self.cfg['modelTiers'] = {
            # Antigravity claude-opus-5-5 with omitted family MUST derive 'claude' -> excluded after Anthropic
            'crit-ag-omitted-claude': {
                'requiresDifferentFamily': True,
                'models': [
                    {'provider': 'antigravity', 'model': 'claude-opus-5-5', 'effort': 'high', 'soleReviewer': False},
                    {'provider': 'codex', 'model': 'gpt-6.2-sol', 'effort': 'high', 'soleReviewer': False},
                ],
            },
            # Explicit canonical family that disagrees with the model name MUST be rejected
            'crit-ag-mismatched': {
                'requiresDifferentFamily': True,
                'models': [
                    {'provider': 'antigravity', 'model': 'claude-opus-5-5', 'effort': 'high',
                     'family': 'google', 'soleReviewer': False},
                ],
            },
            # Unknown/ambiguous model name on Antigravity (omitted OR explicit family) MUST be held for 2nd seat
            'crit-ag-unknown-omitted': {
                'requiresDifferentFamily': True,
                'models': [
                    {'provider': 'antigravity', 'model': 'mystery-model-v1', 'effort': 'high', 'soleReviewer': False},
                ],
            },
            'crit-ag-unknown-labeled': {
                'requiresDifferentFamily': True,
                'models': [
                    {'provider': 'antigravity', 'model': 'mystery-model-v1', 'effort': 'high',
                     'family': 'google', 'soleReviewer': False},
                ],
            },
            # Known Google model on Antigravity with omitted family derives 'google' -> allowed after Anthropic
            'crit-ag-omitted-gemini': {
                'requiresDifferentFamily': True,
                'models': [
                    {'provider': 'antigravity', 'model': 'gemini-4-neon', 'effort': 'high', 'soleReviewer': False},
                ],
            },
        }
        self.item('c-ag-omit-cl', kind='lens', jobKind='crit-ag-omitted-claude', otherReviewerFamily='anthropic')
        self.item('c-ag-mismatch', kind='lens', jobKind='crit-ag-mismatched', otherReviewerFamily='anthropic')
        self.item('c-ag-unk-omit', kind='lens', jobKind='crit-ag-unknown-omitted', otherReviewerFamily='anthropic')
        self.item('c-ag-unk-lbl', kind='lens', jobKind='crit-ag-unknown-labeled', otherReviewerFamily='anthropic')
        self.item('c-ag-omit-gem', kind='lens', jobKind='crit-ag-omitted-gemini', otherReviewerFamily='anthropic')
        self.run_filler()
        by_title2 = {b['task']['title']: b['task']['target'] for b in self.w.api.starts}
        # Antigravity claude-opus-5-5 skipped (derived claude), falls through to codex gpt-6.2-sol
        self.assertEqual(by_title2['Task c-ag-omit-cl']['driverKind'], 'codex')
        self.assertEqual(by_title2['Task c-ag-omit-cl']['model'], 'gpt-6.2-sol')
        # Antigravity gemini-4-neon with omitted family derives google and starts
        self.assertEqual(by_title2['Task c-ag-omit-gem']['driverKind'], 'antigravity')
        self.assertEqual(by_title2['Task c-ag-omit-gem']['model'], 'gemini-4-neon')
        for held in ('c-ag-mismatch', 'c-ag-unk-omit', 'c-ag-unk-lbl'):
            self.assertNotIn(f'Task {held}', by_title2)
            self.assertTrue(os.path.exists(os.path.join(self.q, held + '.json')), held)

    def test_mid_start_crash_and_recovery_preserves_chosen_target(self):
        self.cfg['runCap'] = {'hostedJobsPerWriter': 1}  # a dozen writers start within 10 minutes here
        self.cfg['modelTiers'] = {
            'writer': [
                {'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'high', 'family': 'claude'},
                {'provider': 'codex', 'model': 'gpt-test-codex', 'effort': 'high', 'family': 'openai'},
            ],
        }
        self.meter('claudeAgent', 100)
        self.meter('codex_a', 20)
        self.cfg['machines']['local']['maxWriters'] = 1
        self.item('w1', kind='writer', jobKind='writer', priority=1)
        self.item('w2', kind='writer', jobKind='writer')
        self.w.api.refuse_next = [('orchestration_error', 'stopped answering')]
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 1)      # w1 may run: it keeps the one writer slot from w2
        self.assertEqual(self.started_ids(), [])
        rid = self.w.api.starts[0]['requestId']
        first_target = self.w.api.starts[0]['task']['target']
        self.assertEqual((first_target['providerInstanceId'], first_target['driverKind']), ('codex_a', 'codex'))

        # Before recovery: Claude frees up AND config changes; retry must keep the exact saved target + requestId
        self.meter('claudeAgent', 10)
        self.cfg['machines']['local']['providers']['codex'] = ['codex_b']
        self.cfg['modelTiers']['writer'] = [
            {'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'high', 'family': 'claude'},
        ]
        # While codex_a is held, retry only looks up and never switches models
        self.meter('codex_a', 100)
        self.w.now = lambda: NOW + datetime.timedelta(minutes=2)
        self.run_filler()
        self.assertEqual(self.w.api.starts[-1].get('lookupOnly'), True)
        self.assertEqual(self.w.api.starts[-1]['requestId'], rid)
        self.assertEqual(self.w.api.starts[-1]['task']['target'], first_target)

        # Codex usage returns -> completes recovery on the exact same saved target + requestId
        self.meter('codex_a', 20)
        self.w.now = lambda: NOW + datetime.timedelta(minutes=5)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertEqual(self.w.api.starts[-1]['requestId'], rid)
        self.assertEqual(self.w.api.starts[-1]['task']['target'], first_target)

        # Incomplete/corrupt tiered inflight markers are HELD in isolation (never dispatch or abort the pass)
        self.cfg['machines']['local']['maxAgents'] = 20
        self.cfg['machines']['local']['maxWriters'] = 20
        base_tc = {'jobKind': 'writer', 'provider': 'codex', 'instance': 'codex_a',
                   'model': 'gpt-test-codex', 'effort': 'high', 'family': 'openai'}
        good_tgt = {'providerInstanceId': 'codex_a', 'driverKind': 'codex',
                    'model': 'gpt-test-codex', 'options': [{'id': 'reasoningEffort', 'value': 'high'}]}
        bad_markers = [
            ('missing target', None, base_tc),
            ('missing model', {'providerInstanceId': 'codex_a', 'driverKind': 'codex',
                               'options': [{'id': 'reasoningEffort', 'value': 'high'}]}, base_tc),
            ('missing driverKind', {'providerInstanceId': 'codex_a', 'model': 'gpt-test-codex',
                                    'options': [{'id': 'reasoningEffort', 'value': 'high'}]}, base_tc),
            ('missing options', {'providerInstanceId': 'codex_a', 'driverKind': 'codex',
                                 'model': 'gpt-test-codex'}, base_tc),
            ('driver mismatch', {'providerInstanceId': 'codex_a', 'driverKind': 'claudeAgent',
                                 'model': 'gpt-test-codex',
                                 'options': [{'id': 'reasoningEffort', 'value': 'high'}]}, base_tc),
            # Round-2 Major 2 cases:
            ('missing tierChoice', good_tgt, None),
            ('cleared options vs high effort', {'providerInstanceId': 'codex_a', 'driverKind': 'codex',
                                                'model': 'gpt-test-codex', 'options': []}, base_tc),
            ('mismatched effort option', {'providerInstanceId': 'codex_a', 'driverKind': 'codex',
                                          'model': 'gpt-test-codex',
                                          'options': [{'id': 'reasoningEffort', 'value': 'low'}]}, base_tc),
            ('json array driverKind', {'providerInstanceId': 'codex_a', 'driverKind': ['codex'],
                                       'model': 'gpt-test-codex',
                                       'options': [{'id': 'reasoningEffort', 'value': 'high'}]}, base_tc),
        ]
        for idx, (label, bad_target, tc_val) in enumerate(bad_markers):
            with self.subTest(marker=label):
                iid = f'bad-mk-{idx}'
                ok_iid = f'ok-alongside-{idx}'
                self.item(iid, kind='writer', jobKind='writer')
                self.item(ok_iid, kind='writer', jobKind='writer')
                mk = os.path.join(self.state, 'inflight', iid + '.json')
                os.makedirs(os.path.dirname(mk), exist_ok=True)
                intent = {
                    'requestId': f'{iid}:1', 'parentThreadId': 'thread-orch', 'machine': 'local',
                    'at': NOW.strftime('%Y-%m-%dT%H:%M:%SZ'),
                    'item': {'id': iid, 'title': f'Task {iid}', 'kind': 'writer',
                             'brief': os.path.join(self.tmp, 'briefs', iid + '.md'), 'jobKind': 'writer',
                             'account': 'codex_a'},
                }
                if tc_val is not None:
                    intent['tierChoice'] = tc_val
                if bad_target is not None:
                    intent['target'] = bad_target
                with open(mk, 'w', encoding='utf-8') as f:
                    json.dump(intent, f)
                self.assertEqual(self.run_filler(), 0)
                started_titles = {b['task']['title'] for b in self.w.api.starts}
                self.assertNotIn(f'Task {iid}', started_titles)
                self.assertIn(f'Task {ok_iid}', started_titles)
                self.assertTrue(os.path.exists(mk))
                os.remove(mk)
                os.remove(os.path.join(self.q, iid + '.json'))

        # Stop boundary after writing started/<id>.json and before ledger append (plus torn final JSONL line):
        # recover() writes the ledger row idempotently and survives a torn final line without losing or duplicating rows.
        ledger_path = os.path.join(self.state, sf.LEDGER_FILE)
        with open(ledger_path, 'wb') as f:
            f.write(b'{"type":"run","id":"torn-partial')   # torn final line without trailing newline
        self.item('w-rec', kind='writer', jobKind='writer')
        started_rec = {
            'id': 'w-rec', 'title': 'Task w-rec', 'kind': 'writer', 'jobKind': 'writer',
            'taskId': 'task-rec-1', 'requestId': 'w-rec:99', 'machine': 'local',
            'parentThreadId': 'thread-orch', 'startedAt': NOW.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'chosenModel': {'jobKind': 'writer', 'provider': 'codex', 'providerInstanceId': 'codex_a',
                            'instance': 'codex_a', 'driverKind': 'codex', 'model': 'gpt-test-codex',
                            'effort': 'high', 'options': [{'id': 'reasoningEffort', 'value': 'high'}],
                            'family': 'openai'},
        }
        self.write('queue/started/w-rec.json', json.dumps(started_rec))
        mk_rec = os.path.join(self.state, 'inflight', 'w-rec.json')
        with open(mk_rec, 'w', encoding='utf-8') as f:
            json.dump({'requestId': 'w-rec:99', 'parentThreadId': 'thread-orch', 'machine': 'local',
                       'item': {'id': 'w-rec', 'title': 'Task w-rec', 'kind': 'writer', 'jobKind': 'writer'}}, f)
        self.run_filler()
        self.assertFalse(os.path.exists(mk_rec))
        self.assertFalse(os.path.exists(os.path.join(self.q, 'w-rec.json')))
        # Idempotent: calling record_run_ledger again with the same started record does not duplicate
        sf.record_run_ledger(ledger_path, sf.build_run_ledger_entry(started_rec))
        valid_rows = []
        with open(ledger_path, encoding='utf-8') as f:
            for raw in f.read().splitlines():
                try:
                    valid_rows.append(json.loads(raw))
                except ValueError:
                    pass
        rec_rows = [r for r in valid_rows if r.get('id') == 'w-rec']
        self.assertEqual(len(rec_rows), 1)
        self.assertEqual((rec_rows[0]['requestId'], rec_rows[0]['driverKind'], rec_rows[0]['model'],
                          rec_rows[0]['options']),
                         ('w-rec:99', 'codex', 'gpt-test-codex', [{'id': 'reasoningEffort', 'value': 'high'}]))

    def test_malformed_model_tiers_and_queue_fields_fail_closed_in_isolation(self):
        self.cfg['modelTiers'] = {
            'bad-tier': 'not-a-list',
            'bad-codex-nomodel': [{'provider': 'codex', 'effort': 'high'}],
            'bad-family-tier': [{'provider': 'claude', 'model': 'claude-opus-5-5', 'family': 'unknown-vendor'}],
            'good-tier': [{'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'medium', 'family': 'claude'}],
        }
        self.item('ok-plain', kind='writer')
        self.item('ok-tier', kind='lens', jobKind='good-tier')
        self.item('bad-tier-item', kind='lens', jobKind='bad-tier')
        self.item('bad-nomodel-item', kind='writer', jobKind='bad-codex-nomodel')
        self.item('bad-fam-tier-item', kind='lens', jobKind='bad-family-tier')
        self.item('unknown-tier', kind='lens', jobKind='does-not-exist')
        self.item('bad-combo', kind='writer', jobKind='good-tier', provider='codex')
        self.item('bad-excl', kind='lens', jobKind='good-tier', excludeFamilies='claude')
        self.item('bad-excl-val', kind='lens', jobKind='good-tier', excludeFamilies=['unknown-vendor'])
        self.item('bad-orf-val', kind='lens', jobKind='good-tier', otherReviewerFamily='unknown-vendor')
        self.item('bad-sole', kind='lens', jobKind='good-tier', soleReviewer='yes')
        self.item('bad-disagree', kind='lens', jobKind='good-tier', tier='writer')
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.started_ids(), ['ok-plain', 'ok-tier'])
        for iid in ('bad-tier-item', 'bad-nomodel-item', 'bad-fam-tier-item', 'unknown-tier', 'bad-combo',
                    'bad-excl', 'bad-excl-val', 'bad-orf-val', 'bad-sole', 'bad-disagree'):
            self.assertTrue(os.path.exists(os.path.join(self.q, iid + '.json')), iid)

        # Malformed Claude and Codex usage readings fail closed cleanly without crashing unrelated items in the pass
        fresh = (NOW - datetime.timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%SZ')
        future = (NOW + datetime.timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%SZ')
        self.cfg['machines']['local']['maxAgents'] = 20
        self.cfg['machines']['local']['maxWriters'] = 20
        self.cfg['modelTiers']['codex-only'] = [
            {'provider': 'codex', 'model': 'gpt-test-codex', 'effort': 'high', 'family': 'openai'},
        ]
        self.meter('codex_b', 10)
        claude_bad = [
            ('empty windows', {'checkedAt': fresh, 'windows': []}),
            ('future checkedAt', {'checkedAt': future, 'windows': [{'id': 'five_hour', 'usedPercent': 10}]}),
            ('string usedPercent', {'checkedAt': fresh, 'windows': [{'id': 'five_hour', 'usedPercent': '50'}]}),
            ('missing usedPercent', {'checkedAt': fresh, 'windows': [{'id': 'five_hour'}]}),
            ('invalid resetsAt', {'checkedAt': fresh, 'windows': [{'id': 'five_hour', 'usedPercent': 10,
                                                                   'resetsAt': 'not-a-date'}]}),
            ('all matching windows expired (pacing off)', {'checkedAt': fresh, 'windows': [
                {'id': 'five_hour', 'usedPercent': 10, 'resetsAt': '2026-11-21T11:00:00Z'}]}),
            ('non-dict window', {'checkedAt': fresh, 'windows': ['bad-window']}),
        ]
        for idx, (label, lim) in enumerate(claude_bad):
            with self.subTest(claude_bad=label):
                self.write('caches/claudeAgent.json', json.dumps({'usageLimits': lim}))
                self.item(f'c-blocked-{idx}', kind='lens', jobKind='good-tier')
                self.item(f'x-ok-{idx}', kind='lens', jobKind='codex-only')
                self.assertEqual(self.run_filler(), 0)
                self.assertIn(f'x-ok-{idx}', self.started_ids())
                self.assertNotIn(f'c-blocked-{idx}', self.started_ids())
                os.remove(os.path.join(self.q, f'c-blocked-{idx}.json'))

        # Codex future checkedAt, missing/non-numeric usedPercent, and all-expired fail closed
        self.cfg['machines']['local']['providers']['codex'] = ['codex_a']
        codex_bad = [
            ('future checkedAt', {'checkedAt': future, 'windows': [{'id': 'primary', 'usedPercent': 10}]}),
            ('missing usedPercent', {'checkedAt': fresh, 'windows': [{'id': 'primary'}]}),
            ('string usedPercent', {'checkedAt': fresh, 'windows': [{'id': 'primary', 'usedPercent': '10'}]}),
            ('all expired', {'checkedAt': fresh, 'windows': [{'id': 'primary', 'usedPercent': 10,
                                                              'resetsAt': '2026-11-21T11:00:00Z'}]}),
        ]
        for label, lim in codex_bad:
            with self.subTest(codex_bad=label):
                self.write('caches/codex_a.json', json.dumps({'usageLimits': lim}))
                why = sf.t3_codex_usage.local_problem({'cacheDir': self.caches}, 'codex_a', NOW)
                self.assertIsNotNone(why, label)

        # Non-object modelTiers isolates tiered items while non-tiered items still start
        self.meter('claudeAgent', 10)
        self.cfg['modelTiers'] = ['invalid']
        self.item('ok-plain-2', kind='writer')
        self.item('tier-blocked', kind='lens', jobKind='normal-review')
        self.assertEqual(self.run_filler(), 0)
        self.assertIn('ok-plain-2', self.started_ids())
        self.assertNotIn('tier-blocked', self.started_ids())

    def test_default_review_and_mechanical_tiers_start_claude_at_high(self):
        """Owner rule (#2468): a Claude child runs at high, never medium, on the default tiers too."""
        self.w.prs[42] = green()   # a lens starts only on an open pull request
        self.item('rev-42', kind='lens', jobKind='normal-review', pr=42)
        self.item('mech-1', kind='writer', jobKind='mechanical')
        self.run_filler()
        for iid in ('rev-42', 'mech-1'):
            with open(os.path.join(self.q, 'started', iid + '.json'), encoding='utf-8') as f:
                chosen = json.load(f)['chosenModel']
            self.assertEqual((chosen['model'], chosen['options']),
                             ('claude-opus-5-5', [{'id': 'effort', 'value': 'high'}]), iid)

    def test_started_record_ledger_and_record_finding(self):
        self.cfg['modelTiers'] = {
            'normal-review': [
                {'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'medium', 'family': 'claude'},
            ],
        }
        self.w.prs[42] = green()   # a lens starts only on an open pull request
        self.item('rev-42', kind='lens', jobKind='normal-review', pr=42)
        self.run_filler()
        with open(os.path.join(self.q, 'started', 'rev-42.json'), encoding='utf-8') as f:
            rec = json.load(f)
        self.assertEqual(rec['chosenModel'], {
            'jobKind': 'normal-review', 'provider': 'claude', 'providerInstanceId': 'claudeAgent',
            'instance': 'claudeAgent', 'driverKind': 'claudeAgent',
            'model': 'claude-opus-5-5', 'effort': 'medium',
            'options': [{'id': 'effort', 'value': 'medium'}], 'family': 'claude',
        })
        ledger_path = os.path.join(self.state, sf.LEDGER_FILE)
        with open(ledger_path, encoding='utf-8') as f:
            rows = [json.loads(ln) for ln in f if ln.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['type'], 'run')
        self.assertEqual((rows[0]['id'], rows[0]['requestId'], rows[0]['driverKind'], rows[0]['providerInstanceId'],
                          rows[0]['model'], rows[0]['options'], rows[0]['provider'], rows[0]['pr']),
                         ('rev-42', rec['requestId'], 'claudeAgent', 'claudeAgent', 'claude-opus-5-5',
                          [{'id': 'effort', 'value': 'medium'}], 'claude', 42))

        # Record a confirmed finding via CLI by --run-id, and another by --task-id
        cfg_path = self.write('cfg.json', json.dumps(self.cfg))
        with patch('sys.stdout', new_callable=io.StringIO):
            rc = sf.main(['record-finding', '--config', cfg_path, '--run-id', 'rev-42',
                          '--severity', 'blocker', '--summary', 'missed nil guard'])
        self.assertEqual(rc, 0)
        finding2 = sf.record_finding(self.cfg, task_id=rec['taskId'], severity='major', summary='race on retry',
                                     now=lambda: NOW)
        self.assertEqual((finding2['runId'], finding2['model'], finding2['family']),
                         ('rev-42', 'claude-opus-5-5', 'claude'))

        # Inconsistent run/task/model/provider/family metadata is rejected cleanly
        bad_findings = [
            ('mismatched task_id', dict(run_id='rev-42', task_id='task-other')),
            ('mismatched model', dict(run_id='rev-42', model='gpt-test-codex')),
            ('mismatched provider', dict(task_id=rec['taskId'], provider='codex')),
            ('mismatched family', dict(run_id='rev-42', family='openai')),
            ('mismatched pr', dict(run_id='rev-42', pr=99)),
            ('unknown run_id', dict(run_id='no-such-run', model='claude-opus-5-5')),
            ('unknown task_id', dict(task_id='no-such-task', model='claude-opus-5-5')),
            ('unknown family', dict(model='claude-opus-5-5', provider='claude', family='mystery-ai')),
        ]
        for label, kwargs in bad_findings:
            with self.subTest(bad_finding=label):
                with self.assertRaises(ValueError):
                    sf.record_finding(self.cfg, now=lambda: NOW, **kwargs)
        with patch('sys.stderr', new_callable=io.StringIO):
            rc_bad = sf.main(['record-finding', '--config', cfg_path, '--run-id', 'rev-42', '--model', 'gpt-test-codex'])
        self.assertEqual(rc_bad, 2)

        with open(ledger_path, encoding='utf-8') as f:
            rows = [json.loads(ln) for ln in f if ln.strip()]
        self.assertEqual([r['type'] for r in rows], ['run', 'finding', 'finding'])
        self.assertEqual((rows[1]['runId'], rows[1]['pr'], rows[1]['model'], rows[1]['severity'], rows[1]['summary']),
                         ('rev-42', 42, 'claude-opus-5-5', 'blocker', 'missed nil guard'))

        # Round-2 Major 3: when T3 returns a resolved selection (e.g. pacing gate lowered effort from high to medium),
        # started/<id>.json, tier-runs.jsonl, and record-finding record the resolved effort/options, not the requested ones.
        self.cfg['modelTiers']['writer'] = [
            {'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'high', 'family': 'claude'},
        ]
        self.w.api.resolved_override = lambda _body: {
            'providerInstanceId': 'claudeAgent',
            'driverKind': 'claudeAgent',
            'model': 'claude-opus-5-5',
            'options': [{'id': 'effort', 'value': 'medium'}],
        }
        self.w.prs[77] = green()        # its files are readable: no workflow change, so any machine may take it
        self.item('rev-paced', kind='writer', jobKind='writer', pr=77)
        self.run_filler()
        self.w.api.resolved_override = None
        with open(os.path.join(self.q, 'started', 'rev-paced.json'), encoding='utf-8') as f:
            paced_rec = json.load(f)
        self.assertEqual(paced_rec['effort'], 'medium')
        self.assertEqual(paced_rec['chosenModel']['effort'], 'medium')
        self.assertEqual(paced_rec['chosenModel']['options'], [{'id': 'effort', 'value': 'medium'}])
        with open(ledger_path, encoding='utf-8') as f:
            paced_rows = [json.loads(ln) for ln in f if ln.strip()]
        paced_run = [r for r in paced_rows if r.get('type') == 'run' and r.get('id') == 'rev-paced'][0]
        self.assertEqual(paced_run['effort'], 'medium')
        self.assertEqual(paced_run['options'], [{'id': 'effort', 'value': 'medium'}])
        finding_paced = sf.record_finding(self.cfg, run_id='rev-paced', severity='major', summary='lowered effort',
                                          now=lambda: NOW)
        self.assertEqual(finding_paced['effort'], 'medium')

    def test_unavailable_instance_tries_remaining_instances_for_preferred_model_before_fallback(self):
        self.cfg['machines']['local']['providers'] = {
            'claude': ['claude_a', 'claude_b'],
            'codex': ['codex_a'],
        }
        self.cfg['machines']['local']['maxAgents'] = 20
        self.cfg['machines']['local']['maxWriters'] = 20
        self.cfg['modelTiers'] = {
            'writer': [
                {'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'high', 'family': 'claude'},
                {'provider': 'codex', 'model': 'gpt-test-codex', 'effort': 'high', 'family': 'openai'},
            ],
            'design': [
                {'provider': 'claude', 'model': 'claude-fable-5-2', 'effort': 'high', 'family': 'claude'},
                {'provider': 'claude', 'model': 'claude-opus-5-5', 'effort': 'high', 'family': 'claude'},
            ],
        }
        self.meter('claude_a', 10)
        self.meter('claude_b', 10)
        self.meter('codex_a', 10)

        # Case 1: claude_a returns provider_unavailable -> must try claude_b (preferred model), NOT fall back to codex
        self.w.api.refuse_target = {'claude_a': ('provider_unavailable', 'claude_a down')}
        self.item('w-prov-unavail', kind='writer', jobKind='writer')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['w-prov-unavail'])
        with open(os.path.join(self.q, 'started', 'w-prov-unavail.json'), encoding='utf-8') as f:
            rec1 = json.load(f)
        self.assertEqual((rec1['chosenModel']['providerInstanceId'], rec1['chosenModel']['model']),
                         ('claude_b', 'claude-opus-5-5'))

        # Case 2: claude_a returns model_unavailable -> must try claude_b (preferred model), NOT fall back to codex
        self.w.api.refuse_target = {('claude_a', 'claude-opus-5-5'): ('model_unavailable', 'no opus on claude_a')}
        self.item('w-model-unavail', kind='writer', jobKind='writer')
        self.run_filler()
        self.assertIn('w-model-unavail', self.started_ids())
        with open(os.path.join(self.q, 'started', 'w-model-unavail.json'), encoding='utf-8') as f:
            rec2 = json.load(f)
        self.assertEqual((rec2['chosenModel']['providerInstanceId'], rec2['chosenModel']['model']),
                         ('claude_b', 'claude-opus-5-5'))

        # Case 3: model_unavailable for one model on claude_a does NOT block claude_a for a second model in the tier
        self.cfg['machines']['local']['providers']['claude'] = ['claude_a']
        self.w.api.refuse_target = {('claude_a', 'claude-fable-5-2'): ('model_unavailable', 'no fable')}
        self.item('d-fable-fallback', kind='writer', jobKind='design')
        self.run_filler()
        self.assertIn('d-fable-fallback', self.started_ids())
        with open(os.path.join(self.q, 'started', 'd-fable-fallback.json'), encoding='utf-8') as f:
            rec3 = json.load(f)
        self.assertEqual((rec3['chosenModel']['providerInstanceId'], rec3['chosenModel']['model']),
                         ('claude_a', 'claude-opus-5-5'))


GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@invalid', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@invalid', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')


class WorkflowProbe(unittest.TestCase):
    """The real push probe against a local bare repository standing in for GitHub; its pre-receive hook refuses a
    new workflow commit with GitHub's words, as GitHub does for a token without the workflow permission."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='slot-filler-probe-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.remote = os.path.join(self.tmp, 'remote.git')
        subprocess.run(['git', 'init', '--bare', '-q', self.remote], check=True)
        self.ref = sf.probe_ref('my pc')

    def git(self, *args, stdin=None):
        return subprocess.run(['git', '-C', self.remote, *args], input=stdin, capture_output=True, text=True,
                              check=True).stdout.strip()

    def test_a_push_that_goes_through_is_yes_and_leaves_no_ref(self):
        self.assertEqual(self.ref, 'refs/heads/probe/workflows-my-pc')
        seen = os.path.join(self.tmp, 'seen')
        hook = os.path.join(self.remote, 'hooks', 'pre-receive')
        with open(hook, 'w') as f:
            f.write(f'#!/bin/sh\nwhile read old new ref; do\n  case "$new" in 0000000*) ;; *)\n'
                    f'    git diff-tree --root --no-commit-id --name-only -r "$new" >> "{seen}";;\n  esac\ndone\n')
        os.chmod(hook, 0o755)
        self.assertIs(sf.probe_workflow_push(self.remote, self.ref), True)
        with open(seen) as f:
            self.assertEqual(f.read(), '.github/workflows/probe.yml\n')    # a workflow change, nothing else
        self.assertEqual(self.git('for-each-ref'), '')

    def test_a_refusal_for_the_workflow_permission_is_no_and_a_ref_left_by_a_stopped_probe_goes(self):
        blob = self.git('hash-object', '-w', '--stdin', stdin='left over\n')
        tree = self.git('mktree', stdin=f'100644 blob {blob}\tleft-over.txt\n')
        commit = subprocess.run(['git', '-C', self.remote, 'commit-tree', tree, '-m', 'left over'], capture_output=True,
                                text=True, check=True, env=GIT_ENV).stdout.strip()
        self.git('update-ref', self.ref, commit)
        hook = os.path.join(self.remote, 'hooks', 'pre-receive')
        with open(hook, 'w') as f:
            f.write('#!/bin/sh\nwhile read old new ref; do\n  case "$new" in 0000000*) ;; *)\n'
                    '    echo "refusing to allow a Personal Access Token to create or update workflow '
                    '.github/workflows/probe.yml without workflow scope" >&2; exit 1;;\n  esac\ndone\n')
        os.chmod(hook, 0o755)
        self.assertIs(sf.probe_workflow_push(self.remote, self.ref), False)
        self.assertEqual(self.git('for-each-ref'), '')

    def test_a_remote_that_does_not_answer_is_unknown(self):
        self.assertIsNone(sf.probe_workflow_push(os.path.join(self.tmp, 'missing.git'), self.ref))


# What GitHub does for a token without the workflow permission: a new commit that changes .github/workflows/ is refused.
REFUSE_WORKFLOWS = '''#!/bin/sh
while read old new ref; do
  case "$new" in 0000000*) continue;; esac
  for c in $(git rev-list "$new" --not --all); do
    if git diff-tree --root --no-commit-id --name-only -r "$c" | grep -q '^\\.github/workflows/'; then
      echo "refusing to allow a Personal Access Token to create or update workflow without workflow scope" >&2
      exit 1
    fi
  done
done
'''


class Recovery(unittest.TestCase):
    """The writer's recovery snippet (from its task text) and `slot-filler restore`, with real git: a bare origin
    whose hook refuses workflow changes as GitHub does, a writer's clone, and a second clone for the restore."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='slot-filler-recovery-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.origin = os.path.join(self.tmp, 'origin.git')
        self.writer = os.path.join(self.tmp, 'writer')
        self.git(self.tmp, 'init', '--bare', '-q', '-b', 'main', self.origin)
        self.git(self.tmp, 'clone', '-q', self.origin, self.writer)
        self.write(self.writer, 'README.md', 'one\n')
        self.git(self.writer, 'add', '-A')
        self.git(self.writer, 'commit', '-q', '-m', 'one')
        self.git(self.writer, 'push', '-q', 'origin', 'HEAD:main')
        self.hook = os.path.join(self.origin, 'hooks', 'pre-receive')
        with open(self.hook, 'w') as f:
            f.write(REFUSE_WORKFLOWS)
        os.chmod(self.hook, 0o755)
        self.git(self.writer, 'checkout', '-q', '-b', 'fix/ci')
        self.write(self.writer, '.github/workflows/ci.yml', 'on: push\n')
        self.git(self.writer, 'add', '-A')
        self.git(self.writer, 'commit', '-q', '-m', 'ci change')
        self.head = self.git(self.writer, 'rev-parse', 'HEAD')

    def git(self, cwd, *args, check=True):
        r = subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, env=GIT_ENV)
        if check and r.returncode:
            raise AssertionError(f'git {" ".join(args)}: {r.stderr}')
        return r.stdout.strip() if check else r

    def write(self, root, rel, text):
        os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
        with open(os.path.join(root, rel), 'w') as f:
            f.write(text)

    def save(self, script=None):
        return subprocess.run(['sh', '-c', script or sf.recovery_script('w-fix-9')], cwd=self.writer,
                              capture_output=True, text=True, env=GIT_ENV)

    def restore(self):
        """`restore` from another clone, on a machine whose token can push workflows: (exit, output)."""
        if os.path.exists(self.hook):
            os.remove(self.hook)
        other = os.path.join(self.tmp, 'other')
        if not os.path.isdir(other):
            self.git(self.tmp, 'clone', '-q', self.origin, other)
        out = io.StringIO()
        with patch.dict(os.environ, GIT_ENV):
            return sf.restore(other, 'w-fix-9', out), out.getvalue()

    def test_the_bundle_footer_delivers_the_commits_to_a_second_checkout(self):
        base = self.git(self.writer, 'rev-parse', 'main')
        script = sf.BUNDLE_DELIVERY.split('```sh\n')[1].split('```')[0]

        def copy(start, stage):
            code = script.replace('REPLACE_WITH_SAVED_BASE_SHA', start).replace('copy=progress', 'copy=' + stage)
            r = self.save(f'TMPDIR="{self.tmp}"\nexport TMPDIR\n' + code)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout

        self.assertIn('No new commits', copy(self.head, 'progress'))
        small = copy(base, 'final')
        data = base64.b64decode(small.splitlines()[-1], validate=True)
        self.assertLessEqual(len(base64.b64encode(data)), 20_000)
        progress = copy(base, 'progress')
        self.assertIn('attach', progress)
        self.assertNotIn(small.splitlines()[-1], progress)
        self.assertIn(hashlib.sha256(data).hexdigest(), small)

        # Below 20 KB as a file, above it as base64.
        with open(os.path.join(self.writer, 'larger'), 'wb') as f:
            f.write(hashlib.shake_256(b'larger step').digest(15_001))
        self.git(self.writer, 'add', 'larger')
        self.git(self.writer, 'commit', '-qm', 'larger step')
        head = self.git(self.writer, 'rev-parse', 'HEAD')
        large = copy(base, 'final')
        self.assertIn('attach ', large)
        path = large.split('attach ')[1].strip()
        with open(path, 'rb') as f:
            data = f.read()
        self.assertLess(len(data), 20_000)
        self.assertGreater(len(base64.b64encode(data)), 20_000)
        self.assertLess(len(large), 1000)
        for value in (base, head, head + '.bundle', hashlib.sha256(data).hexdigest()):
            self.assertIn(value, large)
        other = os.path.join(self.tmp, 'other')
        self.git(self.tmp, 'clone', '-q', self.origin, other)
        with open(os.path.join(other, 'work.bundle'), 'wb') as f:
            f.write(data)
        self.git(other, 'bundle', 'verify', 'work.bundle')
        self.git(other, 'fetch', './work.bundle', 'HEAD')
        self.assertEqual(self.git(other, 'rev-parse', 'FETCH_HEAD'), head)

    def test_a_refused_push_is_saved_as_a_recovery_branch_holding_only_a_valid_bundle(self):
        self.assertNotEqual(self.git(self.writer, 'push', '-q', 'origin', 'fix/ci', check=False).returncode, 0)
        r = self.save()
        self.assertEqual(r.returncode, 0, r.stderr)
        tip = self.git(self.origin, 'rev-parse', 'refs/heads/recovery/w-fix-9')
        self.assertEqual(self.git(self.origin, 'ls-tree', '-r', '--name-only', tip), 'recovery/fix-ci.bundle')
        bundle = os.path.join(self.tmp, 'got.bundle')
        with open(bundle, 'wb') as f:
            f.write(subprocess.run(['git', 'cat-file', 'blob', f'{tip}:recovery/fix-ci.bundle'], cwd=self.origin,
                                   capture_output=True, check=True).stdout)
        self.git(self.origin, 'bundle', 'verify', '-q', bundle)
        self.assertEqual(self.git(self.origin, 'bundle', 'list-heads', bundle), f'{self.head} refs/heads/fix/ci')

    def test_restore_pushes_the_work_from_a_machine_that_can_and_deletes_the_recovery_branch(self):
        self.assertEqual(self.save().returncode, 0)
        code, out = self.restore()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.git(self.origin, 'rev-parse', 'refs/heads/fix/ci'), self.head)
        self.assertEqual(self.git(self.origin, 'for-each-ref', 'refs/heads/recovery/'), '')
        self.assertIn('pushed fix/ci', out)

    def test_a_restore_push_refused_for_workflows_marks_this_machine_refused(self):
        # #1657: wherever a workflow push is refused, refusedAt is written, so a kept yes is measured again
        self.assertEqual(self.save().returncode, 0)
        other = os.path.join(self.tmp, 'other')
        self.git(self.tmp, 'clone', '-q', self.origin, other)
        state = os.path.join(self.tmp, 'state')
        cfg = os.path.join(self.tmp, 'cfg.json')
        with open(cfg, 'w') as f:
            json.dump({'stateDir': state, 'machines': {'here': {}}}, f)
        out = io.StringIO()
        with patch.dict(os.environ, GIT_ENV), contextlib.redirect_stdout(out):
            self.assertEqual(sf.main(['restore', 'w-fix-9', '--repo-dir', other, '--config', cfg]), 1)
        self.assertIn('push of fix/ci refused', out.getvalue())
        with open(os.path.join(state, 'capabilities.json')) as f:
            self.assertIsInstance(json.load(f)['here']['refusedAt'], float)

    def test_restore_pushes_only_the_items_own_branch_never_another_one_in_the_bundle(self):
        self.git(self.writer, 'checkout', '-q', 'main')
        self.write(self.writer, 'README.md', 'unreviewed\n')
        self.git(self.writer, 'commit', '-q', '-am', 'on main')
        self.git(self.writer, 'checkout', '-q', 'fix/ci')
        main = self.git(self.origin, 'rev-parse', 'refs/heads/main')
        r = self.save(sf.recovery_script('w-fix-9').replace('"$f" "$b"', '"$f" "$b" main'))   # main in it too
        self.assertEqual(r.returncode, 0, r.stderr)
        other = os.path.join(self.tmp, 'other')
        self.git(self.tmp, 'clone', '-q', self.origin, other)
        self.git(other, 'update-ref', 'refs/recovered/fix/ci', main)   # left by an earlier restore
        code, out = self.restore()
        self.assertEqual(code, 0, out)                       # the item's work is back
        self.assertEqual(self.git(self.origin, 'rev-parse', 'refs/heads/fix/ci'), self.head)
        self.assertEqual(self.git(self.origin, 'rev-parse', 'refs/heads/main'), main)
        self.assertIn('fix/ci pushed; not pushed, not the item\'s branch: refs/heads/main', out.splitlines()[-1])
        self.assertNotEqual(self.git(self.origin, 'for-each-ref', 'refs/heads/recovery/'), '')

    def test_restore_refuses_a_bad_bundle_a_branch_that_moved_on_and_the_default_branch(self):
        def refused(why):
            code, out = self.restore()
            self.assertEqual(code, 1, out)
            self.assertIn(why, out)
            self.assertNotEqual(self.git(self.origin, 'for-each-ref', 'refs/heads/recovery/'), '')
        self.assertEqual(self.save(sf.recovery_script('w-fix-9').replace('recovery of $b', 'recovery of main'))
                         .returncode, 0)
        refused('the repo\'s default branch')
        self.assertEqual(self.save(sf.recovery_script('w-fix-9').replace(
            'git bundle create "$f"', 'echo not-a-bundle > "$f"; true')).returncode, 0)
        refused('git bundle verify failed')
        self.assertEqual(self.save().returncode, 0)
        moved = self.git(self.origin, 'commit-tree', self.git(self.origin, 'rev-parse', 'main^{tree}'), '-p', 'main',
                         '-m', 'pushed meanwhile')
        self.git(self.origin, 'update-ref', 'refs/heads/fix/ci', moved)
        refused('push of fix/ci refused')
        self.assertEqual(self.git(self.origin, 'rev-parse', 'refs/heads/fix/ci'), moved)

    def test_saving_again_replaces_the_writers_own_stale_recovery_branch(self):
        self.assertEqual(self.save().returncode, 0)
        first = self.git(self.origin, 'rev-parse', 'refs/heads/recovery/w-fix-9')
        self.write(self.writer, 'fix.txt', 'more\n')
        self.git(self.writer, 'add', '-A')
        self.git(self.writer, 'commit', '-q', '-m', 'more')
        r = self.save()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(self.git(self.origin, 'rev-parse', 'refs/heads/recovery/w-fix-9'), first)


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        with open(os.path.join(KIT, 'bin', 'slot-filler')) as f:
            source = f.read()
        for rule, (text, broken, test) in MUTATIONS.items():
            with self.subTest(rule=rule):
                self.assertEqual(source.count(text), 1, f'{rule}: the text is not in bin/slot-filler exactly once')
                tmp = tempfile.mkdtemp(prefix='slot-filler-red-')
                try:
                    copy = os.path.join(tmp, 'slot-filler')
                    with open(copy, 'w') as f:
                        f.write(source.replace(text, broken))
                    r = subprocess.run([sys.executable, '-I', '-B', THIS, test], capture_output=True, text=True,
                                       timeout=300, env=dict(os.environ, SLOT_FILLER_BIN=copy),
                                       stdin=subprocess.DEVNULL)
                    self.assertIn('Ran 1 test', r.stderr, f'{rule}: {test} did not run:\n{r.stderr[-800:]}')
                    self.assertNotEqual(r.returncode, 0, f'{test} still passes with {rule!r} broken')
                finally:
                    shutil.rmtree(tmp, ignore_errors=True)


class FocusAndAreas(Base):
    """fork issue #1858: the filler starts nothing outside the config's focus, and one area's work is one unit: one
    pull request for its issues, one lens run for its ready lens items."""

    def setUp(self):
        super().setUp()
        self.cfg['areas'] = {'ci': {'paths': ['.github/**', 'tools/ci-*/*.py'], 'labels': ['area:ci']},
                             'app': {'paths': ['src/**'], 'labels': ['area:app']}}

    def held_ids(self):
        d = os.path.join(self.q, 'held')
        return sorted(n[:-5] for n in os.listdir(d)) if os.path.isdir(d) else []

    def record(self, iid):
        with open(os.path.join(self.q, 'started', iid + '.json')) as f:
            return json.load(f)

    def lines(self, text):
        return [l for l in self.log_lines() if text in l]

    def lens(self, iid, pr, **extra):
        path = self.item(iid, kind='lens', lens='code', pr=pr, **extra)
        self.write(f'briefs/{iid}.md', f'Part of {iid}.\n\nLens rules.\nBe strict.\n')
        return path

    # --- focus ---
    def test_the_focus_holds_other_areas_once_and_lifting_it_releases_them(self):
        self.cfg['focus'] = ['ci']
        self.item('c1', area='ci')
        self.item('a1', area='app', mtime=1000)
        for _ in range(3):
            self.run_filler()
        self.assertEqual((self.started_ids(), self.held_ids()), (['c1'], ['a1']))
        self.assertEqual(len(self.lines('a1')), 1)
        self.assertIn('held a1: area app is not in the focus (ci)', self.lines('a1')[0])
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('focus: ci; held outside it: a1', out.getvalue())
        self.cfg['focus'] = []
        self.run_filler()
        self.assertEqual((self.started_ids(), self.held_ids()), (['a1', 'c1'], []))

    def test_a_release_stopped_between_its_two_steps_is_finished_and_never_replaces_a_queue_item(self):
        os.makedirs(os.path.join(self.q, 'held'))
        for iid in ('half', 'other'):
            path = self.item(iid, area='app', readyWhen={'type': 'pr-merged', 'pr': 7})
            held = os.path.join(self.q, 'held', iid + '.json')
            os.link(path, held) if iid == 'half' else self.write(f'queue/held/{iid}.json', '{"id": "other"}')
        self.w.prs[7] = green()
        self.run_filler()
        self.assertEqual(self.held_ids(), ['other'])
        self.assertTrue(self.lines('held/other.json stays held: the queue has another item with that id'))
        self.assertEqual(sorted(os.path.basename(x) for x in sf.Filler(self.cfg, self.w).queue_files()),
                         ['half.json', 'other.json'])

    def test_an_item_without_an_area_is_judged_by_paths_or_labels_and_an_unknown_one_is_held(self):
        self.cfg['focus'] = ['ci']
        self.cfg['machines']['local'].update(maxAgents=9, maxWriters=9)
        self.w.prs = {1: dict(green(), files=['.github/workflows/a/b.yml', 'README.md']),
                      2: dict(green(), files=['tools/ci-x/run.py']),
                      3: dict(green(), files=['tools/ci-x/deep/run.py']),          # `*` stays in one folder
                      4: dict(green(), files=['src/a', 'src/b', '.github/c']),     # mostly the app
                      5: dict(green(), files=['docs/a', 'docs/b', '.github/c']),   # mostly no area
                      6: dict(green(), files=['.github/a', 'src/a', 'src/x/a', '.github/b'])}   # half: the focus wins
        self.w.issues = {20: {'labels': ['AREA:CI']}, 21: {'labels': ['area:app', 'area:ci']}, 22: {'labels': ['x']}}
        self.cfg['machines'] = {'local': self.cfg['machines']['local']}
        self.w.token_scopes = ['repo', 'workflow']
        for n in self.w.prs:
            self.item(f'p{n}', pr=n)
        for n in self.w.issues:
            self.item(f'i{n}', issue=n)
        self.item('none')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['i20', 'i21', 'p1', 'p2', 'p6'])
        self.assertEqual(self.held_ids(), ['i22', 'none', 'p3', 'p4', 'p5'])
        self.assertIn('its area is unknown', self.lines('held none')[0])
        asked = len(self.w.gh_calls)
        self.run_filler()
        self.assertEqual(len(self.w.gh_calls), asked)        # the answers are kept, not asked each tick

    def test_an_item_waits_in_the_queue_while_github_does_not_say_its_area(self):
        self.cfg['focus'] = ['ci']
        self.w.prs = {1: dict(green(), files=['src/a'])}
        self.item('w1', pr=1)
        self.w.gh_down = True
        self.run_filler()
        self.assertEqual((self.started_ids(), self.held_ids()), ([], []))
        self.assertTrue(self.lines('waiting w1: its area is unknown while pr #1 is unreadable'))
        self.w.gh_down = False
        self.run_filler()
        self.assertEqual((self.started_ids(), self.held_ids()), ([], ['w1']))

    def test_the_filler_queues_no_step_for_a_pull_request_outside_the_focus(self):
        self.cfg['focus'] = ['ci']
        self.cfg['autostep'] = {'enabled': True, 'writerRules': self.write('rules/w.md', 'Writer rules.\n')}
        self.cfg['fixRed'] = {'brief': self.write('rules/red.md', 'Fix {pr}.\n')}
        red = dict(green('b' * 40), checks=[{'id': 1, 'status': 'completed', 'conclusion': 'failure'}], files=['src/b'])
        self.w.prs = {7: dict(green(), files=['src/a']), 8: dict(green(), files=['.github/a']), 9: red}
        self.item('follow', area='ci', readyWhen={'type': 'pr-green', 'pr': 9})
        self.write('queue/lens-watch/7.json', json.dumps({'pr': 7, 'lenses': [{'lens': 'state'}]}))
        self.w.api.steps = [row(7, LENS1), row(8, LENS1)]
        self.run_filler()
        self.assertEqual(self.started_ids(), [f'auto-8-{H7}-lens-r1-code-opus'])
        self.assertEqual(self.held_ids(), [])
        for text in (f'autostep #7: lens {H7} waits: area app is not in the focus', 'waiting lens-watch/7.json: area app',
                     'not queueing a fix-red writer for PR #9: area app is not in the focus'):
            self.assertTrue(self.lines(text), text)
        self.cfg['focus'] = []
        os.remove(os.path.join(self.q, 'lens-watch', '7.json'))
        self.w.now = lambda: NOW + datetime.timedelta(minutes=6)     # the next sweep
        self.run_filler()
        self.assertIn(f'auto-7-{H7}-lens-r1-code-opus', self.started_ids())

    def test_bad_focus_and_area_config_is_refused_and_a_map_file_is_read(self):
        path = self.write('config.json', '')
        areas = self.write('repo/areas.json', json.dumps(self.cfg['areas']))
        for extra, why in (({'focus': ['cii']}, '"focus" names cii, not in "areas" (ci, app)'),
                           ({'focus': 'ci'}, '"focus" must list area names'),
                           ({'areas': {'ci': {'path': ['x']}}}, 'must map each area name'),
                           ({'areas': areas + '.gone'}, 'unreadable'),
                           ({'writerBatch': {'maxIssues': 0}}, '"maxIssues" is a whole number, 1 or more')):
            self.write('config.json', json.dumps(dict(self.cfg, **extra)))
            with self.assertRaises(sf.ConfigError) as e:
                sf.load_config(path)
            self.assertIn(why, str(e.exception))
        self.write('config.json', json.dumps(dict(self.cfg, areas=areas, focus=['ci'])))
        self.assertEqual(sf.load_config(path)['areas'], self.cfg['areas'])

    def test_add_takes_an_area_and_an_issue_and_refuses_an_area_the_map_lacks(self):
        brief = self.write('briefs/n.md', 'Do it.\n')
        for area, rc, says in (('ci', 0, ''), ('cii', 3, '"area" cii is not in the config\'s "areas" (ci, app)')):
            err = io.StringIO()
            it = {'id': f'n-{area}', 'title': 'N', 'kind': 'writer', 'brief': brief, 'area': area, 'issue': 5,
                  'ownerChoices': {'type': 'none', 'reason': 'Routine maintenance.'}}
            self.assertEqual(sf.add(self.cfg, json.dumps(it), world=self.w, out=io.StringIO(), err=err), rc)
            self.assertIn(says, err.getvalue())

    def test_work_the_focus_holds_still_keeps_the_ready_label_off(self):
        self.cfg.update(focus=['ci'], autostep={'enabled': True, 'writerRules': self.write('rules/w.md', 'Rules.\n')})
        self.cfg['machines']['local']['maxAgents'] = self.cfg['machines']['north']['maxAgents'] = 0
        self.w.prs = {n: dict(green(), files=['src/a']) for n in (7, 8, 9)}
        self.w.api.steps = [row(n, {'type': 'label', 'why': 'clean'}) for n in (7, 8, 9)]
        self.item('w-fix-7', area='app', pr=7)
        self.lens('extra', 8, area='app')
        self.write('queue/held/w-fix-9.json', '{broken')          # one nobody can read counts by its id
        labels = lambda: [c[3] for c in self.w.gh_calls if c[:3] == ['api', '-X', 'POST']]  # noqa: E731
        for minute in (0, 6, 12):
            self.w.now = lambda m=minute: NOW + datetime.timedelta(minutes=m)
            self.run_filler()
        self.assertEqual((self.held_ids(), labels()), (['extra', 'w-fix-7', 'w-fix-9'], []))
        self.assertTrue(self.lines(f'autostep #7: label {H7} waits: w-fix-7 still in flight for it'))
        for iid in self.held_ids():
            os.remove(os.path.join(self.q, 'held', iid + '.json'))
        self.w.now = lambda: NOW + datetime.timedelta(minutes=18)
        self.run_filler()
        self.assertEqual(labels(), [f'repos/example/app/issues/{n}/labels' for n in (7, 8, 9)])

    def test_a_held_step_of_an_old_head_is_cancelled_like_a_queued_one(self):
        self.cfg['autostep'] = {'enabled': True, 'writerRules': self.write('rules/w.md', 'Rules.\n')}
        self.cfg['machines']['local']['maxAgents'] = self.cfg['machines']['north']['maxAgents'] = 0
        self.w.prs = {7: dict(green(), files=['src/a'])}
        self.w.api.steps = [row(7, LENS1)]
        self.run_filler()
        self.cfg['focus'] = ['ci']
        self.run_filler()
        iid = f'auto-7-{H7}-lens-r1-code-opus'
        self.assertEqual(self.held_ids(), [iid])
        self.w.prs[7]['headRefOid'] = HEAD2
        self.w.api.steps = [row(7, {'type': 'label', 'why': 'clean'}, head=HEAD2)]
        self.w.now = lambda: NOW + datetime.timedelta(minutes=6)
        self.run_filler()
        self.assertEqual(self.held_ids(), [])
        self.assertTrue(self.lines(f'autostep: cancelled {iid}'))
        self.assertTrue(self.lines(f'autostep #7: labelled fork:merge-ready on {HEAD2[:7]}'))

    def test_a_held_step_left_in_the_queue_too_by_a_stopped_release_is_cancelled_from_both(self):
        self.cfg['autostep'] = {'enabled': True, 'writerRules': self.write('rules/w.md', 'Rules.\n')}
        self.cfg['machines']['local']['maxAgents'] = self.cfg['machines']['north']['maxAgents'] = 0
        self.w.prs = {7: dict(green(), files=['src/a'])}
        self.w.api.steps = [row(7, LENS1)]
        self.run_filler()
        self.cfg['focus'] = ['ci']
        self.run_filler()
        iid = f'auto-7-{H7}-lens-r1-code-opus'
        os.link(os.path.join(self.q, 'held', iid + '.json'), os.path.join(self.q, iid + '.json'))   # link, no remove
        self.w.prs[7]['headRefOid'] = HEAD2
        self.w.api.steps = [row(7, {'type': 'label', 'why': 'clean'}, head=HEAD2)]
        self.w.now = lambda: NOW + datetime.timedelta(minutes=6)
        self.run_filler()
        self.assertEqual((self.held_ids(), os.path.exists(os.path.join(self.q, iid + '.json'))), ([], False))
        self.assertTrue(os.path.exists(os.path.join(self.tmp, 'cancelled', iid + '.json')))

    def test_a_held_fix_red_item_is_cancelled_once_its_pull_request_is_green(self):
        self.cfg['fixRed'] = {'brief': self.write('rules/red.md', 'Fix {pr}.\n')}
        self.w.prs = {9: dict(green(), files=['src/b'])}
        iid = f'fix-red-9-{H7}'
        self.write(f'queue/held/{iid}.json', json.dumps({'id': iid, 'kind': 'writer', 'title': 'Fix #9',
                                                         'fixRed': {'pr': 9, 'head': HEAD}}))
        self.cfg['focus'] = ['ci']
        self.run_filler()
        self.assertEqual(self.held_ids(), [])
        self.assertTrue(self.lines(f'cancelled {iid}: PR #9'))

    def test_a_hold_never_replaces_another_held_item_of_that_id(self):
        self.cfg['focus'] = ['ci']
        self.write('queue/held/x.json', '{"id": "x", "area": "app"}')
        self.item('x', area='app')
        for _ in range(2):
            self.run_filler()
        with open(os.path.join(self.q, 'held', 'x.json')) as f:
            self.assertEqual(json.load(f), {'id': 'x', 'area': 'app'})
        self.assertTrue(os.path.exists(os.path.join(self.q, 'x.json')))
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(len(self.lines('held/x.json is another item with that id')), 1)

    def test_an_item_that_waits_for_its_area_is_waiting_work_for_the_idle_alarm(self):
        self.cfg.update(focus=['ci'], idleAlarm={'passes': 1})
        self.item('w1', kind='lens', pr=1)
        self.w.gh_down = True
        self.run_filler()
        self.assertEqual(self.w.api.notified, [])

    def test_without_the_new_keys_an_odd_area_or_lens_is_ignored_as_before(self):
        del self.cfg['areas']
        self.w.prs = {1: green(), 2: green()}
        self.item('odd', kind='lens', area='my area', lens=['x'])
        self.lens('l1', 1, area='ci')
        self.lens('l2', 2, area='ci')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1', 'l2', 'odd'])
        self.assertEqual(len(self.w.api.starts), 3)          # and nothing is batched

    # --- one pull request per area ---
    def test_a_pick_folds_the_open_issues_of_one_area_into_one_writer_up_to_the_cap(self):
        self.cfg.update(focus=['ci'], writerBatch={'maxIssues': 3, 'skipLabels': ['status:owner']})
        self.w.token_scopes = ['repo', 'workflow']
        self.w.issues = {n: {'labels': ['area:ci'], 'title': f'CI thing {n}'} for n in range(1, 9)}
        self.w.issues[2]['labels'].append('status:owner')
        self.w.issues[9] = {'labels': ['area:app']}
        self.w.prs = {50: dict(green(), body='## Issues\nPart of #1: nothing finished')}
        self.item('byhand', issue=3, area='ci', readyWhen={'type': 'pr-merged', 'pr': 50})
        backlog = os.path.join(self.tmp, 'backlog')
        self.item('next', folder=backlog, pick='issues', repeat=0, title='Next issues')
        self.item('other', folder=backlog, repeat=0, area='app')
        self.run_filler()
        self.assertEqual(self.started_ids(), ['next.r1'])
        rec = self.record('next.r1')
        self.assertEqual((rec['issues'], rec['area']), ([4, 5, 6], 'ci'))
        self.assertEqual(rec['title'], 'Next issues, area ci: #4, #5, #6')
        with open(rec['brief']) as f:
            text = f.read()
        for part in ('Brief for next.', '- #4: CI thing 4', '- #6: CI thing 6', 'Open ONE pull request for the whole area',
                     'fold every item', 'never one pull request per issue', 'the cap; 2 more open'):
            self.assertIn(part, text)
        self.assertNotIn('#7', text)
        self.assertTrue(self.lines('waiting backlog/other.json: area app is not in the focus (ci)'))
        # its writer ended and opened a pull request: the next run takes only what is left
        self.w.api.live[0].update(live=False, status='completed')
        self.w.prs[51] = dict(green(), body='Closes #4, #5 and #6')
        self.w.now = lambda: NOW + datetime.timedelta(minutes=11)
        self.run_filler()
        self.assertEqual(self.record('next.r2')['issues'], [7, 8])

    def test_a_bundle_pick_leaves_the_pr_to_the_parent_without_marking_issues_left_out(self):
        self.w.issues = {1: {'labels': ['area:ci']}}
        self.item('next', folder=os.path.join(self.tmp, 'backlog'), pick='issues', repeat=0, delivery='bundle')
        self.run_filler()
        rec = self.record('next.r1')
        self.assertNotIn('workflowPush', rec.get('needs', []))
        with open(rec['brief']) as f:
            self.assertIn('Prepare ONE branch', f.read())
        self.w.api.live[0].update(live=False, status='completed')
        self.w.now = lambda: NOW + datetime.timedelta(minutes=11)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['next.r1'])
        self.assertFalse(self.lines('left out #1'))

    def test_a_pick_without_an_issue_to_take_starts_nothing_and_says_so(self):
        self.cfg['focus'] = ['ci']
        self.w.issues = {9: {'labels': ['area:app']}}
        self.item('next', folder=os.path.join(self.tmp, 'backlog'), pick='issues', repeat=0)
        self.run_filler()
        self.assertEqual(self.started_ids(), [])
        self.assertTrue(self.lines('waiting next.r1: no open issue without work under way in ci'))

    def pick_every_half_hour(self, hours, ends='completed'):
        """Runs the filler each 31 minutes; a started writer ends before the next run. The issues of each start."""
        path = os.path.join(self.tmp, 'backlog')
        self.item('next', folder=path, pick='issues', repeat=30)
        got, base = [], self.w.now()
        for i in range(int(hours * 60 / 31) + 1):
            self.w.now = lambda m=i * 31: base + datetime.timedelta(minutes=m)
            for name in ('claudeAgent', 'claude-north'):      # a fresh usage reading
                self.meter(name, 40, age_min=5 - (self.w.now() - NOW).total_seconds() / 60)
            before = len(self.w.api.starts)
            self.run_filler()
            if len(self.w.api.starts) > before:
                last = max((n for n in self.started_ids()), key=lambda n: int(n.rsplit('.r', 1)[1]))
                got.append(self.record(last)['issues'])
            for c in self.w.api.live:
                c.update(live=False, status=ends)
        return got

    def test_an_issue_its_runs_leave_out_is_picked_again_once_a_day_later_and_then_not(self):
        self.w.issues = {5: {'labels': ['area:ci']}}
        self.cfg['focus'] = ['ci']
        self.w.token_scopes = ['repo', 'workflow']
        self.assertEqual(self.pick_every_half_hour(6), [[5]])
        said = self.lines('left out #5: its run next.r1 ended and no open pull request names it')
        self.assertEqual(len(said), 1)
        self.assertIn('not picked again before 2026-11-22T12:31', said[0])
        self.assertTrue(self.lines('(left out by earlier runs: #5)'))
        self.assertEqual(self.pick_every_half_hour(72), [[5]])
        self.assertIn('not picked again until its labels change', self.lines('left out #5: its run next.r2')[0])
        out = io.StringIO()
        sf.status(self.cfg, self.w, out)
        self.assertIn('left out #5: its run next.r2 ended', out.getvalue())
        self.w.issues[6] = {'labels': ['area:ci']}                  # a new issue is picked, without the old one
        self.assertEqual(self.pick_every_half_hour(1), [[6]])
        self.w.issues[5]['labels'].append('decided')                # somebody answered: it counts from zero
        self.assertIn([5], self.pick_every_half_hour(1))

    def test_a_failed_run_does_not_use_up_an_issues_tries_but_waits_the_same_time(self):
        self.w.issues = {5: {'labels': ['area:ci']}}
        self.w.token_scopes = ['repo', 'workflow']
        self.assertEqual(self.pick_every_half_hour(80, ends='failed'), [[5]] * 4)

    def test_an_issue_an_open_pull_request_names_was_not_left_out_and_a_broken_record_starts_empty(self):
        self.w.issues = {5: {'labels': ['area:ci']}}
        self.w.token_scopes = ['repo', 'workflow']
        self.write('state/left-out.json', '{broken')
        self.assertEqual(self.pick_every_half_hour(0), [[5]])
        self.w.prs[50] = dict(green(), body='Part of #5')
        self.w.now = lambda: NOW + datetime.timedelta(minutes=31)
        self.assertEqual(self.pick_every_half_hour(1), [])
        self.w.prs[50]['state'] = 'MERGED'                          # a part landed: the rest is taken at once
        self.w.now = lambda: NOW + datetime.timedelta(minutes=124)
        self.assertEqual(self.pick_every_half_hour(0), [[5]])
        self.assertEqual(self.lines('left out #5'), [])

    # --- one lens run per area ---
    def test_a_lens_that_waits_for_another_pull_requests_merge_is_batched_under_its_own(self):
        self.w.prs = {n: dict(green(str(n) * 40), files=['.github/a']) for n in (1, 2, 5)}
        self.w.prs[5].update(state='MERGED', files=['src/a'])
        self.lens('l1', 1, priority=9)
        self.lens('l2', 2, readyWhen={'type': 'pr-merged', 'pr': 5})
        self.lens('several', 2, prs=[1, 2])                          # names two (open ones): it runs alone
        path = self.item('nameless', kind='lens', lens='code', readyWhen={'type': 'pr-merged', 'pr': 5}, area='ci')
        self.assertTrue(path)
        self.run_filler()
        self.assertEqual(self.record('l1')['batchPrs'], [1, 2])
        self.assertEqual(self.record('l2')['batchOf'], 'l1')
        self.assertEqual(len(self.w.api.starts), 3)
        with open(os.path.join(self.q, 'briefs', 'l1.batch.md')) as f:
            self.assertNotIn('#5', f.read())

    def test_a_batch_too_long_for_its_machine_is_made_smaller(self):
        self.cfg['machines'] = {'north': dict(self.cfg['machines']['north'], maxAgents=5, inlinePreamble={
            'lens': self.write('rules/pre.md', 'p' * 30_000)})}
        self.w.prs = {n: dict(green(str(n) * 40), files=['.github/a']) for n in (1, 2)}
        for n in (1, 2):
            self.lens(f'l{n}', n)
            self.write(f'briefs/l{n}.md', f'{n}' * 39_000)
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1', 'l2'])
        self.assertEqual(len(self.w.api.starts), 2)

    def test_ready_lens_items_of_one_lens_and_area_start_as_one_run(self):
        heads = {n: str(n) * 40 for n in range(1, 7)}
        self.w.prs = {n: dict(green(h), files=['src/a' if n == 5 else '.github/a']) for n, h in heads.items()}
        self.w.prs[6]['checks'] = []
        pinned = lambda n: {'readyWhen': {'type': 'pr-green', 'pr': n, 'head': heads[n]}}  # noqa: E731
        self.lens('l1', 1, priority=9, **pinned(1))
        self.lens('l2-r2', 2, **pinned(2))                     # a round-2 re-check joins
        self.lens('l3', 3, effort='low', **pinned(3))          # another reviewer setting
        self.lens('l5', 5, **pinned(5))                        # another area
        self.lens('l6', 6, **pinned(6))                        # not green yet
        self.run_filler()
        runs = self.w.api.starts
        self.assertEqual(len(runs), 3)
        self.assertEqual(runs[0]['task']['title'], 'lens code, area ci: #1, #2')
        self.assertEqual(self.started_ids(), ['l1', 'l2-r2', 'l3', 'l5'])
        one, two = self.record('l1'), self.record('l2-r2')
        self.assertEqual((one['taskId'], one['batch'], one['title']), (two['taskId'], ['l2-r2'], 'Task l1'))
        self.assertEqual((two['batchOf'], two['pr']), ('l1', 2))
        with open(os.path.join(self.q, 'briefs', 'l1.batch.md')) as f:
            text = f.read()
        for part in (f'#1 at head {heads[1]}', f'#2 at head {heads[2]}', 'Part of l1.', 'Part of l2-r2.',
                     'Post ONE lens comment per pull request'):
            self.assertIn(part, text)
        self.assertEqual(text.count('Be strict.'), 1)          # the shared rules once
        self.assertNotIn('#5', text)

    def test_lens_items_that_fall_back_from_an_account_without_usage_still_share_a_run(self):
        # Q: do Neon lenses of one area start as one Opus run while Neon is held, and is a retried add of each fine?
        self.write('state/holds/antigravity.json', json.dumps({'until': '2026-11-21T13:00:00Z'}))
        self.cfg['usageFallback'] = {'antigravity': dict(sf.DEFAULT_USAGE_FALLBACK['antigravity'], machines=['local'])}
        self.w.prs = {n: dict(green(str(n) * 40), files=['.github/a']) for n in (1, 2)}
        neon = {'account': 'antigravity', 'model': 'gemini-4-neon', 'effort': 'high', 'machines': ['north']}
        paths = [self.lens('l1', 1, priority=9, **neon), self.lens('l2', 2, **neon)]
        items = [sf.read_json(p) for p in paths]
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 1)
        self.assertEqual(self.w.api.starts[0]['task']['target']['model'], 'claude-opus-5-5')
        one, two = self.record('l1'), self.record('l2')
        self.assertEqual((one['batch'], two['batchOf'], two['taskId']), (['l2'], 'l1', one['taskId']))
        for it in items:
            out = io.StringIO()
            self.assertEqual(sf.add(self.cfg, json.dumps(it), world=self.w, out=out, err=out), 0, out.getvalue())
            self.assertIn('already started, the same item', out.getvalue())

    def test_a_lens_batch_stops_at_its_cap_and_one_that_is_off_runs_each_alone(self):
        self.w.prs = {n: dict(green(str(n) * 40), files=['.github/a']) for n in (1, 2, 3)}
        for cap, starts in ((2, 2), (1, 5)):
            self.cfg['lensBatch'] = {'maxPrs': cap}
            for n in (1, 2, 3):
                self.lens(f'c{cap}-{n}', n)
            self.run_filler()
            self.assertEqual(len(self.w.api.starts), starts)

    def test_a_batch_stopped_after_its_start_is_recorded_for_every_item_and_started_once(self):
        self.w.prs = {n: dict(green(str(n) * 40), files=['.github/a']) for n in (1, 2)}
        self.lens('l1', 1, priority=9)
        self.lens('l2', 2)
        real = sf.Filler.finish_batch
        sf.Filler.finish_batch = lambda *a: (_ for _ in ()).throw(Crash())
        try:
            with self.assertRaises(Crash):
                self.run_filler()
        finally:
            sf.Filler.finish_batch = real
        self.assertEqual(self.started_ids(), ['l1'])
        self.run_filler()
        self.assertEqual(self.started_ids(), ['l1', 'l2'])
        self.assertEqual(len(self.w.api.starts), 1)
        self.assertEqual(self.record('l2')['taskId'], self.record('l1')['taskId'])
        self.assertEqual([n for n in os.listdir(self.q) if n.endswith('.json')], [])

    def test_focus_holds_retryable_off_focus_item_unless_retry_inflight_and_folds_retried_lens(self):
        # 1. Off-focus retryable failed item is held outside focus (not started), unless its .r2 marker is in flight.
        self.cfg['focus'] = ['ci']
        self.item('a1', area='app')
        self.write('queue/started/a1.json', json.dumps({
            'id': 'a1', 'kind': 'writer', 'taskId': 't1', 'parentThreadId': 'thread-orch',
        }))
        self.w.api.live = [{'taskId': 't1', 'status': 'failed', 'live': False}]
        self.run_filler()
        self.assertEqual(self.held_ids(), ['a1'])
        self.assertNotIn('a1.r2', self.started_ids())

        # With an active .r2 inflight marker, hold_unfocused leaves it in queue/.
        os.replace(os.path.join(self.q, 'held', 'a1.json'), os.path.join(self.q, 'a1.json'))
        self.cfg['machines']['north']['environmentId'] = 'env-north'
        self.w.api.link_status = {'env-north': 'unreachable'}
        self.write('state/inflight/a1.r2.json', json.dumps({
            'item': {'id': 'a1.r2', 'retryOf': 'a1', 'kind': 'writer', 'title': 'Retry'},
            'machine': 'north', 'requestId': 'req-r2', 'parentThreadId': 'thread-orch',
            'from': os.path.join(self.q, 'a1.json'),
        }))
        self.run_filler()
        self.assertEqual(self.held_ids(), [])
        self.assertTrue(os.path.exists(os.path.join(self.q, 'a1.json')))

        # 2. A retried lens (with retryOf) still folds into a lens batch and finish_batch removes its queue file.
        os.remove(os.path.join(self.state, 'inflight', 'a1.r2.json'))
        os.remove(os.path.join(self.q, 'a1.json'))
        self.cfg['focus'] = []
        self.w.prs = {n: dict(green(str(n) * 40), files=['.github/a']) for n in (1, 2)}
        self.lens('l1', 1, priority=9)
        self.lens('l2', 2)
        self.write('queue/started/l2.json', json.dumps({
            'id': 'l2', 'kind': 'lens', 'taskId': 't-l2', 'parentThreadId': 'thread-orch',
        }))
        self.w.api.live.append({'taskId': 't-l2', 'status': 'failed', 'live': False})
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 1)
        self.assertIn('l2.r2', self.started_ids())
        self.assertEqual(self.record('l2.r2')['batchOf'], 'l1')
        self.assertFalse(os.path.exists(os.path.join(self.q, 'l2.json')))

        # 3. Directly-queued retry lens file (queue/l3.r2.json) normalized to retryOf='l3' and folded into a batch
        # removes queue/l3.r2.json (not queue/l3.json), records l3.r2 in batched, and strips 'from' from started/.
        self.w.prs = {n: dict(green(str(n) * 40), files=['.github/a']) for n in (3, 4)}
        self.lens('l4', 4, priority=9)
        self.lens('l3.r2', 3)
        self.write('queue/started/l3.json', json.dumps({
            'id': 'l3', 'kind': 'lens', 'taskId': 't-l3', 'parentThreadId': 'thread-orch',
        }))
        self.write('queue/started/l3.r2.json', json.dumps({
            'id': 'l3.r2', 'retryOf': 'l3', 'kind': 'lens', 'taskId': 't-l3-r2', 'parentThreadId': 'thread-orch',
        }))
        self.w.api.live.extend([
            {'taskId': 't-l3', 'status': 'failed', 'live': False},
            {'taskId': 't-l3-r2', 'status': 'failed', 'live': False},
        ])
        self.run_filler()
        self.assertIn('l3.r3', self.started_ids())
        rec_r3 = self.record('l3.r3')
        self.assertEqual(rec_r3['batchOf'], 'l4')
        self.assertEqual(rec_r3['retryOf'], 'l3')
        self.assertNotIn('from', rec_r3)
        self.assertFalse(os.path.exists(os.path.join(self.q, 'l3.r2.json')))


if __name__ == '__main__':
    unittest.main(verbosity=2)
