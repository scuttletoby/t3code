"""agent-rules-sync (fork-kit/agent-rules-sync): one rules source into every provider's global instruction file, run
on a stand-in home in a temporary folder (no real instruction file is read or written).

  python3 -I -B fork-kit/agent-rules-sync/tests/agent_rules_sync.test.py

The state question: a second run changes nothing; a run stopped half-way (a leftover temp file, no state file)
heals on the next run; existing state is respected: hand-written text outside the block stays, a block edited by
hand is kept and reported, an empty or unreachable source never wipes a file.
"""
import contextlib, io, json, os, shutil, stat, sys, tempfile, unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(KIT, 'bin', 'agent-rules-sync')


def load_tool():
    loader = SourceFileLoader('agent_rules_sync', TOOL)
    module = module_from_spec(spec_from_loader('agent_rules_sync', loader))
    loader.exec_module(module)
    return module


ars = load_tool()

SOURCE = """<!-- note for editors: left out -->
<!-- a longer note
     for editors, also left out -->
## Root causes only
Fix the root cause.

<!-- only machines=server -->
## Server capacity
Check capacity first.
<!-- /only -->

<!-- only providers=claude -->
## Claude picks
Name model and effort.
<!-- /only -->
"""


class AgentRulesSync(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='agent-rules-sync-test-')
        self.addCleanup(shutil.rmtree, self.home)
        env = dict(os.environ)
        self.addCleanup(os.environ.update, env)
        self.addCleanup(os.environ.clear)
        os.environ['HOME'] = self.home
        for key in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_STATE_HOME', 'XDG_CONFIG_HOME'):
            os.environ.pop(key, None)
        self.source = os.path.join(self.home, 'ops', 'agent-rules.md')
        self.write(self.source, SOURCE)
        self.files = {p: os.path.join(self.home, *rel) for p, rel in
                      (('claude', ('.claude', 'CLAUDE.md')), ('codex', ('.codex', 'AGENTS.md')),
                       ('gemini', ('.gemini', 'GEMINI.md')))}
        self.config('server')

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8', newline='') as fh:
            fh.write(text)

    def read(self, path):
        with open(path, encoding='utf-8', newline='') as fh:
            return fh.read()

    def config(self, machine, **extra):
        cfg = {'version': 1, 'machine': machine, 'source': {'file': '~/ops/agent-rules.md', 'label': 'ops rules'}}
        cfg.update(extra)
        self.cfg_path = os.path.join(self.home, 'agent-rules-sync.json')
        self.write(self.cfg_path, json.dumps(cfg))

    def main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ars.main([*args, '--config', self.cfg_path])
        return rc, out.getvalue() + err.getvalue()

    def test_fresh_home_then_second_run_changes_nothing(self):
        rc, out = self.main('apply')
        self.assertEqual(rc, 0, out)
        self.assertIn('changed 3 file(s)', out)
        claude, codex = self.read(self.files['claude']), self.read(self.files['codex'])
        for text in (claude, codex, self.read(self.files['gemini'])):
            self.assertTrue(text.startswith(ars.BEGIN), text)
            self.assertIn('Fix the root cause.', text)
            self.assertIn('Check capacity first.', text)  # the machine part, on this machine
            self.assertNotIn('for editors', text)
            self.assertNotIn('only', text.replace('Root causes only', ''))
        self.assertIn('Name model and effort.', claude)
        self.assertNotIn('Name model and effort.', codex)  # a provider part only in that provider's file
        mtimes = {p: os.stat(f).st_mtime_ns for p, f in self.files.items()}
        state = os.path.join(self.home, '.local', 'state', 'agent-rules-sync', 'state.json')
        state_mtime = os.stat(state).st_mtime_ns
        self.assertEqual(self.main('apply')[0], 0)
        self.assertEqual(self.main('check'), (0, 'in step\n'))
        self.assertEqual(mtimes, {p: os.stat(f).st_mtime_ns for p, f in self.files.items()})
        self.assertEqual(state_mtime, os.stat(state).st_mtime_ns)
        # another machine does not get the server part
        self.config('laptop')
        self.assertEqual(self.main('check')[0], 1)
        self.main('apply')
        self.assertNotIn('Check capacity first.', self.read(self.files['codex']))

    def test_existing_hand_written_and_half_done_state(self):
        hand = '# My own notes\r\nKeep this.\r\n'
        self.write(self.files['claude'], hand)
        os.chmod(self.files['claude'], 0o600)
        self.write(self.files['codex'], '')  # an empty file is filled
        real_gemini = os.path.join(self.home, 'shared', 'GEMINI.md')  # a link stays a link; its target is written
        self.write(real_gemini, '')
        os.makedirs(os.path.dirname(self.files['gemini']))
        os.symlink(real_gemini, self.files['gemini'])
        self.assertEqual(self.main('apply')[0], 0)
        claude = self.read(self.files['claude'])
        self.assertTrue(claude.startswith(ars.BEGIN))
        self.assertTrue(claude.endswith(hand), claude)  # hand text kept below the block, its CRLF too
        self.assertIn('Fix the root cause.\r\n', claude)
        self.assertEqual(stat.S_IMODE(os.stat(self.files['claude']).st_mode), 0o600)
        self.assertTrue(os.path.islink(self.files['gemini']))
        self.assertIn('Fix the root cause.', self.read(real_gemini))
        backups = os.listdir(os.path.join(self.home, '.local', 'state', 'agent-rules-sync', 'backups'))
        self.assertEqual(len(backups), 1)  # only the file that had text

        # edits outside the block stay when the source changes
        self.write(self.files['codex'], self.read(self.files['codex']) + '\nmine below\n')
        self.write(self.source, SOURCE.replace('Fix the root cause.', 'Fix the root cause, always.'))
        self.assertEqual(self.main('apply')[0], 0)
        codex = self.read(self.files['codex'])
        self.assertIn('Fix the root cause, always.', codex)
        self.assertTrue(codex.endswith('\nmine below\n'))

        # a block edited by hand is kept and reported until --force
        edited = self.read(self.files['codex']).replace('always.', 'always (hand edit).')
        self.write(self.files['codex'], edited)
        self.write(self.source, SOURCE)
        rc, out = self.main('apply')
        self.assertEqual(rc, 1)
        self.assertIn('edited by hand', out)
        self.assertEqual(self.read(self.files['codex']), edited)
        self.assertEqual(self.main('check')[0], 1)
        self.assertEqual(self.main('apply', '--force')[0], 0)
        self.assertNotIn('hand edit', self.read(self.files['codex']))

        # stopped half-way: a leftover temp file and no state file; the next run heals and writes nothing new
        sdir = os.path.join(self.home, '.local', 'state', 'agent-rules-sync')
        os.unlink(os.path.join(sdir, 'state.json'))
        leftover = os.path.join(self.home, '.claude', '.CLAUDE.md.x1.agent-rules-sync-tmp-999999')
        self.write(leftover, 'partial')
        before = self.read(self.files['claude'])
        self.assertEqual(self.main('apply'), (0, 'changed 0 file(s); 0 problem(s)\n'))
        self.assertFalse(os.path.exists(leftover))
        self.assertEqual(before, self.read(self.files['claude']))
        self.assertTrue(os.path.isfile(os.path.join(sdir, 'state.json')))

        # two providers' files linked to one file: reported, not fought over
        os.unlink(self.files['gemini'])
        os.symlink(self.files['codex'], self.files['gemini'])
        rc, out = self.main('apply')
        self.assertEqual(rc, 1)
        self.assertIn("the same file as codex's", out)
        self.assertEqual(self.main('apply')[0], 1)  # and stays reported, the file unchanged
        os.unlink(self.files['gemini'])

        # broken markers: kept, reported
        self.write(self.files['codex'], f'{ars.BEGIN} x -->\nno end\n')
        rc, out = self.main('apply')
        self.assertEqual(rc, 1)
        self.assertIn('markers are broken', out)

    def test_bad_source_never_wipes_and_github_cache(self):
        self.main('apply')
        before = self.read(self.files['claude'])
        self.write(self.source, '<!-- only machines=elsewhere -->\nx\n<!-- /only -->\n')  # empty for this machine
        self.assertEqual(self.main('apply')[0], 2)
        os.unlink(self.source)
        self.assertEqual(self.main('apply')[0], 2)
        self.assertEqual(before, self.read(self.files['claude']))
        self.write(self.source, '<!-- only machines=server -->\nnever closed\n')
        rc, out = self.main('apply')
        self.assertEqual(rc, 2)
        self.assertIn('never closed', out)
        self.write(self.source, f'rules\n{ars.END}\n')  # a marker in the source would break the files next run
        self.assertEqual(self.main('apply')[0], 2)
        self.assertEqual(before, self.read(self.files['claude']))

        # github source: fetched with gh, the last good copy is used when gh fails
        gh = os.path.join(self.home, 'fake-gh')
        answer = os.path.join(self.home, 'gh-answer.md')
        self.write(gh, f'#!/bin/sh\n[ -f "{answer}" ] || {{ echo "HTTP 404" >&2; exit 1; }}\ncat "{answer}"\n')
        os.chmod(gh, 0o755)
        os.environ['AGENT_RULES_SYNC_GH'] = gh
        self.config('server', source={'github': {'repo': 'o/r', 'path': 'agent-rules.md'}, 'label': 'ops rules'})
        rc, out = self.main('apply')
        self.assertEqual(rc, 2)  # no copy yet and no fetch: nothing written
        self.assertIn('no copy of the source yet', out)
        self.write(answer, SOURCE.replace('Fix the root cause.', 'From GitHub.'))
        self.assertEqual(self.main('apply')[0], 0)
        self.assertIn('From GitHub.', self.read(self.files['gemini']))
        self.write(answer, SOURCE.replace('Fix the root cause.', 'From GitHub, changed.'))  # every later fetch lands
        self.assertEqual(self.main('apply')[0], 0)
        self.assertIn('From GitHub, changed.', self.read(self.files['gemini']))
        os.unlink(answer)
        rc, out = self.main('apply')
        self.assertEqual(rc, 1, out)  # an unreachable GitHub fails the run (the timer shows it) ...
        self.assertIn('using the cached copy', out)
        self.assertIn('From GitHub, changed.', self.read(self.files['gemini']))  # ... and the last copy stays
        self.assertEqual(self.main('check')[0], 1)

    def test_one_provider_empty_and_odd_sources(self):
        # a provider whose rules are empty is reported; the others are written and their state saved
        self.write(self.source, '<!-- only providers=claude -->\nClaude only.\n<!-- /only -->\n')
        rc, out = self.main('apply')
        self.assertEqual(rc, 1, out)
        self.assertIn('the rules for codex on this machine are empty', out)
        self.assertIn('Claude only.', self.read(self.files['claude']))
        self.assertFalse(os.path.exists(self.files['codex']))
        text = self.read(self.files['claude'])
        self.write(self.files['claude'], text.replace('Claude only.', 'Edited by hand.'))
        rc, out = self.main('apply')
        self.assertIn('edited by hand', out)  # known from the saved state, so kept
        self.assertIn('Edited by hand.', self.read(self.files['claude']))

        # relative paths in the config are read from the config's folder, wherever the tool runs
        self.config('server', source={'file': 'ops/agent-rules.md', 'label': 'ops rules'},
                    targets={'claude': ['rel/CLAUDE.md'], 'codex': [], 'gemini': []})
        self.write(self.source, SOURCE)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(tempfile.gettempdir())
        self.assertEqual(self.main('apply')[0], 0)
        self.assertIn('Fix the root cause.', self.read(os.path.join(self.home, 'rel', 'CLAUDE.md')))

        names = {'claude', 'codex', 'gemini'}
        with self.assertRaises(ars.Refused):
            ars.render('<!-- only -->\nx\n<!-- /only -->\n', 'server', 'claude', names)
        # a provider name this machine does not know: reported (exit 1), the rest still written
        self.write(self.source, SOURCE + '<!-- only providers=cladue -->\nTypo part.\n<!-- /only -->\n')
        rc, out = self.main('apply')
        self.assertEqual(rc, 1, out)
        self.assertIn('providers=cladue is no provider of this machine', out)
        self.write(self.source, SOURCE)
        fenced = ('\ufeffTop  \nnext\n\n\n```\na\n\n\nb\n<!-- kept in code -->\n<!-- /only -->\n```\n')
        self.assertEqual(ars.render(fenced, 'server', 'claude', names),
                         'Top  \nnext\n\n```\na\n\n\nb\n<!-- kept in code -->\n<!-- /only -->\n```')

    def test_install_writes_units_once(self):
        calls = os.path.join(self.home, 'calls')
        fake = os.path.join(self.home, 'fake-systemctl')
        self.write(fake, f'#!/bin/sh\necho "$@" >> "{calls}"\n')
        os.chmod(fake, 0o755)
        os.environ['AGENT_RULES_SYNC_SYSTEMCTL'] = fake
        rc, out = self.main('install', '--every', '30m')
        self.assertEqual(rc, 0, out)
        units = os.path.join(self.home, '.config', 'systemd', 'user')
        service = self.read(os.path.join(units, 'agent-rules-sync.service'))
        self.assertIn('"apply" "--quiet" "--config"', service)
        self.assertIn('OnUnitActiveSec=1800s', self.read(os.path.join(units, 'agent-rules-sync.timer')))
        self.assertIn(f'PathChanged={self.source}', self.read(os.path.join(units, 'agent-rules-sync.path')))
        self.assertTrue(os.access(os.path.join(self.home, '.local', 'share', 'agent-rules-sync',
                                               'agent-rules-sync'), os.X_OK))
        self.assertIn('Fix the root cause.', self.read(self.files['claude']))  # first run done by install
        self.assertIn('enable --now agent-rules-sync.timer agent-rules-sync.path', self.read(calls))
        plist = ars.job(ars.load_config(self.cfg_path), 'darwin', self.home, ['python3'], 3600, '/usr/bin')[0]
        self.assertIn('<key>WatchPaths</key>', next(iter(plist.values())))
        _, start, _ = ars.job(ars.load_config(self.cfg_path), 'win32', self.home, ['python3', 'x'], 3600, '')
        self.assertIn('Register-ScheduledTask', start[0][-1])
        self.assertIn('-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries', start[0][-1])


if __name__ == '__main__':
    unittest.main()
