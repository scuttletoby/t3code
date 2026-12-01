"""Codex hook contracts. The optional CLI test uses a local fake Responses API.

Run with Python 3.11+ and set AGENT_GUARDS_CODEX_TEST=1 to run the real CLI tests
(against a local 127.0.0.1 fake Responses API in a scratch HOME; zero Codex API usage).
"""
# CI does not install the Codex CLI, so the live Codex CLI tests skip there (set AGENT_GUARDS_CODEX_TEST=1 locally):
# fork-ci: may skip CodexSession.test_pre_tool_use_blocks_json_and_stderr_guards
# fork-ci: may skip CodexSession.test_session_start_user_prompt_submit_and_stop_events
import http.server
import io
import json
import os
from pathlib import Path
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


def write_stand_ins(folder, machine, hooks=None):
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
        for hook, event, needle in refused:
            with self.subTest(hook=hook, tool=event['tool_name']):
                out = codex.run_hook(self.bin, hook, 'PreToolUse', 10, event, python=sys.executable)
                result = out['hookSpecificOutput']
                self.assertEqual(result['hookEventName'], 'PreToolUse')
                self.assertEqual(result['permissionDecision'], 'deny')
                self.assertIn(needle, result['permissionDecisionReason'])
        self.assertIsNone(codex.run_hook(self.bin, 'actions-disable-guard', 'PreToolUse', 10,
                                         bash('echo ok'), python=sys.executable))
        self.assertIsNone(codex.run_hook(self.bin, 'leak-guard', 'PreToolUse', 10, {
            'hook_event_name': 'PreToolUse',
            'tool_name': 'mcp__t3-code__comment_on_issue',
            'tool_input': {'owner': 'example', 'repo': 'repo', 'body': 'clean comment'},
            'cwd': str(self.tmp),
        }, python=sys.executable))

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


def rpc_hooks(cli, temp, env):
    """Get scratch user hook hashes the same way the CLI's trust review does."""
    with subprocess.Popen([cli, 'app-server'], env=env, cwd=temp, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        def request(identifier, method, params):
            proc.stdin.write((json.dumps({'id': identifier, 'method': method, 'params': params}) + '\n').encode())
            proc.stdin.flush()
            for _ in range(50):
                if not select.select([proc.stdout], [], [], 5)[0]:
                    raise RuntimeError(f'app-server timed out on {method}')
                reply = json.loads(proc.stdout.readline())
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
                    for entry in rpc_hooks(cli, temp, env):
                        f.write(f'\n[hooks.state.{json.dumps(entry["key"])}]\n'
                                f'trusted_hash = {json.dumps(entry["currentHash"])}\n')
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


if __name__ == '__main__':
    unittest.main()
