"""The managed /etc/codex/requirements.toml contract with the real, pinned Codex CLI.

Runs only as root on a throw-away GitHub Actions runner (fork-tests.yml's kit_root_tests job, which installs the
pinned Codex CLI 0.172.0) against a local 127.0.0.1 fake Responses API (zero real Codex API usage). Elsewhere it
skips: it writes /etc/codex, /etc/agent-guards and Claude Code's managed settings, and refuses a host that has them.
"""
# How CI runs it (.github/scripts/fork-ci-tests.cjs, which records what it ran; fork-ci-result checks that):
# fork-ci: run as root with AGENT_GUARDS_CODEX_ROOT_TESTS=1
import http.server
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent))
from guards_fixture import BIN  # noqa: E402
from agent_guards import codex, wiring  # noqa: E402
from codex_fixture import Responses, rpc_hooks, trust_hooks_toml  # noqa: E402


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
        # The CLI CI installs (fork-tests.yml) must be one codex.TESTED_VERSIONS lists: the one list self-check uses.
        self.assertIn(ver.stdout.split()[-1], codex.TESTED_VERSIONS, ver.stdout)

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
