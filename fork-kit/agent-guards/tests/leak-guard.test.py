#!/usr/bin/env python3
"""Tests of fork-kit/agent-guards/bin/leak-guard (refuse a post or a push that holds a private pattern, #892),
bin/leak-scan (report old GitHub text that does) and lib/agent_guards/leak.py (the pattern file).

Every pattern here is made up (FAKE_NAME, FAKE_HOST); no test reads the machine's own pattern file. Each refusal
and report is also checked for never holding the pattern or the text it matched. No root, no network: git runs on
temporary repos with a bare remote, leak-scan on a stand-in gh."""
import contextlib, io, json, os, shutil, sqlite3, subprocess, sys, tempfile, unittest, unittest.mock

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

    def private(self, *repos):
        """The machine lists `repos` as its private repos. leakGuard.repos (the retired list of PUBLIC repos) is set
        too, as an old machine file has it: it must change nothing."""
        self.g.SETTINGS['privateRepos'] = list(repos)
        self.g.SETTINGS['repos'] = ['o/public', 'pub-org/*']

    def checkout(self, name, *config, remotes=(('origin', 'git@github.com:o/private.git'),)):
        """A git checkout `name` in the test folder with these remotes and `git config KEY VALUE` pairs."""
        d = os.path.join(self.dir, name)
        cmds = [['init', '-q', d]] + [['-C', d, 'remote', 'add', r, u] for r, u in remotes]
        cmds += [['-C', d, 'config', '--add', k, v] for k, v in config]
        for args in cmds:
            subprocess.run(['git', *args], env=self.env, check=True, capture_output=True)
        return d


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

    def test_a_lookup_of_a_command_name_is_no_call_of_it(self):
        """`command -v gh X` was read as `gh X`, a post (#3129): a lookup runs nothing. The forms that run gh, and a
        post or a substitution next to a lookup, are still read."""
        self.passes(*(f'{look} gh jq heavy; ls /srv/{FAKE_PLACE}' for look in (
            'command -v', 'command -V', 'command -pv', 'command -p -v', 'command -v --', 'env command -v', 'type',
            'type -a', 'which', 'hash')),
            f'x=$(command -v gh jq) && ls /srv/{FAKE_PLACE}', f'if ! command -v gh jq; then ls /srv/{FAKE_PLACE}; fi')
        post = f"gh pr comment 1 --body '{FAKE_NAME}'"
        self.refused(f'command {post}', f'command -p {post}', f'command -- {post}', f'command -p -- {post}',
                     f'command -v gh jq; {post}', f'command -v gh && {post}', f'command -v "$({post})"',
                     f'command -v `{post}`', f'command -v gh | command {post}', f'type gh; {post}')
        self.private('o/private')
        here = self.checkout('looked')
        self.passes(*(f'{look} gh jq && {post}' for look in ('command -v', 'type', 'which')), cwd=here)
        self.refused(f'hash -p /tmp/x gh; {post}', cwd=here)   # changes what gh is

    def test_gh_event_listen_posts_nothing_but_an_unknown_event_flag_is_read(self):
        """`gh event listen` (gh's own advice to wait instead of polling) and `gh event subscription` send GitHub only a
        PR URL, event names and an id, kept for the caller's account alone: they pass whatever the URL names. A
        subcommand or flag the guard does not know may send text, so it is still read as a post."""
        url = f'https://github.com/{FAKE_PLACE}/r/pull/7'
        self.passes(f'gh event listen --resource {url} --event com.github.pull_request.state.changed.v1 --timeout 1h',
                    f'gh event listen --resource={url} --event a,b --count 2 -q .type --follow',
                    f'timeout 3600 gh event listen --resource {url} --event x | head -1',
                    f'gh event subscription create --resource {url} --event x --json id',
                    f'gh event listen --resource {url} --event x 2>&1 >/dev/null',
                    f'gh event subscription list -L 5 -q .{FAKE_PLACE}', f'gh event subscription ls -q .{FAKE_PLACE}',
                    f'gh event subscription view {FAKE_PLACE}', f'gh event subscription delete {FAKE_PLACE}',
                    f'gh event --help > {FAKE_PLACE}.txt')
        self.refused(f'gh event listen --resource {url} --note x', f'gh event subscription rename sub_1 {FAKE_PLACE}',
                     f'gh event listen --resource {url} extra')

    def test_gh_project_card_commands_post_nothing_but_text_fields_are_read(self):
        """Adding, archiving, deleting or setting a card by ids, and linking a repo, send no text of the command: they
        pass even when the item URL names a private repo. Text fields, drafts and unknown words or flags are posts."""
        url = f'https://github.com/o/{FAKE_PLACE}/issues/7'
        self.passes(f'gh project item-add 5 --owner o --url {url}', f'gh project item-add 5 --owner=o --url={url} -q .id',
                    'gh project item-edit --id I --project-id P --field-id F --single-select-option-id S',
                    'gh project item-edit --id I --project-id P --field-id F --clear', 'gh project item-archive 5 --id I',
                    f'gh project item-delete 5 --owner o --id I 2>&1 >/dev/null', f'gh project link 5 -R o/{FAKE_PLACE}',
                    f'gh project item-list 5 --owner o -L 500 --format json -q .{FAKE_PLACE}')
        self.refused(f"gh project item-edit --id I --project-id P --field-id F --text '{FAKE_NAME}'",
                     f"gh project item-create 5 --owner o --title '{FAKE_NAME}'",
                     f"gh project item-edit --id I --field Notes --value '{FAKE_NAME}'",
                     f'gh project item-add 5 --url {url} --note x', f'gh project item-add 5 --url {url} {FAKE_PLACE}')

    def test_only_private_repos_go_unread(self):
        """With leakGuard.privateRepos, does a post go unread only to a listed repo named for certain (by -R, a
        literal API path, an item URL, the folder's one remote), while every other repo, and a target that is not
        known, is read; and does a URL inside the text name no target?"""
        self.private('o/private')
        body = f"--body '{FAKE_NAME}'"
        self.refused(f'gh pr comment 1 -R o/public {body}', f'gh pr comment 1 --repo pub-org/x {body}',
                     f'gh pr comment 1 -R o/other {body}',   # not listed: read, whatever its visibility
                     f'GH_REPO=o/public gh pr comment 1 {body}', f'gh api repos/o/public/issues -f body={FAKE_PLACE}',
                     f'gh pr comment 1 {body}',   # no remote here: not known, read
                     'gh gist create body.md')
        self.passes(f'gh pr comment 1 -R o/private {body}', f'gh api repos/o/private/issues -f body={FAKE_PLACE}',
                    f'gh pr comment 1 -R https://github.com/o/private {body}', f'gh pr comment 1 -R O/Private {body}')
        priv = self.checkout('priv')
        self.refused(f'gh pr comment https://github.com/o/public/pull/1 {body}',
                     f'gh issue comment https://github.com/o/public/issues/2 -b "{FAKE_NAME}"',
                     f'gh pr review github.com/o/public/pull/3 --approve {body}', cwd=priv)
        self.passes(f'gh pr comment 1 {body}', f'gh pr comment https://github.com/o/private/pull/1 {body}',
                    f"gh pr comment 1 --body 'see https://github.com/o/public/pull/1, {FAKE_NAME}'", cwd=priv)

    def test_a_heredoc_ends_where_bash_ends_it(self):
        """Major (code): bash ends `<<"E"OF`, `<<E'O'F`, `<<E"OF"` and `<<EO\\F` at a line EOF, but the guard read
        on as heredoc text and missed a post after it. Is that post read; are the lines after a heredoc that never
        ends read as commands; does `$(( (1) <<3 ))` start no heredoc; is a `$(...)` in an unquoted heredoc read as
        the command bash runs; and is an end word the guard cannot read refused?"""
        self.private('o/private')
        post = f"gh issue comment 1 -R o/public -b 'see {FAKE_PLACE}'"
        self.refused(*(f'cat {h} >/dev/null\nhello\nEOF\n{post}' for h in ('<<"E"OF', "<<E'O'F", '<<E"OF"',
                                                                             '<<EO\\F')),
                     f'cat <<EOF >/dev/null\nhello\n{post}', f'echo $(( (1) <<3 ))\n{post}\n3',
                     f'cat <<EOF >/dev/null\n$({post})\nEOF')
        self.refused(f"cat <<$'EO\\x46' >/dev/null\nEOF\n{post}", says='end word')
        self.passes(f"cat <<'EOF' >/dev/null\n$({post})\nEOF", f'cat <<"E"OF >/dev/null\n{post}\nEOF')

    def test_a_flag_value_names_no_repo_and_generate_makes_a_new_one(self):
        """Minor (code): `--label -Ro/private` is a label, not the repo, and `gh api repos/O/N/generate` makes a new
        repo: is each read?"""
        self.private('o/private')
        pub = self.checkout('pub', remotes=(('origin', 'https://github.com/o/public.git'),))
        self.refused(f"gh issue create --label -Ro/private -t t -b '{FAKE_PLACE}'",
                     f"gh api repos/o/private/generate -f name=copy -f description='{FAKE_PLACE}'", cwd=pub)
        self.passes(f"gh issue create -t t -b '{FAKE_PLACE}' -Ro/private", cwd=pub)

    def test_a_gh_command_that_names_its_repo_goes_there_wherever_the_flag_stands(self):
        """Bug (code): `gh run rerun ID --failed -R o/x` to a listed private repo was refused (a pattern matches the
        repo's own name), while its `gh api` form passed. Does every spelling and place of `-R`/`--repo` name the
        repo as the API path does, and is each still read for a repo that is not listed (also one named by
        --branch-repo or hidden in a brace)?"""
        listed, other = f'o/{FAKE_PLACE}', f'pub-org/{FAKE_PLACE}'
        self.private(listed)
        flags = ('-R {0}', '-R{0}', '-R={0}', '--repo {0}', '--repo={0}')
        forms = ['gh api -X POST repos/{0}/actions/runs/1/rerun-failed-jobs']
        for f in flags:
            forms += [f'gh run rerun 1 --failed {f}', f'gh run rerun 1 {f} --failed', f'gh run {f} rerun 1 --failed',
                      f'gh {f} run rerun 1 --failed']
        self.passes(*(f.format(listed) for f in forms))
        self.refused(*(f.format(other) for f in forms))
        # every repo named counts, an option that takes a value may take the flag, and gh api has no -R
        self.refused(f'gh -R {listed} run rerun 1 --failed -R {other}', f'gh run rerun 1 --job -R {listed}',
                     f'gh -R {listed} api -X POST repos/{other}/actions/runs/1/rerun',
                     f'gh -R=repos/{listed} api -X POST repos/{other}/actions/runs/1/rerun',
                     f'gh -R repos/{listed} api -X POST repos/{other}/actions/runs/1/rerun',
                     f'gh -R {listed} gist create {FAKE_PLACE}.md')
        # security r1: --branch-repo names where `issue develop` makes its branch; a brace bash expands may hide a -R;
        # -c/-d take a value in some commands (`issue close -c TEXT`), and that value is no repo
        self.refused(f'gh -R {listed} issue develop 1 --branch-repo {other} --name {FAKE_PLACE}',
                     f'gh issue develop 1 --name {FAKE_PLACE} --branch-repo {other} --checkout -R {listed}',
                     f'gh issue develop 1 --branch-repo={other} --name {FAKE_PLACE} -R {listed}',
                     f'gh -R {listed} pr comment 1 -b {FAKE_PLACE} {{-R{other},}}',
                     f'gh pr comment 1 -R {listed} -b {FAKE_PLACE} {{"-R{other}",}}',
                     f"bash -c 'gh pr comment 1 -R {listed} -b {FAKE_PLACE} {{-R{other},}}'",
                     f'gh label create {FAKE_PLACE} -d -R{listed}', f'gh issue close 1 -c -R {listed}',
                     f'gh pr close 1 --comment -R{listed}')
        self.passes(f'gh -R {listed} issue develop 1 --branch-repo={listed} --name {FAKE_PLACE} --checkout',
                    f"gh pr comment 1 -R {listed} -b '{{a,-R{other}}} {FAKE_PLACE}'", f'gh pr review 1 -c -R {listed}')
        # security r2: --branch-repo does not replace the issue's own repo, here the folder's one remote or the URL's;
        # the old --issue-repo/-i names that repo, and makes -R the branch repo
        pub = self.checkout('pub', remotes=(('origin', 'https://github.com/o/public.git'),))
        priv = self.checkout('priv', remotes=(('origin', f'https://github.com/{listed}.git'),))
        url = 'https://github.com/{}/issues/1'
        develop = [f'gh issue develop 1 --name {FAKE_PLACE} --branch-repo {listed}',
                   f'gh issue develop 1 --name {FAKE_PLACE} --branch-repo={listed} --checkout',
                   f'gh --branch-repo {listed} issue develop 1 --name {FAKE_PLACE}']
        self.refused(*develop, f'gh issue develop {url.format("o/public")} --name x --branch-repo {listed}', cwd=pub)
        self.refused(*develop)   # no checkout: the issue's repo is not known
        self.refused(f'gh issue develop 1 --name {FAKE_PLACE} --branch-repo {other}', cwd=priv)
        for i in ('--issue-repo o/public', '--issue-repo=o/public', '-i o/public', '-io/public', '-ci o/public'):
            self.refused(f'gh issue develop 1 --name {FAKE_PLACE} {i}',
                         f'gh issue develop 1 --name {FAKE_PLACE} {i} -R {listed}', cwd=priv)
        self.passes(*develop, f'gh issue develop 1 --issue-repo {listed} --name {FAKE_PLACE}', cwd=priv)
        self.passes(f'gh issue develop {url.format(listed)} --branch-repo {listed} --name {FAKE_PLACE}', cwd=pub)
        # gh copilot and an extension may post anywhere, whatever repo they are given
        self.refused(f'gh copilot -R {listed} -p {FAKE_PLACE}', f'gh -R {listed} copilot -p {FAKE_PLACE}',
                     f'gh extension exec x -R {listed} {FAKE_PLACE}', cwd=priv)

    def test_a_post_is_judged_by_where_gh_sends_it(self):
        """Bug (code, state): a private repo's name posted to that private repo was refused, and agents routed around
        it with `gh api repos/{owner}/{repo}/...`. Does a post to a private repo pass and the same text into a
        public one stay refused, every repo a post names counting?"""
        from unittest import mock
        self.private('o/private')
        priv = self.checkout('priv')
        pub = self.checkout('pub', remotes=(('origin', 'https://github.com/o/public.git'),))
        body, api = f"-b '{FAKE_PLACE}'", f"-f body='{FAKE_PLACE}'"
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('GH_REPO', None)
            self.passes(f'gh issue comment 1 -R o/private {body}', f'gh issue comment 1 {body}',
                        f'gh api repos/{{owner}}/{{repo}}/issues/1/comments {api}',
                        f'gh api -X POST repos/{{owner}}/private/issues {api}',
                        f'timeout 30 gh issue comment 1 {body}', f'git add x && gh pr create -t t {body}',
                        f"gh issue comment 1 -F - <<'E'\n{FAKE_PLACE}\nE",   # a quoted end word: a heredoc body
                        f'GH_REPO=o/private gh api repos/{{owner}}/{{repo}}/issues {api}', cwd=priv)
            self.passes(f'GH_REPO=o/private gh api repos/{{owner}}/{{repo}}/issues {api}',
                        f'gh issue comment 1 --repo github.com/o/private {body}', cwd=pub)
            self.refused(f'gh issue comment 1 -R o/public {body}',   # private text into the public repo
                         f'GH_REPO=o/public gh api repos/{{owner}}/{{repo}}/issues {api}',
                         f'GH_REPO=o/private gh api repos/o/public/issues {api}',   # the endpoint wins, as in gh
                         f'gh pr comment https://github.com/o/public/pull/1 -R o/private {body}',
                         f'gh api repos/:owner/:repo/issues {api}',   # gh fills these too: always read
                         f"gh issue comment 1 -R o/public -F - <<'E'\n{FAKE_PLACE}\nE",
                         f"gh api graphql -f query='x {FAKE_PLACE}'", f'gh pc 1 {body}',   # an alias: not known
                         cwd=priv)
            self.refused(f'gh api repos/{{owner}}/{{repo}}/issues/1/comments {api}', f'gh issue comment 1 {body}',
                         f'export GH_REPO=o/private; gh issue comment 1 {body}', cwd=pub)
            self.refused(f'gh api repos/{{owner}}/{{repo}}/issues {api}', cwd=self.dir)   # no checkout: not known
            os.environ['GH_REPO'] = 'o/public'   # the agent's own environment: the folder is not sure
            self.refused(f'gh api repos/{{owner}}/{{repo}}/issues {api}', cwd=priv)

    def test_placeholders_after_a_folder_change_are_not_known(self):
        """Blocker (code): a cd that does not stick (subshell, pipeline, child shell, not run) was taken as if it
        did, so `{owner}/{repo}` were filled from the wrong folder. Is the repo not known after any cd?"""
        self.private('o/private')
        priv = self.checkout('priv')
        pub = self.checkout('pub', remotes=(('origin', 'https://github.com/o/public.git'),))
        api = f"gh api repos/{{owner}}/{{repo}}/issues -f body='{FAKE_PLACE}'"
        self.refused(f'(cd {priv}) ; {api}', f"bash -c 'cd {priv}'; {api}", f'cd {priv} | true; {api}',
                     f'false && cd {priv}; {api}', f'pushd {priv} >/dev/null; popd; {api}', f'cd {priv} && {api}',
                     f'(cd {priv}; {api})', cwd=pub)

    def test_placeholders_from_a_git_config_gh_reads_otherwise_are_not_known(self):
        """Blocker (code, state): the guard read the git config differently from gh: a push URL, an insteadOf
        rewrite, gh-resolved, a second remote it cannot parse (ssh host alias), or one it cannot parse at all. Is
        the repo not known unless the checkout's one remote is plainly the same repo every way?"""
        self.private('o/private')
        api = f"gh api repos/{{owner}}/{{repo}}/issues -f body='{FAKE_PLACE}'"
        post = f"gh issue comment 1 -b '{FAKE_PLACE}'"
        for name, config, remotes in (
                ('pushurl', [('remote.origin.pushurl', 'git@github.com:o/private.git')],
                 (('origin', 'https://github.com/o/public'),)),
                ('insteadof', [('url.https://github.com/o/public.git.insteadOf', 'https://github.com/o/private.git')],
                 (('origin', 'https://github.com/o/private.git'),)),
                ('resolved', [('remote.origin.gh-resolved', 'o/public')], (('origin', 'git@github.com:o/private'),)),
                ('alias', [], (('origin', 'git@github.com:o/private.git'), ('upstream', 'git@gh-alt:o/public.git'))),
                ('two', [], (('origin', 'git@github.com:o/private.git'), ('upstream', 'git@github.com:o/private.git'))),
                ('hostalias', [], (('origin', 'git@gh-alt:o/private.git'),))):
            with self.subTest(name):
                self.refused(api, post, cwd=self.checkout(name, *config, remotes=remotes))

    def test_placeholders_when_the_command_steers_gh_or_git_are_not_known(self):
        """Blocker (code, security): the same command changed the remotes, pointed git at another repo or config,
        or set GH_REPO where the word scan cannot see it. Is the repo not known then?"""
        self.private('o/private')
        priv = self.checkout('priv')
        pub = self.checkout('pub', remotes=(('origin', 'https://github.com/o/public.git'),))
        self.write('priv/env.sh', 'export GH_REPO=o/public\n')
        api = f"gh api repos/{{owner}}/{{repo}}/issues -f body='{FAKE_PLACE}'"
        self.refused(f'git remote set-url origin https://github.com/o/public.git && {api}',
                     f'git remote add upstream https://github.com/o/public && {api}',
                     f'git config remote.origin.gh-resolved o/public; {api}',
                     f'cp {pub}/.git/config .git/config && {api}', f'gh repo set-default o/public && {api}',
                     f'GIT_DIR={pub}/.git {api}',
                     f'GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.url '
                     f'GIT_CONFIG_VALUE_0=https://github.com/o/public {api}',
                     f'. ./env.sh; {api}', f'source env.sh; {api}',
                     f'printf -v GH_REPO %s o/public; export GH_REPO; {api}',
                     f'read GH_REPO <<< o/public; export GH_REPO; {api}',
                     f'GH_HOST=ghe.example.com gh issue comment 1 -R o/private -b {FAKE_PLACE}', cwd=priv)

    def test_a_post_run_elsewhere_or_with_hidden_words_is_not_known(self):
        """Minors (code, state): a post run by ssh or wsl (another machine's folder and config), xargs or a `$X`
        that can add `-R`, an alias, and a GH_REPO prefix a wrapper drops (env -i, env -u GH_REPO, sudo): read?"""
        self.private('o/private')
        priv = self.checkout('priv')
        pub = self.checkout('pub', remotes=(('origin', 'https://github.com/o/public.git'),))
        body = f"-b '{FAKE_PLACE}'"
        api = f"gh api repos/{{owner}}/{{repo}}/issues -f body='{FAKE_PLACE}'"
        self.refused(f"ssh box 'gh issue comment 1 {body}'", f'wsl -e gh issue comment 1 {body}',
                     f'echo -Ro/public | xargs gh issue comment 1 -R o/private {body}',
                     f'gh issue comment 1 -R o/private $R {body}', f'gh issue comment 1 "$@" {body}',
                     cwd=priv)
        self.refused(f'GH_REPO=o/private env -i {api}', f'GH_REPO=o/private env -u GH_REPO {api}',
                     f'GH_REPO=o/private sudo {api}', cwd=pub)

    def test_repo_values_are_read_as_gh_reads_them(self):
        """Majors (code): `-Ro/x` and `-R=o/x` (pflag's attached forms) were not seen; `o/public.git` counted as
        private; another host's value counted as private. Is each read?"""
        self.private('o/private')
        priv = self.checkout('priv')
        body = f"-b '{FAKE_PLACE}'"
        self.refused(f'gh issue comment 1 -Ro/public {body}', f'gh issue comment 1 -R=o/public {body}',
                     f'gh issue comment 1 -R o/public.git {body}', f'gh issue comment 1 --repo=o/public.git {body}',
                     f'gh issue create -wRo/public -t t {body}',
                     f'gh issue comment 1 -R ghe.example.com/o/private {body}',
                     f'gh issue comment 1 -R https://github.com/o/public.git {body}',
                     f'gh pr merge -m https://github.com/o/public/pull/1 {body}',   # -m: the merge flag or a message
                     f'gh api repos/o/public.git/issues -f body={FAKE_PLACE}', cwd=priv)
        self.passes(f'gh issue comment 1 -R o/private.git {body}', f'gh issue comment 1 -Ro/private {body}', cwd=priv)

    def test_operators_written_together_still_split_commands(self):
        """Major (pre-existing, total bypass): `);`, `;(`, `)&&` and `)|` came out of the tokenizer as one word, so
        the post after them was never seen, with any setting. Is it read?"""
        body = f"-b '{FAKE_PLACE}'"
        for private in ((), ('o/private',)):
            with self.subTest(private=private):
                self.g.SETTINGS['privateRepos'] = list(private)
                self.refused(f'(true); gh issue comment 1 -R o/public {body}',
                             f'true;(gh issue comment 1 -R o/public {body})',
                             f'(true)&&gh issue comment 1 -R o/public {body}',
                             f'(echo x)|gh issue comment 1 -R o/public {body}',
                             f'{{ true;}};gh issue comment 1 -R o/public {body}')
        self.passes('(true); ls', 'echo a 2>&1 >/dev/null; ls')

    def test_with_no_private_list_every_post_is_read(self):
        """State: no leakGuard.privateRepos (the default, a missing key, an old machine file that has only the
        retired public list `repos`): is a post to any repo read, a private one too, and does the refusal tell the
        owner's fix without naming the repo?"""
        self.g.SETTINGS['privateRepos'] = []
        self.g.SETTINGS['repos'] = ['o/public']   # the old public list: never read as a private one
        self.refused(f"gh issue comment 1 -R o/private -b '{FAKE_PLACE}'",
                     f"gh api repos/o/private/issues -f body='{FAKE_PLACE}'")
        ev = {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'session_id': 't', 'cwd': self.dir,
              'tool_input': {'command': f"gh issue comment 1 -R o/{FAKE_PLACE} -b '{FAKE_PLACE}'"}}
        for name, section in (('missing key', {}), ('empty', {'privateRepos': []}),
                              ('old public list', {'repos': [f'o/{FAKE_PLACE}', 'o/*']})):
            with self.subTest(name):
                folder = os.path.join(self.dir, name.replace(' ', '-'))
                os.makedirs(folder)
                os.chmod(folder, 0o755)   # a machine file's folder others can write is refused
                machine = fx.machine_file(folder, {'leakGuard': {'patternsFile': self.pfile, **section}})
                r = fx.run_hook('leak-guard', ev, machine)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn('leakGuard.privateRepos', r.stderr)
                self.assertEqual('leakGuard.repos (the old list' in r.stderr, 'repos' in section)
                self.assertQuiet(r.stderr + r.stdout)
        os.makedirs(os.path.join(self.dir, 'listed'))
        os.chmod(os.path.join(self.dir, 'listed'), 0o755)
        listed = fx.machine_file(os.path.join(self.dir, 'listed'),
                                 {'leakGuard': {'patternsFile': self.pfile, 'privateRepos': ['o/other']}})
        r = fx.run_hook('leak-guard', ev, listed)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn('only when the guard is sure', r.stderr)
        self.assertQuiet(r.stderr + r.stdout)

    def test_the_check_cases_use_a_repo_the_guard_checks(self):
        """Does each `agent-guards check` leak case get the answer check expects under a leakGuard.privateRepos
        list?"""
        from unittest import mock
        from agent_guards import check
        settings = {'patternsFile': self.pfile, 'privateRepos': ['example/leak-guard-check', 'o/r']}
        with mock.patch.object(check.config, 'load', return_value=(settings, None)):
            cases = check.leak_cases(lambda c: c)
        self.g.SETTINGS['privateRepos'] = settings['privateRepos']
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

    def test_a_push_and_a_post_in_one_command_read_the_body_file(self):
        """Regression: the push step reused the name of the list of files a post reads, so a post after a push
        crashed the guard (AttributeError) and a post before a push lost its body file (a pattern in it passed)."""
        self.commit('b.txt', 'second\n', 'second')
        self.write('repo/body.md', 'Nothing personal here.\n')
        self.write('repo/bad.md', f'by {FAKE_NAME}\n')
        self.passes('git push -u origin main && gh pr create --title t --body-file body.md',
                    'gh pr create --title t --body-file body.md && git push -u origin main', cwd=self.repo)
        self.refused('git push -u origin main && gh pr create --title t --body-file bad.md',
                     'gh pr create --title t --body-file bad.md && git push -u origin main', cwd=self.repo)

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

    def test_only_a_commit_a_public_repo_advertises_is_not_read_again(self):
        """Is upstream text skipped only when a repo of leakGuard.publicRepos, asked with no credentials and no git
        config, advertises a tip this clone has? Not for a remote's name or URL (an unlisted private remote, refs
        another remote's fetch refspec wrote, a stale ref after set-url), not offline, and never a new leak on top?"""
        self.g.PUBLIC_AFTER = 0
        self.commit('up.txt', f'by {FAKE_NAME}\n', 'upstream work')
        up = self.git('rev-parse', 'HEAD').strip()
        self.git('reset', '-q', '--hard', 'HEAD^')
        self.git('merge', '-q', '--no-ff', '-m', 'take upstream', up)
        self.commit('up.txt', f'by {FAKE_NAME}\nand more\n', 'edit next to an old line')
        self.refused('git push origin main', cwd=self.repo)   # nothing proves it public
        self.git('remote', 'add', 'upstream', 'https://github.com/o/up.git')
        self.git('update-ref', 'refs/remotes/upstream/main', up)
        self.refused('git push origin main', cwd=self.repo)   # a remote's name and URL prove nothing
        self.g.SETTINGS['knownRefs'] = ['refs/remotes/*']     # an old machine file's setting: not read
        self.refused('git push origin main', cwd=self.repo)
        gh = os.path.join(self.dir, 'gh')
        self.git('init', '-q', '--bare', os.path.join(gh, 'o', 'up'), cwd=self.dir)
        self.git('push', '-q', os.path.join(gh, 'o', 'up'), f'{up}:refs/heads/main')
        self.g.PUBLIC_URL = os.path.join(gh, '{}')
        self.g.SETTINGS['publicRepos'] = ['o/up']
        run = subprocess.run
        with unittest.mock.patch.object(self.g.subprocess, 'run', side_effect=run) as spy:
            self.passes('git push origin main', cwd=self.repo)
        # the tip ids go on stdin: a landing's thousand tips pass no command-line limit
        self.assertEqual(sum(up in c.args[0] for c in spy.call_args_list), 0)
        self.git('remote', 'remove', 'upstream')
        self.passes('git push origin main', cwd=self.repo)    # the commit counts, wherever this clone keeps it
        self.g.SETTINGS['publicRepos'] = ['o/other']
        self.refused('git push origin main', cwd=self.repo)   # a repo that does not exist (or is offline)
        self.g.SETTINGS['publicRepos'] = ['o/up']
        self.commit('new.txt', f'host {FAKE_HOST}\n', 'new leak')
        self.refused('git push origin main', cwd=self.repo)

    def test_a_public_repo_is_asked_with_no_credentials_or_config(self):
        """Is a publicRepos entry proven public only by what anyone can read: no URL rewrite, no credentials, no
        config of the repo or the user (a private repo behind them proves nothing)?"""
        self.g.PUBLIC_AFTER = 0
        self.commit('s.txt', f'by {FAKE_NAME}\n', 'private work')
        private = os.path.join(self.dir, 'secret.git')
        self.git('init', '-q', '--bare', private, cwd=self.dir)
        self.git('push', '-q', private, 'HEAD:refs/heads/main')
        self.g.PUBLIC_URL = 'https://github.invalid/{}.git'
        self.g.SETTINGS['publicRepos'] = ['o/up']
        self.git('config', f'url.{private}.insteadOf', 'https://github.invalid/o/up.git')
        glob = self.write('gitconfig', f'[url "{private}"]\n\tinsteadOf = https://github.invalid/o/up.git\n')
        with unittest.mock.patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': glob}):
            self.assertIn('secret.git', self.git('ls-remote', '--get-url', 'https://github.invalid/o/up.git'))
            self.refused('git push origin main', cwd=self.repo)

    def test_a_diff_attribute_hides_no_added_line(self):
        """Is a line added to a file that .gitattributes marks `-diff` or `binary` still read?"""
        for attr in ('-diff', 'binary'):
            with self.subTest(attr):
                self.git('reset', '-q', '--hard', 'origin/main')
                self.commit('.gitattributes', f'*.txt {attr}\n', 'attributes')
                self.commit('leak.txt', f'by {FAKE_NAME}\n', 'data')
                self.refused('git push origin main', cwd=self.repo)

    def test_text_after_a_nul_or_control_byte_is_read(self):
        """Is text in a file git calls binary (a NUL byte near the start) still read, and does a \\x01 byte (the
        guard's own separator) hide nothing in a file, a commit message or a tag message?"""
        with open(os.path.join(self.repo, 'data.bin'), 'wb') as f:
            f.write(b'\x00\x01' + f'owner {FAKE_NAME}\n'.encode())
        self.git('add', 'data.bin')
        self.git('commit', '-qm', 'data')
        self.refused('git push origin main', cwd=self.repo)
        self.git('reset', '-q', '--hard', 'origin/main')
        self.git('commit', '-q', '--allow-empty', '-m', f'x\x01{FAKE_NAME}')
        self.refused('git push origin main', cwd=self.repo)
        self.git('reset', '-q', '--hard', 'origin/main')
        self.git('tag', '-m', f'x\x01{FAKE_NAME}', 'v1')
        self.refused('git push origin v1', cwd=self.repo, says='tag')

    def test_a_replace_ref_hides_nothing_the_push_sends(self):
        """Is the commit the push sends read, not the one a `git replace` ref shows in its place (a push sends the
        original)?"""
        self.commit('g.txt', 'clean\n', 'clean')
        clean = self.git('rev-parse', 'HEAD').strip()
        self.git('reset', '-q', '--hard', 'origin/main')
        self.commit('p.txt', f'by {FAKE_NAME}\n', f'thanks {FAKE_NAME}')
        self.git('replace', 'HEAD', clean)
        self.refused('git push origin main', cwd=self.repo)

    def test_the_repo_config_changes_nothing_the_guard_reads(self):
        """Is a path with a non-ASCII letter read as written (core.quotePath), and do i18n.logOutputEncoding and
        diff.relative in the repo's config hide nothing?"""
        self.write('private/leak-patterns', PATTERNS + 'zoë\n')   # made up
        self.commit('zoë.txt', 'ok\n', 'ok')
        self.refused('git push origin main', cwd=self.repo, says='file path')
        self.git('reset', '-q', '--hard', 'origin/main')
        self.git('config', 'i18n.logOutputEncoding', 'UTF-16')
        self.commit('m.txt', 'ok\n', f'thanks {FAKE_NAME}')
        self.refused('git push origin main', cwd=self.repo)
        self.git('config', '--unset', 'i18n.logOutputEncoding')
        self.git('reset', '-q', '--hard', 'origin/main')
        os.makedirs(os.path.join(self.repo, 'sub'))
        self.commit('sub/ok.txt', 'ok\n', 'ok')
        self.commit(f'{FAKE_HOST}.txt', 'ok\n', 'ok')
        self.git('config', 'diff.relative', 'true')
        self.refused('cd repo/sub && git push origin main', says='file path')

    def test_a_partial_clone_reads_what_it_has_and_refuses_what_it_lacks(self):
        """In a blob:none clone, does a rebased push pass when the blobs it lacks are ones the remote has, and is a
        push refused (never a fetch) when it sends a blob the clone lacks and the remote does not have?"""
        self.commit('fork.txt', 'a' * 999 + '\n', 'fork one')
        self.commit('fork.txt', 'b' * 999 + '\n', 'fork two')
        self.git('push', '-q', 'origin', 'main')
        self.git('push', '-q', 'origin', 'main~2:refs/heads/up')
        self.git('config', 'uploadpack.allowFilter', 'true', cwd=self.remote)
        part = os.path.join(self.dir, 'part')
        self.git('clone', '-q', '--filter=blob:none', f'file://{self.remote}', part, cwd=self.dir)
        self.git('checkout', '-q', 'up', cwd=part)
        self.commit_in(part, 'up.txt', 'new upstream work\n', 'upstream')
        self.git('checkout', '-q', 'main', cwd=part)
        self.git('rebase', '-q', 'up', cwd=part)
        self.g.SETTINGS['maxPushBytes'] = 1500
        self.passes('git push -f origin main', cwd=part)
        self.commit_in(self.repo, 'side.txt', f'by {FAKE_NAME}\n', 'side')
        self.git('rm', '-q', 'side.txt')
        self.git('commit', '-qm', 'side gone')   # the blob is in history only: no checkout fetches it
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/side')
        self.git('fetch', '-q', 'origin', 'side', cwd=part)
        self.git('update-ref', '-d', 'refs/remotes/origin/side', cwd=part)
        self.git('merge', '-q', '--no-edit', 'FETCH_HEAD', cwd=part)
        self.git('push', '-q', 'origin', ':side')
        self.refused('git push -f origin main', cwd=part, says='does not have')

    def test_a_missing_advertised_tip_does_not_read_the_partial_clones_packs(self):
        self.git('config', 'uploadpack.allowFilter', 'true', cwd=self.remote)
        part = os.path.join(self.dir, 'part')
        self.git('clone', '-q', '-b', 'main', '--filter=blob:none', f'file://{self.remote}', part, cwd=self.dir)
        self.g.SETTINGS['publicRepos'] = ['o/up']
        self.g.PUBLIC_URL = self.remote
        main = self.git('rev-parse', 'main').strip()
        self.g.EXACT_AFTER = 1
        self.commit_in(part, 'new.txt', f'by {FAKE_NAME}\n', 'private')
        self.refused('git push origin main', cwd=part)
        self.commit('other.txt', 'other work\n', 'other')
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/other')
        self.refused('git push origin main', cwd=part)

        # Trace the actual object reads even when the lookup runs with a clean environment.
        trace = self.write('reads', '')
        run = subprocess.run

        def traced(cmd, **kwargs):
            if 'cat-file' in cmd:
                kwargs['env'] = dict(kwargs['env'], GIT_TRACE_PACK_ACCESS=trace)
            return run(cmd, **kwargs)

        with unittest.mock.patch.object(self.g.subprocess, 'run', side_effect=traced):
            self.assertEqual(self.g.public_tips(part), [main])
        with open(trace) as f:
            self.assertLessEqual(len(f.readlines()), 1)   # at most the one requested commit, never its tree

    def test_advertised_tips_in_a_worktree_and_a_clone_borrowing_its_objects(self):
        self.git('tag', '-a', 'v1', '-m', 'release')
        self.git('push', '-q', 'origin', 'v1')
        self.g.PUBLIC_URL = self.remote
        self.g.SETTINGS['publicRepos'] = ['o/up']
        tips = sorted(self.git('rev-parse', 'main', 'v1').split())
        work, shared = os.path.join(self.dir, 'work'), os.path.join(self.dir, 'shared:clone')
        self.git('worktree', 'add', '-q', '--detach', work)
        self.git('clone', '-q', '--shared', self.repo, shared, cwd=self.dir)
        for repo in (work, shared):
            with self.subTest(repo=repo):
                self.assertEqual(self.g.public_tips(repo), tips)

    def test_a_push_is_refused_when_the_temporary_folder_cannot_be_made(self):
        self.g.EXACT_AFTER = 1
        self.commit('new.txt', f'by {FAKE_NAME}\n', 'private')
        with unittest.mock.patch.object(tempfile, 'mkdtemp', side_effect=OSError('no room')):
            self.refused('git push origin main', cwd=self.repo, says='could not be read')
        self.refused('git push origin main', cwd=self.repo)

    def commit_in(self, where, name, text, msg):
        with open(os.path.join(where, name), 'w') as f:
            f.write(text)
        self.git('add', name, cwd=where)
        self.git('commit', '-qm', msg, cwd=where)

    def test_a_rebased_series_sends_only_what_is_new(self):
        """Does a series rebased onto a newer base (fork-follow's nightly shape: a rebase, not a merge) pass in one
        push when the remote has every file it sends, while a leaking file new in the rebase is still refused?"""
        self.git('checkout', '-q', '-b', 'up', 'main')
        self.git('checkout', '-q', 'main')
        self.commit('fork.txt', 'a' * 999 + '\n', 'fork one')
        self.commit('fork.txt', 'b' * 999 + '\n', 'fork two')
        self.git('push', '-q', 'origin', 'main')
        self.git('checkout', '-q', 'up')
        self.commit('up.txt', 'new upstream work\n' * 12, 'upstream')
        self.git('tag', 'v1')
        self.git('checkout', '-q', 'main')
        self.git('rebase', '-q', 'up')
        self.g.SETTINGS['maxPushBytes'] = 1500
        # a landing: more commits than PUBLIC_AFTER, and an upstream file too big to read unless proven public
        self.g.MAX_BLOB, self.g.PUBLIC_AFTER = 200, 1
        self.refused('git push -f origin main', cwd=self.repo, says='leakGuard.publicRepos')
        self.assertIn('too big', self.decide('git push -f origin main', cwd=self.repo))
        up = os.path.join(self.dir, 'gh', 'o', 'up')
        self.git('init', '-q', '--bare', up, cwd=self.dir)
        self.git('push', '-q', up, 'v1')
        self.g.PUBLIC_URL = os.path.join(self.dir, 'gh', '{}')
        self.g.SETTINGS['publicRepos'] = ['o/up']
        self.passes('git push -f origin main', cwd=self.repo)
        self.commit('leak.txt', f'by {FAKE_NAME}\n', 'new')
        self.refused('git push -f origin main', cwd=self.repo)

    def test_a_tracking_ref_proves_nothing_in_exact_mode(self):
        """When the new files are big (the exact walk), is a file a tracking ref holds that the remote does not list
        (a stale or hand-written ref) still read, and is it read whole when the remote cannot be asked?"""
        self.commit('leak.txt', f'by {FAKE_NAME}\n', 'private')
        self.git('update-ref', 'refs/remotes/origin/old', 'HEAD')   # never pushed
        self.git('reset', '-q', '--hard', 'origin/main')
        self.commit('filler.txt', 'x' * 200 + '\n', 'filler')
        self.commit('leak.txt', f'by {FAKE_NAME}\n', 'same file again')
        self.g.EXACT_AFTER = 100
        self.refused('git push origin main', cwd=self.repo)
        self.git('push', '-q', 'origin', 'refs/remotes/origin/old:refs/heads/old')   # now the remote lists it
        self.passes('git push origin main', cwd=self.repo)
        self.git('remote', 'set-url', 'origin', os.path.join(self.dir, 'gone.git'))   # no answer: nothing proven
        self.git('remote', 'set-url', '--push', 'origin', os.path.join(self.dir, 'gone.git'))
        self.refused('git push origin main', cwd=self.repo)

    def test_many_versions_of_a_file_are_read_by_their_distinct_lines(self):
        """Do many versions of one file (a rebased series edits the same big files again and again) count by their
        distinct text against maxPushBytes, and is a line one middle version adds and the next takes out still
        found, in any case and with a dotless i?"""
        lines = [f'line {i:04} of a long file\n' for i in range(100)]
        for i in range(5):
            lines[i] = f'edit {i}\n'
            self.commit('long.txt', ''.join(lines), f'edit {i}')
        self.g.SETTINGS['maxPushBytes'] = 5000   # 5 versions hold ~13 KB, ~2.7 KB of it distinct
        self.passes('git push origin main', cwd=self.repo)
        self.commit('long.txt', ''.join(lines) + f'by {FAKE_NAME.upper()}\n', 'a middle version')
        self.commit('long.txt', ''.join(lines), 'taken out again')
        self.refused('git push origin main', cwd=self.repo)
        # a regex across a line break still matches when one of its lines was seen before (made-up pattern)
        self.git('reset', '-q', '--hard', 'origin/main')
        self.write('private/leak-patterns', PATTERNS + 're:zed\\s+quux\n')
        self.commit('note.txt', 'Zed\nfoo\nZed\nQuux\n', 'note')
        self.refused('git push origin main', cwd=self.repo)
        self.g.CHUNK = 1   # the text is matched in pieces: each piece starts with the last line of the one before
        self.refused('git push origin main', cwd=self.repo)
        # the fast check finds what the case-blind regex finds, also a dotless i (casefold() keeps it)
        pats = leak.parse('Mia Bird\nre:z+\n')
        for text in ('MIA BIRD', 'm\u0131a b\u0131rd', 'M\u0130A BIRD', 'mia bird'):
            self.assertEqual(pats.first(f'by {text}.'), 1, text)
        self.assertIsNone(pats.first('Miabird, mia birds'))

    def test_many_versions_of_a_big_file_are_read_in_little_memory(self):
        """Does reading the versions of a 2 MB file a push sends hold about their bytes in memory, not many times
        them (the hook runs next to agent sessions)?"""
        import tracemalloc
        lines = [f'{i:06} ' + 'some words ' * 9 + '\n' for i in range(20_000)]
        lines[1:3] = ['naïve line\n', 'a \x00 byte\n']   # a wide character and a NUL: the costly case
        total = 0
        for i in range(6):
            lines[100 + i] = f'edit {i}\n'
            self.commit('big.txt', ''.join(lines), f'edit {i}')
            total += len(''.join(lines).encode())
        self.g.SETTINGS['maxPushBytes'] = total
        tracemalloc.start()
        try:
            why = self.decide('git push origin main', cwd=self.repo)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertIsNone(why)
        self.assertLess(peak, 3 * total)   # one copy of the versions, the distinct pairs, one chunk folded

    def test_a_push_too_big_or_slow_to_read_is_refused(self):
        """Is a file too big to read, or a push the guard runs out of time on, refused (never let through)?"""
        self.commit('big.txt', 'x' * 200 + '\n', 'big file')
        self.g.MAX_BLOB = 100
        self.refused('git push origin main', cwd=self.repo, says='too big')
        self.g.MAX_BLOB, self.g.BUDGET = 5_000_000, -1
        self.refused('git push origin main', cwd=self.repo, says='push in parts')
        # #1891: the entry's own timeout, less 30 s; an entry that does not name one keeps the old budget
        for said, want in (('600', 570), ('', 50), ('60', 50), ('nan', 50), ('1e9', 50)):
            with unittest.mock.patch.dict(os.environ, {'AGENT_GUARDS_HOOK_SECONDS': said}):
                self.assertEqual(self.g.hook_budget(50.0), want, said)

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

    def test_pushes_go_unread_only_to_a_listed_private_repo(self):
        """With leakGuard.privateRepos, does a push go unread only to a listed GitHub repo, and is one to a remote
        that is no GitHub repo, to a URL git rewrites, or after the same command changes the remote, read?"""
        self.commit('h.txt', f'{FAKE_NAME}\n', 'notes')
        self.private('o/private')
        self.refused('git push origin main', cwd=self.repo)   # a local bare repo: no listed one, read
        self.git('remote', 'add', 'gpub', 'https://github.com/o/public.git')
        self.git('remote', 'add', 'gpriv', 'git@github.com:o/private.git')
        self.refused('git remote set-url gpriv https://github.com/o/public.git && git push gpriv main',
                     cwd=self.repo, says='call of its own')
        self.refused('git push gpub main', 'git push https://github.com/O/public main',
                     'git -c remote.gpriv.url=https://github.com/o/public.git push gpriv main',
                     'GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.gpriv.pushurl '
                     'GIT_CONFIG_VALUE_0=https://github.com/o/public git push gpriv main', cwd=self.repo)
        self.passes('git push gpriv main', 'git push git@github.com:o/private.git main', 'cd . && git push gpriv main',
                    cwd=self.repo)
        self.git('config', 'remote.gpriv.pushurl', 'https://github.com/o/public.git')
        self.refused('git push gpriv main', cwd=self.repo)
        self.git('config', '--unset', 'remote.gpriv.pushurl')
        self.git('config', 'url.https://github.com/o/public.git.pushInsteadOf', 'git@github.com:o/private.git')
        self.refused('git push gpriv main', 'git push git@github.com:o/private.git main', cwd=self.repo)


    def test_a_push_next_to_harmless_steps_goes_unread_to_a_private_repo(self):
        """Major (code, state): a push to a listed private repo was read when the command named `config` anywhere
        (a path, a message) or ran git add or a build first. Do those pass, while a step that touches git's config or
        switches the branch a push with no remote uses refuses with "run the push in a call of its own", and does the
        hook then give no advice to take details out?"""
        self.commit('h.txt', f'{FAKE_NAME}\n', 'notes')
        self.private('o/private')
        self.git('remote', 'add', 'gpriv', 'git@github.com:o/private.git')
        self.git('remote', 'add', 'gpub', 'https://github.com/o/public.git')
        self.git('config', 'branch.main.remote', 'gpriv')
        self.git('branch', 'other')
        self.git('config', 'branch.other.remote', 'gpub')
        self.passes('git add config/app.yml && git push gpriv main', './gradlew build && git push gpriv main',
                    "git commit --allow-empty -m 'server config' && git push gpriv main",
                    'npm test > config.log; git push', 'git status && env GIT_TRACE=1 git push', cwd=self.repo)
        self.refused('git switch other && git push', 'git config remote.gpriv.url x && git push gpriv main',
                     'cp ../other.cfg .git/config && git push gpriv main', 'export GIT_DIR=x; git push gpriv main',
                     cwd=self.repo, says='call of its own')
        machine = fx.machine_file(self.dir, {'leakGuard': {'patternsFile': self.pfile, 'privateRepos': ['o/private']}})
        r = fx.run_hook('leak-guard', {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'session_id': 't',
                                       'tool_input': {'command': 'git config x.y z && git push gpriv main'},
                                       'cwd': self.repo}, machine)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn('call of its own', r.stderr)
        self.assertNotIn('Take the personal detail out', r.stderr)
        self.assertQuiet(r.stderr)

    def test_a_push_of_commits_the_same_command_makes_is_refused(self):
        """Blocker (code): `git commit -am x && git push` was judged by the commits that exist before it runs, so
        the new commit went out unread. Is a push after a step that makes or moves commits refused?"""
        with open(os.path.join(self.repo, 'a.txt'), 'w') as f:
            f.write(f'{FAKE_NAME}\n')
        self.refused("git commit -qam x && git push origin main", "git -C . commit -am x; git push",
                     'git pull && git push origin main', 'git tag v9 && git push origin v9',
                     cwd=self.repo, says='call of its own')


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
        """Does a post tool's call go unread only when each repo it names (repository, scope, url, key) is a listed
        private one, and is a value that does not parse, a projectId or no repo at all read?"""
        tool, body = 'mcp__t3-code__pull_request_update', {'title': 't', 'body': f'by {FAKE_NAME}'}
        self.private('o/private')
        pats = leak.load(self.pfile)
        for name, data in ((tool, dict(body, repository='o/private', number=2)),
                           (tool, dict(body, repository='o/private.git', number=2)),
                           ('mcp__t3-code__create_issue', dict(body, scope='o/private')),
                           ('mcp__t3-code__comment_on_issue', dict(body, url='https://github.com/o/private/issues/2')),
                           ('mcp__x__pull_request_update', dict(body, key='o/private#3')),
                           ('mcp__x__pull_request_update', dict(body, scope='o/private',
                                                                url='https://github.com/o/private'))):
            self.assertIsNone(self.g.decide_tool(name, data, pats), data)
        for data in (dict(body, repository='o/public'), dict(body, url='https://github.com/O/public/pull/2'), body,
                     dict(body, repository='o/public.git'),   # was taken for a private repo
                     dict(body, repository='o/private', url='https://github.com/o/public/pull/2'),
                     dict(body, url='https://github.com/o/private/pull/2', key='o/public#1'),
                     dict(body, repository='o/public/', url='https://github.com/o/private/pull/2'),   # no parse
                     dict(body, url='https://ghe.example.com/o/private/pull/2'),
                     dict(body, projectId='p1', url='https://github.com/o/private/pull/2'),
                     dict(body, key='ABC-12')):
            with self.subTest(data=data):
                why = self.g.decide_tool(tool, data, pats)
                self.assertIn('matches line 3', why or '')
                self.assertQuiet(why)
        self.assertIsNone(self.g.decide_tool(tool, {'repository': 'o/public', 'body': 'ok'}, pats))
        broken = leak.load(self.write('private/broken', 're:(\n'))
        self.assertIn('refused', self.g.decide_tool(tool, {'body': 'ok'}, broken) or '')

    def t3(self, threads=(), projects=(), bound=()):
        """A T3 home with these threads (id, project id, worktree or None) and projects (id, folder)."""
        home = os.path.join(self.dir, f't3-{len(os.listdir(self.dir))}')
        os.makedirs(os.path.join(home, 'userdata'))
        with contextlib.closing(sqlite3.connect(os.path.join(home, 'userdata', 'statev2.sqlite'))) as db, db:
            db.execute('CREATE TABLE projection_projects (project_id TEXT PRIMARY KEY, workspace_root TEXT, '
                       'deleted_at TEXT)')
            db.execute('CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT PRIMARY KEY, '
                       'project_id TEXT, deleted_at TEXT, payload_json TEXT)')
            db.execute('CREATE TABLE issue_tracker_bindings (project_id TEXT PRIMARY KEY)')
            db.executemany('INSERT INTO projection_projects VALUES (?, ?, NULL)', projects)
            db.executemany('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL, ?)',
                           [(t, p, json.dumps({'worktreePath': w})) for t, p, w in threads])
            db.executemany('INSERT INTO issue_tracker_bindings VALUES (?)', [(b,) for b in bound])
        return home

    def test_a_call_that_names_no_repo_goes_where_t3_sends_it(self):
        """T3 posts to the repo of the thread's checkout (a PR) or of its project's folder (an issue, a PR by number):
        such a call to a listed private repo was refused (#3129). Read when T3's own records do not make it sure."""
        self.private('o/private')
        pats = leak.load(self.pfile)
        private, tree = self.checkout('private'), self.checkout('tree')
        public = self.checkout('public', remotes=(('origin', 'git@github.com:o/public.git'),))
        two = self.checkout('two', remotes=(('origin', 'git@github.com:o/private.git'),
                                            ('upstream', 'git@github.com:o/public.git')))
        home = self.t3([('mine', 'p', None), ('tree', 'p', tree), ('fork', 'f', None), ('mixed', 'f', private),
                        ('out', 'p', public), ('two', 't', None), ('none', 'n', None), ('jira', 'j', None)],
                       [('p', private), ('f', public), ('t', two), ('n', self.dir), ('j', tree)], bound=['j'])
        text = {'title': 't', 'body': f'by {FAKE_NAME}'}
        pr, update, issue, comment = ('pull_request_create', text), ('pull_request_update', dict(text, number=2)), (
            'create_issue', text), ('comment_on_issue', {'key': '12', 'body': FAKE_NAME})
        every = (pr, update, ('pull_request_update', text), issue, comment)

        def why(call, thread=None, cwd=private, server='t3-code', **env):
            env = {'T3CODE_HOME': home, fx.guard_env.MACHINE_VAR: self.machine,
                   **({'T3CODE_THREAD_ID': thread} if thread else {}), **env}
            with unittest.mock.patch.dict(os.environ, env):
                return self.g.decide_tool(f'mcp__{server}__{call[0]}', call[1], pats, cwd)

        codex = {'PROVIDER_HOOKS': 'codex'}   # no thread id of its own: every thread and project of the folder counts
        by_project = ('create_issue', dict(text, projectId='p'))
        passes = [(c, dict(thread=t, cwd=public)) for c in every for t in ('mine', 'tree')]
        passes += [(c, dict(cwd=tree, server='t3-code-direct', **codex)) for c in (pr, update)]
        passes += [(by_project, dict(thread='fork')), (pr, dict(thread='jira')), (pr, dict(thread='mixed'))]
        for call, at in passes:
            with self.subTest(call=call, at=at):
                self.assertIsNone(why(call, **at))
        refused = [(c, dict(thread=t)) for c in every for t in ('fork', 'two', 'none', 'gone', None)]
        refused += [(c, dict(thread='mixed')) for c in every[1:]]   # a private checkout in the public fork's project
        refused += [(pr, dict(thread='out')), (issue, dict(thread='jira')), (comment, dict(thread='jira'))]
        refused += [(c, dict(thread='mine', **codex)) for c in every[1:]]   # `mixed` works in that folder too
        refused += [(c, dict(cwd=public, thread='mine', **codex)) for c in every]
        refused += [(c, dict(thread='mine', **{k: v})) for c in (pr, issue)
                    for k, v in (('GH_REPO', 'o/public'), ('GIT_DIR', public), ('T3CODE_HOME', self.dir))]
        refused += [(c, dict(thread='mine', server='other')) for c in every]   # not T3's tools
        refused += [((n, dict(d, **more)), dict(thread='mine')) for n, d, more in (
            (*pr, {'environmentId': 'e'}), (*pr, {'repository': 'o/public'}), (*issue, {'scope': 'o/public'}),
            (*comment, {'url': 'https://github.com/o/public/issues/1'}), (*comment, {'key': 'ABC-12'}),
            (*issue, {'projectId': 'f'}), (*issue, {'projectId': 'gone'}), (*issue, {'newField': 'x'}))]
        # T3 reads `repository` only next to `number`, and never for a new PR
        refused += [((n, dict(text, repository='o/private')), dict(thread='fork'))
                    for n in ('pull_request_create', 'pull_request_update')]
        for call, at in refused:
            with self.subTest(call=call, at=at):
                self.assertIn('matches line 3', why(call, **at) or '')
        self.private()   # an old or missing list: every post is read
        self.assertIn('matches line 3', why(pr, 'mine') or '')

    def test_the_hook_asks_t3_for_the_thread_it_runs_in(self):
        """The whole hook: T3's records are found through the environment T3 gives a thread, and only read."""
        private = self.checkout('private')
        home = self.t3([('mine', 'p', None)], [('p', private)])
        with open(os.path.join(home, 'userdata', 'statev2.sqlite'), 'rb') as f:
            before = f.read()
        machine = fx.machine_file(self.dir, {'leakGuard': {'patternsFile': self.pfile, 'privateRepos': ['o/private']}})
        event = self.event('mcp__t3-code__pull_request_create', {'title': 't', 'body': FAKE_NAME})
        for thread, code in (('mine', 0), ('gone', 2)):
            r = fx.run_hook('leak-guard', event, machine, env=dict(self.env, T3CODE_HOME=home, T3CODE_THREAD_ID=thread))
            self.assertEqual(r.returncode, code, r.stderr)
        self.assertEqual(os.listdir(os.path.join(home, 'userdata')), ['statev2.sqlite'])
        with open(os.path.join(home, 'userdata', 'statev2.sqlite'), 'rb') as f:
            self.assertEqual(f.read(), before)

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
        cli.leak_notes(self.pfile, notes, ['o/private'])
        self.assertIn('go unread only to o/private', ' '.join(notes))
        self.assertIn('leakGuard.publicRepos is empty', ' '.join(notes))   # a landing needs it: the note says so
        notes = []
        cli.leak_notes(self.pfile, notes, ['o/private'], ['o/up'])
        self.assertNotIn('publicRepos', ' '.join(notes))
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
