"""provider-hooks on a stand-in root: what is carried, rerun / stopped run / old and empty state, the
Antigravity adapter's answers, and enable + disable. Run: python3 -I -B fork-kit/provider-hooks/tests/provider_hooks.test.py"""
import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'bin', 'provider-hooks')

# a guard like the kit's: reads the Claude hook input, refuses a command naming BAD (exit 2), and logs its input
GUARD = """#!/bin/sh
cat > "$(dirname "$0")/seen.json"
grep -q BAD "$(dirname "$0")/seen.json" && { echo "refused: names BAD" >&2; exit 2; }
grep -q CRASH "$(dirname "$0")/seen.json" && exit 1
grep -q JSONDENY "$(dirname "$0")/seen.json" && {
  echo '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"json no"}}'; }
exit 0
"""


class Root:
    def __init__(self, td):
        self.root = td
        self.bin = os.path.join(td, 'g')
        os.makedirs(self.bin)
        self.guard = os.path.join(self.bin, 'leak-guard')
        with open(self.guard, 'w') as fh:
            fh.write(GUARD)
        os.chmod(self.guard, 0o755)
        self.home = td + pwd.getpwuid(os.getuid()).pw_dir
        os.makedirs(self.home)
        self.machine({'provider-hooks': {'antigravityUsers': [pwd.getpwuid(os.getuid()).pw_name]}})

    def p(self, path):
        return self.root + path

    def write(self, path, text):
        os.makedirs(os.path.dirname(self.p(path)), exist_ok=True)
        with open(self.p(path), 'w') as fh:
            fh.write(text)

    def read(self, path):
        with open(self.p(path)) as fh:
            return fh.read()

    def machine(self, data):
        self.write('/etc/fork-kit/machine.json', json.dumps(data))

    def source(self, name, groups):
        self.write(f'/etc/claude-code/managed-settings.d/{name}', json.dumps({'hooks': {'PreToolUse': groups}}))

    def hook(self, matcher, closed, timeout=30):
        cmd = f'g={self.guard}; [ -r "$g" ] || exit 2; "$g" || {{ c=$?; [ "$c" = 2 ] || echo "failed" >&2; exit 2; }}' \
            if closed else f'exec {self.guard}'
        h = {'type': 'command', 'command': cmd, 'timeout': timeout}
        if closed:
            h['onFailure'] = 'block'
        return {'matcher': matcher, 'hooks': [h]}

    def run(self, *args, stdin=None, env=None):
        return subprocess.run([sys.executable, '-IB', TOOL, '--root', self.root, *args], input=stdin,
                              capture_output=True, text=True, env=env)

    def agy(self, index, event):
        r = subprocess.run([sys.executable, '-IB', TOOL, 'agy-hook',
                            self.p('/etc/fork-kit/provider-hooks/antigravity-plan.json'), str(index)],
                           input=json.dumps(event), capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)


FILE_STEPS = 'write_to_file|replace_file_content|multi_replace_file_content|memory_write'


def agy_shell(cmd, cwd='/'):
    return {'toolCall': {'id': 't1', 'name': 'run_command', 'args': {'CommandLine': cmd, 'Cwd': cwd}},
            'conversationId': 'c1', 'cwd': cwd, 'hookEventName': 'PreToolUse'}


class ProviderHooks(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.r = Root(self.td.name)
        r = self.r
        r.source('agent-guards.json', [
            r.hook('Write|Edit|MultiEdit', False),
            r.hook('Bash|Monitor', True, 600),
            r.hook('Bash', False),
            r.hook('Read', False),
            r.hook('^mcp__.+__(create_issue|comment_on_issue)$', True, 600),
            r.hook('Bash|Monitor|Read|Grep', False),
            {'hooks': [{'type': 'command', 'command': 'true'}]},
        ])
        r.source('model-guard.json', [r.hook('^(Agent|Task|mcp__.+__delegate_task)$', True)])

    def tearDown(self):
        self.td.cleanup()

    def test_apply_writes_each_provider_and_reruns_clean(self):
        r = self.r
        res = r.run('apply')
        self.assertEqual(res.returncode, 0, res.stderr)
        req = tomllib.loads(r.read('/etc/codex/requirements.toml'))
        self.assertIs(req['features']['hooks'], True)
        self.assertEqual(req['hooks']['managed_dir'], '/usr/local/libexec/provider-hooks/codex')
        groups = req['hooks']['PreToolUse']
        self.assertEqual([g['matcher'] for g in groups],
                         ['^apply_patch$', '^Bash$', '^Bash$', '^mcp__.+__(create_issue|comment_on_issue)$', '^Bash$'])
        self.assertEqual(groups[1]['hooks'][0]['timeout'], 600)
        for g in groups:   # every named script exists, is executable and holds the guard's own command
            script = r.p(g['hooks'][0]['command'])
            self.assertTrue(os.stat(script).st_mode & stat.S_IXUSR)
            self.assertIn(r.guard, r.read(g['hooks'][0]['command']))
        self.assertIn('left out agent-guards.json None: catch-all', res.stdout)
        self.assertIn("left out model-guard.json '^(Agent|Task|mcp__.+__delegate_task)$'", res.stdout)
        agy = json.loads(r.read('/etc/fork-kit/provider-hooks/antigravity-hooks.json'))
        pre = agy['fork-guards']['PreToolUse']
        self.assertEqual([g['matcher'] for g in pre], [FILE_STEPS] + ['run_command|shell_exec'] * 2
                         + ['mcp.*', 'run_command|shell_exec'])
        link = os.path.join(r.home, '.gemini', 'config', 'hooks.json')
        self.assertEqual(os.readlink(link), r.p('/etc/fork-kit/provider-hooks/antigravity-hooks.json'))
        # runs again: nothing to write, check is clean
        again = r.run('apply')
        self.assertNotIn('wrote', again.stdout)
        self.assertEqual(r.run('check').returncode, 0)

    def test_old_half_done_and_empty_state(self):
        r = self.r
        self.assertEqual(r.run('apply').returncode, 0)
        good = r.read('/etc/codex/requirements.toml')
        # a broken source file (a kit install half-way): refused, last good files kept
        r.write('/etc/claude-code/managed-settings.d/zz.json', '{"hooks": ')
        res = r.run('apply')
        self.assertEqual(res.returncode, 1)
        self.assertIn('zz.json', res.stderr)
        self.assertEqual(r.read('/etc/codex/requirements.toml'), good)
        os.unlink(r.p('/etc/claude-code/managed-settings.d/zz.json'))
        # a stopped run: leftover temp file, a script deleted, requirements gone -> one apply repairs all
        r.write('/etc/fork-kit/provider-hooks/.antigravity-hooks.json.x.ph-tmp', 'half')
        os.unlink(r.p('/etc/codex/requirements.toml'))
        os.unlink(r.p('/usr/local/libexec/provider-hooks/codex/01-leak-guard'))
        self.assertEqual(r.run('check').returncode, 1)
        self.assertEqual(r.run('apply').returncode, 0)
        self.assertEqual(r.read('/etc/codex/requirements.toml'), good)
        self.assertFalse(any(n.endswith('.ph-tmp') for n in os.listdir(r.p('/etc/fork-kit/provider-hooks'))))
        # a guard group goes away: its script goes too
        r.source('agent-guards.json', [r.hook('Bash|Monitor', True, 600)])
        r.run('apply')
        self.assertEqual(os.listdir(r.p('/usr/local/libexec/provider-hooks/codex')), ['01-leak-guard'])
        # empty state: no source folder -> no guards carried, files stay valid
        for n in os.listdir(r.p('/etc/claude-code/managed-settings.d')):
            os.unlink(r.p('/etc/claude-code/managed-settings.d/' + n))
        self.assertEqual(r.run('apply').returncode, 0)
        self.assertNotIn('PreToolUse', tomllib.loads(r.read('/etc/codex/requirements.toml'))['hooks'])
        self.assertEqual(json.loads(r.read('/etc/fork-kit/provider-hooks/antigravity-hooks.json')), {})
        self.assertEqual(os.listdir(r.p('/usr/local/libexec/provider-hooks/codex')), [])
        # someone else's files are never overwritten: reported, exit 1
        r.write('/etc/codex/requirements.toml', 'allowed_sandbox_modes = ["read-only"]\n')
        link = os.path.join(r.home, '.gemini', 'config', 'hooks.json')
        os.unlink(link)
        with open(link, 'w') as fh:
            fh.write('{"mine": {}}')
        res = r.run('apply')
        self.assertEqual(res.returncode, 1)
        self.assertIn('requirements.toml was not written by this tool', res.stderr)
        self.assertIn('real file', res.stderr)
        self.assertEqual(r.read('/etc/codex/requirements.toml'), 'allowed_sandbox_modes = ["read-only"]\n')
        with open(link) as fh:
            self.assertEqual(fh.read(), '{"mine": {}}')

    def test_a_link_in_the_users_home_is_never_followed(self):
        r = self.r
        elsewhere = os.path.join(r.root, 'elsewhere')
        os.makedirs(elsewhere)
        for name, to in (('.gemini', elsewhere), ('.gemini/config', elsewhere)):
            gemini = os.path.join(r.home, '.gemini')
            if os.path.islink(gemini):
                os.unlink(gemini)
            elif os.path.lexists(gemini):
                shutil.rmtree(gemini)
            if name == '.gemini/config':
                os.makedirs(os.path.join(r.home, '.gemini'))
            os.symlink(to, os.path.join(r.home, name))
            res = r.run('apply')
            self.assertEqual(res.returncode, 1, name)
            self.assertIn('is a link or not a folder', res.stderr)
            self.assertEqual(os.listdir(elsewhere), [], name)

    def test_a_catch_all_that_reads_the_provider_is_carried_for_every_tool(self):
        # overseer-guard's entry (issue 1510 S4): it reads $PROVIDER_HOOKS and finds the thread's role itself, so it
        # runs for every tool of the other CLIs, told which CLI runs it; a catch-all without it stays Claude-only
        r = self.r
        cmd = (f'[ -n "$PROVIDER_HOOKS" ] || exit 0; printf %s "$PROVIDER_HOOKS" > {r.bin}/provider; '
               'echo "refused for $PROVIDER_HOOKS" >&2; exit 2')
        r.source('overseer.json', [{'hooks': [{'type': 'command', 'command': cmd, 'timeout': 60}]}])
        res = r.run('apply')
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('left out agent-guards.json None: catch-all', res.stdout)
        group = tomllib.loads(r.read('/etc/codex/requirements.toml'))['hooks']['PreToolUse'][-1]
        self.assertEqual(group['matcher'], '.*')
        ran = subprocess.run(['/bin/sh', r.p(group['hooks'][0]['command'])], input='{}', capture_output=True,
                             text=True, env={'PATH': os.environ['PATH']})
        self.assertEqual((ran.returncode, r.read(f'{r.bin}/provider'.removeprefix(r.root))), (2, 'codex'))
        pre = json.loads(r.read('/etc/fork-kit/provider-hooks/antigravity-hooks.json'))['fork-guards']['PreToolUse']
        self.assertEqual(pre[-1]['matcher'], '.*')
        step = {'toolCall': {'id': 't3', 'name': 'write_to_file', 'args': {'TargetFile': '/x'}}, 'cwd': '/'}
        self.assertEqual(r.agy(len(pre) - 1, step), {'decision': 'deny', 'reason': 'refused for antigravity'})

    def test_a_session_start_that_reads_the_provider_is_carried_to_antigravity_only(self):
        # overseer-guard's role note (issue 1510): Antigravity runs it at SessionStart and gets the context it adds as
        # a system message; Codex is not given it (T3's server adds it to each Codex turn). Another SessionStart entry
        # (facts-hook's) stays Claude-only
        r = self.r
        note = {'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': 'the note'}}
        cmd = (f'[ -n "$PROVIDER_HOOKS" ] || exit 0; cat > {r.bin}/start.json; '
               f'[ "$PROVIDER_HOOKS" = antigravity ] && echo {json.dumps(json.dumps(note))}')
        r.write('/etc/claude-code/managed-settings.d/overseer.json', json.dumps({'hooks': {'SessionStart': [
            {'hooks': [{'type': 'command', 'command': cmd, 'timeout': 60}]},
            {'hooks': [{'type': 'command', 'command': 'true'}]}]}}))
        res = r.run('apply')
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('(SessionStart, Antigravity only)', res.stdout)
        self.assertIn('left out overseer.json None (SessionStart): SessionStart: only a catch-all', res.stdout)
        req = tomllib.loads(r.read('/etc/codex/requirements.toml'))
        self.assertNotIn('SessionStart', req['hooks'])
        self.assertEqual(len(os.listdir(r.p('/usr/local/libexec/provider-hooks/codex'))), len(req['hooks']['PreToolUse']))
        agy = json.loads(r.read('/etc/fork-kit/provider-hooks/antigravity-hooks.json'))['fork-guards']
        start = agy['SessionStart']
        self.assertEqual(len(start), 1)
        index = int(start[0]['command'].rsplit(' ', 1)[1])
        begin = {'conversationId': 'c1', 'cwd': '/', 'hookEventName': 'SessionStart'}
        self.assertEqual(r.agy(index, begin), {'injectSteps': [{'systemMessage': {'systemMessage': 'the note'}}]})
        with open(os.path.join(r.bin, 'start.json')) as fh:
            self.assertEqual(json.load(fh), {'session_id': 'c1', 'cwd': '/', 'hook_event_name': 'SessionStart',
                                             'source': 'startup'})
        # nothing to add, or a guard that fails: {} (a session start is never refused)
        os.unlink(r.p('/etc/claude-code/managed-settings.d/overseer.json'))
        r.write('/etc/claude-code/managed-settings.d/overseer.json', json.dumps({'hooks': {'SessionStart': [
            {'hooks': [{'type': 'command', 'command': '[ -n "$PROVIDER_HOOKS" ] && exit 1'}]}]}}))
        r.run('apply')
        self.assertEqual(r.agy(index, begin), {})
        self.assertEqual(r.run('check').returncode, 0)

    def test_antigravity_answers(self):
        r = self.r
        r.run('apply')
        seen = os.path.join(r.bin, 'seen.json')
        # 1: fail-closed Bash guard (0 is the file guard). Refusal -> deny with the guard's reason; pass -> {} (never "allow")
        self.assertEqual(r.agy(1, agy_shell('gh issue create BAD')),
                         {'decision': 'deny', 'reason': 'refused: names BAD'})
        with open(seen) as fh:
            ev = json.load(fh)
        self.assertEqual((ev['tool_name'], ev['tool_input'], ev['tool_use_id'], ev['session_id'], ev['cwd']),
                         ('Bash', {'command': 'gh issue create BAD'}, 't1', 'c1', '/'))
        self.assertEqual(r.agy(1, agy_shell('ls')), {})
        self.assertEqual(r.agy(2, agy_shell('JSONDENY')), {'decision': 'deny', 'reason': 'json no'})
        # a guard that fails: fail-closed refuses, fail-open lets it through
        self.assertEqual(r.agy(1, agy_shell('CRASH'))['decision'], 'deny')
        self.assertEqual(r.agy(2, agy_shell('CRASH')), {})
        # a shell call whose command cannot be read: fail-closed refuses
        bad = agy_shell('x')
        del bad['toolCall']['args']['CommandLine']
        self.assertEqual(r.agy(1, bad)['decision'], 'deny')
        # MCP: ServerName/ToolName map to the Claude name; other tools never reach the guard
        os.unlink(seen)
        mcp = {'toolCall': {'id': 't2', 'name': 'mcp_tool', 'args': {
            'ServerName': 't3-code', 'ToolName': 'create_issue', 'Arguments': '{"title": "BAD"}'}}, 'cwd': '/'}
        self.assertEqual(r.agy(3, mcp)['decision'], 'deny')
        with open(seen) as fh:
            ev = json.load(fh)
        self.assertEqual((ev['tool_name'], ev['tool_input']), ('mcp__t3-code__create_issue', {'title': 'BAD'}))
        os.unlink(seen)
        mcp['toolCall']['args']['ToolName'] = 'list_issues'
        self.assertEqual(r.agy(3, mcp), {})
        self.assertFalse(os.path.exists(seen))
        # a missing plan refuses (the guard cannot be read)
        os.unlink(r.p('/etc/fork-kit/provider-hooks/antigravity-plan.json'))
        self.assertEqual(r.agy(1, agy_shell('ls'))['decision'], 'deny')

    def test_a_file_guard_sees_codex_apply_patch_as_a_write_of_each_file(self):
        """#2385: memory-index-guard's Write group runs for apply_patch, given each file's whole new text."""
        r = self.r
        self.assertEqual(r.run('apply').returncode, 0)
        os.makedirs(os.path.dirname(r.p('/usr/local/libexec/provider-hooks/provider-hooks')), exist_ok=True)
        shutil.copy(TOOL, r.p('/usr/local/libexec/provider-hooks/provider-hooks'))
        group = tomllib.loads(r.read('/etc/codex/requirements.toml'))['hooks']['PreToolUse'][0]
        self.assertEqual(group['matcher'], '^apply_patch$')
        work = os.path.join(r.root, 'work')
        os.makedirs(work)
        with open(os.path.join(work, 'note.md'), 'w') as fh:
            fh.write('---\ntype: project\n---\nkeep\n')
        seen = os.path.join(r.bin, 'seen.json')

        def codex(patch):
            if os.path.exists(seen):
                os.unlink(seen)
            ev = {'session_id': 's', 'cwd': work, 'hook_event_name': 'PreToolUse', 'tool_name': 'apply_patch',
                  'tool_input': {'command': patch}, 'tool_use_id': 'u'}
            return subprocess.run(['/bin/sh', r.p(group['hooks'][0]['command'])], input=json.dumps(ev),
                                  capture_output=True, text=True)
        res = codex('*** Begin Patch\n*** Update File: note.md\n@@\n ---\n-type: project\n+type: BAD\n'
                    '*** End Patch\n')
        self.assertEqual((res.returncode, res.stderr), (2, 'refused: names BAD\n'))
        with open(seen) as fh:
            ev = json.load(fh)
        self.assertEqual((ev['tool_name'], ev['tool_input']),
                         ('Write', {'file_path': os.path.join(work, 'note.md'), 'content': '---\ntype: BAD\n---\nkeep\n'}))
        res = codex('*** Begin Patch\n*** Add File: new/a.md\n+ok\n*** Add File: b.md\n+BAD\n*** End Patch')
        self.assertEqual(res.returncode, 2)   # the second file is refused
        with open(seen) as fh:
            self.assertEqual(json.load(fh)['tool_input'], {'file_path': os.path.join(work, 'b.md'), 'content': 'BAD\n'})
        self.assertEqual(codex('*** Begin Patch\n*** Add File: ok.md\n+fine\n*** End Patch').returncode, 0)
        self.assertEqual(codex('*** Begin Patch\n*** Delete File: note.md\n*** End Patch').returncode, 0)
        self.assertFalse(os.path.exists(seen))   # a delete writes nothing: the guard is not asked
        # a hunk that does not fit, or no patch at all: apply_patch refuses it too; a fail-open guard passes it
        res = codex('*** Begin Patch\n*** Update File: note.md\n@@\n-not there\n+BAD\n*** End Patch')
        self.assertEqual(res.returncode, 0)
        self.assertIn('patch unreadable; not checked', res.stderr)

    def test_antigravity_file_steps_reach_a_file_guard_as_claude_file_tools(self):
        """#2385: write_to_file, replace_file_content and multi_replace_file_content map to Write, Edit and
        MultiEdit; memory_write passes by its own name; a shell step does not reach the file guard."""
        r = self.r
        r.run('apply')
        seen = os.path.join(r.bin, 'seen.json')

        def step(name, **args):
            return {'toolCall': {'id': 't', 'name': name, 'args': args}, 'cwd': '/w', 'hookEventName': 'PreToolUse'}
        for ev, tool, ti in (
                (step('write_to_file', TargetFile='/w/a.md', CodeContent='BAD'), 'Write',
                 {'file_path': '/w/a.md', 'content': 'BAD'}),
                (step('replace_file_content', TargetFile='m/a.md', TargetContent='x', ReplacementContent='BAD',
                      StartLine=1), 'Edit', {'file_path': '/w/m/a.md', 'old_string': 'x', 'new_string': 'BAD'}),
                (step('multi_replace_file_content', target_file='/w/a.md',
                      replacement_chunks=[{'target_content': 'x', 'replacement_content': 'BAD'}]), 'MultiEdit',
                 {'file_path': '/w/a.md', 'edits': [{'old_string': 'x', 'new_string': 'BAD'}]}),
                (step('memory_write', scope='global', path='topics/a.md', mode='create', content='BAD'),
                 'memory_write', {'scope': 'global', 'path': 'topics/a.md', 'mode': 'create', 'content': 'BAD'})):
            with self.subTest(ev['toolCall']['name']):
                self.assertEqual(r.agy(0, ev), {'decision': 'deny', 'reason': 'refused: names BAD'})
                with open(seen) as fh:
                    got = json.load(fh)
                self.assertEqual((got['tool_name'], got['tool_input']), (tool, ti))
        os.unlink(seen)
        self.assertEqual(r.agy(0, agy_shell('echo BAD')), {})
        self.assertFalse(os.path.exists(seen))

    def test_enable_over_a_hand_install_and_disable(self):
        """enable (run by the kit installer) names the kit's copy everywhere and removes an older release's hand copy;
        the retired install and uninstall change nothing."""
        r = self.r
        fake = os.path.join(r.root, 'fakebin')
        os.makedirs(fake)
        with open(os.path.join(fake, 'systemctl'), 'w') as fh:
            fh.write(f'#!/bin/sh\necho "$@" >> {r.root}/systemctl.log\n')
        os.chmod(os.path.join(fake, 'systemctl'), 0o755)
        env = dict(os.environ, PATH=fake + ':' + os.environ.get('PATH', '/usr/bin:/bin'))
        installed = '/usr/local/libexec/provider-hooks/current/bin/provider-hooks'
        legacy = '/usr/local/libexec/provider-hooks/provider-hooks'
        with open(TOOL) as fh:
            r.write(installed, fh.read())
        r.write(legacy, '#!/usr/bin/env python3\n# an older hand copy\n')
        self.assertEqual(r.run('install', env=env).returncode, 2)
        self.assertFalse(os.path.exists(r.p('/etc/codex/requirements.toml')))
        res = r.run('enable', env=env)
        self.assertEqual(res.returncode, 0, res.stderr)
        unit = r.read('/etc/systemd/system/provider-hooks.service')
        self.assertIn(f'-IB {installed} apply', unit)
        self.assertIn('PathChanged=/etc/claude-code/managed-settings.d',
                      r.read('/etc/systemd/system/provider-hooks.path'))
        self.assertFalse(os.path.exists(r.p(legacy)))
        with open(os.path.join(r.root, 'systemctl.log')) as fh:
            self.assertIn('enable --now provider-hooks.path', fh.read())
        self.assertEqual(r.run('enable', env=env).returncode, 0)   # again: no harm
        self.assertEqual(r.run('check').returncode, 0)
        # the written Antigravity command runs as is (it names the kit's copy)
        agy = json.loads(r.read('/etc/fork-kit/provider-hooks/antigravity-hooks.json'))
        cmd = agy['fork-guards']['PreToolUse'][1]['hooks'][0]['command']
        self.assertIn(r.p(installed), cmd)
        out = subprocess.run(['/bin/sh', '-c', cmd], input=json.dumps(agy_shell('echo BAD')), capture_output=True,
                             text=True)
        self.assertEqual(json.loads(out.stdout)['decision'], 'deny', out.stderr)
        self.assertEqual(r.run('disable', env=env).returncode, 0)
        for gone in ('/etc/codex/requirements.toml', '/etc/fork-kit/provider-hooks', '/usr/local/libexec/provider-hooks/codex',
                     '/etc/systemd/system/provider-hooks.path'):
            self.assertFalse(os.path.exists(r.p(gone)), gone)
        self.assertTrue(os.path.exists(r.p(installed)))       # the kit's copy: the kit installer removes it
        self.assertFalse(os.path.lexists(os.path.join(r.home, '.gemini', 'config', 'hooks.json')))
        self.assertEqual(r.run('disable', env=env).returncode, 0)   # again: nothing left, no error


if __name__ == '__main__':
    unittest.main()
