"""slot-filler: slot counting, caps, capacity, usage, ready-when, starts that stop half-way, quiet repeat runs, and
broken queue files. No network, no GitHub, no T3: a fake world (the route, gh, the capacity command, the clock).

  python3 -I -B fork-kit/slot-filler/tests/filler.test.py

RedCheck breaks each rule in a copy of bin/slot-filler and shows its test then fails.
"""
import datetime, fcntl, importlib.machinery, importlib.util, json, os, re, shutil, subprocess, sys, tempfile, unittest

THIS = os.path.abspath(__file__)
KIT = os.path.dirname(os.path.dirname(THIS))
BIN = os.environ.get('SLOT_FILLER_BIN') or os.path.join(KIT, 'bin', 'slot-filler')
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


class Crash(Exception):
    """The filler is killed at this point."""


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

    def children(self, parent):
        if self.down:
            raise sf.ApiError('GET /api/fork/delegate: connection refused')
        return {'children': list(self.live), 'parentSettled': self.settled}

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
        if rid not in self.by_request:
            self.by_request[rid] = f'task-{len(self.by_request) + 1}'
            self.live.append({'taskId': self.by_request[rid], 'status': 'running', 'live': True,
                              'environmentId': env})
        if self.crash_after_start:
            self.crash_after_start = False
            raise Crash()
        return {'state': 'started', 'taskId': self.by_request[rid], 'childThreadId': 'thread-' + self.by_request[rid]}


    def pr_steps(self, body):
        self.steps_calls.append(body)
        if self.down or self.steps_down:
            raise sf.ApiError('POST /api/fork/pr-steps: HTTP 502')
        if self.steps_answer is not None:
            return self.steps_answer
        return {'state': 'ok', 'contract': self.steps_contract, 'sweptAt': '2026-11-21T12:00:00Z',
                'cut': self.steps_cut, 'steps': list(self.steps)}

    def notify(self, parent, request_id, text):
        if self.down or self.notify_refuse == 'gone':
            raise sf.ApiError('POST /api/fork/delegate/notify: HTTP 404')
        if self.notify_refuse:
            return {'state': 'refused', 'code': self.notify_refuse, 'message': 'no slot to wake the parent'}
        self.notified.append((parent, request_id, text))
        return {'state': 'sent'}


class FakeWorld:
    def __init__(self):
        self.api = FakeApi()
        self.prs = {}           # n -> {'state', 'headRefOid', 'checks': [..]}
        self.gh_calls = []
        self.gh_down = False
        self.capacity = {}      # command tuple -> (rc, out)
        self.logs = {}          # job id -> its log text
        self.now = lambda: NOW

    def gh(self, args):
        self.gh_calls.append(args)
        if self.gh_down:
            raise RuntimeError('gh: could not connect')
        if args[0] == 'pr':
            p = self.prs[int(args[2])]
            return {'state': p['state'], 'headRefOid': p['headRefOid'], 'isDraft': p.get('draft', False),
                    'labels': [{'name': x} for x in p.get('labels', [])]}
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
        for n, p in self.prs.items():
            if f'/commits/{p["headRefOid"]}/' in args[1]:
                return p.get('checks', [])
        return []

    def gh_text(self, args):
        self.gh_calls.append(args)
        if self.gh_down:
            raise RuntimeError('gh: could not connect')
        return self.logs[args[1].split('/')[-2]]

    def run(self, args):
        return self.capacity.get(tuple(args), (0, 'available=5000MB swapfree=4000MB\nOK\n'))


def green(head=HEAD):
    return {'state': 'OPEN', 'headRefOid': head, 'checks': [{'id': 2, 'status': 'completed', 'conclusion': 'success'}]}


class Base(unittest.TestCase):
    def setUp(self):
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
    def write(self, rel, text):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(text)
        return path

    def meter(self, name, used, age_min=5, windows=None):
        checked = (NOW - datetime.timedelta(minutes=age_min)).strftime('%Y-%m-%dT%H:%M:%SZ')
        win = windows if windows is not None else [{'id': 'five_hour', 'label': '5h', 'usedPercent': used,
                                                    'resetsAt': '2026-11-21T14:00:00Z'}]
        with open(os.path.join(self.caches, name + '.json'), 'w') as f:
            json.dump({'usageLimits': {'checkedAt': checked, 'windows': win}}, f)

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

    def test_children_already_running_take_their_slots(self):
        self.w.api.live = [{'taskId': f'x{i}', 'status': 'running', 'live': True, 'environmentId': None}
                           for i in range(3)]
        self.item('w1')
        self.cfg['machines']['north']['maxAgents'] = 0
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('waiting w1: no machine has room (local full (3/3 agents)' in l for l in self.log_lines()))


class Caps(Base):
    def test_starts_by_priority_until_every_machine_is_full(self):
        for i, p in enumerate((5, 9, 1, 7)):
            self.item(f'w{i}', priority=p, mtime=1000 + i)
        self.item('l0', kind='lens', priority=0)
        self.item('l1', kind='lens', priority=0)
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

    def test_the_start_asks_for_the_model_effort_parent_and_machine(self):
        self.cfg['machines']['north']['worktreeIsolation'] = True     # opted in: its project is a git checkout
        self.item('w1', machines=['north'], role='worker', isolation='worktree')
        self.run_filler()
        b = self.w.api.starts[0]
        self.assertEqual(b['parentThreadId'], 'thread-orch')
        self.assertEqual(b['task']['target'], {'providerInstanceId': 'claudeAgent', 'model': 'claude-opus-5-5',
                                               'options': [{'id': 'effort', 'value': 'high'}],
                                               'environmentId': 'env-north'})
        self.assertIn('Brief for w1.', b['task']['task'])   # another machine: the brief goes inline
        self.assertEqual((b['task']['role'], b['task']['isolation']), ('worker', 'worktree'))
        rec = json.load(open(os.path.join(self.q, 'started', 'w1.json')))
        self.assertEqual((rec['taskId'], rec['machine']), ('task-1', 'north'))
        self.assertFalse(os.path.exists(os.path.join(self.q, 'w1.json')))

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
        self.assertEqual(len({b['requestId'] for b in self.w.api.starts}), 1)   # so the wake goes once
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

    def test_a_parent_settled_by_hand_stops_the_run(self):
        self.w.api.settled = True
        self.item('w1')
        self.assertEqual(self.run_filler(), 1)
        self.assertEqual(self.w.api.starts, [])
        self.assertTrue(any('was settled by hand (handed over to a new orchestrator?)' in l for l in self.log_lines()))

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

    def test_a_gone_parent_stops_the_run(self):
        self.w.api.refuse[None] = ('parent_missing', 'no such thread')
        self.item('w1', priority=2)
        self.item('w2', priority=1)
        self.assertEqual(self.run_filler(), 1)
        self.assertEqual(len(self.w.api.starts), 1)
        self.assertTrue(any('stopped this run: the parent thread is gone' in l for l in self.log_lines()))


class Usage(Base):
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
        self.item('wt1', machines=['north'], isolation='worktree')            # linked: off by default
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
        self.item('w3', machines=['north'])                                    # no isolation: fine there
        self.run_filler()
        self.assertIn('w3', self.started_ids())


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
        self.assertEqual(len(self.w.gh_calls), 2)   # one pr view, one check-runs read


class StopsHalfWay(Base):
    def setUp(self):
        super().setUp()
        self.cfg['machines']['north']['maxAgents'] = 0

    def test_a_crash_after_the_start_never_starts_twice(self):
        self.item('w1')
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

    def test_a_settled_parent_stops_before_a_left_over_start_is_asked(self):
        self.item('w1')
        real = self.w.api.start
        self.w.api.start = lambda body: (_ for _ in ()).throw(Crash())
        with self.assertRaises(Crash):
            self.run_filler()
        self.w.api.start = real
        self.w.api.settled = True
        self.assertEqual(self.run_filler(), 1)
        self.assertEqual(self.w.api.starts, [])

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
        self.item('w1')
        real = self.w.api.start
        self.w.api.start = lambda body: (_ for _ in ()).throw(Crash())
        with self.assertRaises(Crash):
            self.run_filler()
        self.w.api.start = real
        self.cfg['parentThreadId'] = 'thread-new'
        self.run_filler()
        self.run_filler()
        self.assertTrue(all(b.get('lookupOnly') for b in self.w.api.starts))
        self.assertEqual(self.w.api.by_request, {})
        self.assertEqual(len(os.listdir(os.path.join(self.state, 'inflight'))), 1)
        self.assertTrue(any('under the old parent thread-orch' in l for l in self.log_lines()))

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

    def test_t3_down_keeps_the_marker_and_logs_once(self):
        self.item('w1')
        self.w.api.crash_after_start = True
        with self.assertRaises(Crash):
            self.run_filler()
        self.w.api.down = True
        self.assertEqual(self.run_filler(), 1)
        self.assertEqual(self.run_filler(), 1)
        self.assertEqual(len(os.listdir(os.path.join(self.state, 'inflight'))), 1)
        self.assertEqual(sum('stopped this run' in l for l in self.log_lines()), 1)
        self.assertEqual(sum('asking again for w1' in l for l in self.log_lines()), 0)   # the parent check comes first
        self.w.api.down = False
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(sum('asking again for w1' in l for l in self.log_lines()), 1)
        self.assertEqual(self.started_ids(), ['w1'])
        self.assertTrue(any(l.endswith('T3 answers again') for l in self.log_lines()))

    def test_a_queue_file_deleted_mid_start_drops_the_intent(self):
        self.item('w1')
        self.w.api.start = lambda body: (_ for _ in ()).throw(Crash())
        with self.assertRaises(Crash):
            self.run_filler()
        os.remove(os.path.join(self.q, 'w1.json'))
        self.run_filler()
        self.assertEqual(os.listdir(os.path.join(self.state, 'inflight')), [])
        self.assertTrue(any('dropped the intent for w1' in l for l in self.log_lines()))
        self.assertEqual(os.listdir(os.path.join(self.state, 'requests')), [])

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


class Quiet(Base):
    def test_a_second_run_with_nothing_new_writes_nothing(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.cfg['machines']['local']['maxAgents'] = 1
        self.w.prs[7] = {'state': 'OPEN', 'headRefOid': HEAD, 'checks': []}
        self.item('w1')
        self.item('w2')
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
    def test_empty_broken_and_incomplete_files_are_refused_and_kept(self):
        self.write('queue/empty.json', '')
        self.write('queue/notjson.json', '{"id": ')
        self.write('queue/list.json', '[1, 2]')
        self.write('queue/wrongid.json', json.dumps({'id': 'other', 'title': 't', 'kind': 'writer', 'brief': '/x'}))
        self.write('queue/nokind.json', json.dumps({'id': 'nokind', 'title': 't', 'brief': self.rules}))
        self.write('queue/nobrief.json', json.dumps({'id': 'nobrief', 'title': 't', 'kind': 'writer',
                                                     'brief': os.path.join(self.tmp, 'gone.md')}))
        self.write('blank.md', '')
        self.write('queue/blankbrief.json', json.dumps({'id': 'blankbrief', 'title': 't', 'kind': 'writer',
                                                        'brief': os.path.join(self.tmp, 'blank.md')}))
        self.write('queue/badready.json', json.dumps({'id': 'badready', 'title': 't', 'kind': 'writer',
                                                      'brief': self.rules, 'readyWhen': {'type': 'pr-green'}}))
        self.write('queue/badmachine.json', json.dumps({'id': 'badmachine', 'title': 't', 'kind': 'writer',
                                                        'brief': self.rules, 'machines': ['south']}))
        names = sorted(os.listdir(self.q))
        self.run_filler()
        self.assertEqual(self.w.api.starts, [])
        self.assertEqual(sorted(n for n in os.listdir(self.q) if n.endswith('.json')), names)
        lines = self.log_lines()
        for name, why in (('empty', 'empty file'), ('notjson', 'not JSON'), ('list', 'not a JSON object'),
                          ('wrongid', '"id" must equal the file name'), ('nokind', '"kind" must be one of'),
                          ('nobrief', 'is missing'), ('blankbrief', 'is empty'), ('badready', '"readyWhen" must'),
                          ('badmachine', '"machines" must list')):
            self.assertTrue(any(f'refused {name}.json: ' in l and why in l and l.endswith('; kept') for l in lines),
                            name)
        self.run_filler()
        self.assertEqual(self.log_lines(), lines)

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

    def test_an_item_whose_id_was_already_started_is_refused(self):
        self.cfg['machines']['north']['maxAgents'] = 0
        self.item('w1')
        self.run_filler()
        self.item('w1')
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 1)
        self.assertTrue(any('refused w1.json: started/w1.json exists' in l for l in self.log_lines()))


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
        self.assertIn(f'Read {self.rules} fully and follow it.', brief)
        self.run_filler()
        self.assertEqual(len(self.w.api.starts), 2)

    def test_a_new_head_is_a_new_round_and_rounds_stop_at_the_limit(self):
        for h in (HEAD, HEAD2, HEAD3):
            self.w.prs[7] = green(h)
            self.run_filler()
        self.assertEqual(self.started_ids(), ['lens-7-code-a1b2c3d', 'lens-7-code-bbbbbbb',
                                              'lens-7-security-a1b2c3d', 'lens-7-security-bbbbbbb'])
        self.assertTrue(any('not rendering lens-7-code-ccccccc: 2 rounds' in l for l in self.log_lines()))

    def test_a_broken_watch_file_or_missing_rules_is_refused(self):
        self.write('queue/lens-watch/bad.json', '{"pr": "seven"}')
        os.remove(self.rules)
        self.w.prs[7] = green()
        self.run_filler()
        lines = self.log_lines()
        self.assertTrue(any('refused lens-watch/bad.json' in l for l in lines))
        self.assertTrue(any('waiting lens-watch/pr7.json: the lens rules file' in l for l in lines))
        self.assertEqual(self.started_ids(), [])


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

    def test_three_idle_runs_send_one_message_then_at_most_every_15_minutes(self):
        self.runs(2)
        self.assertEqual(self.w.api.notified, [])
        self.runs(1, start=2)
        self.assertEqual(len(self.w.api.notified), 1)
        parent, rid, text = self.w.api.notified[0]
        self.assertEqual(parent, 'thread-orch')
        self.assertTrue(rid.startswith('idle-alarm:'))
        self.assertIn('slots idle: local 3/3 agents (2/2 writers) free since 2026-11-21T12:00:00Z', text)
        self.assertIn('queue+backlog empty for those machines', text)
        self.assertNotIn('north', text)
        self.runs(14, start=3)                              # still idle: no second message inside 15 minutes
        self.assertEqual(len(self.w.api.notified), 1)
        self.runs(1, start=17)
        self.assertEqual(len(self.w.api.notified), 2)
        self.assertEqual(len(self.alarm_lines()), 2)        # every alarm is logged
        self.assertTrue(all('idle alarm sent to thread-orch' in l for l in self.alarm_lines()))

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

    def test_a_ready_item_that_fits_is_waiting_not_idle_but_only_writers_with_no_writer_slot_is(self):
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
        self.runs(3, start=5)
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
        self.assertIn('idle: local 3/3 agents (2/2 writers) free since 2026-11-21T12:00:00Z, 3/3 runs with nothing '
                      'ready for it; last alarm 2026-11-21T12:02:00Z', text)
        self.assertEqual(self.snapshot(), before)           # status writes nothing
        self.w.api.down = True
        out = io.StringIO()
        self.assertEqual(sf.status(self.cfg, self.w, out), 1)
        self.assertIn('T3: no answer', out.getvalue())
        self.assertIn('idle: local', out.getvalue())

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

    # --- the rules ---
    def test_off_unless_enabled(self):
        del self.cfg['autostep']
        self.w.api.steps = [row(7, LENS1)]
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.w.api.steps_calls, [])
        self.assertEqual(self.ids(), [])

    def test_a_green_head_without_a_lens_queues_one_opus_medium_lens(self):
        self.w.api.steps = [row(7, LENS1)]
        self.assertEqual(self.run_filler(), 0)
        self.assertEqual(self.w.api.steps_calls, [{
            'repository': 'example/app', 'configPath': '.github/fork-pr-queue.json',
            'labels': {'ready': 'fork:merge-ready', 'blocked': 'fork:merge-blocked', 'skip': ['do-not-touch']},
            'reviewers': {'critical': ['opus', 'neon'], 'normal': ['opus'], 'light': ['opus']}}])
        iid = f'auto-7-{H7}-lens-r1-code-opus'
        self.assertEqual(self.ids(), [iid])
        it = self.record(iid)
        self.assertEqual((it['kind'], it['role'], it['model'], it['effort']), ('lens', 'review', 'claude-opus-5-5',
                                                                               'medium'))
        self.assertIn(iid, self.started_ids())   # started in the same run
        b = self.brief(iid)
        self.assertIn(HEAD, b)
        self.assertIn('lens code, round 1', b)
        self.assertIn('Lens rules.', b)   # inlined: a child on another machine cannot read this file

    def test_a_critical_change_gets_opus_high_and_neon_high_on_every_lens(self):
        self.w.api.steps = [row(7, critical(['state', 'code']))]
        self.run_filler()
        self.assertEqual(self.ids(), sorted(f'auto-7-{H7}-lens-r1-{lens}-{tag}' for lens in ('state', 'code')
                                            for tag in ('opus', 'neon')))
        neon = self.record(f'auto-7-{H7}-lens-r1-state-neon')
        self.assertEqual((neon['account'], neon['model'], neon['effort']), ('antigravity', 'gemini-4-neon', 'high'))
        self.assertEqual(self.record(f'auto-7-{H7}-lens-r1-state-opus')['effort'], 'high')

    def test_a_red_head_queues_a_fix_writer_with_the_failed_log(self):
        self.w.logs['99'] = '\x1b[31mError: boom in thing.test.ts\x1b[0m\nall fine here\n'
        failing = [{'name': 'test (2)', 'url': 'https://github.com/example/app/actions/runs/1/job/99'},
                   {'name': 'outside', 'url': 'https://ci.example/x'}]
        self.w.api.steps = [row(7, {'type': 'fix', 'failing': failing})]
        self.run_filler()
        iid = f'auto-7-{H7}-fix'
        self.assertEqual(self.ids(), [iid])
        self.assertEqual(self.record(iid)['kind'], 'writer')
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


def read(path):
    with open(path) as f:
        return json.load(f)


MUTATIONS = {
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
        "            why = self.still_wanted(mark)\n", "            why = None\n",
        'Autostep.test_an_item_does_not_start_when_its_pull_request_moved_since_the_sweep'),
    'autostep: hand work holds by every number it names': (
        "            got.update(int(m) for m in ID_NUM_RE.findall(str(iid or it.get('id') or '')))",
        "            pass", 'Autostep.test_hand_work_holds_by_every_pull_request_number_it_names'),
    'settled children free their slot': (
        "if not c.get('live', c.get('status') not in SETTLED):", "if False:",
        'SlotCounting.test_live_children_count_per_machine_and_settled_ones_do_not'),
    'writer cap': (
        "if kind == 'writer' and c['writers'] >=", "if False and c['writers'] >=",
        'Caps.test_starts_by_priority_until_every_machine_is_full'),
    'priority order': (
        "items.sort(key=lambda x: (-x[0]['priority'], x[1], x[0]['id']))", "items.sort(key=lambda x: x[0]['id'])",
        'Caps.test_starts_by_priority_until_every_machine_is_full'),
    'usage full': (
        "if (w.get('usedPercent') or 0) >= maxp:", "if (w.get('usedPercent') or 0) > 200:",
        'Usage.test_full_or_old_meters_skip_the_machine'),
    'usage age': (
        "if age > (u.get('maxAgeMinutes') or 90):", "if age > 100000:",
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
        "        look_only = parent != self.cfg['parentThreadId']\n", "        look_only = False\n",
        'StopsHalfWay.test_an_unstarted_start_of_an_old_parent_is_never_started'),
    'settled before recovery': (
        "        children = self.children()     #", "        self.recover(); children = self.children()     #",
        'StopsHalfWay.test_a_settled_parent_stops_before_a_left_over_start_is_asked'),
    'a far wait is capped': (
        "        if nxt - now > BACKOFF_MAX_S:\n", "        if False:\n",
        'Caps.test_a_wait_set_far_ahead_is_capped'),
    'backoff per machine': (
        "                backoff = self.waiting_on(it['id'], name)\n",
        "                backoff = self.waiting_on(it['id'], 'local') or self.waiting_on(it['id'], 'north')\n",
        'Caps.test_an_offline_machine_does_not_hold_back_a_free_one'),
    'token file mode': (
        "                if mode & 0o077:\n", "                if False:\n",
        'Caps.test_the_token_file_must_be_private'),
    'settled parent stops': (
        "        if answer.get('parentSettled') is True:\n", "        if False:\n",
        'Caps.test_a_parent_settled_by_hand_stops_the_run'),
    'notes stay quiet': (
        "        if AGE_RE.sub('is old', self.notes.get(key) or '') != AGE_RE.sub('is old', line):\n", "        if True:\n",
        'Quiet.test_a_second_run_with_nothing_new_writes_nothing'),
    'broken files are refused': (
        "        if not text.strip():\n            return None, 'empty file'\n", "",
        'BrokenQueueFiles.test_empty_broken_and_incomplete_files_are_refused_and_kept'),
    'account fallback': (
        "            if r is None:\n                return account, '; '.join(skipped) or None\n",
        "            if True:\n                return account, None\n",
        'AccountFallback.test_a_full_first_account_falls_back_to_the_second'),
    'worktree isolation is checked': (
        "        return bool(m.get('worktreeIsolation', not m.get('environmentId')))\n",
        "        return True\n",
        'LinkedMachines.test_worktree_isolation_on_a_machine_without_it_is_refused_when_read'),
    'a usage refusal holds only that account': (
        "        usage = bool(account) and code.startswith('usage_')\n", "        usage = False\n",
        'AccountFallback.test_a_pacing_hold_on_the_first_moves_to_the_second_while_its_meter_is_low'),
    'queue items go first': (
        "        self.fill(queue, counts, pinned, full, wanted)     # queue items always go first\n"
        "        self.fill(backlog, counts, pinned, full, wanted)",
        "        self.fill(backlog, counts, pinned, full, wanted)     # swapped\n"
        "        self.fill(queue, counts, pinned, full, wanted)",
        'Backlog.test_queue_items_go_before_backlog_items'),
    'a repeat waits for its live run': (
        "                if last is not None and last.get('taskId') in self.live_tasks:\n",
        "                if False:\n",
        'Backlog.test_a_repeating_item_runs_again_only_after_its_last_run_and_gap'),
    'a one-off backlog item moves to started': (
        "                run, keep = dict(it, backlog=bid), False\n", "                run, keep = dict(it, backlog=bid), True\n",
        'Backlog.test_a_backlog_item_killed_half_way_is_never_started_twice'),
    'the alarm waits for its runs': (
        "        ripe = [n for n, v in idle.items() if v['passes'] >= passes]\n",
        "        ripe = list(idle)\n",
        'IdleAlarm.test_three_idle_runs_send_one_message_then_at_most_every_15_minutes'),
    'the alarm debounce': (
        "0 <= now.timestamp() - last < every", "False",
        'IdleAlarm.test_three_idle_runs_send_one_message_then_at_most_every_15_minutes'),
    'no alarm without usage': (
        "            if self.capacity(name, 'other') or self.startable(name):\n",
        "            if self.capacity(name, 'other'):\n",
        'IdleAlarm.test_never_when_the_usage_guard_would_refuse_every_account'),
    'no alarm when full': (
        "            if free_a == 0:\n                continue\n", "",
        'IdleAlarm.test_never_when_the_slots_are_full'),
    'lens rounds': (
        "if len(rounds) >= int(lw.get('maxRounds', 2)):", "if False:",
        'Lenses.test_a_new_head_is_a_new_round_and_rounds_stop_at_the_limit'),
}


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


if __name__ == '__main__':
    unittest.main(verbosity=2)
