"""claude-settings (fork-kit/claude-settings): merge a config's keys into Claude Code settings files, run as a
person runs it, on stand-in settings files in a temporary folder (no real settings are read).

  python3 -I -B fork-kit/claude-settings/tests/settings.test.py

The state question: a second run changes nothing (no write, no backup); a file that is missing, empty, not JSON
or changed while the tool runs; other keys and other skillOverrides entries kept; a run stopped before the
rename leaves the old file whole (the tool writes a temp file and renames it); a write error (full disk, locked
file) is an error for that file only; run as root for another user, the file keeps that user's owner.
"""
import io, json, os, shutil, stat, subprocess, sys, tempfile, unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(KIT, 'bin', 'claude-settings')


def load_tool():
    loader = SourceFileLoader('claude_settings', TOOL)
    module = module_from_spec(spec_from_loader('claude_settings', loader))
    loader.exec_module(module)
    return module


cs = load_tool()

WANTED = {
    'disableClaudeAiConnectors': True,
    'skillOverrides': {'claude-approvals': 'user-invocable-only', 'loop': 'user-invocable-only'},
}


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='t3-claude-settings-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.config = self.path('config.json')
        self.write_json(self.config, {'version': 1, 'settings': WANTED})
        self.settings = self.path('settings.json')

    def path(self, name):
        return os.path.join(self.dir, name)

    def write_json(self, path, value):
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(value, f)

    def raw(self):
        with open(self.settings, 'rb') as f:
            return f.read()

    def read_json(self, path):
        with open(path, encoding='utf-8') as f:
            return json.load(f)

    def run_tool(self, *args, files=None):
        out, err = io.StringIO(), io.StringIO()
        argv = list(args) + ['--config', self.config]
        for f in files if files is not None else [self.settings]:
            argv += ['--file', f]
        code = cs.main(argv, out, err)
        return code, out.getvalue(), err.getvalue()

    def backups(self):
        return sorted(n for n in os.listdir(self.dir) if '.bak-claude-settings-' in n)


class Apply(Case):
    def test_merges_and_keeps_other_keys(self):
        self.write_json(self.settings, {
            'hooks': {'Stop': []}, 'env': {'SECRET_VALUE': 'do-not-print'},
            'skillOverrides': {'mine': 'off', 'loop': 'on'}})
        code, out, err = self.run_tool('apply')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(self.read_json(self.settings), {
            'hooks': {'Stop': []}, 'env': {'SECRET_VALUE': 'do-not-print'},
            'skillOverrides': {'mine': 'off', 'loop': 'user-invocable-only', 'claude-approvals': 'user-invocable-only'},
            'disableClaudeAiConnectors': True})
        self.assertIn('set skillOverrides.loop', out)
        self.assertIn('set skillOverrides.claude-approvals', out)
        self.assertIn('set disableClaudeAiConnectors', out)
        self.assertNotIn('do-not-print', out)
        self.assertNotIn('user-invocable-only', out)  # keys only, never values
        self.assertEqual(len(self.backups()), 1)
        with open(os.path.join(self.dir, self.backups()[0]), encoding='utf-8') as f:
            self.assertEqual(json.load(f)['skillOverrides'], {'mine': 'off', 'loop': 'on'})

    def test_second_run_changes_nothing(self):
        self.write_json(self.settings, {'model': 'x'})
        self.assertEqual(self.run_tool('apply')[0], 0)
        before = os.stat(self.settings).st_mtime_ns, self.raw()
        code, out, _ = self.run_tool('apply')
        self.assertEqual(code, 0)
        self.assertIn('in step', out)
        self.assertEqual((os.stat(self.settings).st_mtime_ns, self.raw()), before)
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.run_tool('check')[0], 0)

    def test_missing_file_is_created_private(self):
        code, out, _ = self.run_tool('apply')
        self.assertEqual(code, 0)
        self.assertEqual(self.read_json(self.settings), WANTED)
        self.assertEqual(self.backups(), [])
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(os.stat(self.settings).st_mode), 0o600)

    def test_empty_file(self):
        open(self.settings, 'w').close()
        self.assertEqual(self.run_tool('apply')[0], 0)
        self.assertEqual(self.read_json(self.settings), WANTED)

    def test_bom_is_read(self):
        with open(self.settings, 'w', encoding='utf-8-sig') as f:
            json.dump({'model': 'x'}, f)
        self.assertEqual(self.run_tool('apply')[0], 0)
        self.assertEqual(self.read_json(self.settings)['model'], 'x')

    def test_not_json_is_left_alone(self):
        with open(self.settings, 'w') as f:
            f.write('{"hooks": ')
        code, _, err = self.run_tool('apply')
        self.assertEqual(code, 2)
        self.assertIn('not JSON', err)
        self.assertEqual(self.raw().decode(), '{"hooks": ')
        self.assertEqual(self.backups(), [])

    def test_not_an_object_is_left_alone(self):
        self.write_json(self.settings, [1, 2])
        self.assertEqual(self.run_tool('apply')[0], 2)
        self.assertEqual(self.read_json(self.settings), [1, 2])

    def test_mode_is_kept(self):
        if os.name != 'posix':
            self.skipTest('posix modes')
        self.write_json(self.settings, {})
        os.chmod(self.settings, 0o640)
        self.run_tool('apply')
        self.assertEqual(stat.S_IMODE(os.stat(self.settings).st_mode), 0o640)

    def test_link_stays_a_link(self):
        if os.name != 'posix':
            self.skipTest('symlinks')
        real = self.path('real.json')
        self.write_json(real, {'a': 1})
        os.symlink(real, self.settings)
        self.assertEqual(self.run_tool('apply')[0], 0)
        self.assertTrue(os.path.islink(self.settings))
        self.assertEqual(self.read_json(real)['a'], 1)
        self.assertTrue(self.read_json(real)['disableClaudeAiConnectors'])

    def test_wrong_type_is_replaced(self):
        self.write_json(self.settings, {'disableClaudeAiConnectors': 1, 'skillOverrides': 'off'})
        self.assertEqual(self.run_tool('apply')[0], 0)
        self.assertEqual(self.read_json(self.settings), WANTED)

    def test_changed_while_running_writes_nothing(self):
        self.write_json(self.settings, {'a': 1})
        real_read = cs.read_settings
        calls = []

        def racing_read(path):
            calls.append(path)
            if len(calls) == 2:
                self.write_json(self.settings, {'a': 2})
            return real_read(path)

        cs.read_settings = racing_read
        self.addCleanup(setattr, cs, 'read_settings', real_read)
        code, _, err = self.run_tool('apply')
        self.assertEqual(code, 2)
        self.assertIn('changed while this ran', err)
        self.assertEqual(self.read_json(self.settings), {'a': 2})
        self.assertEqual([n for n in os.listdir(self.dir) if n.endswith('.tmp')], [])

    def test_stop_before_rename_leaves_old_file(self):
        self.write_json(self.settings, {'a': 1})
        real_replace = cs.os.replace

        def stop(*_):
            raise KeyboardInterrupt

        cs.os.replace = stop
        self.addCleanup(setattr, cs.os, 'replace', real_replace)
        with self.assertRaises(KeyboardInterrupt):
            self.run_tool('apply')
        cs.os.replace = real_replace
        self.assertEqual(self.read_json(self.settings), {'a': 1})
        self.assertEqual([n for n in os.listdir(self.dir) if n.endswith('.tmp')], [])
        self.assertEqual(self.run_tool('apply')[0], 0)
        self.assertEqual(self.read_json(self.settings)['a'], 1)

    def test_one_bad_file_does_not_stop_the_others(self):
        bad = self.path('bad.json')
        with open(bad, 'w') as f:
            f.write('nope')
        code, _, _ = self.run_tool('apply', files=[bad, self.settings])
        self.assertEqual(code, 2)
        self.assertEqual(self.read_json(self.settings), WANTED)

    def test_write_error_is_refused_and_the_others_go_on(self):
        # a full disk, a read-only folder or a locked Windows file: an OSError from the write path is an error for
        # that file (exit 2, old file whole, no temp file left), not a traceback that stops the other files
        other = self.path('other.json')
        self.write_json(self.settings, {'a': 1})
        self.write_json(other, {'b': 1})
        for name, target in (('replace', cs.os), ('mkstemp', cs.tempfile)):
            real = getattr(target, name)
            seen = []

            def locked(*args, real=real, seen=seen, **kwargs):
                if not seen:
                    seen.append(1)
                    raise PermissionError(13, 'Permission denied')
                return real(*args, **kwargs)

            setattr(target, name, locked)
            try:
                code, _, err = self.run_tool('apply', files=[self.settings, other])
            finally:
                setattr(target, name, real)
            self.assertEqual(code, 2, name)
            self.assertIn('Permission denied', err)
            self.assertEqual(self.read_json(self.settings), {'a': 1}, name)
            self.assertEqual(self.read_json(other)['b'], 1)
            self.assertTrue(self.read_json(other)['disableClaudeAiConnectors'], name)
            self.assertEqual([n for n in os.listdir(self.dir) if n.endswith('.tmp')], [], name)
            self.write_json(other, {'b': 1})

    def test_failed_backup_is_not_left_half_written(self):
        self.write_json(self.settings, {'a': 1})
        real_fsync = cs.os.fsync

        def full(_fd):
            raise OSError(28, 'No space left on device')

        cs.os.fsync = full
        self.addCleanup(setattr, cs.os, 'fsync', real_fsync)
        code, _, err = self.run_tool('apply')
        cs.os.fsync = real_fsync
        self.assertEqual(code, 2)
        self.assertIn('No space left', err)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.read_json(self.settings), {'a': 1})

    def test_owner_is_kept_when_run_as_root(self):
        # run as root for another user (sudo, a fleet script): the new file and the backup keep the user's owner,
        # or that user's Claude Code could no longer read a 0600 settings file
        if os.name != 'posix':
            return  # no owners to keep: chown is posix only
        self.write_json(self.settings, {'a': 1})
        os.chmod(self.settings, 0o600)
        if os.geteuid() == 0:
            os.chown(self.dir, 65534, 65534)
            os.chown(self.settings, 65534, 65534)
            self.assertEqual(self.run_tool('apply')[0], 0)
            for name in [self.settings] + [self.path(b) for b in self.backups()]:
                st = os.stat(name)
                self.assertEqual((st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)), (65534, 65534, 0o600), name)
            os.unlink(self.settings)  # a new file is given the folder's owner
            self.assertEqual(self.run_tool('apply')[0], 0)
            self.assertEqual((os.stat(self.settings).st_uid, os.stat(self.settings).st_gid), (65534, 65534))
            return
        st = os.stat(self.settings)
        chowned = []
        real_geteuid, real_chown = cs.os.geteuid, cs.os.chown
        cs.os.geteuid = lambda: 0
        cs.os.chown = lambda path, uid, gid: chowned.append((os.path.basename(path), uid, gid))
        self.addCleanup(setattr, cs.os, 'geteuid', real_geteuid)
        self.addCleanup(setattr, cs.os, 'chown', real_chown)
        self.assertEqual(self.run_tool('apply')[0], 0)
        self.assertEqual(sorted(n for n, *_ in chowned if '.bak-' in n), self.backups())
        self.assertEqual(len([n for n, *_ in chowned if n.endswith('.claude-settings.tmp')]), 1)
        self.assertEqual({(uid, gid) for _, uid, gid in chowned}, {(st.st_uid, st.st_gid)})

    def test_other_users_file_is_refused_when_not_root(self):
        # not root and not the owner (a group-writable file): the rename would hand the file to this user
        if os.name != 'posix':
            return
        self.write_json(self.settings, {'a': 1})
        real_geteuid = cs.os.geteuid
        cs.os.geteuid = lambda: os.stat(self.settings).st_uid + 1
        self.addCleanup(setattr, cs.os, 'geteuid', real_geteuid)
        code, _, err = self.run_tool('apply')
        self.assertEqual(code, 2)
        self.assertIn('another user', err)
        self.assertEqual(self.read_json(self.settings), {'a': 1})
        self.assertEqual(self.backups(), [])

    def test_missing_folder_is_refused(self):
        code, _, err = self.run_tool('apply', files=[self.path('nope/settings.json')])
        self.assertEqual(code, 2)
        self.assertIn('is missing', err)


class HookLists(Case):
    def test_hook_lists_merge_and_replace_only_our_old_entries(self):
        theirs = {'hooks': [{'type': 'command', 'command': 'their-hook'}]}
        ours_v1 = {'hooks': [{'type': 'command', 'command': 'our-hook'}]}
        ours_v2 = {'hooks': [{'type': 'command', 'command': 'our-hook', 'timeout': 5}]}
        self.write_json(self.settings, {'hooks': {'Stop': [theirs], 'PreToolUse': [theirs]}})
        for ours in (ours_v1, ours_v1, ours_v2):
            self.write_json(self.config, {'version': 1, 'settings': {'hooks': {'Stop': [ours]}}})
            self.assertEqual(self.run_tool('apply')[0], 0)
            self.assertEqual(self.run_tool('check')[0], 0)
        hooks = self.read_json(self.settings)['hooks']
        self.assertEqual(hooks, {'Stop': [theirs, ours_v2], 'PreToolUse': [theirs]})
        self.assertEqual(len(self.backups()), 2)        # the repeat run wrote nothing


class Check(Case):
    def test_drift_is_reported_and_nothing_written(self):
        self.write_json(self.settings, {'skillOverrides': {'loop': 'user-invocable-only'}})
        before = self.raw()
        code, out, _ = self.run_tool('check')
        self.assertEqual(code, 1)
        self.assertIn('not in step: skillOverrides.claude-approvals', out)
        self.assertIn('not in step: disableClaudeAiConnectors', out)
        self.assertNotIn('skillOverrides.loop', out)
        self.assertEqual(self.raw(), before)

    def test_missing_file_is_drift(self):
        self.assertEqual(self.run_tool('check')[0], 1)
        self.assertFalse(os.path.exists(self.settings))


class Config(Case):
    def bad(self, value, word):
        self.write_json(self.config, value)
        code, _, err = self.run_tool('apply')
        self.assertEqual(code, 2)
        self.assertIn(word, err)
        self.assertFalse(os.path.exists(self.settings))

    def test_bad_configs(self):
        self.bad({'version': 2, 'settings': WANTED}, 'version')
        self.bad({'version': 1, 'settings': {}}, 'non-empty')
        self.bad({'version': 1, 'settngs': WANTED}, 'unknown keys')
        self.bad([1], 'not a JSON object')
        os.unlink(self.config)
        code, _, err = self.run_tool('apply')
        self.assertEqual(code, 2)
        self.assertIn('cannot read', err)

    def test_example_config_loads(self):
        self.assertTrue(cs.load_config(os.path.join(KIT, 'claude-settings.example.json')))
        self.assertTrue(cs.load_config(os.path.join(KIT, 'claude-settings.delegates.example.json')))


class Command(Case):
    def test_usage(self):
        for argv in ([], ['apply'], ['nope', '--config', 'x'], ['apply', '--config']):
            self.assertEqual(cs.main(argv, io.StringIO(), io.StringIO()), 2, argv)
        self.assertEqual(cs.main(['--help'], io.StringIO(), io.StringIO()), 0)

    def test_default_file(self):
        env = dict(os.environ, CLAUDE_CONFIG_DIR=self.dir)
        result = subprocess.run([sys.executable, '-I', '-B', TOOL, 'apply', '--config', self.config],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_json(self.settings), WANTED)


if __name__ == '__main__':
    unittest.main()
