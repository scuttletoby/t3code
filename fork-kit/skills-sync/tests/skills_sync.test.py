"""skills-sync (fork-kit/skills-sync): link project skills into every provider's skill folder, run on a stand-in
home in a temporary folder (no real skill folder is read or written).

  python3 -I -B fork-kit/skills-sync/tests/skills_sync.test.py

The state question: a second run changes nothing; a run stopped half-way (a leftover temp link, no state file)
heals on the next run; existing state is respected: a real folder or file is never touched, a link someone else
made (into a worktree) is kept, a link this tool owns is repointed or removed when its skill moves or goes.
"""
import contextlib, io, json, os, shutil, sys, tempfile, unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(KIT, 'bin', 'skills-sync')


def load_tool():
    loader = SourceFileLoader('skills_sync', TOOL)
    module = module_from_spec(spec_from_loader('skills_sync', loader))
    loader.exec_module(module)
    return module


ss = load_tool()


def skill(folder, name, description='Use it for tests.', body=''):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, 'SKILL.md'), 'w', encoding='utf-8') as fh:
        fh.write(f'---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n{body}')


class SkillsSync(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='skills-sync-test-')
        self.addCleanup(shutil.rmtree, self.home)
        self.env = dict(os.environ)
        self.addCleanup(os.environ.clear)
        self.addCleanup(os.environ.update, self.env)
        os.environ['HOME'] = self.home
        for key in ('CLAUDE_CONFIG_DIR', 'XDG_STATE_HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME'):
            os.environ.pop(key, None)
        self.src = os.path.join(self.home, 'repo', 'Skills')
        for name in ('alpha', 'beta', 'handoff'):
            skill(os.path.join(self.src, name), name)
        skill(os.path.join(self.src, 'vendor-docs'), 'vendor-docs')
        os.makedirs(os.path.join(self.src, 'not-a-skill'))
        self.roots = {
            'claude': os.path.join(self.home, '.claude', 'skills'),
            'agents': os.path.join(self.home, '.agents', 'skills'),
            'antigravity': os.path.join(self.home, '.gemini', 'config', 'skills'),
        }
        self.write_config()

    def write_config(self, **extra):
        cfg = {'version': 1, 'sources': [{'dir': '~/repo/Skills', 'exclude': ['vendor-docs']}],
               'onlyFor': {'handoff': ['claude']}}
        cfg.update(extra)
        self.config = os.path.join(self.home, 'skills-sync.json')
        with open(self.config, 'w', encoding='utf-8') as fh:
            json.dump(cfg, fh)

    def tool(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = ss.main([*args, '--config', self.config] if args[0] != 'uninstall' else list(args))
        return rc, out.getvalue()

    def links(self, provider):
        root = self.roots[provider]
        return {e: os.readlink(os.path.join(root, e)) for e in sorted(os.listdir(root))
                if os.path.islink(os.path.join(root, e))}

    def test_fresh_home_then_rerun_changes_nothing(self):
        rc, out = self.tool('check')
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.tool('apply')[0], 0)
        alpha = os.path.join(self.src, 'alpha')
        self.assertEqual(self.links('claude'),
                         {'alpha': alpha, 'beta': os.path.join(self.src, 'beta'),
                          'handoff': os.path.join(self.src, 'handoff')})
        for provider in ('agents', 'antigravity'):  # onlyFor and exclude hold for the other providers
            self.assertEqual(sorted(self.links(provider)), ['alpha', 'beta'])
        state = os.path.join(self.home, '.local', 'state', 'skills-sync', 'links.json')
        before = os.stat(state).st_mtime_ns
        rc, out = self.tool('apply')
        self.assertIn('changed 0 link(s)', out)
        self.assertEqual(os.stat(state).st_mtime_ns, before)
        self.assertEqual(self.tool('check'), (0, 'in step\n'))

    def test_existing_and_half_done_state(self):
        claude = self.roots['claude']
        os.makedirs(claude)
        # someone else's link (a worktree) and a real folder with skill names: both kept as they are
        worktree = os.path.join(self.home, 'worktrees', 'wt', 'Skills', 'alpha')
        skill(worktree, 'alpha')
        os.symlink(worktree, os.path.join(claude, 'alpha'))
        skill(os.path.join(claude, 'beta'), 'beta', body='hand-made copy\n')
        # a link we own to a skill that is gone, a hand link into the source (adopted), a stopped run's temp link
        os.symlink(os.path.join(self.src, 'gone'), os.path.join(claude, 'gone'))
        os.symlink('../../repo/Skills/handoff', os.path.join(claude, 'handoff'))
        os.symlink(os.path.join(self.src, 'beta'), os.path.join(claude, '.beta.skills-sync-tmp-99'))
        with open(os.path.join(claude, 'notes.txt'), 'w') as fh:
            fh.write('never deleted')
        rc, out = self.tool('apply')
        self.assertEqual(rc, 0, out)
        self.assertEqual(os.readlink(os.path.join(claude, 'alpha')), worktree)
        self.assertIn('kept alpha', out)
        self.assertFalse(os.path.islink(os.path.join(claude, 'beta')))
        with open(os.path.join(claude, 'beta', 'SKILL.md'), encoding='utf-8') as fh:
            self.assertIn('hand-made copy', fh.read())
        self.assertFalse(os.path.lexists(os.path.join(claude, 'gone')))
        self.assertFalse(os.path.lexists(os.path.join(claude, '.beta.skills-sync-tmp-99')))
        self.assertTrue(os.path.isfile(os.path.join(claude, 'notes.txt')))
        self.assertEqual(self.links('claude'), {'alpha': worktree, 'handoff': os.path.join(self.src, 'handoff')})
        # the skill moves to another source: the owned link follows; the source leaves the config: links go
        moved = os.path.join(self.home, 'other', 'Skills')
        shutil.move(os.path.join(self.src, 'beta'), os.path.join(moved, 'beta'))
        self.write_config(sources=[{'dir': '~/other/Skills'}, {'dir': '~/repo/Skills', 'exclude': ['vendor-docs']}])
        self.tool('apply')
        self.assertEqual(self.links('agents')['beta'], os.path.join(moved, 'beta'))
        self.write_config(sources=[{'dir': '~/other/Skills'}])
        self.tool('apply')
        self.assertEqual(self.links('agents'), {'beta': os.path.join(moved, 'beta')})
        self.assertEqual(self.links('claude'), {'alpha': worktree})  # the foreign link still stays
        # what went wrong reaches the exit code (the timer unit's state): a missing source, a link it could not make
        self.write_config(sources=[{'dir': '~/other/Skills'}, {'dir': '~/gone/Skills'}])
        rc, out = self.tool('apply', '--quiet')
        self.assertEqual(rc, 1, out)
        self.assertIn('source missing, skipped', out)
        skill(os.path.join(moved, 'gamma'), 'gamma')
        self.write_config(sources=[{'dir': '~/other/Skills'}])
        os.chmod(self.roots['agents'], 0o555)
        self.addCleanup(os.chmod, self.roots['agents'], 0o755)
        rc, out = self.tool('apply', '--quiet')
        self.assertEqual(rc, 1, out)
        self.assertIn('make gamma failed', out)

    def test_skill_checks(self):
        skill(os.path.join(self.src, 'long'), 'long', description='x' * 1025)
        skill(os.path.join(self.src, 'Bad_Name'), 'Bad_Name')
        os.makedirs(os.path.join(self.src, 'bare'))
        with open(os.path.join(self.src, 'bare', 'SKILL.md'), 'w') as fh:
            fh.write('# no front matter\n')
        skill(os.path.join(self.src, 'big'), 'big', description='>\n  folded\n  text', body='y' * 25000)
        self.assertEqual(self.tool('apply')[0], 1)
        rc, out = self.tool('check')
        self.assertEqual(rc, 1)
        self.assertIn('skill long: ERROR description is 1025 characters', out)
        self.assertIn('skill Bad_Name: ERROR name "Bad_Name"', out)
        self.assertIn('skill bare: ERROR no front matter', out)
        self.assertNotIn('skill big: ERROR', out)
        rc, out = self.tool('apply')
        self.assertIn('skill big: warning SKILL.md is', out)
        rc, out = self.tool('list')
        self.assertIn('[antigravity]', out)
        self.assertRegex(out, r'alpha\s+link ok')


if __name__ == '__main__':
    unittest.main(verbosity=2)
