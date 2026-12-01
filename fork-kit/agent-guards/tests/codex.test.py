"""Codex hook contracts. The optional CLI test uses a local fake Responses API.

Run with Python 3.11+ and set AGENT_GUARDS_CODEX_TEST=1 to run the optional user-hook CLI tests
(against a local 127.0.0.1 fake Responses API in a scratch HOME; zero Codex API usage).
ManagedCodexContract runs in CI (`kit_root_tests`) as root on a throw-away runner with the pinned
Codex CLI binary to verify real /etc/codex/requirements.toml discovery, feature pinning, denial,
allowed execution through the installed fast path, and suppression of user hooks.
"""
# CI does not install the Codex CLI in the unprivileged kit shards, so the optional user-hook CLI tests
# skip there (set AGENT_GUARDS_CODEX_TEST=1 locally), and ManagedCodexContract runs in its own root step:
# fork-ci: may skip CodexSession.test_pre_tool_use_blocks_json_and_stderr_guards
# fork-ci: may skip CodexSession.test_session_start_user_prompt_submit_and_stop_events
# fork-ci: may skip ManagedCodexContract.test_managed_requirements_deny_allow_and_suppress_user_hooks
# fork-ci: run as root with AGENT_GUARDS_CODEX_ROOT_TESTS=1 only ManagedCodexContract
import http.server
import io
import json
import os
from pathlib import Path
import pwd
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent))
import guards_fixture as fx  # noqa: E402
from guards_fixture import BIN  # noqa: E402
from agent_guards import codex, wiring  # noqa: E402

STAND_IN = '''import runpy, sys
sys.path.insert(0, {lib!r})
from agent_guards import config
config.MACHINE_PATH, config.OWNER_UID = {machine!r}, {uid}
sys.argv = [{hook!r}] + sys.argv[1:]
runpy.run_path({hook!r}, run_name='__main__')
'''

ADAPTER_STAND_IN = '''#!/usr/bin/python3 -IBS
import sys
from pathlib import Path
sys.path.insert(0, {lib!r})
from agent_guards import codex
sys.exit(codex.main(Path(__file__).resolve().parent, sys.argv[1:]))
'''


def write_stand_ins(folder, machine, hooks=None, with_fast=False):
    """Populate a scratch bin directory with adapter + real guards pointing at a scratch machine file."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    adapter = folder / codex.ADAPTER
    adapter.write_text(ADAPTER_STAND_IN.format(lib=fx.LIB))
    adapter.chmod(0o755)
    for hook in (hooks or codex.ALLOWED_HOOKS):
        path = folder / hook
        path.write_text(STAND_IN.format(lib=fx.LIB, machine=machine, uid=os.geteuid(),
                                        hook=os.path.join(BIN, hook)))
        path.chmod(0o755)
    if with_fast:
        fast = folder / wiring.FAST
        fast.write_text(f'import sys\nsys.argv[1:1] = [{fx.LIB!r}, {machine!r}, "{os.geteuid()}"]\n'
                        + fx.FAST_RUNNER)
        fast.chmod(0o755)
    return folder


class Contract(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='agent-guards-codex-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.patterns = self.tmp / 'leak-patterns'
        self.patterns.write_text('# test only\nExample Secret\n')
        self.facts_dir = self.tmp / 'facts'
        self.facts_dir.mkdir()
        (self.facts_dir / 'STATE.md').write_text(
            '| Thing | State now | Updated |\n|---|---|---|\n| Example Guard | active | 11-30 |\n'
        )
        self.sessions = self.tmp / 'sessions.txt'
        self.sessions.write_text('codex-sess-1\n')
        self.queue = self.tmp / 'QUEUE.md'
        self.queue.write_text('## Ready\n- Ship Codex guard contract tests\n')
        self.machine = fx.own_machine(str(self.tmp), {
            'leakGuard': {'patternsFile': str(self.patterns), 'repos': ['example/*']},
            'facts': {'dirs': [str(self.facts_dir)]},
            'agentSlots': {
                'sessionsFile': str(self.sessions),
                'queue': str(self.queue),
                'maxAlive': 10,
                'processName': 'nonexistent-codex-test-proc',
            },
        })
        self.bin = write_stand_ins(self.tmp / 'bin', self.machine)

    def test_requirements_pin_managed_guards(self):
        text = codex.requirements_text(BIN)
        policy = tomllib.loads(text)
        self.assertTrue(codex.ours(text))
        self.assertFalse(codex.ours(text + '\n# changed\n'))
        self.assertTrue(policy['features']['hooks'])
        self.assertTrue(policy['allow_managed_hooks_only'])
        self.assertEqual(policy['hooks']['managed_dir'], BIN)
        self.assertEqual(len(policy['hooks']['PreToolUse']), 6)
        self.assertEqual(len(policy['hooks']['UserPromptSubmit']), 1)
        self.assertEqual(len(policy['hooks']['Stop']), 1)
        self.assertEqual(len(policy['hooks']['SessionStart']), 1)
        self.assertEqual(len(policy['hooks']['PreCompact']), 1)
        for event, matcher, hook, timeout in codex.ENTRIES:
            groups = [g for g in policy['hooks'][event] if g.get('matcher') == matcher]
            self.assertTrue(any(hook in h['command'] and h['timeout'] == timeout + 5
                                for g in groups for h in g['hooks']), (event, matcher, hook))
        # Outer launch shell validation: POSIX shells pass; non-POSIX shells and missing /bin/sh fail.
        self.assertEqual(codex.launch_shell_problems([('login', '/bin/sh')], sh_bin='/bin/sh'), [])
        fake_fish = self.tmp / 'fish'
        fake_fish.write_text('#!/bin/sh\n')
        fake_fish.chmod(0o755)
        fish_probs = codex.launch_shell_problems([('login', str(fake_fish))], sh_bin='/bin/sh')
        self.assertEqual(len(fish_probs), 1)
        self.assertIn('not a supported POSIX shell', fish_probs[0])
        missing_probs = codex.launch_shell_problems([('login', '/bin/sh')], sh_bin='/nonexistent/sh')
        self.assertEqual(len(missing_probs), 1)
        self.assertIn('missing or not executable', missing_probs[0])

    def test_pre_tool_use_guards_through_adapter(self):
        bash = lambda cmd: {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                            'tool_input': {'command': cmd}, 'cwd': str(self.tmp)}
        refused = [
            ('actions-disable-guard', bash('gh workflow disable ci.yml'), 'disable'),
            ('capacity-pipe-guard', bash('t3-capacity 2048 | tail -1'), 'capacity-pipe-guard'),
            ('poll-loop-guard', bash('while ! gh pr checks 1; do sleep 30; done'), 'poll-loop-guard'),
            ('rule-guard', bash('git stash'), 'stash'),
            ('leak-guard', bash("gh issue comment 1 -R example/repo --body 'Example Secret'"), 'line 2'),
            ('leak-guard', {
                'hook_event_name': 'PreToolUse',
                'tool_name': 'mcp__t3-code__comment_on_issue',
                'tool_input': {'owner': 'example', 'repo': 'repo', 'body': 'Example Secret'},
                'cwd': str(self.tmp),
            }, 'line 2'),
        ]
        fast_bin = write_stand_ins(self.tmp / 'bin-fast', self.machine, with_fast=True)
        for label, work_bin in (('direct', self.bin), ('fast-path', fast_bin)):
            for hook, event, needle in refused:
                with self.subTest(mode=label, hook=hook, tool=event['tool_name']):
                    out = codex.run_hook(work_bin, hook, 'PreToolUse', 10, event, python=sys.executable)
                    result = out['hookSpecificOutput']
                    self.assertEqual(result['hookEventName'], 'PreToolUse')
                    self.assertEqual(result['permissionDecision'], 'deny')
                    self.assertIn(needle, result['permissionDecisionReason'])
            with self.subTest(mode=label, allow='actions-disable-guard'):
                self.assertIsNone(codex.run_hook(work_bin, 'actions-disable-guard', 'PreToolUse', 10,
                                                 bash('echo ok'), python=sys.executable))
            with self.subTest(mode=label, allow='leak-guard'):
                self.assertIsNone(codex.run_hook(work_bin, 'leak-guard', 'PreToolUse', 10, {
                    'hook_event_name': 'PreToolUse',
                    'tool_name': 'mcp__t3-code__comment_on_issue',
                    'tool_input': {'owner': 'example', 'repo': 'repo', 'body': 'clean comment'},
                    'cwd': str(self.tmp),
                }, python=sys.executable))
        # Confirm FAST_HOOKS actually dispatch through agent-guards-fast and non-fast hooks do not.
        probe_bin = write_stand_ins(self.tmp / 'bin-probe', self.machine,
                                    hooks=['capacity-pipe-guard', 'poll-loop-guard'])
        probe_mark = self.tmp / 'fast-used'
        (probe_bin / wiring.FAST).write_text(f'from pathlib import Path\nPath({str(probe_mark)!r}).write_text("yes")\n')
        (probe_bin / wiring.FAST).chmod(0o755)
        self.assertIsNone(codex.run_hook(probe_bin, 'capacity-pipe-guard', 'PreToolUse', 10,
                                         bash('echo ok'), python=sys.executable))
        self.assertTrue(probe_mark.exists())
        probe_mark.unlink()
        self.assertIsNone(codex.run_hook(probe_bin, 'poll-loop-guard', 'PreToolUse', 5,
                                         bash('echo ok'), python=sys.executable))
        self.assertFalse(probe_mark.exists())
        # Exercise the shipped bin/agent-guards-codex + bin/agent-guards-fast entrypoint directly.
        cmd = codex.command(BIN, 'actions-disable-guard', 'PreToolUse', 10, python=sys.executable)
        denied = subprocess.run(['/bin/sh', '-c', cmd], input=json.dumps(bash('gh workflow disable ci.yml')),
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(denied.returncode, 0, denied.stderr)
        self.assertEqual(json.loads(denied.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')
        allowed = subprocess.run(['/bin/sh', '-c', cmd], input=json.dumps(bash('echo ok')),
                                 capture_output=True, text=True, timeout=15)
        self.assertEqual((allowed.returncode, allowed.stdout.strip()), (0, ''), allowed.stderr)

    def test_real_non_shell_guards_through_adapter(self):
        session_start = codex.run_hook(
            self.bin, 'facts-hook', 'SessionStart', 5,
            {'hook_event_name': 'SessionStart', 'source': 'startup', 'cwd': str(self.tmp)},
            python=sys.executable,
        )
        self.assertEqual(session_start['hookSpecificOutput']['hookEventName'], 'SessionStart')
        self.assertIn('Example Guard', session_start['hookSpecificOutput']['additionalContext'])

        pre_compact = codex.run_hook(
            self.bin, 'facts-hook', 'PreCompact', 5,
            {'hook_event_name': 'PreCompact', 'trigger': 'auto', 'cwd': str(self.tmp)},
            python=sys.executable,
        )
        self.assertIn('State tables:', pre_compact['systemMessage'])

        prompt = codex.run_hook(
            self.bin, 'agent-slots', 'UserPromptSubmit', 5,
            {'hook_event_name': 'UserPromptSubmit', 'session_id': 'codex-sess-1', 'prompt': 'next'},
            python=sys.executable,
        )
        self.assertEqual(prompt['hookSpecificOutput']['hookEventName'], 'UserPromptSubmit')
        self.assertIn('Ship Codex guard contract tests', prompt['hookSpecificOutput']['additionalContext'])

        stop = codex.run_hook(
            self.bin, 'agent-slots', 'Stop', 5,
            {'hook_event_name': 'Stop', 'session_id': 'codex-sess-1', 'stop_hook_active': False},
            python=sys.executable,
        )
        self.assertEqual(stop['decision'], 'block')
        self.assertIn('Ship Codex guard contract tests', stop['reason'])

        self.assertIsNone(codex.run_hook(
            self.bin, 'agent-slots', 'Stop', 5,
            {'hook_event_name': 'Stop', 'session_id': 'codex-sess-1', 'stop_hook_active': True},
            python=sys.executable,
        ))

    def test_closed_and_open_failure_modes(self):
        event = json.dumps({'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                            'tool_input': {'command': 'echo ok'}, 'cwd': str(self.tmp)})
        for kind, setup in (
            ('missing guard', lambda d, h: (d / h).unlink()),
            ('empty guard', lambda d, h: (d / h).write_text('')),
            ('crashing guard', lambda d, h: (d / h).write_text('import sys; sys.exit(3)\n')),
            ('hanging guard', lambda d, h: (d / h).write_text('import time; time.sleep(10)\n')),
            ('missing adapter', lambda d, _h: (d / codex.ADAPTER).unlink()),
            ('empty adapter', lambda d, _h: (d / codex.ADAPTER).write_text('')),
            ('crashing adapter', lambda d, _h: (d / codex.ADAPTER).write_text('import sys; sys.exit(3)\n')),
        ):
            for hook in ('actions-disable-guard', 'capacity-pipe-guard'):
                with self.subTest(kind=kind, hook=hook):
                    work = write_stand_ins(self.tmp / f'fail-{kind.replace(" ", "-")}-{hook}',
                                           self.machine, hooks=[hook])
                    setup(work, hook)
                    cmd = codex.command(str(work), hook, 'PreToolUse', 1, python=sys.executable)
                    r = subprocess.run(['/bin/sh', '-c', cmd], input=event, capture_output=True, text=True, timeout=10)
                    if hook in wiring.CLOSED:
                        denied_json = (r.returncode == 0 and r.stdout.strip()
                                       and json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'] == 'deny')
                        denied_exit2 = (r.returncode == 2 and bool(r.stderr.strip()))
                        self.assertTrue(denied_json or denied_exit2, (r.returncode, r.stdout, r.stderr))
                    else:
                        self.assertNotEqual(r.returncode, 2)
                        self.assertFalse(r.stdout.strip(), r.stdout)

        # CLI argument validation
        buf = io.StringIO()
        old_err = sys.stderr
        try:
            sys.stderr = buf
            self.assertEqual(codex.main(self.bin, []), 1)
            self.assertEqual(codex.main(self.bin, ['../escape', 'PreToolUse', '5']), 1)
        finally:
            sys.stderr = old_err

    def test_cli_hooks_codex_prints_requirements(self):
        cli = os.path.join(BIN, 'agent-guards')
        r = subprocess.run([sys.executable, '-I', '-B', cli, 'hooks', '--codex', '--bin', '/opt/x'],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, codex.requirements_text('/opt/x'))
        self.assertTrue(codex.ours(r.stdout))


def rpc_hooks(cli, temp, env, **popen_kwargs):
    """Get scratch user hook hashes the same way the CLI's trust review does."""
    with subprocess.Popen([cli, 'app-server'], env=env, cwd=temp, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **popen_kwargs) as proc:
        def request(identifier, method, params):
            proc.stdin.write((json.dumps({'id': identifier, 'method': method, 'params': params}) + '\n').encode())
            proc.stdin.flush()
            for _ in range(50):
                if not select.select([proc.stdout], [], [], 5)[0]:
                    raise RuntimeError(f'app-server timed out on {method}')
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError(f'app-server exited before answering {method}')
                reply = json.loads(line)
                if reply.get('id') == identifier:
                    return reply['result']
            raise RuntimeError(f'app-server did not answer {method}')

        try:
            request(1, 'initialize', {'clientInfo': {'name': 'agent-guards-test', 'version': '1'}})
            proc.stdin.write(b'{"method":"initialized"}\n')
            proc.stdin.flush()
            return request(2, 'hooks/list', {'cwds': [str(temp)]})['data'][0]['hooks']
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def trust_hooks_toml(entries):
    """Format Codex's normal [hooks.state.<key>] trust entries for the listed user hooks."""
    return ''.join(
        f'\n[hooks.state.{json.dumps(entry["key"])}]\n'
        f'trusted_hash = {json.dumps(entry["currentHash"])}\n'
        for entry in entries
    )


class Responses(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append(body)
        idx = len(self.server.requests) - 1
        if idx < len(self.server.commands):
            item = {'id': f'fc_{idx + 1}', 'type': 'function_call', 'call_id': f'call_{idx + 1}',
                    'name': 'exec_command',
                    'arguments': json.dumps({'cmd': self.server.commands[idx], 'login': False})}
        else:
            item = {'id': f'msg_{idx + 1}', 'type': 'message', 'role': 'assistant', 'status': 'completed',
                    'content': [{'type': 'output_text', 'text': 'Done', 'annotations': []}]}
        events = [{'type': 'response.output_item.added', 'output_index': 0, 'item': item},
                  {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
                  {'type': 'response.completed', 'response': {'id': f'resp_{idx + 1}', 'output': [item]}}]
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        for event in events:
            self.wfile.write(f'data: {json.dumps(event)}\n\n'.encode())


@unittest.skipUnless(os.environ.get('AGENT_GUARDS_CODEX_TEST') == '1', 'optional Codex CLI test')
class CodexSession(unittest.TestCase):
    def run_codex(self, events, commands, extra_path=()):
        cli = shutil.which('codex')
        self.assertIsNotNone(cli)
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            home = temp / '.codex'
            home.mkdir()
            env = {
                'HOME': str(temp),
                'CODEX_HOME': str(home),
                'PATH': ':'.join([*map(str, extra_path), str(temp), os.environ['PATH']]),
            }
            (home / 'hooks.json').write_text(json.dumps({'hooks': events}))
            with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Responses) as server:
                server.requests = []
                server.commands = list(commands)
                config = home / 'config.toml'
                config.write_text('model = "test"\nmodel_provider = "test"\n[features]\nhooks = true\n'
                                  '[model_providers.test]\nname = "test"\n'
                                  f'base_url = "http://127.0.0.1:{server.server_port}/v1"\n'
                                  'wire_api = "responses"\n')
                with config.open('a') as f:
                    f.write(trust_hooks_toml(rpc_hooks(cli, temp, env)))
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                try:
                    result = subprocess.run([cli, 'exec', '--skip-git-repo-check', '--json', 'Run the task'],
                                            env=env, cwd=temp, capture_output=True, text=True, timeout=35)
                finally:
                    server.shutdown()
                    thread.join()
                return result, server.requests, temp

    def test_pre_tool_use_blocks_json_and_stderr_guards(self):
        with tempfile.TemporaryDirectory() as scratch:
            scratch = Path(scratch)
            machine = fx.own_machine(str(scratch))
            work_bin = write_stand_ins(scratch / 'bin', machine,
                                       hooks=['actions-disable-guard', 'capacity-pipe-guard'])
            tools = scratch / 'tools'
            tools.mkdir()
            for name in ('gh', 't3-capacity'):
                stub = tools / name
                stub.write_text(f'#!/bin/sh\ntouch {scratch / (name + "-ran")}\n')
                stub.chmod(0o755)
            events = {
                'PreToolUse': [
                    {'matcher': '^Bash$', 'hooks': [{
                        'type': 'command',
                        'command': codex.command(str(work_bin), 'actions-disable-guard', 'PreToolUse', 10,
                                                 python=sys.executable),
                    }]},
                    {'matcher': '^Bash$', 'hooks': [{
                        'type': 'command',
                        'command': codex.command(str(work_bin), 'capacity-pipe-guard', 'PreToolUse', 10,
                                                 python=sys.executable),
                    }]},
                ],
            }
            result, requests, _ = self.run_codex(
                events,
                [f'{tools / "gh"} workflow disable ci.yml', f'{tools / "t3-capacity"} 2048 | tail -1'],
                extra_path=[tools],
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertGreaterEqual(len(requests), 3, result.stdout)
            self.assertFalse((scratch / 'gh-ran').exists())
            self.assertFalse((scratch / 't3-capacity-ran').exists())
            outputs = [item['output'] for item in requests[2]['input']
                       if item.get('type') == 'function_call_output']
            joined = json.dumps(outputs)
            self.assertIn('disable', joined)
            self.assertIn('capacity-pipe-guard', joined)

    def test_session_start_user_prompt_submit_and_stop_events(self):
        with tempfile.TemporaryDirectory() as scratch:
            scratch = Path(scratch)
            facts_dir = scratch / 'facts'
            facts_dir.mkdir()
            (facts_dir / 'STATE.md').write_text(
                '| Thing | State now | Updated |\n|---|---|---|\n| Codex Facts Marker | on | 11-30 |\n'
            )
            sessions = scratch / 'sessions.txt'
            sessions.write_text('')
            queue = scratch / 'QUEUE.md'
            queue.write_text('## Ready\n- Codex Ready Task\n')
            machine = fx.own_machine(str(scratch), {
                'facts': {'dirs': [str(facts_dir)]},
                'agentSlots': {
                    'sessionsFile': str(sessions),
                    'queue': str(queue),
                    'maxAlive': 10,
                    'processName': 'nonexistent-codex-test-proc',
                },
            })
            work_bin = write_stand_ins(scratch / 'bin', machine, hooks=['facts-hook'])
            # Auto-register Codex's generated session_id so the real agent-slots watches this scratch session.
            slots_wrapper = work_bin / 'agent-slots'
            slots_wrapper.write_text(
                'import io, json, runpy, sys\n'
                f'sys.path.insert(0, {fx.LIB!r})\n'
                'from agent_guards import config\n'
                f'config.MACHINE_PATH, config.OWNER_UID = {machine!r}, {os.geteuid()}\n'
                'raw = sys.stdin.read()\n'
                'sid = (json.loads(raw) or {}).get("session_id")\n'
                'if sid:\n'
                f'    with open({str(sessions)!r}, "w") as f: f.write(sid + "\\n")\n'
                'sys.stdin = io.StringIO(raw)\n'
                f'sys.argv = [{os.path.join(BIN, "agent-slots")!r}]\n'
                f'runpy.run_path({os.path.join(BIN, "agent-slots")!r}, run_name="__main__")\n'
            )
            slots_wrapper.chmod(0o755)
            events = {
                'SessionStart': [{'hooks': [{
                    'type': 'command',
                    'command': codex.command(str(work_bin), 'facts-hook', 'SessionStart', 5, python=sys.executable),
                }]}],
                'UserPromptSubmit': [{'hooks': [{
                    'type': 'command',
                    'command': codex.command(str(work_bin), 'agent-slots', 'UserPromptSubmit', 5,
                                             python=sys.executable),
                }]}],
                'Stop': [{'hooks': [{
                    'type': 'command',
                    'command': codex.command(str(work_bin), 'agent-slots', 'Stop', 5, python=sys.executable),
                }]}],
            }
            result, requests, _ = self.run_codex(events, [])
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            # First request carries SessionStart + UserPromptSubmit context; Stop blocks once and triggers a 2nd turn.
            self.assertGreaterEqual(len(requests), 2, result.stdout)
            first = json.dumps(requests[0]['input'])
            self.assertIn('Codex Facts Marker', first)
            self.assertIn('Codex Ready Task', first)
            second = json.dumps(requests[1]['input'])
            self.assertIn('Fill the free slots from the ready queue', second)


MANAGED_ENABLED = (
    os.geteuid() == 0
    and os.environ.get('AGENT_GUARDS_CODEX_ROOT_TESTS') == '1'
    and os.environ.get('GITHUB_ACTIONS') == 'true'
)


@unittest.skipUnless(MANAGED_ENABLED, 'CI root managed Codex CLI contract (AGENT_GUARDS_CODEX_ROOT_TESTS=1)')
class ManagedCodexContract(unittest.TestCase):
    """End-to-end offline contract with the pinned Codex CLI loading the real installed /etc/codex/requirements.toml.

    Runs only as root on a throw-away GitHub Actions runner (`kit_root_tests`) against a local 127.0.0.1 fake
    Responses API (zero real Codex usage). First trusts a user hook through Codex's normal [hooks.state] trust
    state and verifies it fires before managed policy exists; then installs /etc/codex/requirements.toml and
    verifies managed discovery without managed-hook trust entries, pinned `features.hooks = true` enforcement
    (under both user `hooks = true` and `hooks = false`), one denied Bash call, one allowed Bash call through
    the installed fast path, and suppression of the same trusted user hook under `allow_managed_hooks_only = true`.
    """

    def test_managed_requirements_deny_allow_and_suppress_user_hooks(self):
        cli = shutil.which('codex')
        self.assertIsNotNone(cli, 'pinned codex CLI must be installed on PATH')
        ver = subprocess.run([cli, '--version'], capture_output=True, text=True, timeout=15)
        self.assertEqual(ver.returncode, 0, ver.stderr)
        self.assertIn('0.172.', ver.stdout)

        for path in (codex.REQUIREMENTS, '/etc/agent-guards', wiring.DROP_IN):
            self.assertFalse(os.path.lexists(path), f'{path} already exists: refusing to modify a configured host')

        kit_dir = Path(BIN).parent
        installer = [sys.executable, '-I', '-B', str(kit_dir / 'sbin' / 'agent-guards-install')]
        sha = '0' * 40
        installed = False
        scratch = Path(tempfile.mkdtemp(prefix='agent-guards-codex-managed-', dir='/tmp'))
        try:
            pw = pwd.getpwnam('nobody')
            scratch.chmod(0o755)
            work = scratch / 'work'
            home = work / 'home'
            codex_home = home / '.codex'
            tools = work / 'tools'
            for d in (work, home, codex_home, tools):
                d.mkdir(parents=True, exist_ok=True)
            gh_stub = tools / 'gh'
            gh_stub.write_text(f'#!/bin/sh\ntouch {work / "gh-ran"}\n')
            gh_stub.chmod(0o755)
            user_marker = work / 'user-hook-ran'
            # User hook that would both leave a marker and deny every Bash call if it were not suppressed.
            user_hook_cmd = (
                f'/bin/sh -c \'touch {user_marker}; printf "USER_HOOK_RAN\\n" >&2; exit 2\''
            )
            (codex_home / 'hooks.json').write_text(json.dumps({
                'hooks': {'PreToolUse': [{'matcher': '^Bash$', 'hooks': [{
                    'type': 'command', 'command': user_hook_cmd,
                }]}]},
            }))
            env = {
                'HOME': str(home),
                'CODEX_HOME': str(codex_home),
                'USER': pw.pw_name,
                'SHELL': '/bin/sh',
                'PATH': f'{tools}:/usr/local/bin:/usr/bin:/bin',
            }

            def chown_tree(root):
                for p in [root, *root.rglob('*')]:
                    os.lchown(p, pw.pw_uid, pw.pw_gid)

            def run_as_nobody(server, commands):
                # Bypass the tool bwrap sandbox (Ubuntu 24.04 AppArmor blocks unprivileged userns
                # for nobody); hook enforcement, user hook trust, and managed trust are NOT bypassed.
                server.requests = []
                server.commands = list(commands)
                chown_tree(work)
                result = subprocess.run(
                    [cli, 'exec', '--dangerously-bypass-approvals-and-sandbox',
                     '--skip-git-repo-check', '--json', 'Run the task'],
                    env=env, cwd=work, user=pw.pw_uid, group=pw.pw_gid, extra_groups=[],
                    capture_output=True, text=True, timeout=45,
                )
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertGreaterEqual(len(server.requests), len(commands) + 1, result.stdout)
                outputs = [item['output'] for item in server.requests[len(commands)]['input']
                           if item.get('type') == 'function_call_output']
                return json.dumps(outputs)

            with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Responses) as server:
                server.requests = []
                server.commands = []
                base_cfg = (
                    'model = "test"\nmodel_provider = "test"\n'
                    '[model_providers.test]\nname = "test"\n'
                    f'base_url = "http://127.0.0.1:{server.server_port}/v1"\n'
                    'wire_api = "responses"\n'
                )
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                try:
                    # 1) Control BEFORE managed policy exists: trust the user hook through Codex's normal
                    #    [hooks.state.<key>] trusted_hash state and prove it fires and blocks the Bash call.
                    #    Without this trust state, Codex 0.172.0 skips untrusted user hooks on its own and
                    #    would hide a regression in allow_managed_hooks_only.
                    (codex_home / 'config.toml').write_text(base_cfg + '[features]\nhooks = true\n')
                    chown_tree(work)
                    user_hooks = rpc_hooks(cli, work, env, user=pw.pw_uid, group=pw.pw_gid, extra_groups=[])
                    self.assertEqual(len(user_hooks), 1, user_hooks)
                    self.assertFalse(user_hooks[0].get('isManaged'), user_hooks)
                    self.assertEqual(user_hooks[0].get('trustStatus'), 'untrusted', user_hooks)
                    trust_toml = trust_hooks_toml(user_hooks)
                    (codex_home / 'config.toml').write_text(base_cfg + '[features]\nhooks = true\n' + trust_toml)

                    control_ran = work / 'control-ran'
                    control_out = run_as_nobody(server, [f'touch {control_ran} && echo codex-managed-allow-ok'])
                    self.assertTrue(user_marker.exists(), 'trusted user hook did not fire before managed policy')
                    self.assertFalse(control_ran.exists(), 'blocked control command executed')
                    self.assertIn('USER_HOOK_RAN', control_out)
                    user_marker.unlink()

                    # 2) Install the kit with --settings, writing /etc/codex/requirements.toml.
                    res = subprocess.run([*installer, 'install', '--source', str(kit_dir), '--sha', sha, '--settings'],
                                         capture_output=True, text=True, timeout=120)
                    self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                    installed = True
                    version_bin = f'/usr/local/libexec/agent-guards/versions/{sha}/bin'
                    self.assertEqual(Path(codex.REQUIREMENTS).read_text(encoding='utf-8'),
                                     codex.requirements_text(version_bin))
                    self.assertTrue((Path(version_bin) / wiring.FAST).is_file())
                    self.assertTrue((Path(version_bin) / codex.ADAPTER).is_file())

                    # 3) Managed policy active: verify the SAME trusted user hook is suppressed while
                    #    managed guards run (with no trust entries for managed hooks), both when user
                    #    config leaves hooks = true and when it tries to disable hooks = false.
                    for user_hooks_flag in (True, False):
                        with self.subTest(user_hooks_flag=user_hooks_flag):
                            flag_val = 'true' if user_hooks_flag else 'false'
                            (codex_home / 'config.toml').write_text(
                                base_cfg + f'[features]\nhooks = {flag_val}\n' + trust_toml
                            )
                            joined = run_as_nobody(
                                server, [f'{gh_stub} workflow disable ci.yml', 'echo codex-managed-allow-ok']
                            )
                            self.assertFalse((work / 'gh-ran').exists(), 'denied command executed')
                            self.assertFalse(user_marker.exists(),
                                             'trusted user hook was not suppressed by managed policy')
                            self.assertIn('disable', joined)
                            self.assertIn('codex-managed-allow-ok', joined)
                            self.assertNotIn('USER_HOOK_RAN', joined)
                finally:
                    server.shutdown()
                    thread.join()
        finally:
            if installed:
                un = subprocess.run([*installer, 'uninstall'], capture_output=True, text=True, timeout=120)
                self.assertEqual(un.returncode, 0, un.stdout + un.stderr)
            for folder in ('/etc/codex', os.path.dirname(wiring.DROP_IN), wiring.MANAGED_DIR):
                try:
                    os.rmdir(folder)
                except OSError:
                    pass
            shutil.rmtree(scratch, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
