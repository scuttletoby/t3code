"""provider-parity (fork-kit/provider-parity): no fork-kit tool guides or guards only Claude agents unless it is
listed with a reason; runs on this checkout, then on a stand-in checkout in a temporary folder.

  python3 -I -B fork-kit/provider-parity/tests/provider_parity.test.py
"""
import contextlib, io, json, os, shutil, tempfile, unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
loader = SourceFileLoader('provider_parity', os.path.join(HERE, 'provider-parity'))
pp = module_from_spec(spec_from_loader('provider_parity', loader))
loader.exec_module(pp)


class ProviderParity(unittest.TestCase):
    def test_this_checkout_has_no_new_claude_only_tool(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = pp.main([])
        self.assertEqual(rc, 0, out.getvalue())

    def test_flags_new_and_stale(self):
        root = tempfile.mkdtemp(prefix='provider-parity-test-')
        self.addCleanup(shutil.rmtree, root)

        def kit(name, files):
            for rel, text in files.items():
                path = os.path.join(root, 'fork-kit', name, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'w', encoding='utf-8') as fh:
                    fh.write(text)

        kit('new-hook', {'README.md': 'A PreToolUse hook in ~/.claude/settings.json\n',
                         'tests/x.test.py': 'codex\n'})  # tests do not count
        kit('every-provider', {'install': 'writes ~/.claude/CLAUDE.md, ~/.codex/AGENTS.md and ~/.gemini/GEMINI.md\n'})
        kit('fixed-now', {'README.md': 'a hook for Claude Code and Codex: PreToolUse\n'})
        kit('plain', {'README.md': 'no agent here\n'})
        problems = pp.check(root, {'fixed-now': 'old reason', 'removed': 'old reason'})
        self.assertEqual([p.split(':')[0] for p in problems],
                         ['fork-kit/fixed-now', 'fork-kit/new-hook', 'fork-kit/removed'])
        self.assertIn('new-hook/README.md:1', problems[1])
        self.assertEqual(pp.check(root, {'new-hook': 'Claude login only'}), [])


if __name__ == '__main__':
    unittest.main()
