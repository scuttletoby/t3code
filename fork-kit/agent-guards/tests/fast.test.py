#!/usr/bin/env python3
"""Tests of the hooks' fast path (bin/agent-guards-fast, lib/agent_guards/fast.py, #1094).

The contract: for every case the hooks' own tests know, the fast path gives the hook's answer. Where it answers
itself (a pass), the full hook passes too; everywhere else it runs the hook file on the same event.

  node .github/scripts/fork-ci-tests.cjs fork-kit/agent-guards/tests/fast.test.py
"""
import importlib, importlib.machinery, importlib.util, json, marshal, os, py_compile, shutil, subprocess, sys
import signal, tempfile, threading, time, types, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import guards_fixture as fx  # noqa: E402
from agent_guards import fast  # noqa: E402

FAST_ENTRY = os.path.join(fx.BIN, 'agent-guards-fast')


def suite(name):
    """One of the hooks' test files as a module (its test classes are used below by attribute, never by name, so
    this file does not run them a second time as they are)."""
    mod = name.replace('-', '_').replace('.', '_')
    loader = importlib.machinery.SourceFileLoader(mod, os.path.join(HERE, name))
    m = types.ModuleType(mod)
    m.__file__ = loader.path
    loader.exec_module(m)
    return m


AD = suite('actions-disable.test.py')
CAP = suite('capacity-pipe.test.py')
MEM = suite('memory-index.test.py')
LEAK = suite('leak-guard.test.py')
RULE = suite('rule-guard.test.py')


def event(cmd, tool='Bash', cwd=None, **more):
    ev = dict({'session_id': 't', 'hook_event_name': 'PreToolUse', 'tool_name': tool,
               'tool_input': {'command': cmd, 'description': 'x'}}, **more)
    if cwd:
        ev['cwd'] = cwd
    return json.dumps(ev).encode()


def slow_event(hook):
    """An event the fast check of `hook` does not pass, so the hook runs."""
    if hook == 'memory-index-guard':
        return json.dumps({'hook_event_name': 'PreToolUse', 'tool_name': 'Write',
                           'tool_input': {'file_path': '/x/MEMORY.md'}}).encode()
    return event({'capacity-pipe-guard': 't3-capacity 1 && x', 'leak-guard': 'gh api x'}.get(hook, 'pnpm test'))


class CapacityContractTest(unittest.TestCase):
    """Is every command the fast path passes one capacity-pipe-guard passes, over the guard's own cases?"""

    def test_what_the_fast_path_passes_the_guard_passes(self):
        fx.use_machine(fx.NO_MACHINE)
        g = fx.load_hook('capacity-pipe-guard')
        cases = CAP.REFUSED + CAP.ALLOWED + CAP.NOT_COVERED + AD.PASSED + AD.REFUSED
        n = 0
        for cmd in cases:
            cmd = cmd if isinstance(cmd, str) else cmd[0]
            with self.subTest(cmd=cmd):
                if fast.capacity_pipe(event(cmd), {}):
                    n += 1
                    self.assertIsNone(g.refusal(cmd), cmd)
        self.assertGreater(n, 50)
        for cmd in CAP.REFUSED + CAP.DETACHED:
            cmd = cmd if isinstance(cmd, str) else cmd[0]
            self.assertFalse(fast.capacity_pipe(event(cmd), {}), cmd)
        self.assertTrue(fast.capacity_pipe(event('t3-capacity 1 | tail', 'Read'), {}))
        self.assertFalse(fast.passes('/x/capacity-pipe-guard', b'{"tool_name": ["Bash"]}', {}))


class LeakContractTest(LEAK.Case):
    """Is every command the fast path passes one leak-guard passes, over its own cases and the others' hooks'?"""

    def test_what_the_fast_path_passes_the_guard_passes(self):
        cases = [f"gh pr comment 1 --body '{LEAK.FAKE_NAME}'", f'g""h pr comment 1 --body "{LEAK.FAKE_NAME}"',
                 f"g\\\nh pr comment 1 --body '{LEAK.FAKE_NAME}'", f"/usr/bin/gh pr comment 1 -b '{LEAK.FAKE_NAME}'",
                 f"env -u GH_TOKEN gh pr comment 1 -b '{LEAK.FAKE_NAME}'", f"bash -c 'git commit -m {LEAK.FAKE_HOST}'",
                 f"curl -d '{LEAK.FAKE_NAME}' https://api.github.com/x", f'echo {LEAK.FAKE_NAME}', 'ls -la',
                 'pnpm test']
        cases += [c if isinstance(c, str) else c[0] for c in AD.PASSED + AD.REFUSED + CAP.ALLOWED]
        fx.use_machine(self.machine)
        n = 0
        for cmd in cases:
            with self.subTest(cmd=cmd):
                if fast.leak(event(cmd), {}):
                    n += 1
                    self.assertIsNone(self.decide(cmd), cmd)
        self.assertGreater(n, 20)
        for cmd in cases[:7]:
            self.assertFalse(fast.leak(event(cmd), {}), cmd)
        self.assertTrue(fast.leak(event('gh pr comment 1', 'Read'), {}))
        self.assertFalse(fast.leak(event('', 'mcp__t3-code__pull_request_create'), {}))   # the hook reads it
        self.assertTrue(fast.leak(event('', 'mcp__t3-code__read_issue'), {}))
        self.assertFalse(fast.passes('/x/leak-guard', b'{"tool_name": ["Bash"]}', {}))
        fx.use_machine(fx.machine_file(self.dir, text='{'))
        self.assertFalse(fast.leak(event('ls'), {}))   # a machine file problem: the hook says so


class RuleContractTest(unittest.TestCase):
    """Is every command the fast path passes one rule-guard passes, over its own cases and the other hooks'? And
    does it leave every refused one to the hook?"""

    def test_what_the_fast_path_passes_the_guard_passes(self):
        fx.use_machine(fx.NO_MACHINE)
        g = fx.load_hook('rule-guard')
        cases = [c for _r, c in RULE.REFUSED] + RULE.PASSED + CAP.REFUSED + CAP.ALLOWED + AD.PASSED + AD.REFUSED
        n = 0
        for cmd in cases:
            cmd = cmd if isinstance(cmd, str) else cmd[0]
            with self.subTest(cmd=cmd):
                if fast.rule(event(cmd), {}):
                    n += 1
                    self.assertIsNone(g.decide(cmd, '/tmp'), cmd)
        self.assertGreater(n, 50)
        for _rule, cmd in RULE.REFUSED + [('x', "g''it stash"), ('x', 'g\\\nit stash'), ('x', '"vp" test')]:
            self.assertFalse(fast.rule(event(cmd), {}), cmd)
        self.assertTrue(fast.rule(event('git stash', 'Read'), {}))
        self.assertTrue(fast.rule(event('ls -la'), {}))
        self.assertTrue(fast.rule(event('rg needle src/lib', cwd='/work/project'), {}))
        self.assertFalse(fast.rule(event('find .', cwd='/home/'), {}))

    def test_a_read_or_grep_naming_a_secret_file_goes_to_the_hook(self):
        """#870: rule-guard reads Read and Grep too; the fast path passes only a path that names no secret file."""
        fx.use_machine(fx.NO_MACHINE)
        g = fx.load_hook('rule-guard')
        cases = [('Read', {'file_path': p}) for p in (
            '/w/.env', '/w/.env.local', '/h/.ssh/id_ed25519', '/h/.ssh/deploy_key', '/w/x.pem', '/w/tls/a.key',
            '/h/.netrc', '/h/.config/gh/hosts.yml', '/h/.aws/credentials', '/h/.git-credentials', '/w/x.p12',
            '/w/src/env.ts', '/w/README.md', '/w/.env.example', '/h/.ssh/id_ed25519.pub')] + [
            ('Grep', {'pattern': 'K', 'path': p, 'output_mode': 'content'}) for p in ('/w/.env', '/w/src')] + [
            ('Grep', {'pattern': 'K', 'path': '/w', 'glob': '.env*', 'output_mode': 'content'})]
        for tool, tool_input in cases:
            with self.subTest(tool=tool, tool_input=tool_input):
                ev = json.dumps({'session_id': 't', 'hook_event_name': 'PreToolUse', 'tool_name': tool,
                                 'tool_input': tool_input}).encode()
                if fast.rule(ev, {}):
                    self.assertIsNone(g.decide_tool(tool, tool_input))
                else:
                    self.assertTrue(any(k in json.dumps(tool_input) for k in ('env', 'ssh', 'key', 'pem', 'p12',
                                                                              'netrc', 'cred', 'hosts')))
                if g.decide_tool(tool, tool_input):
                    self.assertFalse(fast.rule(ev, {}))
        self.assertTrue(fast.rule(json.dumps({'tool_name': 'Read', 'tool_input': {'file_path': '/w/a.ts'}}).encode(),
                                  {}))
        self.assertFalse(fast.passes('/x/rule-guard', b'{"tool_name": ["Bash"]}', {}))

    def test_globs_braces_and_other_cases_go_to_the_hook(self):
        """#870 fix round 1: a secret file named by a glob, a brace or in another case holds no literal hint; the
        fast path sends a glob or brace with a program that reads files, and any glob in a Read or Grep, to the hook."""
        fx.use_machine(fx.NO_MACHINE)
        g = fx.load_hook('rule-guard')
        for cmd in ('cat .e*', 'cat .en?', 'cat .[e]nv', 'cat *.pe?', 'head ~/.aws/cred*', 'cat .e{nv,x}', 'cat .ENV',
                    'tee < .e*', 'echo "$(< .e*)"', 'cp .e* /dev/stdout', 'cat ~/.ssh/*'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(g.decide(cmd, '/tmp'), cmd)
                self.assertFalse(fast.rule(event(cmd), {}), cmd)
        for tool_input in ({'pattern': 'K', 'path': '/w', 'glob': '.e*', 'output_mode': 'content'},
                           {'pattern': 'K', 'path': '/w', 'glob': '*.{env,ts}', 'output_mode': 'content'},
                           {'file_path': '/repo/.ENV'}):
            with self.subTest(tool_input=tool_input):
                ev = json.dumps({'tool_name': 'file_path' in tool_input and 'Read' or 'Grep',
                                 'tool_input': tool_input}).encode()
                self.assertFalse(fast.rule(ev, {}))
        for cmd in ('ls *.ts', 'echo "${X}"', 'vite build'):   # no program that reads files: still fast
            with self.subTest(cmd=cmd):
                self.assertTrue(fast.rule(event(cmd), {}), cmd)

    def test_the_fast_read_words_hold_every_program_the_guard_reads_with(self):
        fx.use_machine(fx.NO_MACHINE)
        g = fx.load_hook('rule-guard')
        self.assertEqual(fast.SEARCH_WORDS, g.SEARCHES)
        for word in sorted(g.READERS | g.STDIN_READERS | {'cp', 'dd'}):
            with self.subTest(word=word):
                self.assertTrue(fast.READ_WORDS.search(f'{word} x*'), word)

    def test_the_machines_names_are_words_too(self):
        with tempfile.TemporaryDirectory() as d:
            fx.use_machine(fx.machine_file(d, {'ruleGuard': {
                'wideSearchRoots': ['/', '/home', '/Users', '/mnt/shared'],
                't3Names': ['t3dev'], 'heavyCommands': [{'words': ['make'], 'scopedBy': [], 'why': 'all'}],
                'testJobs': True, 'typecheckJobs': True}}))
            try:
                self.assertFalse(fast.rule(event('find shared', cwd='/mnt'), {}))
                self.assertFalse(fast.rule(event('t3dev serve'), {}))
                self.assertFalse(fast.rule(event('make'), {}))
                self.assertFalse(fast.rule(event('cd a && pytest -q'), {}))   # testJobs on: test runs go to the hook
                self.assertFalse(fast.rule(event('npx effect-tsgo tsc --noEmit'), {}))   # typecheckJobs on: too
                self.assertTrue(fast.rule(event('ls'), {}))
                fx.use_machine(fx.machine_file(d, text='{'))
                self.assertFalse(fast.rule(event('ls'), {}))   # a machine file problem: the hook says so
            finally:
                fx.use_machine(fx.NO_MACHINE)

    def test_with_render_jobs_on_a_command_that_may_run_a_script_goes_to_the_hook(self):
        """#3131: `./render desk` names no program; only the hook can read the script. Other calls stay fast."""
        fx.use_machine(fx.NO_MACHINE)
        g = fx.load_hook('rule-guard')
        self.assertLessEqual(set(g.WRAPPERS) | g.KEYWORDS | g.TEXT_ARGS | {'find', 'eval', 'trap'}, fast.CARRIERS)
        self.assertLessEqual(g.SHELLS | {'source', '.'}, fast.SCRIPT_READERS)
        scripts = ('./r a', 'cd x && ./r a > l 2>&1', '~/x/r a', 'X="a b" ./r', 'nohup setsid ./r &', '>l ./r', '. r',
                   'bash r', 'if true; then x/r; fi', 'r() { x/r; }; r', 'echo "$(./r)"', 'cat r | sh', 'ls\n./r',
                   'timeout 9 ./r', '"./r" a', 'eval ./r', 'env X=1 ./r')
        plain = ('ls -la /tmp/x', 'cd /a/b && ls', 'cat a/b | head -3', 'echo a/b > c/d', 'sleep 1; date')
        with tempfile.TemporaryDirectory() as d:
            fx.use_machine(fx.machine_file(d, {'ruleGuard': {'renderJobs': True}}))
            try:
                for cmd in (*scripts, 'blender -b a.blend'):
                    with self.subTest(cmd=cmd):
                        self.assertFalse(fast.rule(event(cmd), {}), cmd)
                for cmd in plain:
                    with self.subTest(cmd=cmd):
                        self.assertTrue(fast.rule(event(cmd), {}), cmd)
            finally:
                fx.use_machine(fx.NO_MACHINE)
        self.assertTrue(fast.rule(event('./r a'), {}))   # off: as before


class ViaFast:
    """Mixed into a hook's own test class: every hook run of it goes through the fast path."""

    def setUp(self):
        fx.VIA = 'fast'
        self.addCleanup(setattr, fx, 'VIA', None)
        super().setUp()


class MemoryPreViaFast(ViaFast, MEM.Pre):
    """memory-index-guard's PreToolUse tests, through the fast path: the same answers?"""


class MemoryRuleNotesViaFast(ViaFast, MEM.RuleNotes):
    """memory-index-guard's rule-note tests (file tools, the shell, memory_write), through the fast path."""


class MemoryPostViaFast(ViaFast, MEM.Post):
    """memory-index-guard's PostToolUse tests (the state file, a changed index), through the fast path."""


class MemoryRobustViaFast(ViaFast, MEM.Robust):
    """Odd input never breaks a call, through the fast path too."""


class LeakHookViaFast(ViaFast, LEAK.HookTest):
    """leak-guard as Claude Code runs it, through the fast path: the same answers?"""


class CapacityConfiguredViaFast(ViaFast, CAP.Configured):
    """capacity-pipe-guard with a machine file (other checks, a broken section), through the fast path."""


class RuleHookViaFast(ViaFast, RULE.Hook):
    """rule-guard as Claude Code runs it, through the fast path: the same answers?"""


class CapacityHookViaFast(CAP.Hook):
    """capacity-pipe-guard as Claude Code runs it, started by the real bin/agent-guards-fast: the same answers?"""

    def hook(self, event, raw=None):
        return subprocess.run([sys.executable, '-I', '-B', '-S', FAST_ENTRY, CAP.HOOK],
                              input=json.dumps(event) if raw is None else raw, capture_output=True, text=True,
                              timeout=60)


STAND_IN = '''import sys
print(sys.argv[1:], repr(sys.stdin.read()), sys.stdin.encoding, sys.stdin.errors, sys._getframe().f_code.co_filename)
'''


class LauncherTest(unittest.TestCase):
    """What the fast path does around the check: when it runs the hook, with what, and from which bytecode."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='agent-guards-fast-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home')
        os.makedirs(self.home)
        self.env = dict(os.environ, HOME=self.home, PATH='/usr/bin:/bin')

    def stand_in(self, name, text=STAND_IN, folder='hooks'):
        path = os.path.join(self.tmp, folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(text)
        return path

    def via(self, hook, data, machine=fx.NO_MACHINE, args=()):
        argv = [sys.executable, '-I', '-B', '-c', fx.FAST_RUNNER, fx.LIB, machine, str(os.geteuid()), hook, *args]
        return subprocess.run(argv, input=data, capture_output=True, env=self.env, timeout=60)

    def plain(self, hook, data, args=()):
        return subprocess.run([sys.executable, '-I', '-B', hook, *args], input=data, capture_output=True,
                              env=self.env, timeout=60)

    def test_a_pass_never_loads_the_hook_and_anything_else_runs_it(self):
        mem = {'hook_event_name': 'PreToolUse', 'tool_name': 'Write', 'tool_input': {'file_path': '/x/MEMORY.md'}}
        for name, fast_one, slow_one in (
                ('capacity-pipe-guard', event('ls -la'), event('t3-capacity 1 && x')),
                ('memory-index-guard', event('ls -la'), json.dumps(mem).encode())):
            with self.subTest(name):
                hook = self.stand_in(name)
                r = self.via(hook, fast_one)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b'', b''))
                r = self.via(hook, slow_one)
                self.assertEqual((r.returncode, r.stdout), (0, self.plain(hook, slow_one).stdout), r.stderr)
                self.assertIn(repr(slow_one.decode()).encode(), r.stdout)

    def test_the_hook_reads_the_event_as_it_would_from_its_stdin(self):
        hook = self.stand_in('actions-disable-guard')
        for data in (b'{"tool_name": "Bash", "tool_input": {"command": "a\r\nb"}}', b'\xff\xfe not utf-8 \x00',
                     b'', b'{"a": "\xc3\xa9"}' * 5000):
            with self.subTest(data[:40]):
                self.assertEqual(self.via(hook, data).stdout, self.plain(hook, data).stdout)

    def test_a_machine_file_problem_an_unknown_hook_or_arguments_go_to_the_hook(self):
        broken = fx.machine_file(self.tmp, text='{')
        for name in ('actions-disable-guard', 'capacity-pipe-guard', 'leak-guard', 'memory-index-guard', 'rule-guard'):
            with self.subTest(name):
                r = self.via(self.stand_in(name), event('ls'), machine=broken)
                self.assertIn(b'"command": "ls"', r.stdout)
        r = self.via(self.stand_in('bg-guard'), event('ls'))
        self.assertIn(b'"command": "ls"', r.stdout)
        r = self.via(self.stand_in('actions-disable-guard'), event('ls'), args=('--help',))
        self.assertTrue(r.stdout.startswith(b"['--help']"), r.stdout)

    def test_without_its_lib_the_entry_runs_the_hook_as_before(self):
        entry = os.path.join(self.tmp, 'lone', 'bin', 'agent-guards-fast')
        os.makedirs(os.path.dirname(entry))
        shutil.copy(FAST_ENTRY, entry)
        hook = self.stand_in('actions-disable-guard')
        r = subprocess.run([sys.executable, '-I', '-B', '-S', entry, hook], input=event('ls'), capture_output=True,
                           env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(b'"command": "ls"', r.stdout)
        r = subprocess.run([sys.executable, '-I', '-B', '-S', entry], input=b'', capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 1)

    def test_bytecode_beside_the_hook_is_used_only_while_it_matches(self):
        """A checked-hash .pyc beside the hook (as the installer writes it) is what runs, and only while it was made
        for the file's text: here its code prints FROM-PYC, so which one ran shows."""
        hook = self.stand_in('actions-disable-guard')
        with open(hook, 'rb') as f:
            source = f.read()
        pyc = self.pyc(hook, 3, source, 'print("FROM-PYC")')   # a checked hash-based .pyc (PEP 552)
        self.assertEqual(self.via(hook, event('pnpm test')).stdout, b'FROM-PYC\n')
        with open(hook, 'a') as f:
            f.write('# changed after install\n')
        self.assertIn(b'"command": "pnpm test"', self.via(hook, event('pnpm test')).stdout)
        # and the real thing: py_compile's checked hash .pyc of the file as it is now is taken (its code is named,
        # as the source compiled without it is, after the path the hook was given: #1143)
        py_compile.compile(hook, cfile=pyc, doraise=True, invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
        os.chmod(pyc, 0o644)   # as the installer does (py_compile takes the source's mode, which follows the umask)
        link = os.path.join(self.tmp, 'links', 'actions-disable-guard')
        os.makedirs(os.path.dirname(link))
        os.symlink(hook, link)
        self.assertEqual(fast.hook_code(link).co_filename, link)
        os.unlink(pyc)
        self.assertEqual(fast.hook_code(link).co_filename, link)

    def test_bytecode_made_in_the_installers_temporary_folder_is_named_after_the_hook(self):
        """#1143: the installer compiles the copy in a temporary folder and then renames it, so the .pyc holds a
        folder that is gone. The code that runs, and every function in it (what a traceback shows), is named after
        the path the hook was given, as the source compiled without a .pyc is."""
        text = 'def inner():\n    raise RuntimeError("x")\n\ninner()\n'
        build = self.stand_in('actions-disable-guard', text, folder='.install-tmp/bin')
        py_compile.compile(build, doraise=True, invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
        os.chmod(importlib.util.cache_from_source(build), 0o644)
        shutil.move(os.path.join(self.tmp, '.install-tmp'), os.path.join(self.tmp, 'versions', 'abc'))
        hook = os.path.join(self.tmp, 'versions', 'abc', 'bin', 'actions-disable-guard')
        link = os.path.join(self.tmp, 'usr-local-bin', 'actions-disable-guard')
        os.makedirs(os.path.dirname(link))
        os.symlink(hook, link)
        code = fast.hook_code(link)
        names = {c.co_filename for c in [code] + [k for k in code.co_consts if isinstance(k, types.CodeType)]}
        self.assertEqual(names, {link})
        r = self.via(link, event('pnpm test'))
        self.assertEqual(r.returncode, 1)
        self.assertIn(f'File "{link}", line 2, in inner'.encode(), r.stderr)
        self.assertNotIn(b'.install-tmp', r.stderr)

    def test_an_alarm_right_after_a_read_loses_nothing(self):
        """#1143: the FAST_BUDGET alarm firing just after os.read returned, before the bytes were kept, lost them:
        the hook then read the event without that part. Here the alarm's handler runs right after every read of fd 0
        (its worst moment): the hook still gets the whole event, byte for byte."""
        runner = fx.FAST_RUNNER.replace('sys.exit(fast.main(', '''real = fast.os.read
def read(fd, n):
    b = real(fd, n)
    if fd == 0 and b:
        fast._late()   # what the alarm does when it fires right here
    return b
fast.os.read = read
sys.exit(fast.main(''')
        hook = self.stand_in('actions-disable-guard')
        for data in (event('pnpm test'), event('pnpm test ' + 'x' * 200000)):
            with self.subTest(len(data)):
                argv = [sys.executable, '-I', '-B', '-c', runner, fx.LIB, fx.NO_MACHINE, str(os.geteuid()), hook]
                r = subprocess.run(argv, input=data, capture_output=True, env=self.env, timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(repr(data.decode()).encode(), r.stdout)

    def test_a_stdin_select_cannot_wait_on_goes_to_the_hook_whole(self):
        """#1143 fix round: where select() cannot wait on fd 0, the fast path read under the alarm, so the same race
        was back there (an alarm right after a read lost its bytes). It now reads nothing more and hands the hook
        all of stdin, which the hook reads on its own clock."""
        runner = fx.FAST_RUNNER.replace('sys.exit(fast.main(', '''def no_select(*a):
    raise OSError('select() cannot wait on this fd')
fast.select.select = no_select
real = fast.os.read
def read(fd, n):
    b = real(fd, n)
    if fd == 0 and b:
        fast._late()   # what the alarm does when it fires right here
    return b
fast.os.read = read
sys.exit(fast.main(''')
        hook = self.stand_in('actions-disable-guard')
        for data in (event('pnpm test'), event('pnpm test ' + 'x' * 200000)):
            with self.subTest(len(data)):
                argv = [sys.executable, '-I', '-B', '-c', runner, fx.LIB, fx.NO_MACHINE, str(os.geteuid()), hook]
                r = subprocess.run(argv, input=data, capture_output=True, env=self.env, timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(repr(data.decode()).encode(), r.stdout)

    def installed(self, name):
        """The installed layout: versions/<sha>/bin/<hook> with the installer's .pyc (crafted: its code prints
        FROM-PYC, so which one ran shows), and the bin folder of links the settings entry names (`"$g"`)."""
        hook = self.stand_in(name, folder='versions/abc/bin')
        with open(hook, 'rb') as f:
            source = f.read()
        self.pyc(hook, 3, source, 'print("FROM-PYC")')
        link = os.path.join(self.tmp, 'usr-local-bin', name)
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(os.path.relpath(hook, os.path.dirname(link)), link)
        return hook, link, source

    @staticmethod
    def pyc(path, flags, source, text):
        """A hash-based .pyc (PEP 552) for `path`: flags 3 checked, 1 unchecked; `text` is its code. Mode 0644, as
        the installer writes it (kit_install.bytecode_files), whatever the umask: under a umask of 0002 a new file
        is group-writable, and hook_code rightly never uses such a .pyc."""
        pyc = importlib.util.cache_from_source(path)
        os.makedirs(os.path.dirname(pyc), exist_ok=True)
        with open(pyc, 'wb') as f:
            f.write(importlib.util.MAGIC_NUMBER + flags.to_bytes(4, 'little') + importlib.util.source_hash(source)
                    + marshal.dumps(compile(text, path, 'exec')))
        os.chmod(pyc, 0o644)
        return pyc

    def test_through_the_bin_folder_of_links_only_the_version_copys_checked_pyc_runs(self):
        """Fix round 1 of #1119: the settings entry gives the link /usr/local/bin/<hook>. The bytecode used is the
        installer's, beside the file the link points to; a .pyc planted beside the link (outside the manifest and the
        self-check) never runs, whatever kind it is; an unchecked or writable one in the copy is not used either."""
        for name in ('actions-disable-guard', 'capacity-pipe-guard', 'leak-guard', 'memory-index-guard', 'rule-guard'):
            with self.subTest(name):
                hook, link, source = self.installed(name)
                for flags in (1, 3):   # Python takes an unchecked one as it is, a checked one if the source matches
                    self.pyc(link, flags, source, 'print("PLANTED")')
                    self.assertEqual(self.via(link, slow_event(name)).stdout, b'FROM-PYC\n')
                self.pyc(hook, 1, source, 'print("FROM-PYC")')   # unchecked in the copy: the source runs
                r = self.via(link, slow_event(name))
                self.assertNotIn(b'PLANTED', r.stdout)
                self.assertIn(b'"tool_name"', r.stdout)
                os.chmod(self.pyc(hook, 3, source, 'print("FROM-PYC")'), 0o666)   # writable by others: the source
                self.assertIn(b'"tool_name"', self.via(link, slow_event(name)).stdout)
                os.unlink(importlib.util.cache_from_source(hook))   # none (another Python's tag): the source
                self.assertIn(b'"tool_name"', self.via(link, slow_event(name)).stdout)
                os.unlink(link)
                os.symlink(os.path.join(self.tmp, 'versions', 'gone', name), link)   # dangling: no pass, a failure
                r = self.via(link, slow_event(name))
                self.assertEqual((r.returncode, r.stdout), (1, b''))
                self.assertIn(b'FileNotFoundError', r.stderr)

    def test_a_slow_start_never_refuses_a_plain_command(self):
        """The process is held up 5.5 s before it reads its event (a machine under memory pressure; the event is
        waiting on stdin): past the guard's 5 s budget, the plain command still passes (the guard gives its read and
        its answer at least 1 s, and answers in milliseconds)."""
        hook = os.path.join(fx.BIN, 'actions-disable-guard')
        with subprocess.Popen([sys.executable, '-I', '-B', '-c', fx.FAST_RUNNER, fx.LIB, fx.NO_MACHINE,
                               str(os.geteuid()), hook], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=self.env) as p:
            os.kill(p.pid, signal.SIGSTOP)
            p.stdin.write(event('ls -la', cwd=self.tmp))
            p.stdin.close()
            time.sleep(5.5)
            os.kill(p.pid, signal.SIGCONT)
            out, err = p.stdout.read(), p.stderr.read()
            p.wait(timeout=60)
        self.assertEqual((p.returncode, out), (0, b''), err)

    def test_an_event_that_never_comes_gets_the_guards_own_refusal_in_time(self):
        """Fix round 1 of #1119: the fast path reads stdin under its own alarm (FAST_BUDGET), as the guard does. A
        stdin that is never closed goes to the guard, which refuses with its own message well inside the hook's
        10 s (as it does when started as before), instead of hanging until Claude Code ends the hook."""
        hook = os.path.join(fx.BIN, 'actions-disable-guard')
        start = time.monotonic()
        with subprocess.Popen([sys.executable, '-I', '-B', '-c', fx.FAST_RUNNER, fx.LIB, fx.NO_MACHINE,
                               str(os.geteuid()), hook], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=self.env) as p:
            p.stdin.write(b'{"tool_name": "Bash", ')   # half an event, and stdin stays open
            p.stdin.flush()
            stop = threading.Timer(15, p.kill)   # a fast path that waits on stdin for ever: no answer
            stop.start()
            self.addCleanup(stop.cancel)
            out = p.stdout.read()
            took = time.monotonic() - start
            p.stdin.close()
            p.wait(timeout=60)
        self.assertIn(b'could not answer within', out)
        self.assertLess(took, 9.5)

if __name__ == '__main__':
    unittest.main()
