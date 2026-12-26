"""fork-kit/stacks: leases, holds, teardown and the stale finder with a fake Docker in a temporary folder; holders
that run in their own processes; the CLI on a machine file of the test's own. No root, no docker, no network
beyond binding a local port.

  python3 -I -B fork-kit/stacks/tests/stacks.test.py
"""
import contextlib, datetime, io, json, os, shutil, signal, socket, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(KIT, 'lib')
sys.path.insert(0, LIB)

import stacks as S  # noqa: E402
from stacks import cli, docker as D  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common'))
import free_contract as fc  # noqa: E402

OFFSETS = {'web': 0, 'db': 3}


class FakeDocker:
    """Containers, volumes and networks per compose project, in memory."""

    def __init__(self):
        self.cs, self.vols, self.nets = {}, {}, {}

    def add(self, project, service, state='running'):
        name = f'{project}-{service}-1'
        self.cs[name] = {'name': name, 'project': project, 'service': service, 'state': state, 'health': ''}
        self.vols[f'{project}_data'] = project
        self.nets[f'{project}_default'] = project

    def run(self, args, check=True, timeout=None):
        if args[:2] == ['rm', '-f']:
            for n in args[2:]:
                self.cs.pop(n, None)
        elif args[:3] == ['volume', 'rm', '-f']:
            self.vols.pop(args[3], None)
        elif args[:2] == ['network', 'rm']:
            self.nets.pop(args[2], None)
        return subprocess.CompletedProcess(args, 0, '', '')

    def compose(self, project, compose_file, args, check=True, timeout=None):
        if args[0] == 'down':
            for store in (self.cs, self.vols, self.nets):
                for k in [k for k, v in store.items() if (v['project'] if isinstance(v, dict) else v) == project]:
                    del store[k]
        return subprocess.CompletedProcess(args, 0, '', '')

    def containers(self, project):
        return [{k: c[k] for k in ('name', 'service', 'state', 'health')} for c in self.cs.values()
                if c['project'] == project]

    def volumes(self, project):
        return [v for v, p in self.vols.items() if p == project]

    def networks(self, project):
        return [n for n, p in self.nets.items() if p == project]

    def projects(self, prefix):
        return {p for p in [c['project'] for c in self.cs.values()] + list(self.vols.values())
                + list(self.nets.values()) if p.startswith(prefix)}


# A holder in its own process: holds NAME, acquires on a free-everywhere host, prints its lease, waits for stdin.
CHILD = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import stacks as S
st = S.Stacks(sys.argv[2], 'p-', 50000, 10, 8, docker=object(), free=lambda p: True)
with st.hold(sys.argv[3], 'child'):
    print('held', flush=True)
    sys.stdin.readline()
    print(json.dumps(st.acquire(sys.argv[3], {'a': 0})), flush=True)
    sys.stdin.readline()
'''


class Temp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix='stacks-test-')))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / 'root'
        self.docker = FakeDocker()
        self.st = self.stacks()

    def stacks(self, **kw):
        kw.setdefault('free', lambda p: True)
        return S.Stacks(self.root, 'p-', 50000, 10, 4, docker=self.docker, **kw)

    def child(self, name):
        p = subprocess.Popen([sys.executable, '-I', '-B', '-c', CHILD, LIB, str(self.root), name],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), p.stdin.close(), p.stdout.close()))
        self.assertEqual(p.stdout.readline().strip(), 'held')
        return p


class Leases(Temp):
    def test_parallel_acquires_of_different_names_get_disjoint_blocks(self):
        kids = [self.child(f's{i}') for i in range(4)]
        for k in kids:                              # every child holds; now all acquire at once
            k.stdin.write('\n')
            k.stdin.flush()
        leases = [json.loads(k.stdout.readline()) for k in kids]
        self.assertEqual(sorted(l['slot'] for l in leases), [0, 1, 2, 3])
        self.assertEqual(len({l['ports']['a'] for l in leases}), 4)

    def test_a_port_bound_by_something_else_is_skipped(self):
        with socket.socket() as s:
            s.bind(('0.0.0.0', 0))
            s.listen()
            taken = s.getsockname()[1]
            st = S.Stacks(self.root, 'p-', taken, 2, 4, docker=self.docker)
            with st.hold('x'):
                lease = st.acquire('x', {'a': 0})
        self.assertGreaterEqual(lease['slot'], 1)
        self.assertNotIn(taken, lease['ports'].values())

    def test_acquire_of_a_known_name_returns_the_same_lease(self):
        with self.st.hold('x', 'me'):
            first = self.st.acquire('x', OFFSETS, owner='me')
        again = self.stacks()
        with again.hold('x'):
            self.assertEqual(again.acquire('x', OFFSETS), first)
        self.assertEqual(first['ports'], {'web': 50000, 'db': 50003})
        self.assertEqual(first['schema'], 'stack-lease/1')

    def test_acquire_outside_a_hold_is_refused(self):
        with self.assertRaisesRegex(S.StackError, 'inside stacks.hold'):
            self.st.acquire('x', OFFSETS)

    def test_a_missing_root_is_created(self):
        self.assertEqual(self.st.list(), [])
        with self.st.hold('x'):
            self.st.acquire('x', OFFSETS)
        self.assertTrue((self.root / 'x.json').is_file())

    def test_a_lease_of_an_unknown_schema_is_damaged_and_never_deleted(self):
        self.root.mkdir()
        lease = self.root / 'x.json'
        lease.write_text(json.dumps({'schema': 'stack-lease/2', 'name': 'x', 'project': 'p-x', 'slot': 0,
                                     'ports': {'a': 50000}}))
        (self.root / 'z.json').write_text(json.dumps({'schema': 'stack-lease/1', 'name': 'z', 'project': 'other-z',
                                                      'slot': 1, 'ports': {'a': 50010}}))
        self.assertEqual([(r['name'], r['stale']) for r in self.st.list()],
                         [('x', 'damaged lease'), ('z', 'damaged lease')])
        with self.st.hold('y'):
            with self.assertRaisesRegex(S.StackError, 'x, z is damaged'):
                self.st.acquire('y', OFFSETS)
        with self.st.hold('x'):
            with self.assertRaisesRegex(S.StackError, 'keeps it'):
                self.st.release('x')
        self.assertTrue(lease.is_file())


class Holds(Temp):
    def test_a_holder_killed_with_sigkill_frees_the_hold_at_once(self):
        p = self.child('x')
        self.assertTrue(self.st.busy('x'))
        with self.assertRaisesRegex(S.StackBusy, 'held by child since'):
            with self.st.hold('x'):
                pass
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        self.assertFalse(self.st.busy('x'))
        self.assertIsNone(self.st.holder('x'))
        with self.st.hold('x'):
            pass


class Teardown(Temp):
    def test_release_twice_is_fine(self):
        with self.st.hold('x'):
            self.st.acquire('x', OFFSETS)
            self.docker.add('p-x', 'web')
            self.st.release('x')
            self.st.release('x')
        self.assertIsNone(self.st.get('x'))
        self.assertEqual(self.st.list(), [])
        self.assertEqual((self.docker.cs, self.docker.vols, self.docker.nets), ({}, {}, {}))


class Stale(Temp):
    def test_orphans_are_found_by_the_compose_project_label(self):
        self.docker.add('p-lost', 'web')
        self.docker.add('other-x', 'web')
        self.assertEqual([(r['name'], r['stale']) for r in self.st.list()],
                         [('lost', 'orphan: containers or volumes without a lease')])

    def test_stale_reasons_and_a_held_stack_is_never_stale(self):
        st = self.stacks(owner_alive=lambda o: o != 'gone')
        for name, owner in (('a', 'gone'), ('b', None), ('c', None), ('d', None)):
            with st.hold(name):
                st.acquire(name, OFFSETS, owner=owner)
        self.docker.add('p-c', 'web', state='exited')
        self.docker.add('p-d', 'web')
        with st.hold('b'):
            pass
        rows = {r['name']: r['stale'] for r in st.list()}
        self.assertEqual(rows, {'a': 'owner gone has ended', 'b': 'leased, but nothing runs',
                                'c': 'not running: web', 'd': None})
        with st.hold('b', 'me'):
            row = [r for r in self.stacks().list() if r['name'] == 'b'][0]
        self.assertEqual((row['busy'], row['heldBy']['owner'], row['stale']), (True, 'me', None))


    def test_an_optional_service_never_makes_a_stack_stale_nor_alone_running(self):
        st = self.stacks(optional=['helper'])
        for name in ('a', 'b'):
            with st.hold(name):
                st.acquire(name, OFFSETS)
        self.docker.add('p-a', 'web')
        self.docker.add('p-a', 'helper', state='exited')
        self.docker.add('p-b', 'helper')
        self.assertEqual({r['name']: r['stale'] for r in st.list()}, {'a': None, 'b': 'leased, but nothing runs'})
        self.assertEqual({r['name']: r['stale'] for r in self.stacks().list()},   # without: as any other service
                         {'a': 'not running: helper', 'b': None})


class WithMachineFile(Temp):
    def setUp(self):
        super().setUp()
        self.machine = self.tmp / 'machine.json'
        self.machine.write_text(json.dumps({'version': 1, 'stacks': {
            'stateRoot': str(self.root), 'prefix': 'p-', 'portBase': 50000, 'block': 10, 'maxStacks': 4}}))
        os.chmod(self.machine, 0o644)
        for p in (mock.patch.object(cli, 'MACHINE_PATH', str(self.machine)),
                  mock.patch.object(cli, 'OWNER_UID', os.getuid())):
            p.start()
            self.addCleanup(p.stop)

    def run_cli(self, *argv, stacks=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv), stacks=stacks)
        return code, out.getvalue(), err.getvalue()


class Cli(WithMachineFile):
    def test_host_facts_come_from_the_machine_file(self):
        st = cli.from_machine_file(docker=self.docker)
        self.assertEqual((st.root, st.prefix, st.port_base, st.block, st.max), (self.root, 'p-', 50000, 10, 4))
        with open(os.path.join(os.path.dirname(KIT), 'common', 'machine.example.json')) as f:
            cli.host_facts(json.load(f)['stacks'])

    def test_a_block_past_the_last_port_is_refused(self):
        with self.assertRaisesRegex(cli.machine_file.MachineFileError, 'past port 65535'):
            cli.host_facts({'stateRoot': '/x', 'portBase': 65000, 'block': 100, 'maxStacks': 10})

    def test_a_busy_stack_exits_75_naming_the_holder(self):
        with self.st.hold('x', 'agent-1'):
            code, _, err = self.run_cli('acquire', 'x', '--port', 'web=0', stacks=self.stacks())
        self.assertEqual(code, 75)
        self.assertIn('held by agent-1', err)

    def test_commands_run_under_hold_act_under_it(self):
        script = self.tmp / 'inner.py'
        script.write_text(
            'import os, sys\n'
            "sys.stdout = open(os.devnull, 'w')\n"
            f'sys.path.insert(0, {LIB!r})\n'
            'from stacks import cli\n'
            f'cli.MACHINE_PATH, cli.OWNER_UID = {str(self.machine)!r}, os.getuid()\n'
            "sys.exit(cli.main(['acquire', 'x', '--port', 'web=0']))\n")
        code, _, err = self.run_cli('hold', 'x', '--owner', 'me', '--', sys.executable, '-I', '-B', str(script),
                                    stacks=self.stacks())
        self.assertEqual(code, 0, err)
        # the inner command checks real ports: any free block is right (50000 can be a client's ephemeral port)
        lease = self.st.get('x')
        self.assertEqual(lease['ports'], {'web': 50000 + lease['slot'] * 10})
        self.assertFalse(self.st.busy('x'))


class Busy(WithMachineFile):
    """`stacks busy`: free/v1 for idle restarts (#994 S4), judged by free/v1's one reader."""

    def busy(self, stacks=None):
        code, out, _ = self.run_cli('busy', '--json', stacks=stacks)
        verdict, reason, _ = fc.judge(code, out.encode(), datetime.datetime.now(datetime.timezone.utc))
        return verdict, reason

    def lease(self, name):
        with self.st.hold(name):
            self.st.acquire(name, OFFSETS)

    def test_a_held_stack_is_busy_naming_it_even_without_a_lease(self):
        with self.st.hold('x', 'agent-1'):
            verdict, reason = self.busy()
        self.assertEqual(verdict, 'busy')
        self.assertRegex(reason, r'^stack x held by agent-1 since 20')
        self.assertEqual(self.busy(), ('free', ''))

    def test_a_leased_stack_that_runs_is_busy(self):
        self.lease('x')
        self.docker.add('p-x', 'web')
        self.assertEqual(self.busy(self.stacks()), ('busy', 'stack x runs'))

    def test_stale_stacks_are_free(self):
        for name in ('a', 'b'):
            self.lease(name)
        self.docker.add('p-b', 'web', state='exited')
        self.docker.add('p-lost', 'web')
        self.assertEqual(self.busy(self.stacks()), ('free', ''))

    def test_a_damaged_lease_is_busy(self):
        self.root.mkdir()
        (self.root / 'x.json').write_text('{"schema": "stack-lease/1"')
        self.assertEqual(self.busy(self.stacks()), ('busy', 'stack x damaged lease: whether it runs cannot be told'))

    def test_a_state_root_that_cannot_be_listed_is_busy(self):
        self.root.write_text('')
        verdict, reason = self.busy()
        self.assertEqual(verdict, 'busy')
        self.assertTrue(reason.startswith('cannot tell: '), reason)

    def test_a_host_without_stacks_is_free(self):
        self.assertEqual(self.busy(), ('free', ''))                  # no state root yet
        self.machine.write_text(json.dumps({'version': 1}))
        self.assertEqual(self.busy(), ('free', ''))                  # no "stacks" section

    def test_the_free_script_answers_for_the_stacks_command(self):
        d = Path(os.path.realpath(tempfile.mkdtemp(prefix='stacks-free-')))
        self.addCleanup(shutil.rmtree, d, True)
        command = d / 'stacks'
        command.write_text(f'#!{sys.executable} -IB\nimport sys\nsys.path.insert(0, {LIB!r})\n'
                           f'from stacks import cli\ncli.MACHINE_PATH, cli.OWNER_UID = {str(self.machine)!r}, '
                           f'{os.getuid()}\nsys.exit(cli.main(sys.argv[1:]))\n')
        text = (Path(KIT).parent / 'common' / 'free' / 'stacks-busy').read_text()
        self.assertIn('STACKS=/usr/local/bin/stacks\n', text)
        script = d / 'stacks-busy'
        script.write_text(text.replace('STACKS=/usr/local/bin/stacks\n', f'STACKS={command}\n'))
        for f in (command, script):
            os.chmod(f, 0o755)
        self.assertEqual(fc.ask(str(script))[:2], ('free', ''))
        with self.st.hold('x', 'agent-1'):
            verdict, reason, _ = fc.ask(str(script))
        self.assertEqual(verdict, 'busy')
        self.assertIn('stack x held by agent-1', reason)


class MemUsedMb(unittest.TestCase):
    """Docker.mem_used_mb: real Docker.run/mem_used_mb with run_child faked at the subprocess boundary."""

    def docker_with(self, responder):
        calls = []

        def fake_run(argv, **kw):
            self.assertEqual(argv[0], 'docker')
            args = argv[1:]
            calls.append(args)
            rc, out, err = responder(args)
            return subprocess.CompletedProcess(argv, rc, out, err)

        p = mock.patch.object(D, 'run_child', side_effect=fake_run)
        p.start()
        self.addCleanup(p.stop)
        return D.Docker(), calls

    def test_one_gone_container_does_not_hide_the_others(self):
        running = {'a': '128MiB / 16GiB', 'b': '1.5GiB / 16GiB'}

        def respond(args):
            if args[0] == 'stats':
                asked = args[4:]
                if any(n not in running for n in asked):
                    return 1, '', 'Error response from daemon: No such container: gone'
                return 0, ''.join(f'{n} {running[n]}\n' for n in asked), ''
            if args[0] == 'ps':
                return 0, '\n'.join(running) + '\n', ''
            raise AssertionError(f'unexpected docker args: {args}')

        docker, calls = self.docker_with(respond)
        self.assertEqual(docker.mem_used_mb(['a', 'b', 'gone']), {'a': 128, 'b': 1536})
        self.assertEqual(docker.mem_used_mb(['a', 'b', 'gone']), {'a': 128, 'b': 1536})
        stats_asked = [c[4:] for c in calls if c[0] == 'stats']
        self.assertEqual(stats_asked, [['a', 'b', 'gone'], ['a', 'b'], ['a', 'b', 'gone'], ['a', 'b']])

    def test_a_container_going_between_retries_still_reads_the_rest(self):
        running = {'a': '64MiB / 16GiB', 'b': '256MiB / 16GiB', 'gone2': '32MiB / 16GiB'}
        ps_seen = 0

        def respond(args):
            nonlocal ps_seen
            if args[0] == 'stats':
                asked = args[4:]
                if any(n not in running for n in asked):
                    return 1, '', 'Error response from daemon: No such container'
                return 0, ''.join(f'{n} {running[n]}\n' for n in asked), ''
            if args[0] == 'ps':
                ps_seen += 1
                out = '\n'.join(running) + '\n'
                if ps_seen == 1:
                    running.pop('gone2')
                return 0, out, ''
            raise AssertionError(f'unexpected docker args: {args}')

        docker, calls = self.docker_with(respond)
        self.assertEqual(docker.mem_used_mb(['a', 'b', 'gone1', 'gone2']), {'a': 64, 'b': 256})
        stats_asked = [c[4:] for c in calls if c[0] == 'stats']
        self.assertEqual(stats_asked, [['a', 'b', 'gone1', 'gone2'], ['a', 'b', 'gone2'], ['a', 'b']])

    def test_retries_stop_at_a_fixed_limit_and_raise_when_still_incomplete(self):
        # One more container vanishes between every ps and stats call, past the fixed retry limit.
        gone_queue = ['g2', 'g3', 'g4']
        running = {'a': '128MiB / 16GiB', 'g2': '10MiB / 16GiB', 'g3': '10MiB / 16GiB', 'g4': '10MiB / 16GiB'}

        def respond(args):
            if args[0] == 'stats':
                asked = args[4:]
                if any(n not in running for n in asked):
                    return 1, '', 'Error response from daemon: No such container'
                return 0, ''.join(f'{n} {running[n]}\n' for n in asked), ''
            if args[0] == 'ps':
                out = '\n'.join(running) + '\n'
                if gone_queue:
                    running.pop(gone_queue.pop(0))
                return 0, out, ''
            raise AssertionError(f'unexpected docker args: {args}')

        docker, calls = self.docker_with(respond)
        with self.assertRaisesRegex(S.StackError, r'docker stats could not read'):
            docker.mem_used_mb(['a', 'g1', 'g2', 'g3', 'g4'])
        self.assertEqual(len([c for c in calls if c[0] == 'stats']), D.STATS_TRIES)

    def test_unreadable_running_container_raises_unlike_zero_mb(self):
        running = {'zero': '0B / 16GiB', 'unreadable': '-- / --'}

        def respond(args):
            if args[0] == 'stats':
                return 0, ''.join(f'{n} {running[n]}\n' for n in args[4:]), ''
            if args[0] == 'ps':
                return 0, '\n'.join(running) + '\n', ''
            raise AssertionError(f'unexpected docker args: {args}')

        docker, calls = self.docker_with(respond)
        self.assertEqual(docker.mem_used_mb(['zero']), {'zero': 0})
        with self.assertRaisesRegex(S.StackError, r'unreadable'):
            docker.mem_used_mb(['zero', 'unreadable'])
        self.assertEqual(len([c for c in calls if c[0] == 'stats']), 1 + D.STATS_TRIES)

    def test_docker_down_raises_stack_error(self):
        docker, calls = self.docker_with(
            lambda args: (1, '', 'Cannot connect to the Docker daemon at unix:///var/run/docker.sock')
        )
        with self.assertRaisesRegex(S.StackError, r'Cannot connect to the Docker daemon'):
            docker.mem_used_mb(['a', 'b'])
        self.assertEqual([c[0] for c in calls], ['stats', 'ps'])

    def test_only_gone_names_returns_empty_after_confirming_none_run(self):
        def respond(args):
            if args[0] == 'stats':
                return 1, '', 'Error response from daemon: No such container: gone1'
            if args[0] == 'ps':
                return 0, '', ''
            raise AssertionError(f'unexpected docker args: {args}')

        docker, calls = self.docker_with(respond)
        self.assertEqual(docker.mem_used_mb([]), {})
        self.assertEqual(calls, [])
        self.assertEqual(docker.mem_used_mb(['gone1', 'gone2']), {})
        self.assertEqual([c[0] for c in calls], ['stats', 'ps'])


if __name__ == '__main__':
    unittest.main()
