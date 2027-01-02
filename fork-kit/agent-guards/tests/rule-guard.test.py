#!/usr/bin/env python3
"""Tests of fork-kit/agent-guards/bin/rule-guard (the Claude Code PreToolUse hook for the written rules that cost a lot
when broken once, #1220): a CI-skip marker in a commit message, `git stash` in a shared worktree, a T3 CLI that is not
the running server's, a write to the upstream repo, a whole-repo knip or test run, an unquoted heredoc with backticks,
a recursive rm of a path with an unguarded variable, reading a secrets or
key file (Bash, and the Read and Grep tools; #870), a new issue without its labels (#1255) or close to one the repo has
(#1769).
The guard is loaded with no machine file (the defaults: no upstream repo, no T3 binary) and, in Configured, with one.
The real git runs in temporary repositories (no network). Its settings entry is tested in wiring.test.py; the fast
path in fast.test.py.

  python3 -I -B fork-kit/agent-guards/tests/rule-guard.test.py
"""
import datetime, glob, json, os, shutil, stat, subprocess, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402

HOOK = os.path.join(fx.BIN, 'rule-guard')
# The guard learns the server's binary from the T3 home a T3 CLI opens: an empty one here, never the machine's own.
os.environ['T3CODE_HOME'] = tempfile.mkdtemp(prefix='rule-guard-t3home-')
G = fx.load_hook('rule-guard')
UP, FORK = 'example-up/repo', 'example-fork/repo'

# (rule, command): each refused with the defaults (no machine file)
REFUSED = [
    ('wideSearch', 'find / -xdev -name report | head'),
    ('wideSearch', 'bfs -j2 /etc /home/. -maxdepth 4 &'),
    ('wideSearch', 'sudo --user root nice -n 10 ionice -c 3 env A=b timeout 30 heavy --kind test bash -c "find //"'),
    ('wideSearch', "timeout 60 ssh host 'timeout 5 find /Users/ -type f'"),
    ('wideSearch', "ssh host bash <<'EOF'\ncd / && grep -rn needle .\nEOF"),
    ('wideSearch', 'cd / && find -name report'),
    ('wideSearch', r'find / -exec echo -maxdepth 2 \;'),
    ('wideSearch', 'grep -R -e needle -- /home/'),
    ('wideSearch', 'grep --recursive needle /Users'),
    ('wideSearch', 'rg --files /'),
    ('wideSearch', 'rg -g "*.md" -d4 needle /home'),
    ('wideSearch', 'fd --max-depth=4 needle /Users'),
    ('wideSearch', 'ag needle /'),
    ('ciSkip', "git commit -m 'fix the thing [skip ci]'"),
    ('ciSkip', 'git commit -m "fix" -m "body [ci skip]"'),
    ('ciSkip', 'git commit -am "x [CI SKIP]"'),
    ('ciSkip', "git commit -am'x [no ci]'"),
    ('ciSkip', "git commit --message='x [skip actions]'"),
    ('ciSkip', "git commit --message 'x [actions skip]'"),
    ('ciSkip', "git commit -m 'subject' -m 'skip-checks: true'"),
    ('ciSkip', "git commit --amend -m 'x [skip ci]'"),
    ('ciSkip', "git -C /tmp commit -m 'x [skip ci]'"),
    ('ciSkip', "git merge -m 'merge main [skip ci]' main"),
    ('ciSkip', "git commit-tree HEAD^{tree} -p HEAD -m 'x [skip ci]'"),
    # quoted in prose still skips: GitHub reads the whole message
    ('ciSkip', 'git commit -m "$(cat <<\'EOF\'\nguards: one more\n\nNo `[skip ci]` marker is written here.\nEOF\n)"'),
    ('ciSkip', "git commit -F - <<'EOF'\nsubject\n\nbody [skip ci]\nEOF"),
    ('ciSkip', "printf 'subject [no ci]\\n' | git commit -F -"),
    ('ciSkip', "gh pr merge 12 --squash --subject 'x [skip ci]'"),
    ('ciSkip', "gh pr merge 12 --squash -b 'body [skip ci]'"),
    ('ciSkip', "bash -c \"git commit -m 'x [skip ci]'\""),
    ('ciSkip', "sudo -u someone git commit -m 'x [skip ci]'"),
    ('ciSkip', 'git commit -m "x [skip"\' ci]\''),                   # the marker split across quotes
    ('ciSkip', "git commit -m x --trailer 'skip-checks: true'"),
    ('ciSkip', 'git commit -m x --trailer=skip-checks:true'),
    ('ciSkip', "git commit --mess 'x [skip ci]'"),                     # git takes a unique prefix of an option
    ('ciSkip', "git commit --me='x [skip ci]'"),
    # a message file written in the same command: its new text, not what is (or is not) on disk yet
    ('ciSkip', "cat > /nonexistent-rule-guard/m <<'EOF'\nx [skip ci]\nEOF\ngit commit -F /nonexistent-rule-guard/m"),
    ('ciSkip', "printf 'x [no ci]\\n' > /nonexistent-rule-guard/m && git commit --file=/nonexistent-rule-guard/m"),
    ('ciSkip', "echo 'x [skip ci]' | tee /nonexistent-rule-guard/m >/dev/null; git commit -F /nonexistent-rule-guard/m"
     ),
    ('ciSkip', "git -c alias.ci=commit ci -m 'x [skip ci]'"),
    ('gitStash', 'git stash'),
    ('gitStash', 'git stash -u'),
    ('gitStash', 'git stash push -m wip'),
    ('gitStash', 'git stash save wip'),
    ('gitStash', 'git stash pop'),
    ('gitStash', 'git stash apply stash@{0}'),
    ('gitStash', 'git stash drop'),
    ('gitStash', 'git stash clear'),
    ('gitStash', 'git -C ~/work/x stash'),
    ('gitStash', 'cd ~/work/x && git stash && git pull && git stash pop'),
    ('gitStash', "bash -c 'git stash'"),
    ('gitStash', 'out=$(git stash)'),
    ('gitStash', 'env A=b timeout 30 git stash'),
    ('gitStash', 'env --unset A --chdir /tmp git stash'),   # env's long flags that take a value
    ('gitStash', 'git stash -m list'),                 # a push with the message "list"
    ('gitStash', 'git ls-files -m | xargs git stash push --'),
    ('gitStash', 'xargs -I{} git stash push {} < files.txt'),
    ('gitStash', "find . -name '*.ts' -exec git stash push {} \\;"),
    ('gitStash', 'find . -execdir git stash push {} +'),
    ('gitStash', 'git -c alias.st=stash st'),
    ('gitStash', "git -c 'alias.wip=!git stash' wip"),
    ('gitStash', '(( x <<= 1 ))\ngit stash'),        # arithmetic, not a heredoc that eats the next line
    ('gitStash', 'echo $((1 << 3))\ngit stash'),
    ('gitStash', 'for ((i = 1; i << 2; i++)); do :; done\ngit stash'),
    ('gitStash', "ssh host 'cd repo && git stash'"),
    ('gitStash', 'ssh -p 22 host git stash'),
    ('t3Cli', 't3 serve'),
    ('t3Cli', 't3'),
    ('t3Cli', '/usr/local/bin/t3 pair'),
    ('t3Cli', '~/.local/bin/t3 --version --port 1'),
    ('t3Cli', 'npx t3'),
    ('t3Cli', 'npx -y t3@latest serve'),
    ('t3Cli', 'bunx t3 pair'),
    ('t3Cli', 'pnpm dlx t3'),
    ('t3Cli', 'npm exec t3 -- serve'),
    ('t3Cli', 'sudo -u someone t3 pair'),
    ('t3Cli', "bash -lc 't3 serve'"),
    ('heavy', 'npx knip'),
    ('heavy', 'knip'),
    ('heavy', 'knip --production'),
    ('heavy', 'vp exec knip'),
    ('heavy', 'vp run knip'),
    ('heavy', 'vp run knip:check:exports'),
    ('heavy', 'vp test'),
    ('heavy', 'vp test run'),
    ('heavy', 'vp test run --reporter=dot'),
    ('heavy', 'vp run -r test'),
    ('heavy', 'vp run --recursive test'),
    ('heavy', 'vp run -r typecheck'),
    ('heavy', 'vp check'),
    ('heavy', 'cd ~/work/x && vp i && vp test run'),
    ('heavy', 'nice -n 10 vp run -r test'),
    ('heavy', 'pnpm knip'),
    ('heavy', 'pnpm run knip'),
    ('heavy', 'pnpm run knip:check'),
    ('heavy', 'npm run knip'),
    ('heavy', 'vp run -r --cache --concurrency-limit 4 typecheck'),   # flags between the row's words
    ('heavy', 'vp run --cache -r test'),
    ('heavy', 'vp test --reporter dot run'),
    ('heavy', 'vp test --reporter verbose'),                         # a flag's value is no filter
    ('heavy', 'vp run -r test --reporter verbose'),
    ('heavy', 'vp test run --config vitest.config.ts --reporter dot'),
    ('heavy', 'knip --reporter json'),
    ('heredoc', 'cat > /tmp/brief.md <<EOF\nRun `vp test run <file>` first.\nEOF'),
    ('heredoc', 'cat > /tmp/brief.md <<-EOF\n\tRun `ls`.\n\tEOF'),
    ('heredoc', 'tee /tmp/b.md >/dev/null <<END\nthe `x` word\nEND'),
    ('heredoc', 'gh issue comment 5 --body "$(cat <<EOF\nsee `facts`\nEOF\n)"'),
    ('heredoc', "bash -c 'cat > b.md <<EOF\nuse `vp`\nEOF'"),
    # #870: recursive rm of a path with a variable that may be empty
    ('rmVar', 'rm -rf $WT'),
    ('rmVar', 'rm -rf "$WT/build"'),
    ('rmVar', 'rm -fr "${WT}/build"'),
    ('rmVar', 'rm -r -f "$1"'),
    ('rmVar', 'rm --recursive --force -- "$dir"'),
    ('rmVar', 'rm -Rf "${WT%/}"'),
    ('rmVar', 'rm -rf "${A:?}/$B"'),                  # one guarded, one not
    ('rmVar', 'rm -rf "${WT:-}"'),                    # a default that is empty
    ('rmVar', "bash -c 'rm -rf \"$TMP/x\"'"),
    ('rmVar', 'sudo rm -rf "$HOME/.cache/x"'),
    ('rmVar', 'for d in a b; do rm -rf "$d"; done'),
    # #870: secrets and keys are not printed into a transcript
    ('secretRead', 'cat .env'),
    ('secretRead', 'cat ./apps/server/.env.local'),
    ('secretRead', 'head -n 5 prod.env'),
    ('secretRead', 'cat ~/.ssh/id_ed25519'),
    ('secretRead', 'less "$HOME/.ssh/id_rsa"'),
    ('secretRead', 'cat ~/.ssh/deploy_key'),
    ('secretRead', 'grep TOKEN .env'),
    ('secretRead', 'rg -n KEY apps/web/.env.production'),
    ('secretRead', 'tail -f server.key'),
    ('secretRead', 'base64 tls/cert.pem'),
    ('secretRead', 'xxd store.p12'),
    ('secretRead', 'cat ~/.netrc'),
    ('secretRead', 'cat ~/.git-credentials'),
    ('secretRead', 'cat ~/.aws/credentials'),
    ('secretRead', 'cat ~/.config/gh/hosts.yml'),
    ('secretRead', 'cat .env*'),
    ('secretRead', 'sed -n 1,5p .env'),
    ('secretRead', "awk -F= '{print $1}' .env"),
    ('secretRead', 'jq . < .env.json'),
    ('secretRead', 'export $(cat .env | xargs)'),
    ('secretRead', "ssh host 'cat ~/.ssh/id_rsa'"),
    ('rmVar', 'rm --rec -f "$WT/x"'),                                # GNU takes a unique prefix of --recursive
    ('rmVar', 'rm --recur --force "$WT/x"'),
    ('rmVar', 'rm --r "$WT"'),
    ('rmVar', "trap 'rm -rf \"$X\"' EXIT"),
    ('rmVar', 'bash -c "rm -rf $WT/x"'),                             # the outer shell expands it first
    ('rmVar', "sh -c \"rm -rf \\\"$WT/x\\\"\""),
    ('rmVar', 'echo "$WT/x" | xargs rm -rf'),
    ('rmVar', 'tmp=$(mktemp -d); rm -rf "$tmp/x"'),                  # `;`: an empty tmp still runs rm
    ('rmVar', 'tmp=$(mktemp -d) && tmp=$OTHER && rm -rf "$tmp"'),    # set again
    ('secretRead', 'cat .ENV'),                                      # a case-insensitive disk opens .env
    ('secretRead', 'cat .Env.local'),
    ('secretRead', 'cat ~/.SSH/ID_RSA'),
    ('secretRead', 'cat .env~'),
    ('secretRead', 'cat .env.bak'),
    ('secretRead', 'cat private.key.bak'),
    ('secretRead', 'cat ~/.ssh/id_ed25519.orig'),
    ('secretRead', 'cat {.env,x}'),
    ('secretRead', 'cat .e{nv,x}'),
    ('secretRead', 'cat .e*'),
    ('secretRead', 'cat .en?'),
    ('secretRead', 'cat .[e]nv'),
    ('secretRead', 'cat .*'),
    ('secretRead', 'cat *.pe?'),
    ('secretRead', 'head ~/.aws/cred*'),
    ('secretRead', 'cat ~/.ssh/*'),
    ('secretRead', 'cp .env /dev/stdout'),
    ('secretRead', 'cp ~/.ssh/id_rsa /dev/fd/1'),
    ('secretRead', 'dd if=.env'),
    ('secretRead', 'dd if=.env of=/dev/stderr'),
    ('secretRead', 'tee < .env'),
    ('secretRead', 'tr a a < .env'),
    ('secretRead', 'echo "$(<.env)"'),
    ('secretRead', 'echo "$(< ~/.ssh/id_rsa)"'),
    ('secretRead', 'rev .env'),
    ('secretRead', 'expand .env'),
    ('secretRead', 'pr .env'),
    ('secretRead', 'iconv -f utf-8 .env'),
    ('secretRead', 'zcat .env.gz'),
    ('secretRead', 'grep -f .env notes.txt'),                        # the patterns file is read
    ('secretRead', 'grep -e x .env'),
    ('secretRead', 'rg --regexp=x .env'),
    ('secretRead', "jq -n --rawfile s .env '$s'"),
    ('secretRead', 'yq .env'),                                       # yq FILE alone reads it
    ('secretRead', "awk -F = '{print $2}' .env"),
    ('secretRead', 'sed -e p .env'),
    # the defaults of ruleGuard.sharedUnits: also through each way to freeze or stop a unit in place
    ('unitFreeze', 'systemctl --user kill -s STOP ci.slice'),
    ('unitFreeze', 'busctl --user call org.freedesktop.systemd1 /org/freedesktop/systemd1 '
                   'org.freedesktop.systemd1.Manager FreezeUnit s heavy.slice'),
    ('unitFreeze', 'echo 1 | sudo tee /sys/fs/cgroup/system.slice/ci.slice/cgroup.freeze'),
    ('unitFreeze', 'systemd-run --user --unit x --slice app.slice systemctl --user freeze ci-runners.slice'),
    ('unitFreeze', 'systemctl -C cap kill -sSIGSTOP example-merge-queue-runner'),   # no suffix: a .service
    ('unitFreeze', 'systemctl kill --signal=19 "$UNIT"'),
    ('unitFreeze', 'ssh box systemctl --user kill --sig "$S" heavy.slice'),
    ('unitFreeze', 'busctl --user call org.freedesktop.systemd1 /org/freedesktop/systemd1/unit/ci_2eslice '
                   'org.freedesktop.systemd1.Unit Freeze'),
    ('unitFreeze', 'dbus-send --session --print-reply --dest=org.freedesktop.systemd1 /org/freedesktop/systemd1 '
                   'org.freedesktop.systemd1.Manager.KillUnit string:ci.slice string:all int32:19'),
    ('unitFreeze', 'cd /sys/fs/cgroup/heavy.slice && echo 1 > cgroup.freeze'),
    # #2387: a re-run outside ci_rerun, which refuses a red on the known-failing list
    ('ciRerun', 'gh run rerun 123 --failed'),
    ('ciRerun', 'gh -R o/r run rerun 123'),
    ('ciRerun', 'gh run rerun --job 456'),
    ('ciRerun', 'gh api -X POST repos/o/r/actions/runs/123/rerun-failed-jobs'),
    ('ciRerun', 'gh api --method POST repos/o/r/actions/jobs/456/rerun'),
    # #2387: a cancel of runs found by a workflow's name (two workflows may share one)
    ('runCancel', 'gh run list -w "Fork tests" -s in_progress --json databaseId -q ".[].databaseId" | xargs -n1 gh run cancel'),
    ('runCancel', 'for id in $(gh run list --workflow=CI --json databaseId -q ".[].databaseId"); do gh run cancel "$id"; done'),
    ('runCancel', 'id=$(gh run list -w "Fork tests" -L1 --json databaseId -q ".[0].databaseId"); gh api -X POST repos/o/r/actions/runs/$id/cancel'),
    # #2389: a sed address that may be empty changes every line
    ('sedVar', 'sed -i "${n}s/a/b/" notes.txt'),
    ('sedVar', 'sed -e "$n d" notes.txt > notes.new'),
    ('sedVar', 'n=$(grep -n x f | cut -d: -f1); sed -ni"" "${n},$((n+2))p" f'),
    ('sedVar', 'sed --in-place --expression="${LINE}d" f'),
    # #2646: a MariaDB/MySQL whose /var/lib/mysql is an anonymous volume (no mount there, or an anonymous one)
    ('dbVolume', 'docker run -d --name x -e MARIADB_DATABASE=t mariadb:11.4'),
    ('dbVolume', 'docker container create mysql:8'),
    ('dbVolume', 'sudo docker --context c run -dit --rm -eMARIADB_ROOT_PASSWORD=x docker.io/library/mariadb:11 --innodb-buffer-pool-size=32M'),
    ('dbVolume', 'docker run -d -v /var/lib/mysql mariadb:11'),
    ('dbVolume', 'docker run -d --mount=type=volume,dst=/var/lib/mysql/ mysql/mysql-server:8.0'),
    ('dbVolume', 'ssh host docker run -d mariadb mariadbd --skip-name-resolve'),   # the volume lands on that disk
]

# passes with the defaults: what only mentions a command, the read-only forms, narrowed runs, quoted heredocs
PASSED = [
    'find / -maxdepth 3 -type d',
    "ssh host 'bfs /home -maxdepth 0'",
    'rg --files --max-depth=3 /Users',
    'fd -d2 needle /home',
    'find /home/example/project /etc /usr/lib -path /',
    'git grep -n needle',
    'grep needle /',
    'grep -r / /etc',
    'grep -e-r needle /',
    'rg /home .',
    'find . -name report | grep /Users',
    'cd / && find /etc',
    'echo "find /"',
    "git commit -m 'avoid grep -R needle /home'",
    "cat > notes <<'EOF'\nfind /\nEOF",
    # #2646: a tmpfs, a named volume or host folder there; a client from the image; other images; only a mention
    'docker run -d --tmpfs /var/lib/mysql:size=192m mariadb:11 --innodb-log-file-size=16M',
    'docker run -d --mount type=tmpfs,destination=/var/lib/mysql mariadb:11',
    'docker run -d -v dbdata:/var/lib/mysql mariadb:11',
    'docker run -d --mount type=bind,src=/srv/db,dst=/var/lib/mysql mariadb:11',
    'docker run -d -v "$D:/var/lib/mysql" mariadb:11',              # a source in a variable: not anonymous
    'docker run -d -v "$V" mariadb:11',                              # not known: passes, as the other rules do
    'docker run --rm mariadb:11 mariadb-dump -h db -u root game',
    'docker run --rm -it mariadb:11 mysql -h 10.0.0.1',
    'docker run --rm mariadb:11 --version',
    'docker run -d postgres:16',
    'docker compose up -d db',
    "git commit -m 'docker run -d mariadb:11'",
    "cat > notes.md <<'EOF'\ndocker run -d mariadb:11\nEOF",
    "grep -n 'docker run -d mariadb' notes.md",
    'gh run list -w fork-tests.yml -s in_progress --json databaseId -q ".[].databaseId" | xargs -n1 gh run cancel',
    'gh run list --workflow=.github/workflows/ci.yaml -L1 --json databaseId | jq .; gh run cancel 123',
    'gh run cancel 123',
    'gh run list -w "Fork tests" --json conclusion',
    'gh run rerun --help',
    'gh api repos/o/r/actions/runs/123',
    'echo "gh run rerun 123 --failed"',
    'git commit -m "fix the thing"',
    'git commit -m "say what the CI skip marker does"',
    'git commit -m "skip-checks are off"',
    'echo "[skip ci]"',
    'grep -rn "skip ci" .',
    "git log --grep '[skip ci]'",
    "gh pr create --title x --body 'never write [skip ci] here'",   # a PR body does not skip CI
    'git commit --amend --no-edit',
    'git stash list',
    'git stash show -p stash@{0}',
    'git stash create',
    'echo "git stash"',
    'grep -n "git stash" AGENTS.md',
    "git commit -m 'do not git stash'",
    'git status && git diff',
    'echo t3',
    'ls ~/.t3',
    't3 --version',
    't3 --help',
    '/usr/local/bin/t3 -h',
    't3-capacity 2048 && vp test run a.test.ts',
    'vp test run apps/web/src/x.test.ts',
    'vp test run apps/server/src/a.test.ts apps/server/src/b.test.ts',
    'vp test src/x.test.ts',
    'vp run check:changed',
    'vp run fmt',
    'vp run test:cached',
    'vp run --filter @t3tools/web test',
    'knip --workspace apps/web',
    'knip -W apps/web',
    'knip --workspace=apps/web',
    'vp run knip -- --workspace apps/web',
    'vp check apps/web/src/x.ts',
    'vp i',
    'echo "vp run -r test is for CI"',
    "cat > /tmp/brief.md <<'EOF'\nRun `vp test run <file>` first.\nEOF",
    'cat > /tmp/brief.md <<"EOF"\nRun `ls`.\nEOF',
    'cat > /tmp/brief.md <<\\EOF\nRun `ls`.\nEOF',
    'cat > /tmp/b.md <<EOF\ntoday: $(date)\nEOF',
    'cat > /tmp/b.md <<EOF\nan escaped \\` backtick\nEOF',
    "cat > /tmp/b.md <<'EOF'\ncat <<X\n`ls`\nX\nEOF",   # a heredoc inside a quoted one is text
    "cat > /tmp/b.md <<'EOF'\ngit stash\nt3 serve\nvp test\ngit commit -m 'x [skip ci]'\nEOF",
    'cat <<< "`ls`"',
    '# git stash\nls',
    'git push origin HEAD',
    'gh pr create -R example-up/repo --title x --body y',   # no upstream repo set: that rule does nothing
    'git stash --help',
    'git stash -h',
    'git stash list --oneline',
    "git commit -m x --trailer 'Co-authored-by: a <a@example.com>'",
    '(( x <<= 1 ))\necho `date`',
    'echo $((1 << 3))\necho `date`',
    "ssh host 'cd repo && vp test run'",                    # runs on another machine: heavy and t3Cli do not apply
    'ssh host t3 serve',
    "ssh -i key host 'npx knip'",
    'vp run -r --filter @t3tools/web test',
    'vp run --filter @t3tools/web -r typecheck',
    'vp test src/x.test.ts run',
    'vp run typecheck',                                     # /tmp holds no package.json: no script to look up
    'vp test --help',                                       # help runs nothing
    'vp check --help',
    'vp test -h',
    'knip --help',
    'vp run -r test --help',
    'vp test --reporter verbose src/x.test.ts',
    'vp test --coverage src/x.test.ts',                     # a flag with no value: the file after it narrows
    'vp check --fix apps/web/src/x.ts',
    # #870: reading a PR, a local merge, help and the conveyor's label pass
    'gh pr view 12',
    'gh pr checks 12',
    'gh pr merge --help',
    'gh pr update-branch -h',
    'gh pr merge 12 --disable-auto',                      # takes auto-merge off: merges nothing
    'gh pr edit 12 --add-label fork:merge-ready',
    'gh api repos/o/r/pulls/12/merge',                    # GET: is it merged?
    'git merge origin/main',
    'echo "gh pr merge 12"',
    # owner 12-19: agents merge by hand again (prMerge removed), in any form
    'gh pr merge 12 --squash',
    'gh pr merge 2318 -R o/r --admin --squash',
    'gh -R o/r pr merge 12 --auto --squash',
    'gh pr update-branch 12',
    'gh api -X PUT repos/o/r/pulls/12/merge -f merge_method=squash',
    "gh api graphql -f query='mutation { mergePullRequest(input: {pullRequestId: \"x\"}) { x } }'",
    "gh alias set m 'pr merge'",
    # #870: rm with no variable, a guarded one, or not recursive
    'rm -rf build dist',
    'rm -rf "${WT:?}/build"',
    'rm -rf "${WT:?no worktree}"',
    'rm -rf /tmp/x.$$',                                   # the shell's pid is never empty
    "rm -rf '$WT'",                                       # single quotes: no variable
    'rm -f "$LOG"',                                       # not recursive: one file at most
    'rm "$F"',
    'echo rm -rf "$WT"',
    'rm -rf "$(mktemp -d)"',                              # not covered: a command's output, not a variable
    # #870: templates, public keys, names only, loading without printing
    'cat .env.example',
    'cat apps/web/.env.sample',
    'cat .env.template',
    'cat ~/.ssh/id_ed25519.pub',
    'cat ~/.ssh/known_hosts',
    'cat ~/.ssh/config',
    'ls -la ~/.ssh',
    'test -f .env && echo yes',
    'grep -q ^TOKEN= .env',
    'grep -c TOKEN .env',
    'grep -l TOKEN .env apps/web/.env',
    'set -a; . ./.env; set +a',
    'source .env',
    'cp .env.example .env',
    'echo "FOO=1" >> .env',
    'chmod 600 ~/.ssh/id_ed25519',
    'cat README.md environment.ts',
    'cat src/keyboard.ts src/env.ts',
    'grep -rn TOKEN docs',
    'cat "$F"',                                           # a file it cannot know
    # #870 fix round 1: what the new parts must still pass
    'gh -R o/r pr view 12',
    'gh --repo=o/r pr checks 12',
    'gh -R o/r issue list',
    'gh -R o/r pr merge 12 --disable-auto',
    'gh pr -R o/r merge --help',
    'gh --help',
    "gh api graphql -f query='query { viewer { login } }'",
    "gh api graphql -F owner=\"$OWNER\" -f query='query($owner: String!) { user(login: $owner) { id } }'",
    "gh api graphql -f query='mutation { disablePullRequestAutoMerge(input: {}) { x } }'",
    "gh api graphql --input - <<'EOF'\n{\"query\": \"query { viewer { login } }\"}\nEOF",
    "gh alias set co 'pr checkout'",
    'gh alias list',
    'gh api repos/o/r/merges',                            # GET: nothing merged
    'gh api repos/o/r/pulls/12',
    'gh api -X PATCH repos/o/r/issues/$N -f state=closed',   # a variable where no merge path can be
    "grep -rn 'process.env' apps/server/src",
    'grep -rn "process.env" apps/',
    "rg 'import.meta.env' apps/web/src",
    "rg 'import.meta.env'",
    'rg -n process.env apps/server/src',
    'grep -rn id_rsa docs/',
    'grep -n id_rsa docs/ssh.md',
    "grep -rn 'tls.key' src",
    'grep -rn "server.key" docs',
    'grep -e .env -r src',
    'grep --regexp=.env -r src',
    'rg -g "*.ts" process.env src',
    'grep -A 3 .env README.md',
    "awk '/process.env/' a.ts",
    "sed 's/old.env/new.env/' build.sh",
    "sed -n '/.env/p' README.md",
    'jq .env package.json',
    "jq -r '.scripts.env' package.json",
    "jq --arg k .env '.[$k]' package.json",
    'cat .gitignore | grep .env',
    'look .env words.txt',
    'tmp=$(mktemp -d) && rm -rf "$tmp"',
    'tmp="$(mktemp -d)" && cd x && rm -rf "$tmp/build"',
    'rm -rf "$PWD/x"',
    'rm -rf "${PWD}/build"',
    'rm --dir "$X"',                                      # not recursive
    "trap 'rm -rf \"${TMP:?}\"' EXIT",
    'cat apps/web/.env.d.ts',                              # a TypeScript declaration, no env file
    'cat {a,b}.ts',
    'echo x | tee out.txt',
    'echo KEY=1 | tee -a .env',                            # tee writes it, prints only what it is given
    'tr a-z A-Z < notes.txt',
    'cp .env.example .env',
    'cp .env /tmp/backup.env',                            # a copy, not printed (a copy read later: not covered)
    'dd if=.env of=/tmp/x',
    'cat ~/.ssh/*.pub',
    'cat *',                                              # nearly all glob: not judged
    'systemctl --user thaw ci.slice heavy.slice',         # unitFreeze: the way back passes
    'systemctl --user status ci.slice; systemctl --user kill -s TERM ci.slice; systemctl kill -s STOP my.service',
    'echo 0 > /sys/fs/cgroup/ci.slice/cgroup.freeze; cat /sys/fs/cgroup/heavy.slice/cgroup.freeze',
    'busctl --user call org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager '
    'KillUnit ssi my.service all "$SIG"',
    "git commit -m 'guards: no more systemctl --user freeze ci.slice'",
    "sed -i '$s/a/b/' notes.txt",                         # sedVar: in single quotes `$` is the last line
    'sed -i "\\$d" notes.txt',
    'sed -i "${n:?}s/a/b/" notes.txt',                    # guarded: the shell stops when it is empty
    'sed -n "${n}p" notes.txt; sed "${n}d" notes.txt > /dev/null',   # prints only: nothing is changed
    'sed -n "1,${#x}p" notes.txt; sed "s/$x/y/" notes.txt; sed -i "/$x/d" notes.txt',   # no address variable
]


class Rules(unittest.TestCase):

    def test_each_rule_refuses_its_pattern_with_the_reason_and_the_fix(self):
        words = {'wideSearch': 'git grep', 'ciSkip': 'CI-skip marker', 'gitStash': 'git stash',
                 't3Cli': 'T3 CLI', 'heavy': 'whole',
                 'heredoc': 'unquoted heredoc', 'rmVar': ':?}',
                 'secretRead': 'secret', 'unitFreeze': 'root causes only', 'ciRerun': 'ci_rerun',
                 'runCancel': 'workflow file', 'sedVar': 'every line', 'dbVolume': '--tmpfs /var/lib/mysql:size=192m'}
        for rule, cmd in REFUSED:
            with self.subTest(cmd=cmd):
                why = G.decide(cmd, '/tmp')
                self.assertIsNotNone(why, cmd)
                self.assertTrue(why.startswith('Refused by rule-guard: '), why)
                self.assertIn(words[rule], why)

    def test_github_is_asked_with_the_login_gh_has(self):
        """#3076: a loop of anonymous reads used up the 60 an hour that the update jobs behind the address share."""
        api = 'https://api.github.com'
        refused = (f'for r in a/b c/d; do curl -s -m 20 {api}/repos/$r | jq .name; done',
                   f'f(){{ curl -s "{api}/repos/x/$1"; }}; f y',
                   f'curl -sH "Accept: application/json" --user-agent me {api}/search/issues?q=x',
                   f"ssh host 'curl -s {api}/repos/a/b'", 'wget -qO- api.github.com/repos/a/b')
        passed = (f'curl -s {api}/rate_limit', f'curl -s -H "Authorization: Bearer $T" {api}/user',
                  f'curl -sH "$AUTH" {api}/user', f'curl $OPTS {api}/user', f'curl -su me:x {api}/user',
                  f'printf x | curl -K - {api}/user', 'curl -s https://raw.githubusercontent.com/a/b/main/x',
                  'gh api repos/a/b', f"grep -n '{api}/repos' x.py")
        with tempfile.TemporaryDirectory() as d:
            env = {'HOME': d, 'PATH': os.environ['PATH']}
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertIsNone(G.decide(refused[0], '/tmp'))        # no gh login: nothing better to offer
                os.makedirs(os.path.join(d, '.config/gh'))
                open(os.path.join(d, '.config/gh/hosts.yml'), 'w').close()
                for cmd in refused:
                    with self.subTest(cmd=cmd):
                        self.assertIn('`gh api ', G.decide(cmd, '/tmp') or '')
                for cmd in passed:
                    with self.subTest(cmd=cmd):
                        self.assertIsNone(G.decide(cmd, '/tmp'))

    def test_text_that_only_mentions_a_command_passes(self):
        for cmd in PASSED:
            with self.subTest(cmd=cmd):
                self.assertIsNone(G.decide(cmd, '/tmp'), cmd)

    def test_a_message_file_is_read(self):
        with tempfile.TemporaryDirectory() as d:
            for text, want in (('subject\n\nbody [skip ci]\n', True), ('subject\n\nbody\n', False)):
                with open(os.path.join(d, 'msg.txt'), 'w') as f:
                    f.write(text)
                for cmd in ('git commit -F msg.txt', f'git commit --file={d}/msg.txt', f'git -C {d} commit -F msg.txt'):
                    with self.subTest(cmd=cmd, want=want):
                        self.assertEqual(G.decide(cmd, d) is not None, want)
                why = G.decide('gh pr merge 3 --squash --body-file msg.txt', d)   # the squash commit's message
                self.assertEqual(why is not None and 'CI-skip marker' in why, want, why)
            self.assertIsNone(G.decide('git commit -F missing.txt', d))   # nothing to read: no marker found
            with open(os.path.join(d, 'msg.txt'), 'w') as f:
                f.write('subject [skip ci]\n')
            for cmd in ('cat msg.txt | git commit -F -', 'git commit -F - < msg.txt', 'cat < msg.txt | git commit -F -',
                        'git commit -F /dev/stdin <msg.txt'):
                with self.subTest(cmd=cmd):
                    self.assertIsNotNone(G.decide(cmd, d), cmd)
            # an old file at a reused path: the text the command writes there is what counts
            for cmd in ("printf 'clean\\n' > msg.txt && git commit -F msg.txt",
                        "cat > msg.txt <<'EOF'\nclean\nEOF\ngit commit -F msg.txt"):
                with self.subTest(cmd=cmd):
                    self.assertIsNone(G.decide(cmd, d), cmd)

    def test_a_db_refusal_gives_the_command_to_paste(self):
        """dbVolume (#2646): the same command with the anonymous mount gone, a tmpfs there and a small redo log."""
        why = G.decide("docker run -d --name t7 -v /var/lib/mysql -e 'P=a b' mariadb:11 --skip-name-resolve", '/tmp')
        self.assertIn("\n  docker run --tmpfs /var/lib/mysql:size=192m -d --name t7 -e 'P=a b' mariadb:11 "
                      '--innodb-log-file-size=16M --skip-name-resolve\n', why)
        self.assertIn('`docker rm -fv t7`', why)

    def test_sed_in_place_on_a_symlink_is_refused_unless_it_follows_the_link(self):
        """#2389: sed -i puts a new file in a link's place, so the other repo never gets the edit."""
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'real.md'), 'w') as f:
                f.write('a\n')
            os.symlink(os.path.join(d, 'real.md'), os.path.join(d, 'link.md'))
            for cmd in ("sed -i 's/a/b/' link.md", "sed -Ei.bak -e 's/a/b/' real.md link.md",
                        f"sed --in-place 's/a/b/' {d}/link.md", "sed -i '' 's/a/b/' link.md"):
                with self.subTest(cmd=cmd):
                    why = G.decide(cmd, d)
                    self.assertIn('a symlink', why or '')
                    self.assertIn(os.path.realpath(os.path.join(d, 'real.md')), why)
            for cmd in ("sed -i 's/a/b/' real.md", "sed -i --follow-symlinks 's/a/b/' link.md",
                        "sed 's/a/b/' link.md > out.md", "sed -n -e p link.md"):
                with self.subTest(cmd=cmd):
                    self.assertIsNone(G.decide(cmd, d), cmd)

    def test_mv_of_a_redirected_file_over_an_executable_is_refused(self):
        """#2389: `sed .. > tmp && mv tmp script` leaves the script without its executable bit."""
        with tempfile.TemporaryDirectory() as d:
            for name, mode in (('run.sh', 0o755), ('notes.md', 0o644)):
                with open(os.path.join(d, name), 'w') as f:
                    f.write('x\n')
                os.chmod(os.path.join(d, name), mode)
            os.mkdir(os.path.join(d, 'bin'))
            os.symlink(os.path.join(d, 'run.sh'), os.path.join(d, 'bin', 'run.sh'))
            for cmd in ("sed 's/a/b/' run.sh > run.sh.new && mv run.sh.new run.sh",
                        'tmp=$(mktemp); sed "s/a/b/" run.sh > "$tmp"; mv -f "$tmp" run.sh',
                        f"cat > /tmp/x <<'EOF'\ny\nEOF\nmv /tmp/x {d}/run.sh"):
                with self.subTest(cmd=cmd):
                    why = G.decide(cmd, d)
                    self.assertIn('executable bit', why or '')
                    self.assertIn('chmod --reference=', why)
            for cmd in ("sed 's/a/b/' notes.md > n.new && mv n.new notes.md",          # not executable
                        "sed 's/a/b/' run.sh > r.new && chmod +x r.new && mv r.new run.sh",
                        "sed 's/a/b/' run.sh > r.new && chmod --reference=run.sh r.new && mv r.new run.sh",
                        'mv build/run.sh run.sh', "mv other.sh run.sh",               # not written by a redirect
                        "sed 's/a/b/' run.sh > r.new && mv r.new bin/run.sh"):         # a link: not a file's mode
                with self.subTest(cmd=cmd):
                    self.assertIsNone(G.decide(cmd, d), cmd)

    def test_the_marker_is_named_and_the_reason_says_quoting_does_not_help(self):
        why = G.decide("git commit -m 'x [Skip CI]'")
        self.assertIn('`[Skip CI]`', why)
        self.assertIn('also quoted', why)

    def test_the_reasons_say_the_fix(self):
        self.assertIn('git commit -m wip', G.decide('git stash'))
        self.assertIn("<<'EOF'", G.decide('cat > b <<EOF\n`x`\nEOF'))
        self.assertIn('vp test run <file>', G.decide('vp test'))
        self.assertIn('ruleGuard.t3Binaries', G.decide('t3 serve'))
        self.assertIn('"${WT:?}/build"', G.decide('rm -rf "$WT/build"'))
        self.assertIn('`$WT`', G.decide('rm -rf "$WT/build"'))
        self.assertIn('set -a', G.decide('cat .env'))
        self.assertIn('`.env`', G.decide('cat .env'))


class Tools(unittest.TestCase):
    """#870: the Read and Grep tools read a file too: a secrets or key file is refused there, as for cat."""

    def test_read_of_a_secret_or_key_file_is_refused(self):
        for path in ('/w/.env', '/w/apps/server/.env.local', '/home/a/.ssh/id_ed25519', '/home/a/.ssh/deploy_key',
                     '/w/tls/server.key', '/w/x.pem', '/home/a/.netrc', '/home/a/.config/gh/hosts.yml'):
            with self.subTest(path=path):
                why = G.decide_tool('Read', {'file_path': path})
                self.assertIsNotNone(why, path)
                self.assertTrue(why.startswith('Refused by rule-guard: '), why)
                self.assertIn('secret', why)

    def test_read_of_a_template_public_key_or_plain_file_passes(self):
        for path in ('/w/.env.example', '/w/.env.sample', '/home/a/.ssh/id_ed25519.pub', '/home/a/.ssh/known_hosts',
                     '/w/src/env.ts', '/w/README.md', '/w/keys.ts', '/w/.envrc.md'):
            with self.subTest(path=path):
                self.assertIsNone(G.decide_tool('Read', {'file_path': path}), path)
        self.assertIsNone(G.decide_tool('Read', {}))
        self.assertIsNone(G.decide_tool('Read', {'file_path': 3}))

    def test_grep_printing_lines_of_a_secret_file_is_refused_names_and_counts_pass(self):
        self.assertIsNotNone(G.decide_tool('Grep', {'pattern': 'KEY', 'path': '/w/.env', 'output_mode': 'content'}))
        self.assertIsNotNone(G.decide_tool('Grep', {'pattern': 'KEY', 'path': '/w', 'glob': '.env*',
                                                    'output_mode': 'content'}))
        self.assertIsNone(G.decide_tool('Grep', {'pattern': 'KEY', 'path': '/w/.env'}))   # names only (default)
        self.assertIsNone(G.decide_tool('Grep', {'pattern': 'KEY', 'path': '/w/.env', 'output_mode': 'count'}))
        self.assertIsNone(G.decide_tool('Grep', {'pattern': 'KEY', 'path': '/w/src', 'output_mode': 'content'}))

    def test_globs_braces_and_any_case_are_judged_by_what_they_name(self):
        """#870 fix round 1: a glob, a brace or another case of a secret file's name is refused as the name is."""
        for tool, tool_input in (
                ('Grep', {'pattern': 'K', 'path': '/w', 'glob': '.e*', 'output_mode': 'content'}),
                ('Grep', {'pattern': 'K', 'path': '/w', 'glob': '*.{env,ts}', 'output_mode': 'content'}),
                ('Grep', {'pattern': 'K', 'path': '/w', 'glob': '{.env,x}', 'output_mode': 'content'}),
                ('Read', {'file_path': '/repo/.ENV'}), ('Read', {'file_path': '/repo/.env~'}),
                ('Read', {'file_path': '/w/tls/private.key.bak'})):
            with self.subTest(tool_input=tool_input):
                self.assertIsNotNone(G.decide_tool(tool, tool_input))
        for tool, tool_input in (
                ('Grep', {'pattern': 'K', 'path': '/w', 'glob': '*.{ts,tsx}', 'output_mode': 'content'}),
                ('Read', {'file_path': '/w/apps/web/.env.d.ts'})):
            with self.subTest(tool_input=tool_input):
                self.assertIsNone(G.decide_tool(tool, tool_input))

    def test_off_passes(self):
        with mock.patch.object(G, 'OFF', {'secretRead'}):
            self.assertIsNone(G.decide_tool('Read', {'file_path': '/w/.env'}))
            self.assertIsNone(G.decide('cat .env'))
        with mock.patch.object(G, 'OFF', {'rmVar'}):
            self.assertIsNone(G.decide('rm -rf "$WT"'))

    def test_the_same_command_twice_gives_the_same_answer(self):
        """State question: the guard keeps nothing between calls; a half-read or empty command refuses nothing it
        cannot see."""
        for cmd in ('gh -R o/r pr merge 1', "gh api graphql -f query='query { viewer { login } }'", 'cat .e*',
                    'grep -rn process.env src', 'tmp=$(mktemp -d) && rm -rf "$tmp"'):
            with self.subTest(cmd=cmd):
                self.assertEqual(G.decide(cmd, '/tmp'), G.decide(cmd, '/tmp'))
        for cmd in ('', 'gh', 'gh -R', 'gh pr', 'gh pr -R', 'gh api', 'gh api graphql', 'gh alias set', 'rm -rf',
                    'cat', 'grep', "gh api graphql -f 'query=mutation { mergePull", 'cat "$(<'):
            with self.subTest(cmd=cmd):
                G.decide(cmd, '/tmp')   # no error
        self.assertIsNone(G.decide('gh -R o/r', '/tmp'))


class OldSettings(unittest.TestCase):
    def test_an_old_machine_file_turns_the_rules_off_as_before(self):
        """State question: ruleGuard.off written before this round still turns each new check off."""
        with mock.patch.object(G, 'OFF', {'prMerge', 'rmVar', 'secretRead', 'dbVolume'}):   # prMerge: removed, still taken
            for cmd in ('rm --rec "$X"', "trap 'rm -rf $X' EXIT", 'cat .ENV',
                        'echo "$(<.env)"', 'cp .env /dev/stdout', 'docker run -d mariadb:11'):
                with self.subTest(cmd=cmd):
                    self.assertIsNone(G.decide(cmd, '/tmp'))

    def test_the_fallback_defaults_are_the_configs(self):
        """A copy without the kit's lib uses FALLBACK: the same values as config.SPEC's defaults."""
        self.assertEqual(G.FALLBACK, fx.config.defaults('ruleGuard'))
        self.assertEqual(G.RULES, fx.config.RULES)


class SharedUnits(unittest.TestCase):
    """unitFreeze (12-19): the units and slices of the machine file's ruleGuard.sharedUnits are not frozen."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='rule-guard-test-')
        cls.g = fx.load_hook('rule-guard', fx.machine_file(cls.tmp, {'ruleGuard': {
            'sharedUnits': ['ci.slice', 'example-queue-*.service']}}))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        fx.use_machine(fx.NO_MACHINE)

    def test_freezing_a_listed_slice_is_refused_with_the_root_cause_path(self):
        why = self.g.decide('systemctl --user freeze ci.slice', '/tmp')
        self.assertIn('`ci.slice` matches `ci.slice` of ruleGuard.sharedUnits', why)
        self.assertIn('root causes only', why)
        self.assertIn('`heavy queue`', why)

    def test_freezing_an_unrelated_unit_passes(self):
        self.assertIsNone(self.g.decide('systemctl --user freeze example-app.service', '/tmp'))


class SharedDocker(unittest.TestCase):
    """sharedDocker: what takes Docker away from the other agents, while they work."""
    PIN, DIGEST = 'postgres:16', 'ghcr.io/example/db@sha256:' + 'ab' * 32
    ME = os.getpid()
    # this agent (100) runs the hook; T3's server is 50, its other agent 200, an agent in a terminal 300
    ALONE = {1: (0, 'init', ''), 50: (1, 't3', ''), 100: (50, '/opt/claude/versions/2.1.300', ''), ME: (100, 'python3', ''),
             110: (100, 'claude', 'claude -p x'), 400: (1, 'vim', 'vim claude')}
    T3_IDLE = {**ALONE, 200: (50, 'node', 'node /opt/bin/codex app-server')}
    TERMINAL = {**ALONE, 300: (1, 'claude', 'claude')}
    QUIT = ('docker desktop stop', 'docker desktop restart --timeout 5', "osascript -e 'quit app \"Docker\"'",
            "osascript <<'EOF'\ntell application \"Docker Desktop\"\n  quit\nend tell\nEOF",
            """osascript -l JavaScript -e 'Application("Docker").quit()'""", 'killall Docker', 'pkill -x "Docker Desktop"',
            'pkill -9 -if docker', 'sudo pkill -f com.docker.backend', 'kill -9 $(pgrep -f Docker.app)',
            'pgrep com.docker | xargs kill', 'launchctl bootout gui/501/com.docker.helper')
    DELETE = ('docker rmi postgres:16', 'docker image rm -f mine:1 docker.io/library/postgres:16',
              f'docker rmi ghcr.io/example/db@sha256:{"ab" * 32}', 'docker rmi "$IMG"', 'docker images -q | xargs docker rmi',
              'docker image prune -af', 'docker system prune --all --force', 'docker image prune --filter until=24h -a',
              'docker image prune -f', 'docker system prune', 'docker compose -f x.yml down --rmi all')
    PASS = ('docker rm -f mine', 'docker rm -f $(docker ps -aq --filter label=me)', 'docker stop mine && docker restart mine',
            'docker container prune -f', 'docker compose down -v', 'docker compose down --rmi local', 'docker rmi mine:1',
            'docker rmi postgres:15', 'docker image prune -af --filter label=owner=me', 'docker builder prune -af',
            'docker desktop status', 'docker desktop stop --help', 'open -a Docker', 'pkill -f "docker compose logs"',
            'pgrep -f Docker.app', 'kill -0 $(pgrep Docker)', "osascript -e 'quit app \"Safari\"' # docker",
            "osascript -e 'tell application \"Docker\" to activate'", "echo 'docker desktop stop'",
            "git commit -m 'refuse docker system prune -a'")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='rule-guard-docker-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(fx.use_machine, fx.NO_MACHINE)
        self.g = self.load({'sharedImages': [self.PIN, self.DIGEST]})
        from agent_guards import shareddocker
        self.docker = shareddocker
        self.real = shareddocker.processes, shareddocker.t3_count
        self.world(self.TERMINAL)

    def load(self, part):
        return fx.load_hook('rule-guard', fx.machine_file(self.tmp, {'ruleGuard': part}))

    def world(self, table, t3=None):
        for name, value in (('processes', table), ('t3_count', t3)):
            p = mock.patch.object(self.docker, name, lambda value=value: value)
            p.start()
            self.addCleanup(p.stop)

    def test_quitting_docker_desktop_is_refused_with_the_reason_and_the_other_way(self):
        from agent_guards import fast
        for cmd in self.QUIT:
            with self.subTest(cmd=cmd):
                why = self.g.decide(cmd, '/tmp') or ''
                self.assertIn('stops Docker Desktop, and another agent runs on this machine (`claude`, process 300)', why)
                self.assertIn('`docker rm -f NAME`', why)
                self.assertFalse(fast.rule(json.dumps({'tool_name': 'Bash', 'tool_input': {'command': cmd}}).encode(), {}))

    def test_deleting_a_pinned_image_is_refused_also_by_a_prune(self):
        for cmd in self.DELETE:
            with self.subTest(cmd=cmd):
                why = self.g.decide(cmd, '/tmp') or ''
                self.assertIn('ruleGuard.sharedImages', why)
                self.assertIn('--filter label=KEY=VALUE', why)
        tag_only = self.load({'sharedImages': [self.PIN]})
        self.assertIsNone(tag_only.decide('docker image prune -f', '/tmp'))   # it keeps an image with a tag

    def test_an_agents_own_containers_and_images_and_mentions_pass(self):
        for cmd in self.PASS:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, '/tmp'))

    def test_an_image_id_is_looked_up(self):
        tool = os.path.join(self.tmp, 'docker')
        for answer, cmd, refused in (
                (f"echo 'sha256:{'c0de' * 16} []'", 'docker rmi c0de', True),
                (f"echo 'sha256:{'c0de' * 16} []'", 'docker rmi beef', False),
                ("echo 'Error: No such image: x' >&2; exit 1", 'docker rmi c0de', False),
                ("echo 'Cannot connect to the Docker daemon' >&2; exit 1", 'docker rmi c0de', True)):   # not to be told
            with self.subTest(answer=answer, cmd=cmd):
                with open(tool, 'w') as f:
                    f.write(f'#!/bin/sh\n{answer}\n')
                os.chmod(tool, 0o755)
                with mock.patch.dict(os.environ, PATH=f'{self.tmp}:/usr/bin:/bin'):
                    self.assertEqual(self.g.decide(cmd, '/tmp') is not None, refused)

    def test_only_while_other_agents_work_and_when_it_cannot_tell(self):
        for name, table, t3, says in (
                ('nobody else: its own child and an editor do not count', self.ALONE, None, None),
                ('T3 counts this agent alone, the other thread is idle', self.T3_IDLE, (1, 50), None),
                ('T3 counts two', self.T3_IDLE, (2, 50), 'T3 counts 1 other running agent on'),
                ('an agent outside T3', self.TERMINAL, (1, 50), '`claude`, process 300'),
                ('T3 gives no count: an idle agent counts too', self.T3_IDLE, None, '`codex`, process 200'),
                ('no process list', None, (1, 50), 'cannot tell')):
            with self.subTest(name=name):
                self.world(table, t3)
                for cmd in ('docker desktop stop', 'docker rmi postgres:16'):
                    why = self.g.decide(cmd, '/tmp')
                    self.assertIn(says, why or '') if says else self.assertIsNone(why)
        self.world(self.ALONE)   # nobody here says nothing about the other machine
        self.assertIn('cannot tell', self.g.decide('ssh mac docker desktop stop', '/tmp'))

    def test_the_process_list_and_t3s_count_are_read_from_the_machine(self):
        processes, t3_count = self.real
        self.assertEqual(processes()[os.getpid()][0], os.getppid())
        os.makedirs(os.path.join(self.tmp, 'userdata'))
        with mock.patch.dict(os.environ, T3CODE_HOME=self.tmp):
            self.assertIsNone(t3_count())
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            for name, data in (('server-runtime.json', {'pid': 50}), ('agent-slots.json', {
                    'version': 1, 'pid': 50, 'writtenAt': now, 'slots': {'used': 2, 'max': None}})):
                with open(os.path.join(self.tmp, 'userdata', name), 'w') as f:
                    json.dump(data, f)
            self.assertEqual(t3_count(), (2, 50))

    def test_no_pin_an_old_file_a_bad_pin_and_off(self):
        for part in ({}, {'off': ['dbVolume']}, {'sharedImages': []}, {'sharedImages': ['post*']}):
            with self.subTest(part=part):
                g = self.load(part)
                self.assertIsNone(g.decide('docker system prune -af', '/tmp'))   # no image is pinned
                self.assertIsNotNone(g.decide('docker desktop stop', '/tmp'))
                self.assertEqual(bool(g.SETTINGS_PROBLEM), part.get('sharedImages') == ['post*'])
        self.assertIsNone(self.load({'off': ['sharedDocker']}).decide('docker desktop stop', '/tmp'))


def git(where, *args):
    subprocess.run(['git', '-C', where, *args], check=True, capture_output=True,
                   env=dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1'))


class Configured(unittest.TestCase):
    """With a machine file: an upstream repo, a T3 binary, a rule turned off, a heavy row of its own."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='rule-guard-test-')
        cls.t3 = os.path.join(cls.tmp, 'server', 't3')
        os.makedirs(os.path.dirname(cls.t3))
        with open(cls.t3, 'w') as f:
            f.write('#!/bin/sh\n')
        os.chmod(cls.t3, 0o755)
        cls.link = os.path.join(cls.tmp, 'bin', 't3')
        os.makedirs(os.path.dirname(cls.link))
        os.symlink(cls.t3, cls.link)
        other = os.path.join(cls.tmp, 'other', 't3')
        os.makedirs(os.path.dirname(other))
        shutil.copy(cls.t3, other)
        cls.other = other
        # a fork clone with an upstream remote (gh picks "upstream" when no -R is given), one with gh-resolved set to
        # the fork, and a clone of the fork alone
        cls.both, cls.resolved, cls.alone = (os.path.join(cls.tmp, n) for n in ('both', 'resolved', 'alone'))
        cls.bare = os.path.join(cls.tmp, 'bare')   # a fresh clone with no remotes
        git(cls.tmp, 'init', '-q', '-b', 'work', cls.bare)
        for repo in (cls.both, cls.resolved, cls.alone):
            git(cls.tmp, 'init', '-q', '-b', 'work', repo)
            git(repo, 'remote', 'add', 'origin', f'git@github.com:{FORK}.git')
        for repo in (cls.both, cls.resolved):
            git(repo, 'remote', 'add', 'upstream', f'https://github.com/{UP}')
        git(cls.resolved, 'config', 'remote.origin.gh-resolved', 'base')
        git(cls.both, 'config', 'branch.work.remote', 'upstream')
        git(cls.both, 'config', 'alias.pu', 'push upstream')
        git(cls.alone, 'config', 'alias.sv', 'stash')
        cls.machine = fx.machine_file(cls.tmp, {'ruleGuard': {
            'upstreamRepos': ['example-up/*'], 't3Binaries': [cls.t3],
            'heavyCommands': [{'words': ['pnpm', 'test'], 'scopedBy': [], 'why': 'the whole suite'}]}})
        cls.g = fx.load_hook('rule-guard', cls.machine)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        fx.use_machine(fx.NO_MACHINE)

    def up(self, cmd, cwd):
        why = self.g.decide(cmd, cwd)
        return why is not None and 'upstream repository' in why

    def test_a_gh_write_to_upstream_is_refused(self):
        for cmd in (f'gh pr create -R {UP} --title x --body y', f'gh pr create --repo={UP} -t x -b y',
                    f'gh issue comment 5 -R {UP} --body x', f'gh pr comment https://github.com/{UP}/pull/5 -b x',
                    f'gh api repos/{UP}/issues -f title=x', f'gh api -X POST /repos/{UP}/issues/1/comments',
                    f'gh api --method PATCH repos/{UP}/pulls/1', f'gh repo edit {UP} --description x',
                    f'GH_REPO={UP} gh pr create -t x -b y', f'gh label create x -R github.com/{UP}',
                    f'gh pr create -R EXAMPLE-UP/Repo -t x -b y'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, self.alone), cmd)

    def test_gh_with_no_repo_named_follows_the_repo_gh_picks(self):
        self.assertTrue(self.up('gh pr create -t x -b y', self.both))      # gh picks the "upstream" remote
        self.assertTrue(self.up('gh api repos/{owner}/{repo}/issues -f title=x', self.both))
        self.assertTrue(self.up('cd both && gh pr create -t x -b y', self.tmp))
        self.assertFalse(self.up('gh pr create -t x -b y', self.resolved))  # gh repo set-default: the fork
        self.assertFalse(self.up('gh pr create -t x -b y', self.alone))
        self.assertFalse(self.up(f'gh pr create -R {FORK} -t x -b y', self.both))
        self.assertFalse(self.up(f'GH_REPO={FORK} gh pr create -t x -b y', self.both))

    def test_reading_upstream_passes(self):
        for cmd in (f'gh pr view 5 -R {UP}', f'gh pr list -R {UP}', f'gh issue view 5 -R {UP} --comments',
                    f'gh api repos/{UP}/pulls/5', f'gh api repos/{UP}/issues?state=open', f'gh pr checks 5 -R {UP}',
                    f'gh repo view {UP}', f'gh repo fork {UP}', f'gh search issues x --repo {UP}', 'gh pr view 5',
                    f'gh pr comment 5 -R {FORK} --body "see https://github.com/{UP}/pull/1"',
                    f'gh pr create -R {FORK} -t x -B main -b "from https://github.com/{UP}/issues/2"',
                    f'curl -s https://api.github.com/repos/{UP}/pulls', f'git fetch upstream', 'git pull upstream main'):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.up(cmd, self.both), cmd)

    def test_a_push_to_upstream_is_refused(self):
        self.assertTrue(self.up('git push upstream HEAD', self.both))
        self.assertTrue(self.up('git push -u upstream work', self.both))
        self.assertTrue(self.up(f'git push https://github.com/{UP}.git HEAD:main', self.alone))
        self.assertTrue(self.up(f'git push --repo=git@github.com:{UP}.git', self.alone))
        self.assertTrue(self.up('git push', self.both))                       # the branch's remote is upstream
        self.assertTrue(self.up(f'git -C {self.both} push upstream x', self.tmp))
        self.assertFalse(self.up('git push origin HEAD', self.both))
        self.assertFalse(self.up('git push', self.alone))
        self.assertFalse(self.up('git push -o ci.skip=0 origin HEAD', self.both))
        git(self.resolved, 'config', 'remote.upstream.pushurl', 'no-push')   # a push URL that goes nowhere
        self.assertFalse(self.up('git push upstream HEAD', self.resolved))

    def test_curl_sending_to_the_upstream_api_is_refused(self):
        api = f'https://api.github.com/repos/{UP}/issues'
        for cmd in (f'curl -X POST {api} -d @x.json', f'curl --json @x {api}', f"curl -sd '{{}}' {api}",
                    f'curl -sSXPOST {api}', f'curl -sSX POST {api}', f'curl -sSLd @x {api}', f'curl -sF a=b {api}'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, self.tmp), cmd)
        for cmd in (f'curl -d @x https://api.github.com/repos/{FORK}/issues', f'curl -sSL {api}', f'curl -sXGET {api}',
                    f'curl -sSo out.json {api}', f'curl -sH "Accept: x" {api}'):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.up(cmd, self.tmp), cmd)

    def test_an_explicit_get_is_a_read_whatever_fields_follow(self):
        """gh sends -f/-F fields as the query string when the method is GET: fields only change the default."""
        for cmd in (f'gh api -X GET repos/{UP}/issues -f state=all -f per_page=100',
                    f'gh api --method GET repos/{UP}/pulls -F per_page=100',
                    f'gh api --method=get repos/{UP}/pulls -f x=y',
                    f'gh api -XGET repos/{UP}/issues --raw-field state=open',
                    f'gh api repos/{UP}/issues -X GET -f a=b'):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.up(cmd, self.alone), cmd)
        for cmd in (f'gh api repos/{UP}/issues -f title=x', f'gh api -X POST repos/{UP}/issues',
                    f'gh api -X GET repos/{UP}/issues -X POST -f a=b', f'gh api --input body.json repos/{UP}/issues'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, self.alone), cmd)

    def test_gh_label_clone_writes_into_the_repo_named(self):
        self.assertTrue(self.up(f'gh label clone {FORK} -R {UP}', self.alone))
        self.assertFalse(self.up(f'gh label clone {UP} -R {FORK}', self.alone))

    def test_a_push_through_an_unknown_folder_is_judged_not_skipped(self):
        """`git -C "$WT" push ..`: the folder is not known (a variable). It used to crash the hook (a NUL in the path
        handed to git), which let the whole command run unchecked. Now the remotes it can see are used, and a push to
        a remote named upstream is refused where it sees none."""
        self.assertTrue(self.up('git -C "$WT" push upstream HEAD', self.both))
        self.assertTrue(self.up('git -C "$WT" push upstream HEAD', self.tmp))     # no clone here: the name says it
        self.assertTrue(self.up('cd "$WT" && git push upstream HEAD', self.tmp))
        self.assertTrue(self.up('git -C "$WT" pu HEAD', self.both))              # an alias of the clone it sees
        self.assertFalse(self.up('git -C "$WT" push origin HEAD', self.both))
        self.assertFalse(self.up('git -C "$WT" push origin HEAD', self.tmp))
        self.assertFalse(self.up('git -C "$WT" push', self.alone))
        why = self.g.decide('git -C "$WT" push origin HEAD && git stash', self.both)
        self.assertIn('git stash', why)
        self.assertIsNone(self.g.git_config('/tmp/x\x00y'))   # never raises

    def test_a_git_dir_or_work_tree_it_cannot_see_is_an_unknown_folder(self):
        """`--git-dir`, `--work-tree`, GIT_DIR and GIT_WORK_TREE to a variable are a folder it cannot see, as `git -C
        "$VAR"` is; one it can see is where the remotes are read."""
        for cmd in ('git --git-dir="$G" push upstream HEAD', 'git --git-dir "$G" push upstream HEAD',
                    'git --work-tree="$G" push upstream HEAD', 'git --work-tree "$G" push upstream HEAD',
                    'GIT_DIR="$G" git push upstream HEAD', 'GIT_WORK_TREE="$G" git push upstream HEAD',
                    'env GIT_DIR="$G/.git" git push upstream HEAD'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, self.tmp), cmd)
        for cmd in ('git --git-dir="$G" push origin HEAD', 'GIT_DIR="$G" git push origin HEAD'):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.up(cmd, self.tmp), cmd)
        self.assertTrue(self.up(f'git --git-dir={self.both}/.git push', self.tmp))   # its branch's remote is upstream
        self.assertTrue(self.up('GIT_DIR=both/.git git push', self.tmp))
        self.assertFalse(self.up(f'git --git-dir={self.alone}/.git push', self.both))
        self.assertFalse(self.up(f'GIT_DIR={self.alone}/.git git push', self.both))

    def test_gh_in_a_folder_it_cannot_see_with_no_clone_to_go_on_is_refused(self):
        """`cd "$WT" && gh pr create ..` from a folder that is no clone: gh picks a repo from $WT's remotes, which the
        guard cannot read. Naming the repo passes; in a clone it can see, that clone's remotes are used (worktrees of
        one clone share them)."""
        for cwd in (self.tmp, None):
            for cmd in ('cd "$WT" && gh pr create -t x -b y', 'cd "$WT" && gh issue comment 5 -b x',
                        'cd "$WT" && gh api repos/{owner}/{repo}/issues -f title=x', 'pushd "$WT" && gh pr merge 3'):
                with self.subTest(cmd=cmd, cwd=cwd):
                    self.assertTrue(self.up(cmd, cwd), cmd)
        for cmd, cwd in ((f'cd "$WT" && gh pr create -R {FORK} -t x -b y', self.tmp),
                         (f'cd "$WT" && GH_REPO={FORK} gh pr create -t x -b y', self.tmp),
                         ('cd "$WT" && gh pr view 5', self.tmp), ('cd "$WT" && gh pr create -t x -b y', self.alone),
                         ('gh pr create -t x -b y', self.tmp)):   # a folder it sees that is no clone: gh stops itself
            with self.subTest(cmd=cmd, cwd=cwd):
                self.assertFalse(self.up(cmd, cwd), cmd)
        self.assertTrue(self.up('cd "$WT" && gh pr create -t x -b y', self.both))

    def test_gh_repo_set_by_export_earlier_in_the_command_names_the_repo(self):
        """The refusal's own advice, given as `export GH_REPO=..` before the gh command, counts as naming the repo;
        `unset GH_REPO` takes it back."""
        for cmd, cwd in ((f'export GH_REPO={FORK}; cd "$WT" && gh pr create -t x', self.tmp),
                         (f'export GH_REPO={FORK} && gh pr create -t x -b y', self.both),
                         (f'export A=1 GH_REPO={FORK}\ncd "$WT"\ngh issue comment 5 -b x', None)):
            with self.subTest(cmd=cmd, cwd=cwd):
                self.assertFalse(self.up(cmd, cwd), cmd)
        for cmd, cwd in ((f'export GH_REPO={UP}; gh pr create -t x -b y', self.alone),
                         (f'export GH_REPO={FORK}; unset GH_REPO; cd "$WT" && gh pr create -t x', self.tmp),
                         (f'export GH_REPO={FORK}; unset GH_REPO; gh pr create -t x', self.both)):
            with self.subTest(cmd=cmd, cwd=cwd):
                self.assertTrue(self.up(cmd, cwd), cmd)
        with mock.patch.dict(os.environ, {'GH_REPO': FORK}):   # the agent's own environment, unset in the call
            self.assertFalse(self.up('gh pr create -t x', self.both))
            self.assertTrue(self.up('unset GH_REPO; gh pr create -t x', self.both))

    def test_an_export_that_may_not_reach_gh_names_no_repo(self):
        """Only an export that runs for sure in gh's own shell before it counts: one in a subshell, `$(..)`, a child
        shell, a pipe, the background, a branch gh is not in, after a loop, a function body or behind `&&`/`||` before
        a `;` may not reach gh, so it can only make the guard stricter (GH_REPO unknown: refused with no -R)."""
        x, e = 'gh pr create -t x -b y', f'export GH_REPO={FORK}'
        for cmd in (f'({e}); {x}', f'if false; then {e}; fi; {x}', f'false && {e}; {x}', f'bash -c "{e}"; {x}',
                    f'{e} | cat; {x}', f'cat f | {e}; {x}', f'{e} & {x}', f'true || {e} && {x}', f'false && {e} || {x}',
                    f'echo $({e}); {x}', f'echo `{e}`; {x}', f'for i in 1; do {e}; done; {x}',
                    f'while false; do {e}; done\n{x}', f'case a in b) {e};; esac; {x}', f'false && {{ {e}; }}; {x}',
                    f'{{ {e}; }} | cat; {x}', f'f() {{ {e}; }}; {x}', f'function f {{ {e}; }}; {x}',
                    f'GH_REPO={FORK}; {x}', f"bash <<'EOF'\n{e}\nEOF\n{x}", f'export A=1; {x}; {e}',
                    f'if x; then {e}; else {x}; fi', f'case a in b) {e};; c) {x};; esac', f'if {e}; then {x}; fi',
                    f'{e}; for i in a b; do {x}; unset GH_REPO; done',   # the next pass
                    f'{e}; f() {{ {x}; }}; unset GH_REPO; f'):   # a body runs with what is set when it is called
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, self.both), cmd)
        for cmd, cwd in ((f'({e}; {x})', self.both), (f'{{ {e}; }}; {x}', self.both), (f'{{ {e}; }} && {x}', self.both),
                         (f'cd "$WT" && {e} && gh pr create -t x', self.tmp), (f'{e}; cd "$WT" && {x}', self.tmp),
                         (f'eval "{e}"; {x}', self.both), (f'bash -c "{e}; {x}"', self.both),
                         (f'echo $({e}; {x})', self.both), (f'(cd "$WT" && {e} && {x})', self.tmp),
                         (f'if true; then gh pr create -R {FORK} -t x; fi', self.both)):
            with self.subTest(cmd=cmd, cwd=cwd):
                self.assertFalse(self.up(cmd, cwd), cmd)
        for cmd in (f'if x; then {e}; {x}; fi', f'for i in a b; do {e}; {x}; done', f'case a in b) {e}; {x};; esac',
                    f'f() ({e}; {x}); f', f'{e}; if true; then {x}; fi', f'{e}; while read n; do {x}; done'):
            with self.subTest(cmd=cmd):   # in the same branch or body, after the export: it reaches gh
                self.assertFalse(self.up(cmd, self.both), cmd)
        why = self.g.decide(f'false && {e}; {x}', self.both)
        self.assertIn('may not reach', why)
        self.assertIn('-R OWNER/FORK', why)
        with mock.patch.dict(os.environ, {'GH_REPO': FORK}):   # an unset that may not run, or env -u: refused too
            for cmd in (f'if false; then unset GH_REPO; fi; {x}', f'false && unset GH_REPO; {x}', f'env -u GH_REPO {x}',
                        f'env --unset=GH_REPO {x}', f'env --unset GH_REPO {x}', f'env -iu A {x}',
                        f'env -uGH_REPO {x}', f'env -i PATH=/bin {x}', f'export -n GH_REPO; {x}',
                        f'{{ unset GH_REPO; }}; {x}', f'eval unset GH_REPO; {x}'):
                with self.subTest(cmd=cmd):
                    self.assertTrue(self.up(cmd, self.both), cmd)
            for cmd in (f'(unset GH_REPO); {x}', f'bash -c "unset GH_REPO"; {x}', f'env -u A {x}'):
                with self.subTest(cmd=cmd):   # it does not reach gh, and the agent's GH_REPO names the fork
                    self.assertFalse(self.up(cmd, self.both), cmd)

    def test_a_subshell_or_child_shell_cd_stays_there(self):
        """`(cd DIR)` and `bash -c 'cd DIR'` leave the folder of the commands after them as it was."""
        for cmd in (f'(cd {self.alone}); gh pr create -t x', f'bash -c "cd {self.alone}"; gh pr create -t x',
                    f'echo $(cd {self.alone}); gh pr create -t x'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, self.both), cmd)
        self.assertFalse(self.up(f'(cd {self.alone} && gh pr create -t x)', self.both))

    def test_a_gh_repo_this_guard_cannot_read_is_refused(self):
        """GH_REPO from a variable or `$(..)`: the repo gh writes cannot be told. Naming it with -R passes."""
        for cmd in ('export GH_REPO=$X; gh pr create -t x -b y', 'GH_REPO=$X gh pr create -t x -b y',
                    'GH_REPO="$(cat f)" gh issue comment 1 -b x', f'GH_REPO={FORK.split("/")[0]}/$N gh pr merge 3',
                    'env GH_REPO=$X gh pr create -t x', 'export GH_REPO=$X && cd "$WT" && gh pr create -t x'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, self.alone), cmd)
        self.assertIn('cannot read', self.g.decide('GH_REPO=$X gh pr create -t x', self.alone))
        for cmd in (f'GH_REPO=$X gh pr create -R {FORK} -t x', 'GH_REPO=$X gh pr view 5',
                    f'GH_REPO=$X gh api repos/{FORK}/issues -f a=b', 'GH_REPO=$X gh pr create --help'):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.up(cmd, self.alone), cmd)

    def test_a_secret_or_variable_of_the_upstream_org_is_refused(self):
        """`--org` naming an owner of ruleGuard.upstreamRepos writes upstream's org; `--repos` naming an upstream repo
        on a user's or an org's secret counts as naming that repo."""
        for cmd in ('gh secret set X -o example-up', 'gh variable set X --org example-up --body y',
                    'gh secret set X --org=EXAMPLE-UP -b y', 'gh secret delete X -oexample-up',
                    'gh variable delete X --org example-up', f'gh secret set X --org other --repos {UP}',
                    f'gh secret set X --user --repos=x/y,{UP}', 'gh variable set V --org example-up -r a,b',
                    f'gh secret set X --user -r {UP}', 'gh secret set X --org "$ORG" -b y'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, self.alone), cmd)
        for cmd in ('gh secret set X --org example-fork -b y', f'gh secret set X --user --repos {FORK}',
                    'gh secret set X --org other --repos repo,other-repo', 'gh secret list --org example-up',
                    'gh variable set V -b --org'):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.up(cmd, self.alone), cmd)

    def test_help_as_the_value_of_a_flag_is_no_help(self):
        """gh hands the word after a flag that takes a value to that flag (gh's own flag tables), so `--help` there
        asks for no help and the command runs; after a switch it is help. `-h` is `--homepage` for gh repo edit."""
        for cmd in (f'gh issue comment 1 -R {UP} --body-file --help', f'gh pr create -R {UP} -l --help',
                    f'gh pr create -R {UP} -T --help', f'gh api repos/{UP}/issues -X POST -H --help',
                    f'gh pr close 5 -R {UP} --comment --help', f'gh repo edit {UP} -h https://x.example',
                    f'gh pr merge 5 -R {UP} -A --help', f'gh label create x -R {UP} -d --help',
                    f'gh pr edit 5 -R {UP} --add-label --help', f'gh pr create -R {UP} --head -h'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, self.alone), cmd)
        for cmd in (f'gh pr comment 5 -R {UP} -e --help', f'gh pr create -R {UP} -d --help',
                    f'gh pr review 5 -R {UP} --comment --help', f'gh repo edit {UP} --help',
                    f'gh pr merge 5 -R {UP} -d -h', f'gh api repos/{UP}/issues -i --help'):
            with self.subTest(cmd=cmd):   # after a switch it is help
                self.assertFalse(self.up(cmd, self.alone), cmd)

    def test_the_word_after_a_switch_is_read_as_gh_reads_it(self):
        """`-m` (pr merge --merge), `-f` (pr create --fill, label create --force) and `--comment` (pr review) take no
        value there: the -R after them names the repo."""
        for cmd in (f'gh pr merge 5 -m -R {UP}', f'gh pr create -f -R {UP}', f'gh label create x -f -R {UP}',
                    f'gh pr review 5 --comment -R {UP} -b x', f'gh pr merge 5 -m https://github.com/{UP}/pull/5'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, self.alone), cmd)
        self.assertFalse(self.up(f'gh pr comment 5 -b -R{UP} -R {FORK}', self.alone))   # -b's text, then the fork

    def test_a_gh_secret_or_variable_of_a_user_or_org_names_no_repo(self):
        """`gh secret|variable` with `--user` or `--org` targets no repo: nothing for gh to pick."""
        for cmd in ('cd "$WT" && gh secret set FOO --user', 'cd "$WT" && gh secret set FOO -u',
                    'cd "$WT" && gh secret set FOO --org example-org', 'cd "$WT" && gh secret set FOO -o example-org',
                    'cd "$WT" && gh secret set FOO --org=example-org', 'cd "$WT" && gh secret delete FOO --org x',
                    'cd "$WT" && gh variable set V --org example-org -b 1', 'cd "$WT" && gh variable delete V -ox'):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.up(cmd, self.tmp), cmd)
        self.assertFalse(self.up('gh secret set FOO --user', self.both))
        for cmd in ('cd "$WT" && gh secret set FOO', 'cd "$WT" && gh secret set FOO --env prod',
                    'cd "$WT" && gh variable set V -b --org'):   # --org as -b's value: still the repo's variable
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, self.tmp), cmd)
        self.assertTrue(self.up('gh secret set FOO', self.both))

    def test_gh_help_passes_everywhere(self):
        for cmd, cwd in (('gh pr create --help', self.both), ('gh pr comment -h', self.both),
                         ('gh pr comment 5 --help', self.both), (f'gh api repos/{UP}/issues -X POST --help', self.both),
                         ('cd "$WT" && gh pr create --help', self.tmp), ('cd "$WT" && gh issue comment -h', None)):
            with self.subTest(cmd=cmd, cwd=cwd):
                self.assertFalse(self.up(cmd, cwd), cmd)
        for cmd in ('gh pr comment 5 -b --help', 'gh pr comment 5 --body -h', 'gh pr comment 5 -b x -- --help'):
            with self.subTest(cmd=cmd):   # text given to a flag, or a word after `--`: no help asked for
                self.assertTrue(self.up(cmd, self.both), cmd)
        self.assertTrue(self.up(f'gh pr comment -b x -- https://github.com/{UP}/pull/1', self.alone))

    def test_the_reason_for_an_unseen_gh_pick_says_why_it_cannot_be_told(self):
        """No remote to go on, no clone, or no folder given: each said as it is."""
        cmd = 'cd "$WT" && gh pr create -t x'
        why = self.g.decide(cmd, self.bare)
        self.assertIn('with no GitHub remote to go on', why)
        self.assertNotIn('no clone', why)
        self.assertIn('from a folder that is no clone', self.g.decide(cmd, self.tmp))
        why = self.g.decide(cmd, None)
        self.assertIn('given no folder', why)
        self.assertNotIn('no clone', why)
        self.assertFalse(self.up('gh pr create -t x', self.bare))   # a clone it sees, no remote: gh stops itself

    def test_with_no_cwd_an_absolute_git_dir_or_folder_is_used(self):
        for cmd in (f'git --git-dir={self.both}/.git push upstream HEAD', f'git --git-dir {self.both}/.git push',
                    f'GIT_DIR={self.both}/.git git push', f'git -C {self.both} push', f'git -C {self.both} pu HEAD'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.up(cmd, None), cmd)
        for cmd in (f'git --git-dir={self.alone}/.git push', f'git -C {self.alone} push upstream HEAD',
                    'git --git-dir=both/.git push', 'git -C both push'):   # relative with no folder: nothing to read
            with self.subTest(cmd=cmd):
                self.assertFalse(self.up(cmd, None), cmd)

    def test_an_error_judging_one_part_does_not_skip_the_others(self):
        with mock.patch.object(self.g, 'push_upstream', side_effect=RuntimeError('boom')):
            self.assertIn('git stash', self.g.decide('git push origin HEAD && git stash', self.both))
            self.assertIn('CI-skip', self.g.decide("git push origin && git commit -m 'x [skip ci]'", self.both))
            with self.assertRaisesRegex(RuntimeError, 'boom'):   # nothing refused, a part unchecked: fail open, loudly
                self.g.decide('git push origin HEAD && ls', self.both)

    def test_a_git_alias_is_read_as_what_it_runs(self):
        self.assertTrue(self.up('git pu HEAD', self.both))
        self.assertIn('git stash', self.g.decide('git sv', self.alone))
        self.assertIsNone(self.g.decide('git sv list', self.alone))
        self.assertIsNone(self.g.decide('git pu HEAD', self.alone))   # no such alias there

    def test_the_servers_own_t3_passes_and_any_other_is_refused(self):
        self.assertIsNone(self.g.decide(f'{self.t3} pair', self.tmp))
        self.assertIsNone(self.g.decide(f'{self.link} pair', self.tmp))          # a link to it: its real path
        self.assertIsNone(self.g.decide('server/t3 pair', self.tmp))
        with mock.patch.dict(os.environ, {'PATH': os.path.dirname(self.link) + ':/usr/bin:/bin'}):
            self.assertIsNone(self.g.decide('t3 pair', self.tmp))
        with mock.patch.dict(os.environ, {'PATH': os.path.dirname(self.other) + ':/usr/bin:/bin'}):
            self.assertIn('T3 CLI', self.g.decide('t3 pair', self.tmp))
        why = self.g.decide(f'{self.other} pair', self.tmp)
        self.assertIn('T3 CLI', why)
        self.assertIn(self.t3, why)   # names the binary to use
        self.assertIn('T3 CLI', self.g.decide('npx t3 pair', self.tmp))   # a runner never runs the server's own

    def test_the_build_the_t3_home_runs_passes_and_moves_with_an_update(self):
        """#2556 S2: the home's runtime/service-state.json names the boot service's build, and every update moves it,
        so the guard follows with no edit of ruleGuard.t3Binaries; while it names one, no other binary passes (not an
        old t3Binaries entry, not another installed build)."""
        home = tempfile.mkdtemp(dir=self.tmp)
        old, new = (os.path.join(home, 'runtime', 'versions', v, 't3') for v in ('0.1.18', '0.1.19-nightly.2.fork.9'))
        for b in (old, new):
            os.makedirs(os.path.dirname(b))
            shutil.copy(self.t3, b)
        state = os.path.join(home, 'runtime', 'service-state.json')

        def serving(text):
            with open(state, 'w') as f:
                f.write(text)

        with mock.patch.dict(os.environ, {'T3CODE_HOME': home}):
            serving('{"protocol": 4, "activeVersion": "0.1.18"}')
            self.assertIsNone(self.g.decide(f'{old} pair', self.tmp))
            why = self.g.decide(f'{new} pair', self.tmp)
            self.assertIn(old, why)                                         # names the binary to use
            self.assertIn('T3 CLI', self.g.decide(f'{self.t3} pair', self.tmp))   # t3Binaries: not read now
            serving('{"protocol": 4, "activeVersion": "0.1.19-nightly.2.fork.9"}')   # an update
            self.assertIsNone(self.g.decide(f'{new} pair', self.tmp))
            self.assertIn('T3 CLI', self.g.decide(f'{old} pair', self.tmp))
            for text in ('', '{"activeVersion": "../../../other"}', '{"activeVersion": 1}', '[]', '{'):
                with self.subTest(state=text):   # empty or unknown state: t3Binaries, as with no boot service
                    serving(text)
                    self.assertIsNone(self.g.decide(f'{self.t3} pair', self.tmp))
                    self.assertIn('T3 CLI', self.g.decide(f'{new} pair', self.tmp))
            os.remove(state)
            self.assertIsNone(self.g.decide(f'{self.t3} pair', self.tmp))
        with mock.patch.dict(os.environ, {'T3CODE_HOME': home}):
            serving('{"protocol": 4, "activeVersion": "0.1.18"}')
            self.assertIsNone(G.decide(f'{old} pair', self.tmp))             # no machine file: the home alone
            self.assertIn('T3 CLI', G.decide(f'{new} pair', self.tmp))

    def test_a_t3_cli_in_a_script_file_the_command_runs_is_judged_too(self):
        """#2499: one level into a shell script the command runs; there only t3Cli applies (a project script's
        other commands are not this guard's business)."""
        d = tempfile.mkdtemp(dir=self.tmp)
        for name, text in (('other.sh', f'#!/bin/bash\nset -e\n{self.other} pair\n'), ('plain', 'npx t3 pair\n'),
                           ('own.sh', f'#!/bin/sh\n{self.t3} pair\n'), ('stash.sh', '#!/bin/sh\ngit stash\n'),
                           ('deeper.sh', '#!/bin/sh\nbash other.sh\n'), ('tool.py', '#!/usr/bin/python3\n# t3 pair\n'),
                           ('bin.sh', '\0ELF t3 pair\n')):
            with open(os.path.join(d, name), 'w') as f:
                f.write(text)
            os.chmod(os.path.join(d, name), 0o755)
        for cmd in ('bash other.sh', 'sh -e ./other.sh', './other.sh', 'source other.sh', '. other.sh', './plain',
                    f'{d}/other.sh', 'sh < other.sh', 'cat other.sh | bash', './plain 2>&1 | tail -1'):
            with self.subTest(cmd=cmd):
                why = self.g.decide(cmd, d)
                self.assertIsNotNone(why, cmd)
                self.assertIn('T3 CLI', why)
                self.assertIn('script', why)
        for cmd in ('bash own.sh', 'bash stash.sh', 'bash deeper.sh', './tool.py', 'bash bin.sh', 'cat other.sh',
                    'bash -n other.sh', 'bash missing.sh', 'bash "$D/other.sh"'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, d), cmd)
        self.assertIsNone(self.g.decide('bash other.sh', None))   # a relative path needs the folder

    def test_a_heavy_row_of_the_machines_own(self):
        self.assertIn('the whole suite', self.g.decide('pnpm test', self.tmp))
        self.assertIsNone(self.g.decide('pnpm test src/a.test.ts', self.tmp))
        self.assertIsNone(self.g.decide('vp test', self.tmp))   # the machine's rows replace the defaults

    def test_a_rule_turned_off_passes(self):
        machine = fx.machine_file(tempfile.mkdtemp(dir=self.tmp), {'ruleGuard': {'off': ['gitStash', 'heredoc']}})
        g = fx.load_hook('rule-guard', machine)
        self.assertIsNone(g.decide('git stash'))
        self.assertIsNone(g.decide('cat > b <<EOF\n`x`\nEOF'))
        self.assertIsNotNone(g.decide('vp test'))

    def test_search_roots_are_exact_and_can_include_another_disk(self):
        machine = fx.machine_file(tempfile.mkdtemp(dir=self.tmp), {'ruleGuard': {
            'wideSearchRoots': ['/', '/home', '/Users', '/mnt/shared/']}})
        g = fx.load_hook('rule-guard', machine)
        self.assertIn('git ls-files', g.decide('find shared', '/mnt'))
        self.assertIsNone(g.decide('find shared/project', '/mnt'))

    def test_a_bad_row_or_key_keeps_the_defaults_and_says_so(self):
        for part, still in (({'off': ['nope']}, 'git stash'), ({'heavyCommands': [{'words': []}]}, 'pnpm x'),
                            ({'wideSearchRoots': []}, 'find /'), ({'wideSearchRoots': ['bad']}, 'find /home'),
                            ({'upstreamRepos': 'x'}, 'git stash'), ({'t3Names': ['a b']}, 't3 serve')):
            with self.subTest(part=part):
                machine = fx.machine_file(tempfile.mkdtemp(dir=self.tmp), {'ruleGuard': part})
                g = fx.load_hook('rule-guard', machine)
                self.assertTrue(g.SETTINGS_PROBLEM)
                if still != 'pnpm x':
                    self.assertIsNotNone(g.decide(still), part)
                else:   # the bad row is left out, so no heavy row at all
                    self.assertEqual(g.SETTINGS['heavyCommands'], [])



class LiveDatabase(unittest.TestCase):
    """liveDatabase (#3459): a file of ruleGuard.liveDatabases is not copied with a file tool while it is in use."""

    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        os.makedirs(os.path.join(self.home, '.app/data'))
        self.db = os.path.join(self.home, '.app/data/live.sqlite')
        open(self.db, 'w').close()
        os.symlink(self.db, os.path.join(self.home, 'link'))
        self.addCleanup(fx.use_machine, fx.NO_MACHINE)
        machine = fx.machine_file(tempfile.mkdtemp(dir=self.home), {'ruleGuard': {
            'liveDatabases': [{'file': '~/.app/data/live.sqlite', 'use': 'app copy-database NEW_FILE'}]}})
        env = mock.patch.dict(os.environ, {'HOME': self.home})
        env.start()
        self.addCleanup(env.stop)
        self.g = fx.load_hook('rule-guard', machine)
        fx.use_machine(machine)

    def fast_passes(self, cmd, cwd):
        from agent_guards import fast
        return fast.rule(json.dumps({'tool_name': 'Bash', 'cwd': cwd, 'tool_input': {'command': cmd}}).encode(), {})

    def test_a_copy_of_it_is_refused_with_the_command_that_copies_it(self):
        for cmd in ('cp ~/.app/data/live.sqlite /w/a.sqlite', f'cp --reflink=always {self.db} a.sqlite',
                    'cd ~/.app/data && cp live.sqlite /w/', 'cp "$HOME/.app/data/live.sqlite" /w/a',
                    'cp ${HOME}/.app/data/live.sqlite{,-wal} /w/', 'cp ~/.app/data/live.sqlite* /w/',
                    'cp -t /w ~/.app/data/live.sqlite', 'cp ~/link /w/a', 'cp -a ~/.app /w/', 'cp -r ~/.app/* /w/', 'sudo cp -r ~/.app/data /w',
                    'install -m 600 ~/.app/data/live.sqlite /w/a', 'rsync -a ~/.app/ /w/',
                    'rsync --info=progress2 ~/.app/data/live.sqlite host:/w/', f'dd if={self.db} of=/w/a bs=1M',
                    f'dd < {self.db} > /w/a', 'cat ~/.app/data/live.sqlite > /w/a', f'cat < {self.db} >> /w/a',
                    f"xfs_io -f -c 'reflink {self.db}' /w/a", f"bash -c 'cp {self.db} /w/a'"):
            with self.subTest(cmd=cmd):
                self.assertIn('`app copy-database NEW_FILE`', self.g.decide(cmd, '/tmp') or 'passed')
                self.assertFalse(self.fast_passes(cmd, '/tmp'), 'the fast path must leave it to the guard')

    def test_reading_it_naming_it_and_other_copies_pass(self):
        for cmd in (f'sqlite3 -readonly {self.db} "SELECT 1"', f"sqlite3 'file:{self.db}?mode=ro' .tables",
                    f'ls -l {self.db}', f'sha256sum < {self.db}', f'cat {self.db} 2>/dev/null | head -c 16',
                    f'dd if={self.db} of=/dev/null', f'cp /w/old.sqlite {self.db}', f'echo "never cp {self.db} /w"',
                    f"git commit -m 'cp {self.db} a is refused'", f"cat > /w/n.md <<'EOF'\ncp {self.db} /w/a\nEOF",
                    'cp ~/.app/data/other.sqlite /w/', 'cp ~/.app/* /w/', 'cp /w/data/live.sqlite /w/b',
                    'cp "$COPY/live.sqlite" /w/b', 'rsync -a --exclude data ~/.app/ /w/', 'rsync -a ~/other/ /w/',
                    "rsync -a --exclude='live.sqlite*' ~/.app/ /w/", f"ssh host 'cp {self.db} /w/a'",
                    'app copy-database /w/a.sqlite'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, '/tmp'))


class Scripts(unittest.TestCase):
    """`vp run NAME` (and pnpm, npm, bun, yarn) runs a package.json script: judged as the command it runs, in the
    nearest package.json from the folder it runs in. The repo's root `test`, `typecheck` and `tc` are whole-repo
    runs."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='rule-guard-scripts-')
        cls.pkg = os.path.join(cls.tmp, 'packages', 'a')
        os.makedirs(os.path.join(cls.pkg, 'src'))
        typecheck = 'vp run -r --cache --concurrency-limit 4 typecheck'
        for where, scripts in ((cls.tmp, {'test': 'vp run -r test', 'typecheck': typecheck, 'tc': typecheck,
                                          'test:cached': 'node scripts/test-cached.ts', 'fmt': 'vp fmt',
                                          'all': 'vp fmt && vp run tc', 'loop': 'vp run loop2', 'loop2': 'vp run loop',
                                          'lint': 'vp lint'}),
                               (cls.pkg, {'test': 'vitest run src/a.test.ts',
                                          'typecheck': 'effect-tsgo tsrs --noEmit'})):
            with open(os.path.join(where, 'package.json'), 'w') as f:
                json.dump({'name': 'x', 'scripts': scripts}, f)
        with open(os.path.join(cls.tmp, 'pnpm-workspace.yaml'), 'w') as f:
            f.write('packages:\n  - packages/*\n')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_a_root_script_that_runs_the_whole_repo_is_refused(self):
        for cmd in ('vp run test', 'vp run typecheck', 'vp run tc', 'vp run all', 'pnpm test', 'pnpm run tc',
                    'pnpm tc', 'npm test', 'npm run typecheck', 'npm run-script tc', 'bun run test', 'yarn tc',
                    'yarn run test', 'cd packages && vp run test', 'cd packages/a && cd ../.. && vp run tc'):
            with self.subTest(cmd=cmd):
                why = G.decide(cmd, self.tmp)
                self.assertIsNotNone(why, cmd)
                self.assertIn('whole', why)
                self.assertIn('package.json', why)
        self.assertIn('vp run -r test', G.decide('vp run test', self.tmp))   # names what the script runs

    def test_other_scripts_and_a_package_folder_pass(self):
        for cmd, cwd in (('vp run test:cached', self.tmp), ('vp run fmt', self.tmp), ('vp run lint', self.tmp),
                         ('vp run nope', self.tmp), ('vp run loop', self.tmp), ('vp run test apps/x.test.ts', self.tmp),
                         ('vp run --filter @x/a test', self.tmp), ('pnpm install', self.tmp), ('npm ci', self.tmp),
                         ('vp run test', self.pkg), ('vp run typecheck', self.pkg), ('pnpm test', self.pkg),
                         ('cd packages/a && vp run tc', self.tmp), ('vp run tc', os.path.join(self.pkg, 'src'))):
            with self.subTest(cmd=cmd, cwd=cwd):
                self.assertIsNone(G.decide(cmd, cwd), cmd)

    def test_runner_flags_before_the_script_name_do_not_hide_it(self):
        for cmd in ('vp run --concurrency-limit 4 test', 'vp run --concurrency-limit=4 tc', 'vp run --if-present test',
                    'vp run --log grouped typecheck', 'vp run -v test', 'pnpm -w test', 'pnpm -s test',
                    'pnpm --silent test', 'pnpm -s run test', 'npm -s test', 'npm --silent test',
                    'npm --silent run test', 'yarn -s tc'):
            with self.subTest(cmd=cmd):
                why = G.decide(cmd, self.tmp)
                self.assertIsNotNone(why, cmd)
                self.assertIn('package.json', why)
        # -w (--workspace-root) of vp and pnpm runs the workspace root's script, from any folder in it
        for cmd in ('pnpm -w test', 'vp run -w tc', 'pnpm --workspace-root run typecheck'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(G.decide(cmd, self.pkg), cmd)
        for cmd, cwd in (('vp run --concurrency-limit 4 test', self.pkg), ('pnpm -s test', self.pkg),
                         ('pnpm -s install', self.tmp), ('npm -w packages/a test', self.tmp),
                         ('npm --workspace=packages/a test', self.tmp), ('pnpm -C packages/a test', self.tmp),
                         ('pnpm -F x test', self.tmp), ('vp run --concurrency-limit 4 fmt', self.tmp),
                         ('vp run --help', self.tmp), ('pnpm -s', self.tmp)):
            with self.subTest(cmd=cmd, cwd=cwd):
                self.assertIsNone(G.decide(cmd, cwd), cmd)

    def test_after_a_cd_it_cannot_follow_a_script_is_the_workspace_roots(self):
        """`cd "$VAR"`: the folder is unknown, so the script is looked up at the root of the workspace it sees (refuse
        the whole-suite scripts), not in the folder it saw last."""
        for cmd, cwd in (('cd "$ROOT" && vp run test', self.pkg), ('cd "$X" && pnpm tc', self.pkg),
                         ('pushd "$X" && npm test', os.path.join(self.pkg, 'src')),
                         ('cd "$PKG" && vp run test', self.tmp)):
            with self.subTest(cmd=cmd, cwd=cwd):
                self.assertIsNotNone(G.decide(cmd, cwd), cmd)
        with tempfile.TemporaryDirectory() as bare:   # no package.json above: nothing to look up
            for cmd, cwd in (('cd "$PKG" && vp run fmt', self.pkg), ('cd "$WT" && vp run test', bare),
                             ('cd "$PKG" && vp run test src/a.test.ts', self.tmp)):
                with self.subTest(cmd=cmd, cwd=cwd):
                    self.assertIsNone(G.decide(cmd, cwd), cmd)

    def test_the_reason_after_a_cd_it_cannot_follow_names_a_one_package_run(self):
        why = G.decide('cd "$WT/packages/a" && vp run test', self.pkg)
        self.assertIn('cannot know', why)
        self.assertIn('`vp run --filter PKG test`', why)
        self.assertIn('literal path', why)
        self.assertNotIn('--filter PKG', G.decide('vp run test', self.tmp))   # a folder it knows: no such advice

    def test_heavy_off_passes_scripts_too(self):
        machine = fx.machine_file(tempfile.mkdtemp(dir=self.tmp), {'ruleGuard': {'off': ['heavy']}})
        self.assertIsNone(fx.load_hook('rule-guard', machine).decide('vp run test', self.tmp))
        fx.use_machine(fx.NO_MACHINE)


# what `heavy reservation --json` says where heavy runs jobs, and a Mac's heavy, which only answers facts (#3444)
RUNS_JOBS = '#!/bin/sh\necho \'{"v": 1, "inHeavy": false}\'\n'
FACTS_ONLY = '#!/bin/sh\necho "heavy: reservation: cannot read the cgroup of this process" >&2\nexit 1\n'


def heavy_on_path(tmp, answer=RUNS_JOBS):
    """PATH with a `heavy` in it that runs jobs (the part's fix runs it): the job parts need one (#1616, #3444)."""
    os.makedirs(os.path.join(tmp, 'heavy-bin'), exist_ok=True)
    path = os.path.join(tmp, 'heavy-bin', 'heavy')
    with open(path, 'w') as f:
        f.write(answer)
    os.chmod(path, 0o755)
    return mock.patch.dict(os.environ, {'PATH': os.path.dirname(path) + ':/usr/bin:/bin'})


class TestJobs(unittest.TestCase):
    """#1538: where the machine file says heavy works for the agents (ruleGuard.testJobs), a Node or Python test run
    runs only as a heavy job (`heavy --kind test`): queued for memory, learned per kind, capped in heavy.slice."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='rule-guard-tests-')
        with open(os.path.join(cls.tmp, 'package.json'), 'w') as f:
            json.dump({'scripts': {'test': 'vitest run', 'test:job': 'heavy --kind test -- vitest run',
                                   'lint': 'oxlint .'}, 'workspaces': ['packages/*']}, f)
        for name, scripts in (('web', {'test': 'vitest run --project web'}), ('docs', {'test': 'echo none'})):
            os.makedirs(os.path.join(cls.tmp, 'packages', name))
            with open(os.path.join(cls.tmp, 'packages', name, 'package.json'), 'w') as f:
                json.dump({'name': name, 'scripts': scripts}, f)
        cls.machine = fx.machine_file(cls.tmp, {'ruleGuard': {'testJobs': True, 'testMb': 1024}})
        with heavy_on_path(cls.tmp):
            cls.g = fx.load_hook('rule-guard', cls.machine)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        fx.use_machine(fx.NO_MACHINE)

    def test_a_bare_test_run_is_refused_with_the_heavy_command_to_run(self):
        for cmd, run in (('vitest run a.test.ts', 'vitest run a.test.ts'),
                         ('vp test run src/a.test.ts', 'vp test run src/a.test.ts'),
                         ('npx vitest run', 'npx vitest run'), ('pnpm vitest run', 'pnpm vitest run'),
                         ('python3 -B tools/x.test.py', 'python3 -B tools/x.test.py'),
                         ('python3 -m pytest -q', 'python3 -m pytest -q'), ('node --test a.test.mjs', None),
                         ('cd sub && timeout 600 pytest -x', 'timeout 600 pytest -x'),
                         ("bash -c 'vitest run'", 'vitest run'), ('npm test', 'npm test'),
                         ('heavy --mb 900 -- vitest run', 'vitest run')):
            with self.subTest(cmd=cmd):
                why = self.g.decide(cmd, self.tmp)
                self.assertIsNotNone(why, cmd)
                self.assertIn('test job', why)
                self.assertIn('never run it bare', why)
                if run:
                    self.assertIn(f'`heavy --kind test --mb 1024 -- {run}`', why)
        self.assertIn('without --kind is not enough', self.g.decide('heavy vitest run', self.tmp))
        self.assertIn('"test" script of', self.g.decide('npm test', self.tmp))

    def test_a_playwright_run_is_a_bigger_job_of_its_own_kind(self):
        """#2840: half a GB a worker; several runs at once took 4.8 GB in one agent's session."""
        for cmd in ('playwright test', 'npx playwright test a.spec.ts --workers=1', 'pnpm exec playwright test',
                    'pnpm playwright test'):
            with self.subTest(cmd=cmd):
                self.assertIn(f'`heavy --kind test.playwright --mb 2304 -- {cmd}`', self.g.decide(cmd, self.tmp) or '')
        for cmd in ('npx playwright install chromium', 'playwright test --help',
                    'heavy --kind test.playwright --mb 2304 -- npx playwright test'):
            self.assertIsNone(self.g.decide(cmd, self.tmp), cmd)

    def test_a_test_run_already_in_a_heavy_job_passes_so_nothing_is_wrapped_twice(self):
        for cmd in ('heavy --kind test --mb 1024 -- vitest run a.test.ts', 'heavy --kind=test.unit pytest -q',
                    'heavy --kind test --step unit --wait 600 -- timeout 600 python3 -B tools/x.test.py',
                    't3-capacity 1536 && heavy --kind test -- vp test run src/a.test.ts',
                    "heavy --kind test -- bash -c 'cd sub && vitest run'", 'pnpm run test:job', 'pnpm lint',
                    'pytest --help', 'python3 tools/build.py', 'echo vitest', "ssh host 'vitest run'"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, self.tmp), cmd)

    def assert_refused(self, cmds):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                why = self.g.decide(cmd, self.tmp)
                self.assertIsNotNone(why, cmd)
                self.assertIn('test job', why)

    def test_a_script_whose_name_only_holds_test_is_no_test_run(self):
        """#1616: pytest's names are test_*.py and *_test.py; `latest_report.py` is no test."""
        for cmd in ('python3 latest_report.py', 'python3 tools/contest_score.py', 'python3 attest_x.py'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, self.tmp), cmd)
        self.assert_refused(['python3 test_x.py', 'python3 -B tools/test_x.py', 'python3 x_test.py'])

    def test_a_test_script_run_in_other_packages_or_another_folder_is_a_test_run(self):
        """#1616: a scope flag runs the script of other packages (looked up in the workspace's packages) or of a
        folder (looked up there)."""
        self.assert_refused(['pnpm --filter web test', 'pnpm -r test', 'npm --prefix packages/web test',
                             'vp run --filter web test', 'pnpm -C packages/docs vitest', 'npm -ws test',
                             'pnpm --dir=packages/web test'])
        for cmd in ('npm --prefix packages/docs test', 'pnpm -r lint', 'pnpm -C packages/docs install'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, self.tmp), cmd)

    def test_a_loop_over_test_files_is_a_test_run(self):
        """#1616: `for f in *.test.py; do python3 "$f"; done` runs each test file bare."""
        self.assert_refused(['for f in tools/*.test.py; do python3 "$f"; done',
                             'for t in a.test.ts b.test.ts; do vitest run "${t}" || exit 1; done'])
        self.assertIsNone(self.g.decide('for f in *.md; do python3 tools/lint.py "$f"; done', self.tmp))

    def test_uv_run_and_a_versioned_python_are_test_runs_too(self):
        self.assert_refused(['uv run pytest -q', 'uv run --with pytest-xdist pytest', 'uvx pytest',
                             'uv run python -m pytest', 'python3.12 -m pytest', 'python3.12 tools/x.test.py'])

    def test_text_piped_into_a_shell_is_read_as_its_commands(self):
        """#1616: `echo CMD | bash` runs CMD; the whole-run rule (heavy) had the same gap."""
        self.assert_refused(['echo "vitest run" | bash', "printf 'pytest -q\\n' | sh"])
        self.assertIn('whole', G.decide('echo "vp test" | bash', self.tmp))
        self.assertIsNone(self.g.decide('echo "vitest run" | tee notes.txt', self.tmp))

    def test_where_heavy_runs_no_jobs_the_command_runs_and_the_hook_says_why_once(self):
        """#1616, #3444: a refusal whose fix (`heavy --kind test ..`) cannot run here would block every test. No heavy, or
        one that only answers facts: the test runs, and the session is told once."""
        folder = os.path.join(self.tmp, 'no-jobs')
        os.makedirs(folder)
        event = {'hook_event_name': 'PreToolUse', 'session_id': 'no-jobs', 'tool_name': 'Bash', 'cwd': self.tmp,
                 'tool_input': {'command': 'vitest run a.test.ts'}}
        with heavy_on_path(folder, FACTS_ONLY):
            facts_only = os.environ['PATH']
        for path, why in ((facts_only, 'cannot read the cgroup'), ('/usr/bin:/bin', 'no `heavy` on PATH')):
            with self.subTest(why):
                env = {'PATH': path, 'HOME': folder}
                r = fx.run_hook('rule-guard', event, self.machine, env=env)
                self.assertEqual(r.returncode, 0, r.stderr)
                said = json.loads(r.stdout)['systemMessage']
                self.assertIn('ruleGuard.testJobs cannot be on here', said)
                self.assertIn(why, said)
                r = fx.run_hook('rule-guard', event, self.machine, env=env)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))

    def test_off_unless_the_machine_file_says_heavy_works_here(self):
        """A host where the agent has no systemd user manager (heavy cannot start a scope there) or no heavy kit:
        the machine file leaves testJobs off, and a test run passes as before."""
        self.assertFalse(fx.config.defaults('ruleGuard')['testJobs'])
        g = fx.load_hook('rule-guard')
        for cmd in ('vitest run a.test.ts', 'python3 -m pytest', 'npm test'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(g.decide(cmd, self.tmp), cmd)
        fx.use_machine(fx.NO_MACHINE)


class TypecheckJobs(unittest.TestCase):
    """Where the machine file says so (ruleGuard.typecheckJobs), a type check runs only as a `heavy --kind typecheck`
    job. 12-18: `heavy npx effect-tsgo tsc` (plain heavy: nothing reserved or learned) grew to 12 GB on 2.5 GB free."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='rule-guard-tests-')
        with open(os.path.join(cls.tmp, 'package.json'), 'w') as f:
            json.dump({'scripts': {'check': 'vp run --filter m typecheck && effect-tsgo vp check',
                                   'check:changed': 'node scripts/check-changed.ts',
                                   'tc:job': 'heavy --kind typecheck -- tsc --noEmit', 'fmt': 'vp fmt'}}, f)
        with heavy_on_path(cls.tmp):
            cls.g = fx.load_hook('rule-guard', fx.machine_file(cls.tmp, {'ruleGuard': {'typecheckJobs': True}}))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        fx.use_machine(fx.NO_MACHINE)

    def test_a_bare_or_plain_heavy_type_check_is_refused_with_the_job_to_run(self):
        for cmd, run in (('cd apps/server && heavy npx effect-tsgo tsc --noEmit -p tsconfig.json',
                          'npx effect-tsgo tsc --noEmit -p tsconfig.json'),
                         ('npx tsc --noEmit', 'npx tsc --noEmit'), ('tsgo -p .', 'tsgo -p .'),
                         ('effect-tsgo tsc@next --build', 'effect-tsgo tsc@next --build'),
                         ('vp lint src', 'vp lint src'), ('vp run check src/a.ts', 'vp run check src/a.ts'),
                         ('vp run --filter x typecheck', 'vp run --filter x typecheck'),
                         ('timeout 900 heavy --wait 60 -- effect-tsgo vp check a.ts', 'effect-tsgo vp check a.ts')):
            with self.subTest(cmd=cmd):
                why = self.g.decide(cmd, self.tmp)
                self.assertIsNotNone(why, cmd)
                self.assertIn('typecheck job', why)
                self.assertIn(f'`heavy --kind typecheck -- {run}`', why)
        self.assertIn('without --kind is not enough', self.g.decide('heavy tsc', self.tmp))

    def test_a_lint_of_named_files_and_the_forks_lint_scripts_get_their_own_smaller_job(self):
        """#2840: one file's lint (1.3 GB) must not reserve what the whole repo's check learned (6 GB)."""
        for cmd, job in (('vp lint src/a.ts', 'typecheck.files --mb 1536'),
                         ('npx effect-tsgo vp lint --quiet src/a.tsx b.ts', 'typecheck.files --mb 1536'),
                         ('node scripts/lint-staged.ts a.ts', 'typecheck.files --mb 1536'),
                         ('node scripts/check-changed.ts', 'typecheck.changed --mb 5248'),
                         ('vp run check:changed', 'typecheck.changed --mb 5248')):
            with self.subTest(cmd=cmd):
                self.assertIn(f'`heavy --kind {job} -- {cmd}`', self.g.decide(cmd, self.tmp) or '')
                self.assertIsNone(self.g.decide(f'heavy --kind {job} -- {cmd}', self.tmp))
        for cmd in ('node --check scripts/check-changed.test.ts', 'cat scripts/check-changed.ts'):
            self.assertIsNone(self.g.decide(cmd, self.tmp), cmd)

    def test_a_type_check_in_a_heavy_job_or_no_type_check_passes(self):
        for cmd in ('heavy --kind typecheck -- npx effect-tsgo tsc --noEmit', 'heavy --kind=test -- vp lint a.ts',
                    'pnpm run tc:job', 'vp run fmt', 'vp fmt a.ts', 'tsc --help', 'echo tsc', "ssh host 'tsc'"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, self.tmp), cmd)

    def test_a_version_call_checks_nothing_and_passes(self):
        for cmd in ('tsc --version', 'npx tsc -v', 'tsgo -v', 'pnpm exec vue-tsc --version', 'oxlint --type-aware --version',
                    'npx effect-tsgo tsc --version'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, self.tmp), cmd)
        self.assertIsNotNone(self.g.decide('vp check -v', self.tmp))   # -v is a version flag of tsc's family only

    def test_off_unless_the_machine_file_says_heavy_works_here(self):
        self.assertFalse(fx.config.defaults('ruleGuard')['typecheckJobs'])
        self.assertIsNone(fx.load_hook('rule-guard').decide('npx effect-tsgo tsc --noEmit', self.tmp))
        fx.use_machine(fx.NO_MACHINE)


class RenderJobs(unittest.TestCase):
    """#3131: where the machine file says heavy works for the agents (ruleGuard.renderJobs), a render in the background
    runs only as a heavy job. Seen: a 5.2 GB render started by the agent's own script (`./render desk 1`), which heavy
    never saw, so the parts of a script are judged too."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='rule-guard-tests-')
        os.makedirs(os.path.join(cls.tmp, 'tools'))
        run = 'exec nice -n 19 "$B/blender" -b --python-exit-code 3 -P room.py -- view=$1 scale=$2\n'
        for name, text in (('render', f'#!/bin/bash\n# render view scale\n{run}'),
                           ('fn.sh', 'room() { "$B/blender" --background -P room.py -- "$@"; }\nroom a\n'),
                           ('queued.sh', '#!/bin/sh\nheavy --kind render --mb 900 -- blender -b a.blend -a\n'),
                           ('version.sh', '#!/bin/sh\nblender --version\nssh host "blender -b a.blend -a"\n'),
                           ('tests.sh', '#!/bin/sh\nvitest run\n')):
            with open(os.path.join(cls.tmp, 'tools', name), 'w') as f:
                f.write(text)
            os.chmod(f.name, 0o755)
        with open(os.path.join(cls.tmp, 'package.json'), 'w') as f:
            json.dump({'scripts': {'render': 'blender -b a.blend -a'}}, f)
        cls.machine = fx.machine_file(cls.tmp, {'ruleGuard': {'renderJobs': True, 'renderMb': 4096, 'testJobs': True}})
        with heavy_on_path(cls.tmp):
            cls.g = fx.load_hook('rule-guard', cls.machine)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        fx.use_machine(fx.NO_MACHINE)

    def assert_refused(self, cases):
        for cmd, run in cases:
            with self.subTest(cmd=cmd):
                why = self.g.decide(cmd, self.tmp)
                self.assertIsNotNone(why, cmd)
                self.assertIn('a render job', why)
                self.assertIn(f'`heavy --kind render --mb 4096 -- {run}`', why)

    def test_a_bare_render_is_refused_with_the_heavy_command_to_run(self):
        self.assert_refused([(c, c) for c in (
            'blender -b a.blend -a', '/opt/b-4.5/blender --background -P room.py', 'blender a.blend -b -f 1',
            'nice -n 19 blender -noaudio -b a.blend -a', 'pnpm render',
            'blender -b -P room.py -- --help')] + [   # behind `--`: the scene script's own argument
            ('X=1 blender -b a.blend -a', 'blender -b a.blend -a'),
            ('heavy --mb 900 -- blender -b a.blend -a', 'blender -b a.blend -a')])

    def test_headless_chrome_is_a_small_job_and_a_custom_list_replaces_the_row(self):
        """#2840: one page takes up to 0.5 GB, so its job is small; a loop of them in one session took 6 GB."""
        for cmd in ('chromium --headless=new --screenshot=a.png a.html', '/opt/google/chrome/chrome --no-sandbox --headless a',
                    'google-chrome-stable --headless --dump-dom a', '~/x/chrome-headless-shell --screenshot a.html'):
            with self.subTest(cmd=cmd):
                self.assertIn('`heavy --kind render.page --mb 640 -- ', self.g.decide(cmd, self.tmp) or '')
        self.assertIsNotNone(self.g.decide('for i in 1 2; do chromium --headless --screenshot=$i.png a.html; done', self.tmp))
        for cmd in ('chromium a.html', 'chromium --version', 'pkill chrome', 'conhost.exe --headless x',
                    'heavy --kind render.page --mb 640 -- chromium --headless a.html'):
            self.assertIsNone(self.g.decide(cmd, self.tmp), cmd)
        with mock.patch.dict(self.g.SETTINGS, {'renderCommands': [{'words': ['blender', '-b']}]}):
            self.assertIsNone(self.g.decide('chromium --headless a.html', self.tmp))

    def test_a_render_a_script_starts_is_refused_with_the_script_as_the_job(self):
        self.assert_refused([
            ('cd tools && ./render desk 1 > a.log 2>&1 && ./render phone 1 > b.log 2>&1; tail -2 a.log', './render desk 1'),
            ("nohup setsid bash -c './tools/render desk 1 > a.log 2>&1' >/dev/null 2>&1 &", './tools/render desk 1'),
            ('timeout 100 bash tools/fn.sh', 'timeout 100 bash tools/fn.sh'), ('heavy tools/fn.sh', 'tools/fn.sh'),
            ('. tools/render desk', 'bash tools/render desk'), ('sh < tools/fn.sh', 'bash tools/fn.sh'),
            # written by the same call: not on disk yet, or an older text there
            ("cat > new.sh <<'E'\nblender -b a.blend -a\nE\nchmod +x new.sh; ./new.sh x", './new.sh x')])
        self.assertIn('script ./tools/render', self.g.decide('./tools/render desk 1', self.tmp))
        self.assertIsNone(self.g.decide("cat > tools/fn.sh <<'E'\necho no\nE\nbash tools/fn.sh", self.tmp))

    def test_short_calls_a_window_a_heavy_job_and_other_machines_pass(self):
        for cmd in ('blender --version', 'blender -b --version', 'blender -v', 'blender --help', 'blender -b -h',
                    'blender a.blend', 'which blender', 'echo blender -b', 'cat tools/render', 'bash -n tools/render',
                    "ssh host 'blender -b a.blend -a'", 'heavy --kind render --mb 900 -- blender -b a.blend -a',
                    'heavy --kind=render ./tools/render desk 1', "heavy --kind render -- bash -c './tools/render desk'",
                    './tools/queued.sh', './tools/version.sh',
                    './tools/tests.sh'):   # a script's tests stay the project's business, also with testJobs on
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, self.tmp), cmd)

    def test_off_by_default_without_heavy_and_with_an_older_config_code(self):
        self.assertFalse(fx.config.defaults('ruleGuard')['renderJobs'])
        with mock.patch.dict(os.environ, {'PATH': '/nonexistent'}):
            g = fx.load_hook('rule-guard', self.machine)
        self.assertIn('ruleGuard.renderJobs', g.no_jobs())
        older = {k: v for k, v in self.g.SETTINGS.items() if not k.startswith('render')}
        with mock.patch.object(self.g, 'SETTINGS', older):
            for g in (g, self.g, G):
                self.assertIsNone(g.decide('blender -b a.blend -a', self.tmp))
                self.assertIsNone(g.decide('./tools/render desk 1', self.tmp))


class IssueLabels(unittest.TestCase):
    """#1255: `gh issue create` for a repo of ruleGuard.issueLabels needs a label of each prefix. gh is a stand-in on
    PATH that lists the labels in labels.json (no file: it fails) and writes down its calls."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='rule-guard-labels-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(fx.use_machine, fx.NO_MACHINE)
        gh = os.path.join(self.tmp, 'gh')
        with open(gh, 'w') as f:
            f.write(f'#!/bin/sh\necho "$*" >> {self.tmp}/calls\nexec cat {self.tmp}/labels.json\n')
        os.chmod(gh, 0o755)
        env = mock.patch.dict(os.environ, {'PATH': f'{self.tmp}:{os.environ["PATH"]}'})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('GH_REPO', None)
        self.labels('type:bug', 'type:ops', 'size:small', 'size:big', 'area:ci', 'question')
        self.g = self.load({'issueLabels': {FORK: ['type:', 'size:', 'area:']}})

    def load(self, part):
        self.machine = fx.machine_file(self.tmp, {'ruleGuard': part})
        return fx.load_hook('rule-guard', self.machine)

    def labels(self, *names):
        with open(os.path.join(self.tmp, 'labels.json'), 'w') as f:
            json.dump([{'name': n} for n in names], f)

    def calls(self):
        try:
            with open(os.path.join(self.tmp, 'calls')) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def test_a_missing_group_is_refused_with_the_labels_to_pick_from(self):
        why = self.g.decide(f'gh issue create -R {FORK} -t x -b y --label type:bug')
        self.assertIn('has no `size:` and no `area:` label', why)
        self.assertIn('one of: size:big, size:small\n', why)
        self.assertIn('one of: area:ci\n', why)
        self.assertNotIn('type:ops', why)   # that group is there
        self.assertIn('checklist item', why)
        for cmd in (f'gh issue new --repo={FORK.upper()} -t x', f'gh -R {FORK} issue create -t x',
                    f'GH_REPO={FORK} gh issue create -t x', f'gh issue create -R https://github.com/{FORK} -t x',
                    f'gh issue create -R {FORK} -t --label -b type:bug,size:small,area:ci',   # a title and a body
                    f'gh issue create -R {FORK} -t "$T" -b "$(cat body.md)" -l question'):
            with self.subTest(cmd=cmd):
                self.assertIn('issueLabels', self.g.decide(cmd) or '')

    def test_one_of_each_group_passes_in_every_spelling_without_asking_gh(self):
        for labels in ('--label type:bug,size:small,area:ci', '-l type:bug -l size:small --label=area:ci',
                       '-ltype:bug -l=Size:Small --label "area:ci, question"'):
            with self.subTest(labels=labels):
                self.assertIsNone(self.g.decide(f'gh issue create -R {FORK} -t x {labels}'))
        self.assertEqual(self.calls(), [])

    def test_what_it_cannot_tell_passes_without_asking_gh(self):
        for cmd in ('gh issue create -t x', f'gh issue create -R {UP} -t x', 'gh issue create -R "$REPO" -t x',
                    f'gh issue create -R {FORK} -t x --label "$LABELS"', f'gh issue create -R {FORK} "${{args[@]}}"',
                    f'echo type:bug | xargs gh issue create -R {FORK} -t x -l', f'gh issue create -R {FORK} --web',
                    f'gh issue create -wR {FORK}', f'gh issue create -R {FORK} -T bug.md -t x',
                    f'gh issue create -R {FORK} --recover f', f'gh issue create -R {FORK} --help',
                    f'gh issue comment 5 -R {FORK} -b x', f'gh pr create -R {FORK} -t x',
                    f'echo "gh issue create -R {FORK} -t x"'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd))
        self.assertEqual(self.calls(), [])

    def test_a_repo_without_such_labels_or_whose_labels_cannot_be_read_passes(self):
        cmd = f'gh issue create -R {FORK} -t x'
        self.labels('type:bug', 'question')   # only one of the groups exists yet: only that one is asked for
        self.assertIn('has no `type:` label', self.g.decide(cmd))
        self.labels('question')
        self.assertIsNone(self.g.decide(cmd))
        os.remove(os.path.join(self.tmp, 'labels.json'))   # gh fails (no network, no access)
        self.assertIsNone(self.g.decide(cmd))
        self.assertEqual(self.calls(), [f'label list --repo={FORK} --limit 1000 --json name'] * 3)

    def test_t3_s_own_create_issue_tool_needs_the_same_labels(self):
        tool, clone = 'mcp__t3-code__create_issue', os.path.join(self.tmp, 'clone')
        subprocess.run(['git', 'init', '-q', clone], check=True)
        subprocess.run(['git', '-C', clone, 'remote', 'add', 'origin', f'git@github.com:{FORK}.git'], check=True)
        full = ['type:bug', 'Size:Small', 'area:ci']
        for given, refused in (({'scope': FORK, 'labels': ['type:bug']}, True), ({}, True),   # {}: the clone's repo
                               ({'scope': FORK.upper(), 'projectId': 'p', 'labels': []}, True),
                               ({'scope': FORK, 'labels': full}, False), ({'labels': full}, False),
                               ({'projectId': 'p'}, False), ({'scope': UP}, False),
                               ({'scope': FORK, 'labels': 'type:bug'}, False),   # not a list: not T3's input
                               ({'owner': 'a', 'repo': 'b'}, False)):   # another server's tool
            for via in (None, 'fast'):
                with self.subTest(given=given, via=via), mock.patch.object(fx, 'VIA', via):
                    r = fx.run_hook('rule-guard', {'hook_event_name': 'PreToolUse', 'tool_name': tool, 'cwd': clone,
                                                   'tool_input': {'title': 't', 'body': 'b', **given}}, self.machine)
                    self.assertEqual(r.returncode, 2 if refused else 0, r.stderr)
                    if refused:
                        self.assertIn('ruleGuard.issueLabels', r.stderr)
                        self.assertIn('`labels`, one of: size:big, size:small', r.stderr)
        self.assertNotIn('--label', self.g.decide_create(tool, {'title': 't', 'scope': FORK}))

    def test_no_config_an_old_one_a_wrong_type_and_off_change_nothing(self):
        for part, problem in (({}, False), ({'upstreamRepos': [UP]}, False), ({'issueLabels': [FORK]}, True),
                              ({'issueLabels': {FORK: 'type:'}}, True), ({'issueLabels': {'x': ['type:']}}, True),
                              ({'issueLabels': {FORK: ['type:']}, 'off': ['issueLabels']}, False)):
            with self.subTest(part=part):
                g = self.load(part)
                self.assertEqual(bool(g.SETTINGS_PROBLEM), problem)
                self.assertIsNone(g.decide(f'gh issue create -R {FORK} -t x'))
                self.assertIsNotNone(g.decide('git stash'))   # the other rules stay
        self.assertEqual(self.calls(), [])


class IssueDuplicates(unittest.TestCase):
    """#1769: a new issue for a repo of ruleGuard.issueDuplicates is compared with the issues it has. gh is a stand-in
    on PATH that answers the GraphQL call with <name of the repo>.json (no file: it fails) and writes down the repo it
    was asked for; HOME (the cache) is the test's own."""
    TITLE = 'golive switch: the verify step asks the wrong address'
    PRIVATE = 'example-fork/private'

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='rule-guard-issues-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(fx.use_machine, fx.NO_MACHINE)
        with open(os.path.join(self.tmp, 'gh'), 'w') as f:
            f.write(f'#!/bin/sh\nfor a; do case $a in name=*) n=${{a#name=}};; esac; done\necho "$n" >> {self.tmp}/calls\n'
                    f'[ ! -e {self.tmp}/slow ] || exec sleep 20\nexec cat "{self.tmp}/$n.json"\n')
        os.chmod(os.path.join(self.tmp, 'gh'), 0o755)
        env = mock.patch.dict(os.environ, {'PATH': f'{self.tmp}:{os.environ["PATH"]}', 'HOME': self.tmp})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('GH_REPO', None)
        self.issues((12, 'golive switch: verify asks one address only'), (13, 'README: say how to install'))
        self.machine = fx.machine_file(self.tmp, {'ruleGuard': {'issueDuplicates': [FORK, self.PRIVATE]}})
        self.g = fx.load_hook('rule-guard', self.machine)

    def issues(self, *rows, repo=FORK):
        """rows: (number, title[, body[, days since it was closed]])"""
        def node(number, title, body='', days=None):
            at = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days or 0)
            return {'number': number, 'title': title, 'body': body, 'state': 'OPEN' if days is None else 'CLOSED',
                    'closedAt': None if days is None else f'{at:%Y-%m-%dT%H:%M:%SZ}'}
        nodes = [node(*r) for r in rows]
        with open(os.path.join(self.tmp, repo.split('/')[1] + '.json'), 'w') as f:
            json.dump({'data': {'repository': {'a': {'nodes': nodes}, 'b': {'nodes': nodes}}}}, f)

    def calls(self):
        try:
            with open(os.path.join(self.tmp, 'calls')) as f:
                return f.read().split()
        except FileNotFoundError:
            return []

    def forget(self):
        shutil.rmtree(os.path.join(self.tmp, '.cache'), True)

    def create(self, title=TITLE, body='x', repo=FORK):
        return self.g.decide(f"gh issue create -R {repo} -t '{title}' -b '{body}'")

    def test_a_close_issue_is_shown_and_a_line_naming_each_one_shown_lets_it_through(self):
        self.issues((12, 'golive switch: verify asks one address only'), (13, 'README: say how to install'),
                    (15, 'golive switch: verify step, wrong address', '', 3))
        why = self.create()
        self.assertIn('  #12 open: golive switch: verify asks one address only\n', why)
        self.assertIn('  #15 closed: golive switch: verify step, wrong address\n', why)
        self.assertNotIn('#13', why)
        self.assertIn('issue-state', why)
        self.assertIn('\nNot a duplicate of #15, #12: <reason>', why)
        self.assertIsNotNone(self.create(body='Not a duplicate of #12: that one is about IPv6'))
        self.assertIsNotNone(self.create(body='Not a duplicate of #15, #12: <reason>'))
        self.assertIsNone(self.create(body='Text.\n\nNot a duplicate of #12, #15: those are about IPv6\n'))
        self.issues(*[(n, self.TITLE) for n in range(20, 30)])
        self.forget()
        self.assertEqual(self.create().count(' open: '), 5)

    def test_no_close_issue_passes(self):
        for title in ('Usage tab: show every account', 'golive: keep two backups', 'Flaky test fix: review follow-ups'):
            with self.subTest(title=title):
                self.assertIsNone(self.create(title))
        self.issues()   # an empty repository
        self.forget()
        self.assertIsNone(self.create())

    def test_file_names_and_numbers_both_name_count_and_a_closed_issue_must_be_closer(self):
        title, body = 'golive switch: no rollback after a timeout', 'In `kit/lib/switch.py`, seen in #7.'
        other = 'golive switch: wrong exit code on a full disk'
        for row, refused in (((12, other), False), ((12, other, 'switch.py and back.py, from #7'), True),
                             ((12, other, 'switch.py and back.py, from #7', 2), False),
                             ((12, other, 'switch.py and back.py, from other/repo#7'), True),
                             ((12, title, '', 2), True), ((12, title, '', 31), False)):
            with self.subTest(row=row):
                self.issues(row)
                self.forget()
                self.assertEqual(bool(self.create(title, body)), refused)

    def test_the_ways_an_agent_gives_the_repo_and_the_body_are_read(self):
        clone, said = os.path.join(self.tmp, 'clone'), 'Not a duplicate of #12: another step'
        subprocess.run(['git', 'init', '-q', clone], check=True)
        subprocess.run(['git', '-C', clone, 'remote', 'add', 'origin', f'https://github.com/{FORK}.git'], check=True)
        for text, refused in (('x', True), (said, False)):
            with open(os.path.join(clone, 'body.md'), 'w') as f:
                f.write(f'What.\n\n{text}\n')
            for cmd in (f"gh issue create -t '{self.TITLE}' -F body.md",
                        f"gh issue create -t '{self.TITLE}' --body \"$(cat body.md)\"",
                        f"GH_REPO={FORK} gh issue new --title='{self.TITLE}' -b '{text}'",
                        f"gh issue create -R {FORK} -t '{self.TITLE}' -b \"$(cat <<'EOF'\nA `b`\n{text}\nEOF\n)\"",
                        f"cat > new.md <<'EOF'\n{text}\nEOF\ngh issue create -t '{self.TITLE}' --body-file new.md",
                        f"printf 'A\\n{text}\\n' > new.md && gh issue create -t '{self.TITLE}' -F new.md",
                        f"echo '{text}' | gh issue create -t '{self.TITLE}' -F -",
                        f"gh issue create -t '{self.TITLE}' -F - <<EOF\n{text}\nEOF",
                        f"printf '%s\\n' A '{text}' | tee new.md && gh issue create -t '{self.TITLE}' -F new.md",
                        f"python3 gen.py > new.md; echo '{text}' > new.md; gh issue create -t '{self.TITLE}' -F new.md",
                        f"cd \"$D\" && echo '{text}' > n.md && gh issue create -R {FORK} -t '{self.TITLE}' -F n.md",
                        f"if true; then echo '{text}' > n.md; gh issue create -t '{self.TITLE}' -F n.md; fi",
                        f"gh issue create -t '{self.TITLE}' --body '{said}' -b '{text}' -l \"$LABEL\"",
                        f"gh issue list; echo more >> body.md && gh issue create -t '{self.TITLE}' -F body.md"):
                with self.subTest(cmd=cmd):
                    self.assertEqual('issueDuplicates' in (self.g.decide(cmd, clone) or ''), refused)

    def test_what_it_cannot_read_and_a_script_pass_without_asking_gh(self):
        new = f"gh issue create -t '{self.TITLE}'"
        for cmd in (f'{new} -b x', f'{new} -b x -R {UP}', f'{new} -b x -R "$REPO"', f'{new} -b "$BODY" -R {FORK}',
                    f'{new} -F /nonexistent-rule-guard/b -R {FORK}', f'gh issue create -t "$T" -b x -R {FORK}',
                    f'{new} "${{args[@]}}" -R {FORK}', f'{new} --web -R {FORK}', f"ssh box \"{new} -b x -R {FORK}\"",
                    f'echo x | xargs {new} -R {FORK} -b', f'bash .github/scripts/fork-run-alert.sh {FORK}',
                    f'gh issue comment 12 -R {FORK} -b x'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, self.tmp))
        self.assertEqual(self.calls(), [])

    def test_a_body_it_does_not_know_whole_passes(self):
        with open(os.path.join(self.tmp, 'b.md'), 'w') as f:
            f.write('x\n')   # what an earlier call left there
        new, said = f"gh issue create -R {FORK} -t '{self.TITLE}'", 'Not a duplicate of #12: another step'
        for cmd in (f'echo "$BODY" > b.md && {new} -F b.md', f"printf '%s\\n' \"$BODY\" > b.md && {new} -F b.md",
                    f"printf 'Not a duplicate of %s: %s\\n' '#12' 'another step' | {new} -F -",
                    f'echo "$BODY" | tee b.md && {new} -F b.md', f'cat > b.md <<EOF\n$BODY\nEOF\n{new} -F b.md',
                    f'{new} -F - <<EOF\n$BODY\nEOF', f'cat <<EOF | {new} -F -\n$BODY\nEOF',
                    f'{new} -b "$(cat <<EOF\n$BODY\nEOF\n)"', f'{new} -b "$(sed s/a/b/ "$(cat b.md)")"',
                    f"{new} --body-file <(printf '{said}\\n')", f"cat b.md <(echo '{said}') | {new} -F -",
                    f'echo a > b.md && python3 gen.py >> b.md && {new} -F b.md', f'python3 gen.py && {new} -F b.md',
                    f'echo a > b.md; sed -i s/a/b/ b.md; {new} -F b.md',
                    f'python3 gen.py; echo a >> b.md; {new} -F b.md',
                    f'{{ echo a; echo "$BODY"; }} > b.md && {new} -F b.md', f'(python3 gen.py) > b.md; {new} -F b.md',
                    f'for i in 1 2; do echo "$i"; done > b.md; {new} -F b.md', f'cd "$D" && {new} -F b.md',
                    f'[ -s c.md ] || echo a > c.md; {new} -F c.md', f'echo "$BODY" > "$F"; {new} -F b.md',
                    f'if [ -n "$A" ]; then echo a > c.md; fi; {new} -F c.md'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, self.tmp))
        self.assertEqual(self.calls(), [])

    def test_t3_s_own_tool_goes_through_the_same_rule(self):
        tool, clone = 'mcp__t3-code__create_issue', os.path.join(self.tmp, 'clone')
        subprocess.run(['git', 'init', '-q', clone], check=True)
        subprocess.run(['git', '-C', clone, 'remote', 'add', 'origin', f'git@github.com:{FORK}.git'], check=True)
        for given, refused in (({'scope': FORK}, True), ({}, True), ({'scope': FORK, 'projectId': 'p'}, True),
                               ({'projectId': 'p'}, False), ({'scope': 'OPS'}, False), ({'scope': UP}, False),
                               ({'owner': 'a', 'repo': 'b'}, False),   # another server's tool
                               ({'scope': FORK, 'body': 'Not a duplicate of #12: another step'}, False)):
            for via in (None, 'fast'):
                with self.subTest(given=given, via=via), mock.patch.object(fx, 'VIA', via):
                    r = fx.run_hook('rule-guard', {'hook_event_name': 'PreToolUse', 'tool_name': tool, 'cwd': clone,
                                                   'tool_input': {'title': self.TITLE, **given}}, self.machine)
                    self.assertEqual((r.returncode, '#12 open' in r.stderr), (2, True) if refused else (0, False))

    def test_a_list_gh_cannot_give_passes_in_time(self):
        from agent_guards import issuedup
        path = os.path.join(self.tmp, 'repo.json')
        with open(path) as f:
            answer = json.load(f)
        answer['data']['repository']['a']['nodes'][:0] = [None, {'number': 9, 'title': self.TITLE, 'body': None,
                                                                 'state': 'CLOSED', 'closedAt': None}]
        with open(path, 'w') as f:
            json.dump(answer, f)
        self.assertIn('#12', self.create())   # null where GitHub may give it: the rest still counts
        self.forget()
        for text in ('', '{', '[]', '{"data": {"repository": null}}', '{"data": {"repository": {"a": {"nodes": [1]}}}}'):
            with self.subTest(text=text):
                with open(path, 'w') as f:
                    f.write(text)
                self.assertIsNone(self.create())
        os.remove(path)
        self.assertIsNone(self.create())
        self.assertEqual(glob.glob(f'{self.tmp}/.cache/agent-guards/issues/*.json*'), [])   # no failure is kept
        open(os.path.join(self.tmp, 'slow'), 'w').close()
        self.assertEqual(issuedup.SECONDS, 4)
        with mock.patch.object(issuedup, 'SECONDS', 0.3):
            start = time.monotonic()   # two repos in one command share the time
            self.assertIsNone(self.g.decide('; '.join(f'gh issue create -R {r} -t a -b b' for r in (FORK, self.PRIVATE))))
            self.assertLess(time.monotonic() - start, 10)
            self.assertNotIn('private', self.calls())

    def test_the_list_is_kept_a_few_minutes_but_never_past_a_new_issue(self):
        from agent_guards import issuedup
        self.issues((12, self.TITLE, 'a secret body, see lib/switch.py and #7'))
        self.assertIsNotNone(self.create())
        self.assertIsNotNone(self.create())
        self.assertEqual(self.calls(), ['repo'])   # the second one from the cache
        path, = glob.glob(f'{self.tmp}/.cache/agent-guards/issues/*.json')
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path) as f:
            kept = json.load(f)
        self.assertEqual(kept['issues'], [{'number': 12, 'state': 'open', 'title': self.TITLE, 'files': ['switch.py'],
                                           'refs': [7]}])
        self.assertIsNone(self.create('Usage tab: show every account'))   # made now: the list is read again
        self.issues((12, self.TITLE), (14, 'Usage tab: show every account'))
        self.assertIn('#14', self.create('Usage tab: show each account on the fleet'))
        self.assertEqual(len(self.calls()), 2)
        for bad in (dict(kept, at=time.time() - issuedup.KEEP - 1), dict(kept, at=time.time() + 900),
                    dict(kept, version=0), dict(kept, repo='a/b'), dict(kept, issues=[{'number': '12'}]), [], None,
                    dict(kept, issues={}), dict(kept, issues=[dict(kept['issues'][0], files='a.py')]),
                    dict(kept, issues=[dict(kept['issues'][0], refs={})])):
            with self.subTest(bad=bad):   # too old, from the future, another version or repo, broken
                self.forget()
                os.makedirs(os.path.dirname(path))
                with open(path, 'w') as f:
                    f.write(json.dumps(bad) if bad is not None else '{"version": 1, "iss')
                before = len(self.calls())
                self.assertIsNotNone(self.create())
                self.assertEqual(len(self.calls()), before + 1)
        self.forget()
        open(os.path.join(self.tmp, '.cache'), 'w').close()   # no folder to keep it in
        self.assertIsNotNone(self.create())
        self.assertIsNone(self.create('Usage page: totals per week'))

    def test_one_repository_s_titles_never_show_for_another(self):
        self.issues((12, self.TITLE + ' (private)'), repo=self.PRIVATE)
        self.issues((13, 'README: say how to install'))
        self.assertIn('(private)', self.create(repo=self.PRIVATE))
        self.assertIsNone(self.create())
        self.assertEqual(self.calls(), ['private', 'repo'])

    def test_no_config_an_old_one_a_wrong_type_and_off_change_nothing(self):
        for part, problem in (({}, False), ({'issueLabels': {}}, False), ({'issueDuplicates': FORK}, True),
                              ({'issueDuplicates': ['example-fork/*']}, True), ({'issueDuplicates': [1]}, True),
                              ({'issueDuplicates': [FORK], 'off': ['issueDuplicates']}, False)):
            with self.subTest(part=part):
                self.g = fx.load_hook('rule-guard', fx.machine_file(self.tmp, {'ruleGuard': part}))
                self.assertEqual(bool(self.g.SETTINGS_PROBLEM), problem)
                self.assertIsNone(self.create())
                self.assertIsNone(self.g.decide_create('mcp__t3-code__create_issue',
                                                       {'title': self.TITLE, 'scope': FORK}))
                self.assertIsNotNone(self.g.decide('git stash'))   # the other rules stay
        self.assertEqual(self.calls(), [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, '.cache')))


class IssueFiling(unittest.TestCase):
    """issueFiling (12-19): a repo of ruleGuard.issueCheckedRepos takes new issues only through its checked command."""
    USE = 'proj issue new'

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='rule-guard-filing-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(fx.use_machine, fx.NO_MACHINE)
        kept = {k: v for k, v in os.environ.items() if k != 'GH_REPO'}
        env = mock.patch.dict(os.environ, kept, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.clone = os.path.join(self.tmp, 'clone')
        subprocess.run(['git', 'init', '-q', self.clone], check=True)
        subprocess.run(['git', '-C', self.clone, 'remote', 'add', 'origin', f'git@github.com:{FORK}.git'], check=True)
        self.machine = fx.machine_file(self.tmp, {'ruleGuard': {'issueCheckedRepos': [{'repo': FORK, 'use': self.USE}]}})
        self.g = fx.load_hook('rule-guard', self.machine)

    def tool(self, given, via=None):
        with mock.patch.object(fx, 'VIA', via):
            return fx.run_hook('rule-guard', {'hook_event_name': 'PreToolUse', 'tool_name': 'mcp__t3-code__create_issue',
                                              'cwd': self.clone, 'tool_input': {'title': 't', 'body': 'b', **given}},
                               self.machine)

    def test_a_raw_create_on_a_listed_repo_is_refused_with_the_checked_command(self):
        self.assertIsNone(self.g.SETTINGS_PROBLEM)
        for cmd in (f"gh issue create -R {FORK} -t x -b y", f"gh -R {FORK.upper()} issue new --title x --body y",
                    f"GH_REPO={FORK} gh issue create -t x -b y", "gh issue create -t x -b y",   # the clone's repo
                    f"gh api repos/{FORK}/issues -f title=x", f"gh api -X POST /repos/{FORK}/issues --input b.json",
                    "gh api 'repos/{owner}/{repo}/issues' -f title=x"):
            with self.subTest(cmd=cmd):
                self.assertIn(f'file it with `{self.USE}` (overlap check + relation line)',
                              self.g.decide(cmd, self.clone) or '')
        for given in ({'scope': FORK}, {}, {'owner': 'example-fork', 'repo': 'repo'}):
            for via in (None, 'fast'):
                with self.subTest(given=given, via=via):
                    r = self.tool(given, via)
                    self.assertEqual(r.returncode, 2)
                    self.assertIn(f'`{self.USE}`', r.stderr)

    def test_the_checked_command_and_reads_pass(self):
        for cmd in (f'{self.USE} --title x --body y', f'gh issue list -R {FORK}', f'gh api repos/{FORK}/issues',
                    f'gh issue create --help -R {FORK}', f'gh issue comment 3 -R {FORK} -b x'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, self.clone))

    def test_a_create_on_an_unlisted_repo_passes(self):
        for cmd in ('gh issue create -R o/r -t x -b y', 'gh api repos/o/r/issues -f title=x',
                    f'GH_REPO=$R gh issue create -t x -b y'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, self.clone))
        for given in ({'scope': 'o/r'}, {'projectId': 'p'}):
            self.assertEqual(self.tool(given).returncode, 0, given)

    def test_no_list_an_old_one_and_off_change_nothing(self):
        """State question: an empty or missing list, or the rule turned off, refuses nothing; a broken one says so."""
        for part, problem in (({}, False), ({'issueCheckedRepos': []}, False),
                              ({'issueCheckedRepos': [{'repo': FORK, 'use': self.USE}], 'off': ['issueFiling']}, False),
                              ({'issueCheckedRepos': [FORK]}, True), ({'issueCheckedRepos': [{'repo': FORK}]}, True)):
            with self.subTest(part=part):
                g = fx.load_hook('rule-guard', fx.machine_file(self.tmp, {'ruleGuard': part}))
                self.assertEqual(bool(g.SETTINGS_PROBLEM), problem)
                self.assertIsNone(g.decide(f'gh issue create -R {FORK} -t x -b y', self.clone))
                self.assertIsNone(g.decide_create('mcp__t3-code__create_issue', {'title': 't', 'scope': FORK}))


class Hook(unittest.TestCase):
    """The hook as Claude Code runs it: exit 2 and the reason on stderr refuses; 0 and nothing passes."""

    def run_it(self, command, tool='Bash', machine=fx.NO_MACHINE, raw=None):
        ev = {'hook_event_name': 'PreToolUse', 'tool_name': tool, 'tool_input': {'command': command},
              'session_id': 'rule-guard-test', 'cwd': '/tmp'}
        return fx.run_hook('rule-guard', raw if raw is not None else ev, machine)

    def test_refuses_and_passes(self):
        r = self.run_it('git stash')
        self.assertEqual(r.returncode, 2)
        self.assertIn('Refused by rule-guard', r.stderr)
        self.assertEqual(r.stdout, '')
        with tempfile.TemporaryDirectory() as d:
            old = fx.machine_file(d, {'ruleGuard': {'off': ['prMerge']}})
            self.assertEqual(self.run_it('find /', tool='Monitor', machine=old).returncode, 2)
        r = self.run_it('git stash', tool='Monitor')
        self.assertEqual(r.returncode, 2)
        r = self.run_it('git stash list')
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))
        r = self.run_it('git stash', tool='Read')
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))

    def test_a_read_of_a_secret_file_is_refused(self):
        ev = {'hook_event_name': 'PreToolUse', 'tool_name': 'Read', 'tool_input': {'file_path': '/w/.env'},
              'session_id': 'rule-guard-test', 'cwd': '/tmp'}
        r = fx.run_hook('rule-guard', ev, fx.NO_MACHINE)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn('Refused by rule-guard', r.stderr)
        ev['tool_input'] = {'file_path': '/w/.env.example'}
        r = fx.run_hook('rule-guard', ev, fx.NO_MACHINE)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))

    def test_globs_and_other_spellings_are_refused_as_the_hook_runs(self):
        """#870 fix round 1: as Claude Code runs the hook (in fast.test.py: through the installed
        agent-guards-fast entry, whose fast check must send these to the hook)."""
        for cmd in ('cat .e*', 'cat *.pe?', 'head ~/.aws/cred*', 'cat .ENV', 'cat .e{nv,x}'):
            with self.subTest(cmd=cmd):
                r = self.run_it(cmd)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn('Refused by rule-guard', r.stderr)
        for tool_input in ({'pattern': 'K', 'path': '/w', 'glob': '.e*', 'output_mode': 'content'},
                           {'pattern': 'K', 'path': '/w', 'glob': '*.{env,ts}', 'output_mode': 'content'}):
            ev = {'hook_event_name': 'PreToolUse', 'tool_name': 'Grep', 'tool_input': tool_input,
                  'session_id': 'rule-guard-test', 'cwd': '/tmp'}
            r = fx.run_hook('rule-guard', ev, fx.NO_MACHINE)
            self.assertEqual(r.returncode, 2, r.stderr)
        r = self.run_it("grep -rn 'process.env' src")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))

    def test_a_child_start_whose_brief_gates_on_a_load_condition_is_refused(self):
        """loadGate (#2387): work is gated on the capacity check only. Each start tool, as Claude Code runs the hook
        (fast.test.py: through agent-guards-fast, whose fast check must send a start to the hook)."""
        def start(tool, tool_input, machine=fx.NO_MACHINE):
            return fx.run_hook('rule-guard', {'hook_event_name': 'PreToolUse', 'tool_name': tool,
                                              'tool_input': tool_input, 'session_id': 'rule-guard-test',
                                              'cwd': '/tmp'}, machine)
        for gate in ('Run the suite only when the load average is under 2.', 'Wait until the machine is idle.',
                     'Build it only if at least 8 GB is free.', 'If free memory is below 4 GB, wait.',
                     'Wait for 2 GB free.', 'Wait for 2 GB free memory.', 'Wait for 2 GB of RAM free.',
                     'Only with 20 GB free disk and 2 GB free memory.'):
            for tool, ti in (('mcp__t3-code__delegate_task', {'title': 't', 'task': gate}),
                             ('Agent', {'description': 'd', 'prompt': gate}),
                             ('mcp__t3-code__t3_thread_launch', {'title': 't', 'message': gate}),
                             ('mcp__t3-code__schedule_task', {'schedule': {'type': 'interval', 'everyMs': 60000},
                                                              'prompt': gate}),
                             ('mcp__t3-code__create_threads', {'threads': [{'title': 'a', 'prompt': 'Fix it.'},
                                                                           {'title': 'b', 'prompt': gate}]})):
                with self.subTest(gate=gate, tool=tool):
                    r = start(tool, ti)
                    self.assertEqual(r.returncode, 2, r.stderr)
                    self.assertIn('Refused by rule-guard: Gate work only on the capacity check', r.stderr)
        for text in ('Run `t3-capacity 3072 && vp test run a.test.ts` first; on NOT OK do lighter work.',
                     'Dispatch only with at least 20 GB free disk.', 'Wait for 20 GB free disk space.',
                     'Wait for 20 GB available space.', 'Wait for 20 GB spare storage.',
                     'Run only if the disk has at least 20 GB free.', 'Wait for disk 20 GB free.',
                     'If the parent is idle, wake it. When the page load is slow, profile it.',
                     'Fix the reader: it skips a start `only when the load average is under 2`.'):
            with self.subTest(text=text):
                r = start('mcp__t3-code__delegate_task', {'title': 't', 'task': text})
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))
        with tempfile.TemporaryDirectory() as d:
            r = start('Agent', {'prompt': 'Wait until the machine is idle.'},
                      fx.machine_file(d, {'ruleGuard': {'off': ['loadGate']}}))
            self.assertEqual((r.returncode, r.stderr), (0, ''))

    def test_broken_input_fails_open(self):
        for raw in ('', '{', '[]', '"x"'):
            with self.subTest(raw=raw):
                r = self.run_it('', raw=raw)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn('NOT checked', r.stderr)
        r = self.run_it(None)   # no command: nothing to check
        self.assertEqual((r.returncode, r.stdout), (0, ''))

    def test_a_machine_file_problem_is_said_on_every_call(self):
        with tempfile.TemporaryDirectory() as d:
            machine = fx.machine_file(d, {'ruleGuard': {'off': 'all'}})
            r = self.run_it('ls', machine=machine)
            self.assertEqual(r.returncode, 0)
            self.assertIn('built-in defaults used', json.loads(r.stdout)['systemMessage'])
            r = self.run_it('git stash', machine=machine)
            self.assertEqual(r.returncode, 2)
            self.assertIn('Refused by rule-guard', r.stderr)
            self.assertIn('built-in defaults used', r.stderr)

    def test_an_unknown_folder_for_git_does_not_crash_the_hook(self):
        """The hidden-text mark in `git -C "$WT"` used to reach subprocess (ValueError: embedded null byte): the hook
        failed open for the whole command and said so on every call."""
        with tempfile.TemporaryDirectory() as d:
            machine = fx.machine_file(d, {'ruleGuard': {'upstreamRepos': [UP]}})
            r = self.run_it('git -C "$WT" push origin HEAD && git stash', machine=machine)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn('git stash', r.stderr)
            self.assertNotIn('failed', r.stderr)
            r = self.run_it('git -C "$WT" push origin HEAD', machine=machine)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))

    def test_a_long_command_answers_quickly(self):
        cmd = 'echo ' + 'x ' * 200000 + '&& git stash'
        r = self.run_it(cmd)
        self.assertEqual(r.returncode, 2)


if __name__ == '__main__':
    unittest.main()
