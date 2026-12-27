"""speed-hooks-user-install: the three speed hooks in one user's Claude Code settings (macOS, Windows), and on
macOS rule-guard's sharedDocker, in a temporary home: the entries are added beside the user's own hooks, a
second run changes nothing, and the entries run as Claude Code starts them (the program and its args, no shell).

  python3 -I -B fork-kit/agent-guards/tests/user-install.test.py
"""
import io, json, os, shutil, subprocess, sys, tempfile, unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common', 'tests'))
import guard_env  # noqa: E402,F401

TOOL = os.path.join(KIT, 'sbin', 'speed-hooks-user-install')
loader = SourceFileLoader('speed_hooks_user_install', TOOL)
tool = module_from_spec(spec_from_loader('speed_hooks_user_install', loader))
loader.exec_module(tool)

USER = {'model': 'opus', 'hooks': {'PreToolUse': [{'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'mine'}]}]}}


class UserInstall(unittest.TestCase):
    def test_install_twice_run_and_uninstall(self):
        home = tempfile.mkdtemp(prefix='speed-hooks-')
        self.addCleanup(shutil.rmtree, home, True)
        path = os.path.join(home, 'settings.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(USER, f)

        def run(install=True):
            self.assertEqual(tool.run([path], home, install, io.StringIO(), platform='darwin'), 0)
            with open(path, encoding='utf-8') as f:
                return f.read()

        first = run()
        settings = json.loads(first)
        self.assertEqual(settings['model'], 'opus')
        self.assertEqual(settings['hooks']['PreToolUse'][0], USER['hooks']['PreToolUse'][0])
        found = {os.path.basename(h['args'][5]): (event, e['matcher'], h) for event, es in settings['hooks'].items()
                 for e in es for h in e['hooks'] if 'args' in h}
        self.assertEqual({k: v[:2] for k, v in found.items()}, {
            'poll-loop-guard': ('PreToolUse', 'Bash'), 'read-size-guard': ('PreToolUse', 'Read'),
            'rule-guard': ('PreToolUse', 'Bash|Monitor'),
            'batch-nudge': ('PostToolUse', 'Read|Grep|Glob|LS|NotebookRead|Bash')})
        before = sorted(os.listdir(home))
        self.assertEqual(run(), first)
        self.assertEqual(sorted(os.listdir(home)), before)   # no second backup

        dest = os.path.join(home, *tool.HOME_DIR)
        with open(os.path.join(dest, 'lib', 'agent_guards', 'config.py'), 'a', encoding='utf-8') as f:
            f.write("\nMACHINE_PATH = '/no-such-fork-kit/machine.json'\n")   # not this machine's own settings

        def call(hook, tool_name, tool_input):
            h = found[hook][2]
            event = {'hook_event_name': found[hook][0], 'tool_name': tool_name, 'tool_input': tool_input}
            r = subprocess.run([h['command'], *h['args']], input=json.dumps(event).encode(), capture_output=True,
                               env=dict(os.environ, HOME=home), timeout=60)
            return r.returncode, (r.stdout + r.stderr).decode()

        big = os.path.join(home, 'big.txt')
        with open(big, 'w', encoding='utf-8') as f:
            f.write('x' * 30000)
        self.assertEqual(call('read-size-guard', 'Read', {'file_path': big})[0], 2)
        self.assertEqual(call('poll-loop-guard', 'Bash', {'command': 'while ! gh pr checks 1; do sleep 60; done'})[0], 2)
        self.assertEqual(call('poll-loop-guard', 'Bash', {'command': 'ls'}), (0, ''))
        self.assertEqual(call('batch-nudge', 'Read', {'file_path': big}), (0, ''))
        code, text = call('rule-guard', 'Bash', {'command': 'ssh mac docker desktop stop'})   # refused whoever works here
        self.assertEqual((code, 'stops Docker Desktop' in text), (2, True), text)
        for command in ('ls', 'docker rm -f mine', 'git stash # docker'):   # no other rule of rule-guard runs here
            self.assertEqual(call('rule-guard', 'Bash', {'command': command}), (0, ''))
        windows = tool.wanted(USER, dest, platform='win32')['hooks']['PreToolUse']
        self.assertEqual([e['matcher'] for e in windows], ['Bash', 'Bash', 'Read'])
        shutil.rmtree(dest)      # the files are gone: the call runs (exit 2 would refuse every Read)
        code, text = call('read-size-guard', 'Read', {'file_path': big})
        self.assertEqual(code, 1)
        self.assertIn('is missing: hook skipped', text)

        left = json.loads(run(install=False))
        self.assertEqual(left['hooks'], dict(USER['hooks'], PostToolUse=[]))


if __name__ == '__main__':
    unittest.main()
