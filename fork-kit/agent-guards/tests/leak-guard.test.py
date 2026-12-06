#!/usr/bin/env python3
"""Tests of fork-kit/agent-guards/bin/leak-guard (refuse a post or a push that holds a private pattern, #892),
bin/leak-scan (report old GitHub text that does) and lib/agent_guards/leak.py (the pattern file).

Every pattern here is made up (FAKE_NAME, FAKE_HOST); no test reads the machine's own pattern file. Each refusal
and report is also checked for never holding the pattern or the text it matched. No root, no network: git runs on
temporary repos with a bare remote, leak-scan on a stand-in gh."""
import contextlib, io, json, os, shutil, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402
from agent_guards import leak  # noqa: E402

FAKE_NAME, FAKE_HOST = 'Alex Example', 'box-17.lan'
FAKE_PLACE = 'alexbox'   # a made-up private folder name (line 6)
PATTERNS = (f"# made-up patterns for the tests\n\n{FAKE_NAME}\nre:box-\\d+\\.lan\nre:fake-user@example\\.org\n"
            f"{FAKE_PLACE}\n")
SECRETS = (FAKE_NAME, FAKE_NAME.lower(), FAKE_HOST, 'box-', 'fake-user', FAKE_PLACE)
GIT_ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 'Agent',
           'GIT_AUTHOR_EMAIL': 'agent@example.com', 'GIT_COMMITTER_NAME': 'Agent',
           'GIT_COMMITTER_EMAIL': 'agent@example.com'}


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='leak-guard-test-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.pfile = self.write('private/leak-patterns', PATTERNS)
        self.machine = fx.machine_file(self.dir, {'leakGuard': {'patternsFile': self.pfile}})
        self.g = fx.load_hook('leak-guard', self.machine)
        self.env = dict(os.environ, **GIT_ENV)
        os.environ.update(GIT_ENV)   # the guard's own git calls (in this process) read no user config either

    def write(self, name, text):
        p = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as f:
            f.write(text)
        return p

    def decide(self, cmd, cwd=None):
        return self.g.decide(cmd, cwd or self.dir, leak.load(self.pfile))

    def assertQuiet(self, text):
        for s in SECRETS:
            self.assertNotIn(s, text or '')

    def refused(self, *cmds, cwd=None, says='matches line'):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                why = self.decide(cmd, cwd)
                self.assertIsNotNone(why, cmd)
                self.assertIn(says, why)
                self.assertQuiet(why)

    def passes(self, *cmds, cwd=None):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd, cwd), cmd)


class PostTest(Case):
    def setUp(self):
        super().setUp()
        self.write('body.md', f'Thanks to {FAKE_NAME}.\n')
        self.write('clean.md', 'Nothing personal here.\n')

    def test_a_post_that_holds_a_pattern_is_refused(self):
        """Is the pattern found wherever the text of a post is: the command, a heredoc, a named file, any case,
        url-encoded?"""
        self.write('msg.txt', f'Fix the build on {FAKE_HOST}\n')
        self.refused(f"gh issue comment 1 -R o/r --body 'hi {FAKE_NAME}'",
                     f"gh pr create --title x --body 'runs on {FAKE_HOST.upper()}'",
                     f"cat <<'E' | gh issue create -R o/r -F -\nby {FAKE_NAME.lower()}\nE",
                     'gh pr create --body-file body.md', 'gh pr edit 3 --body-file=body.md',
                     'gh api repos/o/r/issues -F body=@body.md', 'gh issue create --title t -F - < body.md',
                     'git commit -F msg.txt', f"git commit -qm 'by {FAKE_NAME}'", f"git tag -m '{FAKE_HOST}' v1",
                     f"timeout 30 gh api repos/o/r/issues -f body='{FAKE_NAME}'",
                     f"curl -d '{FAKE_NAME}' https://api.github.com/repos/o/r/issues",
                     "gh api repos/o/r/issues -f body='Alex%20Example'",
                     "curl -d 'body=Alex%20Example' https://api.github.com/repos/o/r/issues")
        self.passes("gh pr create --title x --body 'nothing personal'", 'gh pr create --body-file clean.md',
                    'git commit -F clean.md', "git commit -m 'fix the build'")

    def test_a_post_is_read_wherever_the_shell_runs_it(self):
        """Is a post read behind a wrapper and its options (env, sudo, timeout, nice, xargs, stdbuf, a shell's -c,
        eval), after a shell keyword, inside a substitution, and when ssh, find -exec or wsl runs it?"""
        body = f"--body '{FAKE_NAME}'"
        self.refused(f'env -u GH_TOKEN gh pr comment 1 {body}', f'sudo -u bob gh pr comment 1 {body}',
                     f'env -u GH_TOKEN -u GITHUB_TOKEN GH_REPO=o/r gh pr comment 1 {body}',
                     f'env -i -C /tmp gh pr comment 1 {body}', f'sudo -E -u bob -- gh pr comment 1 {body}',
                     f'timeout -k 5 30 gh pr comment 1 {body}', f'timeout --signal=KILL 2m gh pr comment 1 {body}',
                     f'nice -n 5 gh pr comment 1 {body}', f'nice -5 gh pr comment 1 {body}',
                     f'echo 1 | xargs -I X gh pr comment X {body}', f'stdbuf -o L gh pr comment 1 {body}',
                     f'/usr/bin/env -u GH_TOKEN /usr/bin/gh pr comment 1 {body}',
                     f'env -u GH_TOKEN git commit -m "by {FAKE_NAME}"', f'sudo -u bob git -C . tag -m "{FAKE_HOST}" v1',
                     f'''bash -c "gh pr comment 1 --body '{FAKE_NAME}'"''',
                     f'''sh -ec "gh pr comment 1 --body '{FAKE_NAME}'"''',
                     f'''eval "gh pr comment 1 --body '{FAKE_NAME}'"''',
                     f"env -S 'gh pr comment 1' --body '{FAKE_NAME}'",
                     f"if gh pr comment 1 {body}; then echo ok; fi",
                     'if ! gh pr comment 1 --body-file body.md; then echo failed; fi',
                     'until gh pr comment 1 --body-file body.md; do sleep 1; done',
                     'while ! gh pr comment 1 -F body.md; do sleep 1; done',
                     'for f in 1 2; do gh pr comment $f --body-file body.md; done',
                     '{ gh pr comment 1 -F body.md; }',
                     f'echo "$(gh pr comment 1 {body})"', f"url=`gh pr create --title t {body}`",
                     'url="$(gh pr create --title t --body-file body.md)"',
                     f'ssh otherbox gh pr comment 1 {body}', f'ssh -p 22 -o BatchMode=yes otherbox gh pr comment 1 {body}',
                     f'find . -maxdepth 0 -exec gh pr comment 1 {body} \\;', f'wsl.exe -e gh pr comment 1 {body}',
                     f'wsl -- gh pr comment 1 {body}')
        self.passes('env -u GH_TOKEN gh pr comment 1 --body ok', 'sudo -u bob gh pr view 1',
                    'if gh pr comment 1 --body-file clean.md; then echo ok; fi', 'echo "$(gh pr view 1)"',
                    'url="$(gh pr create --title t --body-file clean.md)"', 'if ! ls; then echo none; fi',
                    'ssh otherbox ls -la', 'find . -name "*.md" -exec grep -l x {} +', 'wsl.exe -e ls')

    def test_a_body_file_is_read_however_it_is_named(self):
        """Is a body or message file read on a continued line, in `$(cat f)` or backquotes, piped in, after a
        `<<<` or `$((1<<2))` that starts no heredoc, and in the folder of `git -C` or `cd`; and is only its text
        read, not its path?"""
        self.refused('gh pr create --title t \\\n  --body-file body.md', 'gh pr comment 1 --body "$(cat body.md)"',
                     'gh pr comment 1 --body "`cat body.md`"', 'cat body.md | gh pr comment 1 --body-file -',
                     'cat body.md | tee /dev/null | gh pr comment 1 -F -',
                     'env -u GH_TOKEN gh pr create -t t \\\n  -F body.md',
                     'grep x <<< hello\ngh pr comment 1 --body-file body.md',
                     'echo $((1<<2))\ngh pr comment 1 --body-file body.md',
                     "echo '<<E'\ngh pr comment 1 --body-file body.md",
                     f"gh pr comment 1 -F - <<'E'\nby {FAKE_NAME}\nE\nls")
        self.passes('gh pr create --title t \\\n  --body-file clean.md', 'cat clean.md | gh pr comment 1 --body-file -',
                    'gh pr comment 1 --body "$(cat clean.md)"')
        self.write('sub/msg.txt', f'Fix it on {FAKE_HOST}\n')
        self.write('msg.txt', 'clean\n')
        self.refused('git -C sub commit -F msg.txt', 'cd sub && git commit -F msg.txt')
        self.passes('git commit -F msg.txt')
        folder = os.path.join(self.dir, f'{FAKE_PLACE}-x')
        self.write(f'{FAKE_PLACE}-x/clean.md', 'Nothing personal here.\n')
        self.write(f'{FAKE_PLACE}-x/body.md', f'by {FAKE_NAME}\n')
        self.passes('gh pr comment 1 --body-file clean.md', 'git commit -F clean.md', cwd=folder)
        self.passes(f'gh pr comment 1 --body-file {folder}/clean.md')
        self.refused('gh pr comment 1 --body-file body.md', cwd=folder)

    def test_a_body_file_the_guard_cannot_read_first_is_refused(self):
        """Is a post refused when its body file cannot be read first: a folder or name from a variable, after
        `popd`, missing, or written by the same command; and read when the same command writes it from text the
        guard sees?"""
        self.write('sub/body.md', f'by {FAKE_NAME}\n')
        self.refused('pushd sub && gh pr comment 1 --body-file body.md')   # pushd DIR is known: read there
        self.refused('Q=sub; cd "$Q" && gh pr comment 1 --body-file body.md',
                     'pushd sub >/dev/null; popd; gh pr comment 1 -F body.md',
                     'gh pr comment 1 --body-file "$Q/body.md"', 'gh pr comment 1 --body-file ~/$Q.md',
                     'for f in body.md; do gh pr comment 1 --body-file $f; done',
                     'cp body.md new.md && gh pr comment 1 --body-file new.md',
                     'cp body.md clean.md && gh pr comment 1 --body-file clean.md',
                     'curl -s -o clean.md https://example.org/x && gh pr comment 1 -F clean.md',
                     "sed -i 's/x/y/' clean.md; gh pr comment 1 -F clean.md",
                     'gh pr comment 1 --body-file missing.md', 'git commit -F missing.txt',
                     'gh api repos/o/r/issues -F body=@missing.md', says='cannot read')
        self.refused('Q=sub; cd "$Q" && git push', says='is not known')
        self.passes("cat > n.md <<'EOF'\nok\nEOF\ngh pr comment 1 --body-file n.md",
                    'echo ok > n.md && gh pr comment 1 -F n.md', 'printf "ok\\n" | tee n.md | gh pr comment 1 -F -',
                    'cp body.md new.md && gh pr comment 1 --body-file clean.md')
        self.refused(f"cat > n.md <<'EOF'\n{FAKE_NAME}\nEOF\ngh pr comment 1 --body-file n.md",
                     'echo ok >> body.md && gh pr comment 1 -F body.md')

    def test_text_that_is_not_posted_passes(self):
        """Does the guard leave alone what is not posted: commands that post nothing (read-only gh, output
        redirects, `tee` targets), words that only contain a pattern, comments, the folder words of `cd`, `git -C`,
        `--git-dir`/`--work-tree` and `git add` paths; while the same text in a post is still read?"""
        os.makedirs(os.path.join(self.dir, FAKE_NAME))
        place = f'/srv/{FAKE_PLACE}'
        self.write('out.txt', f'{FAKE_NAME}\n')
        self.write(f'{FAKE_PLACE}/msg', 'fix\n')
        self.write(f'{FAKE_PLACE}/bad', f'by {FAKE_NAME}\n')
        self.passes(f'echo {FAKE_NAME}', f"grep -r '{FAKE_HOST}' .", f'cat > note.md <<E\n{FAKE_NAME}\nE',
                    'gh pr create --body "Alexander Examples"',          # a longer word is another word
                    f'git status  # {FAKE_NAME}',                        # a comment
                    f"cd '{FAKE_NAME}' && gh pr view 1", f"git -C '{FAKE_NAME}' commit -m 'fix'",
                    f"curl -d '{FAKE_NAME}' https://example.org/x",      # not GitHub
                    f"gh pr view 3 --json body | grep -c '{FAKE_NAME}'", f"grep -rn '{FAKE_NAME}' ~/notes; gh pr list",
                    'gh run view 1 --log > out.txt', f'gh pr view 1 --json body > {place}/b.json',
                    'gh pr diff 1 > out.txt', f'gh api repos/o/r/pulls/1 > {place}/p.json',
                    f'gh api -X GET repos/o/r/issues -f q={FAKE_PLACE}', 'gh pr checks 1 --watch',
                    f'env -u GH_TOKEN gh search issues "{FAKE_NAME}"', 'gh run download 1 -D out',
                    f'gh pr comment 1 --body ok > {place}/log.txt',
                    f'cd {place}/work && gh pr comment 1 --body ok', f"git -C {place}/r commit -m 'fix'",
                    f'gh pr comment 1 --body ok 2>&1 | tee {place}/c.log',
                    f'gh pr comment 1 --body ok | tee -a {place}/c.log >/dev/null',
                    f'git add {place}/x/f && git commit -m fix', f'git --git-dir={place}/r/.git commit -m fix',
                    f'git --git-dir {place}/r/.git commit -m fix', f'git --work-tree={place}/r commit -m fix',
                    f'git commit -m "$(cat {FAKE_PLACE}/msg)"')
        self.refused(f'gh api -X PATCH repos/o/r/issues/1 -f title=x -f body="{FAKE_NAME}"',
                     'gh api repos/o/r/issues --input body.md', f"gh issue comment 1 -b '{FAKE_NAME}' | grep x",
                     f"cd {place}/work && gh pr comment 1 --body 'log: {place}/work/out.log'",
                     f"git -C {place}/r commit -m 'see {place}/r/notes'",
                     f'git commit -m "$(cat {FAKE_PLACE}/bad)"',
                     f"gh pr comment 1 --body 'log: {place}/c.log' | tee {place}/c.log")

    def test_only_listed_repos_are_checked_when_there_is_a_list(self):
        """With leakGuard.repos, are only posts to those repos checked, by -R, GH_REPO, the API path or an item's
        URL (a post whose repo is not known is checked), and does a URL inside the text name no target?"""
        self.g.SETTINGS['repos'] = ['o/public', 'pub-org/*']
        body = f"--body '{FAKE_NAME}'"
        self.refused(f'gh pr comment 1 -R o/public {body}', f'gh pr comment 1 --repo pub-org/x {body}',
                     f'GH_REPO=o/public gh pr comment 1 {body}', f'gh api repos/o/public/issues -f body={FAKE_PLACE}',
                     f'gh pr comment 1 {body}',   # no remote here: not known, checked
                     'gh gist create body.md')
        self.passes(f'gh pr comment 1 -R o/private {body}', f'gh api repos/o/private/issues -f body={FAKE_PLACE}',
                    f'gh pr comment 1 -R https://github.com/o/private {body}')
        priv = os.path.join(self.dir, 'priv')
        for args in (['init', '-q', priv], ['-C', priv, 'remote', 'add', 'origin', 'git@github.com:o/private.git']):
            subprocess.run(['git', *args], env=self.env, check=True, capture_output=True)
        self.refused(f'gh pr comment https://github.com/o/public/pull/1 {body}',
                     f'gh issue comment https://github.com/o/public/issues/2 -b "{FAKE_NAME}"',
                     f'gh pr review github.com/o/public/pull/3 --approve {body}', cwd=priv)
        self.passes(f'gh pr comment 1 {body}', f'gh pr comment https://github.com/o/private/pull/1 {body}',
                    f"gh pr comment 1 --body 'see https://github.com/o/public/pull/1, {FAKE_NAME}'", cwd=priv)

    def test_a_post_is_judged_by_where_gh_sends_it(self):
        """Bug (code, state): a private repo's name posted to that private repo was refused, and agents routed around
        it with `gh api repos/{owner}/{repo}/...`. Does a post to a private repo pass and the same text into a
        public one stay refused, with the placeholders filled as gh fills them (GH_REPO, else the folder's remotes),
        every repo a post names counting, and a target that is not known refused?"""
        from unittest import mock
        self.g.SETTINGS['repos'] = ['o/public']
        priv, pub = os.path.join(self.dir, 'priv'), os.path.join(self.dir, 'pub')
        for d, url in ((priv, 'git@github.com:o/private.git'), (pub, 'https://github.com/o/public.git')):
            for args in (['init', '-q', d], ['-C', d, 'remote', 'add', 'origin', url]):
                subprocess.run(['git', *args], env=self.env, check=True, capture_output=True)
        body, api = f"-b '{FAKE_PLACE}'", f"-f body='{FAKE_PLACE}'"
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('GH_REPO', None)
            self.passes(f'gh issue comment 1 -R o/private {body}', f'gh issue comment 1 {body}',
                        f'gh api repos/{{owner}}/{{repo}}/issues/1/comments {api}',
                        f'gh api -X POST repos/{{owner}}/private/issues {api}',
                        f'GH_REPO=o/private gh api repos/{{owner}}/{{repo}}/issues {api}', cwd=priv)
            self.passes(f'GH_REPO=o/private gh api repos/{{owner}}/{{repo}}/issues {api}',
                        f'gh issue comment 1 --repo github.com/o/private {body}', cwd=pub)
            self.refused(f'gh issue comment 1 -R o/public {body}',   # private text into the public repo
                         f'GH_REPO=o/public gh api repos/{{owner}}/{{repo}}/issues {api}',
                         f'GH_REPO=o/private gh api repos/o/public/issues {api}',   # the endpoint wins, as in gh
                         f'gh pr comment https://github.com/o/public/pull/1 -R o/private {body}', cwd=priv)
            self.refused(f'gh api repos/{{owner}}/{{repo}}/issues/1/comments {api}', f'gh issue comment 1 {body}',
                         f'export GH_REPO=o/private; gh issue comment 1 {body}', cwd=pub)
            self.refused(f'gh api repos/{{owner}}/{{repo}}/issues {api}',   # no checkout here: not known
                         f"gh api graphql -f query='x {FAKE_PLACE}'",
                         f'cd "$X" && gh issue comment 1 {body}', f'gh issue comment 1 {body}')
            os.environ['GH_REPO'] = 'o/public'   # the agent's own environment: counts next to the remotes
            self.refused(f'gh api repos/{{owner}}/{{repo}}/issues {api}', cwd=priv)

    def test_with_no_list_every_repo_counts_as_public(self):
        """Empty leakGuard.repos (the default, an old machine file): is a post to any repo read, a private one too,
        and does the refusal tell the owner's fix without naming the repo?"""
        self.g.SETTINGS['repos'] = []
        self.refused(f"gh issue comment 1 -R o/private -b '{FAKE_PLACE}'",
                     f"gh api repos/o/private/issues -f body='{FAKE_PLACE}'")
        ev = {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'session_id': 't', 'cwd': self.dir,
              'tool_input': {'command': f"gh issue comment 1 -R o/{FAKE_PLACE} -b '{FAKE_PLACE}'"}}
        r = fx.run_hook('leak-guard', ev, self.machine)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn('leakGuard.repos', r.stderr)
        self.assertQuiet(r.stderr + r.stdout)
        os.makedirs(os.path.join(self.dir, 'listed'))
        os.chmod(os.path.join(self.dir, 'listed'), 0o755)   # a machine file's folder others can write is refused
        listed = fx.machine_file(os.path.join(self.dir, 'listed'),
                                 {'leakGuard': {'patternsFile': self.pfile, 'repos': ['o/*']}})
        r = fx.run_hook('leak-guard', ev, listed)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertNotIn('leakGuard.repos', r.stderr)

    def test_the_check_cases_use_a_repo_the_guard_checks(self):
        """Does each `agent-guards check` leak case get the answer check expects under a leakGuard.repos list?"""
        from unittest import mock
        from agent_guards import check
        settings = {'patternsFile': self.pfile, 'repos': ['example/pub-[ab]*', 'o/r']}
        with mock.patch.object(check.config, 'load', return_value=(settings, None)):
            cases = check.leak_cases(lambda c: c)
        self.g.SETTINGS['repos'] = settings['repos']
        self.assertEqual(len(cases), 2)
        for _, _, label, cmd, want, _ in cases:
            self.assertEqual('refused' if self.decide(cmd) else 'passed', want, label)

    def test_no_pattern_file_passes_and_a_broken_one_refuses_posts_only(self):
        """Without a file nothing is checked; with a file that cannot be used whole, is every post refused while
        other commands still run, naming the line and never the pattern?"""
        os.unlink(self.pfile)
        self.passes(f"gh issue comment 1 --body '{FAKE_NAME}'")
        self.write('private/leak-patterns', f'{FAKE_NAME}\nre:box-(\n')
        self.refused("gh issue comment 1 --body 'clean'", "git commit -m 'clean'", says='line 2 of the pattern file')
        self.passes('ls', f'echo {FAKE_NAME}')
        self.write('private/leak-patterns', 're:   \n')
        self.refused('gh pr create --body x', says='line 1 of the pattern file is no valid pattern')


class Repo(Case):
    """A repo with a bare remote that has `main` (one commit)."""

    def git(self, *args, cwd=None):
        return subprocess.run(['git', *args], cwd=cwd or self.repo, env=self.env, check=True, capture_output=True,
                              text=True).stdout

    def setUp(self):
        super().setUp()
        self.remote, self.repo = os.path.join(self.dir, 'remote.git'), os.path.join(self.dir, 'repo')
        self.git('init', '-q', '--bare', self.remote, cwd=self.dir)
        self.git('init', '-q', '-b', 'main', self.repo, cwd=self.dir)
        self.git('remote', 'add', 'origin', self.remote)
        self.commit('a.txt', 'first\n', 'first')
        self.git('push', '-q', 'origin', 'main')

    def commit(self, name, text, msg, **env):
        with open(os.path.join(self.repo, name), 'w') as f:
            f.write(text)
        self.git('add', name)
        subprocess.run(['git', 'commit', '-qm', msg], cwd=self.repo, env=dict(self.env, **env), check=True)


class PushTest(Repo):
    def branch(self, name):
        self.git('checkout', '-q', '-b', name, 'main')

    def test_a_clean_push_passes(self):
        """Does a push of commits that hold no pattern run, from the repo, through `cd` and through `-C`?"""
        self.commit('b.txt', 'second\n', 'second')
        self.passes('git push origin main', cwd=self.repo)
        self.passes('cd repo && git push', f'git -C {self.repo} push -q origin main')

    def test_a_push_of_a_commit_that_holds_a_pattern_is_refused(self):
        """Is each part of an outgoing commit read: its message, author email, an added line, a file path? Does the
        refusal say to fetch first (stale tracking refs make the guard read commits the remote has)?"""
        for name, args in {'message': ('m.txt', 'ok\n', f'thanks {FAKE_NAME}', {}),
                           'author': ('n.txt', 'ok\n', 'ok', {'GIT_AUTHOR_EMAIL': 'fake-user@example.org'}),
                           'added line': ('o.txt', f'host {FAKE_HOST}\n', 'ok', {}),
                           'file path': (f'{FAKE_HOST}.txt', 'ok\n', 'ok', {})}.items():
            with self.subTest(name):
                self.git('reset', '-q', '--hard', 'origin/main')
                self.commit(args[0], args[1], args[2], **args[3])
                self.refused('git push origin main', 'git push', cwd=self.repo, says='matches line')
                if name != 'file path':   # a path refusal names no commit text to fetch
                    self.assertIn('git fetch', self.decide('git push', cwd=self.repo))
                self.refused(f'git -C {self.repo} push', 'cd repo; git push --force-with-lease')

    def test_file_paths_and_what_a_merge_adds_are_read(self):
        """Is a file path read where `git log -p` shows none (a binary file, an empty file, a pure rename), and is
        what a merge adds read, while a clean merge or binary file passes?"""
        self.branch('bin')
        with open(os.path.join(self.repo, f'{FAKE_PLACE}.png'), 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n\x00\x00\x00')
        self.git('add', '.')
        self.git('commit', '-qm', 'add a screenshot')
        self.branch('empty')
        self.commit(f'{FAKE_PLACE}.txt', '', 'add an empty file')
        self.branch('mv')
        self.git('mv', 'a.txt', f'{FAKE_PLACE}-notes')
        self.git('commit', '-qm', 'rename')
        for b in ('bin', 'empty', 'mv'):
            self.refused(f'git push origin {b}', cwd=self.repo, says='adds a file path that matches line')
        self.branch('m2')
        self.commit('d.txt', 'd\n', 'd')
        self.branch('m1')
        self.commit('c.txt', 'c\n', 'c')
        self.git('merge', '-q', '--no-commit', '--no-ff', 'm2')
        with open(os.path.join(self.repo, 'e.txt'), 'w') as f:
            f.write(f'by {FAKE_NAME}\n')
        self.git('add', 'e.txt')
        self.git('commit', '-qm', 'merge m2')
        self.refused('git push origin m1', cwd=self.repo)
        self.git('reset', '-q', '--hard', 'HEAD^')
        self.git('merge', '-q', '--no-ff', '-m', 'merge m2', 'm2')
        self.branch('pic')
        with open(os.path.join(self.repo, 'pic.png'), 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n\x00\x00\x00')
        self.git('add', '.')
        self.git('commit', '-qm', 'add a picture')
        self.passes('git push origin m1', 'git push origin pic',
                    f'git push origin main 2>&1 | tee /srv/{FAKE_PLACE}/p.log', cwd=self.repo)

    def test_what_is_on_the_remote_already_and_removed_lines_are_not_read(self):
        """Is only what the push sends read: not an old commit already pushed, not a line it removes?"""
        self.commit('p.txt', f'{FAKE_NAME}\n', 'old')
        self.git('push', '-q', 'origin', 'main')
        self.commit('p.txt', 'gone\n', 'take it out')
        self.passes('git push origin main', cwd=self.repo)

    def test_a_push_it_cannot_read_is_refused(self):
        """Is a push refused when its commits cannot be read (no repo there) or are too big to read in time?"""
        os.makedirs(os.path.join(self.dir, 'plain'))
        self.refused('git push', cwd=os.path.join(self.dir, 'plain'), says='could not be read')
        self.g.SETTINGS['maxPushBytes'] = 10
        self.commit('q.txt', 'x' * 100 + '\n', 'big')
        self.refused('git push', cwd=self.repo, says='push fewer at once')

    def test_a_detached_head_or_sha_push_reads_what_it_sends(self):
        """Is a commit sent from a detached HEAD or by sha read, though no branch or tag holds it?"""
        self.git('checkout', '-q', '--detach')
        self.commit('d.txt', f'{FAKE_NAME}\n', 'detached')
        sha = self.git('rev-parse', 'HEAD').strip()
        self.refused('git push origin HEAD:refs/heads/x', f'git push origin {sha}:refs/heads/y',
                     f'git push origin +{sha[:10]}:x', cwd=self.repo)

    def test_a_clean_push_is_not_refused_over_other_local_refs(self):
        """Does a clean push pass though another branch or a tag no remote holds has a pattern, and is a push that
        sends them refused?"""
        self.git('checkout', '-q', '-b', 'other')
        self.commit('e.txt', f'{FAKE_HOST}\n', 'other work')
        self.git('tag', 'old-tag')
        self.git('checkout', '-q', 'main')
        self.commit('f.txt', 'clean\n', 'clean')
        self.passes('git push origin main', 'git push origin HEAD', 'git push', 'git push origin main:main',
                    cwd=self.repo)
        self.refused('git push origin other', 'git push origin old-tag', 'git push --all origin',
                     'git push origin --tags', 'git push origin main other', cwd=self.repo)

    def test_config_that_widens_a_plain_push_is_read(self):
        """Does a plain push read what config widens it to (`push.default=matching`, `remote.NAME.mirror`,
        `push.followTags`), and `--follow-tags` only the tags on what it pushes?"""
        self.branch('side')
        self.commit('s.txt', 'clean\n', 'side')
        self.git('push', '-q', 'origin', 'side')
        self.commit('s2.txt', f'by {FAKE_NAME}\n', 'side two')
        self.git('tag', '-a', 'old', '-m', f'by {FAKE_NAME}')   # on side only: main's pushes do not send it
        self.git('checkout', '-q', 'main')
        self.commit('b.txt', 'clean\n', 'second')
        self.passes('git push origin', 'git push --follow-tags origin main', 'git push', cwd=self.repo)
        self.git('config', 'push.default', 'matching')
        self.refused('git push origin', 'git push', cwd=self.repo)
        self.git('config', '--unset', 'push.default')
        self.git('config', 'remote.origin.mirror', 'true')
        self.refused('git push origin', cwd=self.repo)
        self.git('config', '--unset', 'remote.origin.mirror')
        self.git('tag', '-a', 'v1', '-m', f'release by {FAKE_NAME}')
        self.git('config', 'push.followTags', 'true')
        self.refused('git push origin main', cwd=self.repo)
        self.passes('git push --no-follow-tags origin main', cwd=self.repo)

    def test_a_push_to_another_remote_reads_what_that_remote_lacks(self):
        """Is a commit read against the remote the push goes to, not origin's tracking refs?"""
        other = os.path.join(self.dir, 'other.git')
        self.git('init', '-q', '--bare', other, cwd=self.dir)
        self.git('remote', 'add', 'pub', other)
        self.commit('g.txt', 'ok\n', f'by {FAKE_NAME}')
        self.git('push', '-q', 'origin', 'main')
        self.passes('git push origin main', cwd=self.repo)
        self.refused('git push pub main', f'git push {other} main', 'git push pub', cwd=self.repo)

    def test_an_annotated_tag_push_reads_the_tag(self):
        """What a tag push sends: the tag's message and tagger, not only the commits."""
        self.git('tag', '-a', 'v2', '-m', f'release by {FAKE_NAME}')
        self.git('tag', '-a', 'v3', '-m', 'clean')
        self.refused('git push origin v2', 'git push origin tag v2', 'git push origin --tags',
                     'git push --follow-tags', cwd=self.repo)
        self.passes('git push origin v3', 'git push origin main', 'git push origin :old', cwd=self.repo)

    def test_pushes_to_unlisted_repos_pass_when_there_is_a_list(self):
        """With leakGuard.repos, is a push checked only when it goes to a listed GitHub repo (a remote that is no
        GitHub repo is no listed one)?"""
        self.commit('h.txt', f'{FAKE_NAME}\n', 'notes')
        self.g.SETTINGS['repos'] = ['o/public']
        self.passes('git push origin main', cwd=self.repo)
        self.git('remote', 'add', 'gpub', 'https://github.com/o/public.git')
        self.git('remote', 'add', 'gpriv', 'git@github.com:o/private.git')
        self.refused('git push gpub main', 'git push https://github.com/O/public main', cwd=self.repo)
        self.passes('git push gpriv main', cwd=self.repo)


class PostToolTest(Case):
    """Major (code, state): the fork's own GitHub post tools (MCP) were not guarded."""

    def event(self, tool, data):
        return {'hook_event_name': 'PreToolUse', 'tool_name': tool, 'tool_input': data, 'session_id': 't',
                'cwd': self.dir}

    def test_the_post_tools_are_read_and_the_others_pass(self):
        url = 'https://github.com/o/r/issues/1'
        for tool, data in (('mcp__t3-code__comment_on_issue', {'url': url, 'body': f'thanks {FAKE_NAME}'}),
                           ('mcp__t3-code__create_issue', {'scope': 'o/r', 'title': f'on {FAKE_HOST}', 'body': 'x'}),
                           ('mcp__t3-code__pull_request_create', {'repository': 'o/r', 'title': 't',
                                                                 'body': 'Alex%20Example'}),
                           ('mcp__t3-code__pull_request_review', {'url': url, 'comments': [{'body': FAKE_NAME}]}),
                           ('mcp__other__pull_request_merge', {'number': 1, 'commitMessage': FAKE_NAME})):
            with self.subTest(tool=tool):
                r = fx.run_hook('leak-guard', self.event(tool, data), self.machine)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn('Refused by leak-guard', r.stderr)
                self.assertQuiet(r.stderr + r.stdout)
        for tool, data in (('mcp__t3-code__comment_on_issue', {'url': url, 'body': 'thanks'}),
                           ('mcp__t3-code__read_issue', {'url': url, 'note': FAKE_NAME}),
                           ('mcp__t3-code__pull_request_create_x', {'body': FAKE_NAME})):
            with self.subTest(tool=tool):
                r = fx.run_hook('leak-guard', self.event(tool, data), self.machine)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))

    def test_only_listed_repos_are_checked_and_a_broken_pattern_file_refuses(self):
        tool, body = 'mcp__t3-code__pull_request_update', {'title': 't', 'body': f'by {FAKE_NAME}'}
        self.g.SETTINGS['repos'] = ['o/public']
        pats = leak.load(self.pfile)
        self.assertIsNone(self.g.decide_tool(tool, dict(body, repository='o/private'), pats))
        self.assertIsNone(self.g.decide_tool(tool, dict(body, url='https://github.com/o/private/pull/2'), pats))
        for data in (dict(body, repository='o/public'), dict(body, url='https://github.com/O/public/pull/2'), body):
            why = self.g.decide_tool(tool, data, pats)
            self.assertIn('matches line 3', why or '')
            self.assertQuiet(why)
        self.assertIsNone(self.g.decide_tool(tool, {'repository': 'o/public', 'body': 'ok'}, pats))
        why = self.g.decide_tool(tool, dict(body, repository='o/private', url='https://github.com/o/public/pull/2'),
                                 pats)   # either repo guarded: read
        self.assertIn('matches line 3', why or '')
        broken = leak.load(self.write('private/broken', 're:(\n'))
        self.assertIn('refused', self.g.decide_tool(tool, {'body': 'ok'}, broken) or '')

    def test_the_settings_entry_takes_the_post_tools_only(self):
        from agent_guards import wiring
        settings = {'hooks': wiring.hooks()}
        for tool in ('mcp__t3-code__create_issue', 'mcp__t3-code__comment_on_issue', 'mcp__x__pull_request_create',
                     'mcp__t3-code__pull_request_update', 'mcp__t3-code__pull_request_respond',
                     'mcp__t3-code__pull_request_review', 'mcp__t3-code__pull_request_merge', 'Bash', 'Monitor'):
            self.assertIsNotNone(wiring.find(settings, 'leak-guard', 'PreToolUse', tool=tool), tool)
        for tool in ('mcp__t3-code__read_issue', 'mcp__t3-code__list_issues', 'mcp__t3-code__pull_request_read',
                     'Write', 'create_issue', 'mcp__t3-code__create_issue_x'):
            self.assertIsNone(wiring.find(settings, 'leak-guard', 'PreToolUse', tool=tool), tool)


class HookTest(Case):
    def event(self, cmd, tool='Bash'):
        return {'hook_event_name': 'PreToolUse', 'tool_name': tool, 'tool_input': {'command': cmd},
                'session_id': 't', 'cwd': self.dir}

    def test_the_hook_refuses_with_exit_2_and_passes_with_0(self):
        """As Claude Code runs it: exit 2 and a quiet reason for a leak, exit 0 for the rest and other tools?"""
        r = fx.run_hook('leak-guard', self.event(f"gh pr comment 1 --body '{FAKE_NAME}'"), self.machine)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn('Refused by leak-guard', r.stderr)
        self.assertQuiet(r.stderr + r.stdout)
        r = fx.run_hook('leak-guard', self.event(f"gh pr comment 1 --body '{FAKE_NAME}'", 'Monitor'), self.machine)
        self.assertEqual(r.returncode, 2, r.stderr)
        for ev in (self.event("gh pr comment 1 --body 'ok'"), self.event(FAKE_NAME, 'Write')):
            r = fx.run_hook('leak-guard', ev, self.machine)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))

    def test_through_the_settings_entry_wrapper_forms_are_refused(self):
        """The blocker as Claude Code runs it: `env -u GH_TOKEN gh` with a leak exits 2."""
        r = fx.run_hook('leak-guard', self.event(f"env -u GH_TOKEN gh pr comment 1 --body '{FAKE_NAME}'"),
                        self.machine)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertQuiet(r.stderr + r.stdout)

    def test_broken_input_refuses(self):
        """Closed: does input the hook cannot read refuse, without saying more than the error's kind?"""
        r = fx.run_hook('leak-guard', '{not json', self.machine)
        self.assertEqual(r.returncode, 2)
        self.assertIn('the guard failed (JSONDecodeError)', r.stderr)


class PatternFileTest(Case):
    def test_format(self):
        """Plain text in any case and as a whole word, re: lines as regular expressions, comments skipped?"""
        pats = leak.parse(f'# {FAKE_HOST}\n{FAKE_NAME}\n\nre:^x\\d$\nc++\n')
        self.assertEqual([n for n, _ in pats.rows], [2, 4, 5])
        self.assertIsNone(pats.first(f'only {FAKE_HOST}'))
        self.assertEqual(pats.first(f'hi {FAKE_NAME.upper()}!'), 2)
        self.assertIsNone(pats.first(f'{FAKE_NAME}s'))
        self.assertEqual(pats.first('x7'), 4)
        self.assertEqual(pats.first('use c++ here'), 5)

    def test_self_check_says_where_the_file_stands(self):
        """Does self-check name a missing file, a broken one, and one inside a git checkout, never a pattern?"""
        cli = fx.load_hook('agent-guards', self.machine)
        for text, want, problems in ((None, 'no pattern file', 0), ('re:(\n', 'line 1 of the pattern file', 1),
                                     (PATTERNS, '4 pattern(s)', 0)):
            with self.subTest(want):
                if text is None:
                    os.unlink(self.pfile)
                else:
                    self.write('private/leak-patterns', text)
                notes = []
                got = cli.leak_notes(self.pfile, notes)
                self.assertEqual(len(got), problems)
                self.assertIn(want, ' '.join(notes + got))
        for text in ('', '# only a comment\n\n'):   # fix round 1 of #1118: checks nothing, as no file does
            with self.subTest(text=text):
                self.write('private/leak-patterns', text)
                notes = []
                self.assertEqual(cli.leak_notes(self.pfile, notes), [])
                self.assertIn('WARNING: leak-guard: the pattern file', ' '.join(notes))
                self.assertIn('holds no pattern', ' '.join(notes))
        notes = []
        cli.leak_notes(self.pfile, notes, ['o/public'])
        self.assertIn('posts and pushes to o/public are checked', ' '.join(notes))
        self.write('private/leak-patterns', PATTERNS)
        os.makedirs(os.path.join(self.dir, 'private', '.git'))
        got = cli.leak_notes(self.pfile, [])
        self.assertIn('inside the git checkout', ' '.join(got))
        self.assertQuiet(' '.join(got))


GH_STAND_IN = '''import json, sys
args = sys.argv[1:]
path = args[args.index('api') + 1 + (args[args.index('api') + 1] == '--paginate')]
data = json.load(open(sys.argv[0] + '.json'))
for key, rows in data.items():
    if path.split('repos/o/r/')[1].startswith(key):
        for row in rows:
            print(json.dumps(row))
        break
if 'fail' in data:
    print('HTTP 404', file=sys.stderr)
    sys.exit(1)
'''


class ScanTest(Case):
    def scan(self, data):
        gh = self.write('gh', '#!' + sys.executable + '\n' + GH_STAND_IN)
        os.chmod(gh, 0o755)
        self.write('gh.json', json.dumps(data))
        cli = fx.load_hook('leak-scan', self.machine)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['--repo', 'o/r', '--gh', gh, '--patterns', self.pfile])
        return code, out.getvalue(), err.getvalue()

    def test_old_text_is_reported_by_url_and_line_only(self):
        """Does the scan find a pattern in each kind of text, name the URL and the line number, and not the text?"""
        code, out, err = self.scan({
            'issues?': [['https://x/1', 'PR title and body', f'by {FAKE_NAME}'], ['https://x/2', 'issue', 'clean']],
            'issues/comments': [['https://x/3', 'comment', f'on {FAKE_HOST}']],
            'pulls/comments': [], 'releases': [],
            'commits': [['https://x/c', 'commit', 'fix\nAgent\nfake-user@example.org\nAgent\na@example.com']]})
        self.assertEqual(code, 1, err)
        self.assertIn('MATCH https://x/1 (PR title and body): pattern line 3', out)
        self.assertIn('MATCH https://x/3 (comment): pattern line 4', out)
        self.assertIn('MATCH https://x/c (commit): pattern line 5', out)
        self.assertNotIn('https://x/2', out)
        self.assertIn('3 match(es) in 4 texts', out)
        self.assertQuiet(out + err)

    def test_clean_and_failing_scans(self):
        """Exit 0 when clean, 2 when gh fails or there are no patterns: never a quiet "clean" it did not read?"""
        self.assertEqual(self.scan({'issues?': [['https://x/2', 'issue', 'clean']]})[0], 0)
        code, _, err = self.scan({'fail': []})
        self.assertEqual(code, 2)
        self.assertIn('failed (exit 1)', err)
        os.unlink(self.pfile)
        self.assertEqual(self.scan({})[0], 2)


if __name__ == '__main__':
    unittest.main()
