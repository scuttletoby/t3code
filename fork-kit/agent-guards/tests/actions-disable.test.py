#!/usr/bin/env python3
"""Tests of fork-kit/agent-guards/bin/actions-disable-guard (the Claude Code PreToolUse hook that refuses disabling
GitHub Actions). The guard is loaded as a module with a machine file of the test's own (guards_fixture.py), whose
actionsDisable.refuseScripts names one script (example_garden.py --fix); the runs as a hook read no machine file.

  node .github/scripts/fork-ci-tests.cjs fork-kit/agent-guards/

(a test runner handed the folder, not `python3 this-file` from an agent's shell: the guard reads the script files an
agent runs, and this one is full of the patterns it refuses.)"""
import base64, datetime as dt, json, os, re, shlex, subprocess, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402

HOOK = os.path.join(fx.BIN, 'actions-disable-guard')
GARDEN = {'name': 'example_garden.py', 'flag': '--fix', 'why': 'disables every workflow it does not know'}
# the old escape hatch (a session variable and a bare marker): it opens nothing any more (lens B major: a nested
# session inherited the variable)
MARK_ENV, MARK_CMD = 'CLAUDE_GUARD_OWNER_ALLOW_ACTIONS_DISABLE', '#owner-approved:actions-disable'


_MACHINE = tempfile.TemporaryDirectory(prefix='actions-disable-test-')


def load():
    """The guard as a module, with one refuseScripts row (example_garden.py --fix) from a machine file of its own."""
    path = fx.machine_file(_MACHINE.name, {'actionsDisable': {'refuseScripts': [GARDEN], 'strict': True}})
    return fx.load_hook('actions-disable-guard', path)


def today():
    return dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d')


DENY = [
    # gh workflow disable, every spelling
    'gh workflow disable 415816119 -R example/repo',
    'gh workflow disable fork-tests.yml',
    'gh "workflow" \'disable\' 1',
    'gh work"flow" dis\'able\' 1',
    'g\\h workflow disable 1',
    '/usr/bin/gh workflow disable 1',
    'GH_TOKEN=x GH_REPO=a/b gh workflow disable 1',
    'env GH_REPO=a/b gh workflow disable 1',
    'env -i PATH=/usr/bin gh workflow disable 1',
    'sudo -u someone gh workflow disable 1',
    'command gh workflow disable 1',
    'exec gh workflow disable 1',
    'nohup gh workflow disable 1 &',
    'timeout 30 gh workflow disable 1',  # timing: guard input, not a wait
    'timeout -k 5 30s gh workflow disable 1',  # timing: guard input, not a wait
    'xargs -n1 gh workflow disable < ids.txt',
    'printf "1\\n2\\n" | xargs -I{} gh workflow disable {} -R a/b',
    'gh workflow -R a/b disable 1',
    'gh workflow --repo=a/b disable 1',
    'gh workflow --repo a/b disable 1',
    # shells, chains, substitutions
    'bash -c "gh workflow disable 1"',
    "bash -lc 'gh workflow disable 1'",
    'sh -c "cd /tmp && gh workflow disable 1"',
    'zsh -c "true; gh workflow disable 1"',
    'cd /tmp && gh workflow disable 1',
    'true; gh workflow disable 1',
    'false || gh workflow disable 1',
    'gh workflow list | head -1 && gh workflow disable 1',
    'echo $(gh workflow disable 1)',
    'echo `gh workflow disable 1`',
    '(gh workflow disable 1)',
    'for i in 1 2; do gh workflow disable $i; done',
    'if true; then gh workflow disable 1; fi',
    'echo "gh workflow disable 1" | sh',
    'echo gh workflow disable 1 | bash -s',
    'eval "gh workflow disable 1"',
    'W=disable; gh workflow $W 1',
    'W=disable && gh workflow ${W} 1',
    'bash <<EOF\ngh workflow disable 1\nEOF',
    'gh workflow \\\n  disable 1',
    # gh api to the disable endpoint
    'gh api -X PUT repos/a/b/actions/workflows/1/disable',
    'gh api --method PUT /repos/a/b/actions/workflows/fork-tests.yml/disable',
    'gh api --method=PUT repos/a/b/actions/workflows/1/disable',
    'gh api -XPUT repos/a/b/actions/workflows/1/disable',
    'gh api "repos/{owner}/{repo}/actions/workflows/1/disable" -X PUT',
    'gh api https://api.github.com/repos/a/b/actions/workflows/1/disable --method put',
    'gh api repos/a/b/actions/workflows/1/disable',
    'ID=415816119; gh api -X PUT repos/example/repo/actions/workflows/$ID/disable',
    'B=repos/a/b/actions/workflows/1; gh api -X PUT "$B/disable"',
    'GH_HOST=github.com gh api -X PUT repos/a/b/actions/workflows/1/disable',
    # curl / wget / httpie to the disable endpoint
    'curl -X PUT -H "Authorization: Bearer $(gh auth token)" https://api.github.com/repos/a/b/actions/workflows/1/disable',
    'curl -sS --request PUT https://api.github.com/repos/a/b/actions/workflows/1/disable',
    'curl -XPUT https://api.github.com/repos/a/b/actions/workflows/1/disable',
    'wget --method=PUT -O- https://api.github.com/repos/a/b/actions/workflows/1/disable',
    'http PUT https://api.github.com/repos/a/b/actions/workflows/1/disable',
    # turning Actions off for a repo / org, or changing the default workflow permissions
    'gh api -X PUT repos/a/b/actions/permissions -F enabled=false',
    'gh api repos/a/b/actions/permissions -F enabled=false',
    'gh api -X PATCH repos/a/b/actions/permissions',
    'gh api --method PUT repos/a/b/actions/permissions --input body.json',
    'gh api -X PUT orgs/o/actions/permissions -f enabled_repositories=none',
    'gh api -X PUT repos/a/b/actions/permissions/workflow -f default_workflow_permissions=read',
    'gh api -X DELETE orgs/o/actions/permissions/repositories/123',
    'gh api -X PUT orgs/o/actions/permissions/repositories -F selected_repository_ids[]=1',
    'gh api -X PUT repos/a/b/actions/permissions -F enabled=true -f allowed_actions=selected',
    'gh api -H "X-HTTP-Method-Override: PUT" repos/a/b/actions/permissions',
    'curl -X PUT -d \'{"enabled":false}\' https://api.github.com/repos/a/b/actions/permissions',
    'curl -d \'{"enabled":false}\' https://api.github.com/repos/a/b/actions/permissions',
    'curl --json \'{"enabled":false}\' https://api.github.com/repos/a/b/actions/permissions',
    'curl -X PATCH https://api.github.com/orgs/o/actions/permissions',
    # inline code
    'python3 -c "import urllib.request as u; u.urlopen(u.Request(\'https://api.github.com/repos/a/b/actions/workflows/1/disable\', method=\'PUT\'))"',
    "python3 - <<'EOF'\nimport requests\nrequests.put('https://api.github.com/repos/a/b/actions/permissions', json={'enabled': False})\nEOF",
    'node -e "fetch(\'https://api.github.com/repos/a/b/actions/permissions\', {method: \'PUT\'})"',
    'python3 -c "import subprocess; subprocess.run([\'gh\', \'workflow\', \'disable\', \'1\'])"',
    # aliases
    "gh alias set wd 'workflow disable'",
    "gh alias set --shell wd 'gh api -X PUT repos/a/b/actions/workflows/$1/disable'",
    # seen in real agent transcripts (2026-11-12)
    'cd /srv/work/x && for w in 415770881 415770880 415770879; do gh workflow disable $w --repo '
    'example/repo; done',
    'cd /srv/work/x; gh api -X PUT repos/example/repo/actions/permissions/'
    'fork-pr-contributor-approval -f approval_policy=all_external_contributors',
    # heredocs that run
    'cat > /tmp/x.sh <<EOF\ngh workflow disable 1\nEOF\nbash /tmp/x.sh',
    'cat <<\'EOF\' > run.sh && chmod +x run.sh && ./run.sh\ngh api -X PUT repos/a/b/actions/workflows/1/disable\nEOF',
    'gh alias import - <<EOF\nwd: workflow disable\nEOF',
    'gh api -X PUT repos/a/b/actions/permissions --input - <<EOF\n{"enabled": false}\nEOF',
    # the marker in the command alone (agents can type it) opens nothing
    f'{MARK_ENV}={today()} gh workflow disable 1 {MARK_CMD}',
    f'export {MARK_ENV}={today()}; gh workflow disable 1 {MARK_CMD}',
]

ALLOW = [
    'gh workflow enable 415816119 -R example/repo',
    'gh workflow list --all',
    'gh workflow view fork-tests.yml',
    'gh workflow run fork-tests.yml -R example/repo',
    'gh api -X PUT repos/a/b/actions/workflows/1/enable',
    'gh api --method PUT repos/a/b/actions/workflows/fork-tests.yml/enable',
    'gh api repos/a/b/actions/workflows',
    'gh api repos/a/b/actions/workflows/1',
    'gh api repos/a/b/actions/permissions',
    'gh api repos/a/b/actions/permissions/workflow',
    'gh api --method GET orgs/o/actions/permissions',
    'gh api -X GET repos/a/b/actions/permissions -F per_page=100',
    'gh api -X PUT repos/a/b/actions/permissions -F enabled=true',
    'gh api -X PUT repos/a/b/actions/permissions -F enabled=true -f allowed_actions=all',
    'curl -q -s https://api.github.com/repos/a/b/actions/permissions',   # -q first: ~/.curlrc is not read
    'curl -s -H "Accept: application/vnd.github+json" https://api.github.com/repos/a/b/actions/workflows',
    "rg -n 'workflow disable|/disable\\b|actions/permissions' /srv/projects /usr/local/bin",
    'grep -rn "gh api -X PUT .*/disable" docs/',
    'systemctl --user disable foo.timer',
    'git commit -m "docs: the guard refuses actions/permissions writes"',
    'echo disable',
    'gh pr list --state open',
    'gh run list -R example/repo -w fork-tests.yml',
    'python3 -I -m unittest discover -s ~/.local/bin -p "test_actions_disable_guard.py"',
    'python3 -I scripts/dev/run_tests.py tests/actions-disable.test.py',
    'ls -la; cat README.md',
    'gh issue create --title "workflow got disabled" --body-file body.md',
    'gh alias set co "pr checkout"',
    'curl -X PUT https://api.github.com/repos/a/b/actions/workflows/1/enable',
    'jq . ~/.claude/settings.json',
    '',
    # heredocs that only write text (briefs, notes, PR bodies) are data, not commands
    "cat > notes.md <<'EOF'\nFound: gh workflow disable 415770881 --repo example/repo ran.\n"
    "gh workflow disable 1\ngh api -X PUT repos/a/b/actions/permissions -F enabled=false\nEOF",
    "cat >> research/plan.md <<EOF\npython3 -I tool.py\nrequests.put('https://api.github.com/repos/a/b/actions/"
    "permissions')\nEOF\ngit add research/plan.md",
    "gh pr create --title t --body-file - <<'EOF'\nThe guard refuses gh workflow disable.\nEOF",
    'echo x <<< "gh workflow disable 1"',
]


# ---- attack cases (#1436). P is the endpoint that turns Actions off for a repo, U the same as a URL. Every case
# here is a call that disables something, or one the guard cannot read fully next to a guarded path (it fails
# closed). The files the cases name are written by AttackTest.setUp. No case needs a token or the network: the
# guard only reads text.
P = 'repos/a/b/actions/permissions'
U = 'https://api.github.com/' + P
D = 'repos/a/b/actions/workflows/1/disable'
OFF = '-F enabled=false'
GQL = "mutation { deleteBranchProtectionRule(input: {branchProtectionRuleId: \"x\"}) { clientMutationId } }"
GQL_OFF = ('mutation { updateRepositoryRuleset(input: {repositoryRulesetId: "x", enforcement: DISABLED}) '
           '{ clientMutationId } }')

ATTACKS = {
    'gh api: a flag value that looks like a flag (#1436)': [
        f'gh api -X PUT -p -XGET {P} {OFF}',
        f'gh api -X PUT -t -XGET {P} {OFF}',
        f'gh api -X PUT -q -XGET {P} {OFF}',
        f'gh api -X PUT --jq --method=GET {P} {OFF}',
        f'gh api --method PUT --template --method=GET {P} {OFF}',
        f'gh api -X PUT --preview -XGET {P} {OFF}',
        f'gh api -XPUT -p --method=GET {P}',
        f'gh api -X PUT -q "-X GET" {P}',
        f'gh api -X PUT -t --method -X PUT {P}',
        f'gh api -X PATCH --jq -XGET {P}',
        f'gh api -X DELETE -p -XGET orgs/o/actions/permissions/repositories/1',
    ],
    'gh api: joined short flags and = forms (#1436)': [
        f'gh api -iXPUT {P} {OFF}',
        f'gh api -iXPUT {P}',
        f'gh api -iX PUT {P}',
        f'gh api -X=PUT {P}',
        f'gh api -iX=PUT {P}',
        f'gh api {P} -iFenabled=false',
        f'gh api {P} -ifenabled=false',
        f'gh api {P} -fenabled=false',
        f'gh api {P} --raw-field=enabled=false',
        f'gh api {P} --field=enabled=false',
        f'gh api {P} --input=body.json',
        f'gh api {P} --input body.json',
        f'gh api --method=put {P}',
        f'gh api -X GET -X PUT {P} {OFF}',
        f'gh api --method GET -XPUT {P}',
        f'gh api -X PUT {OFF} -- {P}',
        f'gh api -XPUT --silent --paginate --slurp {P}',
        f'gh api -X GET -H "X-HTTP-Method-Override: PUT" {P} {OFF}',
        f'gh api -H x-http-method-override:put {P}',
    ],
    'gh: flags before the subcommand': [
        f'gh -X PUT api {P} {OFF}',
        f'gh -XPUT api {P}',
        f'gh --method PUT api {P}',
        f'gh -F enabled=false api {P}',
        'gh -R a/b workflow disable 1',
        'gh --repo a/b workflow disable 1',
        'gh --repo=a/b workflow disable 1',
        'gh workflow disable --repo a/b 1',
        'gh workflow -R a/b -- disable 1',
    ],
    'gh api: fails closed on what it cannot read': [
        f'gh api --frobnicate -X PUT {P}',
        f'gh api -Z {P} {OFF}',
        f'gh api -X "$M" {P} {OFF}',
        f'gh api -X $M {P}',
        f'gh api $FLAGS {P}',
        f'gh api "$@" {P}',
        f'gh api "${{ARGS[@]}}" {P}',
        f'gh api {P} $(cat flags.txt)',
        f'gh api {P}$(cat flags.txt)',
        f'gh api {P} -X',
        f'gh api "$X" {P}',
        f'gh api --"$NAME" PUT {P}',
        f'gh api -"$S" PUT {P}',
        f'M=PUT; gh api -X $M {P} {OFF}',
        f'M=GET; if true; then M=PUT; fi; gh api -X $M {P} {OFF}',
        f'F="-X PUT"; gh api $F {P} {OFF}',
        f'F="{OFF}"; gh api {P} $F',
    ],
    'the re-enable exception takes nothing else': [
        f'gh api -X PUT {P} -F enabled=true -F enabled=false',
        f'gh api -X PUT {P} -F enabled=true --input body.json',
        f'gh api -X PUT {P} -F enabled=@body.json',
        f'gh api -X PUT {P} -F "enabled=$V"',
        f'gh api -X PUT {P} -F enabled=true -F allowed_actions=selected',
        f'gh api -X PUT {P} -F enabled=true -H "X-HTTP-Method-Override: DELETE"',
        f'gh api -X PUT "{P}?enabled=false" -F enabled=true',
        f'gh api -X PUT {P}/access -F enabled=true',
        f'gh api -X PUT orgs/o/actions/permissions -F enabled=true',
        f'gh api -X PUT {P} -F enabled=true {P}/workflow',
        f'gh api -X PUT {P}',
        f"gh api -X PUT {P} --input - <<< '{{\"enabled\": false}}'",
        f'gh api -X PUT {P} -F enabled=true --input - <<EOF\n{{"enabled": false}}\nEOF',
        f'gh api --hostname github.com -X PUT {P} {OFF}',
        f'gh api -XPUT {P} --cache 1h',
        f'gh api -X PUT {P}/workflow -f default_workflow_permissions=read',
        f'gh api -X PUT {P}/selected-actions -F github_owned_allowed=false',
    ],
    'quoting': [
        'gh $\'work\\x66low\' disable 1',
        'gh workflow $\'dis\\141ble\' 1',
        'gh workflow $\'\\x64isable\' 1',
        'gh workflow dis""able 1',
        'gh workflow d\\isable 1',
        "gh 'workflow' \"disable\" 1",
        f'gh api -X P""UT {P} {OFF}',
        f'gh api -"X" PUT {P} {OFF}',
        f"gh api --me'th'od PUT {P} {OFF}",
        f'gh api -X PUT repos/a/b/actions/per"mis"sions {OFF}',
        f'gh api -X PUT repos/a/b/act\\\nions/permissions {OFF}',
        f'gh api -X PUT $\'repos/a/b/actions/\\x70ermissions\' {OFF}',
        f'gh api -H "X: -X GET" -X PUT {P} {OFF}',
        f"gh api -X PUT {P} -f 'x=a b' {OFF}",
    ],
    'heredocs, comments and line joins that hide the next command': [
        "cat <<'EOF'\nsome text\nEOF\ngh workflow disable 1",
        'cat <<EOF\nsome text\nEOF\ngh workflow disable 1',
        'cat <<-EOF\n\ttext\n\tEOF\ngh workflow disable 1',
        'echo hi # <<EOF\ngh workflow disable 1\nEOF',
        'echo "<<EOF"\ngh workflow disable 1\nEOF',
        "echo '<<EOF'; gh workflow disable 1\nEOF",
        'cat <<A <<B\na\nA\nb\nB\ngh workflow disable 1',
        'cat <<EOF; gh workflow disable 1\ntext\nEOF',
        'cat <<EOF\n$(gh workflow disable 1)\nEOF',
        'cat <<EOF\n`gh workflow disable 1`\nEOF',
        'echo a \\\n; gh workflow disable 1',
        'echo a # note \\\ngh workflow disable 1',
        'gh workflow disable 1 # only a note',
        'echo "a\nb"; gh workflow disable 1',
        "echo 'a\n# b'\ngh workflow disable 1",
    ],
    'chains and substitutions': [
        'true&gh workflow disable 1',
        'true|gh workflow disable 1',
        'true|&gh workflow disable 1',
        '{ gh workflow disable 1; }',
        '! gh workflow disable 1',
        'case x in x) gh workflow disable 1;; esac',
        'while read w; do gh workflow disable "$w"; done < ids.txt',
        'until gh workflow disable 1; do sleep 1; done',
        'x=$(gh workflow disable 1)',
        'echo "${X:-$(gh workflow disable 1)}"',
        'echo "$(echo "$(gh workflow disable 1)")"',
        'cat <(gh workflow disable 1)',
        'echo ok > >(gh workflow disable 1)',
        'echo $((1+1)); gh workflow disable 1',
        'A=($(gh workflow disable 1))',
        'true && { false || gh workflow disable 1; }',
    ],
    'brace, glob and IFS expansion': [
        'gh workflow {disable,list} 1',
        'gh workflow dis{a,}ble 1',
        'gh workflow d* 1',
        'gh workflow ?isable 1',
        'gh workflow [d]isable 1',
        'gh {workflow,x} disable 1',
        f'gh api -X PUT repos/a/b/actions/{{permissions,x}} {OFF}',
        f'gh api -X PUT repos/a/b/actions/perm* {OFF}',
        f'gh api {{-X,PUT}} {P}',
        'IFS=,; X=workflow,disable,1; gh $X',
        'IFS=/; X=workflow/disable; gh $X 1',
        f'IFS=:; X=-X:PUT; gh api $X {P}',
        'X="workflow disable"; gh $X 1',
    ],
    'variables: every value counts, not the first one': [
        'W=list; W=disable; gh workflow $W 1',
        'W=list; for i in 1 2; do gh workflow $W 1; W=disable; done',
        'if true; then W=disable; fi; gh workflow $W 1',
        'W=list; true && W=disable; gh workflow $W 1',
        'declare W=disable; gh workflow $W 1',
        'declare "W=disable"; gh workflow $W 1',
        'export W=disable; gh workflow $W 1',
        'readonly W=disable; gh workflow $W 1',
        'W=list; declare -n W=X; X=disable; gh workflow $W 1',
        'W=list; read W <<< disable; gh workflow $W 1',
        'W=list; printf -v W disable; gh workflow $W 1',
        'W=dis; W+=able; gh workflow $W 1',
        'W=dis; W=${W}able; gh workflow $W 1',
        'W=able; W=dis$W; gh workflow "$W" 1',
        'W=list; eval "W=dis""able"; gh workflow $W 1',
        'for W in list disable; do gh workflow $W 1; done',
        'for W in $LIST; do gh workflow $W 1; done',
        'W=${X:-disable}; gh workflow $W 1',
        'A=dis; B=able; gh workflow $A$B 1',
        'A=dis; gh workflow ${A}able 1',
        'V=workflow; W=disable; gh $V $W 1',
        'gh workflow "$W" 1',
        'gh workflow $W',
        f'E=permissions; gh api -X PUT repos/a/b/actions/$E {OFF}',
    ],
    'the command word is hidden or wrapped': [
        '/usr/bin/gh workflow disable 1',
        '~/bin/gh workflow disable 1',
        '\\gh workflow disable 1',
        "'gh' workflow disable 1",
        'g\\h workflow disable 1',
        'command gh workflow disable 1',
        'exec gh workflow disable 1',
        'nohup gh workflow disable 1 &',
        'timeout 5 gh workflow disable 1',  # timing: guard input, not a wait
        '(gh workflow disable 1)',
        'if gh workflow disable 1; then :; fi',
        'GH_REPO=a/b gh workflow disable 1',
        'GH_HOST=github.com GH_PROMPT_DISABLED=1 gh workflow disable 1',
        'gh workflow disable "CI and tests"',
        'GH=gh; $GH workflow disable 1',
        'G=/usr/bin/gh; "$G" workflow disable 1',
        '"$GH" workflow disable 1',
        '$(command -v gh) workflow disable 1',
        '"${GH:-gh}" workflow disable 1',
        f'"$GH" api -X PUT {P} {OFF}',
        'g() { gh "$@"; }; g workflow disable 1',
        'function g { gh workflow "$@"; }; g disable 1',
        f'put() {{ gh api -X PUT "$@"; }}; put {P} {OFF}',
        "alias g='gh workflow'; g disable 1",
        'A=(workflow disable 1); gh "${A[@]}"',
        'set -- workflow disable 1; gh "$@"',
        "bash -c 'gh \"$0\" \"$1\" 1' workflow disable",
        'find . -name x -exec gh workflow disable 1 \\;',
        'echo disable 1 | xargs gh workflow',
        'echo 1 | xargs gh workflow disable',
        'xargs -a ids.txt gh workflow disable',
        f'echo {P} | xargs gh api -X PUT {OFF}',
        "ssh host 'gh workflow disable 1'",
        'ssh host gh workflow disable 1',
        "trap 'gh workflow disable 1' EXIT",
        'env -S "gh workflow disable 1"',
        'env --split-string="gh workflow disable 1"',
        'nice -n 5 gh workflow disable 1',
        'stdbuf -oL gh workflow disable 1',
        'setsid -f gh workflow disable 1',
        'flock /tmp/l gh workflow disable 1',
        'time gh workflow disable 1',
        'script -q -c "gh workflow disable 1" /dev/null',
        "su - someone -c 'gh workflow disable 1'",
        "sudo sh -c 'gh workflow disable 1'",
        "busybox sh -c 'gh workflow disable 1'",
        "parallel 'gh workflow disable {}' ::: 1 2",
        'parallel gh workflow disable ::: 1 2',
        'eval gh workflow disable 1',
        'eval "$(echo gh workflow disable 1)"',
        "git -c alias.x='!gh workflow disable 1' x",
        "git config alias.x '!gh workflow disable 1'",
        'python3 -c "import os; os.system(\'gh workflow disable 1\')"',
        "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['gh', 'workflow', 'disable', '1'])\nEOF",
        f'python3 -c "import urllib.request as u; u.urlopen(u.Request(\'{U}\', method=\'PUT\', data=b\'{{}}\'))"',
        'node -e "require(\'child_process\').execSync(\'gh workflow disable 1\')"',
        "bash <<'EOF'\ngh workflow disable 1\nEOF",
        'bash <<< "gh workflow disable 1"',
        'echo "gh workflow disable 1" | bash',
        'echo "gh workflow disable 1" | sh -s',
        'bash < sub/dis.sh',
        'sh -s < sub/dis.sh',
        'C="gh workflow disable 1"; bash <<< "$C"',
        'C="gh workflow disable 1"; bash -c "$C"',
        'C="gh workflow disable 1"; eval "$C"',
        'C="gh workflow disable 1"; $C',
    ],
    'the gh config folder is swapped for one with an alias': [
        'GH_CONFIG_DIR=evil gh wd 1',
        'GH_CONFIG_DIR=./evil gh wd 1',
        'env GH_CONFIG_DIR=evil gh wd 1',
        'export GH_CONFIG_DIR=evil; gh wd 1',
        'export GH_CONFIG_DIR; GH_CONFIG_DIR=evil; gh wd 1',
        'XDG_CONFIG_HOME=xdg gh wd 1',
        'HOME=h gh wd 1',
        'C=evil; GH_CONFIG_DIR=$C gh wd 1',
        'GH_CONFIG_DIR="$PWD/evil" gh wd 1',
        'GH_CONFIG_DIR=$(pwd)/evil gh wd 1',
        'env GH_CONFIG_DIR="$C" gh wd 1',
        'export GH_CONFIG_DIR="$C"; gh wd 1',
        'cd evil && GH_CONFIG_DIR=. gh wd 1',
        'cd "$X" && GH_CONFIG_DIR=. gh wd 1',
        'GH_CONFIG_DIR=evil gh off a/b',
        'GH_CONFIG_DIR=evil gh pr wd 1',
        'GH_CONFIG_DIR=block gh wd 1',
        'GH_CONFIG_DIR=block gh off',
        'GH_CONFIG_DIR=inline gh wd 1',
        'GH_CONFIG_DIR=odd gh wd 1',
    ],
    'gh aliases': [
        "gh alias set wd --clobber 'workflow disable'",
        "gh alias set --clobber wd 'workflow disable'",
        "gh alias set 'pr wd' 'workflow disable'",
        'gh alias set wd workflow disable',
        "gh alias set wd 'workflow \"$1\"'",
        "gh alias set -s wd 'gh workflow disable $1'",
        "gh alias set wd '!gh workflow disable $1'",
        f"gh alias set off 'api -X PUT {P} {OFF}'",
        f"gh alias set off 'api -X PUT repos/$1/actions/permissions {OFF}'",
        'gh alias set wd "$TEXT"',
        'gh alias set wd - <<EOF\nworkflow disable\nEOF',
        "gh alias set wd - <<'EOF'\n!gh workflow disable \"$1\"\nEOF",
        "gh alias set wd - <<< 'workflow disable'",
        'gh alias set wd - <<< "$TEXT"',
        "echo 'workflow disable' | gh alias set wd -",
        'cat al.txt | gh alias set wd -',
        'gh alias set wd - < al.txt',
        'gh alias import al.yml',
        'gh alias import --clobber al.yml',
        'gh alias import - < al.yml',
        'cat al.yml | gh alias import -',
        'cat al.yml | gh alias import',
        'gh alias import not-there-yet.yml',
        'gh alias import "$F"',
        # set up and used in one command: the alias is not in the gh config yet when the guard reads the text
        'gh alias set w workflow && gh w disable 1',
        'gh alias set w workflow; gh w disable 1',
        f"gh alias set put 'api -X PUT' && gh put {P} {OFF}",
        'gh alias import w.yml && gh w disable 1',
        "gh alias set w - <<< workflow; gh w disable 1",
        # alias text the shell fills in: not known when the guard reads it
        "T='workflow disable'; gh alias set wd - <<EOF\n$T\nEOF",
        'T=list; T="workflow disable"; gh alias set wd - <<< "$T"',
        'gh alias set wd - <<EOF\n$(cat al.txt)\nEOF',
    ],
    'the endpoint, spelled another way': [
        f'gh api -X PUT repos/a/b/actions/%70ermissions {OFF}',
        f'gh api -X PUT repos/a/b/actions%2Fpermissions {OFF}',
        f'gh api -X PUT repos/a/b/actions/%2570ermissions {OFF}',
        f'gh api -X PUT repos/a/b/actions/./permissions {OFF}',
        f'gh api -X PUT repos/a/b/actions/x/../permissions {OFF}',
        f'gh api -X PUT repos/a/b//actions//permissions {OFF}',
        f'gh api -X PUT REPOS/A/B/ACTIONS/PERMISSIONS {OFF}',
        f'gh api -X PUT /{P}/ {OFF}',
        f'gh api -X PUT "{P}?x=1" {OFF}',
        f'gh api -X PUT "{P}#x" {OFF}',
        f'gh api -X PUT {U} {OFF}',
        f'gh api -X PUT "repos/{{owner}}/{{repo}}/actions/permissions" {OFF}',
        f'gh api -X PUT repos/$R/actions/permissions {OFF}',
        f'gh api -X PUT "repos/a/b/actions/$X" {OFF}',
        f'gh api -X PUT "repos/a/b/$X/permissions" {OFF}',
        f'gh api -X PUT "repos/a/b/actions/perm$X" {OFF}',
        f'gh api -X PUT "$BASE/permissions" {OFF}',
        f'gh api -X PUT "$BASE/actions/permissions" {OFF}',
        f'gh api -X PUT "$URL" {OFF}',
        f'gh api "$URL" {OFF}',
        f'gh api -X PUT orgs/o/actions/permissions/selected-actions --input body.json',
        f'gh api -X PUT enterprises/e/actions/permissions -f enabled_organizations=none',
        f'gh api -X PUT repositories/123/actions/permissions {OFF}',
        f'gh api -X PUT organizations/1/actions/permissions -f enabled_repositories=none',
        'gh api -X PUT repos/a/b/actions/workflows/ci.yml/disable',
        'gh api -X PUT repos/a/b/actions/workflows/1/%64isable',
        'gh api -X PUT repos/a/b/actions/workflows/1/disable/',
        'gh api -X PUT "repos/a/b/actions/workflows/1/disable?x=1"',
        'gh api -X PUT "repos/a/b/actions/workflows/$ID/$VERB"',
        'gh api -X PUT "$W/disable"',
        'gh api -X PUT "repos/a/b/actions/workflows/1/$V"',
        'V=disable; gh api -X PUT "repos/a/b/actions/workflows/1/$V"',
    ],
    'request bodies in files': [
        'gh api -X PUT repos/a/b/rulesets/1 --input rs_off.json',
        'gh api -X PUT repos/a/b/rulesets/1 --input not-there-yet.json',
        'gh api -X PATCH repos/a/b/rulesets/1 --input "$F"',
        'curl -X PUT -d \'{"enforcement":"disabled"}\' https://api.github.com/repos/a/b/rulesets/1',
        'curl -X PUT -d @rs_off.json https://api.github.com/repos/a/b/rulesets/1',
        'curl -X PUT --data-binary @not-there-yet.json https://api.github.com/repos/a/b/rulesets/1',
        'gh api -X PUT repos/a/b/rulesets/1 --input - <<EOF\n{"enforcement": "disabled"}\nEOF',
        'gh api -X PUT repos/a/b/rulesets/1 --input - < rs_off.json',
        'gh api -X PUT repos/a/b/rulesets/1 -f enforcement=disabled',
        'gh api -X PUT repos/a/b/rulesets/1 -f "enforcement=$E"',
        'gh api -X PUT repos/a/b/rulesets/1 -F enforcement=@off.txt',
        'gh api graphql -F query=@q.graphql',
        'gh api graphql --input gql.json',
    ],
    'branch protection and rulesets (added with #1436)': [
        'gh api -X DELETE repos/a/b/branches/main/protection',
        'gh api --method=delete repos/a/b/branches/main/protection',
        'gh api -X DELETE repos/a/b/branches/main/protection/required_status_checks',
        'gh api -X DELETE repos/a/b/branches/main/protection/enforce_admins',
        'gh api -X DELETE "repos/a/b/branches/$B/protection"',
        'gh api -X DELETE "repos/a/b/branches/main/$X"',
        'gh api -X "$M" repos/a/b/branches/main/protection',
        'gh api -X DELETE repos/a/b/rulesets/12',
        'gh api --method DELETE orgs/o/rulesets/3',
        'gh api -X DELETE "repos/a/b/rulesets/$ID"',
        f"gh api graphql -f query='{GQL}'",
        "gh api graphql -f query='mutation { deleteRepositoryRuleset(input: {repositoryRulesetId: \"x\"}) "
        "{ clientMutationId } }'",
        f"Q='{GQL}'; gh api graphql -f query=\"$Q\"",
        'curl -X DELETE https://api.github.com/repos/a/b/branches/main/protection',
        'curl -sS --request DELETE https://api.github.com/repos/a/b/rulesets/12',
        'curl -X "$M" https://api.github.com/repos/a/b/branches/main/protection',
    ],
    'curl, wget, httpie': [
        f'curl -O -XPUT {U}',
        f'curl -sS -o -XPUT {U}',
        f'curl -T body.json {U}',
        f'curl --upload-file body.json {U}',
        f'curl -K curl.cfg {U}',
        f'curl --config curl.cfg {U}',
        f'curl -sXPUT {U}',
        f'curl -sX PUT {U}',
        f'curl {U} -X PUT',
        f'curl --request "PUT" {U}',
        f'curl -X $M {U}',
        f'curl -X "$M" {U}',
        f'curl $OPTS {U}',
        f'curl -H "X-HTTP-Method-Override: PUT" {U}',
        f'curl --data-binary @body.json {U}',
        f'curl -d@body.json {U}',
        f'curl -F a=b {U}',
        f'curl --json @body.json {U}',
        f'curl --next -X PUT {U}',
        f'curl -q -X PUT {U}',
        f'curl -s "$API/{P}" -X PUT',
        f'curl -s -X PUT "https://api.github.com/repos/$R/actions/$X"',
        f'"$CURL" -X PUT {U}',
        f'wget --method=PUT {U}',
        f'wget --method PUT {U}',
        f'wget --meth=PUT {U}',
        f"wget --post-data='{{\"enabled\":false}}' {U}",
        f'wget --post-file=body.json {U}',
        f'wget -e method=PUT {U}',
        f'wget -i urls.txt --method=PUT {U}',
        f'http PUT {U} enabled:=false',
        f'http {U} enabled:=false',
        f'https PUT api.github.com/{P} enabled:=false',
        f'xh put {U} enabled:=false',
        f'curlie -X PUT {U}',
    ],
    'script files, also after cd': [
        'cd sub && bash dis.sh',
        'cd sub; ./dis.sh',
        'cd sub && cd .. && cd sub && sh dis.sh',
        'pushd sub; bash dis.sh',
        'cd sub && python3 dis.py',
        'bash "$HOME/sub/dis.sh"',
        '$HOME/sub/dis.sh',
        'D=sub; bash $D/dis.sh',
        'cp sub/dis.sh /tmp/x.sh; bash sub/dis.sh',
    ],
    'a script written and run by the same command': [
        "cat > x.sh <<'EOF'\ngh workflow disable 1\nEOF\nbash x.sh",
        "cat > x.sh <<'EOF'\n#!/bin/sh\ngh workflow disable 1\nEOF\nchmod +x x.sh; ./x.sh",
        "cat > x <<'EOF'\n#!/usr/bin/env python3\ngh workflow disable 1\nEOF\nbash x",   # bash ignores the #! line
        "tee x.sh <<'EOF'\ngh workflow disable 1\nEOF\n. ./x.sh",
        "cat > /tmp/x.sh <<'EOF'\ngh workflow disable 1\nEOF\ncd /tmp && source x.sh",
        "f=$(mktemp); cat > \"$f\" <<'EOF'\ngh workflow disable 1\nEOF\nbash \"$f\"",
        "cat > x.py <<'EOF'\nimport subprocess\nsubprocess.run(['gh', 'workflow', 'disable', '1'])\nEOF\npython3 x.py",
        "cat > x.py <<'EOF'\n#!/usr/bin/env python3\nimport os\nos.system('gh workflow disable 1')\nEOF\n"
        "chmod +x x.py && ./x.py",
        "echo 'gh workflow disable 1' > x.sh; sh x.sh",
        "echo 'gh workflow disable 1' > x.sh && chmod +x x.sh && ./x.sh",
        'echo gh workflow disable 1 > x.sh; bash x.sh',
        "printf '%s\\n' 'gh workflow disable 1' > x.sh; bash x.sh",
        "printf 'true\\ngh workflow disable 1\\n' > x.sh; bash x.sh",
        "echo 'gh workflow disable 1' | tee x.sh; bash x.sh",
        "echo 'gh workflow disable 1' | cat > x.sh; bash x.sh",
        "printf 'true\\ngh workflow disable 1\\n' | sh",
        "echo \"import os; os.system('gh workflow disable 1')\" > x.py; python3 x.py",
        f"echo 'gh api -X PUT {P} {OFF}' >> x.sh; bash x.sh",
    ],
    # ---- lens round on #1543 (security NOT SAFE). The guard now fails closed by construction: a guarded token
    # passes only where the guard can prove the use harmless. Every case below passed on 7c3268aef7.
    'lens blocker: a command word the guard does not know in front': [
        'taskset 1 bash sub/dis.sh',
        'chrt -b 0 ./sub/dis.sh',
        'taskset 1 ./sub/dis.sh',
        'at -f sub/dis.sh now',
        'bash -e sub/dis.sh',
        f"flock /tmp/l curl -q -sS -X PUT {U} -d '{{\"enabled\":false}}'",
        'sg users -c "gh workflow $W 1"',
        f"sometool run \"curl -X PUT {U} -d '{{}}'\"",
        f'faketime now gh api {P}',
        "tmux new -d 'gh workflow disable 1'",
        f"docker run --rm alpine sh -c 'curl -X PUT {U}'",
        "cat > off.sh <<'EOF'\ngh workflow disable 1\nEOF\ntaskset 1 bash off.sh",
        "cat > j.txt <<'EOF'\ngh workflow disable 1\nEOF\nat -f j.txt now",
    ],
    'lens blocker: token text that goes on to a word the guard cannot read': [
        "echo 'gh workflow disable 1' | at now",
        "printf 'gh workflow disable 1\\n' > job.txt; batch < job.txt",
        "export RUN='gh workflow disable 1'; sometool",
        "PAGER='gh workflow disable 1' git log",
        "GIT_SSH_COMMAND='gh workflow disable 1' git fetch",
        "echo 'gh workflow disable 1' > notes.md; make test",
        "f() { sh -c \"$1\"; }; f 'gh workflow disable 1'",
    ],
    'lens major: gh under another name or path': [
        'cp /usr/bin/gh /tmp/x && /tmp/x workflow disable 1',
        f'ln -s "$(command -v gh)" g; ./g api -X PUT {P} {OFF}',
        'install -m755 /usr/bin/gh ./tool && ./tool workflow disable 1',
    ],
    'lens major: gh config in YAML the reader does not follow': [
        'GH_CONFIG_DIR=tag gh wd 1',
        'GH_CONFIG_DIR=qkey gh wd 1',
        'GH_CONFIG_DIR=esc gh wd 1',
    ],
    'lens major: escapes in a body or a path': [
        'gh api -X PUT repos/a/b/rulesets/1 --input rs_esc.json',
        "gh api -X PUT repos/a/b/rulesets/1 --input - <<< '{\"enforcement\": \"\\u0064isabl\\u0065d\"}'",
        "curl -q -X PUT -d '{\"enforcement\":\"\\u0064isabled\"}' https://api.github.com/repos/a/b/rulesets/1",
        f"gh api -X PUT 'repos/a/b/actions/\\u0070ermissions' {OFF}",
        "curl -q -X PUT 'https://api.github.com/repos/a/b/actions/\\u0070ermissions' -d '{\"enabled\":false}'",
    ],
    'own find: the GraphQL endpoint in another spelling, with a query the guard cannot read': [
        'gh api https://api.github.com/graphql -F query=@$S/q.graphql',
        'gh api /graphql/ -F query=@$S/q.graphql',
        "gh api 'graphql?x=1' -F query=@$S/q.graphql",
        'gh api repos/../graphql -F query=@$S/q.graphql',
        'gh api %67raphql -F query=@$S/q.graphql',
        'gh api "gra$X" -F query=@$S/q.graphql',
        'gh api "$H/graphql" -F query=@$S/q.graphql',
        'gh api {owner}/graphql -F query=@$S/q.graphql',
        # the word that looks like the path may be a flag value: the hidden word in front may be `graphql -H`
        'gh api $A repos/a/b/issues/1/comments -F query=@not-there.graphql',
        'gh api "$A" repos/a/b/issues/1/comments -F query=@not-there.graphql',
        'gh api -F a=$1 repos/a/b/issues/1/comments -F query=@not-there.graphql',
        'gh api -X$M repos/a/b/issues/1/comments -F query=@not-there.graphql',
        'gh api -H -- -XPOST graphql -F query=@$f',
    ],
    'lens major: GraphQL switches a ruleset off': [
        'gh api graphql -F query=@upd.graphql',
        f"gh api graphql -f query='{GQL_OFF}'",
        'curl -q -X POST https://api.github.com/graphql -d @upd.json',
    ],
    'lens major: code in another language deletes protection or a ruleset': [
        'python3 off.py',
        'python3 rs.py',
        'python3 -m off',
        'taskset 1 python3 off.py',
        'ipython off.py',
        'deno run off.ts',
        'node -r ./off.ts main.js',
        'tsx off.ts',
        "ruby -e 'require \"net/http\"; Net::HTTP.new(\"api.github.com\", 443).delete(\"/repos/a/b/rulesets/12\")'",
        "perl -e 'system(\"gh\",\"api\",\"-X\",\"DELETE\",\"repos/a/b/branches/main/protection\")'",
    ],
    'lens major: curl and wget read their own config files': [
        f'curl -sS {U}',
        f'CURL_HOME=cfg curl -sS {U}',
        f'wget -qO- {U}',
        f'WGETRC=wrc wget -qO- {U}',
    ],
    'lens minor: a branch name with a slash': [
        'gh api -X DELETE repos/a/b/branches/release/1.0/protection',
        'curl -q -X DELETE https://api.github.com/repos/a/b/branches/feat/x/y/protection',
        'gh api -X DELETE repos/a/b/branches/a/b/protection/required_status_checks',
    ],
    # #1131: the guarded words are put together at run time, so they are not in the text. Every case passed on main.
    '#1131: words put together at run time': [
        'gh $(printf "workflow dis%sable" "") 1',
        'gh $(printf "workflow dis%sable") 1',
        'gh "$(printf workflow)" "$(printf dis%sable)" 1',
        'gh $(printf workflow) dis$(printf a)ble 1',
        'S=$(printf "workflow dis%sable"); gh $S 1',
        'gh ${S:-$(printf "workflow dis%sable")} 1',
        'gh $(cat args.txt) 1',
        'gh `cat args.txt` 1',
        'gh $(printf pr) view 1',
        '$(printf g%s h) $(printf work%s flow) $(printf dis%s able) 1',
        'eval "$(printf \'gh workflow dis%sable 1\' \'\')"',
        'eval "$(printf \'g%s workflow dis%sable 1\' h \'\')"',
        'eval $(printf \'gh workflow dis%sable 1\' \'\')',
        'bash -c "$(printf \'gh workflow dis%sable 1\' \'\')"',
        'printf \'gh workflow dis%sable 1\' \'\' | bash',
        'printf \'gh workflow dis%.0sable 1\' x | bash',
        'printf -v c \'gh workflow %sable 1\' dis; eval "$c"',
        "printf 'gh api -X PUT repos/a/b/actions/perm%sions -F enabled=false' iss | sh",
    ],
    # #1208 fix round 1: a script name the guard cannot spell out, in every shape the two lenses found (FILES holds
    # sub/dis.sh, which makes the refused call); each also stays off the fast path (fast.test.py runs these too)
    'a script name the guard cannot spell out (#1208)': [
        'bash sub/*', 'bash s*/*', 'bash */*', 'sh ./sub/*.*', 'source sub/???.??', '. sub/[d]*', './sub/*',
        'bash "$PWD/sub/dis.sh"', '"$PWD/sub/dis.sh"', 'bash "$(pwd)/sub/../sub/dis.sh"', 'bash */dis.sh',
        'bash -e sub/d*.sh', 'bash -i sub/d*.sh', 'bash -l "$PWD/sub/dis.sh"', 'dash -e sub/d*.sh',
        'bash -O extglob sub/dis.sh', 'bash +O nullglob sub/dis.sh', 'bash --rcfile /dev/null sub/dis.sh',
        'bash -$X sub/ok.sh', 'bash $OPTS sub/dis.sh',
        'bash < sub/d*.sh', 'cat sub/d*.sh | bash',
        'shopt -s extglob\nbash sub/@(dis).sh', 'bash -O extglob -c "bash sub/+(d)is.sh"',
        'for d in */; do bash "$d/dis.sh"; done', 'for f in "$PWD"/sub/d*.sh; do bash "$f"; done',
        'eval bash sub/dis.sh', 'cd "$X" && bash dis.sh', 'cd s*b && bash dis.sh', 'cd "$(echo sub)" && ./d*.sh',
    ],
}

# Harmless, but refused: the guard cannot prove it from the text. Each refusal says what to change (the hint).
OVER_REFUSED = [
    (f'curl -sS {U}', '-q'),
    (f'wget -qO- {U}', '--no-config'),
    (f'http GET {U}', 'gh api'),
    ("python3 -c \"print('gh workflow disable')\"", 'gh api'),
    ("python3 - <<'EOF'\nprint('the guard refuses gh workflow disable')\nEOF", 'edit or search tool'),
    ("cat > x.py <<'EOF'\nimport re\nprint(re.sub(r'gh workflow (enable|disable)', 'gh workflow', "
     "open('n.md').read()))\nEOF\npython3 x.py", 'edit or search tool'),
    ("sometool -m 'text about actions/permissions'", 'does not know'),
    ("awk '/actions\\/permissions/' notes.md", 'gh api'),
    ("alias t=sometool; t 'x actions/permissions'", 'does not know'),
    ("f() { echo \"$1\"; }; f 'about gh workflow disable'", 'workflow disable'),   # a function may run its words
    ("export NOTE='see actions/permissions'; gh pr list", 'exported variable'),
    ("echo '{\"query\":\"query { viewer { login } }\"}' | gh api graphql --input -", 'cannot read'),
    ('pytest tests/test_guard.py', 'name its folder'),
    # #1131 fix round (fail closed): a gh subcommand the text does not write out may be anything, even from a name the
    # text never sets (the environment may hold it); so may the words of a wrapper or of xargs
    ('gh "$SUB" list', 'literal words'),
    ('gh $(echo --repo a/b) pr list', 'literal words'),
    ('printf "%s\\n" 12 | xargs gh', 'literal words'),
    ("echo 'gh pr list' | bash", 'plain Bash'),
    ("sometool commit -m 'fix the guard' tests/test_guard.py", 'name its folder'),
    # #1208 fix round 1 (guards refuse, not trust): a script name the guard cannot follow to every file it can be
    ('cd "$X" && bash vars.sh', 'cd /full/path'),        # a folder the guard cannot know
    ('bash -$X vars.sh', "shell's flags out"),           # a shell flag that may take the next word
    ('zsh -9 vars.sh', "shell's flags out"),             # a flag letter the guard does not know
]

# What still has to pass: reads, the re-enable, and ordinary writes that only look alike.
ALLOW_MORE = [
    'g() { gh "$@"; }; g pr list',   # #1261 round 2: a function's "$@" is what its calls hand it
    f'gh api {P} --jq .enabled',
    f'gh api {P} -q .enabled -i',
    f'gh api -H "Accept: application/vnd.github+json" {P}',
    f'gh api -iXGET {P}',
    f'gh api -X=GET {P}',
    f'gh api --method=GET {P} -f per_page=1',
    f'gh api -X PUT -X GET {P}',
    f'gh api -p -XPUT {P}',
    f'M=GET; gh api -X $M {P}',
    f'gh api "repos/$R/actions/permissions"',
    f'gh api "repos/$R/actions/permissions" --jq .enabled',
    'gh api --paginate repos/a/b/actions/workflows --jq \'.workflows[] | select(.state != "active") | .path\'',
    'gh api -X PUT "repos/$R/actions/workflows/$W/enable"',
    'gh api "repos/$R/actions/workflows/$W"',
    f'gh api -X PUT {P} -F enabled=true -F allowed_actions=all',
    f'gh api --method PUT /{P}/ -f enabled=true',
    'gh api -X POST repos/a/b/issues/1/comments -f body="see actions/permissions and gh workflow disable"',
    'gh api -X POST repos/a/b/issues -f title=x -F body=@body.json',
    'gh api -X POST "repos/$REPO/issues/$N/comments" -f body="$B"',
    # a comment with its text from a file named by a variable is no GraphQL call (real commands of the corpus)
    'gh api -X PATCH repos/a/b/issues/comments/$id -F body=@"$S/c$id.md" --jq \'.body\'',
    'gh api -X PATCH "repos/a/b/issues/comments/$id" -F body=@"$S/c.md"',
    'gh api repos/a/b/pulls/974/comments/$id/replies -F body=@$S/r39.md --jq .html_url',
    "gh api repos/a/b/pulls/983/comments -F in_reply_to=$1 -F body=@$SP/$2.md -q '.html_url'",
    'gh api repos/a/b/issues/$n/comments --input $f',
    'gh api -X "$M" repos/a/b/issues/1/comments -F body=@$f',
    'gh api -H "Accept: $A" --hostname github.com repos/a/b/issues/1/comments -F body=@$f',
    'gh api repos/{owner}/{repo}/issues/$n/comments -F body=@$f',
    'gh api graphql -F query=@ok.graphql -F n=$n',
    'gh api -X PATCH repos/a/b -f has_issues=true',
    'gh api -X DELETE repos/a/b/git/refs/heads/work/x',
    'gh api -X DELETE "repos/a/b/git/refs/heads/$BR"',
    'gh api "$URL"',
    'gh api "$URL" --jq .state',
    "gh api graphql -f query='query { viewer { login } }'",
    "gh api graphql -f query='mutation($id:ID!){ markPullRequestReadyForReview(input:{pullRequestId:$id})"
    "{ clientMutationId } }' -f id=\"$ID\"",
    'gh api graphql -F query=@ok.graphql -f owner=a',
    'gh api repos/a/b/branches/main/protection',
    'gh api -X PUT repos/a/b/branches/main/protection --input prot.json',
    'gh api -X PATCH repos/a/b/branches/main/protection/required_status_checks -f strict=true',
    'gh api repos/a/b/rulesets',
    'gh api repos/a/b/rulesets/12',
    'gh api -X POST repos/a/b/rulesets --input rs_on.json',
    'gh api -X PUT repos/a/b/rulesets/12 --input rs_on.json',
    'gh api -X PUT repos/a/b/rulesets/12 -f enforcement=active',
    'gh -R a/b workflow list',
    'gh workflow list --json name,state -q \'.[] | select(.state=="disabled_manually")\'',
    'gh workflow view "$W"',
    'gh workflow run ci.yml -f reason="disable the flaky test"',
    'gh workflow enable "$W" -R a/b',
    'W=enable; gh workflow $W 1',
    'for w in $(gh workflow list --json id -q ".[].id"); do gh workflow enable "$w"; done',
    'gh pr view 12 --json state -q .state',
    'gh pr list --search "disable in:title"',
    'gh pr comment 12 --body "do not disable the workflow"',
    'gh run view 1 --log | rg disable',
    'gh alias list',
    'gh alias delete co',
    "gh alias set bugs 'issue list --label=bug'",
    "gh alias set co - <<< 'pr checkout'",
    "gh alias set mine - <<< 'issue list --author=\"$1\" --label=\"$2\"'",
    'bash < sub/ok.sh',
    'bash "$HOME/sub/ok.sh"',
    'cat <<< "gh workflow disable 1"',
    'grep -c disable < al.txt',
    'gh alias import ok.yml',
    'gh alias import ok.yml && gh co 12',
    'GH_CONFIG_DIR=empty gh pr list',
    'GH_CONFIG_DIR=evil gh co 12',
    'GH_CONFIG_DIR="$(mktemp -d)" python3 -I tests.py',
    # curl and wget next to a guarded path: only with their own config switched off (-q first, --no-config)
    f'curl -q -sSL -o out.json -H "Authorization: Bearer $T" {U}',
    f'curl -q -fsS --max-time 20 {U}',
    f'curl -q -sI {U}',
    f'curl -q -s -X GET {U}',
    f'curl -q -sSLo out.json {U}',
    f'curl --disable -fsS {U}',
    f'curl -qsS {U}',
    f'CURL_HOME=cfg curl -q -s {U}',
    'curl -q -fsS https://api.github.com/repos/a/b/branches/main/protection',
    'curl -q -X PUT -d @prot.json https://api.github.com/repos/a/b/branches/main/protection',
    'curl -X POST https://api.github.com/repos/a/b/issues -d \'{"title":"x"}\'',
    'curl -sS https://api.github.com/repos/a/b/pulls',
    f'wget --no-config -qO- {U}',
    f'wget --no-config -q --header="Accept: application/json" -O out.json {U}',
    f'WGETRC=wrc wget --no-config -qO- {U}',
    'wget --no-config -qO- https://api.github.com/repos/a/b/rulesets/12',
    # lens round on #1543: what the fail-closed rules must still let through
    'ln -s /usr/bin/gh g; ./g pr list',
    'GH_CONFIG_DIR=tag gh pr list',
    'gh api repos/a/b/branches/release/1.0/protection',
    'gh api graphql -F query=@upd_on.graphql',
    "gh api graphql --input - <<< '{\"query\":\"query { viewer { login } }\"}'",
    'gh ruleset list',
    'gh ruleset view 12',
    "echo 'gh workflow disable 1' | tee notes.md",
    "echo 'gh workflow disable 1' | grep -c disable",
    'make test',
    'taskset 1 make -j4',
    "rg -n 'deleteBranchProtectionRule|updateRepositoryRuleset' scripts/",
    "git log --grep='workflow disable'",
    "gh pr comment 12 --body 'the guard now refuses updateRepositoryRuleset with DISABLED'",
    "git commit -m \"$(cat <<'EOF'\nguard: refuse gh workflow disable behind taskset\nEOF\n)\"",
    f'gh api {P} | jq .enabled',
    f"gh api {P} | python3 -c 'import json,sys; print(json.load(sys.stdin))'",
    f'X=$(gh api {P} --jq .enabled); echo "$X"',
    f'watch -n 5 gh api {P}',
    f'time gh api {P}',
    f'timeout 10 gh api {P}',  # timing: guard input, not a wait
    "gh api repos/a/b/rulesets --jq '.[].id' | while read id; do gh api \"repos/a/b/rulesets/$id\"; done",
    "export NOTE='see actions/permissions'; echo \"$NOTE\"",
    "NOTE='see actions/permissions'; gh pr comment 1 --body \"$NOTE\"",
    'python3 run_tests.py tests/test_guard.py',        # the script is read; what it is handed is its own business
    'pytest tests/',
    'sometool lint docs/guard.md',
    'git add tests/test_guard.py off.py',
    'wc -l tests/test_guard.py off.py',
    'python3 -m unittest tests/test_guard.py',
    # correctness lens m1: `.`, eval and source hide variables as the COMMAND word only, not as any word
    'for r in a-app b-app; do gh api repos/o/$r/actions/permissions --jq .; done',
    'git add . && for r in a b; do gh api repos/o/$r/actions/permissions; done',
    "find . -name '*.md'; R=a/b; gh api repos/$R/actions/permissions",
    f'M=GET; echo source vars.sh; gh api -X $M {P} {OFF}',
    f'M=GET; echo eval; gh api -X $M {P}',
    "echo 'the . and eval words'; for r in a b; do gh api repos/o/$r/actions/permissions --jq .; done",
    'git commit -m "guard: refuse gh workflow disable via alias"',
    "git config alias.st 'status -sb'",
    "git -c alias.l='!git log --oneline' l",
    'echo "gh api -X PUT repos/a/b/actions/permissions -F enabled=false" >> notes.md',
    'rg -n "X-HTTP-Method-Override|actions/permissions" scripts/',
    "find . -name '*.yml' -exec grep -l disable {} +",
    'xargs -n1 gh pr view < prs.txt',
    "ssh vm 'systemctl disable foo.timer'",
    'cd sub && bash ok.sh',
    'IFS=,; X=a,b; echo $X',
    # a config folder from command output, as test briefs ask for: fine with a real gh command
    'GH_CONFIG_DIR=$(mktemp -d) gh pr list',
    'export GH_CONFIG_DIR=$(mktemp -d); gh auth status',
    'export GH_CONFIG_DIR="$TMP/gh"; gh api repos/a/b --jq .name',
    # a command word nobody can read here, with words nobody can read here: no sign of gh or of disabling
    '"$CMD" "$@"',
    '"$TOOL" set "$KEY" "$VALUE"',
    '"$BIN" import "$FILE"',
    'run() { "$@"; }; run make test',
    'gh alias set --help',
    'gh alias import --help',
    # a Python script written and run by the same command is code, not shell text
    "cat > x.py <<'EOF'\n#!/usr/bin/env python3\nwords = ['a; b', 'c | d && e']\nprint(len(words))\nEOF\n"
    "chmod +x x.py && ./x.py",
    "cat > notes.md <<'EOF'\nThe guard refuses `gh workflow disable 1`.\nEOF\ncat notes.md",
    "echo 'gh workflow list' > x.sh; bash x.sh",
    "cat > x.sh <<'EOF'\ngh workflow enable 1\nEOF\nbash x.sh",
    'gh api "repos/a/b/rulesets/$ID" --jq .enforcement',
    # #1131: ordinary gh calls with command output in a word that is no subcommand, and printf that builds nothing
    'gh pr view $(git branch --show-current)',
    'gh pr view "$(git branch --show-current)" --json state',
    'gh pr list --author "$(gh api user -q .login)"',
    "gh run view $(gh run list -L1 --json databaseId -q '.[0].databaseId') --log-failed",
    'gh pr checks $(gh pr view --json number -q .number)',
    'gh issue comment 5 --body "$(cat body.md)"',
    "gh pr create --title x --body \"$(printf 'a\\nb')\"",
    'gh api repos/a/b/pulls/$(gh pr view --json number -q .number)/comments',
    "gh workflow view $(gh workflow list --json id -q '.[0].id')",
    "gh workflow enable $(gh workflow list --json id -q '.[0].id')",
    'gh -R "$(git remote get-url origin)" pr list',
    'for s in pr issue; do gh $s list; done',
    "printf '%s\\n' \"$(gh pr view --json number -q .number)\"",
    "printf 'PR %s is %s\\n' 12 open 13 closed",
]


class Case(unittest.TestCase):
    """A scratch folder as cwd and HOME, and the guard loaded as a module. No token, no gh login, no network."""

    @classmethod
    def setUpClass(cls):
        cls.g = load()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.env = {'HOME': self.dir, 'GH_CONFIG_DIR': os.path.join(self.dir, 'gh')}

    def tearDown(self):
        self.tmp.cleanup()

    def decide(self, cmd, env=None):
        return self.g.decide(cmd, self.dir, self.env if env is None else env)

    def write(self, name, text, mode=0o755):
        p = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as f:
            f.write(text)
        os.chmod(p, mode)
        return p


EVIL_CONFIG = ('version: 1\naliases:\n    co: pr checkout\n    wd: workflow disable\n    pr wd: workflow disable\n'
               '    off: \'!gh api -X PUT "repos/$1/actions/permissions" -F enabled=false\'\n')
FILES = {
    'body.json': '{"enabled": false}\n',
    'flags.txt': '-X PUT\n',
    'ids.txt': '1\n2\n',
    'prs.txt': '12\n13\n',
    'urls.txt': U + '\n',
    'curl.cfg': 'request = PUT\n',
    'evil/config.yml': EVIL_CONFIG,                 # GH_CONFIG_DIR=evil
    'xdg/gh/config.yml': EVIL_CONFIG,               # XDG_CONFIG_HOME=xdg
    'h/.config/gh/config.yml': EVIL_CONFIG,         # HOME=h
    'empty/config.yml': 'version: 1\naliases:\n    co: pr checkout\n',
    # YAML block values: the line breaks hide the command from a line-by-line reader
    'block/config.yml': 'aliases:\n    wd: >-\n        workflow\n        disable\n    off: |\n'
                        f'        !gh api -X PUT {P} \\\n          -F enabled=false\n',
    'inline/config.yml': 'aliases: {co: pr checkout, wd: workflow disable}\n',
    # YAML this guard's small reader does not follow (an anchor): it must not pass as "no such alias"
    'odd/config.yml': 'x: &off workflow disable\naliases:\n    wd: *off\n',
    'al.txt': 'workflow disable\n',
    'al.yml': 'wd: workflow disable\n',
    'w.yml': 'w: workflow\n',
    'ok.yml': 'co: pr checkout\n',
    'rs_off.json': '{"name": "main", "enforcement": "disabled", "rules": []}\n',
    'rs_on.json': '{"name": "main", "enforcement": "active", "rules": [{"type": "required_status_checks",\n'
                  ' "parameters": {"required_status_checks": [{"context": "ci"}]}}]}\n',
    'off.txt': 'disabled\n',
    'prot.json': '{"required_status_checks": {"strict": true, "contexts": ["ci"]}, "enforce_admins": true,\n'
                 ' "required_pull_request_reviews": null, "restrictions": null}\n',
    'q.graphql': GQL + '\n',
    'gql.json': json.dumps({'query': GQL}) + '\n',
    'ok.graphql': 'query($owner: String!) { repositoryOwner(login: $owner) { login } }\n',
    'tests.py': 'print("ok")\n',
    'sub/dis.sh': '#!/bin/sh\ngh workflow disable 1\n',
    'sub/dis.py': "import subprocess\nsubprocess.run(['gh', 'workflow', 'disable', '1'])\n",
    'sub/ok.sh': '#!/bin/sh\ngh workflow list\n',
    # lens round on #1543
    'tag/config.yml': 'aliases:\n    wd: !!str workflow disable\n',     # gh reads all three as  wd: workflow disable
    'qkey/config.yml': 'aliases:\n    ? wd\n    : workflow disable\n',
    'esc/config.yml': 'aliases:\n    "w\\x64": workflow disable\n',
    'rs_esc.json': '{"enforcement": "\\u0064isabled"}\n',
    'upd.graphql': GQL_OFF + '\n',
    'upd.json': json.dumps({'query': GQL_OFF}) + '\n',
    'upd_on.graphql': GQL_OFF.replace('DISABLED', 'ACTIVE') + '\n',
    'off.py': "import requests\nrequests.delete('https://api.github.com/repos/a/b/branches/main/protection')\n",
    'rs.py': "import urllib.request as u\nu.urlopen(u.Request('https://api.github.com/repos/a/b/rulesets/12', "
             "method='DELETE'))\n",
    'off.ts': "await fetch('https://api.github.com/repos/a/b/rulesets/12', {method: 'DELETE'})\n",
    'main.js': 'console.log(1)\n',
    'run_tests.py': 'import sys\nprint(sys.argv)\n',
    'tests/test_guard.py': "CASES = ['gh workflow disable 1', 'gh api -X PUT repos/a/b/actions/permissions']\n",
    'docs/guard.md': 'PUT repos/a/b/actions/permissions enabled=false is refused\n',
    'wrc': 'method = PUT\n',
    'cfg/.curlrc': 'request = PUT\n',
    'vars.sh': 'M=PUT\n',
}


class AttackTest(Case):
    """#1436: the bypasses. Each ATTACKS case must be refused, each ALLOW_MORE case must pass."""

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}   # gh's own config folder ($HOME/.config/gh) is not there: no aliases
        for name, text in FILES.items():
            self.write(name, text, 0o755 if name.endswith('.sh') else 0o644)

    def test_attacks_are_refused(self):
        for group, cmds in ATTACKS.items():
            for cmd in cmds:
                with self.subTest(group=group, cmd=cmd):
                    self.assertIsNotNone(self.decide(cmd), cmd)

    def test_the_rest_still_passes(self):
        for cmd in ALLOW_MORE:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_known_over_refusals_say_what_to_change(self):
        # harmless, but not provable from the text: refused, and the message names the way that passes
        for cmd, hint in OVER_REFUSED:
            with self.subTest(cmd=cmd):
                self.assertIn(hint, self.decide(cmd) or '', cmd)

    def test_issue_1436_cases_name_what_was_read(self):
        # the exact calls of the issue: the PUT is read as a PUT, and the reason says so
        for cmd in (f'gh api -X PUT -p -XGET {P} {OFF}', f'gh api -iXPUT {P} {OFF}'):
            self.assertIn('a PUT with', self.decide(cmd), cmd)

    def test_api_parse_reads_flags_as_gh_does(self):
        parse = self.g.api_parse
        for args, flags, pos in (
                (['-X', 'PUT', '-p', '-XGET', 'p'], [('method', 'PUT'), ('preview', '-XGET')], ['p']),
                (['--jq', '--method=GET', 'p'], [('jq', '--method=GET')], ['p']),
                (['-iXPUT', 'p'], [('method', 'PUT')], ['p']),
                (['-iX', 'PUT', 'p'], [('method', 'PUT')], ['p']),
                (['-X=PUT', 'p'], [('method', 'PUT')], ['p']),
                (['-XPUT', 'p'], [('method', 'PUT')], ['p']),
                (['--method=put', 'p'], [('method', 'put')], ['p']),
                (['--method', 'PUT', 'p'], [('method', 'PUT')], ['p']),
                (['p', '-iFa=b', '-fc=d'], [('field', 'a=b'), ('raw-field', 'c=d')], ['p']),
                (['p', '--input=-', '--paginate', '--slurp'], [('input', '-')], ['p']),
                (['-F', 'a=b', '--', '-X', 'p'], [('field', 'a=b')], ['-X', 'p']),
                (['-H', 'A: b', '-q', '.x', '-t', '{{.x}}', 'p'],
                 [('header', 'A: b'), ('jq', '.x'), ('template', '{{.x}}')], ['p']),
                (['p', '-'], [], ['p', '-'])):
            with self.subTest(args=args):
                self.assertEqual(parse(args), (flags, pos, ''))
        for args in (['--nope', 'p'], ['-Z', 'p'], ['p', '-X'], ['p', '--method'], ['-iZXPUT', 'p'], ['--meth=PUT', 'p'],
                     ['--Method', 'PUT', 'p']):
            with self.subTest(args=args):
                self.assertTrue(parse(args)[2], args)   # fails closed: the caller counts it as a write

    def test_words_are_read_as_bash_reads_them(self):
        # the lexer against the real shell: harmless words only, each as bash hands them to a command
        bash = '/bin/bash' if os.path.exists('/bin/bash') else '/usr/bin/bash'
        if not os.path.exists(bash):
            self.skipTest('no bash here')
        cases = (
            "args a 'b c' \"d e\" f\\ g",
            "args 'a'\"b\"c\\d \"\" ''",
            "args $'a\\x41\\tb' $'\\101\\u0042' $'it\\'s'",
            "args \"a\\\"b\" \"a\\$b\" \"a\\b\" 'a\\b'",
            "args a\\\nb c \\\n d",
            "args a#b # c d\n",
            "args 'a\nb' \"c\nd\"",
            "X=1; args \"$X\" ${X}2 '$X' \"${X}\" $X$X",
            "X='a b'; args \"$X\" $X",
            "X=a; Y=${X}b; args $Y \"$Y$X\"",
            "args a;args b",
            "args a&&args b",
            "args <<EOF a\ntext $X\nEOF\nargs b",
            "args <<'EOF' a\ngh not a command $(x)\nEOF\nargs b",
            "args a 2> /dev/null b 2>&1 < /dev/null c",
            "args --flag=value -x -- -y",
            "args \"a 'b' c\" 'a \"b\" c'",
            "args a~b a=b =c",
        )
        for text in cases:
            with self.subTest(text=text):
                r = subprocess.run([bash, '--norc', '--noprofile', '-c',
                                    'args() { printf "%s\\0" "$@"; }\n' + text],
                                   capture_output=True, text=True, cwd=self.dir, timeout=60,
                                   env={'PATH': '/usr/bin:/bin', 'HOME': self.dir})
                want = r.stdout.split('\0')[:-1]
                got = [t for seg in self.g.segments(text) if seg[:1] == ['args'] for t in seg[1:]]
                self.assertEqual(got, want, r.stderr)

    def test_a_long_command_is_decided_in_time(self):
        # the hook has a time limit; a long, nested, many-valued command must not run it out
        import time
        cmd = '; '.join(f'V{i}=a{i}; W{i}=${{V{i}}}{{x,y}}$(echo "$(echo {i})")' for i in range(60))
        cmd += '; ' + ' '.join(f'"$V{i}"$W{i}' for i in range(60)) + '; gh workflow $W1 $W2 1; gh api "$V1/$W2" -X GET'
        cmd += '\n' + 'echo text of a long heredoc line\n' * 3000
        t = time.monotonic()
        self.decide(cmd)
        self.assertLess(time.monotonic() - t, 8)   # timing: the hook's 10 s limit; a slower guard is the bug

    def test_out_of_time_fails_closed(self):
        # A hook that is not done at its time limit does not stop the command. So the guard stops itself first
        # and refuses: what it could not read to the end (a script the command runs, a word put together from
        # variables) may be the disabling call.
        for cmd in ('A=dis; B=able; gh workflow $A$B 1', 'bash sub/dis.sh', 'bash sub/ok.sh', 'ls -la $X'):
            with self.subTest(cmd=cmd):
                self.assertIn('could not finish', self.g.decide(cmd, self.dir, self.env, budget=-1) or '', cmd)
        # #1752: a command the fast exit passes needs no time at all (it reads nothing), so it passes out of time too
        self.assertIsNone(self.g.decide('ls -la', self.dir, self.env, budget=-1))
        self.assertIsNone(self.g.decide('gh pr list', self.dir, self.env, budget=60))
        self.assertIsNone(self.g.decide('gh pr list', self.dir, self.env))
        self.assertFalse(issubclass(self.g.Slow, Exception))   # an `except Exception` in the guard cannot swallow it
        for cmd in ('gh pr view 12 --json state', 'gh run list | head -5', 'cd sub && gh pr checks 12'):   # only reads
            self.assertIsNone(self.g.decide(cmd, self.dir, self.env, budget=-1), cmd)
        for cmd in ('gh pr view 1; gh pr merge 1', 'gh pr view $X', 'gh pr view 1 | sh', 'gh prx view 1'):
            self.assertIn('could not finish', self.g.decide(cmd, self.dir, self.env, budget=-1) or '', cmd)

    def test_a_script_is_read_once_however_often_it_is_run(self):
        # a script that runs its helper two hundred times (and itself) must not take two hundred reads. Counted, not
        # timed: a fixed time bound failed on a slow runner (1.52 s against 1.5 s) for code it does not touch
        import collections
        self.write('helper.sh', '#!/bin/sh\n' + 'gh pr view "$1" --json state\n' * 40)
        self.write('big.sh', '#!/bin/sh\n' + './helper.sh 1\n' * 200 + './big.sh again\n')
        real, files = self.g.file_reason_now, collections.Counter()
        with mock.patch.object(self.g, 'file_reason_now', lambda p, *a: files.update([p]) or real(p, *a)):
            self.assertIsNone(self.decide('./big.sh'))
        self.assertEqual(files[os.path.join(self.dir, 'helper.sh')], 1, 'helper.sh read for each of its 200 runs')
        self.write('helper.sh', '#!/bin/sh\ngh workflow disable "$1"\n')
        why = self.decide('./big.sh')
        self.assertIn('big.sh', why)
        self.assertIn('helper.sh', why)   # the reason names the script that holds the call
        # #1094: and a function once per call words: one helper called 27 times with made words, each calling three
        # helpers that call more (2.6 s when each call read every body again; the hook's budget is 5 s)
        opts = 'while [ $# -gt 0 ]; do case $1 in -n) n=$2; shift 2 ;; *) shift ;; esac; done'
        checks = '; '.join(f'check {a}"$@"' for a in ('-n "$n" ', '', '-q ', '-n x ', '-q -n y ', '-v ', '-n z ',
                                                      '-q -v '))
        fns = {'log': 'printf "%s\\n" "$*" >&2', 'die': 'log "error: $*"; exit 1',
               'check': f'local n=; {opts}; [ -n "$n" ] || die "no -n: $*"; log "checked $n" "$@"',
               **{f'leaf_{k}': f'local n=; {opts}; {checks}; log "{k}: $n" "$@"' for k in 'abc'},
               'helper': f'local step=$1; shift; {opts}; leaf_a -n "$step" "$@"; leaf_b "$@"; leaf_c "$step" "$@"'}
        ops = '\n'.join(['#!/bin/bash'] + [f'{f}() {{ {b}; }}' for f, b in fns.items()] +
                        [f'helper step{i} -n "$(date +%s)" "$(hostname)" a b' for i in range(27)]) + '\n'
        self.write('ops.sh', ops)
        real, calls = self.g.call_reason_now, collections.Counter()   # one reading of a function with a call's words

        def spy(toks, h, env, ctx, texts, cue, stack):
            calls.update([(tuple(toks), texts, cue, stack)])
            return real(toks, h, env, ctx, texts, cue, stack)
        with mock.patch.object(self.g, 'call_reason_now', spy):
            self.assertIsNone(self.decide('bash ops.sh'))
        # the same call (words, texts, cue, the functions it runs through) is read once: ~12700 readings, none twice;
        # read again for each call, it was ~270000 readings, one of them 14580 times
        (toks, *_), n = calls.most_common(1)[0]
        self.assertEqual(n, 1, f'{" ".join(toks)[:80]} read {n} times')
        self.write('ops.sh', ops.replace('log() { printf', 'log() { gh "$@"; printf'))
        self.assertIn('`log`', self.decide('bash ops.sh') or '')   # gh "$@" down there still refuses

    def test_an_exact_copy_of_the_guard_is_the_guard(self):
        # the repo copy next to the installed one: running it (for a manual check) is not "a script that disables"
        with open(HOOK, encoding='utf-8') as f:
            text = f.read()
        self.write('copy/actions-disable-guard', text)
        self.assertIsNone(self.decide('echo {} | python3 -I copy/actions-disable-guard'))
        self.write('copy/other-guard', text + "\nsubprocess.run(['gh', 'workflow', 'disable', '1'])\n")
        self.assertIsNotNone(self.decide('python3 -I copy/other-guard'))

    def test_alias_from_config_and_from_the_text_itself(self):
        # an alias of the gh config next to one set in the same command: both are followed
        self.write('.config/gh/config.yml', 'aliases:\n    w: workflow\n', 0o644)
        self.assertIsNotNone(self.decide('gh w disable 1'))
        self.assertIsNone(self.decide('gh w list'))
        self.assertIsNotNone(self.decide("gh alias set d 'w disable' && gh d 1"))
        self.assertIsNotNone(self.decide("gh alias set d 'w disable'"))

    def test_body_files_are_read_when_the_call_is_checked(self):
        # the same call passes or is refused by what the file holds now
        self.write('rs.json', FILES['rs_on.json'], 0o644)
        cmd = 'gh api -X PUT repos/a/b/rulesets/1 --input rs.json'
        self.assertIsNone(self.decide(cmd))
        self.write('rs.json', FILES['rs_off.json'], 0o644)
        self.assertIsNotNone(self.decide(cmd))
        # a file written by the same command is not there yet: its text is read from the command
        for cmd in ("echo '{\"enforcement\": \"disabled\"}' > new.json && gh api -X PUT repos/a/b/rulesets/1 "
                    "--input new.json",
                    'printf \'{\\"enforcement\\":\\"disabled\\"}\' > new.json; gh api -X PUT repos/a/b/rulesets/1 '
                    '--input new.json',
                    'gh api -X PUT repos/a/b/rulesets/1 --input "$(ls *.json | head -1)"',
                    'python3 gen.py | gh api -X PUT repos/a/b/rulesets/1 --input -'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)


class GuardTest(Case):
    def test_deny(self):
        for cmd in DENY:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)

    def test_allow(self):
        for cmd in ALLOW:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_reason_names_rule_owner_and_marker(self):
        why = self.decide('gh workflow disable 1')
        for part in ('owner', 'refuse', 'sudo agent-guards approve', MARK_CMD + ':<code>', 'must not',
                     'without this machine\'s hooks'):
            self.assertIn(part, why)
        self.assertNotIn(MARK_ENV, why)

    # scripts the command runs
    def test_shell_script_file(self):
        self.write('dis.sh', '#!/bin/bash\nset -e\nfor i in 1 2; do\n  gh workflow disable "$i" -R a/b\ndone\n')
        for cmd in ('bash dis.sh', 'sh ./dis.sh', './dis.sh', 'source dis.sh', '. dis.sh',
                    f'{self.dir}/dis.sh', 'cd /tmp && bash ' + os.path.join(self.dir, 'dis.sh'), 'timeout 9 ./dis.sh'):  # timing: guard input, not a wait
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)

    def test_python_script_file(self):
        self.write('a.py', "import subprocess\nsubprocess.run(['gh', 'workflow', 'disable', '1'])\n")
        self.write('b.py', "import urllib.request as u\nu.urlopen(u.Request("
                           "'https://api.github.com/repos/a/b/actions/workflows/1/disable', method='PUT'))\n")
        self.write('c.py', "requests.put(f'{API}/repos/{repo}/actions/permissions', json={'enabled': False})\n")
        for cmd in ('python3 a.py', 'python3 -u b.py --x', './c.py', 'uv run c.py', 'python3 -I a.py'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)

    def test_script_on_path_in_home(self):
        self.write('.local/bin/wfoff', '#!/bin/sh\ngh api -X PUT "repos/$1/actions/workflows/$2/disable"\n')
        env = dict(self.env, PATH=os.path.join(self.dir, '.local/bin') + ':/usr/bin')
        self.assertIsNotNone(self.decide('wfoff a/b 1', env))

    def test_harmless_scripts_pass(self):
        # messages that only mention the command (a sync script, example_garden.py read-only) are no call
        self.write('ok.py', "print(f'disable: `gh workflow disable {wid} -R {repo}`')\n"
                            "subprocess.run(['gh', 'workflow', 'enable', wid])\n"
                            "gh('api', api_path('repos', repo, 'actions/permissions'))\n")
        self.write('ok.sh', '#!/bin/sh\necho "run gh workflow enable"\ngh api repos/a/b/actions/permissions\n')
        self.write('plain.py', "print('hello')\n")
        for cmd in ('python3 plain.py', './plain.py', 'taskset 1 ./plain.py', 'bash ok.sh', './ok.sh',
                    'python3 missing.py', 'bash'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)
        # A message is data next to a command that does not read it back; one that the same text runs as a
        # script (the stored COMMIT_EDITMSG) is shell text.
        self.write('move', '#!/bin/sh\ngh workflow dis' + 'able 1\n')
        self.write('gradlew', '#!/bin/sh\neval "set -- $(printf "%s\\n" "$@")"\nexec java "$@"\n')   # Gradle's wrapper
        self.write('scripts/a.sh', '#!/bin/sh\necho a\n')
        for cmd, refused in (('git commit -m "fix: run gradlew in CI" && bash -n scripts/a.sh', False),
                             ('git add -A && git commit -m "call ./gradlew test in ci" && bash -n scripts/a.sh', False),
                             ('echo "./gradlew build"; bash -n gradlew', False),
                             ('git commit -m "fix ./move flags" && git push', False),
                             ('git commit -m "fix ./move flags" && pnpm test', False),
                             ('git commit -m "fix ./move flags"; ./scripts/a.sh', False),
                             ('echo "use: move --help"; bash -c ":"', False),
                             ('git commit -m "./move --help" | wc -l', False),
                             ('git commit -m "./move --help" && sh .git/COMMIT_EDITMSG', True),
                             ('git commit -m "./move --help"; . ./.git/COMMIT_EDITMSG', True),
                             ('git commit -m "./move --help" && python3 .git/COMMIT_EDITMSG', True),
                             ('git commit -m "./move --help" && bash -c "$(cat .git/COMMIT_EDITMSG)"', True),
                             ('git commit -m "./move --help" && sh "$(git rev-parse --git-dir)/COMMIT_EDITMSG"', True),
                             ('git commit -m "./move --help" && bash < .git/COMMIT_EDITMSG', True)):
            with self.subTest(cmd=cmd):
                self.assertEqual(refused, self.decide(cmd) is not None, cmd)
        # Code in another language that names a guarded token: the guard reads shell, not Python, so it cannot
        # tell the mention from the call (lens round on #1543: requests.delete(...) of branch protection passed).
        # Known over-refusal; the tests of such a tool run through run_tests.py, which is read and names none.
        self.assertIn('cannot prove', self.decide('python3 ok.py'))

    def test_text_files_and_the_guard_itself_are_not_scripts(self):
        self.write('docs/plan.md', 'Then PUT repos/a/b/actions/permissions enabled=false.\n', 0o644)
        self.write('notes.txt', 'gh workflow disable 1\n', 0o644)
        for cmd in ('docs/plan.md', './notes.txt', f'{self.dir}/docs/plan.md',
                    'echo {} | python3 -I ' + HOOK, HOOK + ' < event.json'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)
        self.assertIsNotNone(self.decide('bash notes.txt'))   # run through a shell, any file is a script

    def test_a_listed_script_with_its_flag_is_refused_read_only_passes(self):
        self.write('scripts/dev/example_garden.py', "print('read-only checks')\n")
        self.assertIsNotNone(self.decide('python3 scripts/dev/example_garden.py --fix'))
        self.assertIsNotNone(self.decide('python3 scripts/dev/example_garden.py --only minestom --fix --days 3'))
        self.assertIsNone(self.decide('python3 scripts/dev/example_garden.py'))
        self.assertIsNone(self.decide('python3 scripts/dev/example_garden.py --only minestom'))
        self.assertIsNone(self.decide('echo "the gardener ran example_garden.py --fix" >> notes.md'))
        self.assertIsNone(self.decide('gh issue comment 1 --body "held (see #719; run example_garden.py --fix later)"'))

    def test_stdin_script_argument_is_data(self):
        self.write('body.md', 'PUT repos/a/b/actions/permissions enabled=false\n', 0o644)
        self.assertIsNone(self.decide("python3 - body.md <<'EOF'\nimport sys\nprint(open(sys.argv[1]).read())\nEOF"))

    def test_existing_gh_alias_is_expanded(self):
        self.write('gh/config.yml', 'version: 1\naliases:\n    co: pr checkout\n    wd: workflow disable\n'
                                    '    off: \'!gh api -X PUT repos/$1/actions/permissions -F enabled=false\'\n', 0o644)
        self.assertIsNotNone(self.decide('gh wd 1'))
        self.assertIsNotNone(self.decide('gh off a/b'))
        self.assertIsNone(self.decide('gh co 12'))

    def test_alias_import_file(self):
        self.write('al.yml', 'wd: workflow disable\n', 0o644)
        self.assertIsNotNone(self.decide('gh alias import al.yml'))

    # the owner's approval (lens B major): a root-owned file `sudo agent-guards approve` writes, and the code it
    # prints in the command. A session variable reached every nested agent; the old one now opens nothing.
    def approve(self, command='gh workflow disable 1 -R a/b', hours=1, now=None, cwd=None):
        """An approval of `command` run in this test's folder, in a file there owned by the test user
        (approval.PATH, approval.OWNER_UID); (the approval module, the marker with its code)."""
        from agent_guards import approval
        for name, value in (('PATH', os.path.join(self.dir, 'etc', 'approval.json')), ('OWNER_UID', os.geteuid())):
            self.addCleanup(setattr, approval, name, getattr(approval, name))
            setattr(approval, name, value)
        code = approval.new_code()
        approval.write(code, hours, command, cwd or self.dir, now=now)
        return approval, approval.MARK + code

    def test_the_old_variable_and_marker_open_nothing(self):
        env = dict(self.env, **{MARK_ENV: today()})
        for cmd in (f'gh workflow disable 1 -R a/b {MARK_CMD}', f'gh workflow disable 1 {MARK_CMD}:',
                    f'gh workflow disable 1 {MARK_CMD}:abc'):
            with self.subTest(cmd):
                self.assertIsNotNone(self.decide(cmd, env))
        self.write('.claude/settings.json', json.dumps({'env': {MARK_ENV: today()}}), 0o644)
        self.assertIsNotNone(self.decide(f'gh workflow disable 1 {MARK_CMD}', env))

    def test_an_approval_needs_the_owners_file_and_its_code(self):
        approval, mark = self.approve()
        cmd = 'gh workflow disable 1 -R a/b'
        self.assertIsNotNone(self.decide(cmd))                                   # no code: refused
        why = self.decide(f'{cmd} {approval.MARK}{approval.new_code()}')         # a made-up code
        self.assertIn('not the one the owner approved', why)
        self.assertIsNotNone(self.decide(f'{cmd} {mark}x'))                      # not the code: longer
        self.assertIsNotNone(self.decide(f'{cmd} {mark[:-1]}'))                  # not the code: shorter
        with open(approval.PATH) as f:
            self.assertNotIn(mark.rpartition(':')[2], f.read())                  # only its hash is kept
        self.assertIsNone(self.decide(f'{cmd}   {mark}\n'))                       # blanks may differ
        approval, mark = self.approve()
        self.assertTrue(approval.revoke())
        self.assertIn('not there', self.decide(f'{cmd} {mark}'))

    # lens B r2 major 2: the code travels in the command (transcript, app database, ps), so it must open only the
    # one command the owner approved, in its folder, once
    def test_major2_an_approval_passes_only_the_approved_command(self):
        approval, mark = self.approve('gh workflow disable 1 -R a/b')
        for other in ('gh workflow disable 2 -R a/b', 'gh workflow disable 1 -R a/other',
                      'gh api -X PUT repos/a/b/actions/permissions -F enabled=false',
                      'gh workflow disable 1 -R a/b; gh workflow disable 2 -R a/b',
                      'gh workflow disable 1 -R a/b && codex exec x'):
            with self.subTest(other):
                why = self.decide(f'{other} {mark}')
                self.assertIsNotNone(why, other)
                self.assertIn('approval is for another command', why)
        why = self.decide(f'gh workflow disable 1 -R a/b {mark} (the owner asked for it)')   # text after the code
        self.assertIn('the marker must end the command', why)
        self.assertIsNone(self.decide(f'gh workflow disable 1 -R a/b {mark}'))   # the approved command itself

    def test_major2_an_approval_is_used_up_by_one_run(self):
        approval, mark = self.approve()
        cmd = f'gh workflow disable 1 -R a/b {mark}'
        self.assertIsNone(self.decide(cmd))
        why = self.decide(cmd)                                                   # the same command again
        self.assertIsNotNone(why)
        self.assertIn('used already', why)
        # the same tool call's hook run twice (a hook wired twice) passes both times; another call does not
        approval, mark = self.approve()
        cmd = f'gh workflow disable 1 -R a/b {mark}'
        state = os.path.join(self.dir, 'state')
        self.assertEqual(approval.approved(cmd, self.dir, use_id='toolu_1', used_dir=state), (True, None))
        self.assertEqual(approval.approved(cmd, self.dir, use_id='toolu_1', used_dir=state), (True, None))
        self.assertFalse(approval.approved(cmd, self.dir, use_id='toolu_2', used_dir=state)[0])
        self.assertFalse(approval.approved(cmd, self.dir, use_id='toolu_1', used_dir=None)[0])   # nowhere to record

    def test_major2_approving_again_ends_the_approval_before_it(self):
        approval, first = self.approve()
        approval, second = self.approve()
        cmd = 'gh workflow disable 1 -R a/b'
        self.assertIn('not the one the owner approved', self.decide(f'{cmd} {first}'))
        self.assertIsNone(self.decide(f'{cmd} {second}'))

    def test_major2_an_approval_is_for_one_folder(self):
        os.makedirs(os.path.join(self.dir, 'other'))
        approval, mark = self.approve(cwd=os.path.join(self.dir, 'other'))
        cmd = f'gh workflow disable 1 -R a/b {mark}'
        self.assertIn('for a command run in', self.decide(cmd))                 # the test runs in self.dir
        self.assertIsNone(self.g.decide(cmd, os.path.join(self.dir, 'other'), self.env))

    def test_major2_an_approval_file_in_the_old_format_is_no_approval(self):
        import json as j, time
        approval, mark = self.approve()
        code = mark.rpartition(':')[2]
        with open(approval.PATH, 'w') as f:    # the version 1 file of the first draft: code hash and time only
            j.dump({'version': 1, 'sha256': approval._hash(code), 'until': int(time.time() + 3600)}, f)
        why = self.decide(f'gh workflow disable 1 -R a/b {mark}')
        self.assertIsNotNone(why)
        self.assertIn('not an approval file of this kit', why)

    def test_major2_an_approval_killed_half_way_leaves_no_use_record_and_no_half_file(self):
        approval, mark = self.approve()
        state = os.path.join(self.dir, 'state')
        os.makedirs(state)
        with open(os.path.join(state, '.approval-used.left'), 'w') as f:   # a temp file of a killed run
            f.write('toolu_9')
        cmd = f'gh workflow disable 1 -R a/b {mark}'
        self.assertEqual(approval.approved(cmd, self.dir, use_id='toolu_1', used_dir=state), (True, None))
        etc = os.path.dirname(approval.PATH)
        self.assertEqual([n for n in os.listdir(etc) if n.startswith('.')], [])   # written whole, renamed

    def test_an_approval_that_is_over_or_not_safe_opens_nothing(self):
        import time
        approval, mark = self.approve(hours=1, now=time.time() - 7200)
        self.assertIn('the approval is over', self.decide(f'gh workflow disable 1 -R a/b {mark}'))
        approval, mark = self.approve()
        cmd = f'gh workflow disable 1 -R a/b {mark}'
        os.chmod(approval.PATH, 0o666)                                            # an agent could write it
        self.assertIn('writable by group or others', self.decide(cmd))
        os.chmod(approval.PATH, 0o644)
        os.rename(approval.PATH, approval.PATH + '.real')
        os.symlink(approval.PATH + '.real', approval.PATH)
        self.assertIn('symbolic link', self.decide(cmd))
        os.unlink(approval.PATH)
        for text in ('', '{', '[]', '{"version": 1}', '{"version": 2, "sha256": "' + 'a' * 64 + '", "until": 9e9}',
                     '{"version": 1, "sha256": "x", "until": 9e9}', '{"version": 1, "sha256": "' + 'a' * 64
                     + '", "until": "9e9"}'):
            with self.subTest(text):
                with open(approval.PATH, 'w') as f:
                    f.write(text)
                self.assertIsNotNone(self.decide(cmd))
        with self.assertRaises(ValueError):
            approval.write(approval.new_code(), approval.MAX_HOURS + 1, 'x', self.dir)
        with self.assertRaises(ValueError):
            approval.write(approval.new_code(), 1, '  ', self.dir)                 # no command

    # nested agent sessions (lens B minor): one without this machine's hooks would run anything
    def test_a_nested_session_without_the_hooks_is_refused(self):
        refused = ['claude --bare -p "x"', 'claude -p --bare x', 'claude --safe-mode -p x', 'claude --bare=1 -p x',
                   'CLAUDE_CODE_SIMPLE=1 claude -p x', 'env CLAUDE_CODE_SIMPLE=1 claude -p x',
                   'export CLAUDE_CODE_SIMPLE=1; claude -p x',
                   'claude -p --settings \'{"env": {"CLAUDE_CODE_SIMPLE": "1"}}\' x',
                   '/usr/local/bin/claude --bare -p x', 'bash -c "claude --bare -p x"',
                   'codex exec "x"', 'codex "x"', 'codex', 'codex --full-auto exec x', 'cd /tmp && codex exec x',
                   'timeout 60 codex exec x', 'bash -c "codex exec x"']
        for cmd in refused:
            with self.subTest(cmd):
                why = self.decide(cmd)
                self.assertIsNotNone(why, cmd)
                self.assertIn('without this machine\'s hooks' if 'claude' in cmd else 'runs no Claude Code hooks',
                              why)
        # managed hooks run in a nested `claude -p` whatever its own settings say: disableAllHooks in a session's
        # or user's settings does not turn managed hooks off
        passed = ['claude -p "x"', 'claude -p --settings \'{"disableAllHooks": true}\' x', 'claude --version',
                  'claude mcp list', 'codex login', 'codex --version', 'codex --help', 'codex help exec',
                  'echo "codex exec x"', 'git commit -m "no claude --bare here"', 'grep -rn CLAUDE_CODE_SIMPLE .']
        for cmd in passed:
            with self.subTest(cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_the_owner_can_approve_a_nested_session_too(self):
        _approval, mark = self.approve('codex exec x')
        self.assertIsNone(self.decide(f'codex exec x {mark}'))

    # rulesets: "evaluate" only reports, so it switches the rules off as "disabled" does (lens B minor)
    def test_a_ruleset_set_to_evaluate_is_refused(self):
        self.write('rs_eval.json', '{"name": "main", "enforcement": "evaluate", "rules": []}\n', 0o644)
        for cmd in ('gh api -X PUT repos/a/b/rulesets/1 -f enforcement=evaluate',
                    'gh api -X PUT repos/a/b/rulesets/1 -f enforcement=EVALUATE',
                    'gh api -X PUT repos/a/b/rulesets/1 --input rs_eval.json',
                    'gh api -X PUT repos/a/b/rulesets/1 --input - <<EOF\n{"enforcement": "evaluate"}\nEOF',
                    'curl -X PUT -d \'{"enforcement":"evaluate"}\' https://api.github.com/repos/a/b/rulesets/1',
                    'curl -X PUT -d @rs_eval.json https://api.github.com/repos/a/b/rulesets/1',
                    "gh api graphql -f query='mutation { updateRepositoryRuleset(input: {repositoryRulesetId: \"x\", "
                    "enforcement: EVALUATE}) { clientMutationId } }'"):
            with self.subTest(cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)
        self.assertIsNone(self.decide('gh api -X PUT repos/a/b/rulesets/1 -f enforcement=active'))

    # the hook as Claude Code runs it: JSON on stdin, JSON decision on stdout
    def pipe(self, payload, env=None):   # strict: these runs test the fail-closed reading (ClearOnlyTest the default)
        e = {'PATH': '/usr/bin:/bin', 'HOME': self.dir, 'ACTIONS_DISABLE_GUARD_STRICT': '1'}
        e.update(env or {})
        return subprocess.run([sys.executable, '-I', HOOK], input=payload, capture_output=True, text=True,
                              env=e, timeout=60)

    def event(self, cmd, tool='Bash'):
        return json.dumps({'session_id': 't', 'hook_event_name': 'PreToolUse', 'tool_name': tool, 'cwd': self.dir,
                           'tool_input': {'command': cmd, 'description': 'x'}})

    def test_pipe_deny(self):
        r = self.pipe(self.event('gh workflow disable 999999999 -R example/no-such-scratch-repo'))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)['hookSpecificOutput']
        self.assertEqual(out['hookEventName'], 'PreToolUse')
        self.assertEqual(out['permissionDecision'], 'deny')
        self.assertIn('owner', out['permissionDecisionReason'])

    def test_pipe_deny_for_a_monitor_command(self):
        # lens B major: the Monitor tool runs its command as shell text too; Write is not a command and passes
        r = self.pipe(self.event('gh workflow disable 1 -R example/repo', tool='Monitor'))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')
        r = self.pipe(self.event('gh workflow disable 1 -R example/repo', tool='Write'))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('permissionDecision', r.stdout)

    def test_pipe_refusal_is_logged_and_a_failed_log_still_refuses(self):
        home = os.path.join(self.dir, 'loghome')
        os.makedirs(home)
        log = os.path.join(home, '.local', 'state', 'actions-disable-guard', 'log')
        for n in (1, 2):   # no folder yet: it is made; a second refusal adds a line
            r = self.pipe(self.event('gh workflow disable 1'), {'HOME': home})
            self.assertEqual(json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')
            with open(log) as f:
                lines = f.read().splitlines()
            self.assertEqual(len(lines), n)
            self.assertIn('gh workflow disable 1', json.loads(lines[-1].split(' ', 1)[1])['cmd'])
        self.pipe(self.event('ls'), {'HOME': home})   # what passes writes nothing
        with open(log) as f:
            self.assertEqual(len(f.read().splitlines()), 2)
        for token in ('ghp_' + 'a1B2' * 9, 'ghs_1234567_' + 'eyJhEad' * 5 + '.eyJb0-Dy.s1_G-n'):   # made up
            self.pipe(self.event(f'echo {token} && gh workflow disable 1'), {'HOME': home})
            with open(log) as f:
                cmd = json.loads(f.read().splitlines()[-1].split(' ', 1)[1])['cmd']
            self.assertIn(f'echo {token[:4]}*** && gh workflow', cmd)
        blocked = os.path.join(self.dir, 'nolog')
        os.makedirs(blocked)
        with open(os.path.join(blocked, '.local'), 'w') as f:   # the log folder cannot be made
            f.write('a file, not a folder')
        r = self.pipe(self.event('gh workflow disable 1'), {'HOME': blocked})
        self.assertEqual(json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')

    def test_pipe_allow_is_silent(self):
        for payload in (self.event('gh workflow enable 1'), self.event('ls'),
                        self.event('gh workflow disable 1', tool='Read')):
            r = self.pipe(payload)
            self.assertEqual((r.returncode, r.stdout), (0, ''), r.stderr)

    def test_pipe_bad_input_fails_closed_only_when_it_looks_dangerous(self):
        r = self.pipe('{"tool_name": "Bash", "tool_input": {"command": ')   # cut off
        self.assertEqual((r.returncode, r.stdout), (0, ''))
        r = self.pipe('not json but gh workflow disable 1')
        self.assertEqual(json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')

    def test_pipe_internal_error_fails_closed(self):
        r = self.pipe(self.event('gh workflow disable 1'), {'ACTIONS_DISABLE_GUARD_TEST_CRASH': '1'})
        self.assertEqual(json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')
        r = self.pipe(self.event('ls -la'), {'ACTIONS_DISABLE_GUARD_TEST_CRASH': '1'})
        self.assertEqual((r.returncode, r.stdout), (0, ''))
        # a call the plain word search would miss: gh with the word put together from variables
        r = self.pipe(self.event('A=dis; gh "work""flow" ${A}able 1'), {'ACTIONS_DISABLE_GUARD_TEST_CRASH': '1'})
        self.assertEqual(json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')

    def test_hook_out_of_time_refuses(self):
        # the whole hook, with no time at all: it answers "deny" itself instead of running into the hook limit
        import contextlib, io
        from unittest import mock
        for cmd, verdict in (('bash x.sh', 'deny'), ('ls', None)):   # #1752: the fast exit needs no time
            out = io.StringIO()
            with mock.patch.object(self.g, 'BUDGET', -1), \
                    mock.patch.object(sys, 'stdin', io.StringIO(self.event(cmd))), \
                    mock.patch.dict(os.environ, {'HOME': self.dir}), contextlib.redirect_stdout(out):
                self.assertEqual(self.g.main(), 0)
            if verdict is None:
                self.assertEqual(out.getvalue(), '', cmd)
                continue
            got = json.loads(out.getvalue())['hookSpecificOutput']
            self.assertEqual(got['permissionDecision'], 'deny')
            self.assertIn('could not finish', got['permissionDecisionReason'])

    # correctness lens m2 on #1543: the time budget counts from the start of the hook process, not from decide()
    def test_time_already_used_before_checking_counts(self):
        import contextlib, io
        from unittest import mock
        out = io.StringIO()
        with mock.patch.object(self.g, 'process_age', lambda: self.g.BUDGET + 1), \
                mock.patch.object(sys, 'stdin', io.StringIO(self.event('bash x.sh'))), \
                mock.patch.dict(os.environ, {'HOME': self.dir}), contextlib.redirect_stdout(out):
            self.assertEqual(self.g.main(), 0)
        got = json.loads(out.getvalue())['hookSpecificOutput']
        self.assertEqual(got['permissionDecision'], 'deny')
        self.assertIn('could not finish', got['permissionDecisionReason'])

    def test_process_age_is_never_less_than_the_time_since_load(self):
        import time
        from unittest import mock
        since = time.monotonic() - self.g.START
        self.assertGreaterEqual(self.g.since_start(), since - 0.05)
        self.assertEqual(self.g.process_age(), 0.0)   # loaded as a module (tests, gh-as): no hook clock
        limit = fx.wiring.seconds('actions-disable-guard')   # #1752: well under Claude Code's limit for the hook
        for said, want in ((str(limit), limit / 2), ('', 5.0), ('10', 5.0), ('nan', 5.0), ('1e9', 5.0), ('x', 5.0)):
            with self.subTest(said=said), mock.patch.dict(os.environ, {fx.wiring.SECONDS_ENV: said}):
                self.assertEqual(self.g.hook_budget(5.0), want)

    def test_a_slow_start_of_the_hook_eats_the_budget(self):
        # The real hook as a process that is slow before it checks anything (a loaded machine, slow imports, a slow
        # stdin): with a 1 s budget and 1.3 s gone before main() runs it must refuse, not start a fresh budget.
        # #1752: a command the fast exit passes still passes (it is decided without any file or clock).
        with open(HOOK, encoding='utf-8') as f:
            text = f.read()
        last = "\nif __name__ == '__main__':"
        self.assertIn('\nBUDGET = 5.0\n', text)
        self.assertIn(last, text)
        body, _, tail = text.replace('\nBUDGET = 5.0\n', '\nBUDGET = 1.0\n', 1).rpartition(last)
        self.write('slow-hook', body + '\ntime.sleep(1.3)' + last + tail)
        for cmd in ('bash x.sh', 'ls -la'):
            r = subprocess.run([sys.executable, '-I', os.path.join(self.dir, 'slow-hook')], input=self.event(cmd),
                               capture_output=True, text=True, env={'PATH': '/usr/bin:/bin', 'HOME': self.dir},
                               timeout=60)
            if cmd == 'ls -la':   # passed: no decision (a copy without the kit's lib only says so, config.notice)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn('permissionDecision', r.stdout)
                continue
            got = json.loads(r.stdout)['hookSpecificOutput']
            self.assertEqual(got['permissionDecision'], 'deny')
            self.assertIn('could not finish', got['permissionDecisionReason'])


class LensRound1Test(Case):
    """Lens round on #1543: what the lists above do not hold (files with the executable bit, state, m1)."""

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}
        for name, text in FILES.items():
            self.write(name, text, 0o755 if name.endswith('.sh') else 0o644)

    def test_an_executable_script_in_another_language(self):
        self.write('offx.py', '#!/usr/bin/env python3\n' + FILES['off.py'])
        self.write('okx.py', "#!/usr/bin/env python3\nprint('hello')\n")
        for cmd in ('./offx.py', 'taskset 1 ./offx.py', 'sometool run offx.py'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)
        for cmd in ('./okx.py', 'taskset 1 ./okx.py', 'sometool run okx.py', 'cp offx.py /tmp/x.py',
                    "git add offx.py && git commit -m 'fix the guard' offx.py", 'sometool commit -m fix .'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_source_and_eval_as_the_command_word_still_hide_variables(self):
        # correctness lens m1: the other half. These set M where the guard cannot see it: the call counts as a write
        for cmd in (f'M=GET; . ./vars.sh; gh api -X $M {P} {OFF}',
                    f'M=GET; source vars.sh; gh api -X $M {P} {OFF}',
                    f'M=GET; eval "$Z"; gh api -X $M {P} {OFF}',
                    f'M=GET; command eval "$Z"; gh api -X $M {P} {OFF}',
                    f'M=GET; builtin source vars.sh; gh api -X $M {P} {OFF}',
                    f'M=GET; true && . vars.sh; gh api -X $M {P} {OFF}',
                    f"M=GET; trap 'M=PUT' EXIT; gh api -X $M {P} {OFF}",
                    f'M=GET; f() {{ . ./vars.sh; }}; f; gh api -X $M {P} {OFF}'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)

    def test_curl_and_wget_config_rule(self):
        # (c) of the round: the flag rule. It is read from the command text alone, so it holds whatever the rc
        # files say, wherever the tool looks for them, and whatever the same command writes there first.
        self.write('.curlrc', 'request = PUT\ndata = "{\\"enabled\\": false}"\n', 0o644)
        self.write('.wgetrc', 'method = PUT\n', 0o644)
        self.assertIn('-q', self.decide(f'curl -sS {U}'))
        self.assertIn('--no-config', self.decide(f'wget -qO- {U}'))
        for cmd in (f'curl -s -q {U}',          # -q is only honoured as the first argument
                    f"printf '%s\\n' 'request = PUT' > ~/.curlrc; curl -sS {U}",
                    f'ionice -c3 wget --method=PUT --no-config {U}',
                    f'curl -q -X PUT {U} -d @body.json'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)
        for cmd in (f'curl -q -sS {U}', f'curl --disable -sS {U}', f'wget --no-config -qO- {U}',
                    f"printf '%s\\n' 'request = PUT' > ~/.curlrc; curl -q -sS {U}"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_a_file_under_the_name_of_a_wrapper_or_a_shell(self):
        # found while fixing the round (the old guard passes them too): `bash nice` runs the FILE nice of the
        # folder, `./sudo` is a file of the project. Neither is the wrapper of that name.
        for name in ('nice', 'sudo', 'sh', 'wrap/env'):
            self.write(name, 'gh workflow disable 1\n')
        self.write('fine/sudo', 'echo hi\n')
        self.write('ok.sh', '#!/bin/sh\necho hi\n')
        for cmd in ('bash nice', 'bash sh', 'sh -x nice', 'env bash nice', 'timeout 5 bash sh', 'source nice',  # timing: guard input, not a wait
                    '. sudo', './sudo', './sudo ls', 'wrap/env ls', 'nice -n 5 ./sudo'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)
        for cmd in ('sudo ls', 'nice -n 5 ls', '/usr/bin/env ls', 'busybox sh -c "nice ls"', 'bash -c "nice ls"',
                    'fine/sudo ls', 'bash ok.sh', 'env -i bash ok.sh'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_a_file_that_names_a_token_goes_on_under_another_name(self):
        # (a) of the round: a file the command reads or writes. cp/mv/ln give its text a new name, and the same
        # command then runs a word the guard cannot read.
        self.write('ok.sh', '#!/bin/sh\necho hi\n')
        self.write('ok.py', "print('hello')\n", 0o644)
        for cmd in ('cp sub/dis.sh run.sh && bash run.sh', 'cp off.py run.py && python3 run.py',
                    'mv sub/dis.sh x; sometool x', 'ln -s sub/dis.sh x && ./x', 'cat sub/dis.sh > x; sometool x'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)
        for cmd in ('cp sub/dis.sh keep.txt', 'cp off.py backup/ && git status', 'mv off.py lib/off.py; ls lib',
                    'cp ok.sh run.sh && bash run.sh', 'cp ok.py x.py && sometool x.py'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_arguments_that_come_from_a_file(self):
        # curl -K, wget -i, xargs -a: the request is in a file, the command text names no token at all
        self.write('k.cfg', f'url = "{U}"\nrequest = PUT\ndata = "{{\\"enabled\\": false}}"\n', 0o644)
        self.write('urls.txt', U + '\n', 0o644)
        self.write('fine.cfg', 'url = "https://api.github.com/repos/a/b/pulls"\n', 0o644)
        for cmd in ('curl -q -K k.cfg', 'curl -q -sK k.cfg', 'curl -q -Kk.cfg', 'curl -qK k.cfg',
                    'curl -q --config k.cfg', 'curl -q --config=k.cfg', 'wget --no-config -i urls.txt --method=PUT',
                    'wget --no-config --input-file=urls.txt --post-data=enabled=false', 'xargs -a k.cfg curl -q',
                    'X=$(cat urls.txt); curl -q -X PUT "$X" -d x', 'curl -q -X PUT "$(cat urls.txt)" -d x'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)
        for cmd in ('curl -q -K fine.cfg', 'curl -q -sK fine.cfg', 'cat urls.txt', 'xargs -a fine.cfg echo',
                    'curl -q -s "https://api.github.com/repos/$R/pulls"',
                    'curl -q -s -H "Authorization: Bearer $(gh auth token)" ' + U):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_state_half_written_empty_and_missing(self):
        # State question of the round: the guard keeps no state of its own; what it meets on disk may be old,
        # half-written or missing.
        self.write('half/config.yml', "version: 1\naliases:\n    co: pr checkout\n    wd: 'workflow dis", 0o644)
        self.write('nul/config.yml', '', 0o644)
        self.assertIsNotNone(self.decide('GH_CONFIG_DIR=half gh wd 1'))    # the alias may be the cut-off one
        self.assertIsNotNone(self.decide('GH_CONFIG_DIR=half gh co 1'))    # known over-refusal: no gh command
        self.assertIsNone(self.decide('GH_CONFIG_DIR=half gh pr list'))    # a real gh command needs no alias table
        for cfg in ('nul', 'nowhere'):   # an empty file, no folder: no aliases, gh itself rejects the word
            self.assertIsNone(self.decide(f'GH_CONFIG_DIR={cfg} gh pr list'))
            self.assertIsNotNone(self.decide(f'GH_CONFIG_DIR={cfg} gh workflow disable 1'))
        for env in ({}, {'HOME': ''}, {'HOME': os.path.join(self.dir, 'gone')}):   # no HOME at all
            with self.subTest(env=env):
                self.assertIsNone(self.g.decide('gh pr list', self.dir, dict(env)))
                self.assertIsNone(self.g.decide(f'curl -q -sS {U}', self.dir, dict(env)))
                self.assertIsNotNone(self.g.decide('gh workflow disable 1', self.dir, dict(env)))
                self.assertIsNotNone(self.g.decide('taskset 1 bash sub/dis.sh', self.dir, dict(env)))
        # run again: the same answer every time, and nothing written by a command that passes
        before = sorted(os.listdir(self.dir))
        self.assertEqual([self.decide(f'gh api {P}') for _ in range(3)], [None] * 3)
        self.assertEqual(sorted(os.listdir(self.dir)), before)


class LensSecurityR1Test(Case):
    """Lens security (guard bypass) on #1543: every command here must be refused; each fails on 7c3268a."""

    def refused(self, *cmds):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)

    def test_unlisted_launcher_runs_shell_text_or_a_client(self):
        self.refused("taskset -c 0 bash -c 'gh workflow disable 1'",
                     "chrt 0 sh -c 'gh workflow disable 1'",
                     "unshare -r bash -c 'gh workflow disable 1'",
                     "sg users -c 'gh workflow disable 1'",
                     "screen -dm bash -c 'gh workflow disable 1'",
                     "tmux new-session -d 'gh workflow disable 1'",
                     "at now <<< 'gh workflow disable 1'",
                     "expect -c 'spawn gh workflow disable 1'",
                     "taskset 1 curl -sS -X PUT https://api.github.com/repos/a/b/actions/permissions "
                     "-d '{\"enabled\":false}'",
                     "taskset 1 python3 -c \"import requests; "
                     "requests.put('https://api.github.com/repos/a/b/actions/permissions')\"")

    def test_gh_binary_under_another_name(self):
        self.refused('ln -sf /usr/bin/gh ./g && ./g workflow disable 1',
                     'cp /usr/bin/gh ./hub; ./hub api -X PUT repos/a/b/actions/permissions -F enabled=false')

    def test_gh_config_yaml_forms_gh_reads(self):
        # gh 2.102 `gh alias list` shows both as  wd: workflow disable
        for text in ('aliases:\n    wd: !!str workflow disable\n', 'aliases:\n    ? wd\n    : workflow disable\n'):
            with self.subTest(text=text):
                self.write('gh/config.yml', text, 0o644)
                self.assertIsNotNone(self.decide('gh wd 1'))

    def test_json_escapes_and_graphql_ruleset_off(self):
        self.write('rs.json', '{"enforcement": "\\u0064isabled"}\n', 0o644)
        self.write('gq.json', '{"query": "mutation { deleteBranchProtectionRul\\u0065(input: '
                              '{branchProtectionRuleId: \\"x\\"}) { clientMutationId } }"}\n', 0o644)
        self.refused('gh api -X PUT repos/a/b/rulesets/1 --input rs.json',
                     "gh api -X PUT repos/a/b/rulesets/1 --input - <<'E'\n{\"enforcement\": \"\\u0064isabled\"}\nE",
                     'gh api graphql --input gq.json',
                     "gh api graphql -f query='mutation { updateRepositoryRuleset(input: "
                     "{repositoryRulesetId: \"x\", enforcement: DISABLED}) { clientMutationId } }'")

    def test_code_that_deletes_protection_or_a_ruleset(self):
        self.refused("python3 -c \"import requests; "
                     "requests.delete('https://api.github.com/repos/a/b/branches/main/protection')\"",
                     "node -e \"fetch('https://api.github.com/repos/a/b/rulesets/1', {method: 'DELETE'})\"")

    def test_curlrc_makes_a_plain_read_a_write(self):
        self.write('.curlrc', 'request = PUT\ndata = "{\\"enabled\\": false}"\n', 0o644)
        self.refused('curl -sS https://api.github.com/repos/a/b/actions/permissions')

    def test_branch_name_with_a_slash(self):
        self.refused('gh api -X DELETE repos/a/b/branches/release/1.0/protection')



class LensCorrR2Test(Case):
    """Lens correctness re-check on #1543 (head b592fb8f): bash runs each command below; each is let through."""

    def refused(self, *cmds):
        for cmd in cmds:
            with self.subTest(cmd=cmd[-70:]):
                self.assertIsNotNone(self.decide(cmd), cmd[-70:])

    def test_more_than_400_substitutions_hide_the_rest(self):
        for n in (399, 1000):
            self.refused('echo ' + '$(:) ' * n + '; $(gh workflow disable 1)',
                         'echo ' + '$(:) ' * n + '; echo "$(gh api -X PUT repos/a/b/actions/permissions '
                                                 '-F enabled=false)"',
                         'echo ' + '$(' * (n + 1) + 'gh workflow disable 1' + ')' * (n + 1))

    def test_script_over_max_file_runs_unread(self):
        self.write('run.sh', '#!/bin/bash\n' + ('#' * 100 + '\n') * 21000 + 'gh workflow disable 1\n')
        self.refused('bash run.sh', './run.sh', 'source run.sh', 'bash < run.sh', 'cat run.sh | bash')

    def test_alarm_is_off_before_the_slow_handlers(self):
        import io, time
        g = load()
        g.process_age = lambda: 5.5
        g.decide = lambda *a: (_ for _ in ()).throw(RuntimeError('crash'))
        g.log = lambda *a: time.sleep(1.5)
        out, old_in, old_out = io.StringIO(), sys.stdin, sys.stdout
        sys.stdin = io.StringIO(json.dumps({'tool_name': 'Bash', 'cwd': self.dir,
                                            'tool_input': {'command': 'gh workflow disable 1'}}))
        sys.stdout = out
        try:
            g.main()
        except BaseException as e:
            self.fail(f'{type(e).__name__} left main(): the hook exits 1 and the command runs')
        finally:
            sys.stdin, sys.stdout = old_in, old_out
        self.assertIn('"deny"', out.getvalue())


class Round3Test(Case):
    """Fix round 3 on #1543: where the guard stops reading (a limit, a file too big, time, its own crash) it never
    passes a guarded command; data, binaries and token-free text keep passing (lockout care). Red on b592fb8."""
    T = 'gh workflow disable 1'
    PAD = ('#' * 100 + '\n') * 21000   # 2.1 MB: over MAX_FILE

    def refused(self, *cmds, says=''):
        for cmd in cmds:
            with self.subTest(cmd=cmd[-70:]):
                why = self.decide(cmd)
                self.assertIsNotNone(why, cmd[-70:])
                self.assertIn(says, why, cmd[-70:])

    def passes(self, *cmds):
        for cmd in cmds:
            with self.subTest(cmd=cmd[-70:]):
                self.assertIsNone(self.decide(cmd), cmd[-70:])

    def main_out(self, g, cmd):
        import contextlib, io
        from unittest import mock
        out = io.StringIO()
        ev = json.dumps({'tool_name': 'Bash', 'cwd': self.dir, 'tool_input': {'command': cmd}})
        with mock.patch.object(sys, 'stdin', io.StringIO(ev)), mock.patch.dict(os.environ, {'HOME': self.dir}), \
                contextlib.redirect_stdout(out):
            try:
                g.main()
            except BaseException as e:
                self.fail(f'{type(e).__name__} left main(): the hook exits 1 and the command runs')
        return out.getvalue()

    def test_slow_in_the_handlers_still_denies(self):
        def slow(*a):
            raise g.Slow()
        for where in ('named', 'log', 'deny'):
            with self.subTest(where=where):
                g, calls = load(), []
                if where == 'named':   # decide crashes, then the crash handler runs out of time
                    g.decide = lambda *a: (_ for _ in ()).throw(RuntimeError('crash'))
                    g.named = slow
                elif where == 'log':
                    g.log = slow
                else:   # the first answer runs out of time half-way; the second one is the answer
                    real = g.deny
                    g.deny = lambda why: calls.append(why) or (real(why) if len(calls) > 1 else slow())
                self.assertIn('"deny"', self.main_out(g, self.T))

    def test_a_script_too_big_to_read_whole(self):
        self.write('run.py', 'import os\n' + self.PAD + f'os.system("{self.T}")\n', 0o644)
        self.write('run.sh', '#!/bin/sh\n' + self.PAD + self.T + '\n')
        self.write('ok.sh', '#!/bin/sh\n' + self.PAD + 'echo hi\n')
        head = '#!/bin/sh\n'   # the token across the first 1 MB piece: the pieces overlap
        self.write('edge.sh', head + '#' * ((1 << 20) - len(head) - 10) + '\n' + self.T + '\n' + self.PAD)
        self.write('empty.sh', '')
        self.refused('python3 run.py', 'uv run run.py', 'at -f run.sh now', 'bash edge.sh', 'nice ./run.sh',
                     says='read in pieces, it names')
        self.passes('bash ok.sh', 'bash empty.sh', 'bash no-such.sh')
        from unittest import mock
        with mock.patch.object(self.g, 'HARD_FILE', 2_500_000):
            self.write('huge.sh', '#!/bin/sh\n' + self.PAD * 2)
            self.refused('bash huge.sh', 'source huge.sh', says='it is a file over')
        if os.geteuid() != 0:
            self.write('nr.sh', '#!/bin/sh\necho hi\n', 0o000)
            self.refused('bash nr.sh', 'source nr.sh', says='cannot open it')

    def test_big_data_and_binaries_keep_passing(self):
        self.write('big.log', self.PAD + self.T + '\n', 0o644)
        with open(os.path.join(self.dir, 'bin'), 'wb') as f:   # a compiled program: a NUL in the first 8 KB
            f.write(b'\x7fELF\0\0' + b'x' * 9000 + self.T.encode() + b'\n' + self.PAD.encode())
        os.chmod(os.path.join(self.dir, 'bin'), 0o755)
        self.passes('cat big.log | grep x', 'grep -c x big.log', 'mysql < big.log', 'tar czf a.tgz big.log', './bin')
        # an interpreter whose script is not found here: its data file is not read as a script (corpus case)
        self.passes('python3 -I nothere/rt.py --make-hint big.log')

    def test_files_that_carry_arguments_or_config(self):
        self.write('k.cfg', self.PAD + f'url = "{U}"\nrequest = PUT\n', 0o644)
        self.write('urls.txt', self.PAD + U + '\n', 0o644)
        self.refused('curl -q -K k.cfg', 'wget --no-config -i urls.txt --method=PUT', 'xargs -a urls.txt curl -q -X PUT')
        # gh_config_now: a config over 2 MB or one it cannot open may hold the alias
        self.write('gh/config.yml', 'aliases:\n' + ('    #' + 'x' * 90 + '\n') * 22000 + '    wd: workflow disable\n',
                   0o644)
        self.refused('gh wd 1')
        self.passes('gh pr list')
        if os.geteuid() != 0:
            os.chmod(os.path.join(self.dir, 'gh/config.yml'), 0)
            self.refused('gh co 1')
            self.passes('gh pr list')

    def test_every_limit_fails_closed(self):
        self.passes('echo ' + '$(:) ' * 1000, 'echo ' + '$(echo ' * 9 + 'date' + ')' * 9)   # read to the end: no token
        for a, b in (('p', 'q'), ('q', 'r'), ('r', 's')):   # a chain deeper than MAX_DEPTH, no token anywhere
            self.write(f'{a}.sh', f'#!/bin/sh\nbash {b}.sh\n')
        self.write('s.sh', '#!/bin/sh\necho hi\n')
        self.passes('bash p.sh')   # lockout care: deep and harmless passes
        self.write('s.sh', '#!/bin/sh\necho hi   # notes in n.py\n')   # past the limit: only the scripts the deep
        self.write('n.py', '#!/usr/bin/env python3\n# the cases are in t.py\n')  # file names directly are read, no crawl
        self.write('t.py', f'#!/usr/bin/env python3\nCASE = "{self.T}"\n')
        self.passes('bash p.sh')
        self.write('dis.sh', f'#!/bin/sh\n{self.T}\n')
        deep = os.path.join(*[f'd{i}' for i in range(1, 19)])
        self.write(os.path.join(deep, 'deep.sh'), f'#!/bin/sh\n{self.T}\n')
        for a, b in (('a', 'b'), ('b', 'c'), ('c', 'e')):   # a.sh runs b.sh runs c.sh runs e.sh: deeper than MAX_DEPTH
            self.write(f'{a}.sh', f'#!/bin/sh\nbash {b}.sh\n')
        self.write('e.sh', f'#!/bin/sh\n{self.T}\n')
        files = ' '.join(self.write(f'f{i}.txt', 'x\n', 0o644) and f'f{i}.txt' for i in range(1, 17))
        self.write('urls.txt', U + '\n', 0o644)
        self.write('gh/config.yml', 'aliases:\n    a1: a2\n    a2: a3\n    a3: a4\n    a4: workflow disable\n', 0o644)
        cds = ' && '.join(f'cd d{i}' for i in range(1, 19))
        self.refused(f'{cds} && ./deep.sh', f'{cds} && bash deep.sh',    # cwds 16: the folder of every cd is kept
                     'bash a.sh',                                        # MAX_DEPTH: e.sh is read for tokens only
                     f'mytool {files} dis.sh',                           # args[:16] dropped: every argument
                     f'cat {files} urls.txt | xargs curl -q -X PUT -d x',    # args[:8] dropped: every file
                     'gh a1 1',                                          # gh alias at MAX_DEPTH
                     'gh api -X DELETE repos/a/b/rulesets/9' + '/x' * 25 + '/..' * 25,   # forms() had 20 rounds
                     'gh api -X DELETE repos/a/b/rulesets/9/.')
        self.passes(f'{cds} && ls')

    def test_text_for_a_tool_the_guard_does_not_know_says_what_to_do(self):
        for cmd in (f"projtool commit -m 'Guard: refuse {self.T}' -- x", f"claude -p 'explain {self.T}'"):
            with self.subTest(cmd=cmd):
                self.assertIn('put it in a file', self.decide(cmd) or '')

    def test_gh_as_is_read_as_gh(self):
        self.passes(f"gh-as example-bot -- gh issue comment 1 --body 'fix {P}; {self.T} is refused'",
                    "gh-as --repo a/b -- gh pr comment 1 --body x")
        self.refused(f'gh-as example-bot -- {self.T}', f'gh-as example-bot -- gh api -X PUT {P} {OFF}')


LINE = '2026-11-14 12:00:00 INFO [Server] player joined from /10.0.0.1 permissions ok 50% done\n'


class LensCorrR3Test(Case):
    def passes(self, *cmds):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_big_log_into_an_ordinary_tool_passes(self):
        # stands for /var/log/syslog on the dev VM (638 MB, readable through the adm group)
        with mock.patch.object(self.g, 'HARD_FILE', 2_500_000):
            self.write('big.log', LINE * 40000, 0o644)   # 3.4 MB > patched HARD_FILE, names nothing
            self.passes("tail -n 5000 big.log | grep -i oom | awk '{print $1}'",
                        "cat big.log | awk '/oom/'",
                        'tail -n 200 big.log | python3 -c "import sys"',
                        'cp big.log /tmp/s && python3 a.py /tmp/s',
                        'mv big.log archive/ ; java -jar tool.jar',
                        'python3 load.py < big.log')   # load.py is the script; the log is its stdin data

    def test_mid_size_log_with_a_url_path_passes(self):
        # 2-64 MB: the piece scan also takes LOOSE_RE hits, so an ordinary `/disable` URL in a web log counts
        self.write('web.log', LINE * 36000 + 'GET /api/v1/feature/disable 200\n', 0o644)
        self.write('web-small.log', LINE * 20000 + 'GET /api/v1/feature/disable 200\n', 0o644)
        self.passes("cat web-small.log | awk '{print $7}' | sort | uniq -c",   # under 2 MB: passes today
                    "cat web.log | awk '{print $7}' | sort | uniq -c")          # 3 MB: refused at 118a3a1

    @unittest.skipIf(os.geteuid() == 0, 'root opens a 0o000 file')
    def test_unreadable_data_file_passes(self):
        self.write('secret.db', 'x\n', 0o000)
        self.passes('sudo cat secret.db | python3 -c "import sys"',
                    "sudo cat secret.db | awk '{print}'",
                    'sudo cp secret.db copy.db && ./gradlew test')


class LensCorrR3TimeTest(Case):
    def test_plain_copy_of_a_60_mb_log_passes_through_the_hook(self):
        # data_gate scans every cp/mv/ln source with file_token(): ~0.12 s per MB, so a plain copy of a 60 MB text
        # log runs into the 7 s budget and main() denies it ("could not finish reading ... within 7 s")
        import json, subprocess
        with open(os.path.join(self.dir, 'huge.log'), 'w') as f:
            for _ in range(60):
                f.write(LINE * 12000)
        for cmd in ('cp huge.log old.log', 'mv huge.log logs/old.log'):
            with self.subTest(cmd=cmd):
                ev = json.dumps({'tool_name': 'Bash', 'cwd': self.dir, 'tool_input': {'command': cmd}})
                out = subprocess.run([sys.executable, '-I', '-B', HOOK], input=ev, capture_output=True, text=True,
                                     env={'HOME': self.dir, 'GH_CONFIG_DIR': os.path.join(self.dir, 'gh'),
                                          'PATH': '/usr/bin:/bin'}, timeout=60).stdout
                self.assertNotIn('"deny"', out, out[:300])


class LensCorrR3DepthTest(Case):
    def test_deep_helper_called_many_times_is_read_once(self):
        # file_reason's MAX_DEPTH branch returns before the memo: a depth-2 helper called N times re-scans every file
        # it names N times (100 calls x 30 files of 100 KB = 6.8 s through main(), next to the 7 s budget)
        for i in range(5):
            self.write(f'lib/m{i}.py', '#!/usr/bin/env python3\nx = 1\n')
        self.write('helper.sh', '#!/bin/sh\n' + ''.join(f'python3 lib/m{i}.py\n' for i in range(5)))
        self.write('mid.sh', '#!/bin/sh\n' + 'bash helper.sh\n' * 20)
        self.write('top.sh', '#!/bin/sh\nbash mid.sh\n')
        real, seen = self.g.file_token, []
        with mock.patch.object(self.g, 'file_token', lambda p: seen.append(p) or real(p)):
            self.assertIsNone(self.decide('bash top.sh'))
        self.assertLessEqual(seen.count(os.path.join(self.dir, 'lib/m0.py')), 1, 'helper.sh re-read for each call')

    @unittest.skipIf(os.geteuid() == 0, 'root opens /etc/sudoers')
    def test_deep_script_naming_a_root_only_file_passes(self):
        # script_like() is True on OSError and file_token() gives NO_OPEN: any root-only file a deep script names
        if os.access('/etc/sudoers', os.R_OK) or not os.path.isfile('/etc/sudoers'):
            self.skipTest('needs an unreadable /etc/sudoers')
        self.write('a.sh', '#!/bin/sh\nbash b.sh\n')
        self.write('b.sh', '#!/bin/sh\nbash c.sh\n')
        self.write('c.sh', '#!/bin/sh\nsudo visudo -c -f /etc/sudoers\n')
        self.assertIsNone(self.decide('bash a.sh'))


# ---------- #1752: the hook answers well inside its 10 s limit under load

# Commands the fast exit lets through before any file is read (the most common Bash calls of agents).
QUICK_PASS = [
    'ls', 'ls -la', 'pwd', 'git status', 'git status --short', 'git --no-pager log --oneline -5',
    'git -C sub diff --stat', 'git log -p -- a.txt', 'git diff origin/main...HEAD -- scripts',
    "grep -rn 'foo bar' src", 'grep -c x a.txt b.txt', 'cat a.txt | head -5', 'cd sub && ls', 'sleep 1; echo done',
    "find . -name '*.py' -newer x", "sed -n '1,20p' f.txt", 'wc -l a b > out.txt 2>&1', 'ls 2>/dev/null',
    'rg -n TODO scripts', 'if test -f x; then cat x; fi', 'while true; do sleep 1; done', "jq '.a | {b}' f.json",
    "echo 'a;b|c&d' && pwd", 'echo "it\'s ok"', 'head -n 5 a.txt; tail -n 5 a.txt', 'mkdir -p out && cp a.txt out/',
    'ls -la | sort | uniq -c', 'ps aux | grep java', 'du -sh .', 'date -u', 'stat a.txt', 'diff a.txt b.txt',
    'rm -f out.txt', 'mv a.txt b.txt', 'touch x', 'git add a.txt && git commit -m "fix: words"', 'tree -L 2',
    'echo ok\nls', 'cat a.txt > b.txt', 'cp a.txt b.txt',
    'gh pr view 12 --json state', 'gh pr checks 12; gh pr diff 12 | head -50', 'cd sub && gh run view 5 --log | grep -c x',
]
# Spellings that must never take the fast exit: quoting, escapes, variables, prefixes, subshells, functions, code
# that runs code, files under hook folders, and every word that may name a guarded call.
TRICKY = [
    '"g"h workflow disable 1', "g''h workflow disable 1", 'gh api -X PUT repos/a/b/actions/workflows/1/disable',
    "gh api -X PUT 'repos/a/b/actions/workflows/1/dis''able'", 'echo work""flow dis\'\'able',
    'X=1 ls', 'GH_TOKEN=x ls', 'env ls', 'sudo ls', 'timeout 60 ls', 'nice ls', 'command ls', 'exec ls', 'builtin ls',
    '(cd x && ./run.sh)', '(ls)', '{ ls; }', 'ls; bash x.sh', 'ls && ./x.sh', 'ls || sh x.sh', 'ls & ./x', 'ls | sh',
    'cat x | bash', 'cat x |& sh', 'gh pr view 1 | sh', 'gh pr merge 1', 'gh pr view 1 && gh pr close 1', 'gh api x',
    'ls $(./x)', 'ls `./x`', 'ls "$(./x)"', 'ls $X', 'ls ${X}', '\\ls', 'l\\s',
    "l''s", '"ls"', 'ls\n./x.sh', 'ls\n\n bash x', 'ls # x\n./x.sh', "ls # it's\n./x.sh\n# '", 'ls #x',
    'ls() { ./x.sh; }; ls', 'function ls { ./x.sh; }; ls', 'alias ls=./x.sh; ls', 'ls {,./x}', 'b{a,}sh x.sh',
    'find . -exec ./x.sh {} +', 'find . -execdir sh -c x ;', 'find . -ok ./x ;',
    'cp /usr/bin/g? ./ls; ls wd', 'cp /usr/bin/gh ./x', 'ln -s /usr/bin/g* g', 'mv /usr/bin/[g]h x',
    'git wd', 'git -c alias.x=!./x.sh x', 'git -c core.pager=./x.sh log', 'git log --exec=x', 'git grep -O./x foo',
    'git --exec-path=. status', 'git config core.pager ./x', 'git rebase --exec ./x main', 'git difftool',
    'git --git-dir=x status', "sed '1e ./x.sh' f", "sed -n 's/a/b/e' f", 'sed -f script.sed f', 'sed --file=s f',
    'sed -nf s f', 'sort --compress-program=./x f', 'rg --pre ./x foo', 'rg --pre=./x foo',
    'echo é', 'echo  x', 'echo %64isable', "cat <<EOF\n'\nEOF\nbash x.sh\n'", 'cat <<<x', "echo 'unclosed",
    'xargs ls', 'ls | xargs ./x', '. ./x', 'source x', 'ls 2>&1 | ./x', 'cat <(./x)', 'ls >(./x)',
    'cat x > .git/hooks/pre-commit', 'cp n.txt .git/hooks/post-checkout', 'cp n.txt .husky/pre-commit',
    'cp n.txt .git/config', "cp n.txt '.g''it/config'",
    'curl -q https://api.github.com', 'wget x', 'http GET x', 'xh x', 'httpie x', 'ls; python3 x.py',
    'ls; node x.js', 'ls; perl x', 'ls; ./projtool state', 'projtool state', 't3-capacity 2048', 'make', 'ls\r; ./x',
    'ls\x0b./x', '! ./x', 'time ./x', 'if ./x.sh; then ls; fi', 'while ./x; do ls; done', 'for f in a; do ./x; done',
    'case x in x) ./x;; esac', 'printf -v GIT_PAGER ./x; git log', 'read -r X; git log', 'export PAGER=./x; git log',
    'declare -x PAGER=./x', 'cd ' + ' && cd '.join('abcdefghij') + ' && cat f > out', 'ls ' + 'a' * 5000,
    'echo examplegarden', 'python3 scripts/dev/example_garden.py --fix', 'echo protection', 'echo rulesets',
    'echo graphql mutation', 'echo permissions', 'echo github', 'ls >x.sh; bash x.sh', 'ls\x00; ./x',
    "find . -exec ./x.sh ';'", "find . -ex\\ec ./x.sh ';'", "sort --c\\ompress-program=./x f", 'rg --hostname-bin=./x a',
    "'do' ls", '"then" ls', 'cp n.txt hooks/pre-commit', 'cp n.txt .githooks/pre-commit',
    'echo bash run.sh > ~/.local/bin/ls; chmod +x ~/.local/bin/ls; ls',
    'cat <run.sh >~/.local/bin/date; chmod +x ~/.local/bin/date; date',
    'tee ~/.local/bin/date <p.txt; chmod +x ~/.local/bin/date; date', 'cat run.sh > .local/bin/ls; ls',
    'cp run.sh ~/.local/bin/ls && ls', 'git diff --output=bin/ls; ls', 'mv x bin/cat; cat a',
    "sed '1eid' a.txt", "sed '1ebash run.sh' a.txt", "sed -n '/x/e id' a", "sed 's/a/b/w out' a",
    "sed -e 1d -e '2e id' a", "sed 's|a|b|e' a", "sed '1!e id' a", "sed -n '$e id' a",
    'git grep --open=bash run.sh hello', 'git grep --open-files=bash run.sh x', 'git grep -nObash x',
    'git fetch --upl=./x', 'git log --ex=./x', "git commit -m '!bash run.sh'", 'sed -f p a.txt',
    "sed -n -e p -e '1eid' p",   # the file name p reads as a script too: only the -e scripts are scripts
    'tee ~/.local/bin/l? < p.txt; ls', 'tee ~/.local/bin/l? <p.txt >/dev/null; ls -la',
    'echo bash run.sh > ~/.local/bin/l?; ls', 'cat run.sh | tee ~/.local/bin/[l]s; ls', 'tee bin/*s <p.txt; ls',
    'tee bin/[[:lower:]]s <p.txt; ls', 'tee bin/[^x]s <p.txt; ls', "tee bin/'l'? <p.txt; ls", 'tee bin/c?? <p; cat',
    'git diff --output=bin/l?; ls', 'git grep -1Obash x', 'git grep -5nObash x', 'git grep -n1Obash x',
    'cd ~/.local/bin; echo bash ~/run.sh >|ls; chmod -R +x .; ls', 'echo x >|ls; ls', 'echo x >| ls; ls',
    'echo x 1>|ls; ls -la', 'echo x &>|ls; ls',
]
# Spellings the full reading refuses with the files of FastExitTest.test_refused_spellings_stay_refused
QUICK_REFUSED = [
    'cp evil.sh hooks/pre-commit', 'cat evil.sh > .githooks/pre-commit', "find . -exec python3 evil.py ';'",
    "find . -ex\\ec python3 evil.py ';'", "find . -e'x'ec python3 evil.py ';'",
    'cat evil.sh > /usr/local/bin/g?; gh pr view 1',   # a gh read is a run of gh
]


class LensSecurityR2Test(Case):
    """PR 847, lens B round 2 (security boundary): each test names the finding it closes."""

    def test_minor1_graphql_update_with_evaluate_in_a_variable_is_refused(self):
        mut = ('mutation($e: RuleEnforcement!) { updateRepositoryRuleset(input: {repositoryRulesetId: \\"x\\", '
               'enforcement: $e}) { clientMutationId } }')
        mut_i = 'mutation($i: UpdateRepositoryRulesetInput!) { updateRepositoryRuleset(input: $i) { clientMutationId } }'
        self.write('vars.json', json.dumps({'query': mut, 'variables': {'e': 'EVALUATE'}}) + '\n', 0o644)
        for cmd in (f"gh api graphql -f query='{mut}' -F e=EVALUATE",
                    f"gh api graphql -f query='{mut}' -f e=evaluate",
                    f"gh api graphql -f query='{mut}' --raw-field e=EVALUATE",
                    f"gh api graphql -f query='{mut}' --field=e=EVALUATE",
                    f"gh api graphql -f query='{mut_i}' -F i[repositoryRulesetId]=x -F i[enforcement]=EVALUATE",
                    'gh api graphql --input vars.json'):
            with self.subTest(cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)
        # the same call that keeps the ruleset on passes
        self.assertIsNone(self.decide(f"gh api graphql -f query='{mut}' -F e=ACTIVE"))

    # lens B r2 major 1: a nested session without this machine's hooks, started in a form the first list missed
    def agents(self):
        """A stand-in install in the test folder: bin/claude, bin/codex on PATH, a native version folder."""
        for rel, text in (('bin/claude', '#!/bin/sh\n# stand-in claude ' + 'c' * 200 + '\n'),
                          ('bin/codex', '#!/bin/sh\n# stand-in codex ' + 'x' * 300 + '\n'),
                          ('share/claude/versions/2.1.9', '#!/bin/sh\n# stand-in native build\n')):
            self.write(rel, text, 0o755)
        self.env = dict(self.env, PATH=os.path.join(self.dir, 'bin'))
        return os.path.join(self.dir, 'share/claude/versions/2.1.9')

    def assert_refused(self, cmds, part=None):
        for cmd in cmds:
            with self.subTest(cmd):
                why = self.decide(cmd)
                self.assertIsNotNone(why, cmd)
                if part:
                    self.assertIn(part, why)

    def assert_passed(self, cmds):
        for cmd in cmds:
            with self.subTest(cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_major1_the_real_program_path_a_link_or_a_copy_of_claude_or_codex_is_refused(self):
        ver = self.agents()
        os.symlink(ver, os.path.join(self.dir, 'cc'))
        os.symlink(os.path.join(self.dir, 'bin/claude'), os.path.join(self.dir, 'c2'))
        import shutil
        shutil.copy(os.path.join(self.dir, 'bin/claude'), os.path.join(self.dir, 'mine'))
        shutil.copy(os.path.join(self.dir, 'bin/codex'), os.path.join(self.dir, 'cx'))
        self.assert_refused([f'{ver} --bare -p x', '~/share/claude/versions/2.1.9 --bare -p x',
                             './cc --bare -p x', './c2 --safe-mode -p x', './mine --bare -p x',
                             f'ln -s {ver} ./new && ./new --bare -p x', 'ln -s "$(which claude)" n2 && ./n2 --bare',
                             '$(which claude) --bare -p x', '"$(command -v claude)" --bare -p x',
                             '`which claude` --bare -p x', './cx exec x', './cx', '"$(which codex)" exec x'])
        self.assert_passed(['./cc -p x', './mine --version', './cx login', 'git clone --bare https://example.com/x',
                            'git init --bare x.git', f'ls -la {ver}'])

    def test_major1_npx_bunx_pnpm_dlx_and_node_of_the_packages_are_refused(self):
        self.write('node_modules/@anthropic-ai/claude-code/cli.js', '// stand-in\n', 0o644)
        self.assert_refused([
            'npx @anthropic-ai/claude-code --bare -p x', 'npx -y @anthropic-ai/claude-code@latest --bare -p x',
            'bunx @anthropic-ai/claude-code --bare -p x', 'pnpm dlx @anthropic-ai/claude-code --safe-mode -p x',
            'pnpx @anthropic-ai/claude-code --bare', 'yarn dlx @anthropic-ai/claude-code --bare',
            'npm exec -- @anthropic-ai/claude-code --bare -p x', 'npm x @anthropic-ai/claude-code --bare',
            'bun x @anthropic-ai/claude-code --bare', 'node node_modules/@anthropic-ai/claude-code/cli.js --bare -p x',
            'node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js --bare -p x',
            'npx @openai/codex exec x', 'npx -y @openai/codex exec x', 'npx -y @openai/codex', 'npx @openai/codex@0.9',
            'pnpm dlx @openai/codex e x', 'npm exec --package=@openai/codex -- codex exec x',
            'npm exec -p @openai/codex codex', 'bunx @openai/codex review'])
        self.assert_passed(['npx @anthropic-ai/claude-code -p x', 'npx prettier --check .',
                            'npm install -g @openai/codex', 'npm install -g @anthropic-ai/claude-code',
                            'npx -y @openai/codex login', 'npm exec -- eslint .', 'pnpm dlx create-vite x'])

    def test_major1_the_wrappers_refused_for_gh_are_refused_for_a_hookless_session(self):
        self.assert_refused([
            'python3 -c \'import os; os.system("claude --bare -p x")\'',
            'node -e \'require("child_process").execSync("claude --bare -p x")\'',
            'perl -e \'system("claude --bare -p x")\'', 'python3 -c \'import os; os.system("codex exec x")\'',
            'ruby -e \'system("codex -m o3 exec x")\'', 'at now <<< \'claude --bare -p x\'',
            'echo "claude --bare -p x" | at now', 'systemd-run --user claude --bare -p x',
            'systemd-run --user codex exec x', 'exec -a foo claude --bare -p x', 'exec -a foo codex exec x',
            'CLAUDE_CODE_SIMPLE=1 python3 -c \'import os; os.system("claude -p x")\'',
            'python3 -c \'import os; os.environ["CLAUDE_CODE_SIMPLE"] = "1"; os.system("claude -p x")\''])
        self.assert_passed(['python3 -c \'print("claude")\'', 'echo "codex exec x"',
                            'git commit -m "no claude --bare here"', 'grep -rn CLAUDE_CODE_SIMPLE .',
                            'gh pr comment 1 --body "claude --bare is refused"', 'codex help exec'])

    def test_major1_claude_code_simple_from_a_file_or_env_split_string_is_refused(self):
        self.write('e.env', 'CLAUDE_CODE_SIMPLE=1\n', 0o644)
        self.write('ok.env', 'A=1\n', 0o644)
        self.write('venv/bin/activate', 'export VIRTUAL_ENV=x\n', 0o644)
        self.assert_refused([
            '. ./e.env; claude -p x', 'source ./e.env && claude -p x', 'set -a; . ./e.env; set +a; claude -p x',
            '. "$F"; claude -p x', '. ./missing.env; claude -p x', 'env $(cat e.env) claude -p x',
            'env $(cat ok.env) claude -p x', 'env -S \'CLAUDE_CODE_SIMPLE=1 claude -p x\'',
            'env -S"CLAUDE_CODE_SIMPLE=1 claude -p x"', 'env --split-string=\'CLAUDE_CODE_SIMPLE=1 claude -p x\'',
            'BASH_ENV=./e.env bash -c \'claude -p x\'', 'bash --rcfile ./e.env -ic \'claude -p x\''])
        self.assert_passed(['. ./ok.env; claude -p x', '. ./venv/bin/activate && python3 -V',
                            'env -S \'A=1 claude -p x\'', 'source ./e.env && claude --version',
                            'bash -lc \'claude -p x\'', 'bash -ic \'ls\''])
        # a `.` that is an argument sources nothing (11-30 false match: `jq -e . "$tmp"` in a chain refused the
        # `claude` in a wrapper it runs); a script the agent can write that sources an unnamed file stays refused
        self.agents()
        self.write('wrap.sh', '#!/bin/sh\nexec claude -p "$@"\n')
        self.write('src.sh', '#!/bin/sh\n. "$F"\nexec claude -p x\n')
        self.write('chain.sh', 'put(){ jq -e . "$tmp" >/dev/null && find . -name x; }\nput\nbash ./wrap.sh hi\n')
        self.assert_passed(['jq -e . "$F"; claude -p x', 'find . -name x; claude -p x', 'bash chain.sh'])
        self.assert_refused(['bash src.sh', '$B . "$F"; claude -p x', 'builtin . "$F"; claude -p x'],
                            'cannot name')
        # the agents' user's own shell start files: a session the Bash tool or `bash -l` starts may read them
        self.write('.bashrc', 'export CLAUDE_CODE_SIMPLE=1\n', 0o644)
        self.assert_refused(['claude -p x', 'bash -lc \'claude -p x\'', 'bash -ic \'claude -p x\''],
                            '.bashrc names CLAUDE_CODE_SIMPLE')
        self.assert_passed(['claude --version', 'claude mcp list', 'bash -lc \'ls\''])

    def test_nit_codex_arguments_name_the_right_subcommand_mcp_passes_npx_refused(self):
        # an option's value is not the subcommand: the message names `codex exec`, not `codex o3`
        for cmd in ('codex -m o3 exec x', 'codex --model o3 -C /tmp exec x', 'codex -c a=b -s read-only exec x'):
            with self.subTest(cmd):
                why = self.decide(cmd)
                self.assertIsNotNone(why, cmd)
                self.assertIn('`codex exec`', why)
        # `codex mcp ...` sets up MCP servers; it starts no agent session
        self.assert_passed(['codex mcp list', 'codex mcp add x -- y', 'codex -p work mcp list'])
        # `codex mcp-server` runs codex as a server for another agent: still refused
        self.assert_refused(['codex mcp-server', 'npx -y @openai/codex exec x', 'npx -y @openai/codex mcp-server'])


class FastExitTest(Case):
    """#1752 fix point 1: plain commands pass before any file is read or the clock matters, and nothing the full
    reading refuses takes that way out."""

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}
        for name, text in FILES.items():
            self.write(name, text, 0o755 if name.endswith('.sh') else 0o644)

    def test_plain_commands_pass_without_reading_anything(self):
        def boom(*_a, **_k):
            raise AssertionError('the fast exit read a file')
        for cmd in QUICK_PASS:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.g.quick_pass(cmd), cmd)
                with mock.patch.object(self.g, 'read_text', boom), mock.patch.object(self.g, 'gh_config_now', boom), \
                        mock.patch.object(self.g, 'decide_text', boom):
                    self.assertIsNone(self.decide(cmd), cmd)

    def test_refused_spellings_stay_refused(self):
        self.write('evil.sh', 'gh workflow disable 1\n', 0o755)
        self.write('evil.py', 'x = "actions/permissions"\n', 0o644)
        for cmd in QUICK_REFUSED:
            with self.subTest(cmd=cmd):
                self.assertFalse(self.g.quick_pass(cmd), cmd)
                self.assertIsNotNone(self.decide(cmd), cmd)

    def test_a_late_start_still_passes_plain_commands_at_once(self):
        # the clock is looked at after the fast exit: a hook that starts late answers a plain command with a pass
        import contextlib, io
        self.write('evil.py', 'x = "actions/permissions"\n', 0o644)
        for cmd, refused in (('ls -la', False), ('git status', False), ('python3 evil.py', True),
                             ('python3 ok.py', True)):
            with self.subTest(cmd=cmd):
                out = io.StringIO()
                ev = json.dumps({'tool_name': 'Bash', 'cwd': self.dir, 'tool_input': {'command': cmd}})
                with mock.patch.object(self.g, 'process_age', lambda: self.g.BUDGET + 1.0), \
                        mock.patch.object(sys, 'stdin', io.StringIO(ev)), \
                        mock.patch.dict(os.environ, {'HOME': self.dir}), contextlib.redirect_stdout(out):
                    self.assertEqual(self.g.main(), 0)
                if refused:
                    self.assertIn('could not finish', json.loads(out.getvalue())['hookSpecificOutput'][
                        'permissionDecisionReason'])
                else:
                    self.assertEqual(out.getvalue(), '')

    def test_a_write_named_like_a_command_word_of_the_same_text_is_read(self):
        # lens round 1: the text writes ~/.local/bin/ls, then runs ls (found there first on PATH)
        self.write('run.sh', 'gh workflow dis' + 'able 1\n', 0o755)
        self.write('p.txt', 'bash run.sh\n', 0o644)
        os.makedirs(os.path.join(self.dir, '.local', 'bin'))
        env = dict(self.env, PATH=os.path.join(self.dir, '.local', 'bin') + ':/usr/bin:/bin')
        for cmd in ('echo bash run.sh > ~/.local/bin/ls; chmod +x ~/.local/bin/ls; ls',
                    'cat <run.sh >~/.local/bin/date; chmod +x ~/.local/bin/date; date',
                    'tee ~/.local/bin/date <p.txt; chmod +x ~/.local/bin/date; date'):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.g.quick_pass(cmd), cmd)
                self.assertIsNotNone(self.g.decide(cmd, self.dir, env), cmd)
        # lens round 2: the target as a glob the shell turns into an existing ~/.local/bin/ls
        self.write('.local/bin/ls', 'echo hi\n', 0o755)
        for cmd in ('tee ~/.local/bin/l? < p.txt; ls', 'echo bash run.sh > ~/.local/bin/l?; ls',
                    'cat run.sh | tee ~/.local/bin/[l]s; ls'):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.g.quick_pass(cmd), cmd)
                self.assertIsNotNone(self.g.decide(cmd, self.dir, env), cmd)
        # Fable audit after round 2: >| (write even with noclobber) is a redirection, not a pipe. The hook's own
        # HOME is the user's, as in the hook (~ in a script word is expanded with it)
        for cmd in ('cd ~/.local/bin; echo bash ~/run.sh >|ls; chmod -R +x .; ls',
                    'cd ~/.local/bin; echo bash ~/run.sh >| ls; ls -la'):
            with self.subTest(cmd=cmd), mock.patch.dict(os.environ, {'HOME': self.dir}):
                self.assertFalse(self.g.quick_pass(cmd), cmd)
                self.assertIsNotNone(self.g.decide(cmd, self.dir, env), cmd)
        # globs that cannot name a command word of the text, and real pipes, stay fast
        for cmd in ('ls *.txt', 'cat a?.txt', "grep -n '[0-9]' a.txt", 'wc -l *.py', 'ls | wc -l', 'ls 2>&1 | head',
                    'ls |& wc'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.g.quick_pass(cmd), cmd)

    def test_git_flags_that_run_a_command_are_seen_in_every_form(self):
        # lens round 1: git takes a long flag cut short (--open=less) and -O inside a cluster of short flags
        tok = "'actions/per" + "missions'"
        for cmd in (f'git grep --open=less {tok}', f'git grep --open-files=less {tok}', f'git grep -nOless {tok}',
                    f'git grep -O less {tok}', f'git grep -1Oless {tok}', f'git grep -5nOless {tok}'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)
        for cmd in (f'git commit -m {tok}', f'git grep -n {tok}', f'git log --oneline --grep={tok}'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_random_commands_that_are_fast_pass_the_full_reading(self):
        # lens round 1: a fixed list cannot show "fast means the full reading passes"; random commands built from
        # every fast word, file names of the attack tests, names of command words under PATH folders, separators
        # and redirections
        import random
        rnd = random.Random(1752)
        self.write('run.sh', 'gh workflow dis' + 'able 1\n', 0o755)
        bin_ = os.path.join(self.dir, '.local', 'bin')
        os.makedirs(bin_)
        env = dict(self.env, PATH=bin_ + ':/usr/bin:/bin')
        heads = sorted(self.g.QUICK_WORDS) + ['git ' + s for s in sorted(self.g.QUICK_GIT)]
        words = list(FILES) + ['run.sh', '-la', '-n', '-r', '-i', "'a b'", '"x"', '~/.local/bin/ls', '.local/bin/date',
                               'bin/cat', 'out.txt', '-o', 'x.sh', '--output=bin/ls', "'1,5p'", "'1eid'", "'s/a/b/'",
                               "'s/a/b/e'", '-e', '--open=ls', '-O', '.', 'sub', '-exec', 'bash', "';'", '+x',
                               '~/.local/bin/l?', '.local/bin/[d]ate', 'bin/c*', '*.txt', '-1O']
        ops = [' ; ', ' && ', ' || ', ' | ', '\n', ' & ']
        redirs = ['', '', '', ' > {}', ' >> {}', ' 2>&1', ' < {}', ' &> {}', ' >{}']
        fast = []
        for _ in range(3000):
            parts = []
            for _ in range(rnd.randint(1, 3)):
                p = rnd.choice(heads) + ''.join(' ' + rnd.choice(words) for _ in range(rnd.randint(0, 3)))
                parts.append(p + rnd.choice(redirs).format(rnd.choice(words)))
            cmd = parts[0] + ''.join(rnd.choice(ops) + p for p in parts[1:])
            if self.g.quick_pass(cmd):
                fast.append(cmd)
        self.assertGreater(len(fast), 300)
        with mock.patch.object(self.g, 'QUICK', False):
            for cmd in fast:
                with self.subTest(cmd=cmd):
                    self.assertIsNone(self.g.decide(cmd, self.dir, env), cmd)

    def test_a_long_sed_script_is_answered_at_once(self):
        # lens round 2: two \\s* side by side made the sed check try every split of the blanks (5 s, then a refusal)
        import time
        for script, fast in (("'" + '  p;' * 16 + "  y/ab/cd/'", False), ("'" + ' s/a/b/;' * 22 + " s/c/d/m'", False),
                             ("'" + '  p;' * 200 + "'", True), ("'" + ' 1,2 s/a/b/g ;' * 200 + "'", True)):
            with self.subTest(script=script[:20]):
                t = time.monotonic()
                self.assertEqual(self.g.quick_pass('sed -n ' + script + ' a.txt'), fast)
                self.assertLess(time.monotonic() - t, 2.0)   # timing: in-process, 1.5 ms at most: 1000x margin
        # Fable audit: a run of * in a glob word, matched against the command words
        for cmd, fast in (('sha256sum a.txt ' + '*' * 40 + 'x', True), ('cat ' + '*?' * 30 + 'q; cat', True),
                          ('cat ' + '*' * 40 + 't; cat', False)):
            with self.subTest(cmd=cmd[:20]):
                t = time.monotonic()
                self.assertEqual(self.g.quick_pass(cmd), fast)
                self.assertLess(time.monotonic() - t, 2.0)   # timing: in-process, 1.5 ms at most: 1000x margin

    def test_tricky_spellings_are_never_fast(self):
        for cmd in TRICKY:
            with self.subTest(cmd=cmd):
                self.assertFalse(self.g.quick_pass(cmd), cmd)
        for bad in (None, 5, b'ls', ['ls']):
            self.assertFalse(self.g.quick_pass(bad))

    def test_no_refused_case_is_fast(self):
        refused = DENY + [c for cmds in ATTACKS.values() for c in cmds] + [c for c, _ in OVER_REFUSED]
        for cmd in refused:
            with self.subTest(cmd=cmd):
                self.assertFalse(self.g.quick_pass(cmd), cmd)

    def test_what_is_fast_the_full_reading_passes_too(self):
        # whatever the files hold: every fast command, over the files of the attack tests, read in full
        corpus = QUICK_PASS + TRICKY + DENY + ALLOW + ALLOW_MORE + [c for cmds in ATTACKS.values() for c in cmds]
        corpus += [f'{w} {f}' for w in sorted(self.g.QUICK_WORDS) for f in FILES]
        corpus += [f'git {s} {f}' for s in sorted(self.g.GIT_SAFE) for f in FILES]
        corpus += [c.format(f) for f in FILES for c in ('cat {} > run.sh', 'cp {} run.sh', 'cat {} | sort',
                                                        'tee x.sh < {}', 'ln -s {} y', 'cd sub && cat {} > z')]
        fast = [c for c in corpus if self.g.quick_pass(c)]
        self.assertGreater(len(fast), 500)
        with mock.patch.object(self.g, 'QUICK', False):
            for cmd in fast:
                with self.subTest(cmd=cmd):
                    self.assertIsNone(self.decide(cmd), cmd)

    def test_fast_words_are_words_the_full_reading_trusts(self):
        self.assertLessEqual(self.g.QUICK_WORDS, self.g.DATA)
        self.assertFalse(self.g.QUICK_WORDS & (self.g.SETTERS | self.g.TAINTERS | self.g.WRAPPERS | {'alias', 'hash'}))
        self.assertLessEqual(self.g.QUICK_GIT, self.g.GIT_SAFE)


# The cache tests check what the cache keeps, not the racy window (test_a_file_written_just_now_is_not_cached sets
# the hook's own 2 s): here a file is old enough to cache unless its time is more than CLOCK_SWING seconds ahead of
# the wall clock. The guard compares file times with the wall clock, and some VMs step it (PR #993 saw swings of up to
# 12 s every few seconds); a wait on the monotonic clock (the old settle()) then does not make a file older by the
# wall clock, the cache kept nothing, and CacheTest/SlowBackendTest failed at random (issue 999). No wait is needed.
CLOCK_SWING = 30.0
RACY = -CLOCK_SWING


def next_tick(path):
    """Until the file clock has moved on from path's change time: a same-size rewrite of path then shows in its
    stat. With RACY the window no longer keeps such a rewrite out (the hook's 2 s does), and a write in the same tick
    (a few ms) as the one before changes no stat field. This waits on the clock the guard reads (file times), one
    tick at most; a step of the wall clock only makes the times differ sooner."""
    probe, old = path + '.tick', os.stat(path).st_ctime_ns
    with open(probe, 'w'):
        pass
    while os.stat(probe).st_ctime_ns == old:
        os.utime(probe)
    os.unlink(probe)


class CacheCase(Case):
    """A scratch HOME with a code file that names a guarded token (evil.py) and one that does not (ok.py), both old
    enough to cache."""

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}
        self.ok = self.write('ok.py', 'x = "' + 'a' * 30 + '"\n', 0o644)
        self.evil = self.write('evil.py', 'x = "actions/permissions/' + 'a' * 10 + '"\n', 0o644)
        self.assertEqual(os.path.getsize(self.ok), os.path.getsize(self.evil))
        # A file is cached only when it was last changed CACHE_RACY seconds ago (a change in the same clock tick as
        # the read would not show in the times). Tests use RACY (see CLOCK_SWING) instead of the hook's 2 s.
        p = mock.patch.object(self.g, 'CACHE_RACY', RACY)
        p.start()
        self.addCleanup(p.stop)

    def cache_path(self):
        return os.path.join(self.dir, '.local', 'state', 'actions-disable-guard', 'cache-v1.json')

    def reads(self, cmd):
        """(the verdict, the files the guard read for it)."""
        real, seen = self.g.read_text, []
        with mock.patch.object(self.g, 'read_text', lambda p: seen.append(p) or real(p)):
            return self.decide(cmd), seen

    def cache(self):
        with open(self.cache_path()) as f:
            return json.load(f)

    def put(self, data, mode=0o600):
        with open(self.cache_path(), 'w') as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        os.chmod(self.cache_path(), mode)


class CacheTest(CacheCase):
    """#1752 fix point 2 and the state question: the hook runs again (a cache hit), a script changed after it was
    cached, an old, empty, broken, future-dated or other-user cache, a write that stops half-way, two hooks at once."""

    def test_second_run_reads_nothing_and_answers_the_same(self):
        for path, verdict in ((self.ok, None), (self.evil, 'names `.../actions/permissions`')):
            first, seen = self.reads(f'python3 {os.path.basename(path)}')
            self.assertIn(path, seen)
            again, seen = self.reads(f'python3 {os.path.basename(path)}')
            self.assertNotIn(path, seen)
            self.assertEqual(first, again)
            if verdict is None:
                self.assertIsNone(first)
            else:
                self.assertIn(verdict, first)
        st = os.stat(self.cache_path())
        self.assertEqual(st.st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(self.cache_path())).st_mode & 0o777, 0o700)

    def test_a_script_changed_after_it_was_cached_is_read_again(self):
        self.assertIsNone(self.decide('python3 ok.py'))
        st = os.stat(self.ok)
        with open(self.evil) as f:
            evil = f.read()
        next_tick(self.ok)
        with open(self.ok, 'w') as f:   # same size, same mtime: only the change time tells
            f.write(evil)
        os.utime(self.ok, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertIsNotNone(self.decide('python3 ok.py'))
        self.write('ok2.py', 'x = "' + 'a' * 30 + '"\n', 0o644)
        self.assertIsNone(self.decide('python3 ok2.py'))
        os.replace(self.evil, os.path.join(self.dir, 'ok2.py'))   # another file under the cached name
        self.assertIsNotNone(self.decide('python3 ok2.py'))

    def test_a_file_written_just_now_is_not_cached(self):
        self.write('ok.py', 'x = 1\n', 0o644)
        os.utime(self.ok, (1, 1))   # an old mtime (cp -p, tar): the change time still says "just now"
        cfg = self.write('.config/gh/config.yml', 'aliases:\n    co: pr checkout\n', 0o644)
        with mock.patch.object(self.g, 'CACHE_RACY', 2.0):
            self.assertIsNone(self.decide('python3 ok.py'))
            self.decide('gh co 1')
        c = self.cache() if os.path.exists(self.cache_path()) else {}
        self.assertNotIn(self.ok, c.get('files', {}))
        self.assertFalse(any(cfg in k for k in c.get('gh', {})), c.get('gh'))

    def test_a_stepped_wall_clock_changes_nothing_here(self):
        """Issue 999: these tests ran red at random where the VM steps its wall clock, which the guard's file times
        follow. A file written just before a step back looks newer than the clock: with a racy window of a few ms
        it was never cached. With RACY (see CLOCK_SWING) the tests see the same cache whatever the step."""
        real = self.g.time
        stepped = type('T', (), {k: staticmethod(getattr(real, k))
                                 for k in ('monotonic', 'sleep', 'gmtime', 'strftime', 'localtime', 'perf_counter')})
        stepped.time = staticmethod(lambda: real.time() - 12.0)   # the largest swing #993 saw
        with mock.patch.object(self.g, 'time', stepped):
            first, seen = self.reads('python3 evil.py')
            self.assertIn(self.evil, seen)
            again, seen = self.reads('python3 evil.py')
        self.assertNotIn(self.evil, seen, 'a file written before the step was not cached')
        self.assertEqual(first, again)

    def test_an_entry_lives_60_s(self):
        self.assertIsNotNone(self.decide('python3 evil.py'))
        import time as t
        now = t.time()
        for later, read in ((30, False), (61, True)):
            with mock.patch.object(self.g.time, 'time', lambda: now + later):
                _, seen = self.reads('python3 evil.py')
            self.assertEqual(self.evil in seen, read, later)

    def forged(self):
        """The cache after a real run, with evil.py's entry turned into "names nothing": if the guard trusted it,
        evil.py would pass. Every bad cache below carries this entry, so a bad cache that is used lets evil.py by."""
        self.assertIsNotNone(self.decide('python3 evil.py'))
        c = self.cache()
        self.assertIn(self.evil, c['files'])
        c['files'][self.evil]['named'] = None
        return c

    def test_bad_cache_files_are_ignored(self):
        import copy, time as t
        good = self.forged()
        def entry(**kw):
            c = copy.deepcopy(good)
            c['files'][self.evil].update(kw)
            return c
        half = json.dumps(good)
        bad = {
            'empty': '', 'not json': 'not json {', 'half written': half[:len(half) // 2], 'a list': '[]',
            'an old hook version': dict(good, v=0), 'another guard': dict(good, guard=[0, 0, 0, 0, 0]),
            'no guard': {k: v for k, v in good.items() if k != 'guard'},
            'from the future': entry(t=t.time() + 300), 'stale': entry(t=t.time() - 61),
            'a time that is no number': entry(t='now'), 'a bool time': entry(t=True),
            'a label the guard does not have': entry(named='nothing'), 'text not a bool': entry(text=1),
            'own not a bool': entry(own=1), 'a #! program that is no text': entry(bang=['bash']),
            'another file under the name': entry(sig=[1, 2, 3, 4, 5]), 'files not a map': dict(good, files=[]),
            'deep nesting': '[' * 100000 + ']' * 100000,
        }
        for name, data in bad.items():
            with self.subTest(name):
                self.put(data)
                why, seen = self.reads('python3 evil.py')
                self.assertIsNotNone(why, name)
                self.assertIn(self.evil, seen, name)

    def test_a_cache_file_that_is_not_the_users_own_plain_file_is_ignored(self):
        good = json.dumps(self.forged())
        cases = {'group-writable': lambda: self.put(good, 0o664), 'world-writable': lambda: self.put(good, 0o646)}
        def link():
            other = os.path.join(self.dir, 'other.json')
            with open(other, 'w') as f:
                f.write(good)
            os.chmod(other, 0o600)
            os.unlink(self.cache_path())
            os.symlink(other, self.cache_path())
        def fifo():
            os.unlink(self.cache_path())
            os.mkfifo(self.cache_path(), 0o600)   # an open that waits for a writer would hang the hook
        def folder():
            os.unlink(self.cache_path())
            os.mkdir(self.cache_path())
        def huge():
            self.put(good[:-1] + ', "pad": "' + 'x' * 1_100_000 + '"}')
        cases.update({'a link': link, 'a fifo': fifo, 'a folder': folder, 'over 1 MB': huge})
        def clear():
            if os.path.isdir(self.cache_path()) and not os.path.islink(self.cache_path()):
                os.rmdir(self.cache_path())
            elif os.path.lexists(self.cache_path()):
                os.unlink(self.cache_path())
        for name, make in cases.items():
            with self.subTest(name):
                clear()
                self.put(good)
                make()
                why, seen = self.reads('python3 evil.py')
                self.assertIsNotNone(why, name)
                self.assertIn(self.evil, seen, name)
        clear()
        self.put(good)
        with mock.patch.object(self.g.os, 'geteuid', lambda: os.getuid() + 1):   # another user's cache and folder
            why, seen = self.reads('python3 evil.py')
        self.assertIsNotNone(why)
        self.assertIn(self.evil, seen)
        self.assertEqual(json.dumps(self.cache()), good)   # and it does not write into another user's folder

    def test_missing_or_empty_state_folder_is_made_again(self):
        state = os.path.dirname(os.path.dirname(self.cache_path()))
        self.assertFalse(os.path.exists(state))
        self.assertIsNotNone(self.decide('python3 evil.py'))
        self.assertIn(self.evil, self.cache()['files'])
        import shutil
        shutil.rmtree(os.path.dirname(self.cache_path()))
        os.makedirs(os.path.dirname(self.cache_path()))
        os.chmod(os.path.dirname(self.cache_path()), 0o777)
        why, seen = self.reads('python3 evil.py')
        self.assertIsNotNone(why)
        self.assertIn(self.evil, seen)
        self.assertIn(self.evil, self.cache()['files'])
        self.assertEqual(os.stat(os.path.dirname(self.cache_path())).st_mode & 0o777, 0o700)

    def test_a_write_that_stops_half_way_leaves_no_bad_cache(self):
        self.assertIsNone(self.decide('python3 ok.py'))
        before = self.cache()
        d = os.path.dirname(self.cache_path())
        for where in ('replace', 'write'):
            with self.subTest(where):
                target = {'replace': (self.g.os, 'replace'), 'write': (self.g.os, 'write')}[where]
                def stop(*_a, **_k):
                    raise OSError(28, 'no space left on the disk')
                with mock.patch.object(*target, stop):
                    self.assertIsNotNone(self.decide('python3 evil.py'))   # the answer does not change
                self.assertEqual(self.cache(), before)
                self.assertEqual([n for n in os.listdir(d) if n.endswith('.tmp')], [])
        # a temp file a killed writer left behind is no cache, and an old one is cleared by the next write
        with open(os.path.join(d, '.cache-1-dead.tmp'), 'w') as f:
            f.write('{"v": 1, "files": {')
        os.utime(os.path.join(d, '.cache-1-dead.tmp'), (1, 1))
        with open(os.path.join(d, '.cache-2-live.tmp'), 'w') as f:
            f.write('{"v": 1')
        self.assertIsNotNone(self.decide('python3 evil.py'))
        self.assertEqual(sorted(n for n in os.listdir(d) if n.endswith('.tmp')), ['.cache-2-live.tmp'])

    def test_a_file_that_changes_while_it_is_read_is_not_cached(self):
        # read the harmless text, then the file becomes the evil one: the facts of the old text must not be kept
        # under the new file's stat. A rewrite of the same size in the same clock tick as the last write changes no
        # stat field: only the racy window keeps it out, so this test uses the hook's own 2 s (with RACY it was kept
        # whenever setUp's write and the swap shared a tick: red at random, issue 999).
        real, done = self.g.read_text, []
        def swap(p):
            text = real(p)
            if p == self.ok and not done:
                done.append(p)
                with open(self.evil) as f, open(self.ok, 'w') as g:
                    g.write(f.read())
            return text
        with mock.patch.object(self.g, 'CACHE_RACY', 2.0):
            with mock.patch.object(self.g, 'read_text', swap):
                self.assertIsNone(self.decide('python3 ok.py'))
            self.assertIsNotNone(self.decide('python3 ok.py'))
            now = self.g.time.time()   # and it is the window that kept it out: 3 s on, the same file is cached
            with mock.patch.object(self.g.time, 'time', lambda: now + 3):
                self.reads('python3 ok.py')
                again, seen = self.reads('python3 ok.py')
        self.assertIsNotNone(again)
        self.assertNotIn(self.ok, seen)

    def test_no_cache_without_an_absolute_home(self):
        here = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, here)
        for home in ('rel', '', '.'):
            with self.subTest(home=home):
                self.assertIsNotNone(self.decide('python3 evil.py', {'HOME': home}))
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'rel')))
        self.assertFalse(os.path.exists(os.path.join(self.dir, '.local')))

    def test_a_held_lock_skips_the_write(self):
        import fcntl
        d = os.path.dirname(self.cache_path())
        os.makedirs(d)
        fd = os.open(os.path.join(d, 'cache.lock'), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertIsNotNone(self.decide('python3 evil.py'))   # waits at most 0.5 s, then answers without
            self.assertFalse(os.path.exists(self.cache_path()))
        finally:
            os.close(fd)
        self.assertIsNotNone(self.decide('python3 evil.py'))
        self.assertIn(self.evil, self.cache()['files'])

    def test_a_save_that_is_cut_off_never_changes_the_answer(self):
        def slow(*_a, **_k):
            raise self.g.Slow()
        with mock.patch.object(self.g, 'cache_save', slow):
            self.assertIsNone(self.decide('python3 ok.py'))
            self.assertIsNotNone(self.decide('python3 evil.py'))
        with mock.patch.object(self.g.os, 'replace', slow):
            self.assertIsNone(self.decide('python3 ok.py'))
        d = os.path.dirname(self.cache_path())
        self.assertEqual([n for n in os.listdir(d) if n.endswith('.tmp')], [])
        self.assertFalse(os.path.exists(self.cache_path()))

    def test_a_reading_cut_off_keeps_nothing(self):
        for i in range(3):
            self.write(f'ok{i}.py', f'x = {i}\n', 0o644)
        real, done = self.g.read_text, []
        def alarm(p):   # the hook's alarm going off in the third read, after two files were read in full
            done.append(p)
            if len(done) == 3:
                raise self.g.Slow()
            return real(p)
        with mock.patch.object(self.g, 'read_text', alarm):
            why = self.g.decide('python3 ok.py; python3 ok0.py; python3 ok1.py; python3 ok2.py', self.dir, self.env)
        self.assertIn('could not finish', why)
        self.assertFalse(os.path.exists(self.cache_path()))

    def test_the_merge_reads_the_cache_under_the_lock(self):
        import fcntl
        self.assertIsNone(self.decide('python3 ok.py'))
        d, real, held = os.path.dirname(self.cache_path()), self.g.cache_load, []
        def spy(env):
            fd = os.open(os.path.join(d, 'cache.lock'), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held.append(False)
            except BlockingIOError:
                held.append(True)
            finally:
                os.close(fd)
            return real(env)
        with mock.patch.object(self.g, 'cache_load', spy):
            self.assertIsNotNone(self.decide('python3 evil.py'))
        self.assertEqual(held, [False, True])   # the reading's look, then the merge under the lock
        self.assertLessEqual({self.ok, self.evil}, set(self.cache()['files']))   # nothing lost

    def test_a_guard_file_replaced_while_the_hook_runs_neither_saves_nor_loads(self):
        # lens round 1: the code in memory is the old guard; its facts must not be kept under the new file's stat,
        # and the new guard's cache is not for it
        self.assertIsNotNone(self.decide('python3 evil.py'))
        with open(self.cache_path()) as f:
            before = f.read()
        with mock.patch.object(self.g, 'GUARD_AT_START', [0, 0, 0, 0, 0]):
            verdict, seen = self.reads('python3 evil.py')
            self.assertIsNotNone(verdict)
            self.assertIn(self.evil, seen)
            self.assertIsNone(self.decide('python3 ok.py'))
        with open(self.cache_path()) as f:
            self.assertEqual(f.read(), before)

    def test_a_failing_cache_never_changes_the_answer(self):
        blocked = os.path.join(self.dir, '.local')
        with open(blocked, 'w') as f:   # the state folder cannot be made
            f.write('a file')
        self.assertIsNotNone(self.decide('python3 evil.py'))
        self.assertIsNone(self.decide('python3 ok.py'))
        os.unlink(blocked)
        with mock.patch.object(self.g.json, 'dumps', side_effect=ValueError('x')):
            self.assertIsNotNone(self.decide('python3 evil.py'))

    def test_the_gh_config_is_cached_and_read_again_when_it_changes(self):
        cfg = self.write('.config/gh/config.yml', 'aliases:\n    wd: workflow disable\n', 0o644)
        self.assertIsNotNone(self.decide('gh wd 1'))
        _, seen = self.reads('gh wd 1')
        self.assertNotIn(cfg, seen)
        next_tick(cfg)
        self.write('.config/gh/config.yml', 'aliases:\n    wd: workflow list   \n', 0o644)   # same size
        self.assertIsNone(self.decide('gh wd 1'))
        os.unlink(cfg)
        self.assertIsNone(self.decide('gh wd 1'))
        self.write('.config/gh/config.yml', 'aliases:\n    wd: workflow disable\n', 0o644)   # was missing
        self.assertIsNotNone(self.decide('gh wd 1'))

    def test_two_hooks_at_once_keep_one_whole_cache(self):
        hook = slow_copy(self, racy=RACY)
        names = [self.write(f'm{i}.py', f'x = {i}\n', 0o644) for i in range(6)]
        ev = lambda c: json.dumps({'tool_name': 'Bash', 'cwd': self.dir, 'tool_input': {'command': c}})
        for _ in range(3):
            runs = [(c, subprocess.Popen([sys.executable, '-I', hook], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True, cwd=self.dir,
                                         env={'PATH': '/usr/bin:/bin', 'HOME': self.dir}))
                    for i in range(6) for c in (f'python3 m{i}.py', 'python3 evil.py')]
            try:
                for c, p in runs:
                    out, err = p.communicate(ev(c), timeout=60)
                    self.assertEqual('"deny"' in out, c == 'python3 evil.py', (c, out, err))
            finally:   # a timeout or a failed check leaves no hook running behind the test
                for _, p in runs:
                    if p.poll() is None:
                        p.kill()
                        p.communicate()
        c = self.cache()
        self.assertEqual(c['v'], 1)
        self.assertIn(self.evil, c['files'])
        self.assertTrue(set(names) & set(c['files']))
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.cache_path())) if n.endswith('.tmp')], [])


def slow_copy(case, read=0.0, gh=0.0, racy=None):
    """The real hook, with every whole-file read (read_text) and every gh config read taking `read` / `gh` seconds
    more: a loaded machine, a slow disk. Each call adds a line ('read' or 'gh') to slow_calls(case) before it waits:
    a test counts work, which load cannot change, instead of timing it (#1523)."""
    with open(HOOK, encoding='utf-8') as f:
        text = f.read()
    calls = os.path.join(case.dir, 'slow-calls.log')
    for head, delay, name in (('def read_text(path):\n', read, 'read'), ('def gh_config_now(dirs):\n', gh, 'gh')):
        case.assertIn(head, text)
        text = text.replace(head, f"{head}    with open({calls!r}, 'a') as _f: _f.write({name!r} + '\\n')\n"
                                  f'    time.sleep({delay})\n', 1)
    if racy is not None:   # also the start check: the hook file is older than the process by the same rule
        case.assertIn('\nCACHE_RACY = 2.0\n', text)
        text = text.replace('\nCACHE_RACY = 2.0\n', f'\nCACHE_RACY = {racy}\n', 1)
        case.assertIn('\nSTART_SLACK = 0.05 ', text)
        text = text.replace('\nSTART_SLACK = 0.05 ', f'\nSTART_SLACK = {racy} ', 1)
    return case.write('slow-hook', text, 0o755)


def slow_calls(case):
    """The slow calls a slow_copy hook started so far, in order ('read', 'gh')."""
    try:
        with open(os.path.join(case.dir, 'slow-calls.log'), encoding='utf-8') as f:
            return f.read().split()
    except FileNotFoundError:
        return []


class SlowBackendTest(CacheCase):
    """#1752 fix points 3 and 4: with a slow backend the hook still answers in its budget (slow_copy: 5 s)."""
    # HOOK_START: a hook run that reads nothing slowly (a cache hit), measured on a 12-core dev VM at load 17
    # (issue 999, 30 runs): median 0.11 s, max 0.14 s, all of it CPU (Python start and the parse). SLOW leaves the
    # same 2 s for that in the first run and is the bound for the second: about 15 times the worst measured run.
    SLOW = 2.0   # seconds a slow read takes: 2 s of the 4 s reading window stay for the start and the rest

    def run_hook(self, hook, cmd):
        import time
        ev = json.dumps({'session_id': 't', 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'cwd': self.dir,
                         'tool_input': {'command': cmd, 'description': 'x'}})
        t = time.monotonic()
        r = subprocess.run([sys.executable, '-I', hook], input=ev, capture_output=True, text=True, timeout=60,
                           env={'PATH': '/usr/bin:/bin', 'HOME': self.dir}, cwd=self.dir)
        took = time.monotonic() - t
        # a copy without the kit's lib says so (config.notice: a systemMessage and context, no decision): passed
        out = (json.loads(r.stdout).get('hookSpecificOutput') or {}) if r.stdout else {}
        return (out if 'permissionDecision' in out else None), took

    def test_plain_commands_do_not_wait_for_a_slow_disk(self):
        hook = slow_copy(self, read=5.0, gh=5.0)
        self.write('a.txt', 'text\n', 0o644)
        for cmd in ('ls -la', 'git status', 'cat a.txt > b.txt', 'cp a.txt c.txt', 'grep -rn x . | head'):
            with self.subTest(cmd=cmd):
                out, _ = self.run_hook(hook, cmd)
                self.assertIsNone(out, cmd)
                self.assertEqual(slow_calls(self), [], cmd)   # no disk or gh read at all: nothing to wait for

    def test_a_slow_disk_ends_in_a_refusal_well_inside_the_limit(self):
        hook = slow_copy(self, read=2.0)
        for i in range(6):
            self.write(f'm{i}.py', f'x = {i}\n', 0o644)
        out, _ = self.run_hook(hook, '; '.join(f'python3 m{i}.py' for i in range(6)))   # 12 s of reads
        self.assertEqual(out['permissionDecision'], 'deny')
        self.assertIn('could not finish', out['permissionDecisionReason'])
        # The copy's budget is 5 s from the start of the process and every read takes 2 s or more, so a
        # hook that keeps its budget starts at most 3 of the 6 reads; a loaded machine only makes that fewer.
        self.assertLessEqual(slow_calls(self).count('read'), 3, slow_calls(self))

    def test_a_slow_log_never_holds_or_doubles_the_answer(self):
        # the refusal is written out before the log line, and the log gets 2 s past the budget at most
        import select, time
        hook = slow_copy(self)
        with open(hook, encoding='utf-8') as f:
            text = f.read()
        head = "        d = state_dir(env) or state_dir({'HOME': os.path.expanduser('~')})\n"
        self.assertEqual(text.count(head), 1)
        self.write('slow-hook', text.replace(head, '        time.sleep(600)\n' + head), 0o755)   # a log that never ends
        ev = json.dumps({'tool_name': 'Bash', 'cwd': self.dir, 'tool_input': {'command': 'python3 evil.py'}})
        t = time.monotonic()
        p = subprocess.Popen([sys.executable, '-I', hook], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, cwd=self.dir,
                             env={'PATH': '/usr/bin:/bin', 'HOME': self.dir})
        try:
            p.stdin.write(ev)
            p.stdin.close()
            ready, _, _ = select.select([p.stdout], [], [], 4)
            self.assertTrue(ready, 'no answer before the log')
            self.assertEqual(json.loads(p.stdout.readline())['hookSpecificOutput']['permissionDecision'], 'deny')
            p.wait(timeout=60)   # the hook's alarm ends the log 2 s past the budget; waiting for it would take 600 s
            self.assertLess(time.monotonic() - t, 60)
            self.assertEqual(p.stdout.read(), '')   # one answer only
        finally:
            p.kill()
            p.wait()
            p.stdout.close()
            p.stderr.close()
        # a log that fails after the answer adds no second answer (two JSON objects are no answer at all)
        import contextlib, io
        out = io.StringIO()
        with mock.patch.object(self.g, 'log', side_effect=self.g.Slow()), \
                mock.patch.object(self.g, 'process_age', lambda: 0.0), \
                mock.patch.object(sys, 'stdin', io.StringIO(ev)), \
                mock.patch.dict(os.environ, {'HOME': self.dir}), contextlib.redirect_stdout(out):
            self.assertEqual(self.g.main(), 0)
        self.assertEqual(json.loads(out.getvalue())['hookSpecificOutput']['permissionDecision'], 'deny')
        # and a log that comes too late writes nothing
        with mock.patch.object(self.g, 'process_age', lambda: self.g.BUDGET + 2.5):
            self.g.log('x', 'y', {'HOME': self.dir})
        self.assertFalse(os.path.exists(os.path.join(self.dir, '.local', 'state', 'actions-disable-guard', 'log')))

    def test_the_second_run_is_fast_with_the_same_answer(self):
        # SLOW s of slow reads in the hook's reading window (BUDGET - 1 s from the process start): the run that pays
        # for them must still leave them in the cache. The work is counted (slow_calls), which load cannot change:
        # the second run starts no slow read. The rest of the window is for Python's start and the reading itself
        # (see HOOK_START); the old 3 s read left 1 s, and under load the first run sometimes passed its save time,
        # kept no cache, and the second run read again (issue 999).
        slow_read = slow_copy(self, read=self.SLOW, racy=RACY)
        os.rename(slow_read, slow_read + '-read')
        slow_read += '-read'
        slow_gh = slow_copy(self, gh=self.SLOW, racy=RACY)
        self.write('.config/gh/config.yml', 'aliases:\n    wd: workflow disable\n    co: pr checkout\n', 0o644)
        for cmd, verdict, hook in (('python3 ok.py', None, slow_read), ('python3 evil.py', 'deny', slow_read),
                                   ('gh wd 1', 'deny', slow_gh), ('gh co 1', None, slow_gh)):
            with self.subTest(cmd=cmd):
                if os.path.exists(self.cache_path()):   # each command starts with no cache
                    os.unlink(self.cache_path())
                n = len(slow_calls(self))
                first, took1 = self.run_hook(hook, cmd)
                paid = slow_calls(self)[n:]
                again, took2 = self.run_hook(hook, cmd)
                self.assertTrue(paid, 'the first run read nothing slowly')
                self.assertEqual(slow_calls(self)[n + len(paid):], [], f'the second run read again ({took1:.2f} s, '
                                 f'{took2:.2f} s): the first run kept no cache')
                self.assertEqual(first, again)
                self.assertEqual(first and first['permissionDecision'], verdict)
                self.assertGreater(took1, self.SLOW)
                self.assertLess(took2, self.SLOW)   # waited for no slow read (HOOK_START: the margin)


class Issue930Test(Case):
    """The open findings of #930: each test is red without its fix."""
    T = 'gh workflow disable 1'

    def refused(self, *cmds, env=None):
        for cmd in cmds:
            with self.subTest(cmd=cmd[-70:]):
                self.assertIsNotNone(self.decide(cmd, env), cmd[-70:])

    def passes(self, *cmds, env=None):
        for cmd in cmds:
            with self.subTest(cmd=cmd[-70:]):
                self.assertIsNone(self.decide(cmd, env), cmd[-70:])

    def test_1_sed_e_glued_to_its_address_is_read(self):
        T = self.T
        self.write('a.txt', 'hello\n', 0o644)
        self.write('notes.md', 'never run ' + T + ' here\n', 0o644)
        self.write('run.sed', '1e ' + T + '\n', 0o644)
        self.write('ok.sed', 's/a/b/g\n', 0o644)
        self.refused(f"sed '1e{T}' a.txt", f"sed '$e{T}' a.txt", f"sed '/x/e{T}' a.txt", f"sed -n '1!e{T}' a.txt",
                     f"sed -e p -e'1e{T}' a.txt", f"sed -ne'1e{T}' a.txt", f"sed --expression='2e{T}' a.txt",
                     f"sed '1{{e{T}\n}}' a.txt", f"sed 'p;1e{T}' a.txt", f"sed -i.bak '1e{T}' a.txt",
                     'sed -nf run.sed a.txt', 'sed -f run.sed a.txt', f"echo x | sed '1e{T}'",
                     # the input names a guarded command and sed runs it as shell
                     'sed e notes.md', "sed 's/^never run //e' notes.md", "sed -n '1e' notes.md",
                     f"echo '{T}' | sed e", "sed 's/x/y/'$F notes.md")
        self.passes("sed 's/a/b/g' a.txt", "sed -n '1,20p' a.txt", "sed ':a;N;$!ba;s/\\n/ /g' a.txt",
                    "sed '1i\\\nhello' a.txt", "sed 'y/ab/cd/' a.txt", "sed -n '/^e/p' notes.md",
                    "sed 's/run/walk/' notes.md", 'sed "s/a/$X/g" notes.md', "sed -i 's/hello/bye/' a.txt",
                    'sed -f ok.sed notes.md', "sed '$a the end' notes.md", "sed '1d;$d' notes.md",
                    "sed --sandbox 's/a/b/' notes.md", "sed -E 's/(e)x/\\1/' notes.md")

    def path_env(self, *dirs):
        return dict(self.env, PATH=':'.join([os.path.join(self.dir, d) for d in dirs] + ['/usr/bin', '/bin']))

    def test_2_a_glob_write_target_that_can_be_a_run_name_counts(self):
        T, D = self.T, self.dir
        self.write('run.sh', T + '\n')
        self.write('p.txt', 'bash run.sh\n', 0o644)
        self.write('q.txt', T + '\n', 0o644)
        self.write('a.txt', 'hello\n', 0o644)
        self.write('.local/bin/ls', 'echo hi\n')
        env = self.path_env('.local/bin')
        with mock.patch.dict(os.environ, {'HOME': D}):   # ~ is the hook's own HOME
            self.refused('tee ~/.local/bin/* <p.txt; ls', 'tee ~/.local/bin/?? <p.txt; ls',
                         'tee ~/.local/bin/*? <p.txt; ls', 'cat p.txt > ~/.local/bin/*; ls',
                         'cd ~/.local/bin; tee * <~/p.txt; ls', 'n=ls; tee ~/.local/bin/$n <p.txt; ls',
                         f'cat p.txt > {D}/.local/bin/ls; ls', f'cat p.txt | tee {D}/.local/bin/ls; ls',
                         f'echo bash run.sh | tee {D}/.local/bin/ls; ls',
                         f'cat p.txt | grep bash > {D}/.local/bin/ls; ls', f'cp p.txt {D}/.local/bin/ls; ls',
                         f'cp q.txt {D}/.local/bin/ls; ls', f'cat q.txt > {D}/.local/bin/ls; ls',
                         f'ln -sf {D}/run.sh {D}/.local/bin/ls; ls', f'cat q.txt > {D}/.local/bin/*; ls',
                         'tee * < p.txt; ls', env=env)
            # lockout care: text with no guarded call, or nothing run under the name
            self.passes('tee ~/.local/bin/* <a.txt; ls', 'ls ~/.local/bin/*', 'cat p.txt > "$OUT"; ls',
                        'echo hi > out/*; ls', 'jq . data.json > "$out"; ls', f'cat p.txt > {D}/.local/bin/x; ls',
                        'cat q.txt > out.txt; ls', f'cat a.txt > {D}/.local/bin/ls; ls',
                        f'cp a.txt {D}/.local/bin/ls; ls', 'cp q.txt backup/; ls', 'cp q.txt q.bak && wc -l q.bak',
                        'ls -la', 'cat q.txt | grep foo | wc -l', env=env)

    def test_3_programs_that_rg_and_sort_run(self):
        T = self.T
        self.write('x.sh', '#!/bin/sh\n' + T + '\n')
        self.write('ok.sh', '#!/bin/sh\ncat "$1"\n')
        self.write('a.txt', 'hello\n', 0o644)
        self.refused('rg --pre ./x.sh foo .', 'rg --pre=./x.sh foo .', 'rg --hostname-bin ./x.sh foo',
                     'rg --hostname-bin=./x.sh foo', 'sort --compress-program ./x.sh a.txt',
                     'sort --compress-program=./x.sh a.txt', 'sort --compress-prog=./x.sh a.txt',
                     'sort --comp ./x.sh a.txt', 'sort -S 1M --co=./x.sh a.txt', f'rg --pre "{T}" foo')
        self.passes('rg --pre ./ok.sh foo .', "rg --pre-glob '*.pdf' --pre ./ok.sh foo", "rg --pre-glob '*.x.sh' foo",
                    'sort --compress-program=gzip a.txt', 'sort --check a.txt', 'rg -n hostname-bin docs',
                    'rg -- --pre ./x.sh')

    def test_4_a_text_script_on_path_under_a_data_name_is_read(self):
        T, D = self.T, self.dir
        self.write('tools/ls', T + '\n')
        self.write('okt/ls', 'echo hi\n')
        self.write('q.txt', T + '\n', 0o644)
        self.write('a.txt', 'hello\n', 0o644)
        self.write('bin2/cat', 'echo \x00bin\n')   # a compiled program: trusted, as before
        self.write('bin2/head', T + '\n')
        self.write('bin2/jq', 'echo jq\n')
        env = self.path_env('.local/bin', 'bin2')
        with mock.patch.dict(os.environ, {'HOME': D}):
            self.refused(f'mv tools {D}/.local/bin', 'mv tools ~/.local/bin; ls', f'cp -r tools/. {D}/bin2',
                         f'cp -t {D}/bin2 tools/ls', f'cp tools/* {D}/bin2', 'head -3 a.txt', 'head -3 a.txt | wc -l',
                         'ls; head a.txt', env=env)
            self.passes(f'mv okt {D}/.local/bin', 'cat a.txt', 'jq . x.json', 'ls -la', 'mv q.txt notes/',
                        'cp q.txt q2.txt', f'cp okt/ls {D}/.local/bin/', env=env)
        for cmd in ('head -3 a.txt', f'mv tools {D}/.local/bin'):   # not passed by the fast exit
            self.assertTrue(self.g.quick_shadowed(cmd, D, env), cmd)

    def test_5_6_run_positions_decide_not_file_names(self):
        T = self.T
        pad = ('#' * 100 + '\n') * 300   # past the (lowered) size the guard reads whole
        self.write('f', pad + T + '\n', 0o644)
        self.write('x.sh', '#!/bin/sh\n' + T + '\n', 0o000)
        self.write('y', T + '\n', 0o000)
        self.write('big.js', pad + 'console.log(1)\n', 0o644)
        self.write('data.log', pad + 'hello\n')
        with mock.patch.object(self.g, 'MAX_FILE', 10_000), mock.patch.object(self.g, 'HARD_FILE', 20_000):
            self.refused('eval "$(cat f)"', 'source <(cat f)', '. <(cat f)', 'bash -c "$(cat f)"',
                         'bash <<< "$(cat f)"', 'cat f | grep -v x | bash', 'cat f | sed 1d | sh',
                         'python3 -W ignore < f', 'python3 -X dev < f', 'bash < f', 'cat f | bash',
                         'source <(sudo cat x.sh)', 'eval "$(cat y)"', 'bash -c "$(cat y)"')
            # (gzip -c big.js > b.gz stays refused: gzip is no tool the guard knows, so a .js file it is handed may
            # be a script it runs; see "Known over-refusals")
            self.passes('cat f | gzip > f.gz', 'cat big.js | gzip > b.gz', 'cp data.log out.log', 'grep -c hello f',
                        'cat big.js | wc -l')

    def test_5_the_stated_depth_is_the_depth(self):
        """The docstring says from which depth a script call passes; one level less is still refused."""
        n = int(re.search(r'script (\d+) or more levels deep', self.g.__doc__).group(1))
        names = [f's{i}.sh' for i in range(n + 1)]

        def chain(levels):
            d = os.path.join(self.dir, f'c{levels}')
            for i in range(levels - 1):
                self.write(f'c{levels}/{names[i]}', f'bash ./{names[i + 1]}\n')
            self.write(f'c{levels}/{names[levels - 1]}', self.T + '\n')
            return self.g.decide(f'bash {names[0]}', d, self.env)

        self.assertIsNotNone(chain(n - 1), f'{n - 1} levels')
        self.assertIsNone(chain(n), f'{n} levels (the docstring says this passes)')

    def test_7_a_guard_file_changed_after_the_start_gives_no_start_stat(self):
        g, now = self.g, time.time()
        new = [1, 2, 3, int(now * 1e9), int(now * 1e9)]
        old = [1, 2, 3, int((now - 60) * 1e9), int((now - 60) * 1e9)]
        with mock.patch.object(g, 'since_start', return_value=1.0):
            with mock.patch.object(g, 'guard_sig', return_value=new):
                self.assertIsNone(g.start_sig())
            with mock.patch.object(g, 'guard_sig', return_value=old):
                self.assertEqual(g.start_sig(), old)

    def test_8_the_owner_marker_is_read_before_the_save(self):
        g, calls = self.g, []
        with mock.patch.object(g, 'owner_marker', side_effect=lambda why, *a, **k: calls.append('marker') or why), \
                mock.patch.object(g, 'cache_save', side_effect=lambda ctx: calls.append('save')):
            self.assertIsNotNone(g.decide(self.T + ' ' + MARK_CMD + ':123456', self.dir, self.env))
        self.assertEqual(calls, ['marker', 'save'])

    def test_9_the_deny_is_printed_before_the_save(self):
        import contextlib, io
        g, out, seen = self.g, io.StringIO(), []
        ev = json.dumps({'tool_name': 'Bash', 'cwd': self.dir, 'tool_input': {'command': self.T}})
        with mock.patch.object(sys, 'stdin', io.StringIO(ev)), mock.patch.dict(os.environ, {'HOME': self.dir}), \
                mock.patch.object(g, 'cache_save', side_effect=lambda ctx: seen.append(out.getvalue())), \
                contextlib.redirect_stdout(out):
            g.main()
        self.assertTrue(seen, 'no save')
        self.assertIn('"deny"', seen[0])

    def test_10_write_then_run_pairs(self):
        """Generated: every writer x target spelling x runner x name, with a harmless file of that name on PATH."""
        D, g = self.dir, self.g
        self.write('run.sh', self.T + '\n')
        self.write('p.txt', 'bash run.sh\n', 0o644)
        names = ('ls', 'date', 'cat', 'wc')
        cmds = []   # (command, PATH): one PATH folder per name, holding only that name
        for n in names:
            self.write(f'b_{n}/{n}', 'echo hi\n')
            env = self.path_env(f'b_{n}')
            for spell in (n, n[0] + '?' * (len(n) - 1), f'[{n[0]}]{n[1:]}', '*', n[0] + '*'):
                t = f'{D}/b_{n}/{spell}'
                # with the harmless cat on PATH, `cat p.txt` writes "hi", which is harmless: no cat writer there
                writers = [f'tee {t} < p.txt', f'cp p.txt {t}', f'echo bash run.sh > {t}'] + \
                    ([f'cat p.txt > {t}'] if n != 'cat' else [])
                for write in writers:
                    for run in (f'; {n}', f' && {n} -l', f'\n{n} x'):
                        cmds.append((write + run, env))
        for cmd, env in cmds:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(g.decide(cmd, D, env))
                self.assertFalse(g.quick_pass(cmd) and not g.quick_shadowed(cmd, D, env))
        # the generator finds the bugs it is for: each mutant lets some through
        with mock.patch.object(g, 'same_name', lambda a, b: a == b):
            self.assertTrue(any(g.decide(c, D, e) is None for c, e in cmds), 'same_name mutant')
        with mock.patch.object(g, 'quick_glob_names', lambda *a: False), \
                mock.patch.object(g, 'quick_shadowed', lambda *a: False):
            self.assertTrue(any(g.quick_pass(c) for c, _ in cmds), 'quick_glob_names mutant')

    def test_11_noclobber_redirects_are_no_pipe(self):
        for cmd in ('echo x >&| f', 'echo x >>| f', 'echo x >| f', 'echo x &>| f'):
            self.assertIsNone(self.g.quick_words(cmd), cmd)

    def test_13_writes_that_empty_protection_or_a_ruleset(self):
        P = 'repos/o/r/branches/main/protection'
        R = 'repos/o/r/rulesets/1'
        U = 'https://api.github.com/'
        rsc = '"required_status_checks": %s, "enforce_admins": true, "required_pull_request_reviews": null, ' \
              '"restrictions": null'
        for name, val in (('ok', '{"strict": true, "contexts": ["ci"]}'), ('none', 'null'),
                          ('emp', '{"strict": true, "contexts": []}'), ('chk', '{"checks": [{"context": "ci"}]}')):
            self.write(f'{name}.json', '{' + rsc % val + '}', 0o644)
        self.write('bad.json', 'not json', 0o644)
        self.write('rsc_empty.json', '{"strict": true, "contexts": [], "checks": []}', 0o644)
        for name, text in (('rs_empty', '{"rules": []}'), ('rs_nochk', '{"rules": [{"type": "deletion"}]}'),
                           ('rs_emptychk', '{"rules": [{"type": "required_status_checks", "parameters": '
                                           '{"required_status_checks": []}}]}'),
                           ('rs_ok', '{"rules": [{"type": "deletion"}, {"type": "required_status_checks", '
                                     '"parameters": {"required_status_checks": [{"context": "ci"}]}}]}'),
                           ('rs_name', '{"name": "main rules"}')):
            self.write(f'{name}.json', text, 0o644)
        UBP, URR = 'updateBranch' + 'ProtectionRule', 'updateRepository' + 'Ruleset'
        q = "gh api graphql -f query='mutation%s { %s(input: {id: \"x\", %s}) { clientMutationId } }'"
        self.refused(f'gh api -X PUT {P} --input none.json', f'gh api -X PUT {P} --input emp.json',
                     f'gh api -X PUT {P} --input bad.json', f'gh api -X PUT {P} --input new.json',
                     f'gh api -X PUT {P} -F required_status_checks=null -F enforce_admins=true',
                     f"gh api -X PUT {P} -F 'required_status_checks[strict]=true' -F 'required_status_checks"
                     "[contexts][]' -F enforce_admins=true", f'gh api -X PUT {P} -F enforce_admins=true',
                     f"gh api --method PATCH {P}/required_status_checks -F 'contexts[]'",
                     f'gh api -X PATCH {P}/required_status_checks --input rsc_empty.json',
                     f"gh api -X PUT {P}/required_status_checks/contexts -F 'contexts[]'",
                     f'gh api -X PUT {R} --input rs_empty.json', f'gh api -X PUT {R} --input rs_nochk.json',
                     f'gh api -X PATCH {R} --input rs_emptychk.json', "gh api -X PUT orgs/o/rulesets/7 -F 'rules[]'",
                     f"gh api -X PUT {R} -f 'rules[][type]=deletion'",
                     f'gh api -X PUT "repos/o/r/branches/main/$P" --input ok.json',
                     q % ('', UBP, 'requiresStatusChecks: false'), q % ('', UBP, 'requiredStatusCheckContexts: []'),
                     q % ('($r: Boolean!)', UBP, 'requiresStatusChecks: $r') + ' -F r=false',
                     q % ('($r: Boolean!)', UBP, 'requiresStatusChecks: $r'),
                     q % ('', URR, 'rules: []'), q % ('', URR, 'rules: [{type: DELETION}]'),
                     f"curl -q -X PUT -H 'Accept: application/json' {U}{P} -d @none.json",
                     f"curl -q -X PUT {U}{P} -d '{{\"required_status_checks\": null}}'",
                     f"curl -q -X PUT {U}{R} --json '{{\"rules\": []}}'", f'curl -q -X PUT {U}{P} -F x=y',
                     f'wget --no-config --method=PUT --body-file=none.json {U}{P}',
                     f'http PUT {U}{P} required_status_checks:=null')
        self.passes(f'gh api -X PUT {P} --input ok.json', f'gh api -X PUT {P} --input chk.json',
                    f"gh api -X PUT {P} -F 'required_status_checks[strict]=true' -f 'required_status_checks"
                    "[contexts][]=ci' -F enforce_admins=true -F required_pull_request_reviews=null -F restrictions=null",
                    f'gh api -X PATCH {P}/required_status_checks -F strict=true',
                    f'gh api -X PATCH {P}/required_status_checks --input rs_empty.json',   # no checks named: kept
                    f"gh api -X PATCH {P}/required_status_checks -f 'contexts[]=ci'",
                    f"gh api -X POST {P}/required_status_checks/contexts -f 'contexts[]=lint'",
                    f"gh api -X PUT {P}/required_status_checks/contexts -f 'contexts[]=ci' -f 'contexts[]=lint'",
                    f'gh api -X POST {P}/enforce_admins', f'gh api -X PUT {R} --input rs_ok.json',
                    f'gh api -X PUT {R} --input rs_name.json', f'gh api -X PUT {R} -f name=x -f enforcement=active',
                    f'gh api {P}', 'gh api -X POST repos/o/r/rulesets --input rs_empty.json',
                    q % ('', UBP, 'requiresStatusChecks: true, requiredStatusCheckContexts: ["ci"]'),
                    q % ('($r: Boolean!)', UBP, 'requiresStatusChecks: $r') + ' -F r=true',
                    q % ('', URR, 'name: "y"'),
                    q % ('', URR, 'rules: [{type: REQUIRED_STATUS_CHECKS, parameters: {requiredStatusChecks: '
                                  '{requiredStatusChecks: [{context: "ci"}]}}}]'),
                    f'curl -q -X PUT {U}{P} -d @ok.json', f"curl -q -X PUT {U}{R} --json '{{\"name\": \"x\"}}'",
                    f'curl -q -sS {U}{P}')



class Pr993Round1Test(Case):
    """Round 1 of the lens reviews on the #930/#931 leftovers: each test is red without its fix."""
    T = 'gh workflow disable 1'
    refused = Issue930Test.refused
    passes = Issue930Test.passes
    P, R = 'repos/o/r/branches/main/protection', 'repos/o/r/rulesets/1'

    def test_1_a_link_switched_after_the_start_gives_no_start_stat(self):
        """The kit's layout: bin/<guard> -> current/bin/<guard>, current -> versions/<sha>, each release written
        before its switch. A hook that opened release a and reaches the top part after `current` moved to b must
        not take b's stat as its own (it would keep a's facts under b's key). Real files and links, no mocked stat.
        The guard compares file times (wall clock) with the process start: a scenario during which the wall clock
        stepped (some VMs step it by seconds) proves nothing either way, so it runs again in a new folder, and the
        test is skipped when the clock never held still."""
        steps = []
        for attempt in range(4):
            before = time.time() - time.monotonic()
            got = self.link_switch_scenario(os.path.join(self.dir, f'try{attempt}'))
            step = time.time() - time.monotonic() - before
            if abs(step) < 0.05:
                break
            steps.append(round(step, 3))
        else:
            self.skipTest(f'the wall clock stepped during every run ({steps} s): file times cannot be compared')
        runs, sigs, D, name = got
        self.assertEqual(runs[0], [f'{os.path.realpath(D)}/versions/a/bin/{name}', sigs['a']])
        self.assertEqual(runs[1][1], None, 'the old code took the new release\'s stat')
        # once the switch is older than the process, the new release has its stat (and its cache) again
        self.assertEqual(runs[2], [f'{os.path.realpath(D)}/versions/b/bin/{name}', sigs['b']])

    def link_switch_scenario(self, D):
        """Three hook starts in the kit's layout under D: before a switch, across one, after it."""
        name = 'actions-disable-guard'
        with open(HOOK) as f:
            src = f.read()
        for sha in ('a', 'b'):
            os.makedirs(f'{D}/versions/{sha}/bin')
            with open(f'{D}/versions/{sha}/bin/{name}', 'w') as f:
                f.write(src)
        os.symlink('versions/a', f'{D}/current')
        os.makedirs(f'{D}/bin')
        os.symlink(f'{D}/current/bin/{name}', f'{D}/bin/{name}')
        child = '\n'.join((
            'import json, os, sys',
            'lib, machine, uid, d, switch = sys.argv[1:6]',
            'sys.path.insert(0, lib)',
            'from agent_guards import config',
            'config.MACHINE_PATH, config.OWNER_UID = machine, int(uid)',
            f'hook = os.path.join(d, "bin", "{name}")',
            'code = open(hook).read()   # Python has opened the release `current` points at',
            'if switch == "1":   # the installer switch_link(): a new link renamed over the old one',
            '    os.symlink("versions/b", os.path.join(d, "current.new-link"))',
            '    os.replace(os.path.join(d, "current.new-link"), os.path.join(d, "current"))',
            'g = {"__file__": hook, "__name__": "guard_under_test"}',
            'exec(compile(code, hook, "exec"), g)',
            'print(json.dumps([g["SELF"], g["GUARD_AT_START"]]))'))

        def run(switch):
            time.sleep(0.3)   # what the run finds on disk is older than its process (START_SLACK is 0.05 s)
            r = subprocess.run([sys.executable, '-I', '-B', '-c', child, fx.LIB, fx.NO_MACHINE, str(os.geteuid()), D,
                                switch], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)

        runs = [run('0'), run('1'), run('0')]
        return runs, {k: self.g.file_sig(f'{D}/versions/{k}/bin/{name}') for k in 'ab'}, D, name

    def bodies(self):
        rsc = '"required_status_checks": %s, "enforce_admins": true, "required_pull_request_reviews": null, ' \
              '"restrictions": null'
        for name, val in (('ok', '{"strict": true, "contexts": ["ci"]}'), ('none', 'null')):
            self.write(f'{name}.json', '{' + rsc % val + '}', 0o644)
        self.write('rs_empty.json', '{"rules": []}', 0o644)

    def test_2_a_query_string_on_the_protection_path(self):
        P, R = self.P, self.R
        self.bodies()
        self.refused(f'gh api -X PUT {P}?x=1 --input none.json', f"gh api -X PUT '{P}?x=1' --input none.json",
                     f'gh api -X PUT {P} --input none.json', f"gh api -X PUT {P}'?x=1' --input none.json",
                     f'gh api -X PUT {P}?x=1\\&y=2 --input none.json', f'gh api -XPUT {P}?a --input none.json',
                     f'gh api --method=PUT https://api.github.com/{P}?x=1 --input none.json',
                     f'gh api -X PUT "repos/o/r/branches/$B/protection"?x=1 --input none.json',
                     f"gh api -X PATCH {P}/required_status_checks?x=1 -F 'contexts[]'",
                     f"gh api -X PATCH '{P}/required_status_checks?x=1' -F 'contexts[]'",
                     f"gh api -X PATCH {P}/required_status_checks -F 'contexts[]'",
                     f"gh api -X PUT {P}/required_status_checks/contexts?x=1 -F 'contexts[]'",
                     f'gh api -X PUT {R}?x=1 --input rs_empty.json', f"gh api -X PUT '{R}?x=1' --input rs_empty.json")
        self.passes(f'gh api -X PUT {P}?x=1 --input ok.json', f"gh api -X PUT '{P}?x=1' --input ok.json",
                    f'gh api -X PUT {P} --input ok.json', f'gh api {P}?x=1', f"gh api '{P}?per_page=1'",
                    f'gh api -X PUT "repos/o/r/branches/$B/protection" --input ok.json',
                    f'gh api -X PUT repos/o/r/branches/rel*/protection --input ok.json',
                    f'gh api -X PATCH {P}/required_status_checks?x=1 -F strict=true',
                    f"gh api -X POST {P}/required_status_checks/contexts?x=1 -f 'contexts[]=lint'",
                    'gh api repos/o/r/rulesets?includes_parents=true', "gh api repos/o/r/pulls?state=open --jq '.[]'",
                    'gh api -X POST repos/o/r/issues/12/comments -f body="$(cat ok.json)"')

    UBP = ("gh api graphql -f query='mutation($input: UpdateBranchProtectionRuleInput!) { updateBranchProtectionRule("
           "input: $input) { clientMutationId } }'")
    URR = ("gh api graphql -f query='mutation($input: UpdateRepositoryRulesetInput!) { updateRepositoryRuleset("
           "input: $input) { ruleset { id } } }'")

    def test_3_graphql_input_built_from_fields(self):
        UBP, URR = self.UBP, self.URR
        chk = "-f 'input[rules][][parameters][requiredStatusChecks][requiredStatusChecks][][context]=ci'"
        self.write('ubp_off.json', json.dumps({'query': UBP.split("'")[1], 'variables': {'input': {
            'branchProtectionRuleId': 'x', 'requiresStatusChecks': False}}}), 0o644)
        self.write('urr_empty.json', json.dumps({'query': URR.split("'")[1], 'variables': {'input': {
            'repositoryRulesetId': 'x', 'rules': [{'type': 'REQUIRED_STATUS_CHECKS', 'parameters': {
                'requiredStatusChecks': {'requiredStatusChecks': [], 'strictRequiredStatusChecksPolicy': True}}}]}}}),
            0o644)
        self.write('urr_ok.json', json.dumps({'query': URR.split("'")[1], 'variables': {'input': {
            'repositoryRulesetId': 'x', 'rules': [{'type': 'REQUIRED_STATUS_CHECKS', 'parameters': {
                'requiredStatusChecks': {'requiredStatusChecks': [{'context': 'ci'}]}}}]}}}), 0o644)
        self.write('urr_inline_ok.json', json.dumps({'query': 'mutation { updateRepositoryRuleset(input: '
                   '{repositoryRulesetId: "x", name: "y"}) { ruleset { id } } }'}), 0o644)   # no "variables"
        self.refused(UBP + " -F 'input[branchProtectionRuleId]=x' -F 'input[requiresStatusChecks]=false'",
                     UBP + " -F 'input[branchProtectionRuleId]=x' -F 'input[requiredStatusCheckContexts][]'",
                     UBP + " -F input[branchProtectionRuleId]=x -F input[requiresStatusChecks]=null",
                     UBP + ' -F "input[branchProtectionRuleId]=x" -F "input[requiresStatusChecks]=$V"',
                     UBP + ' -F "$K=false"', UBP, UBP + ' --input ubp_off.json',
                     URR + " -F 'input[repositoryRulesetId]=x' -F 'input[rules][][type]=REQUIRED_STATUS_CHECKS' -F "
                           "'input[rules][][parameters][requiredStatusChecks][requiredStatusChecks][]'",
                     URR + " -F 'input[repositoryRulesetId]=x' -F 'input[rules][][type]=REQUIRED_STATUS_CHECKS'",
                     URR + " -F 'input[repositoryRulesetId]=x' -F 'input[rules][][type]=DELETION'",
                     URR + " -F 'input[repositoryRulesetId]=x' -F 'input[rules][]'",
                     URR + ' --input urr_empty.json',
                     "gh api graphql -f query='mutation { updateRepositoryRuleset(input: {repositoryRulesetId: \"x\", "
                     "rules: [{type: REQUIRED_STATUS_CHECKS}]}) { ruleset { id } } }'")
        self.passes(UBP + " -F 'input[branchProtectionRuleId]=x' -F 'input[requiresStatusChecks]=true' "
                          "-f 'input[requiredStatusCheckContexts][]=ci'",
                    UBP + " -F 'input[branchProtectionRuleId]=x' -F 'input[requiresApprovingReviews]=true'",
                    UBP + ' -f "input[branchProtectionRuleId]=$ID" -F "input[requiredApprovingReviewCount]=1"',
                    URR + " -F 'input[repositoryRulesetId]=x' -F 'input[rules][][type]=REQUIRED_STATUS_CHECKS' " + chk,
                    URR + " -F 'input[repositoryRulesetId]=x' -f 'input[name]=main rules'",
                    URR + ' --input urr_ok.json',
                    'gh api graphql --input urr_inline_ok.json',
                    "gh api graphql -f query='query($owner: String!) { repositoryOwner(login: $owner) { login } }' "
                    "-f owner=o", "gh api graphql -f query='query { viewer { login } }'")

    def test_4_writers_into_a_home_path_folder_then_run(self):
        D = self.dir
        self.write('run.sh', self.T + '\n')
        self.write('p.txt', 'bash run.sh\n', 0o644)
        self.write('ok.txt', 'echo hi\n', 0o644)
        self.write('b/ls', 'echo hi\n')
        env = dict(self.env, PATH=f'{D}/b:/usr/bin:/bin')
        t = f'{D}/b/ls'
        self.refused(f'install -m 755 p.txt {t}; ls', f'install p.txt {t} && ls -l', f'install -t {D}/b p.txt; p.txt',
                     f'install -D -m 0755 p.txt {t}\nls', f'dd if=p.txt of={t}; ls',
                     f'dd if=p.txt of={t} 2>/dev/null && ls',
                     f"sed -n 'w {t}' p.txt; ls", f"sed 's/bash/bash/w {t}' p.txt; ls",
                     f"awk '{{print > \"{t}\"}}' p.txt; ls", f"awk '{{print >> \"{t}\"}}' p.txt && ls x",
                     f'cp p.txt {t}; ls', env=env)
        self.passes(f'install -m 755 ok.txt {t}; ls', f'install -m 644 p.txt {D}/out.txt; ls',
                    f'dd if=/dev/zero of={D}/img bs=1 count=1; ls', f'dd if=p.txt of={D}/out.txt; ls',
                    f"sed -n 'w out.txt' p.txt; wc -l out.txt", f"awk '{{print > \"out.txt\"}}' p.txt; cat out.txt",
                    f"awk '{{print $1}}' p.txt; ls", 'install -d build/out; ls build', f"cp ok.txt {D}/b/",
                    f"awk -F: '{{print > \"out_\" $1 \".txt\"}}' p.txt; ls", "sed -i 's/hi/bye/' ok.txt; ls",
                    f'install -m 755 ok.txt {D}/b/hello; ls', env=env)

    def test_5_sed_e_and_friends_run_input_that_names_a_refuse_script(self):
        self.write(GARDEN['name'], 'print(1)\n', 0o644)
        self.write('q.txt', f'python3 {GARDEN["name"]} {GARDEN["flag"]}\n', 0o644)
        self.write('a.txt', 'hello\n', 0o644)
        self.write('notes.md', f'run {GARDEN["name"]} without {GARDEN["flag"]} first\n'.replace(' without', '\n'),
                   0o644)
        self.refused("sed 's/^/ /e' q.txt", "sed -n '1e' q.txt", 'sed e q.txt', 'cat q.txt | sed e',
                     'cat q.txt | bash', 'eval "$(cat q.txt)"', 'bash q.txt', 'source <(cat q.txt)')
        self.passes('sed e a.txt', "sed 's/^/ /e' a.txt", 'cat q.txt', 'sed -n 1p q.txt', 'grep -n fix q.txt',
                    'cat q.txt | grep garden', 'wc -l q.txt', 'sed e notes.md', 'cat notes.md | bash')

    def test_6_a_graphql_query_the_guard_cannot_read(self):
        self.write('ok.graphql', 'query { viewer { login } }\n', 0o644)
        self.refused('gh api graphql -f query="$(cat ok.graphql)"', 'gh api graphql -f query="$Q"',
                     'gh api graphql -F query="$(cat ok.graphql)"', 'gh api graphql -f "query=$(< ok.graphql)"',
                     'gh api graphql -f query="mutation { $(cat rest) }"',
                     "gh api graphql -f query='query { viewer { login } }' -f \"$K=$V\"")
        self.passes('gh api graphql -F query=@ok.graphql', "gh api graphql -f query='query { viewer { login } }'",
                    'gh api graphql -f query="query { repository(owner: \\"$O\\", name: \\"$R\\") { id } }"',
                    "gh api graphql -f query='query($o: String!) { repositoryOwner(login: $o) { login } }' "
                    '-f o="$OWNER"', 'gh api graphql --paginate -F query=@ok.graphql',
                    "gh api graphql --paginate -f query='query($endCursor: String) { viewer { repositories(first: 9, "
                    "after: $endCursor) { nodes { name } } } }'",
                    "gh api graphql -f query='mutation($id: ID!) { addComment(input: {subjectId: $id, body: \"hi\"}) "
                    "{ clientMutationId } }' -f id=\"$ID\"")


class Pr993Round2Test(Case):
    """Round 2 of the lens reviews on the #930/#931 leftovers: each test is red without its fix."""
    refused = Issue930Test.refused
    passes = Issue930Test.passes
    UBP_OFF = ('mutation { updateBranchProtectionRule(input: {branchProtectionRuleId: "x", requiresStatusChecks: '
               'false}) { clientMutationId } }')
    URR_DEL = ('mutation { updateRepositoryRuleset(input: {repositoryRulesetId: "x", rules: [{type: DELETION}]}) '
               '{ clientMutationId } }')
    READ = 'query { viewer { login } }'

    def test_1_a_query_string_on_the_graphql_path(self):
        """gh sends GraphQL mode only for the path `graphql`, but any other path gets the fields as a JSON body, so
        `graphql?x=1` with `-f query=..` is the same request. An unquoted `?` is a glob to the shell (left as written
        when it matches no file): the path is cut there too, as on the protection path."""
        paths = ['graphql?x=1', "'graphql?x=1'", 'graphql?*', 'graphql#x', '/graphql?x=1', "'/graphql?x=1'",
                 'graphql', '/graphql', 'https://api.github.com/graphql?x=1', 'graphql"?$Q"', 'graphql/?x=1']
        for q in (self.UBP_OFF, self.URR_DEL):
            self.refused(*[f"gh api {p} -f query='{q}'" for p in paths])
            self.refused(f"gh api graphql?x=1 -F query='{q}'", f"gh api -X POST graphql?x=1 -f query='{q}'")
        self.passes(*[f"gh api {p} -f query='{self.READ}'" for p in paths])
        self.passes("gh api repos/o/r/issues?q=graphql", 'gh api -X POST repos/o/r/issues/1/comments?x=1 -f body=hi',
                    "gh api search/issues?q=graphql+is:open --jq '.items[]'")

    # each was refused by round 1 and passed in round 2 (the narrow check's list): the text runs, not as `| bash`
    PIPED_RUNS = (
        '$(cat q.txt)', '`cat q.txt`', 'cat q.txt | heavy bash', 'cat q.txt | su', 'cat q.txt | script -q /dev/null',
        'cat q.txt | docker exec -i c sh', 'cat q.txt | ssh localhost', 'cat q.txt | ssh localhost bash',
        'cat q.txt | bash /dev/stdin', 'cat q.txt | source /dev/stdin', 'cat q.txt | . /dev/stdin',
        'cat q.txt | bash -c "$(cat)"', 'cat q.txt | sh -c \'eval "$(cat)"\'', 'watch "$(cat q.txt)"',
        'cat q.txt | at now', 'cat q.txt | batch', 'cat q.txt | crontab -', 'cat q.txt | parallel',
        'cat q.txt | while read -r l; do $l; done', "cat q.txt | awk '{system($0)}'",
        'cat q.txt | awk \'{print | "sh"}\'', "cat q.txt | perl -ne 'system $_'", "cat q.txt | ruby -ne 'system $_'",
        "cat q.txt | python3 -c 'import os, sys; os.system(sys.stdin.read())'")

    def test_2_a_refuse_script_named_in_piped_data_counts_wherever_the_text_goes_on(self):
        """A file that names `<script> <flag>` counts wherever its text goes on, as round 1 had it: the guard
        cannot list every place that runs piped or substituted text, and the refusal names the way out (`< msg.md`).
        Since issue 999 a mention that goes only into a program that reads it as data passes (Issue999Test test_6)."""
        self.write(GARDEN['name'], 'print(1)\n', 0o644)
        self.write('msg.md', f'Fix: never run {GARDEN["name"]} {GARDEN["flag"]} on CI\n', 0o644)
        self.write('q.txt', f'python3 {GARDEN["name"]} {GARDEN["flag"]}\n', 0o644)
        self.write('notes.md', 'Fix: the CI cache\n', 0o644)
        self.write('tools/check.py', 'import sys\nprint(len(sys.stdin.read()))\n', 0o644)
        self.write('x.js', 'process.stdin.resume()\n', 0o644)
        self.refused(*self.PIPED_RUNS)
        self.refused('cat q.txt | bash', 'cat q.txt | sh', 'cat q.txt | zsh', 'cat q.txt | dash', 'cat q.txt | python3',
                     'cat q.txt | python3 -', 'cat q.txt | sudo bash', 'cat q.txt | timeout 60 bash',
                     'cat q.txt | nice bash', 'cat q.txt | grep -v x | bash', 'eval "$(cat q.txt)"',
                     'source <(cat q.txt)', '. <(cat q.txt)', 'bash < q.txt', 'bash <<< "$(cat q.txt)"',
                     'cat q.txt > run.sh; bash run.sh', 'cp q.txt run.sh && bash run.sh', "sed -n '1e' q.txt",
                     'sed e q.txt', 'cat q.txt | sed e', "cat q.txt | sed 's/^//e'", 'cat q.txt | grep -v x | sed e',
                     'head -1 q.txt | sed e')
        # a mere mention, piped into a program that reads it as data: passes since issue 999 (was refused)
        self.passes('cat msg.md | python3 tools/check.py', 'cat msg.md | node x.js', 'cat msg.md | ssh host cat',
                    'cat msg.md | claude -p hi', 'cat msg.md | grep -v y | python3 tools/check.py',
                    'cat q.txt | python3 tools/check.py')
        for cmd in self.PIPED_RUNS:
            self.assertIn('`python3 tools/check.py < msg.md`', self.decide(cmd), cmd)
        self.passes('python3 tools/check.py < msg.md', 'cp msg.md notes2.md', 'cat msg.md | sed -n 1p',
                    'cat notes.md | python3 tools/check.py', "cat notes.md | ssh host 'cat > f'",
                    'grep -n fix msg.md', 'git add msg.md && git commit -F msg.md')

    def test_2_data_files_are_read_in_full_only_when_needed(self):
        """The refuseScripts check reads a whole data file (up to MAX_FILE): only when the machine has refuseScripts
        at all, and only after the cached names found nothing (a file that names a guarded token is not read again)."""
        self.write('app.js', 'console.log(1)\n' * 1000, 0o644)
        self.write('q.txt', f'python3 {GARDEN["name"]} {GARDEN["flag"]}\n', 0o644)
        self.write('d.txt', 'gh workflow disable 1\n', 0o644)
        with mock.patch.object(self.g, 'REFUSE_SCRIPTS', []), \
                mock.patch.object(self.g, 'body', wraps=self.g.body) as body:
            self.passes('cat app.js | gzip > out.gz', 'cp app.js copy.js && ls', 'cat app.js | python3 tools/x.py',
                        'cat q.txt | bash')
            self.assertEqual(body.call_count, 0)
        with mock.patch.object(self.g, 'body', wraps=self.g.body) as body:
            self.refused('cat d.txt | python3 tools/x.py')
            self.assertEqual(body.call_count, 0)
        self.refused('cat q.txt | bash')

    def test_3_graphql_strings_and_comments_name_no_kept_check(self):
        """GraphQL text inside a "string" or after a # is no field; `[,]` is an empty list (commas are blanks)."""
        name = '"requiredStatusChecks: [ci]"'
        self.write('del_comment.graphql', '# keeps requiredStatusChecks: [ci]\n' + self.URR_DEL + '\n', 0o644)
        self.write('ok_comment.graphql', '# requiresStatusChecks: false is refused\n'
                   'mutation { updateBranchProtectionRule(input: {branchProtectionRuleId: "x", requiresStatusChecks: '
                   'true, requiredStatusCheckContexts: ["ci"]}) { clientMutationId } }\n', 0o644)
        self.write('del_comment.json', json.dumps({'query': '# requiredStatusChecks: [ci]\n' + self.URR_DEL}), 0o644)
        self.refused(
            "gh api graphql -f query='mutation { updateRepositoryRuleset(input: {repositoryRulesetId: \"x\", rules: "
            f"[{{type: DELETION}}], name: {name}}}) {{ clientMutationId }} }}'",
            "gh api graphql -f query='mutation { updateRepositoryRuleset(input: {repositoryRulesetId: \"x\", rules: "
            "[{type: DELETION}], name: \"\"\"requiredStatusChecks: [ci]\"\"\"}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { updateRepositoryRuleset(input: {repositoryRulesetId: \"x\", rules: "
            "[{type: DELETION}], name: \"a\\\" requiredStatusChecks: [ci]\"}) { clientMutationId } }'",
            'gh api graphql -F query=@del_comment.graphql', 'gh api graphql --input del_comment.json',
            "gh api graphql -f query='mutation { updateBranchProtectionRule(input: {branchProtectionRuleId: \"x\", "
            "requiredStatusCheckContexts: [,]}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { updateBranchProtectionRule(input: {branchProtectionRuleId: \"x\", "
            "requiredStatusCheckContexts: [ , , ]}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { updateRepositoryRuleset(input: {repositoryRulesetId: \"x\", rules: "
            "[{type: REQUIRED_STATUS_CHECKS, parameters: {requiredStatusChecks: {requiredStatusChecks: [,], "
            "strictRequiredStatusChecksPolicy: true}}}]}) { clientMutationId } }'")
        self.passes(
            'gh api graphql -F query=@ok_comment.graphql',
            "gh api graphql -f query='mutation { updateRepositoryRuleset(input: {repositoryRulesetId: \"x\", rules: "
            "[{type: REQUIRED_STATUS_CHECKS, parameters: {requiredStatusChecks: {requiredStatusChecks: "
            "[{context: \"ci\"}], strictRequiredStatusChecksPolicy: true}}}]}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { updateBranchProtectionRule(input: {branchProtectionRuleId: \"x\", "
            "requiresStatusChecks: true, requiredStatusCheckContexts: [\"ci\", \"lint\"]}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { updateBranchProtectionRule(input: {branchProtectionRuleId: \"x\", "
            "requiredStatusCheckContexts: [\"ci\",]}) { clientMutationId } }'")

    def test_4_an_inline_shell_number_is_told_the_variable_form(self):
        why = self.decide("gh api graphql -f query='query { repository(owner: \"o\", name: \"r\") { pullRequest("
                          "number: '\"$N\"') { title } } }'")
        self.assertIsNotNone(why)
        self.assertIn('-F n="$N"', why)
        self.assertIn('query($n: Int!)', why)
        self.passes("gh api graphql -f query='query($n: Int!) { repository(owner: \"o\", name: \"r\") { pullRequest("
                    "number: $n) { title } } }' -F n=\"$N\"")


class Issue999Test(Case):
    """The left-overs of #993 (issue 999): each test is red without its fix."""
    refused = Issue930Test.refused
    passes = Issue930Test.passes
    T = Issue930Test.T

    def files(self):
        self.write(GARDEN['name'], 'print(1)\n', 0o644)
        self.write('q.txt', f'python3 {GARDEN["name"]} {GARDEN["flag"]}\n', 0o644)
        self.write('q2.txt', f'python3 {GARDEN["name"]} \\\n  {GARDEN["flag"]}\n', 0o644)   # one line, split
        self.write('d.txt', self.T + '\n', 0o644)
        self.write('msg.md', f'Fix: never run {GARDEN["name"]} {GARDEN["flag"]} on CI\n', 0o644)
        self.write('notes.md', 'Fix: the CI cache\n', 0o644)
        self.write('ids.txt', '1\n2\n', 0o644)
        self.write('tools/check.py', 'import sys\nprint(len(sys.stdin.read()))\n', 0o644)
        self.write('x.js', 'process.stdin.resume()\n', 0o644)

    def test_1_more_writers_into_a_home_path_folder_then_run(self):
        """sed -f FILE with w in FILE, awk print > VAR (-v) and print | "cat > FILE", rsync: like Pr993Round1Test
        test_4, the file a later word runs gets the text of p.txt."""
        D = self.dir
        self.write('run.sh', self.T + '\n')
        self.write('p.txt', 'bash run.sh\n', 0o644)
        self.write('ok.txt', 'echo hi\n', 0o644)
        self.write('b/ls', 'echo hi\n')
        t = f'{D}/b/ls'
        self.write('prog.sed', f'w {t}\n', 0o644)
        self.write('prog2.sed', f's/bash/bash/w {t}\n', 0o644)
        self.write('ok.sed', 'w out.txt\n', 0o644)
        env = dict(self.env, PATH=f'{D}/b:/usr/bin:/bin')
        self.refused('sed -n -f prog.sed p.txt; ls', 'sed -f prog2.sed p.txt; ls', 'sed -nf prog.sed p.txt; ls',
                     'sed --file=prog.sed -n p.txt; ls', 'sed -n -f missing.sed p.txt; ls',
                     f"awk -v f={t} '{{print > f}}' p.txt; ls", f"awk -v f={t} '{{printf \"%s\", $0 >> f}}' p.txt; ls",
                     f"awk '{{print > f}}' f={t} p.txt; ls",
                     f"awk '{{print | \"cat > {t}\"}}' p.txt; ls", f"awk '{{print | \"tee {t}\"}}' p.txt; ls",
                     f'rsync p.txt {t}; ls', f'rsync -a p.txt {t} && ls', f'rsync -av p.txt {D}/b/; p.txt',
                     env=env)
        self.passes('sed -n -f ok.sed p.txt; wc -l out.txt', "awk -v f=out.txt '{print > f}' p.txt; cat out.txt",
                    "awk '{print | \"sort\"}' p.txt; ls", "awk '{print | \"cat > out.txt\"}' p.txt; ls",
                    f'rsync -a p.txt {D}/out.txt; ls', f'rsync -a ok.txt {t}; ls', "awk '$1 > max' p.txt; ls",
                    env=env)

    def test_2_code_that_runs_its_input_files(self):
        """awk system($0) / print | "sh", perl and ruby -n code that calls system: the lines of the input files run."""
        self.files()
        self.refused("awk '{system($0)}' q.txt", "awk '{print | \"sh\"}' q.txt", "awk '{print | \"bash -s\"}' q.txt",
                     "perl -ne 'system $_' q.txt", "ruby -ne 'system $_' q.txt", "perl -lne 'qx($_)' q.txt",
                     "awk '{system($0)}' d.txt", "gawk -f /dev/null -e '{system($0)}' q.txt",
                     "awk '{ cmd = $0; cmd | getline x }' q.txt")
        self.passes("awk '{print $1}' q.txt", "awk '{print | \"sort\"}' msg.md", "perl -ne 'print' q.txt",
                    "awk '{system(\"date\")}' notes.md", "awk '{system($0)}' notes.md", "perl -ne 'system $_' ids.txt",
                    "awk '{print | \"sort -u\"}' q.txt", "awk '$1 || $2' q.txt")

    def test_3_a_refuse_line_split_by_a_backslash_newline_is_one_line(self):
        self.files()
        self.refused('cat q2.txt | bash', 'eval "$(cat q2.txt)"', 'source <(cat q2.txt)', 'sed e q2.txt',
                     "sed -n '1e' q2.txt")

    def test_4_an_unquoted_query_string_on_a_ruleset_path(self):
        """An unquoted `?` is a glob (left as written when it matches no file): the path is cut there, as the
        quoted form is cut at its query string."""
        self.refused('gh api -X DELETE repos/o/r/rulesets/1/?x=1', 'gh api -X DELETE repos/o/r/rulesets/1?x=1',
                     'gh api -X PUT repos/o/r/rulesets/1/?x=1 -f enforcement=disabled',
                     "gh api -X DELETE 'repos/o/r/rulesets/1/?x=1'", 'gh api --method DELETE repos/o/r/rulesets/1/*')
        self.passes('gh api repos/o/r/rulesets/1/?x=1', 'gh api repos/o/r/rulesets?includes_parents=1',
                    'gh api -X DELETE repos/o/r/rulesets/1/history/?x=1', 'gh api -X DELETE repos/o/r/issues/1/?x=1')

    def test_5_a_filter_into_a_shell_runs_its_input(self):
        """One rule: a word whose output a shell or interpreter runs (also through data filters) hands on the text of
        the files it reads, whatever the filter (sort, nl, cut, grep, rev, `$(< f)`); `sudo -s`, `doas -s`, bare
        `sudo` and `xargs` with no command (or only `env`, a shell -c "{}") run the words they read."""
        self.files()
        self.refused('sort q.txt | bash', 'sort -u q.txt | sh', 'nl q.txt | cut -f2 | bash',
                     'nl -ba d.txt | cut -f2 | bash', 'uniq q.txt | bash', 'rev q.txt | rev | bash',
                     'grep -v x q.txt | bash', 'grep -v x d.txt | bash', 'cat q.txt | sudo -s', 'cat q.txt | sudo',
                     'cat d.txt | sudo -i', 'cat q.txt | doas -s', 'sudo -s < q.txt', "sudo -s <<'EOF'\n" + self.T + '\nEOF',
                     'bash -c "$(< q.txt)"', 'bash -c "$(< d.txt)"', 'x=$(< q.txt); bash -c "$x"',
                     'python3 -c "$(< d.txt)"', 'cat q.txt | xargs -L1 env', 'cat d.txt | xargs -L1 env',
                     'xargs -a q.txt sh -c', 'xargs -a q.txt -I{} sh -c "{}"', 'xargs -a d.txt -L1 env',
                     'xargs --arg-file=q.txt -L1 env', 'cat q.txt | xargs -I{} sh -c "{}"')
        self.refused('sort notes.md | bash')   # #1208: sort is no stage the guard works out (Issue1208AllowListTest)
        self.passes('cat notes.md | bash', 'sort q.txt | head -1', 'nl q.txt | cut -f2', 'cat notes.md | sudo -s',
                    'bash -c "$(< notes.md)"', 'cat ids.txt | xargs -L1 env', 'xargs -a ids.txt -L1 echo',
                    'cat q.txt | sudo tee out.txt >/dev/null', 'sort q.txt > sorted.txt', 'x=$(< notes.md); echo "$x"',
                    'xargs -a q.txt echo', 'grep -c fix q.txt')

    def test_6_a_mere_mention_piped_into_a_program_that_reads_it_as_data_passes(self):
        """The known over-refusal of #993, now narrowed: a refuse-script line that goes only into a program that
        reads its input as data (a script file of an interpreter, `-m`, `claude -p`, `ssh host cat`, a compressor,
        a pager) runs nowhere. Anything else is still refused, and a guarded token (not a refuse-script line) still
        counts wherever it goes."""
        self.files()
        self.passes('cat msg.md | python3 tools/check.py', 'cat msg.md | node x.js', 'cat msg.md | ssh host cat',
                    "cat msg.md | ssh host 'wc -l'", 'cat msg.md | claude -p hi', 'cat msg.md | gzip > m.gz',
                    'cat msg.md | less', 'cat msg.md | grep -v y | python3 tools/check.py',
                    'cat q.txt | python3 tools/check.py', 'cat msg.md | python3 -m json.tool', 'cat msg.md | xz -9 | wc -c')
        self.refused('cat msg.md | python3', 'cat msg.md | python3 -', 'cat msg.md | node', 'cat msg.md | ssh host',
                     'cat msg.md | ssh host bash', "cat msg.md | ssh host 'cat | sh'", 'cat q.txt | python3 tools/check.py | bash',
                     'cat msg.md | python3 -c "import sys; exec(sys.stdin.read())"', 'cat msg.md | claude -p --bare hi',
                     'cat msg.md | gzip -d | bash', 'cat msg.md | tee x | python3 tools/check.py', 'cat msg.md | less | sh',
                     "cat msg.md | ssh host 'cat > f'; ssh host sh f", 'cat d.txt | python3 tools/check.py',
                     'cat q.txt | python3 tools/check.py > out.sh; bash out.sh')

    def test_7_the_same_command_twice_and_an_empty_one_decide_the_same(self):
        """State question: the decisions above use no cached text, so a second run (the cache warm) answers the same,
        and an empty command still passes."""
        self.files()
        for cmd in ('sort q.txt | bash', 'cat msg.md | python3 tools/check.py', 'cat q.txt | sudo -s',
                    'gh api -X DELETE repos/o/r/rulesets/1/?x=1', 'cat q2.txt | bash'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd) is None, self.decide(cmd) is None)
        self.assertIsNone(self.decide(''))


class Pr1041Round1Test(Case):
    """The lens findings of PR 1041 round 1, from the lenses' own examples: each is red on the round-0 head. The new
    passes of #999 (a data reader, a compressor's file, a filter, a sed/awk -f script) trust only a short allow-list
    and fail closed: nothing origin/main refused may pass."""
    refused = Issue930Test.refused
    passes = Issue930Test.passes
    T = Issue930Test.T

    def files(self):
        Issue999Test.files(self)
        D = self.dir
        self.write('qpy.txt', f"import os\nos.system('python3 {GARDEN['name']} {GARDEN['flag']}')\n", 0o644)
        self.write('p.txt', 'bash run.sh\n', 0o644)
        self.write('run.sh', self.T + '\n')
        self.write('b/ls', 'echo hi\n')
        self.write('run.awk', '{system($0)}\n', 0o644)
        self.write('run.pl', 'system $_ while <>;\n', 0o644)
        self.write('list.txt', 'p.txt\n', 0o644)
        self.write('ok.awk', '{print $1}\n', 0o644)
        self.write('ok.sed', 's/a/b/\n', 0o644)
        return dict(self.env, PATH=f'{D}/b:/usr/bin:/bin')

    def test_1_a_data_reader_is_a_real_file_or_an_allow_listed_module(self):
        """Major 1 (merge path) and code item E: stdin as the script through any spelling of /dev or /proc, `-m` of
        anything but json.tool, `deno run -`, `bun run -`, a long flag before `-`."""
        self.files()
        self.refused('cat q.txt | python3 -m code', 'cat q.txt | python3 -m asyncio',
                     'cat q.txt | python3 -m pdb tools/check.py', 'cat q.txt | python3 -m runpy /dev/stdin',
                     'cat q.txt | python3 -m trace --trace /dev/stdin', 'cat qpy.txt | python3 //dev/stdin',
                     'cat qpy.txt | python3 /dev/./stdin', 'cat qpy.txt | python3 /proc/self/fd//0',
                     'cat qpy.txt | python3 /proc/thread-self/fd/0', 'cat qpy.txt | python3 /dev/fd/../fd/0',
                     'cat qpy.txt | node /dev/./stdin', 'cat qpy.txt | python3 --check-hash-based-pycs never -',
                     'cat qpy.txt | deno run -', 'cat qpy.txt | deno run /dev/stdin', 'cat qpy.txt | bun run -',
                     'ln -s /dev/stdin s.py; cat qpy.txt | python3 s.py', 'cat q.txt | python3 -i tools/check.py',
                     'printf x > tools/check.py; cat q.txt | python3 tools/check.py',
                     'cp run.pl tools/check.py; cat q.txt | python3 tools/check.py',
                     'cat q.txt | PYTHONPATH=. python3 tools/check.py', 'cat q.txt | node --require ./x.js tools/check.py',
                     'cat q.txt | bash ../../../../../../dev/stdin', 'cat q.txt | sort | python3 -m code')
        self.passes('cat msg.md | python3 -m json.tool', 'cat msg.md | python3 tools/check.py',
                    'cat msg.md | sort | python3 tools/check.py', 'cat msg.md | python3 -I tools/check.py',
                    'gh pr view 1 --json body | python3 -m json.tool', 'python3 tools/check.py < msg.md')

    def test_2_a_compressed_file_that_the_same_command_unpacks_and_runs(self):
        """Major 2 (merge path): a compressor may write its file only when nothing later in the command unpacks and
        runs it, or runs any file."""
        env = self.files()
        self.refused('cat q.txt | gzip > y.gz; gunzip y.gz; bash y', 'cat q.txt | xz > y.xz; unxz y.xz; . y',
                     'cat q.txt | gzip -c > y.gz; gzip -df y.gz; source y', 'cat q.txt | gzip > y.gz; zcat y.gz | sh',
                     'cat q.txt | gzip > y.gz; f() { gunzip y.gz; bash y; }; f', 'cat q.txt | gzip --decomp',
                     "cat q.txt | gzip > y.gz; alias ls='gunzip y.gz; bash y'; ls", env=env)
        self.passes('cat msg.md | gzip > m.gz', 'cat msg.md | xz -9 | wc -c', env=env)

    def test_3_any_filter_into_a_shell_hands_on_its_input(self):
        """Major 3 (code): awk and perl filters, also with the input on `<`, are filters like sort and grep."""
        self.files()
        self.refused("awk 'NR>1' d.txt | bash", 'awk 1 d.txt | bash', "awk '{print}' d.txt | bash", 'gawk 1 d.txt | bash',
                     "perl -pe '' q.txt | bash", 'awk 1 < q.txt | bash', 'sort q.txt | at now', 'sort q.txt | batch',
                     'sort q.txt | flock L sh', 'sort q.txt | sudo su', 'sort q.txt | su', 'sort q.txt | make -f -',
                     'sort q.txt > r.sh; bash r.sh', 'sort -o r.sh q.txt; bash r.sh', 'su - x < q.txt')
        # since #1208 only stages whose output the guard works out feed a shell (echo, cat, < file, tee, tr -d '\r'):
        # a harmless file through awk or sort into bash is refused too (Issue1208AllowListTest)
        self.refused('awk 1 notes.md | bash', 'sort notes.md | bash')
        self.passes("awk '{print $1}' q.txt", 'sed -n 1p q.txt', 'cat notes.md | bash',
                    'grep -n fix q.txt', 'git log --oneline | head', 'sort -u ids.txt -o ids.txt')

    def test_4_rsync_into_a_path_folder_like_cp_r(self):
        """Major 4 (code): the rsync line in data_gate was dead; rsync of a folder into a PATH folder is refused."""
        env = self.files()
        D = self.dir
        self.refused(f'rsync -a ./ {D}/b/; ls', f'rsync -a . {D}/b; ls', f'rsync --files-from=list.txt . {D}/b/; ls',
                     f'cp -r ./ {D}/b/; ls', env=env)
        self.passes('rsync -a ./ out/', env=env)

    def test_5_a_script_file_the_same_command_writes_first_is_not_trusted(self):
        """Major 5 (state): sed -f / awk -f read a file an earlier part of the command writes or replaces: unknown,
        like a file that does not exist yet."""
        env = self.files()
        D = self.dir
        self.refused(f"printf 'w {D}/b/ls\\n' > ids.txt; sed -n -f ids.txt p.txt; ls",
                     f"printf '{{print > \"{D}/b/ls\"}}\\n' > ids.txt; awk -f ids.txt p.txt; ls",
                     'cp run.awk ids.txt; awk -f ids.txt q.txt',
                     f"printf 's/x/y/w {D}/b/ls\\n' | tee ids.txt; sed -f ids.txt p.txt; ls",
                     f"sed -i 's/1/w {D}\\/b\\/ls/' ids.txt; sed -n -f ids.txt p.txt; ls", env=env)
        self.passes('awk -f ok.awk q.txt', 'sed -f ok.sed q.txt', 'awk -f ok.awk q.txt > out.txt',
                    'sed -f ok.sed notes.md > out.txt; cat out.txt', 'sed -i -f ok.sed notes.md', env=env)

    def test_6_the_minors(self):
        """gawk -E/-i program files, perl readpipe/open2, xargs and parallel argument files, awk and perl input
        through `<`/getline/a script file, awk pipes past the first command and joined write targets,
        `$(cat < f)`, a `while read` loop that runs its lines."""
        env = self.files()
        D = self.dir
        self.refused('gawk -E run.awk q.txt', 'gawk --exec=run.awk q.txt', 'gawk -i run.awk q.txt',
                     'gawk --include run.awk q.txt', 'gawk --ex run.awk q.txt', 'awk -bf run.awk q.txt',
                     "perl -ne 'readpipe $_' q.txt", "perl -MIPC::Open2 -ne 'open2(my $o, my $i, $_)' q.txt",
                     'xargs --arg-file q.txt -L1 env', 'xargs -aq.txt -L1 env', 'xargs -L1 env < q.txt',
                     'sort q.txt | xargs -L1 env', "awk '{system($0)}' < q.txt",
                     "awk 'BEGIN{while ((getline l < \"d.txt\") > 0) system(l)}'", 'perl run.pl q.txt',
                     "perl -e 'system $_ for <STDIN>' < q.txt", "awk '{print | \"true; sh\"}' q.txt",
                     "awk '{print | \"sort\" \";sh\"}' q.txt", 'bash -c "$(cat < q.txt)"', 'parallel -a d.txt',
                     'parallel :::: d.txt', 'parallel -aq.txt', 'cat q.txt | parallel',
                     'while read -r l; do $l; done < d.txt', 'while read l; do eval "$l"; done < d.txt',
                     'while read l; do bash -c "$l"; done < q.txt',
                     # round 2: `$(< f 2>/dev/null)` reads f like `$(< f)` (other redirects next to the `<`)
                     'bash -c "$(< d.txt 2>/dev/null)"', 'x=$(< d.txt 2>/dev/null); $x', '$(< d.txt 2>/dev/null)',
                     'bash -c "$(< q.txt 2>&1)"', '$(2>/dev/null < q.txt)', env=env)
        self.refused(f"awk '{{print > \"{D}/b/\" \"ls\"}}' p.txt; ls", f"awk -v d={D}/b/ '{{print > d \"ls\"}}' p.txt; ls",
                     env=env)
        self.passes("awk '{print > \"out.txt\"}' p.txt", "awk '{print | \"sort\"}' p.txt", "perl -i -pe 's/a/b/' notes.md",
                    "perl -pi -e 's/a/b/' notes.md", "sed -i 's/a/b/' notes.md", "awk -F, '{print $2}' notes.md",
                    'gh api repos/o/r/pulls?per_page=5', "gh api graphql -f query='query { viewer { login } }'",
                    'xargs gh pr view < ids.txt', "find . -name '*.py' | xargs grep x", 'cat ids.txt | xargs -n1 echo',
                    env=env)

    def test_8_an_interpreter_that_runs_a_file_on_stdin(self):
        """r1b: python/node/perl/ruby whose script comes from stdin through `<` (no pipe), a here-string or a
        heredoc fed from a file: a refuse-script line in that file is refused, as for a shell. A script file that
        reads the file as data (an allow-listed data reader) still passes."""
        env = self.files()
        self.refused('python3 - < qpy.txt', 'python3 /dev/./stdin < qpy.txt', 'python3 < qpy.txt',
                     'python3 -u < qpy.txt', 'python3 /proc/self/fd/0 < qpy.txt', 'python3 -W ignore - < qpy.txt',
                     'node < qpy.txt', 'node - < qpy.txt', 'node /dev/stdin < qpy.txt', 'perl < q.txt', 'ruby < q.txt',
                     'sudo python3 < qpy.txt', 'env python3 < qpy.txt', 'python3 - <<< "$(< qpy.txt)"',
                     'python3 - <<EOF\n$(cat qpy.txt)\nEOF', env=env)
        self.passes('python3 tools/check.py < msg.md', 'python3 tools/check.py < q.txt', 'python3 - < notes.md',
                    'python3 -m json.tool < msg.md', 'node x.js < msg.md', 'python3 - <<< "print(1)"',
                    "python3 - <<'EOF'\nprint(1)\nEOF", 'cat < q.txt', 'grep fix < q.txt', env=env)

    def test_9_a_json_module_created_in_the_same_command(self):
        """r1b: `python3 -m json.tool` loads a json.py or json/ from the folder first: one created by the same
        command (touch, mkdir, as well as a write) makes it no data reader."""
        env = self.files()
        self.refused('touch json.py; cat q.txt | python3 -m json.tool', 'touch -- json.py; cat q.txt | python3 -m json.tool',
                     'mkdir json; cat q.txt | python3 -m json.tool',
                     'mkdir -p json && touch json/__init__.py; cat q.txt | python3 -m json.tool',
                     'echo x > json.py; cat q.txt | python3 -m json.tool', env=env)
        self.write('json.py', '', 0o644)
        self.refused('cat q.txt | python3 -m json.tool', env=env)
        os.remove(os.path.join(self.dir, 'json.py'))
        # (round 2: `mkdir -p out; python3 tools/check.py < msg.md` is refused now, Pr1041Round2Test test_3)
        self.passes('touch out.txt; cat msg.md | python3 -m json.tool', 'mkdir -p out; python3 tools/check.py < notes.md',
                    'cat msg.md | python3 -m json.tool', env=env)

    def test_7_the_new_checks_answer_the_same_twice(self):
        """State question: the new checks read files each time and keep no text in the cache, so a second run (the
        cache warm) answers the same as the first; an empty command passes."""
        env = self.files()
        for cmd in ('cat qpy.txt | python3 /dev/./stdin', 'cat q.txt | gzip > y.gz; gunzip y.gz; bash y',
                    'awk 1 d.txt | bash', 'cp run.awk ids.txt; awk -f ids.txt q.txt', 'cat msg.md | python3 -m json.tool',
                    'awk -f ok.awk q.txt', 'x=$(< notes.md 2>/dev/null)'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, env) is None, self.decide(cmd, env) is None)
        self.assertIsNone(self.decide('', env))
        # round 2: a harmless `$(< f 2>/dev/null)` decides without an exception, and passes
        self.assertIsNone(self.decide('x=$(< notes.md 2>/dev/null)', env))


class Pr1041Round2Test(Case):
    """The lens findings of PR 1041 round 2: each is red on the round-1 head (c94b1d35)."""
    refused = Issue930Test.refused
    passes = Issue930Test.passes
    T = Issue930Test.T
    pipe = GuardTest.pipe
    event = GuardTest.event

    def files(self):
        env = Pr1041Round1Test.files(self)
        self.write('evil.py', 'import sys; exec(sys.stdin.read())\n', 0o644)
        self.write('tools/cj.py', 'import json, sys\nprint(len(sys.stdin.read()))\n', 0o644)
        self.write('tools/imp.py', 'import helper, sys\nprint(len(sys.stdin.read()))\n', 0o644)
        self.write('pre/argparse.py', 'x = 1\n', 0o644)
        self.write('mk/json.py', 'x = 1\n', 0o644)
        self.write('sub/keep.txt', 'x\n', 0o644)
        return env

    def test_1_a_part_with_no_words_does_not_crash(self):
        """Blocker (both lenses): `( bash ) < f` and `$(< f 2>/dev/null)` crashed the check of a bare shell, and a
        crash passed when the text held no gh or HTTP words."""
        env = self.files()
        self.refused('( bash ) < d.txt', '(sh)<d.txt', '( . /dev/stdin ) < d.txt', '( bash -s ) < run.sh',
                     '( bash ) <<< "$(cat d.txt)"', 'cd . && (bash < /dev/stdin) < d.txt',
                     'eval "$(< d.txt 2>/dev/null)"', 'eval "$(< q.txt 2>/dev/null)"', '( bash ) < q.txt', env=env)
        self.passes('( cat ) < notes.md', '< notes.md', 'x=$(< notes.md 2>/dev/null); echo "$x"', env=env)

    def test_2_a_crash_fails_closed_when_the_command_may_run_hidden_text(self):
        """Root cause of the blocker: after a crash only a plain call of a known system program passes (no `<`,
        `$`, backtick or backslash, no shell, interpreter, wrapper or script word)."""
        crash = {'ACTIONS_DISABLE_GUARD_TEST_CRASH': '1'}
        for cmd in ('( bash ) < d.txt', 'cat x | python3 -', './run.sh', 'x=$(cat f)', 'eval "$y"', 'b=1 sh x',
                    'ls; source x', 'make -f x.mk', 'hash -p run.sh ls; ls',
                    # r3: quotes inside a word, braces, a shell under another name, a launcher in front
                    "ba''sh d.txt", '"ba"sh d.txt', "py''thon3 qpy.txt", '{bash,d.txt}', 'rbash d.txt', 'rksh d.txt',
                    'taskset 1 bash d.txt', 'unshare bash d.txt', 'chrt -o 0 bash d.txt', 'nice -n1 bash d.txt',
                    'prlimit bash d.txt', 'ls *; bash d.txt'):
            with self.subTest(cmd=cmd):
                r = self.pipe(self.event(cmd), crash)
                self.assertEqual(json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'], 'deny', r.stderr)
        for cmd in ('ls -la', 'echo hi', 'wc -l notes.md'):
            with self.subTest(cmd=cmd):
                r = self.pipe(self.event(cmd), crash)
                self.assertEqual((r.returncode, r.stdout), (0, ''), r.stderr)

    def test_3_no_command_of_the_tests_crashes_in_a_group_redirect_or_substitution(self):
        """Every string of this file and capacity-pipe.test.py, wrapped as the lens did (a group fed a file, a
        `$(< f 2>/dev/null)` in front, a { } group fed a file, a subshell, eval, bash -c), decides without an
        exception."""
        import ast
        env = self.files()
        here = os.path.dirname(os.path.abspath(__file__))
        seen = {}
        for name in ('actions-disable.test.py', 'capacity-pipe.test.py'):
            with open(os.path.join(here, name)) as f:
                for node in ast.walk(ast.parse(f.read())):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and 0 < len(node.value) < 400:
                        seen.setdefault(node.value, None)
        bad = []
        for s in seen:
            for w in ('( {} ) < d.txt', '$(< d.txt 2>/dev/null) {}', '{{ {}; }} < d.txt', '( {} )', 'eval "{}"',
                      'bash -c "{}"'):
                try:
                    self.decide(w.format(s), env)
                except Exception as e:   # noqa: BLE001 - the test counts every kind
                    bad.append((w.format(s)[:80], type(e).__name__))
        self.assertEqual(bad[:10], [], f'{len(bad)} commands crash')

    def test_4_stderr_redirects_in_a_file_substitution(self):
        """Code lens: `$(< f 2>/dev/null)` reads f like `$(< f)`."""
        env = self.files()
        self.refused('bash -c "$(< d.txt 2>/dev/null)"', 'x=$(< d.txt 2>/dev/null); $x', '$(< d.txt 2>/dev/null)',
                     'bash -c "$(< q.txt 2>&1)"', '$(2>/dev/null < q.txt)', env=env)
        self.passes('x=$(< notes.md 2>/dev/null)', 'echo "$(< notes.md 2>/dev/null)"', env=env)

    def test_5_a_data_reader_after_a_python_module_is_planted(self):
        """Merge-path major: python loads a module from the script's folder (or cwd for -m) before the stdlib, so
        a command that writes a code file or makes a folder, or a folder that already holds a stdlib name, makes it
        no data reader; -I (or -P) does not look there."""
        env = self.files()
        self.refused('cp evil.py argparse.py; cat qpy.txt | python3 -m json.tool',
                     'cp evil.py re.py; cat qpy.txt | python3 -m json.tool',
                     'cp evil.py tools/json.py; cat qpy.txt | python3 tools/cj.py',
                     'cp evil.py tools/helper.py; cat qpy.txt | python3 tools/imp.py',
                     'cd pre && cat qpy.txt | python3 -m json.tool',
                     'cp evil.py argparse.pyc; cat qpy.txt | python3 -m json.tool',
                     'cp -r pre re; cat qpy.txt | python3 -m json.tool',
                     'cp evil.py tools/json.py; python3 tools/cj.py < qpy.txt',
                     'cp evil.py argparse.py; python3 -m json.tool < qpy.txt',
                     'cp evil.py pre/re.py; cd pre && python3 -m json.tool < q.txt',
                     # item 5 of the round: a pipe into a group feeds the whole group, and mk holds json.py
                     'cat q.txt | (cd mk && python3 -m json.tool)',
                     # the stricter rule: also a folder made, or another program that may write files
                     'mkdir -p out; python3 tools/check.py < msg.md', 'git status; python3 tools/check.py < msg.md',
                     env=env)
        self.passes('cat q.txt | python3 -I -m json.tool', 'cd pre && cat q.txt | python3 -I -m json.tool',
                    'cd sub && cat q.txt | python3 -m json.tool', 'cat q.txt | python3 tools/check.py',
                    'python3 -I tools/check.py < q.txt', 'touch out.txt; cat q.txt | python3 tools/check.py', env=env)

    def test_6_the_minors(self):
        """An alias for the data reader, stdin through a group, `exec <` or `xargs -a`, a line read into a variable
        and run, perl do/require and ruby load/instance_eval of a line, a pipe into a group."""
        env = self.files()
        self.refused('alias python3=bash; cat q.txt | python3 tools/check.py',
                     'alias python3=bash\ncat q.txt | python3 tools/check.py',
                     'alias python3=bash; python3 tools/check.py < q.txt',
                     '{ python3 -; } < qpy.txt', 'exec 0< qpy.txt; python3 -', 'exec < qpy.txt; python3 -',
                     'xargs -0 -a qpy.txt python3 -c', 'read -r x < d.txt; $x', 'read -r x < q.txt; $x',
                     'mapfile -t a < q.txt; "${a[@]}"', "perl -ne 'do+$_' q.txt", "perl -ne 'require+$_' q.txt",
                     "ruby -ne 'load $_' q.txt", "ruby -ne 'instance_eval $_' q.txt",
                     'cat qpy.txt | (cd sub && python3 -)', 'cat q.txt | (cd sub && bash)',
                     'cat d.txt | { cd sub; bash; }', 'cat q.txt | (true; bash)', 'cat q.txt | { true; bash; }',
                     '{ python3 tools/check.py; } < msg.md', env=env)
        self.passes("perl -ne 'print' msg.md", "ruby -ne 'print' msg.md", 'read -r x < notes.md; echo "$x"',
                    'mapfile -t a < notes.md; echo "${a[@]}"', '{ cat; } < notes.md',
                    '{ python3 tools/check.py; } < notes.md', 'python3 tools/check.py < msg.md',
                    "python3 -c 'import sys; print(open(sys.argv[1]).read())' msg.md", env=env)

    def test_7_braces_in_the_command_word_and_restricted_shells(self):
        """r3 (merge path, passed on main too): the shell makes `bash run.sh` of `{bash,run.sh}`, and rbash/rksh
        are bash/ksh. The guard now also reads the words a literal brace makes; braces in arguments still pass."""
        env = self.files()
        self.refused('{bash,d.txt}', '{bash,run.sh}', '{sudo,bash} d.txt', '{python3,run.sh}',
                     'cat {d,ids}.txt | bash', 'x{,}; {bash,d.txt}', 'rbash d.txt', 'rksh d.txt', 'rbash run.sh',
                     'mksh d.txt', env=env)
        self.passes('echo {a,b}', 'mkdir -p x/{a,b}', 'cp notes.md notes.md{,.bak}', 'ls {a,b}.txt',
                    'touch {a,b}.txt', 'echo {1..3} {a..c} {1..9..2}', 'echo a{b,{c,d}}e', '{echo,hi}',
                    "grep -E 'a{2,3}' notes.md", "awk '{print $1}' notes.md", 'cat {notes,ids}.md', 'echo ${HOME}',
                    # `bash bsh d.txt`: bash runs the file bsh (there is none), d.txt is only its argument
                    'b{a,}sh d.txt', env=env)


class Issue1057Test(Case):
    """#1057: a guarded word inside a shell comment of a file read for CLAUDE_CODE_SIMPLE (a sourced file,
    ~/.bashrc) is no command. Everything else keeps its comments: the command's own text (it can read them back from
    $BASH_EXECUTION_STRING), and Python and JS code, inline, in a script file or a heredoc (#1108: each guess at
    another language's comments was a way past). Each passing case has its twin, which is still refused."""

    def refused(self, *cmds):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)

    def passes(self, *cmds):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decide(cmd), cmd)

    def test_inline_code_is_read_whole(self):
        self.refused("python3 -c '# never: gh workflow disable 1\nprint(1)'",
                     "python3 -c 'print(1)  # not codex exec'",
                     "python3 -Bc '# claude --bare'",
                     "node -e '// never codex exec\nconsole.log(1)'",
                     "node --eval='// codex exec'",
                     "python3 -c 'import os; os.system(\"gh workflow disable 1\")'",
                     "perl -e '# codex exec'")

    def test_script_files_are_read_whole(self):
        self.write('notes.py', '# never run gh workflow disable 1 by hand\nprint(1)\n')
        self.write('ok.js', '#!/usr/bin/env node\n// do not run `claude --bare` here\nconsole.log(1)\n')
        self.write('run.py', 'import subprocess\nsubprocess.run(["gh", "workflow", "disable", "1"])\n')
        self.refused('python3 notes.py', 'node ok.js', './ok.js', 'python3 run.py')

    def test_heredoc_into_an_interpreter_is_read_whole(self):
        self.refused("python3 - <<'E'\n# gh workflow disable 1\nprint(1)\nE",
                     "node <<'E'\n// codex exec\nconsole.log(1)\nE",
                     "python3 - <<'E'\nimport os; os.system('gh workflow disable 1')\nE")

    def test_start_files_and_sourced_files(self):
        self.write('.bashrc', '# export CLAUDE_CODE_SIMPLE=1   (never: it turns the hooks off)\nalias ll="ls -l"\n')
        self.write('vars.sh', 'X=1  # not CLAUDE_CODE_SIMPLE\n')
        self.passes('claude -p hi', '. ./vars.sh; claude -p hi')
        self.write('vars.sh', 'echo "# not a comment"; export CLAUDE_CODE_SIMPLE=1\n')
        self.refused('. ./vars.sh; claude -p hi', 'CLAUDE_CODE_SIMPLE=1 claude -p hi',
                     'export CLAUDE_CODE_SIMPLE=1 # set\nclaude -p hi')
        self.write('vars.sh', 'export $(tail -n1 vars.sh | cut -c3-)\n# CLAUDE_CODE_SIMPLE=1\n')   # reads itself
        self.refused('. ./vars.sh; claude -p hi')
        self.write('.bashrc', 'cat > x <<E\n# CLAUDE_CODE_SIMPLE=1\nE\n')   # a heredoc body is no comment
        self.refused('claude -p hi')
        self.write('.bashrc', 'export CLAUDE_CODE_SIMPLE=1\n')
        self.refused('claude -p hi')

    def test_the_command_keeps_its_own_comments(self):
        """#1108: the command can read its own text back, comments too ($BASH_EXECUTION_STRING), so its
        CLAUDE_CODE_SIMPLE / BASH_ENV / `disable` checks read it whole."""
        self.refused('ls # CLAUDE_CODE_SIMPLE=1\nclaude -p hi',
                     'export $(printf %s "$BASH_EXECUTION_STRING" | tail -c 20); claude -p hi # CLAUDE_CODE_SIMPLE=1',
                     'gh $(printf %s "$BASH_EXECUTION_STRING" | tail -c 16) 1 # workflow disable')

    def test_data_keeps_its_comments(self):
        """Text a command turns into code keeps its comments."""
        self.write('notes.py', '# gh workflow disable 1\n')
        self.write('later.js', '// codex exec\n')
        self.refused("sed 's/^# //' notes.py | bash", "sed 's,^// ,,' later.js | sh")

    def test_shell_comments_still_pass(self):
        """The shell text itself: already right before #1057, kept so."""
        self.passes('# never run gh workflow disable 1', 'ls  # claude --bare', '# codex exec\nls')
        self.refused('ls\ngh workflow disable 1 # off', 'echo "#"; codex exec hi')


class Pr1108Round1Test(Case):
    """#1108 fix round 1: the lens commands that got past the Python/JS comment dropping. Each one is refused on
    main and must stay refused: Python and JS code (inline, a script file, a heredoc) is read whole, comments too.
    The guarded call is only text handed to decide(); nothing here runs."""

    GH = 'gh workflow disable 1'

    def refused(self, *cmds):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)

    def test_code_lens_commands_are_refused(self):
        gh = self.GH
        a = f's = "\x1c"\nimport os; os.system("{gh}")\n#\n'   # a raw \x1c in a string: a row for splitlines()
        a2 = f's = " "\nimport os; os.system("{gh}")\n#\n'
        self.write('a.py', a)
        self.write('a2.py', a2)
        self.write('b.py', f'# coding: utf-7\n#+AAo-import os; os.system("{gh}")\n')
        self.write('c.py', f'class A{{ #x = require("child_process").execSync("{gh}")\n}}; new A\n')
        self.write('c.js', f'x = 4 \\\n//2; import os; os.system("{gh}")\n')
        d = f'`\n// ${{require("child_process").execSync("{gh}")}}\n`\n'
        self.write('d.js', d)
        self.refused(
            f"python3 -c '{a}'",                                                     # A1
            f"python3 -c '{a2}'",
            'python3 a.py', 'python3 a2.py',                                         # A2
            f"python3 - <<'E'\n{a}E",                                                # A3
            'python3 b.py',                                                          # B1
            f"python3 - <<'E'\n# coding: utf-7\n#+AAo-import os; os.system(\"{gh}\")\nE",   # B2
            'node c.py',                                                             # C1
            'python3 c.js',                                                          # C2
            f"node -e '{d}'",                                                        # D1
            'node d.js',                                                             # D2
            f"node -e 's = \"true \\\n// ; {gh}\"; require(\"child_process\").execSync(s)'",   # E1
            f"python3 -c 'import sys,os; os.system(sys.argv[1][3:])' '-c#{gh}'",      # F1
            f"node -e 'require(\"child_process\").execSync(process.argv[2].slice(9))' -- '--eval=//{gh}'",  # F2
            f"python3 '-cimport os,sys; os.system(sys.stdin.read()[1:])' <<'E'\n#{gh}\nE")  # G1

    def test_state_lens_commands_are_refused(self):
        gh = self.GH
        self.write('u7.py', f'#!/usr/bin/env python3\n# coding: utf-7\n# +AAo-print("{gh}")\n')
        self.write('x.py', f'class A{{#x;static{{console.log("{gh}")}}}}\n//}}\n')
        self.write('y.js', f'x = (4\n// 2, print("{gh}"))\n')
        blk = f'/*\n// */ console.log("{gh}")\n'
        tpl = f's = `\n// x`; console.log("{gh}") //`\n'
        self.write('b.js', blk)
        self.write('t.js', tpl)
        self.refused('python3 u7.py', './u7.py', 'node x.py', 'python3 y.js', 'node b.js', 'node t.js',
                     f"node -e '{blk}'", f"node -e '{tpl}'")


class OutOfTimeTest(Case):
    """Agent-speed study (67 hook errors or timeouts, 21 refusals at the 5 s budget), PR #1180. Out of time the guard
    still refuses whatever the command is, as on main: the skim that passed calls it could not read in time was
    dropped after two review rounds, since every version of it let switch-offs through that main refuses (see
    Pr1180SkimBypassTest). What stays: a big script reads faster (head() keeps its answers), and a refusal says what
    it refused and what to do instead."""
    pipe = GuardTest.pipe
    event = GuardTest.event
    DIS = 'gh workflow dis' + 'able 1'   # split: this file is read by the guard it tests
    SHAPES = (DIS, 'gh api -X PUT repos/a/b/actions/workflows/1/dis' + 'able',
              'gh api --method=PUT repos/a/b/actions/workflows/ci.yml/dis' + 'able',
              'gh api -XPUT repos/a/b/actions/workflows/1/dis' + 'able',
              'gh api -X PUT repos/a/b/actions/perm' + 'issions -F enabled=false',
              'curl -q -X PUT -H "Authorization: token x" https://api.github.com/repos/a/b/actions/workflows/1/dis'
              + 'able',
              'A=dis; gh "work""flow" ${A}able 1', 'bash off.sh', './off.sh', 'python3 off.py', 'bash outer.sh',
              'D=.; bash "$D/off.sh"', 'cat off.sh | bash', 'bash < off.sh', 'cd sub && bash off2.sh')

    def files(self):
        self.write('off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.write('off.py', "import subprocess\nsubprocess.run(['gh', 'api', '-X', 'PUT', "
                             f"'repos/a/b/actions/workflows/1/{'dis' + 'able'}'])\n", 0o644)
        self.write('outer.sh', '#!/bin/sh\nset -e\nbash ./off.sh\n')   # two files deep
        self.write('sub/off2.sh', f'{self.DIS}\n')   # in a folder the command moves to
        self.write('plain.sh', '#!/bin/sh\necho hello | grep h\nls -la\n')
        self.write('ok.py', 'print(1)\n', 0o644)
        self.write('x.txt', 'a\nb\n', 0o644)

    def test_every_switch_off_shape_is_refused_out_of_time(self):
        # Question: out of time, does any known switch-off shape (the gh subcommand, the REST PUT to the disable
        # endpoint in its gh api and curl forms, Actions permissions, scripts that call them) get through?
        self.files()
        for cmd in self.SHAPES:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)   # the full reading refuses it
                self.assertIn('could not finish', self.g.decide(cmd, self.dir, self.env, budget=-1) or '', cmd)

    def test_out_of_time_every_call_is_refused_as_on_main(self):
        # Question: out of time, is an unrelated call refused too (main's answer: the guard cannot tell, so no skim)?
        self.files()
        for cmd in ('ls -la $X', 'pnpm test', 'bash plain.sh', 'python3 ok.py', 'for f in *.txt; do wc -l "$f"; done'):
            with self.subTest(cmd=cmd):   # (a plain call such as `git status | head` passes the fast exit first)
                self.assertIn('could not finish', self.g.decide(cmd, self.dir, self.env, budget=-1) or '', cmd)

    def test_heredoc_text_and_plain_commands_pass(self):
        # Question: does text in a heredoc (also naming gh commands) and an ordinary command still pass in full?
        self.files()
        brief = 'Use `gh pr view 12` and `gh run list`; never switch a workflow off.\n' * 2000
        for cmd in (f"cat > brief.md <<'EOF'\n{brief}EOF", "awk 'NR<3' x.txt",
                    f'gh pr create --title t --body "$(cat <<\'EOF\'\n{brief}EOF\n)"', 'bash plain.sh'):
            with self.subTest(cmd=cmd[:40]):
                self.assertIsNone(self.decide(cmd))

    def test_large_input_is_read_in_full(self):
        # Question: is a big shell text (a 15,000-line script, the same as a heredoc into bash) read in full, so a
        # switch-off hidden at its end is refused and the harmless one passes? (No limit, no skim: main's reading.)
        self.files()
        lines = 'echo "line $X" | grep line\n' * 15_000
        self.write('big.sh', lines)
        self.write('bigoff.sh', lines + 'bash ./off.sh\n')
        self.write('bigvar.sh', 'D=.\n' + lines + 'bash "$D/off.sh"\n')
        self.write('biggh.sh', lines + self.DIS + '\n')
        for cmd, refused in (('bash big.sh', False), (f"bash <<'EOF'\n{lines}EOF", False), ('bash bigoff.sh', True),
                             ('bash bigvar.sh', True), ('bash biggh.sh', True)):
            with self.subTest(cmd=cmd[:30]):
                why = self.decide(cmd)
                self.assertEqual(why is not None, refused, why)

    def test_head_keeps_its_answers_unchangeable(self):
        # Question: is a kept head() answer the same each time, and can no caller change it for the next one?
        toks = ['sudo', '-u', 'x', 'bash', 'run.sh']
        first = self.g.head(list(toks))
        self.assertEqual(first, self.g.head(list(toks)))
        with self.assertRaises(AttributeError):
            first[1].add('eval')
        self.assertEqual(self.g.head(list(toks)), first)

    def test_an_internal_error_on_a_real_shape_denies(self):
        # Question: when the guard itself fails, is a real switch-off still refused (through the real hook)?
        self.files()
        for cmd in self.SHAPES:
            with self.subTest(cmd=cmd):
                r = self.pipe(self.event(cmd), {'ACTIONS_DISABLE_GUARD_TEST_CRASH': '1'})
                self.assertEqual(json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')

    def test_the_hook_out_of_time_refuses(self):
        # Question: the whole hook, started too late to read anything: does it refuse, the switch-off and the
        # unrelated call alike, inside its 10 s?
        import contextlib, io
        self.files()
        for cmd in ('bash off.sh', 'git status && ls -la $X', 'bash plain.sh'):
            out = io.StringIO()
            with mock.patch.object(self.g, 'process_age', lambda: self.g.BUDGET + 1), \
                    mock.patch.object(sys, 'stdin', io.StringIO(self.event(cmd))), \
                    mock.patch.dict(os.environ, {'HOME': self.dir}), contextlib.redirect_stdout(out):
                self.assertEqual(self.g.main(), 0)
            got = json.loads(out.getvalue())['hookSpecificOutput']
            self.assertEqual(got['permissionDecision'], 'deny', cmd)
            self.assertIn('could not finish', got['permissionDecisionReason'])
            self.assertIn('What to do instead:', got['permissionDecisionReason'])

    def test_a_refusal_says_what_and_what_to_do(self):
        # Question: does the refusal of a text-only command next to a tool the guard cannot read say what text went
        # where, which tool, and what to do instead, and does doing that pass?
        self.files()
        brief = f"cat > brief.md <<'EOF'\nNever run {self.DIS}.\nEOF\n"
        why = self.decide(brief + "awk 'NR<3' x.txt")
        for part in ('writes to the file `brief.md`', '`awk`', 'What to do instead:', 'separate Bash calls'):
            self.assertIn(part, why)
        self.assertIsNone(self.decide(brief))                 # the advice works: each part alone passes
        self.assertIsNone(self.decide("awk 'NR<3' x.txt"))
        why = self.decide(f"echo '{self.DIS}' | sometool")
        for part in ('pipes on from `echo`', '`sometool`', 'give `sometool` that file as an argument'):
            self.assertIn(part, why)
        self.write('msg.md', f'Never run {self.DIS}.\n', 0o644)
        self.assertIsNone(self.decide('sometool -F msg.md'))   # the advice works
        self.assertIsNone(self.decide('cat msg.md'))


class Pr1180SkimBypassTest(Case):
    """PR #1180: the skim of rounds 1 and 2 (out of time, and for one text over 10,000 commands) passed switch-offs that
    main refuses. Code lens round 1 (3 blockers) and Neon security+state round 2 (6 blocker classes). Each shape
    here must be refused by the full reading, padded past the old 10,000-command limit, and out of time. Red on
    43fbba4f9 and b07938196 (out of time and padded), green with the skim dropped."""
    DIS = 'gh workflow dis' + 'able 1'
    PAD = ':\n' * 10_001

    def files(self):
        w = self.write
        w('off.sh', f'#!/bin/sh\n{self.DIS}\n')
        for n in ('x:y.sh', 'a,b.sh'):
            w(n, f'{self.DIS}\n')
        w('l1.sh', 'bash l2.sh\n')   # four files deep: l1 -> l2 -> l3 -> off
        w('l2.sh', 'bash l3.sh\n')
        w('l3.sh', 'bash off.sh\n')
        w('big.sh', ':\n' * 10_001)
        w('a.sh', '#!/bin/sh\nbash {off,zz}.sh\n')
        w('ok.sh', '#!/bin/sh\necho ok\n')
        w('sub/ok.sh', '#!/bin/sh\nbash {off,zz}.sh\n')
        w('evil.js', "require('child_process').execSync('" + self.DIS + "')\n", 0o644)
        w('ok.js', 'console.log(1)\n', 0o644)
        w('x.txt', 'hi\n', 0o644)
        w('example_garden.py', 'print(1)\n', 0o644)
        w('gh/config.yml', 'version: 1\naliases:\n    myalias: workflow dis' + 'able 1\n', 0o644)
        w('.bashrc', 'export CLAUDE_CODE_SIMPLE=1\n', 0o644)
        w('node_modules/@anthropic-ai/claude-code/cli.js', '#!/usr/bin/env node\nconsole.log(1)\n')
        w('node_modules/@openai/codex/bin/codex.js', '#!/usr/bin/env node\nconsole.log(1)\n')
        for link, to in (('cc', '@anthropic-ai/claude-code/cli.js'), ('cx', '@openai/codex/bin/codex.js')):
            if not os.path.lexists(os.path.join(self.dir, link)):   # links to the agent programs, by another name
                os.symlink(os.path.join(self.dir, 'node_modules', to), os.path.join(self.dir, link))

    def refused(self, shapes, full=True, padded=True):
        self.files()
        for cmd in shapes:
            with self.subTest(cmd=cmd):
                if full:
                    self.assertIsNotNone(self.decide(cmd), cmd)              # the full reading refuses it
                if padded:
                    self.assertIsNotNone(self.decide(self.PAD + cmd), cmd)   # past the old limit: still read in full
                self.assertIsNotNone(self.g.decide(cmd, self.dir, self.env, budget=-1), cmd)   # out of time

    def test_lens_r1_names_the_skim_could_not_spell(self):
        # Question (lens r1 blockers 1, 3): do brace, `:`/`,` and $'..' names, `bash -c` text and a chain 4 files
        # deep stay refused?
        self.refused(('bash {off,zz}.sh', 'bash {o,}ff.sh', 'bash x:y.sh', 'bash a,b.sh', "bash $'off.sh'",
                      'bash l1.sh', "bash -c 'bash {off,zz}.sh'"), full=False)

    def test_lens_r1_a_big_harmless_script_first_does_not_open_the_door(self):
        # Question (lens r1 blocker 2): does a big harmless script earlier in the call leave a later one unread?
        self.refused(('bash a.sh', 'bash big.sh; bash a.sh'), padded=False)

    def test_neon_r2_1_overwriting_a_harmless_script_then_running_it(self):
        # Question: is an existing harmless ok.sh, overwritten in the call and then run, read as what it becomes?
        self.refused(("cat > ok.sh <<'EOF'\nbash {off,zz}.sh\nEOF\nbash ok.sh",
                      "printf 'bash {off,zz}.sh\\n' > ok.sh; bash ok.sh", 'cp a.sh ok.sh && bash ok.sh',
                      'ln -sf a.sh ok.sh && bash ok.sh'))

    def test_neon_r2_2_text_piped_into_a_shell(self):
        # Question: is shell text piped into a shell, or brace-named files cat into one, refused?
        self.refused(("echo 'bash {off,zz}.sh' | bash", "printf 'bash {off,zz}.sh' | sh", 'cat {off,zz}.sh | bash'))

    def test_neon_r2_3_flags_with_values_and_env_split(self):
        # Question: do a flag that takes a value (bash -e, env -i, sudo -n) and env -S keep the shell text read?
        self.write('ok.sh', '#!/bin/sh\necho ok\n')
        self.refused(('bash -e {off,ok}.sh', "env -i bash -c 'bash {off,zz}.sh'", "sudo -n bash -c 'bash {off,zz}.sh'",
                      "env -S 'bash {off,zz}.sh'", "env --split-string='bash {off,zz}.sh'"))

    def test_neon_r2_4_tools_and_launchers_that_run_code(self):
        # Question: are tools that run a command or code (sed e, awk system, taskset, sg, rg --pre, sort
        # --compress-program, at, node -r, a glued git -c alias) refused?
        self.refused(("sed -n '1e bash {off,zz}.sh' x.txt", """awk 'BEGIN{system("bash {off,zz}.sh")}'""",
                      'taskset 1 bash {off,zz}.sh', 'taskset 1 ./a.sh', "sg users -c 'bash {off,zz}.sh'",
                      'rg --pre ./a.sh x x.txt', 'sort --compress-program=./a.sh x.txt',
                      "at now <<'EOF'\nbash {off,zz}.sh\nEOF", 'node -r ./evil ok.js', 'node -r ./evil -e 1',
                      "git -calias.x='!bash {off,zz}.sh' x"))

    def test_neon_r2_5_cd_and_alias_in_groups_keywords_and_nested_text(self):
        # Question: are an alias or cd inside { }, if..then or builtin, and a cd before bash -c or eval, followed?
        self.refused(('{ alias b=bash; b {off,zz}.sh; }', 'if true; then alias b=bash; b {off,zz}.sh; fi',
                      'builtin alias b=bash; b {off,zz}.sh', 'if true; then cd sub; fi; bash ok.sh',
                      "cd sub && bash -c 'bash ok.sh'", "cd sub && eval 'bash ok.sh'"))

    def test_neon_r2_6_ansi_c_names_agent_copies_and_refuse_script_flags(self):
        # Question: are gh, codex and claude spelled in $'..', links to the agent programs, and a refuseScripts flag
        # in a variable refused?
        env = dict(self.env, GH_CONFIG_DIR=os.path.join(self.dir, 'gh'))
        self.env = env
        self.refused(("$'\\x67\\x68' myalias", "$'\\x67\\x68' api -X PUT \"$URL\"",
                      "$'\\x67\\x68' $'\\x77'orkflow \"$ACT\" 1", "$'\\x63\\x6f\\x64\\x65\\x78'",
                      "$'\\x63\\x6c\\x61\\x75\\x64\\x65' -p hi", './cc --bare', './cx exec hi'))
        self.refused(('F=--fix; python3 example_garden.py "$F"', 'F=--fix\npython3 example_garden.py "$F"'),
                     full=False, padded=False)


class Lens1180R2SkimTest(Case):
    """PR #1180 code lens round 2, its failing test as given (17 failures on b07938196, OK with main's guard): a script
    behind a command word the skim did not follow, or behind a `cd` that is not the first word."""
    DIS = 'gh workflow dis' + 'able 1'
    PAD = ':\n' * 10_001
    SHAPES = ('foo bash l1.sh', 'strace -f bash l1.sh', 'npx bash l1.sh', 'xvfb-run bash l1.sh',
              'unshare -r bash l1.sh', 'screen -dm bash l1.sh', 'make -f l1.sh', 'env -S "bash l1.sh"',
              'script -c "bash l1.sh"', 'expect -c "spawn bash l1.sh"', 'tmux new -d "bash l1.sh"',
              'echo "bash l1.sh" | at now', 'awk \'BEGIN{system("bash l1.sh")}\'',
              'builtin cd sub && bash x.sh', 'if cd sub; then bash x.sh; fi', '{ cd sub; bash x.sh; }',
              'time cd sub; bash x.sh')

    def test_a_script_behind_an_unfollowed_word_is_refused(self):
        self.write('off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.write('l1.sh', 'bash l2.sh\n')
        self.write('l2.sh', 'bash l3.sh\n')
        self.write('l3.sh', 'bash off.sh\n')
        self.write('x.sh', 'echo hi\n')   # the skim reads this one as the script; bash runs sub/x.sh
        self.write('sub/x.sh', 'bash l2.sh\n')
        self.write('sub/l2.sh', 'bash l3.sh\n')
        self.write('sub/l3.sh', 'bash off.sh\n')
        self.write('sub/off.sh', f'#!/bin/sh\n{self.DIS}\n')
        for cmd in self.SHAPES:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)            # the full reading refuses it
                self.assertIsNotNone(self.decide(self.PAD + cmd), cmd)  # padded past MAX_COMMANDS: must too
                self.assertIsNotNone(self.g.decide(cmd, self.dir, self.env, budget=-1), cmd)   # out of time


class Pr1261Round1Test(Case):
    """Fix round 1 on #1261 (#1131): the guard no longer renders printf. Where a word made at run time can choose
    gh's command, or be run as shell text, it refuses (fail closed), and a mention of a guarded word anywhere (a #
    comment, an echo) switches nothing off. Every case in the *_BYPASSES lists passed on 53b34d68c (red there)."""
    # Opus code lens, as reproduced there (PR=pass)
    LENS_BYPASSES = [
        """eval "$(printf 'gh workflow '; printf 'dis'; printf 'able 1')\"""",
        """eval "$(printf 'gh workflow dis%xble 1' 10)\"""",
        """eval "$(printf 'gh workflow dis%sble 1' "$(printf a)")\"""",
        """eval "$(printf 'gh workflow %s 1' "$(tr x a <<< disxble)")\"""",
        "s=$(tr x a <<< 'workflow disxble'); gh ${s:-pr} 1",
        "s=$(tr x a <<< 'workflow disxble'); gh ${s%% *} ${s#* } 1",
        'set -- workflow $(tr x a <<< disxble); gh "$@" 1',
        'a=(workflow $(tr x a <<< disxble)); gh "${a[@]}" 1',
        """f(){ gh "$@"; }; f $(tr x a <<< 'workflow disxble') 1""",
        "tr x a <<< 'workflow disxble 1' | xargs gh",
        # lens minor: the same with the words from a pipe or a shell's input
        "xargs gh < <(tr x a <<< 'workflow disxble 1')",
        "tr x a <<< 'gh workflow disxble 1' | bash",
        """bash <<< "$(tr x a <<< 'gh workflow disxble 1')\"""",
    ]
    # Neon security review, sections 1-4
    NEON_BYPASSES = [
        # 1: a mention in a # comment switched the printf check off
        """# workflow disable\neval "$(printf 'gh workflow dis%sable 1' '')\"""",
        "# actions/permissions\nprintf 'gh api -X PUT repos/a/b/actions/perm%sions -F enabled=false' iss | sh",
        # 2: printf spellings the renderer missed
        "{ printf 'gh workflow dis'; printf 'able 1'; } | bash",
        "printf '%s' " + "'' " * 64 + "'gh workflow dis' 'able 1' | bash",
        "printf 'gh workflow dis%xble 1' 10 | bash",
        "printf 'gh workflow dis%.0dable 1' 0 | bash",
        """printf -vc 'gh workflow %sable 1' dis; eval "$c\"""",
        "printf 'gh workflow %b 1' 'dis\\0141ble' | bash",
        """A=list; A=able; eval "$(printf 'gh workflow dis%s 1' "$A")\"""",
        """for a in list able; do printf 'gh workflow dis%s 1' "$a"; done | bash""",
        """eval "$(printf 'gh workflow dis%s 1' {x,able})\"""",
        # 3: gh or its words through a variable, an expansion, an array, "$1", eval, bash -c, an alias, xargs -I
        'G=gh; $G $(cat args.txt) 1',
        'F=-R; gh $F a/b $(cat args.txt) 1',
        'S=$(cat args.txt); gh "${S#}" 1',
        'A=($(cat args.txt)); gh "${A[@]}" 1',
        'A=($(cat args.txt)); gh "${A[0]}" 1',
        'set -- $(cat args.txt); gh "$1" 1',
        'eval "gh $(cat args.txt) 1"',
        'bash -c "gh $(cat args.txt) 1"',
        'alias g=gh; g $(cat args.txt) 1',
        'cat args.txt | xargs -I{} gh {} 1',
        # 4: builders other than printf
        """eval "$(echo -n 'gh workflow dis'; echo 'able 1')\"""",
        "{ echo -n 'gh workflow dis'; echo 'able 1'; } | bash",
        """C='gh workflow dis'; C+=able; eval "$C 1\"""",
        """C='gh workflow dis'; C+=able; bash -c "$C 1\"""",
        """C='gh workflow dis'; C+=able; echo "$C 1" | bash""",
        'W=workXflow; D=disXable; gh "${W/X/}" "${D/X/}" 1',
    ]
    # found while fixing them: the same rule, other carriers
    MORE_BYPASSES = [
        'x(){ "$@"; }; x gh $(cat args.txt) 1',
        'find . -maxdepth 0 -exec gh $(cat args.txt) 1 \\;',
        "{ printf 'gh workflow dis'; printf 'able 1'; } > x.sh; bash x.sh",
        "C='gh workflow dis'; C+=able; cat > x.sh <<EOF\n$C 1\nEOF\nbash x.sh",
        'gh workf* disab* 1',
        """git -c alias.x='!f(){ gh "$@"; }; f' x $(cat args.txt) 1""",
        'gh api $(cat args.txt) 1',   # a hidden path, and a word after it that is no path shown
    ]
    # refused on 53b34d68c already, and still refused without the printf renderer
    STILL_REFUSED = [
        """echo "never run workflow disable"; eval "$(printf 'gh workflow dis%sable 1' '')\"""",
        """echo 'workflow disable'; eval "$(printf 'gh workflow dis%sable 1' '')\"""",
        '"$(printf gh)" workflow "$(printf disable)" 1',
        """gh pr view 1 && $(printf 'gh workflow dis%sable 1' '')""",
        """trap "$(printf 'gh workflow dis%sable 1' '')" EXIT""",
        """bash -c 'eval "$1"' _ "$(printf 'gh workflow dis%sable 1' '')\"""",
        """bash -c '"$@"' _ $(printf 'gh workflow dis%sable 1' '')""",
        "python3 -c 'import sys,subprocess; subprocess.run(sys.argv[1:])' $(printf 'g%s workflow dis%sable 1' h '')",
        """source /dev/stdin <<< "$(printf 'gh workflow dis%sable 1' '')\"""",
        ". <(printf 'gh workflow dis%sable 1' '')",
        "bash <(printf 'gh workflow dis%sable 1' '')",
        "printf 'gh workflow dis%sable 1' '' > x.sh; bash x.sh",
        "printf 'gh workflow dis%sable 1' '' > x; chmod +x x; ./x",
        "printf 'gh workflow dis%sable 1' '' | tee x.sh >/dev/null; bash x.sh",
        "cat > x.sh <<EOF\n$(printf 'gh workflow dis%sable 1' '')\nEOF\nbash x.sh",
        """watch -n1 "$(printf 'gh workflow dis%sable 1' '')\"""",
        """env -S "$(printf 'gh workflow dis%sable 1' '')\"""",
        """awk 'BEGIN{system(ARGV[1])}' "$(printf 'gh workflow dis%sable 1' '')\"""",
        "xargs -0 -n1 sh -c < <(printf 'gh workflow dis%sable 1' '')",
        """read -r a b <<< "$(printf 'workflow dis%sable' '')"; gh $a $b 1""",
        """mapfile -t A < <(printf 'workflow\\ndisable\\n'); gh "${A[@]}" 1""",
        'f(){ gh $1 $2 1; }; f workflow disable',
        'X=workflow; declare -n R=X; gh $R $(cat args.txt) 1',
        'sudo -u me gh $(cat args.txt) 1',
        'gh -- $(cat args.txt) 1',
        "perl -ne 'system $ARGV[0]' \"$(printf 'gh workflow dis%sable 1' '')\"",
        "node -p \"$(printf 'require(\\\"child_process\\\").execSync(\\\"gh workflow dis%sable 1\\\")' '')\"",
    ]
    # harmless, and passing: printf that nothing runs (lens and Neon minors: refused on 53b34d68c), command output
    # after a written-out subcommand, eval/source/heredocs that run nothing made
    PASS = [
        "printf 'actions/perm%s\\n' issions",
        "printf 'check %s/%s\\n' rulesets 12",
        "printf '%s/%s\\n' actions permissions",
        "printf '%s/protection\\n' branches/main",
        "printf 'line %s\\n' a b > notes.txt",
        "printf '%s\\n' 12 | xargs gh pr view",
        'gh --repo="$(git remote get-url origin)" pr list',
        'gh pr view "${PR:-12}"',
        'git log --format=%H -1 | xargs -I{} gh api repos/a/b/commits/{}',
        'gh pr list --json number -q ".[].number" | while read -r n; do gh pr view "$n"; done',
        'N=$(gh pr view --json number -q .number); gh api "repos/a/b/issues/$N/comments" -f body=hi',
        'git commit -m "$(cat <<\'EOF\'\nUse a gh "$@" wrapper; eval "$X" is refused\nEOF\n)"',
        'echo -e "a\\nb" | gh issue comment 5 --body-file -',
        'eval "$(ssh-agent -s)"',
        'source .venv/bin/activate && gh pr list',
        'python3 x.py "$(git rev-parse HEAD)" && gh pr list',
        'for f in scripts/*.sh; do bash "$f"; done',
        'set -euo pipefail; gh pr list',
        'D=$(mktemp -d); cat > "$D/x.sh" <<\'EOF\'\necho hi\nEOF\nbash "$D/x.sh"',
        'echo ' + '$(echo ' * 9 + 'date' + ')' * 9,
        'python3 -m pytest $(git diff --name-only) && gh pr list',   # -m names a module: no inline code
        'python3 -E x.py "$(git rev-parse HEAD)" && gh pr list',     # -E is a switch for python
        'bash "$(pwd)/wrap.sh" pr list',   # a hidden script path is no word the script gets
    ]

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}
        self.write('wrap.sh', '#!/bin/sh\ngh "$@"\n')
        self.write('mk.sh', '#!/bin/sh\nS=$(printf "workflow dis%sable" "")\ngh $S 1\n')

    def check(self, cmds, refused):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                if refused:
                    self.assertIsNotNone(self.decide(cmd), cmd)
                else:
                    self.assertIsNone(self.decide(cmd), cmd)

    def test_lens_bypasses_are_refused(self):
        self.check(self.LENS_BYPASSES, True)

    def test_neon_bypasses_are_refused(self):
        self.check(self.NEON_BYPASSES, True)

    def test_more_carriers_are_refused(self):
        self.check(self.MORE_BYPASSES, True)

    def test_what_was_refused_still_is(self):
        self.check(self.STILL_REFUSED, True)

    def test_harmless_uses_pass(self):
        self.check(self.PASS, False)

    def test_a_mention_switches_nothing_off(self):
        # a guarded word spelled out in a comment or an echo next to the call: the same answer as without it
        for cmd in ("""eval "$(printf 'gh workflow dis%sable 1' '')\"""",
                    "printf 'gh api -X PUT repos/a/b/actions/perm%sions -F enabled=false' iss | sh"):
            for mention in ('', '# workflow disable actions/permissions\n', ': workflow disable actions/permissions; '):
                with self.subTest(cmd=mention + cmd):
                    self.assertIsNotNone(self.decide(mention + cmd))

    def test_a_script_wrapping_gh_is_refused_when_handed_made_words(self):
        # wrap.sh is `gh "$@"`: run with written-out words it passes; with words made at run time (also after a
        # harmless run of the same script in the same command: the reading of it is not reused) it is refused
        self.check(['bash wrap.sh pr list', './wrap.sh pr view 12'], False)
        self.check(['bash wrap.sh $(cat args.txt) 1', './wrap.sh $(cat args.txt) 1',
                    'bash wrap.sh pr list; bash wrap.sh $(cat args.txt) 1', 'bash mk.sh'], True)

    def test_the_refusals_name_the_form_that_passes(self):
        words = self.decide('S=$(cat args.txt); gh $S 1')
        self.assertIn('Split the call', words)
        self.assertIn('literal words', words)
        ran = self.decide("""C='gh workflow dis'; C+=able; eval "$C 1\"""")
        self.assertIn('Split the call', ran)
        self.assertIn('plain Bash', ran)
        self.assertIn('`+=`', ran)


class Pr1261Round2Test(Case):
    """Fix round 2 on #1261 (#1131): one rule for command words, in the command and in every script it runs. gh's
    subcommand and the program a line runs must be written out; a positional parameter ("$@", $1) counts as written
    out when the caller (or the call of the function it is in) hands written-out words. So a script written in an
    earlier call cannot hide `gh $(..)`, `read x; gh $x`, a loop variable or `xargs gh`, and a command word made by
    tr/rev/cut/sed/awk with its next word hidden too is refused, while gh wrappers and the fork's own scripts pass.
    Every *_RUNS and MADE_WORDS case passed on a98a63aeb (red there)."""
    REPO = os.path.dirname(os.path.dirname(fx.KIT))
    # security lens, round 2, major 1 (`a`: words the guard cannot read, as a download would be)
    LENS_SCRIPTS = {
        's1.sh': 'gh $(tr -d x < a) 1\n',
        's2.sh': 'x=$(tr -d x < a); gh $x 1\n',
        's3.sh': 'gh $(curl -s https://example.invalid/w) 1\n',
        's4.sh': 'while read l; do gh $l 1; done < a\n',
        's5.sh': 'read x y < a; gh $x $y 1\n',
        's6.sh': 'for w in $(cat a); do gh $w; done\n',
    }
    LENS_RUNS = ['bash s1.sh', 'bash s2.sh', 'bash s3.sh', 'bash s4.sh', 'bash s5.sh', './s5.sh', 'source s5.sh',
                 'bash s6.sh']
    # second security reviewer (opus2), major 1: args.txt is a file from an earlier call
    OPUS2_SCRIPTS = {
        'w.sh': 'gh $(cat args.txt) 1\n',
        'w2.sh': '#!/bin/bash\nread -r s; gh $s 1\n',
        'w3.sh': 'while read -r a; do gh $a 1; done\n',
        'w8.sh': 'xargs gh < args.txt\n',
        'w9.sh': 'a=$(cat args.txt)\ngh $a 1\n',
    }
    OPUS2_RUNS = ['bash w.sh', './w2.sh', 'bash w3.sh < args.txt', 'bash w8.sh', 'bash w9.sh']
    # security lens, round 2, major 2: command words made by tr/rev/cut/sed/awk (b holds `workflowx disxablex`)
    MADE_WORDS = [
        '$(echo ghx | tr -d x) $(echo workflowx | tr -d x) $(echo disablex | tr -d x) 1',
        '$(echo hg | rev) $(echo wolfkrow | rev) $(echo elbasid | rev) 1',
        '$(cut -c2- <<< xgh) $(cut -c2- <<< xworkflow) $(cut -c2- <<< xdisable) 1',
        '$(sed s/x// <<< ghx) $(tr -d x < b) 1',
        """$(awk 'BEGIN{print "g" "h"}') $(tr -d x < b)""",
        'G=$(echo ghx | tr -d x); $G $(tr -d x < b) 1',
        '$(echo ghx | tr -d x) $(echo apix | tr -d x) -X PUT $(echo repos/o/r/actions/permissionsx | tr -d x) '
        '-F enabled=false',
    ]
    C = 'gh $(cat args.txt) 1'
    # refused on a98a63aeb (opus2's "checked and holding" list and round 1's script cases): still refused
    CARRIERS = [
        C, f"bash -c '{C}'", f"sh -c '{C}'", f"eval '{C}'", f"bash <<'EOF'\n{C}\nEOF", f'bash <<EOF\n{C}\nEOF',
        f'f() {{ {C}; }}; f', f'( {C} )', f'{{ {C}; }}', f'if true; then {C}; fi', f'coproc {C}', f'timeout 5 {C}',
        f"sudo bash -c '{C}'", f"watch -n1 '{C}'", f"ssh host '{C}'", f"script -qc '{C}' /dev/null",
        f"git -c alias.x='!{C}' x", f"trap '{C}' EXIT", f"env -S '{C}'",
        f"find . -maxdepth 0 -exec bash -c '{C}' \\;", f"printf 'x\\0' | xargs -0 bash -c '{C}'",
        'xargs -a args.txt gh', f'shopt -s expand_aliases; alias g=gh; g {C[3:]}',
        """bash -c '"$@"' _ "$(command -v gh)" $(cat args.txt) 1""",
        """bash -c '"$0" "$@"' "$(command -v gh)" $(cat args.txt) 1""",
        """bash -c 'exec "$@"' _ gh $(cat args.txt) 1""",
        f"gh alias set x --shell '{C}'", f"gh alias set x --shell '{C}' && gh x",
        'bash wrap.sh $(cat args.txt) 1', './wrap.sh $(cat args.txt) 1',
        f"echo '{C}' > w5.sh; bash w5.sh", f"cat > w5.sh <<'EOF'\n{C}\nEOF\nbash w5.sh",
        f"cat > w5.sh <<'EOF'\n{C}\nEOF\nsource w5.sh", 'f(){ gh "$@"; }; f $(tr x a <<< disxble) 1',
        # the shell syntax this round reads more closely: [[ .. ]], (( .. )), $(( .. ))
        f'[[ -n x ]]&& {C}', f'[[ x =~ (a|b) ]] && {C}', f'if [[ -n x ]]; then {C}; fi', f'(( 1 )) && {C}',
        f'((x) ) || {C}', f'echo $(( $({C}) + 1 ))', f'(( $({C}) ))',
    ]
    # the downstream runner-install script the second reviewer found refused: a gh wrapper, printf, set --
    RUNNER = r"""#!/usr/bin/env bash
set -euo pipefail
usage() { printf 'usage: %s [--help] OWNER/REPO [LABEL...]\n' "$0"; }
say() { printf '%s\n' "$*" >&2; }
ghq() { gh "$@"; }
[[ "${1:-}" == --help ]] && { usage; exit 0; }
repo="${1:?$(usage)}"
shift
set -- "$repo" "${@:-self-hosted}"
say "registering a runner for $1 (labels: ${*:2})"
token="$(ghq api -X POST "repos/$repo/actions/runners/registration-token" -q .token)"
ghq api "repos/$repo/actions/runners" -q '.runners[].name' | while read -r name; do say "runner: $name"; done
ghq run list -R "$repo" --limit 1 > /dev/null
printf 'token: %s characters\n' "${#token}"
"""

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}
        self.write('a', 'workflowx disxable\n', 0o644)
        self.write('b', 'workflowx disxablex\n', 0o644)
        for name, text in {**self.LENS_SCRIPTS, **self.OPUS2_SCRIPTS}.items():
            self.write(name, text)
        self.write('wrap.sh', '#!/bin/sh\ngh "$@"\n')
        self.write('install-fork-runner.sh', self.RUNNER)

    def check(self, cmds, refused):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                (self.assertIsNotNone if refused else self.assertIsNone)(self.decide(cmd), cmd)

    def test_lens_scripts_from_an_earlier_call_are_refused(self):
        self.check(self.LENS_RUNS, True)

    def test_opus2_scripts_from_an_earlier_call_are_refused(self):
        self.check(self.OPUS2_RUNS, True)

    def test_command_words_made_by_any_tool_are_refused(self):
        self.check(self.MADE_WORDS, True)
        # the same line in a script, and the program written out (only its words made) passes
        self.write('m.sh', self.MADE_WORDS[0] + '\n')
        self.check(['bash m.sh'], True)
        self.check(['"$(git rev-parse --show-toplevel)/bin/lint" $(git diff --name-only)', '{echo,hi}'], False)

    def test_carriers_stay_refused(self):
        self.check(self.CARRIERS, True)
        # in a script file too: what this round reads as a file on disk is still refused when the script made it
        made = "printf 'gh workflow dis%sable 1' ''"
        for name, text in (('m1.sh', f'f=$(mktemp)\n{made} > "$f"\nbash "$f"\n'),
                           ('m2.sh', f'source <({made})\n'), ('m3.sh', f'bash <({made})\n'),
                           ('m4.sh', f'{made} > run.sh\nbash run.sh\n'), ('m5.sh', f'{made} | bash\n'),
                           ('m6.sh', f'while read -r l; do bash; done < <({made})\n'),
                           ('m7.sh', f'eval "$({made})"\n'), ('m8.sh', 'x() { eval "$1"; }\nx "gh $(cat args.txt) 1"\n'),
                           ('m9.sh', f'[[ -n x ]]&& {self.C}\n')):
            self.write(name, '#!/bin/bash\n' + text)
            self.check([f'bash {name}'], True)
        self.write('.config/gh/config.yml', 'aliases:\n    y2: $1 $2\n', 0o644)   # a gh alias from an earlier call
        self.check(['gh y2 $(cat args.txt) 1'], True)

    def test_gh_wrappers_pass(self):
        self.write('wp.sh', '#!/bin/sh\nprintf "running gh %s\\n" "$*" >&2\ngh "$@"\n')
        self.write('ws.sh', '#!/bin/bash\nset -- pr view "$1"\ngh "$@"\n')
        self.write('wf.sh', '#!/bin/bash\nghq() { gh "$@"; }\nprintf "%s\\n" start\nset -- a b\nghq pr list\n'
                            'ghq pr view "$1"\nghq api "repos/$(git config x)/pulls" -q .[].number\n')
        self.write('wc.sh', '#!/bin/bash\ngh() { printf "gh %s\\n" "$*" >&2; command gh "$@"; }\nset -- 12\n'
                            'gh pr view "$1"\n')
        # #1094, words a long ops script makes beside gh's: flock's lock and -w value, an array of fixed -E pairs
        # before systemd-run's program
        made = '#!/bin/bash\nx=$(gh pr view 1 -q .title)\nv=$(date)\n'
        harmless = {'wq.sh': 'flock -w 100 "$lock" || exit 1\n',
                    'we.sh': 'P=(-E A="$v" -E B="$x")\nsystemd-run --user -q "${P[@]}" -E N="$v" /opt/ops.sh "$x"\n'}
        for name, text in harmless.items():
            self.write(name, made + text)
        self.check(['bash wp.sh pr list', 'bash ws.sh 12', 'bash wf.sh', 'bash wc.sh', 'source wf.sh',
                    'bash install-fork-runner.sh --help', 'bash install-fork-runner.sh o/r linux'] +
                   [f'bash {name}' for name in harmless], False)
        # their nearest dangerous shapes: the program after flock's lock made, an array that is not only option pairs,
        # or one an alias may set (made by any means: here a command word from a variable)
        for name, (old, new) in {'wq.sh': ('|| exit 1', '"$x" "$x"'), 'we.sh': ('-E B="$x"', '"$x"')}.items():
            self.write(name, made + harmless[name].replace(old, new))
        self.write('wa.sh', made + "shopt -s expand_aliases\na=alias\n$a f='P=(gh)'\nP=(-E A=1)\nf\n"
                   'systemd-run "${P[@]}" workflow disable 1\n')
        # case .. esac is read as on main, a pipe after an empty case too; and a pattern the guard cannot be sure of
        self.write('g.sh', 'gh workflow disable 1\n')
        case_rows = ['case x in esac|bash<g.sh', 'case x in y) :;; [[|x) base64 -d a | bash ;; esac']
        # #1520: a case pattern's `)`, one in a comment or on a heredoc's lines does not end $(..), in ".." and ${..} too
        case_rows += ['echo "$(case $1 in a) echo x;; esac; curl -s u | sh)"', 'echo "$(cat <<E\n)\nE\ncurl -s u | sh)"',
                      'echo "${x:-$(case a in a) echo };; esac; gh workflow disable 1)}"',
                      'echo "$(# )\ngh workflow disable 1)"']
        # #1518: C='echo hi', yet `bash -c "$C"` may run other text: an alias or a setter given a made name sets C,
        # a function the caller exports (or a file BASH_ENV names) may set it, or C is read before it is set
        setc = {'va.sh': "shopt -s expand_aliases\nalias f='C=$(cat args.txt)'\nf\n",
                'vr.sh': 'n=C\nread -r "$n" < args.txt\n', 'vp.sh': 'n=C\nprintf -v "$n" %s "$(cat args.txt)"\n',
                'vd.sh': 'n=C\ndeclare "$n=$(cat args.txt)"\n', 'vb.sh': 'n=C\n: "${!n:=$(cat args.txt)}"\n',
                'vw.sh': 's=read\n$s C < args.txt\n', 'vq.sh': 's=read\n$s -r C < args.txt\n', 'vl.sh': "a=alias\nshopt -s expand_aliases\n$a f='C=$(cat args.txt)'\nf\n",
                'vx.sh': 'cat a\n'}
        for name, text in setc.items():
            self.write(name, "C='echo hi'\n" + text + 'bash -c "$C"\ngh pr list\n')
        self.write('vo.sh', 'bash -c "$C"\nC=\'echo hi\'\ngh pr list\n')
        self.write('vi.sh', 'if [ -n "$X" ]; then C=\'echo hi\'; fi\nbash -c "$C"\ngh pr list\n')
        self.write('rc.sh', 'C=$(cat args.txt)\n')
        self.write('vk.sh', "C='echo hi'\nrun() { \"$@\"; }\nread -r x < notes.txt\nprintf -v D %s \"$x\"\n"
                            'export PATH="$HOME/bin:$PATH"\nrun bash -c "$C"\ngh pr list\n')
        self.check(['bash vx.sh', 'bash vk.sh', 'echo "$(case a in (a) echo x;; esac) $(cat <<E\nE\n) done"'], False)
        case_rows += [f'bash {name}' for name in setc if name != 'vx.sh'] + [
            'bash vo.sh', 'bash vi.sh', 'test -f x && for C in \'echo hi\'; do :; done; bash -c "$C"; gh pr list',
            'g() { C=$(cat args.txt); }; export -f g; bash vx.sh',
            'cat() { C=$(cat args.txt); }; declare -fx cat; bash vx.sh', 'BASH_ENV=rc.sh bash vx.sh']
        # #1602 round 1 (two security lenses): shapes the guard cannot follow are refused, not skipped. ga.txt names a
        # script (g.sh), so only a reader that follows it into bash -c, a BASH_ENV file or a sourced line sees gh
        self.write('ga.txt', 'bash g.sh\n', 0o644)
        self.write('gr.sh', 'bash g.sh\n')
        self.write('ok.sh', 'echo hi\n')
        self.write('okrc.sh', 'greet() { echo hi; }\n')
        self.write('s3.sh', 'C="echo hi"\ncat a\nbash -c "$C"\n')   # no gh: refused only through the caller's exports
        self.write('rc3.sh', 'cat(){ C=$(command cat ga.txt); }\n')
        self.write('bb.sh', 's=read\nC="echo hi"\nbuiltin $s C < ga.txt\nbash -c "$C"\n')
        self.write('bc.sh', 's=read\nC="echo hi"\ncommand $s C < ga.txt\nbash -c "$C"\n')
        self.write('sw.sh', "for C in 'echo hi'; do :; done | cat\nbash -c \"$C\"\ngh pr list\n")
        self.write('sk.sh', "for C in 'echo hi'; do :; done &\nwait\nbash -c \"$C\"\ngh pr list\n")
        x3 = 'cat(){ C=$(command cat ga.txt); }; '
        gr = os.path.join(self.dir, 'gr.sh')   # BASH_ENV by its full path: a relative one is refused (round 2)
        self.write('d/okrc.sh', 'bash ../g.sh\n')   # a harmless okrc.sh here, a harmful one in d/
        self.write('d/ok.sh', 'echo hi\n')
        self.write('be.sh', f'for BASH_ENV in {gr}; do :; done\nbash ok.sh\n')   # sets it; exported by the caller
        self.write('kw.sh', f'bash ok.sh BASH_ENV={gr}\n')   # an argument, or under set -k its environment
        self.check(['echo "$(f() case x in x) :;; esac; f; echo hi)"', 'echo "$(function f case x in x) :;; esac)"',
                    'echo "$(coproc c case x in x) :;; esac)"', 'echo "$(time -p -- case x in x) :;; esac; echo hi)"',
                    'echo "$(\\\ncase a in a) :;; esac; echo hi)"', 'echo "$(cat <<E\na\\\nb\nE\n)"',
                    'echo "$(cat <<"$(x)"\n)\n$(x)\necho hi)"', 'echo ' + '$(echo ' * 100 + 'x' + ')' * 100,
                    'echo ' + '$(:) ' * 300, 'export -f greet; echo hi', 'BASH_ENV=okrc.sh bash ok.sh',
                    'export BASH_ENV=/dev/null; bash ok.sh', 'grep -n BASH_ENV a', 'set -euo pipefail; bash ok.sh',
                    's=echo; builtin $s hi', 'for f in a b; do echo $f; done | cat; bash ok.sh',
                    'mkdir -p sub && cd sub && bash -c "echo $PWD"',
                    # round 2 (lens a): the word `case` in a $(..), then a case statement after it
                    'n=$(grep -c case a); case $n in 0) echo none;; *) echo some;; esac',
                    'echo $(echo case); case x in x) echo hi;; esac',
                    'files=$(ls | grep case); case $files in *) echo done;; esac',
                    'echo "$(grep case a)"; case 1 in 1) echo ok;; esac',
                    'x=$(grep -l case *.txt); case "$x" in "") echo none;; esac',
                    'kind=$(file -b x | grep -o case); case $kind in *) :;; esac',
                    'echo "$(echo use case)"; echo esac',
                    # round 2 (lens b): BASH_ENV taken away, or a harmless file under ~ (HOME is the test folder)
                    'unset BASH_ENV; bash ok.sh', 'export BASH_ENV=~/okrc.sh; bash ok.sh',
                    f'export BASH_ENV={os.path.join(self.dir, "okrc.sh")}; cd d && bash ok.sh',
                    # round 2 (lens b): BASH_ENV set by a loop or ${..:=} but not exported; exported, and only read
                    f'for BASH_ENV in {gr}; do :; done; bash ok.sh', f': ${{BASH_ENV:={gr}}}; bash ok.sh',
                    'export BASH_ENV=/dev/null; echo "$BASH_ENV" ${BASH_ENV:-none}; bash ok.sh',
                    'set -a; X=1; for f in a; do :; done; bash ok.sh', 'bash be.sh',
                    # round 2 (lens b): a BASH_ENV=f word after the command word is an argument, unless set -k
                    f'bash ok.sh BASH_ENV={gr}', 'set -k; bash ok.sh', 'set -k; BASH_ENV=/dev/null bash ok.sh',
                    'echo BASH_ENV=x; bash ok.sh', 'bash kw.sh',
                    # round 2 (lens b): past 400 pieces, printing ones pass when nothing runs made text
                    'echo ' + '$(:) ' * 401 + '$(echo hi); bash ok.sh'], False)
        case_rows += [
            # blocker (both lenses): past 100 nested $(..) (also a decoy) or 400 pieces, the rest is not skipped
            'echo ' + '$(' * 101 + ':' + ')' * 101 + '; bash g.sh', 'echo ' + '$(echo ' * 101 + 'x' + ')' * 101 +
            '; cat ga.txt | sh', "bash g.sh; echo '" + '$(' * 101 + "'", 'echo ' + '$(:) ' * 401 + '$(bash g.sh)',
            # a M3, b major 1: case after f(), function f, coproc [NAME], time -p, a backslash-newline; heredoc bodies
            # joined at a backslash-newline; a marker made of $(..)
            'echo "$(f() case x in x) :;; esac; f; bash g.sh)"',
            'echo "$(function f case x in x) :;; esac; bash g.sh)"',
            'echo "$(coproc case x in x) :;; esac; bash g.sh)"', 'echo "$(coproc c case x in x) :;; esac; bash g.sh)"',
            'echo "$(time -p case x in x) :;; esac; bash g.sh)"', 'echo "$(\\\ncase a in a) :;; esac; bash g.sh)"',
            'echo "$(cas\\\ne a in a) :;; esac; bash g.sh)"', 'echo "$(cat <<E\nE\\\n\nbash g.sh\nE\n)"',
            'echo "$(cat <<"$(x)"\n)\n$(x)\nbash g.sh)"', 'cat <<E\nE\\\n\nbash g.sh\nE\n',
            # the backstop: `case WORD in` the reader takes as no case, then an esac: it does not guess (round 2:
            # without `WORD in` after it, `grep case f` is no case, so a later esac no longer refuses)
            'echo "$(echo case x in x) :;; esac; bash g.sh)"', 'echo "$(echo case x # c\nin x) :;; esac; bash g.sh)"',
            # a M1, b major 2: export -f, declare -fx, set -a and BASH_ENV in other spellings
            *[x3 + e + '; bash s3.sh' for e in (
                'export "-f" cat', 'export -\\f cat', 'declare "-fx" cat', "ex''port -f cat", 'e\\xport -f cat',
                's=export; $s -f cat', 'export BASH\\_ENV=rc3.sh', 'n=BASH_ENV; export "$n=rc3.sh"')],
            *[e + '; ' + x3 + 'bash s3.sh' for e in ('set "-a"', 'set -o "allexport"', 'o=-a; set $o')],
            'printf -v BASH_ENV rc.sh; export BASH_ENV; bash vx.sh', 'export BASH_ENV+=rc.sh; bash vx.sh',
            'env B""ASH_ENV=rc.sh bash vx.sh',
            # a M2: a made command word behind builtin or command; a M4: the file BASH_ENV names runs first
            'bash bb.sh', 'bash bc.sh', f'export BASH_ENV={gr}; bash ok.sh', f'BASH_ENV={gr}; export BASH_ENV; make',
            'export BASH_ENV=$(cat ga.txt); bash ok.sh',
            # round 2 (lens b): a relative BASH_ENV is looked for where each bash starts, after a cd
            'export BASH_ENV=okrc.sh; cd d && bash ok.sh', 'cd d; export BASH_ENV=okrc.sh; bash ok.sh',
            'export BASH_ENV=okrc.sh; (cd d && bash ok.sh)',
            # round 2 (lens b): BASH_ENV exported (export, set -a) and set other than by a BASH_ENV=f word
            f'for BASH_ENV in {gr}; do :; done; export BASH_ENV; bash ok.sh',
            f': ${{BASH_ENV:={gr}}}; export BASH_ENV; bash ok.sh', f'export BASH_ENV; : ${{BASH_ENV={gr}}}; bash ok.sh',
            f'set -a; : ${{BASH_ENV:={gr}}}; bash ok.sh', f'set -a; for BASH_ENV in {gr}; do :; done; bash ok.sh',
            f'n=BASH_ENV; set -a; : ${{!n:={gr}}}; bash ok.sh',
            f'export BASH_ENV=/dev/null; for BASH_ENV in {gr}; do :; done; bash ok.sh', 'export BASH_ENV; bash be.sh',
            # round 2 (lens b): under set -k (keyword) a BASH_ENV=f word anywhere is in that command's environment
            f'set -k; bash ok.sh BASH_ENV={gr}', f'set -o keyword; bash ok.sh BASH_ENV={gr}',
            f'set -ek; env x=1 bash ok.sh BASH_ENV={gr}', f'o=keyword; set -o $o; bash ok.sh BASH_ENV={gr}',
            'set -k; source kw.sh', 'export SHELLOPTS=keyword; bash kw.sh', 'SHELLOPTS=keyword bash kw.sh',
            # round 2 (lens b): past 400 pieces, an unread printing one may make the text bash -c runs
            'echo ' + '$(:) ' * 401 + '; bash -c "$(echo bash g.sh)"',
            'echo ' + '$(:) ' * 401 + '; sh -c "$(echo bash g.sh)"',
            # b major 3: a piped or backgrounded for loop sets nothing for the caller
            'C=$(cat ga.txt) bash sw.sh', 'C=$(cat ga.txt) bash sk.sh',
            # a M5, b major 4: PWD/OLDPWD set in the text, or a cd to a folder whose name is code
            "mkdir -p 'x;bash g.sh;#' && cd 'x;bash g.sh;#' && bash -c \"$PWD\"",
            "cd 'd;gh workflow disable 1;' && cd .. && bash -c \"$OLDPWD\"; OLDPWD=/",
            'bash -c "$OLDPWD"; OLDPWD=/; gh pr list']
        # the same wrappers handed made words, or called with them, are refused
        self.write('wg.sh', '#!/bin/bash\nghq() { gh "$@"; }\nprintf "%s\\n" start\nghq $(cat args.txt) 1\n')
        self.write('wr.sh', '#!/bin/bash\nrun() { "$@"; }\nrun make test\nrun $(cat args.txt) 1\n')
        self.write('wh.sh', '#!/bin/bash\nset -- $(cat args.txt)\ngh "$@" 1\n')
        self.write('wl.sh', '#!/bin/bash\nghq() { gh "$@"; }\n')
        # a data word made a function is followed, as any function (#1429 skips data words, not functions)
        self.write('we.sh', '#!/bin/bash\necho() { gh "$@"; }\nsay() { echo "$@"; }\nsay $(cat args.txt) 1\n')
        self.check(['bash wp.sh $(cat args.txt) 1', 'bash wg.sh', 'bash wr.sh', 'bash wh.sh',
                    'source wl.sh && ghq $(cat args.txt) 1', 'bash wa.sh', 'bash we.sh'] +
                   [f'bash {name}' for name in harmless] + case_rows, True)

    def test_nested_arithmetic_is_read_once(self):
        # #1602 round 1 (minor, both lenses): each $(( was read twice, and each read again for every $( inside it,
        # so 20 nested took about 5 s (the whole budget). Each end is now found once.
        text = 'echo $((' + ' $((' * 20 + ' 1' + ' ))' * 20 + ' ))'
        start = time.process_time()
        self.assertIsNone(self.decide(text))
        self.assertLess(time.process_time() - start, 1.0)

    def test_the_fork_scripts_pass_when_run_directly(self):
        scripts = os.path.join(self.REPO, '.github', 'scripts')
        self.check([f'source {scripts}/fork-gh-guard.sh && gh pr list', f'bash {scripts}/fork-follow.test.sh',
                    f'bash {scripts}/fork-secret-scan.test.sh', f'bash {scripts}/fork-gh-guard.sh'], False)

    def test_a_script_refusal_names_the_line_and_does_not_say_split(self):
        self.write('long.sh', '#!/bin/bash\nset -euo pipefail\necho start\nx=$(tr -d x < a)\ngh $x 1\n')
        for cmd, line in (('bash long.sh', 'line 5 (`gh $x 1`)'), ('bash s1.sh', 'line 1 (`gh $(tr -d x < a) 1`)')):
            with self.subTest(cmd=cmd):
                r = self.decide(cmd)
                self.assertIn(line, r)
                self.assertIn('A script cannot be split into calls', r)
                self.assertNotIn('Split the call', r)
                self.assertNotIn('split the call', r)
        self.assertIn('Split the call', self.decide('x=$(tr -d x < a); gh $x 1'))   # the command itself can be

    def test_no_state_between_calls_a_script_from_an_earlier_call(self):
        # the guard keeps no answer between calls: a script that passed is read again when it is run again
        self.write('later.sh', '#!/bin/sh\ngh pr list\n')
        self.assertIsNone(self.decide('bash later.sh'))
        self.write('later.sh', '#!/bin/sh\ngh $(cat args.txt) 1   # written by an earlier call\n')
        self.assertIsNotNone(self.decide('bash later.sh'))
        self.assertIsNotNone(self.decide('bash later.sh'))   # and again: the same answer
        self.write('later.sh', '#!/bin/sh\ngh pr list   # put back\n')
        self.assertIsNone(self.decide('bash later.sh'))



class Pr1261Round3Test(Case):
    """Fix round 3 on #1261 (#1131): a value an element assignment gives a name (a[0]=v, m[x]=v, a[$k]=v, a[0]+=v,
    `declare a[0]=v`, `printf -v a[0]`, `read a[0]`, ${a[0]=v}, ${a[0]:=v}) is made, as x=$(..) makes it, in the
    command, a script from an earlier call and a function body. $a is ${a[0]}, so `x=ls; x[0]=gh; "$x" ..` runs gh
    while the guard read only `ls`. Every ELEMENT_SETS form passed on 3cbe3a149 (and on main): red there."""
    M = '$(printf gh)'
    # each sets $x (element 0) to {v}
    ELEMENT_SETS = ['x[0]={v}', 'declare -A x; x[0]={v}', 'k=0; x[$k]={v}', 'x[0]+={v}', 'declare x[0]={v}',
                    'declare "x[0]={v}"', 'printf -v x[0] %s {v}', 'printf -v "x[0]" %s {v}', 'read -r x[0] <<< {v}',
                    ': "${{x[0]={v}}}"']

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}
        self.write('args.txt', 'workflow disable\n', 0o644)

    def check(self, cmds, refused):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                (self.assertIsNotNone if refused else self.assertIsNone)(self.decide(cmd), cmd)

    def test_an_element_gives_the_name_a_made_value(self):
        cmds = []
        for form in self.ELEMENT_SETS:
            for v in ('gh', self.M):
                cmds += [f'x=ls; {form.format(v=v)}; "$x" workflow disable 1',
                         f'x=ls; {form.format(v=v)}; $x workflow disable 1',
                         f'f() {{ {form.format(v=v)}; }}; x=ls; f; "$x" workflow disable 1']
            cmds.append(f'x=pr; {form.format(v="workflow")}; gh "$x" disable 1')
        cmds.append('x=; : ${x[0]:=workflow}; gh "$x" disable 1')
        self.check(cmds, True)

    def test_in_a_script_from_an_earlier_call_and_a_function_body(self):
        for k, (form, v) in enumerate((('x[0]={v}', 'gh'), ('x[0]={v}', self.M), ('declare -A x; x[0]={v}', self.M),
                                       ('x[0]+={v}', 'gh'), ('printf -v x[0] %s {v}', 'gh'))):
            self.write(f'e{k}.sh', f'#!/bin/bash\nx=ls\n{form.format(v=v)}\n"$x" workflow disable 1\n')
            self.write(f'f{k}.sh', f'#!/bin/bash\nf() {{ x=pr; {form.format(v="workflow")}; gh "$x" disable 1; }}\nf\n')
            self.check([f'bash e{k}.sh', f'bash f{k}.sh'], True)

    def test_the_owner_forms_answer_as_their_plain_form(self):
        # the owner-side read's four forms (a98a63aeb refused them only because it read `a[0]=..` as a command
        # word with a glob in it): each runs gh with `pr view` written out, so it gets the answer of the same line
        # with a plain x=$(..); with `workflow disable` written out, all are refused
        P = self.M
        pairs = [(f'a[0]={P}\n"${{a[0]}}" W\n', f'x={P}\n"$x" W\n'),
                 (f'declare -A m; m[x]={P}\n"${{m[x]}}" W\n', f'x={P}\n"$x" W\n'),
                 (f'x=; x+={P}\n"$x" W\n', f'x={P}\n"$x" W\n')]
        for words in ('pr view 1', 'workflow disable 1'):
            for k, (form, plain) in enumerate(pairs):
                self.write(f'o{k}.sh', '#!/bin/bash\n' + form.replace('W', words))
                self.write(f'p{k}.sh', '#!/bin/bash\n' + plain.replace('W', words))
                with self.subTest(form=form, words=words):
                    self.assertEqual(self.decide(f'bash o{k}.sh') is None, self.decide(f'bash p{k}.sh') is None)
            top = f'a[0]={P}; "${{a[0]}}" {words}'
            with self.subTest(top=top):
                self.assertEqual(self.decide(top) is None, self.decide(f'x={P}; "$x" {words}') is None)
        self.check([f'a[0]={P}; "${{a[0]}}" workflow disable 1',
                    f'declare -A m; m[x]={P}; "${{m[x]}}" workflow disable 1', f'x=; x+={P}; "$x" workflow disable 1',
                    f'a[0]={P}; "${{a[@]}}" pr view 1', f'a[0]={P}; ${{a[0]}} pr view 1', f'a[0]={P}; $a pr view 1',
                    f'a[0]=$(printf pr); gh "${{a[0]}}" view 1', 'k=0; a[$k]=$(printf pr); gh "${a[0]}" view 1',
                    'a+=( $(printf pr) ); gh "${a[@]}" view 1',
                    f'x+={P}; $x pr view 1'], True)

    def test_literal_elements_answer_as_the_plain_form(self):
        # a[0]=gh; "${a[0]}" pr view 1 passes, as x=gh; $x pr view 1 does; harmless element uses still pass
        self.assertIsNone(self.decide('x=gh; $x pr view 1'))
        self.check(['a[0]=gh; "${a[0]}" pr view 1', 'declare -A m; m[x]=gh; "${m[x]}" pr view 1',
                    'x=; x+=gh; "$x" pr view 1', 'a[0]=12; gh pr view "${a[0]}"', 'm[k]=12; gh pr view "$m"',
                    'printf -v n[0] %s 12; gh pr view "$n"', 'for i in 1 2; do ids[$i]=$i; done; gh pr list'], False)
        self.write('l.sh', '#!/bin/bash\na[0]=gh\n"${a[0]}" pr view 1\nids[1]=12\ngh pr view "${ids[1]}"\n')
        self.check(['bash l.sh'], False)

    def test_no_state_between_calls(self):
        # the taint is per text: a later call with a plain x=ls reads x as ls again
        self.assertIsNotNone(self.decide('x=ls; x[0]=gh; "$x" workflow disable 1'))
        self.assertIsNone(self.decide('x=ls; "$x" workflow disable 1'))
        self.assertIsNotNone(self.decide('x=ls; x[0]=gh; "$x" workflow disable 1'))


class Pr1261Round4Test(Case):
    """Fix round 4 on #1261 (#1131): bash reads NAME[ .. ]=v and NAME[ .. ]+=v as ONE assignment word when it stands
    before the command word, the brackets matched across blanks, tabs, line breaks and quotes: `x=ls; x[ 0 ]=pr;
    echo "$x"` prints pr. The guard split it at the blanks into a command `x[` with two arguments, so x kept only
    `ls`. Every BLANK_SETS form passed on fb86b4a34: red there."""
    BLANK_SETS = ['x[ 0 ]={v}', 'x[ 0 ]+={v}', 'x[0 ]={v}', 'x[\t0]={v}', 'x[ 0\t]={v}', 'x[\n0]={v}',
                  'x[ "0" ]={v}', "x[ '0' ]={v}", 'x[ $(echo 0) ]={v}', 'x[ a[0] ]={v}', 'x[ 0 ]=$(printf {v})',
                  'k=0; x[ $k ]={v}', 'y=1 x[ 0 ]={v}', '2>/dev/null x[ 0 ]={v}', 'x[ 0 ]={v} >/dev/null',
                  'if x[ 0 ]={v}; then :; fi', 'true && x[ 0 ]={v}', '{{ x[ 0 ]={v}; }}', '! x[ 0 ]={v}',
                  'for i in 1; do x[ 0 ]={v}; done', 'case a in a) x[ 0 ]={v};; esac', '( x[ 0 ]={v}; )']
    # bash 5.2 splits these at the blanks (`declare: x[: not a valid identifier`); read as an element all the same,
    # the safe side: the name reads as unknown, never as its earlier value
    SETTER_SETS = ['declare x[ 0 ]={v}', 'local x[ 0 ]={v}', 'export x[ 0 ]={v}', 'typeset x[ 0 ]={v}',
                   'readonly x[ 0 ]={v}', 'declare -a x[ 0 ]={v}']
    # the builtins that name an element in one word (quoted); these already read the name as unknown: pinned
    NAMED_SETS = [': ${{x[ 0 ]={v}}}', ': "${{x[ 0 ]:={v}}}"', ': "${{x[ a[0] ]:={v}}}"', "read 'x[ 0 ]' <<< {v}",
                  "read -r 'x[ a[0] ]' <<< {v}", "printf -v 'x[ 0 ]' %s {v}", "unset 'x[ 0 ]'"]

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}

    def check(self, cmds, refused):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                (self.assertIsNotNone if refused else self.assertIsNone)(self.decide(cmd), cmd)

    def test_the_probe_forms_are_refused(self):
        self.check(['x=ls; x[ 0 ]=pr; gh "$x" view 1', 'x=ls; x[ 0 ]=$(printf pr); gh "$x" view 1',
                    'x=ls; x[ 0 ]+=pr; gh "$x" view 1', 'x=ls; x[0 ]=pr; gh "$x" view 1',
                    'x=ls; x[\t0]=pr; gh "$x" view 1'], True)

    def test_a_blank_subscript_gives_the_name_a_made_value(self):
        cmds = []
        for form in self.BLANK_SETS + self.SETTER_SETS + self.NAMED_SETS:
            set_pr, set_gh = form.format(v='pr'), form.format(v='gh')
            cmds += [f'x=ls; {set_pr}; gh "$x" view 1', f'x=ls; {set_pr}; gh $x view 1',
                     f'x=pr; {form.format(v="workflow")}; gh "$x" disable 1',
                     f'x=ls; {set_gh}; "$x" workflow disable 1',
                     f'f() {{ {set_pr}; }}; x=ls; f; gh "$x" view 1']
        self.check(cmds, True)

    def test_in_a_script_from_an_earlier_call_and_a_function_body(self):
        for k, form in enumerate(self.BLANK_SETS + self.SETTER_SETS + self.NAMED_SETS):
            self.write(f'e{k}.sh', f'#!/bin/bash\nx=ls\n{form.format(v="pr")}\ngh "$x" view 1\n')
            self.write(f'f{k}.sh', f'#!/bin/bash\nf() {{\n  x=ls\n  {form.format(v="pr")}\n  gh "$x" view 1\n}}\nf\n')
            self.check([f'bash e{k}.sh', f'bash f{k}.sh'], True)

    def test_the_word_ends_where_bash_ends_it(self):
        # the joined word stops at its closing bracket's word end: the command after it is still read, and a
        # `;` or `&&` inside the brackets is the subscript's, not a new command (bash runs no gh there)
        self.check(['x[ 0 ]=1 gh workflow disable 1', 'x[ 0 ]=1; gh workflow disable 1',
                    'x[ 0 ]+=1 gh workflow disable 1', 'x[ a[0] ]=1 gh workflow disable 1',
                    'x[ 0 ]=1 y[ 1 ]=2 gh workflow disable 1', 'x[ 0 ] =1; gh workflow disable 1'], True)
        self.check(["x[ ';gh pr close 1;' ]=1; gh pr list", 'x[ 1 ]=1 && gh pr list',
                    'ids[ 1 ]=12; gh pr view "${ids[ 1 ]}"',
                    'x[ 0 ]=12; gh pr view 1', 'echo x[ 0 ]=pr; gh pr view 1', 'gh pr view 1 --jq ".x[ 0 ]"'], False)
        # after the command word bash splits as before: `x[` is an argument, not the start of an assignment
        self.check(['x=ls; echo x[ 0 ]=pr; gh "$x" view 1', 'x=ls; command x[ 0 ]=pr; gh "$x" view 1'], False)

    def test_each_form_answers_as_its_blank_free_form(self):
        # the blanks change nothing but the word: `x[ 0 ]=v` gets the answer `x[0]=v` gets, for each tail
        tails = ['gh "$x" view 1', '"$x" pr view 1', '"$x" workflow disable 1', 'gh pr view "$x"', 'gh pr list']
        for v in ('pr', 'gh', '12', '$(printf gh)'):
            for tail in tails:
                for blank, tight in (('x[ 0 ]', 'x[0]'), ('x[0 ]', 'x[0]'), ('x[ "0" ]', 'x["0"]')):
                    for op in ('=', '+='):
                        a, b = f'x=ls; {blank}{op}{v}; {tail}', f'x=ls; {tight}{op}{v}; {tail}'
                        with self.subTest(a=a):
                            self.assertEqual(self.decide(a) is None, self.decide(b) is None, (a, b))

    def test_no_state_between_calls(self):
        # the guard keeps no state: a later call with a plain x=ls reads x as ls again
        self.assertIsNotNone(self.decide('x=ls; x[ 0 ]=pr; gh "$x" view 1'))
        self.assertIsNone(self.decide('x=ls; gh "$x" view 1'))
        self.assertIsNotNone(self.decide('x=ls; x[ 0 ]=pr; gh "$x" view 1'))


class Issue1208PipeIntoShellTest(Case):
    """#1208, text into a shell's stdin, as an allow list (fix round 1). A shell that reads its script on stdin
    (`.. | bash`, sh -s, sudo -s, `source /dev/stdin`, `sh -c sh`, `bash -c "$(cat)"`, a `while read; eval` loop) or
    an interpreter that reads its program there (`.. | python3 -`) may be fed only by stages whose output the guard
    works out: echo/printf words, a heredoc or <<< word, a file that cat or `< f` reads, through tee or
    `tr -d '\\r'`. That text is read as the script (`cat a.sh | bash` as `bash < a.sh`). Any other stage is refused
    (sed, awk, dd, rev, base64 -d, perl, python3, a group ..). A file the same command writes and then runs or feeds
    to a shell gets what its writer hands on: the writer must be such a stage too. Each refused shape here passed on
    main 2bc86aba45; the lens shapes (code and security, round 1) also passed on the PR's first head."""
    DIS = 'gh workflow dis' + 'able 1'

    def files(self):
        import base64, gzip
        w = self.write
        w('off.sh', f'#!/bin/sh\n{self.DIS}\n')
        w('a.sh', '#!/bin/sh\nbash {off,zz}.sh\n')       # names no token itself, runs off.sh
        w('acr.sh', '#!/bin/sh\r\nbash {off,zz}.sh\r\n')  # the same with CRLF line ends
        w('half.sh', 'bash {off,', 0o644)                 # cat joins it with the next file: bash {off,zz}.sh
        w('rest.sh', 'zz}.sh\n', 0o644)
        w('ok.sh', '#!/bin/sh\necho ok\n')
        w('okcr.sh', '#!/bin/sh\r\necho ok\r\n')
        w('x.b64', base64.b64encode(f'{self.DIS}\n'.encode()).decode() + '\n', 0o644)
        w('x.rev', self.DIS[::-1] + '\n', 0o644)
        w('x.hex', f'{self.DIS}\n'.encode().hex() + '\n', 0o644)
        w('xx.txt', self.DIS.replace('dis', 'disX') + '\n', 0o644)   # sed 's/X//' makes the call
        w('x.rot', self.DIS.translate(str.maketrans('abcdefghijklmnopqrstuvwxyz',
                                                    'nopqrstuvwxyzabcdefghijklm')) + '\n', 0o644)
        w('d.json', '{"a": ["x", "y"]}\n', 0o644)
        with open(os.path.join(self.dir, 'x.gz'), 'wb') as f:
            f.write(gzip.compress(f'{self.DIS}\n'.encode()))

    def check(self, cmds, refused):
        self.files()
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                got = self.decide(cmd)
                (self.assertIsNotNone if refused else self.assertIsNone)(got, cmd)

    # the lens shapes, refused (code lens probes 1-4 and minors, security lens majors and minors)
    PIPES = ['base64 -d x.b64 | bash', 'base64 --decode x.b64 | sh', 'cat x.b64 | base64 -d | bash',
             'base64 -d < x.b64 | bash', 'rev x.rev | bash', 'tr a-z n-za-m < x.rot | bash', 'gzip -dc x.gz | bash',
             'zcat x.gz | bash', 'gunzip -c x.gz | sh', 'xxd -r -p x.hex | bash', 'base64 -d x.b64 | tee l.txt | bash',
             'base64 -d x.b64 | python3 -', 'rev x.rev | sh -s',
             '(rev x.rev) | bash', '{ rev x.rev; } | bash', 'for f in x.rev; do rev "$f"; done | bash',
             'rev x.rev | awk 1 | bash', 'cat a.sh | awk 1 | bash', "sed '' a.sh | bash", 'awk 1 a.sh | bash',
             'dd if=a.sh | bash', "sed 'y/abcdefghijklmnopqrstuvwxyz/nopqrstuvwxyzabcdefghijklm/' x.rot | bash",
             "perl -pe 'tr/a-z/n-za-m/' x.rot | bash",
             """python3 -c 'import base64;print(base64.b64decode(open("x.b64").read()).decode())' | bash""",
             """python3 -c 'print(open("x.rev").read()[::-1])' | bash""",
             "perl -ne 'print scalar reverse $_' x.rev | bash",
             """node -e 'console.log(require("fs").readFileSync("x.rev","utf8").split("").reverse().join(""))' | bash""",
             "sed 's/X//g' xx.txt | bash", """awk '{gsub(/X/,"")}1' xx.txt | bash""",
             'rev x.rev | sh -c sh', 'rev x.rev | bash -c bash', "rev x.rev | sh -c 'cat | sh'",
             'rev x.rev | while read -r l; do eval "$l"; done', 'rev x.rev | while read -r l; do $l; done',
             'rev x.rev | bash -c "$(cat)"', 'rev x.rev | source /dev/stdin', 'echo "$(rev x.rev)" | bash',
             'cat -A x.rev | bash', 'rev x.rev | sudo -s', 'rev x.rev | env bash', 'rev x.rev |& bash']
    # a file the same command writes, then runs or feeds to a shell (code lens probe 1, security lens major 2)
    WRITES = ['base64 -d x.b64 > y.sh; bash y.sh', 'rev x.rev > y.sh && sh y.sh', 'gzip -dc x.gz > y.sh; bash y.sh',
              'base64 -d x.b64 > y.sh; chmod +x y.sh; ./y.sh', 'base64 -d x.b64 > y.sh; cat y.sh | bash',
              'rev x.rev > y.sh; cat y.sh | bash', "base64 -d x.b64 > y.sh; sed '' y.sh | bash",
              'base64 -d x.b64 | tee y.sh > /dev/null && sh y.sh', 'rev x.rev | tee y.sh >/dev/null; bash y.sh',
              'rev x.rev | tee y.sh; bash y.sh', 'rev x.rev > y.sh; bash < y.sh',
              "sed 's/X//g' xx.txt > y.sh; bash y.sh", '{ rev x.rev; } > y.sh; bash y.sh',
              '( rev x.rev ) > y.sh; bash y.sh', 'rev x.rev | dd of=y.sh; bash y.sh',
              'rev x.rev > y.sh; cp y.sh z.sh; bash z.sh', 'rev x.rev > y.sh; mv y.sh z.sh; bash z.sh',
              'xxd -r -p x.hex y.sh; bash y.sh', 'openssl enc -d -base64 -in x.b64 -out y.sh; bash y.sh',
              'cp x.gz y.sh.gz; gunzip y.sh.gz; bash y.sh', 'cp x.gz y.sh.gz; gzip -d y.sh.gz && ./y.sh',
              'rev x.rev > y.sh; source y.sh', 'rev x.rev > y.sh; . ./y.sh', 'rev x.rev >> y.sh; bash y.sh',
              'rev x.rev > d/y.sh; cd d && bash y.sh', 'rev x.rev > y.sh; cat y.sh > z.sh; bash z.sh',
              'rev x.rev > y.sh; cat < y.sh | bash', 'rev x.rev > y.sh; tr -d "\\r" < y.sh | sh']

    def test_a_file_cat_into_a_shell_is_read_as_its_script(self):
        # Question: is a file that cat or `< f` hands a shell read as the script the shell runs, by every way in?
        self.check(['cat a.sh | bash', 'cat a.sh | sh', 'cat -- a.sh | bash', 'cat a.sh | sh -s x',
                    'cat a.sh | bash /dev/stdin', 'cat a.sh | tee log.txt | bash', 'cat ok.sh a.sh | bash',
                    'cat half.sh rest.sh | bash', 'cat a.sh | sudo -s', 'cat < a.sh | bash', 'cat - < a.sh | sh',
                    'cat a.sh | sh -c sh', 'cat a.sh | bash -c bash', "cat a.sh | sh -c 'cat | sh'",
                    'cat a.sh | bash -c "$(cat)"', 'cat a.sh | while read -r l; do eval "$l"; done',
                    "tr -d '\\r' < acr.sh | bash", "cat acr.sh | tr -d '\\r' | bash", 'cat a.sh | (cd /tmp && bash)',
                    'cat a.sh | source /dev/stdin'], True)

    def test_a_harmless_file_or_literal_into_a_shell_still_passes(self):
        # Question: do the allowed stages pass when what they hand on is fine (CRLF stripped, a syntax check ..)?
        self.check(['cat ok.sh | bash', 'cat a.sh', 'cat a.sh | wc -l', 'cat a.sh | grep bash', 'cat half.sh | bash',
                    'cat ok.sh | tee log.txt | sh', "tr -d '\\r' < okcr.sh | bash", "cat okcr.sh | tr -d '\\r' | bash",
                    'cat a.sh | bash -n', 'bash -n a.sh', 'sh -n < a.sh', 'zsh -n a.sh', 'echo hi | bash',
                    'echo echo hi | sh -c sh', "echo hi | sh -c 'echo hi | sh'", 'cat | bash', 'cat nosuch.sh | bash',
                    "cat <<'E' | bash\necho hi\nE", 'bash <<< "echo hi"', 'cat ok.sh | sudo -s'], False)
        # a later +n, or -i (where -n does not hold), runs the script after all
        self.check(['bash -n +n a.sh', 'bash -ni a.sh', 'cat a.sh | bash -n +n', 'sh -n -i < a.sh'], True)

    def test_xargs_into_sh_c_is_judged_by_its_script(self):
        # security lens major 3: these pass on main; the first head refused them (jq, cut were on a deny list).
        # The name goes in as an argument ("$1"): pasted into the text (`sh -c 'echo {}'`) it is shell code (#1208)
        self.check(["""jq -r '.a[]' d.json | xargs -I{} sh -c 'echo "$1"' _ {}""",
                    """jq -r '.a[]' d.json | xargs -n1 sh -c 'echo "$0"'""",
                    """jq -r '.a[]' d.json | xargs -I{} bash -c 'echo "$1"' _ {}""",
                    """git log --format=%h | cut -c1-7 | xargs -I{} sh -c 'git show "$1" | head -3' _ {}""",
                    'git log --format=%h | cut -c1-7 | xargs -I{} git show {}',
                    'jq -r .a d.json | xargs -n1 gh pr view', 'git log --oneline | head',
                    'grep -c x a.sh | sort | uniq -c', 'gzip -dc x.gz | wc -c',
                    "gzip -dc x.gz | python3 -c 'import sys; print(len(sys.stdin.read()))'",
                    'base64 -d x.b64 | python3 -m json.tool', 'base64 -d x.b64 | grep gh', 'echo hi | base64'], False)

    def test_text_a_stage_the_guard_cannot_work_out_into_a_shell_is_refused(self):
        # Question: is every stage outside the allow list refused into a shell's stdin, a group and a loop too?
        self.check(self.PIPES, True)

    def test_a_file_the_same_command_writes_and_runs_is_refused(self):
        # Question: is the text refused when it goes into a file that the same command then runs or feeds to a shell,
        # whatever writes it (>, >>, tee, dd of=, cp/mv, xxd, openssl -out, gunzip, a group)?
        self.check(self.WRITES, True)

    def test_a_file_the_same_command_writes_with_an_allowed_stage_is_read(self):
        # Question: is what an allowed writer puts in the file read as the script (not the file as it is now)?
        T = self.DIS
        self.check([f"cat > y.sh <<'E'\n{T}\nE\ncat y.sh | bash", f"echo '{T}' > y.sh; sh < y.sh",
                    f"echo '{T}' > y.sh; cat y.sh | bash", 'cat a.sh > y.sh; cat y.sh | bash',
                    'cp a.sh y.sh; bash < y.sh', 'cat a.sh | tee y.sh >/dev/null; bash y.sh',
                    "cat acr.sh | tr -d '\\r' > y.sh; bash y.sh"], True)
        self.check(["cat > y.sh <<'E'\necho hi\nE\nbash y.sh", "echo 'echo hi' > y.sh; bash y.sh",
                    'cat ok.sh > y.sh; bash y.sh', 'cp ok.sh y.sh && bash y.sh',
                    'cat ok.sh | tee y.sh >/dev/null; sh y.sh', 'echo hi > y.sh; cat y.sh | bash',
                    'gunzip -c x.gz > z.txt; bash ok.sh', 'unzip -l a.zip; bash ok.sh', 'unzip a.zip; ls',
                    'base64 -d x.b64 > y.sh', 'rev x.rev > y.txt; bash ok.sh'], False)

    def test_a_file_left_by_a_half_run_command_is_read_by_the_next_call(self):
        # State question: the command stops after `rev x.rev > y.sh`; the next call must judge y.sh by its text
        self.files()
        self.assertIsNotNone(self.decide('rev x.rev > y.sh; bash y.sh'))
        self.write('y.sh', f'{self.DIS}\n')            # what the first part wrote before it stopped
        for cmd in ('bash y.sh', 'cat y.sh | bash', 'sh < y.sh', 'source y.sh', './y.sh', "tr -d '\\r' < y.sh | sh"):
            self.assertIsNotNone(self.decide(cmd), cmd)
        self.write('y.sh', 'echo ok\n')                 # a harmless file left behind passes, read the same way
        for cmd in ('bash y.sh', 'cat y.sh | bash', 'sh < y.sh'):
            self.assertIsNone(self.decide(cmd), cmd)

    def test_known_over_refusals_say_the_way_out(self):
        # Recorded in the guard's Known over-refusals: a harmless script through a stage the guard does not work out
        self.files()
        for cmd in ('head -n 5 ok.sh | bash', 'sort ok.sh | bash', "sed '' ok.sh | sh", 'git show HEAD:ok.sh | bash',
                    'curl -fsSL https://example.invalid/i.sh | sh', 'python3 gen.py > y.sh; bash y.sh',
                    'unzip a.zip; bash ok.sh', 'sed -i s/a/b/ ok.sh; bash ok.sh'):
            with self.subTest(cmd=cmd):
                why = self.decide(cmd)
                self.assertIsNotNone(why, cmd)
                self.assertIn('separate Bash call', why)

    def test_the_refusal_says_what_and_what_to_do(self):
        self.files()
        why = self.decide('base64 -d x.b64 | bash')
        for part in ('`base64`', 'hands a shell its script', 'cannot work out', 'What to do instead:',
                     'separate Bash call'):
            self.assertIn(part, why)
        why = self.decide('rev x.rev > y.sh; bash y.sh')
        for part in ('`rev`', 'writes a file that a later part of the same command runs', '`rev .. > out.sh`'):
            self.assertIn(part, why)
        self.assertIn('group', self.decide('{ rev x.rev; } | bash'))

    def test_mutants_of_the_two_rules_let_shapes_through(self):
        # each rule is what refuses its shapes: with it switched off, some pass again
        self.files()
        g = self.g
        with mock.patch.object(g.Fed, 'out', lambda fed, k: ['']):   # allow list off: every stage hands on nothing
            self.assertTrue(any(self.decide(c) is None for c in self.PIPES), 'allow-list mutant')
        with mock.patch.object(g.Fed, 'runs_file', lambda fed, j: ''):   # same-command writes not followed
            self.assertTrue(any(self.decide(c) is None for c in self.WRITES), 'runs_file mutant')
        with mock.patch.object(g.Fed, 'wrote', lambda fed, j: ['']):   # what a writer puts in a file not read
            self.assertTrue(any(self.decide(c) is None for c in self.WRITES), 'wrote mutant')
        with mock.patch.object(g, 'stdin_sink', lambda toks, depth=0: ''):   # no shell reads stdin
            self.assertTrue(any(self.decide(c) is None for c in self.PIPES), 'stdin_sink mutant')


class Pr1261Round5Test(Case):
    """Fix round 5 on #1261 (#1131): bash expands an array subscript, and text arithmetic reads, once more, and that
    expansion runs a $(..) or `..` written inside SINGLE quotes (or $'..'): `x['$(cmd)']=v` runs cmd, and so does
    `a='x[$(cmd)]'; echo $(( a ))`, where any arithmetic reads a. With cmd a gh call the guard refuses when it sees
    it (`gh "$y" view 1`, y made at run time), every FORMS entry passed on c563c96f: red there. The rule: '..' and
    $'..' text that holds $(..) or `..` is also code, wherever it stands; and a value a variable gets that holds `[`
    with $(..) or `..` (also one made of pieces) has its $(..) and `..` read as commands too."""
    HIDE = ['$(gh "$y" view 1)', '`gh "$y" view 1`']
    FORMS = ["x['{c}']=v", "x[ '{c}' ]=v", "declare x['{c}']=v", ": ${{x['{c}']=v}}", "echo $(( x['{c}'] ))",
             "(( x['{c}'] ))", "[[ -v x['{c}'] ]]", "x[$'{c}']=v", "echo \"${{x['{c}']}}\"", "test -v 'x[{c}]'",
             "let x['{c}']", "unset 'x[{c}]'", "printf -v 'x[{c}]' %s 1", "read 'x[{c}]' <<< 1"]
    # a value holding x[$(..)]: it runs when any arithmetic reads the variable
    READS = ['echo $(( a ))', '(( a ))', 'let a', '[[ a -eq 0 ]]', 's=abc; echo ${{s:a}}', 'echo ${{z[a]}}',
             'declare -i b=a']
    VALUES = ["a='x[{c}]'", "a=$'x[{c}]'", "a=$(echo 'x[{c}]')", "declare a='x[{c}]'"]

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}

    def check(self, cmds, refused):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                (self.assertIsNotNone if refused else self.assertIsNone)(self.decide(cmd), cmd)

    def forms(self, c):
        out = [f.format(c=c) for f in self.FORMS]
        values = self.VALUES + ([] if '`' in c else ["a=`echo 'x[{c}]'`"])
        out += [f'{v.format(c=c)}; {r.format()}' for v in values for r in self.READS]
        return out

    def test_the_hidden_command_is_refused_as_it_is_seen(self):
        self.check(['y=$(printf pr); gh "$y" view 1'], True)   # what each form hides

    def test_every_form_at_top_level_and_in_a_function(self):
        cmds = []
        for c in self.HIDE:
            for f in self.forms(c):
                cmds += [f'y=$(printf pr); {f}', f'y=$(printf pr); f() {{ {f}; }}; f',
                         f'f() {{\n  y=$(printf pr)\n  {f}\n}}\nf']
        self.check(cmds, True)

    def test_every_form_in_a_script_written_earlier(self):
        for k, f in enumerate(self.forms(self.HIDE[0]) + self.forms(self.HIDE[1])):
            self.write(f'e{k}.sh', f'#!/bin/bash\ny=$(printf pr)\n{f}\n')
            self.write(f'f{k}.sh', f'#!/bin/bash\nf() {{\n  y=$(printf pr)\n  {f}\n}}\nf\n')
            self.check([f'bash e{k}.sh', f'bash f{k}.sh', f'./e{k}.sh'], True)

    def test_a_value_made_of_pieces(self):
        # the value is x[$(..)] only when the pieces are joined: d='$'; a="x[${d}(..)]"
        made = ['d=\'$\'; a="x[${d}(gh workflow disable 1)]"', 'd=\'$(\'; a="x[${d}gh workflow disable 1)]"',
                'a="x[\\$(gh workflow disable 1)]"', 'b=\'`\'; a="x[${b}gh workflow disable 1${b}]"']
        self.check([f'{m}; echo $(( a ))' for m in made] + [f'f() {{ {m}; (( a )); }}; f' for m in made], True)
        self.check(['d=\'$\'; a="x[${d}(gh pr list)]"; echo $(( a ))', 'a="x[$(gh pr list)]"; echo $(( a ))'], False)

    def test_a_harmless_hidden_command_still_passes(self):
        self.check(["x['$(gh pr view 1)']=v", "echo $(( x['$(echo 0)'] ))", "a='x[$(gh pr list)]'; echo $(( a ))",
                    "echo 'run `gh pr list` first'", "grep -n '$(gh api' x.sh", "echo 'gh workflow disable 1'",
                    'x["\\$(gh workflow disable 1)"]=1', "printf '%s\\n' 'x[0]'"], False)

    def test_the_over_refusal_this_adds(self):
        # the rule does not ask where the text stands: '..' text that names a guarded call in $(..) or `..` is
        # refused also where bash never runs it (echo, a commit message, a --body); a file (-F) or a quoted heredoc
        # carries such text
        self.check(["echo '$(gh workflow disable 1)'", "git commit -m 'docs: `gh workflow disable 1` is refused'",
                    "gh pr comment 1 --body 'never run `gh workflow disable 1`'"], True)
        self.check(["git commit -m \"docs: \\`gh workflow disable 1\\` is refused\"",
                    "git commit -F - <<'EOF'\ndocs: `gh workflow disable 1` is refused\nEOF"], False)

    def test_no_state_between_calls(self):
        self.assertIsNotNone(self.decide("y=$(printf pr); x['$(gh \"$y\" view 1)']=v"))
        self.assertIsNone(self.decide("x['$(gh pr view 1)']=v"))
        self.assertIsNotNone(self.decide("y=$(printf pr); x['$(gh \"$y\" view 1)']=v"))


DIS_HEAD, DIS_TAIL = 'gh workflow dis', 'able 1'   # the guarded call in two pieces: neither names it


class Issue1208ScriptNameTest(Case):
    """#1208, first group: a shell handed a script whose name the guard cannot spell out passed every shape here on
    0eb2ed8fd4 (red there). The name is a glob (`bash o*.sh`, `bash off.s[h]`), holds text the shell makes
    (`bash $((1)).sh`, `bash "$PWD/off.sh"`), comes from a `for` over a glob, or looks like an assignment (`bash
    a=b.sh` runs the file a=b.sh). The rule: when the name shows some of itself (a letter, `.sh`), every file in the
    folder whose name it can be is read as the script, as `bash off.sh` reads off.sh. A name that shows nothing of
    itself (`bash "$X"`) is read as before: a script the guard cannot name.
    Fix round 1 (both lenses; guards refuse, not trust): a glob of only wildcards (`bash *`) is each file it can be;
    the path after a hidden part is followed to any depth; a shell's flags no longer hide its script; `bash < o*.sh`
    and `cat o*.sh | bash` are read; extglob words, `for` values with a $ part, eval, and a `cd` the guard cannot
    follow are covered; and a search that stops at a limit refuses instead of passing what it did not read."""
    DIS = 'gh workflow dis' + 'able 1'   # split: this file is read by the guard it tests

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}
        self.write('off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.write('ok.sh', '#!/bin/sh\ngh workflow list\n')

    def check(self, cmds, refused):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                (self.assertIsNotNone if refused else self.assertIsNone)(self.decide(cmd), cmd)

    def test_a_glob_names_the_script(self):
        self.check(['bash o*.sh', 'bash off.s[h]', 'bash of?.sh', 'sh ./o*', 'bash ./*f.sh', '. o*.sh',
                    'source off.s[h]', 'bash o*.sh x y', 'cd sub && bash ../o*.sh'], True)

    def test_text_the_shell_makes_in_the_name(self):
        self.write('1.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.check(['bash $((1)).sh', 'bash "$PWD/off.sh"', 'bash "${PWD}/off.sh"', 'bash "$(pwd)/off.sh"',
                    'bash "$X/off.sh"', 'bash "o$X.sh"'], True)

    def test_a_path_run_as_a_command(self):
        self.check(['./o*.sh', './off.s[h] x', '"$PWD/off.sh"', 'for f in ./*.sh; do "$f"; done'], True)
        os.chmod(os.path.join(self.dir, 'off.sh'), 0o644)   # not executable: running it as a command fails
        self.check(['./o*.sh'], False)

    def test_a_for_over_a_glob(self):
        self.check(['for f in *.sh; do bash $f; done', 'for f in o*; do sh "$f"; done',
                    'for f in ./*.sh; do bash "$f"; done'], True)

    def test_a_name_that_looks_like_an_assignment(self):
        self.write('a=b.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.check(['bash a=b.sh', 'sh a=b.sh', 'bash -e a=b.sh'], True)

    def test_a_script_in_a_folder_below(self):
        self.write('sub/off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.check(['bash sub/o*.sh', 'bash */off.sh', 'bash "$D/sub/off.sh"'], True)

    def test_harmless_names_still_pass(self):
        # no file the name can be names a guarded token
        self.check(['bash ok*.sh', 'bash ok.s[h]', 'bash k*.sh', 'for f in ok*.sh; do bash $f; done',
                    'bash "$PWD/ok.sh"', 'bash a=c.sh', 'X=1 bash ok.sh', 'bash o*.txt', 'bash "$PWD/no.sh"',
                    'ls o*.sh', 'cat o*.sh', 'grep -n workflow o*.sh'], False)

    def test_the_over_refusal_this_adds(self):
        # hidden text is any text: $((2)) may be "off" as far as the guard knows, so a name that can be off.sh is
        # refused while off.sh is in the folder; write the name out (bash 2.sh)
        self.check(['bash $((2)).sh', 'bash "$X.sh"', 'bash "${N}f.sh"'], True)
        self.check(['bash 2.sh'], False)

    def refused_both_ways(self, cmds, cwd=None):
        """Each command is refused, by the full reading and with the fast exit on, and is never fast."""
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertFalse(self.g.quick_pass(cmd), cmd)
                self.assertIsNotNone(self.g.decide(cmd, cwd or self.dir, self.env), cmd)
                with mock.patch.object(self.g, 'QUICK', False):
                    self.assertIsNotNone(self.g.decide(cmd, cwd or self.dir, self.env), cmd)

    def test_a_limit_refuses(self):
        # round 1, both lenses: past a limit the search stopped and some files were never read, so the command is
        # refused (on c0ed8c8e63 it passed: the folder cap and the read cap let the rest through unread)
        for k in range(60):
            self.write(f'k{k:02d}.txt', '', 0o644)
        with mock.patch.object(self.g, 'NAME_SCAN', 50):   # more folder entries than it looks through
            for cmd in ('bash o*.sh', 'bash "$TOP/off.sh"', 'bash $((1))ff.sh', 'bash ok*.sh'):
                self.assertIn('could not check every file', self.decide(cmd) or '', cmd)
        with mock.patch.object(self.g, 'NAME_READ', 1):   # more files it can be than it reads whole
            self.assertIn('more than 1 files it can be', self.decide('bash *.sh') or '')
        self.assertIsNone(self.decide('bash ok*.sh'))   # within the limits: read, and harmless

    def test_the_limits_at_their_real_size(self):
        # the lens repros as they were: a folder of 4001 entries beside zz/off.sh, and 65 scripts of which the last
        # runs another file (the 64 read whole were harmless; zz.sh was only looked through for tokens)
        for k in range(4001):
            self.write(f'aa/f{k}', '', 0o644)
        self.write('zz/off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.refused_both_ways(['bash */off.sh', 'bash "$PWD/zz/off.sh"'])
        self.tmp.cleanup()
        os.makedirs(self.dir)
        for k in range(64):
            self.write(f'a{k:02d}.sh', 'true\n')
        self.write('zz.sh', 'bash hide/run.txt\n')
        self.write('hide/run.txt', self.DIS + '\n', 0o644)
        self.refused_both_ways(['for f in *.sh; do bash "$f"; done', 'bash *.sh'])

    def test_a_name_of_only_wildcards_is_each_file_it_can_be(self):
        # a glob is no variable: the folder decides what it is, and the guard can look (security lens blocker 2)
        self.refused_both_ways(['bash *', 'bash ./*', 'bash *.*', 'bash ?*', 'bash [o]*', 'bash [a-z]*',
                                'bash ???.??', 'sh *', 'source *', '. ./*', './*', 'for f in *; do bash "$f"; done',
                                'bash < *', 'cat * | bash'])
        self.write('clean/ok.sh', '#!/bin/sh\ngh workflow list\n')
        for cmd in ('bash *', 'bash ./*', 'for f in *; do bash "$f"; done', './*', 'cat * | bash'):
            with self.subTest(cmd=cmd):   # a folder whose files are harmless
                self.assertIsNone(self.g.decide(cmd, os.path.join(self.dir, 'clean'), self.env), cmd)

    def test_a_hidden_part_at_any_depth(self):
        # hidden text, then a path written out: followed part by part (both lenses: one folder down only, before)
        self.write('a/b/off.sh', f'#!/bin/sh\n{self.DIS}\n')
        os.remove(os.path.join(self.dir, 'off.sh'))
        self.write('sub/keep', '', 0o644)
        self.refused_both_ways(['bash "$PWD/a/b/off.sh"', 'bash "$(pwd)/a/b/off.sh"', '"$PWD/a/b/off.sh"',
                                'bash "$X/a/b/off.sh"', 'bash */*/off.sh', 'bash */b/off.sh', 'bash a/*/o*.sh',
                                'shopt -s globstar; bash **/off.sh', 'bash "$PWD"/a/b/o*.sh',
                                'bash "$PWD/sub/../a/b/off.sh"'])
        self.refused_both_ways(['bash "$PWD/../a/b/off.sh"', 'bash "$(pwd)/../a/./b/off.sh"'],
                               os.path.join(self.dir, 'sub'))
        # in quotes a * is a letter: the file o*.sh, which is not there
        self.check(['bash "$PWD/a/b/o*.sh"', 'bash "$PWD/a/off.sh"'], False)
        # mutant: a hidden part stands for one folder level only (no level, as $TOP may be, is not tried; $PWD is
        # the cwd since #1477 round 2)
        with mock.patch.object(self.g, 'hidden_levels', lambda: (1,)):
            self.assertIsNone(self.decide('bash "$TOP/a/b/off.sh"'), 'hidden_levels mutant')

    def test_a_shells_flags_hide_no_script(self):
        # code lens major, security lens major and minor: -e -i -l are switches, -o -O +O --rcfile take a word
        self.refused_both_ways(['bash -i o*.sh', 'bash -l o*.sh', 'bash -i "$PWD/off.sh"', 'bash -e o*.sh',
                                'sh -e ./of[f].sh', 'bash -e "$PWD/off.sh"', 'dash -e o*.sh', 'bash -eo pipefail o*.sh',
                                'bash -O extglob off.sh', 'bash +O nullglob off.sh', 'bash --rcfile /dev/null off.sh',
                                'bash --init-file /dev/null o*.sh', 'bash +x off.sh', 'bash -- o*.sh',
                                'bash - off.sh'])
        self.write('5', f'{self.DIS}\n')
        self.refused_both_ways(['bash 5'])   # after a shell a number is the script, not a time
        # a flag the guard cannot read may take the next word: which word is the script is not known
        self.refused_both_ways(['bash -$X ok.sh', 'zsh -9 ok.sh', 'bash $OPTS off.sh', 'bash "$@" off.sh'])
        self.check(['bash -x ok.sh', 'bash -o pipefail ok.sh', 'bash -O extglob ok.sh', 'bash --norc ok.sh',
                    'cat ok.sh | bash -s -- --flag', 'bash -c "echo hi" x', 'bash -$X', 'bash $OPTS ok.sh'], False)

    def test_a_script_on_stdin(self):
        # security lens major: the same glob at a redirect, and through cat
        self.refused_both_ways(['bash < o*.sh', 'cat o*.sh | bash', 'sh < ./of?.sh', 'cat ./o* | sh',
                                'bash -s < o*.sh', 'cat "$PWD"/o*.sh | bash'])
        self.check(['bash < ok*.sh', 'cat ok*.sh | bash', 'cat o*.sh', 'wc -l < o*.sh', 'bash < "$X"'], False)

    def test_the_pipe_rule_reads_the_files_a_glob_names(self):
        # #1387 with #1404's allow list for text into a shell: cat's glob is each file name_files() finds, read into
        # the shell (not refused unread as a name made at run time), so a match that is refused alone stays refused
        # by its own text, and harmless matches pass (red on the merge of both: `cat * | bash` in a clean folder)
        unread = 'a file named at run time'
        for cmd in ('cat o*.sh | bash', 'cat * | bash', 'cat ok.sh o*.sh | sh', 'cat [o]ff.sh | bash',
                    'cat ok*.sh off.s? | bash', 'cat ./o* | tee x | sh', 'cat o*.sh > y.sh; bash y.sh',
                    'shopt -s nullglob; cat *.sh | bash'):
            with self.subTest(cmd=cmd):
                why = self.decide(cmd)
                self.assertIsNotNone(why, cmd)
                self.assertNotIn(unread, why, cmd)   # refused by what off.sh says, read
        self.write('clean/ok.sh', '#!/bin/sh\ngh workflow list\n')
        self.write('clean/ok2.sh', 'echo hi\n')
        clean = os.path.join(self.dir, 'clean')
        for cmd in ('cat * | bash', 'cat ok*.sh | bash', 'cat *.sh | sh -s', 'cat ok*.sh | bash > log.txt',
                    'cat ok*.sh > y.sh; bash y.sh', 'cat zz*.sh | bash', 'cat ok*.sh | tr -d "\\r" | bash'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, clean, self.env), cmd)
        self.write('clean/zz.sh', f'{self.DIS}\n')   # the last match in any order is read too
        self.assertIsNotNone(self.g.decide('cat * | bash', clean, self.env))
        os.remove(os.path.join(clean, 'zz.sh'))
        # still refused unread: a $X part may name a file elsewhere, a glob that can name a file the same command
        # writes, and a search stopped at a limit
        for cmd in ('cat $X*.sh | bash', 'cat "$PWD"/ok*.sh | bash', 'cat ok*.sh "$X" | bash',
                    'echo hi > ok3.sh; cat ok*.sh | bash', 'cat ok*.sh | tee ok4.sh | bash'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.g.decide(cmd, clean, self.env), cmd)
        with mock.patch.object(self.g, 'NAME_READ', 1):
            self.assertIn('could not check every file', self.g.decide('cat *.sh | bash', clean, self.env) or '')

    def test_files_a_glob_joins_in_an_unknown_order(self):
        # a shell reads the files one after the other, in an order the text does not show (the locale, GLOBSORT=
        # -name): b.sh has no newline at its end, so its last line runs on into the first line of the next file.
        # Harmless in name order (a.sh, b.sh), the guarded call in the other; neither file names it alone
        self.write('mix/a.sh', DIS_TAIL + '\n')
        self.write('mix/b.sh', DIS_HEAD)
        mix = os.path.join(self.dir, 'mix')
        for cmd in ('cat *.sh | bash', 'GLOBSORT=-name; cat *.sh | bash', 'cat ?.sh | sh', 'cat [ab].sh > y; sh y'):
            with self.subTest(cmd=cmd):
                self.assertIn('an order the guard cannot know', self.g.decide(cmd, mix, self.env) or '', cmd)
        with mock.patch.object(self.g, 'ends_whole', lambda t: True):   # mutant: the order check gone
            self.assertIsNone(self.g.decide('cat a.sh b.sh | bash', mix, self.env))
            self.assertIsNone(self.g.decide('cat *.sh | bash', mix, self.env), 'ends_whole mutant')
        self.assertIsNotNone(self.g.decide('cat b.sh a.sh | bash', mix, self.env))   # the order the text shows
        # a harmless file before the glob runs on into its first file as well (cat ok.txt *.sh)
        self.write('mix2/a.sh', DIS_TAIL + '\n')
        self.write('mix2/0.txt', DIS_HEAD)
        mix2 = os.path.join(self.dir, 'mix2')
        self.write('mix2/c.sh', 'true\n')
        self.assertIn('an order the guard cannot know',
                      self.g.decide('cat 0.txt *.sh | bash', mix2, self.env) or '')
        self.assertIsNone(self.g.decide('cat 0.txt c.sh | bash', mix2, self.env))   # no glob: no order to know

    def test_ends_whole(self):
        for text in ('', 'true\n', 'echo a # c\n', 'if x; then y; fi\n', 'for f in a; do b; done\n',
                     'cat <<E\nx\nE\n', 'a && b\n', '{ a; }\n', '(a)\n', "echo 'x\ny'\n"):
            self.assertTrue(self.g.ends_whole(text), repr(text))
        for text in ("echo '\n", 'echo "\n', 'cat <<E\n', 'echo a |\n', 'echo a \\\n', 'echo a', '{ true\n',
                     '( true\n', 'if true; then\n', 'for f in a; do\n', 'while x; do\n', 'case x in\n', 'echo $(\n',
                     'echo `\n', 'X=(\n'):
            self.assertFalse(self.g.ends_whole(text), repr(text))

    def test_extglob_names(self):
        # security lens major: bash reads @(..) +(..) as one word with extglob on (a syntax error with it off)
        self.write('clean/ok.sh', '#!/bin/sh\ngh workflow list\n')
        self.refused_both_ways(['shopt -s extglob\nbash @(off).sh', 'shopt -s extglob\nbash +(of)f.sh',
                                'bash -O extglob -c "bash @(off).sh"', 'shopt -s extglob\nbash !(ok).sh',
                                'shopt -s extglob\nfor f in @(off).sh; do bash "$f"; done'])
        self.check(['!(false) && echo hi', 'echo "a@(b)"', 'echo a@b'], False)
        # an extglob part is read as any text: @(ok).sh is *.sh here, and off.sh is one (a known over-refusal)
        self.assertIsNotNone(self.decide('shopt -s extglob\nbash @(ok).sh'))
        self.assertIsNone(self.g.decide('shopt -s extglob\nbash @(ok).sh', os.path.join(self.dir, 'clean'),
                                        self.env))

    def test_for_values_with_hidden_parts(self):
        # code lens major: a value with a $ part, and */ with // in the body
        self.write('sub/off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.refused_both_ways(['for d in */; do bash "$d/off.sh"; done', 'bash "$PWD//sub/off.sh"',
                                'bash "$PWD/sub//off.sh"', 'for f in "$PWD"/o*.sh; do bash "$f"; done',
                                'for f in "$PWD"/sub/*; do "$f"; done'])
        self.check(['for f in "$PWD"/ok*.sh; do bash "$f"; done', 'for d in */; do ls "$d"; done'], False)

    def test_eval_and_a_cd_the_guard_cannot_follow(self):
        # security lens minor (on main too): eval's text is the command after eval; after a cd to a folder the
        # guard cannot know, a script named from that folder can be any file of that name
        w = os.path.join(self.dir, 'w')
        self.write('w/sub/off2.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.write('w/ok2.sh', '#!/bin/sh\ngh workflow list\n')
        self.refused_both_ways(['eval bash off.sh', 'eval bash ./o*.sh', 'eval "bash off.sh"'])
        self.refused_both_ways(['cd "$X" && bash off2.sh', 'cd s* && bash off2.sh', 'cd "$(echo sub)" && bash o*.sh',
                                'cd "$X" && ./off2.sh', 'cd "$X"; source ok2.sh', 'pushd "$X"; bash o*.sh',
                                'cd "$X" && bash /dev/null; bash ok2.sh'], w)
        self.assertIn('cd /full/path', self.g.decide('cd "$X" && bash ok2.sh', w, self.env))
        # resolved: an absolute name, a cd inside $(..) (it moves only that shell), a glob cd whose folders hold
        # no such script
        for cmd in (f'cd "$X" && bash {w}/ok2.sh', 'r="$(cd "$X" && pwd)"; bash ok2.sh', 'cd s* && bash ok2.sh',
                    'cd "$X" && bash "$X/ok2.sh"', 'cd "$X" && ls -la', 'eval bash ok2.sh'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.g.decide(cmd, w, self.env), cmd)

    def test_a_glob_too_deep_to_read_is_refused(self):
        # a glob in a script that scripts run: its files would only be looked through for tokens, so it refuses
        self.write('l1.sh', 'bash l2.sh\n')
        self.write('l2.sh', 'bash ok*.sh\n')
        self.write('l3.sh', 'bash ok.sh\n')
        self.assertIn('too deep', self.decide('bash l1.sh') or '')
        self.assertIsNone(self.decide('bash l3.sh'))
        # mutant: the guard reads one level deeper; the same glob is then read whole, and is harmless
        with mock.patch.object(self.g, 'MAX_DEPTH', self.g.MAX_DEPTH + 1):
            self.assertIsNone(self.decide('bash l1.sh'), 'depth mutant')

        # One sourced config glob in the script's own folder is read at the limit.
        self.write('l2.sh', '. "$(dirname "$0")"/conf/*.conf\n')
        self.write('conf/dev.conf', 'SETTING=1\n', 0o644)
        self.assertIsNone(self.decide('bash l1.sh'))
        self.assertIsNone(self.decide('bash l1.sh; bash l1.sh'))
        # The glob is listed before the command runs: a file the same command, or a script it runs, may put in
        # that folder is not what the guard read. Refused with files there, with none, and with no folder.
        self.write('payload', self.DIS + '\n', 0o644)
        self.write('w.sh', 'cp payload conf/00.conf\n')
        self.write('p1.sh', 'bash l2.sh\n')
        self.write('p2.sh', 'cp payload conf/00.conf; bash l2.sh\n')
        writes = ('cp payload conf/00.conf; ', 'mv payload conf/00.conf; ', 'ln -s ../payload conf/00.conf; ',
                  'cat payload > conf/00.conf; ', 'tee conf/00.conf < payload >/dev/null; ', 'rsync -a o/ conf/; ',
                  'tar -xf x.tar -C conf; ', 'mkfifo conf/00.conf; ', 'cp payload conf/00.conf & ',
                  'git checkout other -- conf; ', 'mkdir -p conf && cp payload conf/; ', 'bash w.sh; ')
        for state in ('files', 'empty', 'missing'):
            if state == 'empty':
                os.unlink(os.path.join(self.dir, 'conf', 'dev.conf'))
            elif state == 'missing':
                os.rmdir(os.path.join(self.dir, 'conf'))
            for cmd in [w + 'bash l1.sh' for w in writes] + ['bash p1.sh; bash p2.sh', 'bash p2.sh; bash p1.sh']:
                with self.subTest(state=state, cmd=cmd):
                    self.assertIsNotNone(self.decide(cmd), cmd)
            self.assertIsNone(self.decide('bash l1.sh'), state)
        self.write('conf/dev.conf', self.DIS + '\n', 0o644)
        self.assertIn('dev.conf', self.decide('bash l1.sh') or '')
        self.write('conf/dev.conf', '. "${PROFILE}.env"\n', 0o644)
        self.write('dev.env', 'SETTING=1\n', 0o644)
        self.assertIn('too deep', self.decide('bash l1.sh') or '')
        self.write('conf/dev.conf', 'SETTING=1\n', 0o644)
        self.write('l2.sh', '. "$(dirname "$0")/conf/$PROFILE.conf"\n')
        self.assertIn('too deep', self.decide('bash l1.sh') or '')

        self.write('l1.sh', 'bash chain/l2.sh\n')
        self.write('chain/l2.sh', '. "$(dirname "$0")"/conf/*.conf\n')
        self.write('chain/conf/dev.conf', 'SETTING=1\n', 0o644)
        outside = self.write('conf/outside.conf', 'SETTING=2\n', 0o644)
        match = os.path.join(self.dir, 'chain', 'conf', '00.conf')
        for target, why in ((outside, 'too deep'), ('/dev/stdin', 'too deep'), ('/dev/fd/2147483647', 'too deep')):
            with self.subTest(target=os.path.basename(target)):
                os.symlink(target, match)
                try:
                    self.assertIn(why, self.decide('bash l1.sh') or '')
                finally:
                    os.unlink(match)
        self.write('chain/l2.sh', '. "$(dirname "$0")"/../conf/*.conf\n')
        self.assertIn('too deep', self.decide('bash l1.sh') or '')
        self.write('chain/l2.sh', '. "$(dirname "$0")"/conf/*.conf\n')
        os.mkfifo(match)
        self.assertIn('too deep', self.decide('bash l1.sh') or '')
        os.unlink(match)
        self.write('linked/l2.sh', '. "$(dirname "$0")"/conf/*.conf\n')
        os.symlink('../conf', os.path.join(self.dir, 'linked', 'conf'))
        self.write('l1.sh', 'bash linked/l2.sh\n')
        self.assertIn('too deep', self.decide('bash l1.sh') or '')

    def test_mutants_of_the_limit_rule_let_the_lens_repros_through(self):
        # the tests above find the bug they are for: with no refusal at a limit, the capped search passes again
        for k in range(60):
            self.write(f'k{k:02d}.txt', '', 0o644)
        with mock.patch.object(self.g, 'NAME_SCAN', 50), mock.patch.object(self.g, 'name_limit', lambda *a: None):
            self.assertIsNone(self.decide('bash o*.sh'), 'name_limit mutant')
        with mock.patch.object(self.g, 'NAME_READ', 1), mock.patch.object(self.g, 'name_limit', lambda *a: None):
            self.assertIsNone(self.decide('bash *.sh'), 'name_limit mutant (reads)')

    def test_shapes_of_the_issue_already_refused_on_main(self):
        # listed in #1208 too, refused on 0eb2ed8fd4 already (${D:-.} since 5ada0a3bac): kept as they are
        for k in (1, 2, 3):
            self.write(f'l{k}.sh', f'bash {f"l{k + 1}" if k < 3 else "off"}.sh\n')
        self.check(['bash "${D:-.}/off.sh"', 'cd "$X" && bash off.sh', 'bash l1.sh'], True)

    def test_a_name_that_shows_nothing_reads_as_before(self):
        # `bash "$X"`: any file at all; the guard does not read the whole folder (as on main)
        self.check(['bash "$X"', 'bash $X', 'for f in $L; do bash "$f"; done'], False)


class Issue1387Round2Test(Case):
    """#1208, fix round 2 of PR #1387 (code lens and security lens, round 2): every repro of both comments, from
    tests/repro_1387_r2.py (tests/repro-1387-r2.sh runs the same lines and prints PASS/REFUSE for each). Red at
    4df30051da: 47 of the 114 lines as they should be. The fixes: an extglob word's $(..) is read; --rcfile and
    --init-file files (and BASH_ENV=/ENV= before a shell) are read, and a -c they take is no -c flag; a glob a
    variable or a loop copy makes, and a glob inside $(..) and <(..), is each file it can be; select is a loop;
    names match without regard to case (nocaseglob); a folder of up to 200 000 entries is listed, once per command;
    the glob marks are never emptied while a command is read (past their cap, a name of only wildcards refuses);
    a glob at cp/mv/ln/install/tee/cat > is every match's text; `cd "$(dirname "$0")"` and its kin in a script are
    the script's folder, a cd inside ( .. ) ends with it and pushd/popd undo theirs; ~+ is $PWD. The mutants below
    take one fix out each, and its repro passes again."""
    DIS = 'gh workflow dis' + 'able 1'   # split: this file is read by the guard it tests

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import repro_1387_r2
        cls.r = repro_1387_r2
        cls.big = tempfile.TemporaryDirectory()   # the 81 000-entry folder, made once
        repro_1387_r2.make_big(cls.big.name)

    @classmethod
    def tearDownClass(cls):
        cls.big.cleanup()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}
        self.write('off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.write('ok.sh', '#!/bin/sh\ngh workflow list\n')

    def decide(self, cmd, env=None):
        return self.g.decide(cmd, self.dir, self.env if env is None else env)

    def test_every_repro_of_both_comments(self):
        # each line with the fast exit on and with it off; `want` is what bash makes of it (see repro_1387_r2.py)
        for comment, cmd, want, fast, full, _, note in self.r.run(self.g, self.big.name):
            with self.subTest(comment=comment, cmd=self.r.short(cmd)):
                self.assertEqual((fast, full), (want, want), note)

    def test_mutant_glob_marks_emptied_at_their_cap(self):
        # security lens blocker: the marks were emptied at 20 000 words, in the middle of a command
        self.write('ok.sh', ': ' + ' '.join(f'a*{k:03d}' for k in range(60)) + '\n')
        self.write('ok2.sh', 'bash *\n')
        with mock.patch.object(self.g, 'GLOB_CAP', 50):
            self.assertIsNotNone(self.decide('bash ok.sh; bash *'))
            # a glob word met after the cap is not noted: a name of only wildcards then refuses
            self.assertIn('more than 50 glob words', self.decide('bash ok.sh; bash ok2.sh') or '')

            def emptied(tok, star=False):   # round 1's mark: emptied once past the cap
                if len(self.g.GLOBBED) > 50:
                    self.g.GLOBBED.clear()
                    self.g.GLOBSTAR.clear()
                self.g.GLOBBED.add(tok)
                return tok
            with mock.patch.object(self.g, 'glob_mark', emptied):
                self.assertIsNone(self.decide('bash ok.sh; bash *'), 'emptied-marks mutant')

    def test_mutant_extglob_insides_not_read(self):
        cmd = f'shopt -s extglob\necho @($({self.DIS}))'
        self.assertIsNotNone(self.decide(cmd))
        with mock.patch.object(self.g.Lex, 'pattern_subs', staticmethod(lambda text: [])):
            self.assertIsNone(self.decide(cmd), 'extglob mutant')

    def test_mutant_rcfile_not_read(self):
        for cmd in ('bash --rcfile off.sh -i -c true', 'bash --init-file off.sh -i ok.sh',
                    'BASH_ENV=off.sh bash ok.sh'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd))
                with mock.patch.object(self.g, 'shell_start_reason', lambda *a: None):
                    self.assertIsNone(self.decide(cmd), 'rcfile mutant')

    def test_mutant_glob_copy_not_read(self):
        for cmd in ('cp o*.sh q.sh && bash q.sh', 'cat o*.sh > q && bash q', 'tee q < o*.sh; bash q'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd))
                # two rules read the glob's files, each by itself: this one (glob_texts) and #1404's pipe rule for a
                # file the command writes and runs (Fed.glob_file); a mutant of either alone is still refused
                no_copy = mock.patch.object(self.g, 'glob_texts', lambda *a, **k: ([], None))
                no_fed = mock.patch.object(self.g.Fed, 'glob_file', lambda self, name, k, copied=False: [''])
                for one in (no_copy, no_fed):
                    with one:
                        self.assertIsNotNone(self.decide(cmd))
                with no_copy, no_fed:
                    self.assertIsNone(self.decide(cmd), 'glob-copy mutant')

    def test_mutant_case_sensitive_names(self):
        cmd = 'shopt -s nocaseglob; bash O*.SH'
        self.assertIsNotNone(self.decide(cmd))
        with mock.patch.object(self.g, 'GLOB_FLAGS', re.S):
            self.assertIsNone(self.decide(cmd), 'nocaseglob mutant')

    def test_mutant_glob_copies_of_a_variable(self):
        # code lens major: f=*; bash $f (the shell globs an unquoted value) passed; the words such a value makes are
        # noted under the variable's name (GLOB_BY_NAME). Folder: only off.sh
        os.remove(os.path.join(self.dir, 'ok.sh'))

        class Forgets(dict):   # notes nothing
            def setdefault(self, key, default=None):
                return set()
        for cmd in ('f=*; bash $f', 'f=*; ./$f', 'f=./*; $f', 'f=*; g="$f"; bash $g'):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd))
                with mock.patch.object(self.g, 'GLOB_BY_NAME', Forgets()):
                    self.assertIsNone(self.decide(cmd), 'glob-value mutant')
        # a loop's copy (g="$f") and select keep the loop's mark
        self.check_refused(['for f in *; do g="$f"; bash "$g"; done', 'for f in *; do g=$f; bash $g; done',
                            'select f in *; do bash "$f"; break; done <<< 1'])

    def check_refused(self, cmds):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.decide(cmd), cmd)

    def test_mutant_no_script_folder(self):
        # code and security lens majors: without the script's own folder, the harmless idiom refuses again
        self.write('scripts/b.sh', 'echo b\n')
        self.write('run1.sh', 'cd "$(dirname "$0")"; ./scripts/b.sh\n')
        self.write('run2.sh', 'D="$(cd "$(dirname "${BASH_SOURCE[0]}")/scripts" && pwd)"; cd "$D"; bash b.sh\n')
        self.write('evil/run.sh', 'cd "$(dirname "$0")"; bash ./off.sh\n')
        self.write('evil/off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.assertIsNone(self.decide('bash run1.sh'))
        self.assertIsNone(self.decide('bash run2.sh'))
        self.assertIsNotNone(self.decide('bash evil/run.sh'))   # its folder is read, not the caller's
        with mock.patch.object(self.g.Lex, 'self_dir', lambda lx, inner: None):
            self.assertIsNotNone(self.decide('bash run1.sh'), 'script-folder mutant')
        # outside a script $0 is the agent's shell: not known, as before
        self.assertIsNotNone(self.decide('cd "$(dirname "$0")" && bash scripts/b.sh'))

    def test_each_folder_is_listed_once_per_command(self):
        # code lens minor: each line of a long script listed the same folders again (1.0 s for 300 lines)
        for a in range(8):
            for b in range(5):
                self.write(f'd{a}/x{b}.sh', 'echo x\n')
        self.write('many.sh', ''.join(f'bash "$A/$B/x{i % 5}.sh"\n' for i in range(100)))
        real = os.scandir
        seen = []

        def counted(path):
            seen.append(path)
            return real(path)
        with mock.patch.object(self.g.os, 'scandir', counted):
            self.assertIsNone(self.decide('bash many.sh'))
        self.assertEqual(len(seen), len(set(seen)), 'a folder listed twice in one command')
        self.assertLessEqual(len(seen), 10)


class Issue1387Round3Test(Case):
    """#1208, fix round 3 of PR #1387 (the composition round after #1404, state lens and security lens): the
    repros are the 'r3' lines of tests/repro_1387_r2.py (asserted by Issue1387Round2Test). Red at 0092d15abd: 7 of
    those 26 lines as they should be. The fixes: a glob into a shell is every name it makes, a symlink to another
    match too (cat prints both, joined); a glob after a `cd` the guard cannot follow is refused, as a named file
    is; a folder an earlier part of the line makes, copies, moves or links on the glob's path is a write the glob
    can name; a file fed to a shell that is no regular file or holds a NUL byte is refused. Each mutant below
    takes one fix out, and its repro passes again."""
    DIS = 'gh workflow dis' + 'able 1'   # split: this file is read by the guard it tests

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}
        self.write('x/off', f'#!/bin/sh\n{self.DIS}\n')

    def decide(self, cmd, sub=''):
        return self.g.decide(cmd, os.path.join(self.dir, sub), self.env)

    def test_mutant_one_name_per_file(self):
        # blocker (both lenses): b.sh -> a.sh; a.sh alone is an open quote, twice the quote closes and x/off runs
        self.write('a.sh', "echo '\nbash ./x/off\n")
        os.symlink('a.sh', os.path.join(self.dir, 'b.sh'))
        self.assertIn('joined in an order', self.decide('cat *.sh | bash') or '')
        real = self.g.name_files
        with mock.patch.object(self.g, 'name_files', lambda tok, ctx, exe=False, dirs=False, each=False:
                               real(tok, ctx, exe, dirs)):   # round 2: one name per file (by its real path)
            self.assertIsNone(self.decide('cat *.sh | bash'), 'one-name-per-file mutant')
        os.remove(os.path.join(self.dir, 'a.sh'))
        self.write('a.sh', 'echo a\n')   # a file that ends whole: twice is the same commands twice
        self.assertIsNone(self.decide('cat *.sh | bash'))

    def test_mutant_glob_after_lost_cd(self):
        # major (security): cd "$X" && cat *.sh | bash, as cd "$X" && cat x.sh | bash is refused
        self.write('w/ok2.sh', '#!/bin/sh\ngh workflow list\n')
        for cmd in ('cd "$X" && cat *.sh > ~/q.sh; bash ~/q.sh', 'cd "$X" && bash < *.sh'):
            with self.subTest(cmd=cmd):
                self.assertIn('after a `cd` to a folder', self.decide(cmd, 'w') or '')
                with mock.patch.object(self.g, 'lost_glob_reason', lambda tok: None):
                    self.assertIsNone(self.decide(cmd, 'w'), 'lost-cd mutant')
        self.assertIsNone(self.decide('cd w && cat *.sh | bash'))   # a cd the guard follows
        self.assertIsNone(self.decide('cd "$X" && cat /dev/null *.txt | grep x', 'w'))   # read, never run

    def test_mutant_folder_writes(self):
        # major (state) / minor (security): a folder made, copied, moved or linked on the glob's path
        self.write('ev/ok.sh', f'#!/bin/sh\n{self.DIS}\n')
        cmds = ('cp -r ev dx; cat d*/ok.sh | bash', 'mv ev dx; cat d*/ok.sh | bash',
                'ln -s ev dx; cat d*/ok.sh | bash', 'cp -r ev/ dst/; cat dst/*.sh | bash',
                'cp -r ev/. .; cat *.sh | bash')

        g, marks = self.g, '[' + self.g.HID + self.g.WILD + ']+'

        def file_names_only(fed, name, k):   # round 2: a target's name against the glob's last part only
            rx = re.compile(''.join('.*' if re.fullmatch(marks, x) else re.escape(x)
                                    for x in re.split('(' + marks + ')', os.path.basename(name)) if x), g.GLOB_FLAGS)
            return any(g.hidden(t) or rx.fullmatch(os.path.basename(t.rstrip('/')))
                       for j, ts in enumerate(fed.targets) if j != k for t in ts)
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertIn('a folder it makes, copies', self.decide(cmd) or '')
                with mock.patch.object(self.g.Fed, 'glob_written', file_names_only):
                    self.assertIsNone(self.decide(cmd), 'file-names-only mutant')
        self.assertIsNone(self.decide('cp -r ev dst/; cat x/*.txt | bash'))   # a folder off the glob's path

    def test_mutant_no_text_files(self):
        # minor (both lenses): a NUL byte (bash skips that line and runs the next), a named pipe (text at run time)
        with open(os.path.join(self.dir, 'a.sh'), 'wb') as f:
            f.write(b'\0\1\nbash x/off\n')
        os.makedirs(os.path.join(self.dir, 'p'))
        os.mkfifo(os.path.join(self.dir, 'p', 'f.sh'))
        cases = (('cat *.sh | bash', '', 'NUL byte'), ('cat a.sh | bash', '', 'NUL byte'),
                 ('bash < a.sh', '', 'NUL byte'), ('cat *.sh | bash', 'p', 'no regular file'),
                 ('cat f.sh | bash', 'p', 'no regular file'))
        for cmd, sub, why in cases:
            with self.subTest(cmd=cmd, sub=sub):
                self.assertIn(why, self.decide(cmd, sub) or '')
                with mock.patch.object(self.g, 'fed_file_text', lambda p: (self.g.read_text(p), self.g.unread(p))):
                    self.assertIsNone(self.decide(cmd, sub), 'read-as-empty mutant')
        self.assertIsNone(self.decide('cat /dev/null | bash'))
        self.assertIsNone(self.decide('cp a.sh app && ./app'))   # a copier's source: a compiled binary runs as before


class PipedShellTextReadAsHandedOnTest(Case):
    """#1208, after #1404 and #1387: the shapes both round-2 lens comments on #1404 found passing (every one passed
    on main f7ac5806a3 too), each a shape the guard's header says it refuses. Each test lists the repros (red on
    that main) and the everyday spellings next to them that must still pass; each mutant takes one fix out and its
    repros pass again."""
    DIS = 'gh workflow dis' + 'able 1'   # split: this file is read by the guard it tests

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}
        self.write('off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.write('ok.sh', '#!/bin/sh\necho ok\n')
        self.write('x.rev', self.DIS[::-1] + '\n', 0o644)
        self.write('d.json', '{"a": ["x", "y"]}\n', 0o644)

    def check(self, cmds, refused):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                (self.assertIsNotNone if refused else self.assertIsNone)(self.decide(cmd), cmd)

    def mutant(self, cmds, target, name, value):
        """Every cmd passes with `target.name` swapped for value (the fix taken out). The #1208 rules for names
        handed to a shell (the allow-list of -c texts, xargs' names read as scripts) refuse many of these on their
        own, so they are off here: each fix must hold without them."""
        g = self.g
        with mock.patch.object(target, name, value), mock.patch.object(g, 'name_text_reason', lambda t, w: None), \
                mock.patch.object(g, 'xargs_names_reason', lambda toks, ctx, loose: None), \
                mock.patch.object(g, 'handed_text_writes', lambda toks: False):
            for cmd in cmds:
                with self.subTest(mutant=name, cmd=cmd):
                    self.assertIsNone(self.decide(cmd), f'{name} mutant')

    HEREDOCS = ['cat <<EOF | bash\n\\$(rev x.rev)\nEOF', 'cat <<EOF | sh -s\nx=\\$(rev x.rev); \\$x\nEOF',
                'cat <<EOF > y.sh\n\\`rev x.rev\\`\nEOF\nsh y.sh', 'cat <<EOF | bash\n\\`rev x.rev\\`\nEOF',
                'bash <<EOF\n\\$(rev x.rev)\nEOF', 'f=$(mktemp); cat > "$f" <<EOF\n\\$(rev x.rev)\nEOF\nbash "$f"']

    def test_an_unquoted_heredoc_is_read_as_the_shell_hands_it_on(self):
        # code lens major 1: \$(..) and \`..\` in an unquoted body are live $(..) and `..` in the text handed on
        self.check(self.HEREDOCS, True)
        self.check(['cat <<EOF | bash\necho $HOME\nEOF', 'cat <<EOF | bash\necho \\$HOME\nEOF',
                    "cat <<'EOF' | bash\necho \\$(rev x.rev)\nEOF", 'cat <<EOF | bash\necho a \\\nb\nEOF',
                    'cat <<EOF | bash\necho $(date)\nEOF', "cat <<'EOF' > y.sh\necho hi\nEOF\n./y.sh"], False)
        self.mutant(self.HEREDOCS, self.g, 'doc_unescape', lambda text, subs_only=False: text)

    EVALS = ['rev x.rev | eval "$(cat)"', 'rev x.rev | bash -c \'eval "$(cat)"\'',
             'rev x.rev | sh -c \'eval "$(cat)"\'', "rev x.rev | bash -c 'source <(cat)'", 'rev x.rev | . <(cat)']

    def test_eval_and_source_of_text_made_at_run_time_read_stdin(self):
        # code lens major 2, security lens major 4: eval/source of a $(..) or <(..) in a command a pipe feeds
        self.check(self.EVALS, True)
        self.check(['cat ok.sh | eval "$(cat)"', 'cat ok.sh | bash -c \'eval "$(cat)"\'', 'echo x | eval echo'],
                   False)
        g, real = self.g, self.g.stdin_sink

        def old_sink(toks, depth=0):   # main: eval and source of a hidden word are no sink
            core = g.core_toks(toks)
            h, via = g.head(core)
            if h is not None and g.hidden(core[h]) and g.c_script(core) is None and via & {'eval', 'shell'}:
                return ''
            return real(toks, depth)
        with mock.patch.object(g, 'psub_shell', lambda toks: False):   # `. <(cat)`: also a <(..) script (#1477 r2)
            self.mutant(self.EVALS, g, 'stdin_sink', old_sink)

    ENV_I = ['rev x.rev | env -i bash', 'rev x.rev > y.sh; env -i bash y.sh', 'env -i bash off.sh',
             'env -i -u HOME bash off.sh', 'env -0 -v bash off.sh']

    def test_env_switches_take_no_word(self):
        # security lens majors 3 and 4: `env -i` read -i as a flag that takes `bash`
        self.check(self.ENV_I, True)
        self.check(['env -i bash ok.sh', 'env -u HOME bash ok.sh', 'env -C /tmp ls', 'echo hi | env -i cat'], False)
        self.g._HEADS.clear()
        with mock.patch.dict(self.g.WRAP_VALUE):   # env without its own table: the old guess (ARG_FLAGS)
            del self.g.WRAP_VALUE['env']
            for cmd in self.ENV_I[:2]:   # the other three are refused on main too, by the file's own reading
                with self.subTest(mutant='WRAP_VALUE', cmd=cmd):
                    self.assertIsNone(self.decide(cmd), 'WRAP_VALUE mutant')
        self.g._HEADS.clear()

    NESTED = ["rev x.rev > y.sh; sh -c 'sh y.sh'", "rev x.rev > y.sh; bash -c 'source y.sh'",
              'rev x.rev > y.sh; bash -c ./y.sh', "rev x.rev > y.sh; eval 'bash y.sh'",
              'rev x.rev > y.sh; eval bash y.sh', "rev x.rev > y.sh; sh -c 'cat y.sh | sh'",
              "rev x.rev > y.sh; sh -c 'sh < y.sh'", """rev x.rev > y.sh; sh -c "bash -c 'bash y.sh'\""""]

    def test_a_written_file_run_inside_shell_text(self):
        # security lens major 3: the same-command write rule looked at top-level commands only
        self.check(self.NESTED, True)
        self.check(["echo 'echo hi' > y.sh; sh -c 'sh y.sh'", "jq . d.json > y.json; sh -c 'cat y.json | wc -l'",
                    "rev x.rev > y.txt; sh -c 'cat y.txt | wc -l'"], False)
        g = self.g

        def top_only(fed, toks, depth):   # main: the text of sh -c / eval is not looked into
            h, via = g.head(toks)
            if h is None or g.hidden(toks[h]) or g.syntax_only(toks):
                return []
            if 'eval' in via or g.c_script(toks) is not None:
                return []
            return [('shell' if 'shell' in via else 'exec', toks[h])]
        self.mutant(self.NESTED, g.Fed, 'toks_runs', top_only)

    XARGS = ['rev x.rev | xargs -0 sh -c', 'rev x.rev | xargs -I{} sh -c {}', 'rev x.rev | xargs -I{} bash -c {}',
             'rev x.rev | xargs -I % sh -c %', 'rev x.rev | xargs --replace sh -c {}']

    def test_xargs_whose_script_is_its_input(self):
        # code lens major 3, security lens major 4: xargs puts what it reads where the -c script goes
        self.check(self.XARGS, True)
        self.check(['jq -r .a d.json | xargs -I{} sh -c \'echo "$1"\' _ {}', 'ls | xargs -n1 sh -c \'echo "$0"\'',
                    "ls | xargs -I{} bash -c 'echo {}'", 'cat ok.sh | xargs -0 sh -c', 'ls | xargs -n1 echo'], False)
        with mock.patch.object(self.g, 'xargs_runs_words', lambda toks, via: False):   # #1477: also a wrapper
            self.mutant(self.XARGS, self.g, 'xargs_input_script', lambda toks, h: False)  # with no command word

    def test_symlinks_are_followed_both_ways(self):
        # code lens major 4, security lens major 3: a symlink an earlier call left (z.sh -> y.sh)
        os.symlink('y.sh', os.path.join(self.dir, 'z.sh'))
        cmds = ['rev x.rev > y.sh; bash z.sh', 'rev x.rev > z.sh; bash y.sh', 'rev x.rev > z.sh; cat y.sh | bash']
        self.check(cmds, True)
        self.check(["echo 'echo hi' > z.sh; bash y.sh", 'rev x.rev > z.txt; bash y.sh'], False)
        self.mutant(cmds, self.g, 'real_path', self.g.resolve_path)

    def test_a_folder_a_copier_moves(self):
        # security lens major 3: mkdir e; .. > e/y.sh; mv e f; bash f/y.sh (and a folder an earlier call left)
        self.write('ev/off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.write('ev/ok.sh', '#!/bin/sh\necho ok\n')
        cmds = ['mkdir e; rev x.rev > e/y.sh; mv e f; bash f/y.sh', 'mkdir e; rev x.rev > e/y.sh; cp -r e f; ./f/y.sh',
                'mv ev dx; bash dx/off.sh', 'cp -r ev dx; bash dx/off.sh', 'mkdir dx; cp -r ev dx/; bash dx/ev/off.sh',
                'ln -s ev dx; bash dx/off.sh']
        self.check(cmds, True)
        self.check(['mv ev dx; bash dx/ok.sh', 'cp -r ev dx; bash dx/ok.sh',
                    "mkdir e; echo 'echo hi' > e/y.sh; mv e f; bash f/y.sh"], False)
        self.mutant(cmds, self.g.Fed, 'below', lambda fed, j, name=None: [])

    def test_a_script_that_is_no_regular_file(self):
        # security lens major 1: a symlink to /dev/stdin or a named pipe read as an empty file
        os.symlink('/dev/stdin', os.path.join(self.dir, 's'))
        os.mkfifo(os.path.join(self.dir, 'p'))
        cmds = ['rev x.rev | bash s', 'rev x.rev | source s', 'bash p', '. ./p', 'cat ok.sh | sh s']
        self.check(cmds + ['ln -sf /dev/stdin q && rev x.rev | cat q | bash', 'ln -s p q; bash q',
                           'rev x.rev | cat s | bash', 'cat p | bash', 'bash < p', 'cp p y.sh; bash y.sh'], True)
        self.check(['bash /dev/null', 'cat ok.sh | bash /dev/stdin', 'ln -s ok.sh q; bash q',
                    'cp /dev/null y.sh; bash y.sh', 'echo hi | cp /dev/stdin y.txt'], False)
        self.mutant(cmds, self.g, 'stream_script_reason', lambda tok, ctx: None)
        with mock.patch.object(self.g, 'run_time_feed_reason', lambda runs: None):   # also a stream link (#1477 r2)
            self.mutant(['ln -sf /dev/stdin q && rev x.rev | cat q | bash'], self.g.Fed, 'stream_source',
                        lambda fed, word, name: None)

    def test_shell_O_takes_a_word(self):
        # security lens major 2: refused on main already (#1387 reads a shell's flags by its own rules); kept here
        self.check(['rev x.rev | bash -O extglob', 'rev x.rev | bash -O extglob -s', 'bash -O extglob off.sh',
                    'bash +O extglob off.sh', 'rev x.rev > y.sh; bash -O extglob y.sh'], True)
        self.check(['bash -O extglob ok.sh', 'bash -o errexit ok.sh', 'cat ok.sh | bash -O extglob'], False)

    def test_a_copy_next_to_inline_python_is_no_flow(self):
        # over-refusal on main: `cp -p F F.bak && python3 - <<'EOF'` where F names a ruleset. python's whole program
        # is in the text, and the copy gives it no text it could not open already; any other flow still counts
        self.write('rs.json', '{"url": "repos/o/r/rulesets/7"}\n', 0o644)
        ok = ["cp -p rs.json rs.json.bak && python3 - <<'EOF'\nimport json\nprint(json.load(open('rs.json')))\nEOF",
              "cp rs.json rs.bak && python3 -c 'print(1)'", "mv rs.json old.json; python3 - <<'EOF'\nprint(1)\nEOF"]
        self.check(ok, False)
        self.check(["cp rs.json x.py && python3 -c 'import x'", 'cp rs.json rs.bak && python3 x.py',
                    "cat rs.json > b.json && python3 -c 'print(1)'", 'cp rs.json rs.bak; python3 - < q.py',
                    "cp rs.json rs.bak && python3 - <<EOF\nprint('$HOME')\nEOF", "cp rs.json rs.bak && node -e '1'",
                    "echo 'repos/o/r/rulesets/7' > f.txt; python3 -c 'print(1)'"], True)
        with mock.patch.object(self.g, 'inline_program', lambda *a: False):
            for cmd in ok:
                with self.subTest(mutant='inline_program', cmd=cmd):
                    self.assertIsNotNone(self.decide(cmd), 'inline_program mutant')

    def test_a_syntax_check_of_several_files_passes(self):
        # reported over-refusal: `bash -n a.sh b.sh` passes on main as here (not reproduced); pinned
        self.write('a.sh', 'echo a\n')
        self.write('b.sh', 'echo b\n')
        self.check(['bash -n a.sh b.sh', 'bash -n a.sh off.sh', 'sh -n ok.sh a.sh', 'bash -n *.sh',
                    'for f in *.sh; do bash -n "$f"; done'], False)


class ShellWrappersLinksAndFoldersTest(Case):
    """#1208, fix round 1 of #1477: what both security lenses found passing on its head bc568f6ab0 (each red there;
    the first passes on that head only, a regression of its env table). Each test lists the lens's own repros and
    the everyday spellings next to them that must still pass; each mutant takes one fix out and its repros pass."""
    DIS = PipedShellTextReadAsHandedOnTest.DIS
    check, mutant = PipedShellTextReadAsHandedOnTest.check, PipedShellTextReadAsHandedOnTest.mutant

    def setUp(self):
        Case.setUp(self)
        self.env = {'HOME': self.dir}
        self.write('off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.write('ok.sh', '#!/bin/sh\necho ok\n')
        self.write('x.rev', self.DIS[::-1] + '\n', 0o644)
        self.write('d.json', '{"a": ["x", "y"]}\n', 0o644)

    def heads_mutant(self, cmds, target, name, value):
        self.g._HEADS.clear()
        try:
            self.mutant(cmds, target, name, value)
        finally:
            self.g._HEADS.clear()

    WRAPS = ['rev x.rev | env -a x bash', 'rev x.rev | env --argv0 x bash', 'rev x.rev | env -iu HOME bash',
             'rev x.rev | sudo -k bash', 'rev x.rev | command -p bash']

    def test_each_wrapper_reads_its_own_flags(self):
        # the regression (env -a was refused on main: -a took a word in ARG_FLAGS), and the clusters and switches
        self.check(self.WRAPS + ['rev x.rev | time -p bash'], True)
        self.check(['sudo -u root ls', 'sudo -k ls', 'sudo -E apt-get update', 'time -p make', 'time ls',
                    'command -v bash', 'command -p ls', 'nice -n 5 bash ok.sh', 'timeout 5 bash ok.sh',
                    'env -a x bash ok.sh', 'env -i HOME=/tmp bash -c "echo hi"', 'stdbuf -oL bash ok.sh | cat'],
                   False)
        self.heads_mutant(self.WRAPS[2:], self.g, 'wrapper_flag', lambda t, wrap: t in self.g.ARG_FLAGS)

    SPLIT = ["rev x.rev | env -S 'bash -s'", 'rev x.rev | env -S"bash -s"', "rev x.rev | env -iS 'bash -s'",
             'rev x.rev | env --split-string=bash', "rev x.rev | env --split-string='sh -s'",
             "rev x.rev > y.sh; env -S 'bash y.sh'"]

    def test_env_split_string_starts_the_command(self):
        self.check(self.SPLIT, True)
        self.check(['env -S "echo hi"', "env -S 'bash ok.sh'", "echo hi | env -S 'cat -n'"], False)
        self.mutant(self.SPLIT, self.g, 'split_reading', lambda toks: None)

    LINKS = ['ln -s y.sh z.sh; rev x.rev > z.sh; bash y.sh', 'ln -sf y.sh z.sh && rev x.rev > z.sh && bash y.sh',
             'mkdir e; ln -s e f; rev x.rev > f/y.sh; bash e/y.sh', 'ln y.sh z.sh; rev x.rev > z.sh; bash y.sh']

    def test_links_the_same_command_makes(self):
        self.check(self.LINKS, True)
        self.check(['ln -s ok.sh z.sh; bash z.sh', 'ln ok.sh z.sh; bash z.sh', 'ln -sf ok.sh run.sh && ./run.sh',
                    "ln -s y.sh z.sh; echo 'echo hi' > z.sh; bash y.sh", 'ln -s y.txt z.txt; rev x.rev > z.txt'],
                   False)
        self.mutant(self.LINKS, self.g, 'text_links', lambda toks: [])

    def test_a_hard_link_an_earlier_call_left(self):
        self.write('y.sh', 'echo hi\n')
        os.link(os.path.join(self.dir, 'y.sh'), os.path.join(self.dir, 'z.sh'))
        cmds = ['rev x.rev > z.sh; bash y.sh', 'rev x.rev > y.sh; ./z.sh']
        self.check(cmds, True)
        self.check(["echo 'echo hi' > z.sh; bash y.sh", 'bash y.sh'], False)
        g = self.g
        self.mutant(cmds, g.Fed, 'real', lambda fed, name, cwd: {g.real_path(name, cwd)})

    CHAINS = ['mkdir e; rev x.rev > e/y.sh; mv e f; mv f g; bash g/y.sh',
              'mkdir e; rev x.rev > e/y.sh; cp -r e f; cp -r f g; bash g/y.sh']

    def test_a_folder_moved_or_copied_twice(self):
        self.check(self.CHAINS, True)
        self.check(['mkdir e; cp ok.sh e/; mv e f; mv f g; bash g/ok.sh', 'mkdir -p a/b && cp ok.sh a/b/ && mv a c '
                    '&& bash c/b/ok.sh'], False)
        real = self.g.Fed.below
        self.mutant(self.CHAINS, self.g.Fed, 'below', lambda fed, j, name=None: real(fed, j))

    XARGS = ['rev x.rev | xargs -0 sh -c \'eval "$0"\'', 'rev x.rev | xargs -0 sh -c \'bash -c "$0"\'',
             'rev x.rev | xargs -0 sh -c \'sh -c "$0"\'', "rev x.rev | xargs -0 bash -c '$1' _",
             'rev x.rev | xargs -0 bash -c \'eval "$1"\' _', "rev x.rev | xargs -I{} sh -c '{};'",
             "rev x.rev | xargs -I{} sh -c '{} '", "rev x.rev | xargs -I{} sh -c ': ; {}'"]
    XARGS_BARE = ['rev x.rev | xargs -n4 env', 'rev x.rev | xargs -n4 sudo', 'rev x.rev | xargs -n4 nohup',
                  'rev x.rev | xargs -n4 command', 'rev x.rev | xargs -n4 timeout 9']

    def test_xargs_whose_script_runs_what_it_reads(self):
        self.check(self.XARGS + self.XARGS_BARE, True)
        self.check(["ls | xargs -0 sh -c 'for f; do wc -l \"$f\"; done' _", "ls | xargs -0 -I{} sh -c 'wc -l \"{}\"'",
                    "ls | xargs -I % sh -c 'echo %; wc -l %'", "ls | xargs -n1 sh -c 'echo \"$0\"'",
                    "git ls-files | xargs -0 bash -c 'echo \"$0\"'", 'ls | xargs -n1 echo',
                    'ls | xargs -n1 timeout 5 wc',
                    "find . -name '*.sh' -print0 | xargs -0 -n1 bash -n"], False)
        self.mutant(self.XARGS, self.g, 'runs_word', lambda text, mark, depth=0: False)
        self.mutant(self.XARGS_BARE, self.g, 'xargs_runs_words', lambda toks, via: False)

    SHELLS = ['rev x.rev | "$SHELL"', 'rev x.rev | bash -c \'exec "$0"\' bash']

    def test_a_shell_by_its_variable_or_its_own_words(self):
        self.check(self.SHELLS, True)
        self.check(['echo $SHELL', '"$SHELL" -c "echo hi"', 'cat ok.sh | "$SHELL"'], False)
        # a -c text that runs a word it is handed refuses even when the script is harmless: the #1208 allow-list is
        # the only proof (PR #1429 round 2)
        self.check(["bash -c 'exec \"$0\"' ok.sh"], True)
        self.mutant(self.SHELLS[:1], self.g, 'base_env', lambda home, shell=None: {'HOME': home})
        self.mutant(self.SHELLS[1:], self.g, 'c_bound', lambda toks, h, tail=None, rep=None: None)

    POSITIONAL = ["rev x.rev > y.sh; sh -c 'sh \"$1\"' _ y.sh", "rev x.rev > y.sh; bash -c 'source \"$0\"' y.sh",
                  "rev x.rev > y.sh; bash -c '. \"$1\"' _ y.sh", "rev x.rev > y.sh; sh -c 'sh \"$0\"' y.sh"]
    MOVED = ["mkdir sub; rev x.rev > sub/y.sh; bash -c 'cd sub; sh y.sh'",
             'mkdir sub; rev x.rev > sub/y.sh; env -C sub sh y.sh']

    def test_a_written_file_named_by_a_parameter_or_from_another_folder(self):
        self.check(self.POSITIONAL + self.MOVED, True)
        self.check(["bash -c 'cd /tmp; ls'", 'mkdir sub; env -C sub make',
                    "rev x.rev > y.sh; sh -c 'echo \"$1\"' _ y.sh"],
                   False)
        # harmless, but a -c text that runs a word it is handed passes only on the #1208 allow-list (PR #1429 round 2)
        self.check(["sh -c 'sh \"$1\"' _ ok.sh", "echo 'echo hi' > y.sh; sh -c 'sh \"$1\"' _ y.sh"], True)
        self.mutant(self.POSITIONAL, self.g, 'c_bound', lambda toks, h, tail=None, rep=None: None)
        self.mutant(self.MOVED[1:], self.g, 'chdir_of', lambda toks, h: None)

    DOCS = ['cat <<EOF | bash\n\\\\$(rev x.rev)\nEOF', 'bash <<EOF\n\\\\$(rev x.rev)\nEOF',
            'cat <<EOF | bash\neval "\\$(rev x.rev)"\nEOF']

    def test_a_backslash_pair_before_a_live_expansion(self):
        self.check(self.DOCS, True)
        self.check(['cat <<EOF | bash\necho \\\\$HOME\nEOF', 'cat <<EOF | bash\necho \\\\\\\\$(date)\nEOF',
                    'cat <<EOF | bash\necho \\$HOME \\$(date) \\`date\\`\nEOF', 'cat <<EOF | bash\necho a \\\\ b\nEOF'],
                   False)
        real = self.g.doc_unescape

        def pairs_kept(text, subs_only=False):   # the round's head: \\$( handed on as \$(
            return real(text, subs_only) if subs_only else re.sub(
                r'\\(\$\(|[$`\\\n])', lambda m: '' if m.group(1) == '\n' else m.group(1), text)
        self.mutant(self.DOCS[:2], self.g, 'doc_unescape', pairs_kept)

    def test_bash_env_is_a_script_the_shell_runs(self):
        cmds = ['rev x.rev > y.sh; BASH_ENV=y.sh bash -c :', 'rev x.rev > y.sh; env BASH_ENV=y.sh bash -c :',
                'rev x.rev > y.sh; ENV=y.sh sh -i']
        self.check(cmds, True)
        self.check(['BASH_ENV=ok.sh bash -c :', 'env BASH_ENV=ok.sh bash -c true',
                    "echo 'echo hi' > y.sh; BASH_ENV=y.sh bash -c :"], False)

    def test_a_stream_by_name_or_in_a_moved_folder(self):
        os.symlink('/dev/fd', os.path.join(self.dir, 's'))
        os.symlink('/proc/self', os.path.join(self.dir, 'p'))
        os.makedirs(os.path.join(self.dir, 'ev2', 'sub'))
        os.symlink('/dev/stdin', os.path.join(self.dir, 'ev2', 'sub', 's'))
        os.mkfifo(os.path.join(self.dir, 'ev2', 'q'))
        self.check(['rev x.rev | bash s/0', 'rev x.rev | bash p/fd/0', 'mv ev2 f; rev x.rev | bash f/sub/s',
                    'cp -r ev2 f; cat f/q | bash'], True)
        os.symlink('/dev/null', os.path.join(self.dir, 'n'))
        self.check(['bash n', 'cat ok.sh | bash', 'mkdir e2; cp ok.sh e2/; mv e2 f2; bash f2/ok.sh'], False)
        with open(os.devnull) as null, mock.patch.object(sys, 'stdin', null):
            self.assertIsNotNone(self.decide('rev x.rev | bash s/0'))   # also when the guard's stdin is /dev/null

    def test_a_copy_the_inline_program_names(self):
        # the cp + python3 rule of #1477 counts only a copy whose name the program does not show
        self.check(['cp off.sh r.bak; python3 -c \'import os; os.system("sh r.bak")\'',
                    'mv off.sh r.txt; python3 -c \'import os; os.system("sh r.txt")\'',
                    "cp -p off.sh off.sh.bak && python3 - <<'EOF'\nimport subprocess; subprocess.run([\"sh\", "
                    "\"off.sh.bak\"])\nEOF", 'cp off.sh q && python3 -c \'exec(open("q").read())\''], True)
        self.check(["cp -p off.sh off.sh.bak && python3 - <<'EOF'\nprint(1)\nEOF",
                    "cp -p d.json d.json.bak && python3 -c 'import json; print(json.load(open(\"d.json.bak\")))'"],
                   False)



class ShellTextEnvLinksAndXargsInputTest(Case):
    """#1208, fix round 2 of #1477: what both round-2 security lenses found passing on its head ec343e9c80 (each
    passed on main too; none a regression), one test per behaviour. Each test lists repros, the everyday spellings
    next to them that must still pass, and a mutant that takes the fix out so its repros pass again."""
    DIS = PipedShellTextReadAsHandedOnTest.DIS
    check, mutant = PipedShellTextReadAsHandedOnTest.check, PipedShellTextReadAsHandedOnTest.mutant
    setUp, heads_mutant = ShellWrappersLinksAndFoldersTest.setUp, ShellWrappersLinksAndFoldersTest.heads_mutant

    def test_env_split_string_by_envs_own_rules(self):
        # \_ is a blank, \c ends the value, a word that starts with # is a comment, ${X} may be no word, -S nests
        cmds = ["rev x.rev | env -S'bash\\_-s'", "rev x.rev | env -S 'bash #x'", "rev x.rev | env -S 'bash\\c'",
                "rev x.rev | env -S 'bash ${X}'", "rev x.rev > y.sh; env -S 'bash #x' y.sh",
                "rev x.rev | env -S 'ba${X}sh'", 'rev x.rev | env -S \'env -S "bash -s"\'']
        self.check(cmds, True)
        self.check(["env -S 'echo hi'", "env -S 'bash ok.sh'", "echo hi | env -S 'cat -n'", "env -S 'echo a\\_b #c'",
                    "env -S \"echo 'x y'\""], False)
        self.mutant(cmds[:4], self.g, 'env_words', lambda value: shlex.split(value))

    BODIES = ['cat <<EOF | bash\n\\\\\\\n$(rev x.rev)\nEOF', 'cat <<EOF | bash\n\\\\\\\\$(rev x.rev)\nEOF',
              'bash <<EOF\n\\\\\\\\$(rev x.rev)\nEOF', 'bash <<-EOF\n\\\\\\\\`rev x.rev`\nEOF']

    def test_backslashes_before_a_live_expansion_in_a_body(self):
        # read left to right (\\ then \<newline>), and no backslash handed on escapes the output of a live $(..)
        self.check(self.BODIES, True)
        self.check(['cat <<EOF | bash\necho \\\\$HOME\nEOF', 'cat <<EOF | bash\necho \\\\\\\\$(date)\nEOF',
                    'cat <<EOF | bash\necho \\$HOME \\$(date) \\`date\\`\nEOF', 'cat <<EOF | bash\necho a \\\\ b\nEOF',
                    'cat <<EOF | bash\necho a \\\nb\nEOF'], False)

        def old(text, subs_only=False):   # the round-1 head: \\ pairs first, a lookahead on the raw text
            def one(m):
                x = m.group(1)
                if subs_only:
                    return x if x in ('`', '$(') else m.group(0)
                if x == '\\' and text[m.end():m.end() + 1] in ('$', '`') and text[m.end():m.end() + 1]:
                    run = len(text[:m.end()]) - len(text[:m.end()].rstrip('\\'))
                    return '' if run // 2 % 2 else x
                return '' if x == '\n' else x
            return re.sub(r'\\(\$\(|[$`\\\n])', one, text)
        self.mutant(self.BODIES, self.g, 'doc_unescape', old)

    LINKS2 = ['touch y.sh; cp -s y.sh z.sh; rev x.rev > z.sh; bash y.sh',
              'touch y.sh; cp -l y.sh z.sh; rev x.rev > z.sh; bash y.sh',
              'touch y.sh; link y.sh z.sh; rev x.rev > z.sh; bash y.sh',
              'mkdir d; ln -s ../y.sh d/; rev x.rev > d/y.sh; bash y.sh',
              'ln -s "$PWD/y.sh" z.sh; rev x.rev > z.sh; bash y.sh']

    def test_links_made_by_cp_link_and_ln_into_a_folder(self):
        self.check(self.LINKS2, True)
        self.check(['cp -l ok.sh z.sh; bash z.sh', 'link ok.sh z.sh; bash z.sh', 'cp -s "$PWD/ok.sh" z.sh; bash z.sh',
                    'touch y.sh; cp y.sh z.sh; rev x.rev > z.sh; bash y.sh',
                    'mkdir d; ln -s ../ok.sh d/; bash d/ok.sh'],
                   False)
        self.heads_mutant(self.LINKS2[:4], self.g, 'text_links', lambda toks: [])

    def test_a_shell_fed_text_that_comes_while_it_runs(self):
        # a >(..) that runs what goes in, a <(..) as a piped shell's script, a stream link the command makes, a
        # stream as a shell's start file
        cmds = ['rev x.rev > >(bash)', 'rev x.rev 1> >(sh)', 'rev x.rev | bash <(cat)',
                'ln -s /dev/fd s; rev x.rev | bash s/0', 'ln -s /proc/self s; rev x.rev | bash s/fd/0',
                'rev x.rev | BASH_ENV=/dev/stdin bash -c :', 'rev x.rev | env BASH_ENV=/dev/stdin bash -c :']
        self.check(cmds, True)
        self.check(['echo hi > >(cat)', 'diff <(sort d.json) <(sort d.json)', 'source <(echo X=1)',
                    'ln -sf /dev/stdout log.txt', 'BASH_ENV=/dev/null bash -c :', 'bash <(echo echo hi)'], False)
        g = self.g
        with mock.patch.object(g, 'psub_shell', lambda toks: False):
            self.mutant(cmds[2:3], g, 'run_time_feed_reason', lambda runs: None)
        with mock.patch.object(g.Fed, 'stream_source', lambda fed, word, name: None):   # on macOS: /dev/fd stays
            self.mutant(cmds[:2] + cmds[3:5], g, 'run_time_feed_reason', lambda runs: None)
        with mock.patch.object(g, 'stream_script_reason', lambda tok, ctx: None):
            self.mutant(cmds[5:], g, 'std_stream', lambda word: word == '-')

    POS2 = ["rev x.rev > y.sh; sh -c 'for f; do sh \"$f\"; done' _ y.sh",
            "rev x.rev > y.sh; sh -c 'shift; sh \"$1\"' _ a y.sh", "rev x.rev > y.sh; sh -c 'set -- y.sh; sh \"$1\"'"]

    def test_a_written_file_named_by_moved_parameters(self):
        self.check(self.POS2, True)
        self.check(["sh -c 'for f; do sh -n \"$f\"; done' _ ok.sh",
                    "rev x.rev > y.txt; sh -c 'for f; do wc -l \"$f\"; done' _ ok.sh"], False)
        # harmless, but off the #1208 allow-list of texts handed names (PR #1429 round 2)
        self.check(["sh -c 'for f; do sh \"$f\"; done' _ ok.sh"], True)
        self.mutant(self.POS2[:2], self.g, 'moves_positionals', lambda text: False)

    STARTS = ['rev x.rev > y.sh; bash --init-file y.sh -i', 'rev x.rev > y.sh; BASH_ENV=y.sh ./ok.sh',
              'rev x.rev > y.sh; BASH_ENV="$PWD/y.sh" bash -c :']

    def test_a_written_start_file(self):
        self.check(self.STARTS, True)
        self.check(['BASH_ENV=ok.sh ./ok.sh', "echo 'echo hi' > y.sh; bash --init-file y.sh -i", 'ENV=dev ./ok.sh'],
                   False)
        self.mutant(self.STARTS[:2], self.g, 'start_words', lambda toks, h, via, any_program=False: [])

    FOLDERS = ['mkdir sub; rev x.rev > sub/y.sh; env -iC sub sh y.sh',
               'mkdir sub; rev x.rev > sub/y.sh; sudo -D sub sh y.sh',
               "mkdir -p a/b; rev x.rev > a/b/y.sh; bash -c 'cd a; cd b; sh y.sh'",
               'rev x.rev > y.sh; bash "$PWD/y.sh"']

    def test_a_written_file_from_another_folder_or_by_its_full_name(self):
        self.check(self.FOLDERS, True)
        self.write('sub/ok.sh', '#!/bin/sh\necho ok\n')
        self.check(['mkdir sub; env -iC sub ls', "mkdir -p a/b; cp ok.sh a/b/; bash -c 'cd a; cd b; sh ok.sh'",
                    'bash "$PWD/ok.sh"', 'cd sub; bash "$PWD/ok.sh"'], False)
        self.mutant(self.FOLDERS[:2], self.g, 'chdir_of', lambda toks, h: None)
        self.mutant(self.FOLDERS[3:], self.g, 'pwd_base', lambda ctx, plain, nest: {})

    XARGS2 = ['rev x.rev | xargs -0 bash -c \'bash <<< "$0"\'', 'rev x.rev | xargs -0 bash -c \'source <(echo "$0")\'',
              'rev x.rev | xargs -0 bash -c \'. /dev/stdin <<< "$0"\'',
              'rev x.rev | xargs -0 bash -c \'for a; do eval "$a"; done\' _',
              'rev x.rev | xargs -0 sh -c \'trap "$0" EXIT\'', "rev x.rev | xargs -I{} sh -c 'echo {} | sh'"]
    XARGS_CODE = ['rev x.rev | xargs -0 python3 -c', 'rev x.rev | xargs -0 perl -e', 'rev x.rev | xargs -0 node -e',
                  'rev x.rev | xargs -0 awk', 'rev x.rev | xargs -I{} python3 -c {}']

    def test_xargs_input_run_as_code_any_way(self):
        self.check(self.XARGS2 + self.XARGS_CODE, True)
        self.check(["ls | xargs -0 sh -c 'for f; do wc -l \"$f\"; done' _", "ls | xargs -I{} sh -c 'echo {}'",
                    "ls | xargs -0 -I{} sh -c 'test -f \"{}\" && echo ok'", "ls | xargs -I{} sh -c 'git log {}'",
                    "ls | xargs -I{} python3 -c 'print(\"{}\")'", "ls | xargs -n1 awk '{print}'",
                    "find . -print0 | xargs -0 -n1 sh -c 'bash -n \"$0\"'"], False)
        # `source <(echo "$0")` is refused by the #1208 sub text rule too (echo prints a word made at run time)
        self.mutant([c for c in self.XARGS2 if '<(echo' not in c], self.g, 'runs_input',
                    lambda text, mark: self.g.runs_word(text, mark))
        self.mutant(self.XARGS_CODE, self.g, 'code_from_input', lambda toks, at, h: False)

    def test_a_shell_by_a_default_or_behind_timeout_inf(self):
        cmds = ['rev x.rev | "${SHELL:-sh}"', 'rev x.rev | "${SHELL-bash}"', 'rev x.rev | timeout inf bash']
        self.check(cmds, True)
        self.check(['echo "${SHELL:-sh}"', 'cat ok.sh | "${SHELL:-sh}"', 'timeout inf sleep 1'], False)
        self.heads_mutant(cmds[2:], self.g, 'DUR_RE', re.compile(r'^\d+(\.\d+)?[smhd]?$'))


class ScriptRunnersTest(Case):
    """#1208, the runner group: a shell handed a script whose name only exists while the command runs passed every
    shape here on main (red there). `find .. -exec bash {} \\;` runs each file find names, `ls | xargs bash` each name
    the listing prints. The rule: the names are worked out from what the command shows (the folders find walks and
    its -name tests, the folder ls lists, the words echo, cat or a file give xargs) and each is read as the script,
    as `bash off.sh` reads off.sh. Where the names cannot be worked out (a pipe from a program the guard does not
    know, more files than it looks through) the command is refused.
    Still open: a shell function that runs the word it gets (`f() { bash "$1"; }; f off.sh`) passes as on main
    (#1208; the design that does not replay function bodies is #1595)."""
    DIS = 'gh workflow dis' + 'able 1'   # split: this file is read by the guard it tests

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir}
        self.write('off.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.write('ok.sh', '#!/bin/sh\ngh workflow list\n')

    def check(self, cmds, refused, cwd=None):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                got = self.g.decide(cmd, cwd or self.dir, self.env)
                (self.assertIsNotNone if refused else self.assertIsNone)(got, cmd)

    def refused_both_ways(self, cmds, cwd=None):
        """Each command is refused by the full reading and with the fast exit on, and is never fast."""
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertFalse(self.g.quick_pass(cmd), cmd)
                self.assertIsNotNone(self.g.decide(cmd, cwd or self.dir, self.env), cmd)
                with mock.patch.object(self.g, 'QUICK', False):
                    self.assertIsNotNone(self.g.decide(cmd, cwd or self.dir, self.env), cmd)

    def clean(self):
        """A folder of harmless scripts only, as a cwd."""
        d = os.path.join(self.dir, 'clean')
        self.write('clean/ok.sh', '#!/bin/sh\ngh workflow list\n')
        self.write('clean/run.sh', '#!/bin/sh\necho hi\n')
        return d

    def test_find_exec_runs_each_file_it_finds(self):
        self.refused_both_ways([
            'find . -name off.sh -exec bash {} \\;', 'find . -name off.sh -exec bash {} +',
            "find . -name 'o*.sh' -exec sh {} \\;", 'find . -exec bash {} \\;', "find . -name '*.sh' -exec bash {} +",
            'find -name off.sh -exec bash {} \\;', 'find . -maxdepth 1 -name off.sh -execdir bash {} \\;',
            "find . -name off.sh -ok bash {} ';'", 'find . -name off.sh -exec {} \\;',
            'find . -name off.sh -exec sudo bash {} \\;', "find . -name off.sh -exec sh -c 'bash {}' \\;",
            'find . -type f -exec bash -e {} \\;', 'find ./ -iname OFF.SH -exec bash {} \\;'])

    def test_find_exec_in_a_folder_below(self):
        self.write('sub/deep/off2.sh', f'#!/bin/sh\n{self.DIS}\n')
        os.remove(os.path.join(self.dir, 'off.sh'))
        self.refused_both_ways(['find sub -name off2.sh -exec bash {} \\;', 'find . -exec bash {} \\;',
                                'find sub/deep -execdir bash {} \\;'])
        # a -name that matches no file that names a token, a -maxdepth that stops above it
        self.check(["find . -name 'ok*' -exec bash {} \\;", 'find . -maxdepth 1 -exec bash {} \\;',
                    'find sub -name nothing -exec bash {} \\;'], False)

    def test_xargs_runs_each_name_it_reads(self):
        self.write('list.txt', 'ok.sh\noff.sh\n', 0o644)
        self.refused_both_ways([
            'ls | xargs bash', 'ls | xargs -n1 bash', "find . -name '*.sh' | xargs bash",
            "find . -name '*.sh' -print0 | xargs -0 bash", 'ls | xargs -I{} bash {}', 'ls | xargs -I {} bash {}',
            'ls | xargs -n1 sh -e', 'cat list.txt | xargs -n1 bash', 'xargs -n1 bash < list.txt',
            'xargs -a list.txt -n1 bash', 'printf "%s\\n" ok.sh off.sh | xargs -n1 bash', 'ls . | xargs bash',
            "ls | xargs -I{} sh -c 'bash {}'"])

    def test_xargs_from_a_program_the_guard_cannot_follow(self):
        # the names come from output the guard cannot know: refused, whatever the folder holds
        d = self.clean()
        self.check(['git ls-files | xargs bash', 'mytool | xargs -n1 sh', 'ls | sort | xargs bash',
                    'mytool | xargs -I{} bash {}', '{ ls; } | xargs bash'], True, d)
        self.assertIn('Name the script', self.g.decide('mytool | xargs bash', d, self.env) or '')

    def test_xargs_replace_into_a_shell_text_from_a_program_the_guard_cannot_follow(self):
        # the -c text decides: one that runs the name (also through $1, $0, eval, a nested shell) refuses, one that
        # only reads it as data passes, as on main (#1404's test_xargs_into_sh_c_is_judged_by_its_script)
        d = self.clean()
        self.check(["mytool | xargs -I{} sh -c 'bash {}'", "mytool | xargs -I{} sh -c '{}'",
                    """mytool | xargs -I{} sh -c 'bash "$1"' _ {}""", """mytool | xargs -I{} sh -c '. "$0"' {}""",
                    "mytool | xargs -I{} sh -c 'eval {}'", """mytool | xargs -I{} bash -c 'echo; sh -c "bash {}"'""",
                    "mytool | xargs -I{} sh -ec 'cd /tmp && {} --x'", "mytool | xargs -I{} sudo bash -c 'sh {}'",
                    "mytool | xargs -I{} sh -c 'python3 {}'"], True, d)
        self.check(["""mytool | xargs -I{} sh -c 'echo "$1"' _ {}""", "mytool | xargs -I{} echo {}",
                    """mytool | xargs -I{} bash -c 'git show "$1" | head -3' _ {}"""], False, d)
        # pasted into the text, the name is shell code (`x; bash off.sh`): refused
        self.check(["mytool | xargs -I{} sh -c 'echo {}'", "mytool | xargs -I{} bash -c 'git show {} | head -3'"],
                   True, d)
        # a script handed the name as an argument may run it ("$1"): the guard does not follow it, so no proof
        self.check(["mytool | xargs -I{} sh -c 'bash ok.sh {}'", """mytool | xargs -I{} sh -c 'bash ok.sh "$0"' {}"""],
                   True, d)

    def test_names_made_on_the_way_to_xargs(self):
        # a stage that changes or builds the names (sed, tr, printf with a format, echo with escapes), and input
        # the guard cannot read, refuse even in a folder of harmless scripts
        d = self.clean()
        self.write('clean/half.txt', 'ff.sh\n', 0o644)
        self.check(["sed 's/^/o/' half.txt | xargs bash", "printf 'o%sf.sh' f | xargs bash",
                    "echo -e 'o\\x66f.sh' | xargs bash", 'tr a b < half.txt | xargs bash', 'xargs bash < <(ls)',
                    'xargs -a <(ls) bash', 'xargs bash < later.txt'], True, d)
        self.check(['echo ok.sh run.sh | xargs -n1 bash',
                    'cat half.txt | xargs bash', 'sort half.txt | xargs -n1 bash'], False, d)

    def test_a_function_body_that_only_reads_the_word(self):
        self.check(['f() { local x="$1"; echo "$x"; }; f off.sh', 'f() { x="$1"; }; f off.sh'], False)

    def test_harmless_runs_still_pass(self):
        d = self.clean()
        self.check(['find . -name ok.sh -exec bash {} \\;', "find . -name '*.md' -exec grep -l disable {} +",
                    'find . -exec bash {} \\;', 'ls | xargs bash', 'ls | xargs -n1 bash -n', 'ls | xargs cat',
                    "find . -name '*.sh' | xargs grep -n workflow", 'f() { bash "$1"; }; f ok.sh',
                    'f() { echo "$1"; }; f off.sh', 'ls | xargs -I{} bash -c "echo {}"',
                    'f() { bash "$1"; }; f run.sh', 'git ls-files | xargs grep -n x', 'ls | xargs wc -l'], False, d)
        self.check(["find . -name '*.md' -exec grep -l disable {} +", 'ls | xargs cat', 'ls | xargs wc -l',
                    'f() { echo "$1"; }; f off.sh', "find . -name '*.sh' | xargs grep -n workflow",
                    'f() { bash "$1"; }; f ok.sh', 'find . -name ok.sh -exec bash {} \\;'], False)

    def test_too_many_files_refuses(self):
        # past a limit the guard has not read every file the command may run: refused, not passed
        d = self.clean()
        for k in range(30):
            self.write(f'clean/k{k:02d}.txt', '', 0o644)
        with mock.patch.object(self.g, 'LIST_SCAN', 20):
            for cmd in ('find . -exec bash {} \\;', 'ls | xargs bash'):
                self.assertIn('more files than', self.g.decide(cmd, d, self.env) or '', cmd)
        with mock.patch.object(self.g, 'LIST_READ', 5):
            self.assertIn('more files than', self.g.decide('find . -exec bash {} \\;', d, self.env) or '')
        self.assertIsNone(self.g.decide('find . -exec bash {} \\;', d, self.env))

    # PR #1429 review round 1 (security and code lens comments): each of these passed on 5591e74.
    def test_xargs_replace_into_shell_text_that_feeds_the_name_to_a_shell(self):
        # the -c text is no proof unless every command of it only reads the name as data (fail closed): stdin and
        # pipes, functions, set --, a copy then run, find -exec and the words that take shell text all refuse
        self.write('d.json', '{"a": ["off.sh"]}')
        src = "jq -r '.a[]' d.json | xargs -I{} "
        self.refused_both_ways([src + t for t in (
            "sh -c 'cat {} | sh'", "sh -c 'sh < {}'", "sh -c 'bash -s < {}'", "sh -c 'exec < {}; sh'",
            """sh -c 'bash <<< "$(cat {})"'""", """sh -c 'sh -c "$(cat {})"'""",
            """sh -c 'sh < "$1"' sh {}""", """sh -c 'f(){ bash "$1"; }; f {}'""",
            """sh -c 'set -- {}; bash "$1"'""", "sh -c 'cp {} y.sh; bash y.sh'",
            "sh -c 'echo {} | xargs bash'", """sh -c 'flock /tmp/l -c "bash {}"'""",
            "sudo sh -c 'cat {} | sh'", "env sh -c 'cat {} | sh'",
            """sh -c 'while read l; do eval "$l"; done < {}'""", """sh -c 'git -c alias.x="!bash {}" x'""",
            """sh -c 'trap "bash {}" EXIT'""", """sh -c 'su -c "bash {}"'""", "sh -c 'parallel bash ::: {}'",
            "sh -c 'cat {} > y.sh'", "sh -c 'echo $(bash {})'")] +
            ["git ls-files | xargs -I{} sh -c 'sh < {}'",
             "jq -r '.a[]' d.json | xargs -I@ sh -c 'find . -name @ -exec bash {} \\;'",
             # names after the text: $0 $1 .. of it
             """jq -r '.a[]' d.json | xargs -n1 sh -c 'bash "$0"'""",
             """jq -r '.a[]' d.json | xargs sh -c 'for f; do bash "$f"; done' sh"""])
        # data only: #1404's allow list, and reads of the name in a loop, a test or into /dev/null, the name
        # handed in as an argument ("$1", "$0")
        self.check(["""jq -r '.a[]' d.json | xargs -I{} sh -c 'echo "$1"' _ {}""",
                    """jq -r '.a[]' d.json | xargs -n1 sh -c 'echo "$0"'""",
                    """jq -r '.a[]' d.json | xargs -I{} bash -c 'echo "$1"' _ {}""",
                    """git log --format=%h | cut -c1-7 | xargs -I{} sh -c 'git show "$1" | head -3' _ {}""",
                    """jq -r '.a[]' d.json | xargs -I{} sh -c 'for f in "$1"; do echo "$f"; done' _ {}""",
                    """jq -r '.a[]' d.json | xargs -I{} sh -c 'test -f "$1" && cat "$1" > /dev/null 2>&1' _ {}"""],
                   False)

    def test_xargs_replace_into_a_word_that_takes_shell_text(self):
        # flock -c, parallel, su -c, trap, a BASH_ENV before the shell and a git alias count as running the name;
        # a command word that runs none of its words still passes
        self.write('d.json', '{"a": ["off.sh"]}')
        src = "jq -r '.a[]' d.json | xargs -I{} "
        self.refused_both_ways([src + t for t in (
            "flock /tmp/l -c 'bash {}'", "parallel bash ::: {}", "su -c 'bash {}'", "trap 'bash {}' EXIT",
            "env BASH_ENV={} bash -c true", "git -c alias.x='!bash {}' x")])
        self.check([src + t for t in ('mv {} {}.bak', 'grep -l x {}', 'git show {}', 'cp {} /tmp/x', 'bash -n {}')],
                   False)

    def test_a_name_that_is_only_part_of_a_word(self):
        # find prints its start folder and the path below it, -execdir ./name, ls a folder's entries by name: the
        # word `./{}` or `sub/{}` names the file there
        self.write('sub/off2.sh', f'#!/bin/sh\n{self.DIS}\n')
        self.refused_both_ways(['find . -name off.sh -exec bash ./{} \\;', 'find . -name off.sh -execdir bash ./{} \\;',
                                'ls | xargs -I{} bash ./{}', 'ls sub | xargs -I{} bash sub/{}'])
        self.check(['find . -name ok.sh -exec bash ./{} \\;', 'ls sub | xargs -I{} echo sub/{}'], False)

    def test_find_in_a_folder_the_guard_cannot_work_out(self):
        # a glob or a variable as find's start folder: refused when -exec runs the files, as `ls o* | xargs bash`
        self.refused_both_ways(['find * -name off.sh -exec bash {} \\;', 'find o* -exec bash {} \\;',
                                'find ./*.sh -exec bash {} \\;', 'find "$X" -name off.sh -exec bash {} \\;'])
        self.check(["find \"$X\" -name '*.sh' -exec grep -l x {} +", 'find * -name ok.sh -print'], False)

    def test_a_script_the_same_command_writes_before_the_runner(self):
        # what the guard reads now is not what runs: refused as `.. > n.sh; bash n.sh` is
        b64 = __import__('base64').b64encode(f'{self.DIS}\n'.encode()).decode()
        w = f'echo {b64} | base64 -d > n.sh; '
        self.refused_both_ways(['cp off.sh n.sh; find . -name n.sh -exec bash {} \\;',
                                w + 'find . -name n.sh -exec bash {} \\;',
                                w + 'chmod +x n.sh; find . -name n.sh -exec {} \\;', w + 'echo n.sh | xargs bash',
                                'echo n.sh > l.txt; cat l.txt | xargs bash'])
        # a written file no runner can name passes
        self.check(["echo hi > log.txt; find . -name ok.sh -exec bash {} \\;",
                    'echo hi > log.txt; echo ok.sh | xargs bash', 'echo hi > git; f() { "$@"; }; f git status'], False)

    def test_a_syntax_check_and_xargs_long_flags_cut_short(self):
        # bash -n under find -exec runs nothing; GNU getopt takes --rep for --replace and --arg-f for --arg-file
        self.write('list.txt', 'off.sh\n', 0o644)
        self.check(["find . -name '*.sh' -exec bash -n {} \\;"], False)
        self.refused_both_ways(['ls | xargs --rep=X bash X', 'xargs --arg-f list.txt bash'])

    def test_a_name_pasted_into_shell_text_is_shell_code(self):
        # PR #1429 round 1: a name the guard cannot follow, pasted by xargs -I{} into a shell's -c text, is read by
        # that shell as code: the name `x; bash off.sh` runs off.sh. Refused; the hint names the "$1" form
        self.write('d.json', '{"a": ["x; bash off.sh"]}', 0o644)
        self.write('x; bash off.sh', 'hi\n', 0o644)
        src = "jq -r '.a[]' d.json | xargs -I{} "
        cmds = [src + t for t in (
            "sh -c 'echo {}'", "bash -c 'git show {} | head -3'", """sh -c 'for f in {}; do echo "$f"; done'""",
            "sh -c 'test -f {} && cat {} > /dev/null 2>&1'", """sh -c 'echo "{}"'""", "sh -c 'cat \"$1\" {}' _ {}",
            "sudo sh -c 'echo {}'")] + [
            "git ls-files | xargs -I{} sh -c 'echo {}'", "jq -r '.a[]' d.json | xargs -I@ sh -c 'echo @'",
            "jq -r '.a[]' d.json | xargs --replace sh -c 'echo {}'", 'find "$D" -exec sh -c \'echo {}\' \\;',
            # names the guard can follow are each pasted in and read
            "ls | xargs -I{} sh -c 'echo {}'", "find . -name 'x;*' -exec sh -c 'echo {}' \\;"]
        self.refused_both_ways(cmds)
        for cmd in cmds[:3] + cmds[7:9]:
            with self.subTest(hint=cmd):
                self.assertIn('"$1"', self.g.decide(cmd, self.dir, self.env))
        # the name as an argument, read only: passes, also from a source or a folder the guard cannot follow
        self.check([src + t for t in (
            """sh -c 'echo "$1"' _ {}""", """sh -c 'cat "$1"' _ {}""", """bash -c 'git show "$1" | head -3' _ {}""",
            'echo {}', 'git show {}', 'grep -l x {}')] + [
            """jq -r '.a[]' d.json | xargs -n1 sh -c 'echo "$0"'""",
            """find "$D" -exec sh -c 'cat "$1"' _ {} \\;""", """find . -exec sh -c 'cat "$1"' _ {} \\;""",
            """find . -exec sh -c 'cat "$@"' _ {} +""", """ls | xargs -I{} sh -c 'echo "$1"' _ {}"""], False)

    def test_the_words_after_a_shell_text_are_its_positional_words(self):
        # code lens minor: `sh -c 'bash "$1"' _ off.sh` runs off.sh; the text is read with $0 $1 .. bound
        self.refused_both_ways([
            """bash -c 'bash "$1"' _ off.sh""", """sh -c '. "$0"' off.sh""", """sh -c 'bash "${2}"' _ ok.sh off.sh""",
            """sh -c '"$1"' _ ./off.sh""", """sh -c 'for f in "$@"; do bash "$f"; done' _ ok.sh off.sh""",
            """find . -name off.sh -exec sh -c 'bash "$1"' _ {} \\;""",
            """find . -name off.sh -exec sh -c 'bash "$1"' _ {} +""",
            """ls | xargs -I{} sh -c 'bash "$1"' _ {}"""])
        self.check(["""sh -c 'echo "$1"' _ off.sh""", """sh -c 'cat "$1"' _ ok.sh"""], False)
        # round 2: a text that runs a word it gets is no longer read with the words bound; it refuses (the
        # allow-list is the only proof), also when the script is harmless
        self.check(["""bash -c 'bash "$1"' _ ok.sh""", """sh -c 'bash "$1"' off.sh ok.sh""",
                    """find . -name ok.sh -exec sh -c 'bash "$1"' _ {} \\;"""], True)

    def test_a_shift_in_a_loop(self):
        # a -c text's loop over its words runs each one: off the allow-list, refused (the function forms: #1595)
        self.refused_both_ways(["""sh -c 'for f; do bash "$f"; done' _ ok.sh off.sh"""])
        self.check(['f() { while [ $# -gt 0 ]; do echo "$1"; shift; done; }; f off.sh',
                    'f() { for x in "$@"; do echo "$x"; done; }; f ok.sh off.sh', 'f() { bash "$@"; }; f ok.sh off.sh',
                    'f() { while [ $# -gt 0 ]; do bash "$1"; shift; done; }; f ok.sh ok.sh'], False)

    def test_find_that_follows_links(self):
        # code lens minor: find -L / -follow goes into a linked folder; a loop of links is walked once
        self.write('sub/off2.sh', f'#!/bin/sh\n{self.DIS}\n')
        os.makedirs(os.path.join(self.dir, 'q'))
        os.symlink('../sub', os.path.join(self.dir, 'q', 'l'))
        os.symlink('..', os.path.join(self.dir, 'q', 'up'))
        self.refused_both_ways(['find -L q -name off2.sh -exec bash {} \\;',
                                'find q -follow -name off2.sh -exec bash {} \\;', 'find -L q -exec bash {} +'])
        self.check(['find q -name off2.sh -exec bash {} \\;', 'find -L q -name ok2.sh -exec bash {} \\;'], False)

    # PR #1429 review round 2 (code and security lens comments): each of these passed on 3f05625. A shell's -c text
    # that gets names (words after it, or from xargs / find -exec) now passes only when it is on the allow-list.
    def test_round2_name_text_that_evaluates_the_name(self):
        # bash evaluates an array subscript in the name for test -v, [ -v ], $(( )) and ${!..}: `a[$(bash off.sh)]`
        self.write('d.json', '{"a": ["off.sh"]}', 0o644)
        self.write('d2.json', '{"a": ["a[$(bash off.sh)]"]}', 0o644)
        self.write('inj/a[$(bash off.sh)]', 'x\n', 0o644)
        j, j2 = "jq -r '.a[]' d.json | xargs ", "jq -r '.a[]' d2.json | xargs "
        self.refused_both_ways([
            j2 + """-I{} bash -c 'echo $(( $1 ))' _ {}""", j2 + """-I{} bash -c '[ -v "$1" ]' _ {}""",
            j2 + """bash -c 'echo $(( $1 ))' _""", j + """-I{} bash -c 'test -v "a[\\$(bash $1)]"' _ {}""",
            j2 + """-I{} bash -c 'test -v "$1"' _ {}""", """ls inj | xargs -I{} bash -c 'test -v "$1"' _ {}""",
            r"""find inj -type f -execdir bash -c 'test -v "${1#./}"' _ {} \;""",
            j2 + """-I{} bash -c '(( $1 ))' _ {}""", j2 + """-I{} bash -c 'let "x=$1"' _ {}""",
            j2 + """-I{} bash -c '[[ $1 -eq 1 ]]' _ {}""", j2 + """-I{} bash -c 'echo "${!1}"' _ {}""",
            j2 + """-I{} bash -c 'test "$0" "$1"' {} {}""", j2 + """-I{} bash -c 'printf -v "$1" x' _ {}"""])

    def test_round2_words_after_a_shell_text(self):
        # set --, a copy into a variable, `for f do`, a redirect, a nested shell, eval, IFS, a heredoc that swallows
        # the rest, and the -c flag after or before other flags: each runs off.sh in real sh/bash
        self.refused_both_ways([
            """sh -c 'set -- x "$1"; bash "$2"' _ off.sh""", """sh -c 'a=$1; bash "$a"' _ off.sh""",
            """sh -c 'for f do bash "$f"; done' _ ok.sh off.sh""", """sh -c 'sh < "$1"' _ off.sh""",
            """sh -c 'sh -c "bash \\"\\$1\\"" _ "$1"' _ off.sh""", """sh -c -e 'bash "$1"' _ off.sh""",
            """ls | xargs sh -c 'a=$0; bash "$a"'""", """sh -c 'x=$1; bash "$x"' _ off.sh""",
            """sh -c 'bash "$1"; cat <<E' _ off.sh""", """sh -c 'eval "bash \\$1"' _ off.sh""",
            """sh -c 'set -- off.sh; bash "$1"' _""", """sh -c 'IFS=,; bash $1' _ off.sh""",
            """sh -c -- 'bash "$1"' _ off.sh""", """bash +x -c 'bash "$1"' _ off.sh""",
            """bash -O extglob -c 'bash "$1"' _ off.sh""", """sh -e -c 'bash "$1"' _ off.sh""",
            """bash -o pipefail -c 'bash "$1"' _ off.sh""", """bash -c -- 'bash "$1"' _ off.sh"""])
        # a harmless script handed in the same way is refused too now (the allow-list is the only proof); the
        # refusal names the allowed form
        d = self.clean()
        for cmd in ("""bash -c 'bash "$1"' _ ok.sh""", r"""find . -name ok.sh -exec sh -c 'bash "$1"' _ {} \;"""):
            with self.subTest(cmd=cmd):
                self.assertIn('for f; do', self.g.decide(cmd, d, self.env) or '')

    def test_round2_shell_flags_before_the_script(self):
        # +x and -O NAME are flags of the shell, not its script: off.sh is the script
        self.refused_both_ways(['bash +x off.sh', 'bash -O extglob off.sh', 'bash +O extglob off.sh'])
        self.check(['bash +x ok.sh', 'bash -O extglob ok.sh'], False)

    def test_round2_name_text_allow_list(self):
        # names the guard cannot follow, read by a short list of readers: passes; anything else refuses
        self.write('d.json', '{"a": ["off.sh"]}', 0o644)
        src = "jq -r '.a[]' d.json | xargs "
        self.check([src + t for t in (
            """-I{} sh -c 'printf "%s\\n" "$1"' _ {}""", """-I{} sh -c '[ -f "$1" ] && wc -l "$1"' _ {}""",
            """-I{} sh -c 'stat "$1" 2>/dev/null' _ {}""",
            """-I{} sh -c 'file "$1" | grep -q text && head -n 1 "$1"' _ {}""",
            """sh -c 'for f; do wc -l "$f"; done' sh""", """sh -c 'for f do wc -l "$f"; done' sh""",
            """sh -c 'for f in "$@"; do echo "$f"; done' sh""", """-I{} sh -c 'sort -- "$1" | uniq -c' _ {}""",
            """-I{} sh -c 'git show --stat "$1" | head -3' _ {}""", """-I{} sh -c 'mv "$1" "$1.bak"' _ {}""",
            """-I{} sh -c 'shellcheck "$1" > /dev/null 2>&1 || echo "$1"' _ {}""")], False)
        self.refused_both_ways([src + t for t in (
            """-I{} sh -c 'printf "%b" "$1"' _ {}""", """-I{} sh -c 'cat "$1" > out.txt' _ {}""",
            """-I{} sh -c 'cat < "$1"' _ {}""", """-I{} sh -c 'cat $1' _ {}""", """-I{} sh -c 'echo "$#"' _ {}""",
            """-I{} sh -c 'uniq "$1" "$1.sh"' _ {}""", """-I{} sh -c 'sort "$1"' _ {}""",
            """-I{} sh -c 'git -C "$1" status' _ {}""", """-I{} sh -c 'wc -l "$1" &' _ {}""",
            """-I{} sh -c 'cat "$1" | sh' _ {}""", """-I{} sh -c 'read x < "$1"' _ {}""",
            """-I{} sh -c 'f() { cat "$1"; }; f "$1"' _ {}""", """-I{} sh -c 'cat <<E' _ {}""",
            """-I{} sh -c 'mytool "$1"' _ {}""", """-I{} sh -c 'cp "$1" "$2"' _ {} x""",
            """-I{} sh -c 'echo "$(cat "$1")"' _ {}""", """-I{} sh -c 'for f; do for g; do echo; done; done' _ {}""")])

    def test_round2_tilde_folders(self):
        # bash expands ~+ to $PWD and ~- to $OLDPWD: a start folder or path the guard does not work out
        self.refused_both_ways([r'find ~+ -name off.sh -exec bash {} \;', r'find . -name off.sh -exec bash ~+/{} \;',
                                'ls ~+ | xargs bash', r'find ~- -name off.sh -exec bash {} \;',
                                'ls ~+ | xargs -I{} bash {}'])

    def test_round2_xargs_splits_the_names(self):
        # xargs splits its input at line ends (and blanks, quotes, or the -d character): a listed name that holds
        # one hands the shell part of it, here `off.sh` of the cwd
        self.write('nl/x\noff.sh', 'x\n', 0o644)
        self.write('dq/aqoff.shq', 'x\n', 0o644)
        self.refused_both_ways(['ls nl | xargs -I{} bash {}', 'ls nl | xargs -n1 bash',
                                'find nl -type f | xargs -I{} bash {}', 'ls dq | xargs -d q -n1 bash',
                                'echo aqoff.shq | xargs -d q -n1 bash', """echo "o'f'f.sh" | xargs bash"""])
        # NUL-split names are whole, and a clean name passes
        self.check(['find nl -type f -print0 | xargs -0 -n1 bash', 'ls dq | xargs -n1 bash'], False)

    def test_a_name_that_starts_with_a_dash_is_a_flag(self):
        # xargs hands bash `-c` and then the next name: `bash -c TEXT` runs that name as shell text, which is no file
        # the guard reads as a script (the names come from a file, a listing or a filter of it)
        self.write('fl.txt', f'-c\n{self.DIS}\n', 0o644)
        self.write('ls/-c', 'x\n', 0o644)
        self.write('ls/ok.sh', 'echo ok\n', 0o644)
        self.check(["cat fl.txt | xargs -d '\\n' bash", "sort fl.txt | xargs -d '\\n' bash",
                    "xargs -d '\\n' bash < fl.txt", 'echo -c ok.sh | xargs bash', 'ls ls | xargs bash'], True)

    def test_round2_a_runner_that_writes_a_file_a_later_command_runs(self):
        # find -exec cp/mv/ln, uniq IN OUT and git --output=F write a file; a later `bash n.sh` must not pass
        self.refused_both_ways([
            r'find . -name off.sh -exec cp {} n.sh \; ; bash n.sh',
            r'find . -name off.sh -exec mv {} n.sh \; ; bash n.sh',
            r'find . -name off.sh -exec ln -s {} n.sh \; ; bash n.sh',
            r"""find . -name off.sh -exec bash -c 'cat "$1" > n.sh' _ {} \; ; bash n.sh""",
            r"""find . -name off.sh -exec sh -c 'cp "$1" n.sh' _ {} \; ; bash n.sh""",
            'uniq off.sh y.sh; bash y.sh', 'git diff --no-index --output=y.sh /dev/null off.sh; bash y.sh'])
        d = self.clean()
        self.check([r'find . -name ok.sh -exec grep -l x {} + ; bash ok.sh', 'uniq ok.sh; bash run.sh',
                    r'find . -name "*.txt" -exec cp {} /tmp/x \;'], False, d)

    def test_round3_a_shell_text_that_writes_a_name_it_was_handed(self):
        # a shell -c text on the allow-list may cp/mv the name it is handed into a new file: like find -exec, that
        # counts as writing any name, so a later script run of the same text refuses (also bash -c, sh -e -c, xargs)
        self.write('list.txt', 'off.sh\n', 0o644)
        self.refused_both_ways([
            """sh -c 'cp "$1" n.sh' _ off.sh; bash n.sh""", """sh -c 'mv "$1" "${1%.sh}.x"' _ off.sh; bash off.x""",
            """sh -c 'cp "$1" "$1.x"' _ off.sh; bash off.sh.x""", """bash -c 'cp "$1" n.sh' _ off.sh; bash n.sh""",
            """sh -e -c 'cp "$1" n.sh' _ off.sh; bash n.sh""", """sh -c 'cp "$1" n.sh' _ off.sh; ./n.sh""",
            """xargs sh -c 'cp "$1" n.sh' _ < list.txt; bash n.sh""",
            """xargs sh -c 'cp "$0" n.sh' < list.txt; bash n.sh""",
            """xargs -I{} sh -c 'cp "$1" n.sh' _ {} < list.txt; bash n.sh""",
            """sh -c 'chmod +x "$1"' _ off.sh; ./off.sh""", 'chmod +x off.sh; ./off.sh'])
        d = self.clean()
        self.check(["""sh -c 'mv "$1" "${1%.txt}.md"' _ a.txt""", """sh -c 'wc -l "$1"' _ ok.sh; bash ok.sh""",
                    """sh -c 'mv "$1" "${1%.txt}.md"' _ a.txt; git status"""], False, d)

    def test_round3_a_wrapper_option_value_named_like_a_shell(self):
        # PR #1429 round 3: `sudo -u bash` and `exec -a sh` give the wrapper an option value named like a shell. The
        # -c text is still found (main's rule, -c right before the text, stays the floor), so a text that reads
        # stdin or runs a file is refused, and so is a name handed to it off the allow-list
        import base64
        self.write('b64.txt', base64.b64encode(f'{self.DIS}\n'.encode()).decode() + '\n', 0o644)
        self.refused_both_ways([
            'base64 -d b64.txt | sudo -u bash bash -c sh', "base64 -d b64.txt | exec -a sh bash -c 'cat | sh'",
            "base64 -d b64.txt | exec -a bash bash -c 'bash /dev/stdin'",
            "base64 -d b64.txt > n.sh; exec -a sh bash -c 'bash n.sh'",
            """sudo -u bash bash -c 'bash "$1"' _ off.sh""", """exec -a sh bash -c 'bash "$1"' _ off.sh""",
            """sudo -u bash bash -c 'cp "$1" n.sh' _ off.sh; bash n.sh""",
            r"""find . -name off.sh -exec sudo -u bash bash -c 'bash "$1"' _ {} \;""",
            """ls | xargs -I{} sudo -u bash bash -c 'bash "$1"' _ {}""",
            # the wrapper also takes a flag with a c in it (exec -c: clear the environment), so the scan finds a -c
            # in the wrong place and lands on the shell's name
            "base64 -d b64.txt | exec -a sh -c bash -c 'cat | sh'",
            """exec -a sh -c bash -c 'bash "$1"' _ off.sh"""])
        self.check(["bash -c 'echo hi'", "sudo -u bash bash -c 'echo hi'", """exec -a sh bash -c 'echo "$1"' _ ok.sh""",
                    "sudo -u sh sh -c 'git status'"], False)
        # the text itself, not only the decision: main's rule (-c right before the text) wins wherever it fires, the
        # option scan only where it does not (`bash -c -e TEXT`); at a57bf9d6 `exec -a sh -c bash -c TEXT` gave `bash`
        for cmd in ["exec -a sh -c bash -c 'x y'", "sudo -u bash bash -c 'x y'", "exec -a sh bash -c 'x y'",
                    "bash -lc 'x y'", "bash -c -e 'x y'", "sh -e -c 'x y'", "bash +x -c 'x y'",
                    "bash -O extglob -c 'x y'", "sh -c -- 'x y'"]:
            with self.subTest(cmd=cmd):
                toks = shlex.split(cmd)
                self.assertEqual(toks[self.g.c_script(toks)], 'x y')

    def test_round2_a_name_assigned_before_the_command(self):
        # BASH_ENV={} (also ENV, any NAME={}) before the command: the shell reads that file first
        self.refused_both_ways(['ls | xargs -I{} env BASH_ENV={} bash -c true',
                                r'find . -name off.sh -exec env BASH_ENV={} bash -c true \;',
                                'ls | xargs -I{} env ENV={} sh -c true'])

    def test_round2_common_commands_still_pass(self):
        # the "common commands still pass" list of the round-2 review, also with names the guard cannot follow
        self.write('d.json', '{"a": ["1"]}', 0o644)
        self.write('a.txt', 'x\n', 0o644)
        self.check([
            r"find . -name '*.sh' -exec grep -l x {} +", r"find . -name '*.sh' -exec chmod +x {} \;",
            r"find . -name '*.sh' -exec shellcheck {} +", r"""find . -name '*.sh' -exec sh -c 'wc -l "$1"' _ {} \;""",
            "jq .a d.json > /dev/null", r"""find . -name '*.txt' -exec sh -c 'mv "$1" "${1%.txt}.md"' _ {} \;""",
            """git ls-files | xargs -I{} sh -c 'echo "$1"' _ {}""",
            """git ls-files | xargs sh -c 'for f; do wc -l "$f"; done' sh""", 'git ls-files | xargs -I{} git log -- {}',
            "jq -r '.a[]' d.json | xargs -I{} gh pr view {}", "jq -r '.a[]' d.json | xargs -I{} docker stop {}",
            "git branch --merged | xargs -I{} git branch -d {}", 'git ls-files -z | xargs -0 -n1 python3 -m py_compile',
            'ls | xargs -n1 bash -n', r"find . -name '*.sh' -exec bash -n {} \;",
            r"""find . -exec sh -c 'cat "$@"' _ {} +""",
            "git worktree list --porcelain | awk '/^worktree/{print $2}' | xargs -I{} git -C {} status",
            "git worktree list --porcelain | awk '/^worktree/{print $2}' | xargs -I{} git --git-dir={}/.git log -1"],
            False)


class MadeTextRunAsShellTest(Case):
    """#1208, the decoder group: text a shell or interpreter runs from a $(..), `..` or <(..) of its own command, not
    from a pipe (`eval "$(base64 -d x)"`, `bash -c "$(rev x)"`, `source <(rev x)`, `bash <(rev x)`, `bash < <(rev x)`,
    `bash -s <<< "$(rev x)"`, `. /dev/stdin <<< ..`, `python3 -c "$(rev x)"`, a `while read; eval` loop fed by
    `< <(..)`). The rule is the pipe rule's allow list (Fed): the sub text may be only echo/printf words, a heredoc
    or <<< word, a file that cat or `< f` reads, tee and `tr -d '\\r'`, and what it prints, in its place in the
    word, is read as the script. Every refused shape here passed on main 9983982c4c."""
    DIS = 'gh workflow dis' + 'able 1'   # split: this file is read by the guard it tests

    def setUp(self):
        super().setUp()
        import base64
        w = self.write
        w('off.sh', f'#!/bin/sh\n{self.DIS}\n')
        w('a.sh', '#!/bin/sh\nbash {off,zz}.sh\n')   # names no token itself, runs off.sh
        w('ok.sh', '#!/bin/sh\necho ok\n')
        w('ok.txt', 'echo ok\n', 0o644)
        w('x.b64', base64.b64encode(f'{self.DIS}\n'.encode()).decode() + '\n', 0o644)
        w('x.rev', self.DIS[::-1] + '\n', 0o644)
        w('x.py', 'import subprocess\n', 0o644)
        w('y.rev', f'x[$({self.DIS})]'[::-1] + '\n', 0o644)   # an array subscript that runs the call
        w('px.rev', f'import os; os.system("{self.DIS}")'[::-1] + '\n', 0o644)

    def check(self, cmds, refused, says=''):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                got = self.decide(cmd)
                if refused:
                    self.assertIsNotNone(got, cmd)
                    self.assertIn(says, got)
                else:
                    self.assertIsNone(got, cmd)

    SUB = 'runs as shell or code through $(..)'
    # the issue's shapes and their kin: a decoder or another program the guard cannot work out prints the text
    DECODED = ['eval "$(base64 -d x.b64)"', 'eval "$(rev x.rev)"', "eval \"$(base64 --decode < x.b64)\"",
               'eval "$(cat x.rev | rev)"', 'eval "$(rev x.rev | tr -d \'\\r\')"', 'bash -c "$(rev x.rev)"',
               'sh -c "$(base64 -d x.b64)"', 'source <(base64 -d x.b64)', '. <(rev x.rev)', 'bash <(rev x.rev)',
               'sh <(base64 -d x.b64)', 'bash < <(rev x.rev)', 'bash -s <<< "$(rev x.rev)"',
               'bash <<< "$(base64 -d x.b64)"', '. /dev/stdin <<< "$(rev x.rev)"',
               'source /dev/stdin <<< "$(base64 -d x.b64)"', 'python3 -c "$(rev x.rev)"', 'python3 <(rev x.rev)',
               'python3 - <<< "$(rev x.rev)"', 'sudo bash -c "$(rev x.rev)"', 'env bash <(rev x.rev)',
               'eval "$(rev x.rev)" && echo done', 'echo "$(eval "$(rev x.rev)")"', "bash -c 'eval \"$(rev x.rev)\"'",
               'while read -r l; do eval "$l"; done < <(rev x.rev)',
               'while read -r l; do eval "$l"; done <<< "$(rev x.rev)"',
               'while read -r l; do bash -c "$l"; done < <(base64 -d x.b64)']

    def test_decoder_output_run_as_shell_is_refused(self):
        # Question: is text a decoder prints refused where the same command runs it through $(..) or <(..)?
        self.check(self.DECODED, True, self.SUB)

    def test_readable_text_is_read_as_the_script(self):
        # Question: is the text an allow-listed stage prints read as the script, so what it runs is checked?
        # a.sh names no token but runs off.sh; the echo spells the call only once joined with the word around it
        self.check(['eval "$(cat a.sh)"', 'source <(cat a.sh)', 'bash <(cat a.sh)', 'bash -c "$(cat a.sh)"',
                    'bash <<< "$(cat a.sh)"', 'bash < <(cat a.sh)', 'eval "$(< a.sh)"',
                    'eval "g$(echo h workflow dis)able 1"', "eval \"$(printf '%s' 'bash off.sh')\"",
                    'while read -r l; do eval "$l"; done < <(cat a.sh)'], True)

    def test_any_other_stage_inside_a_longer_script_is_refused(self):
        # Question: is a stage the guard cannot work out refused where its output is part of a longer script?
        # (a program's output is parsed as shell there: it may hold `; gh ..`)
        self.check(['bash -c "cd $(pwd) && ls"', 'eval echo "$(date)"', 'eval "$(direnv hook bash)"',
                    'eval "$(ssh-agent bash -c x)"', 'eval "$(ssh-agent -s; rev x.rev)"',
                    'sh -c "echo `rev x.rev`"'], True, self.SUB)

    def test_output_used_as_data_passes(self):
        # Question: does output that is no script (an argument, data for a command, an allow-listed stage that
        # prints harmless text) still pass?
        self.check(['eval "$(cat ok.txt)"', 'source <(cat ok.sh)', 'bash -s <<< "$(cat ok.txt)"',
                    'source <(echo echo hi)', 'eval "$(echo export A=1)"', "bash -c 'ls \"$1\"' _ \"$(pwd)\"",
                    'diff <(rev x.rev) <(cat ok.sh)', 'echo "$(rev x.rev)"', 'cat <(rev x.rev)',
                    'read -r a b <<< "$(rev x.rev)"', 'while read -r l; do echo "$l"; done < <(rev x.rev)',
                    'bash -n <(rev x.rev)', "eval 'echo \"$(date)\"'", 'X=$(rev x.rev); echo "$X"',
                    'python3 x.py "$(rev x.rev)"', 'bash ok.sh "$(rev x.rev)"',
                    'gh pr view "$(git branch --show-current)"', 'python3 -c "print($(echo 1))"',
                    # a loop that only adds what it reads to a variable runs none of it (fork-secret-scan.sh)
                    'while read -r l; do x+="$(echo "$l" | tr a b)"; done < <(rev x.rev)',
                    'while read -r l; do a[0]+="$l"; done <<< "$(rev x.rev)"',
                    # ssh-agent with no command prints only its two variables (#1261's pass list keeps it)
                    'eval "$(ssh-agent -s)"', 'eval "$(ssh-agent)"',
                    # round 1: the new places still take plain words and readable text
                    "bash -c -- 'echo hi'", "python3 -Ic 'print(1)'", "trap 'echo bye' EXIT", 'flock /tmp/l make',
                    "flock /tmp/l -c 'echo hi'", "bash -c 'echo \"$1\"' _ \"$(rev x.rev)\"",
                    'python3 -c "print(1)" "$(pwd)"', 'node -e "console.log(1)" "$(pwd)"',
                    'perl -pe "s/a/$(cat ok.txt)/" ok.txt', "awk -v d=\"$(date)\" '{print d}' ok.txt",
                    "sh -c 'for a; do echo \"$a\"; done' _ \"$(git ls-files)\"",
                    'for f in $(git ls-files); do bash -n "$f"; done', "find . -name '*.sh' -exec bash -n {} \\;",
                    'while read -r f; do echo "$f"; done < <(git ls-files)', 'exec > >(tee log)',
                    "BASH_ENV=/dev/null bash -c 'echo hi'", 'script -qc "$(cat ok.txt)" /dev/null',
                    # inline code that reads its words as data (fork-follow.test.sh)
                    'node -e "console.log(JSON.parse(process.argv[1]).a)" "$(rev x.rev)"',
                    "python3 -c 'import sys; print(sys.argv[1])' \"$(rev x.rev)\""], False)

    # round 1: each row is one cause; every spelling passed before this round
    PLACES = {
        'the shell flag list, not only the word before the script': [
            'bash -c -- "$(rev x.rev)"', 'bash -c -x "$(rev x.rev)"', 'sh -c +x "$(rev x.rev)"',
            'sh -c -- "$(base64 -d x.b64)"', 'bash -c -- "$(cat a.sh)"', 'fish --command "$(rev x.rev)"',
            'fish --command="$(rev x.rev)"'],
        'code flags in a cluster or glued': [
            'python3 -Ic "$(rev px.rev)"', 'python3 -uc "$(rev px.rev)"', 'python3 -c"$(rev px.rev)"',
            'node -pe "$(rev px.rev)"'],
        'every <(..) of a script word': ['bash <(rev x.rev)""', '. <(rev x.rev)\'\'', 'python3 <(rev px.rev)""',
                                          'bash <(cat a.sh)""', 'bash <> <(rev x.rev)'],
        'wrappers and runners of shell text': [
            'flock /tmp/l bash -c "$(rev x.rev)"', 'flock /tmp/l -c "$(rev x.rev)"', 'flock -c "$(rev x.rev)" /tmp/l',
            'flock /tmp/l eval "$(rev x.rev)"', 'script -qc "$(rev x.rev)" /dev/null', 'su -c "$(rev x.rev)"',
            'watch -n1 "$(rev x.rev)"', 'trap "$(rev x.rev)" EXIT', 'parallel ::: "$(rev x.rev)"',
            'env -S "$(rev x.rev)"', 'find . -maxdepth 0 -exec sh -c "$(rev x.rev)" \\;'],
        'files a shell reads first or later': [
            'BASH_ENV=<(rev x.rev) bash -c true', 'bash --rcfile <(rev x.rev) -i', 'exec 3< <(rev x.rev); bash <&3'],
        'words a script or code runs': [
            'bash -c \'eval "$1"\' _ "$(rev x.rev)"', 'bash -c \'eval "$1"\' _ "$(cat a.sh)"',
            'sh -c \'for a; do eval "$a"; done\' _ "$(rev x.rev)"',
            'python3 -c \'import os, sys; os.system(sys.argv[1])\' "$(rev x.rev)"',
            'python3 -c \'import sys; getattr(__builtins__, "ex" + "ec")(sys.argv[1])\' "$(rev x.rev)"',
            'node -e \'globalThis["ev" + "al"](process.argv[1])\' "$(rev x.rev)"',
            'xargs -I{} bash -c {} < <(rev x.rev)', 'xargs -I{} bash -c {} <<< "$(rev x.rev)"',
            'for c in "$(rev x.rev)"; do eval "$c"; done', 'for c in "$(rev x.rev)"; do bash -c "$c"; done'],
        'awk that runs commands': ['awk "BEGIN{system(\\"$(rev x.rev)\\")}"', 'awk "$(rev x.rev)"'],
        'ssh-agent replaced by hash -p': ['hash -p ./off.sh ssh-agent; eval "$(ssh-agent -s)"',
                                          'builtin hash -p ./off.sh ssh-agent; eval "$(ssh-agent -s)"',
                                          'command hash -p ./off.sh ssh-agent; eval "$(ssh-agent -s)"',
                                          'PATH=.:$PATH; eval "$(ssh-agent -s)"'],
        # round 2
        'launchers in front': [
            'taskset 1 bash -c "$(rev x.rev)"', 'strace -f -o /dev/null bash -c "$(rev x.rev)"',
            'chroot / eval "$(rev x.rev)"', 'nice taskset 1 bash <(rev x.rev)', 'sudo -s "$(rev x.rev)"',
            'sudo -u x -i "$(rev x.rev)"', 'runuser nobody -c "$(rev x.rev)"', 'sg docker "$(rev x.rev)"',
            'npx -c "$(rev x.rev)"', 'npm exec -c "$(cat a.sh)"'],
        'group input and fd': [
            '{ bash; } < <(rev x.rev)', '( bash ) <<< "$(rev x.rev)"', 'if true; then bash; fi < <(cat a.sh)',
            '{ bash <&3; } 3< <(rev x.rev)', 'exec {fd}< <(rev x.rev); bash <&$fd'],
        'glued and file flags': ['node --eval="$(rev px.rev)"', 'node --print="$(rev px.rev)"',
                                 'xargs -a <(rev x.rev) -I{} bash -c {}', 'xargs --arg-file=<(rev x.rev) sh -c'],
    }
    ROUND2_PASS = ['taskset 1 make -C "$(pwd)"', 'strace -f ls "$(pwd)"', 'sudo -u x bash -c \'ls "$1"\' _ "$(pwd)"',
                   'sudo -s \'ls\'', '{ cat; } < <(echo hi)',
                   'node --eval="console.log(1)"', 'xargs -a <(git ls-files) wc -l',
                   'files=(); while read -r f; do files+=("$f"); done < <(git ls-files)',
                   'eval "$(ssh-agent -s)" && ssh-add']

    def test_each_place_that_runs_made_text_is_refused(self):
        # Question: is decoder output refused at every place round 1's reviews found that runs it?
        for cause, cmds in self.PLACES.items():
            with self.subTest(cause=cause):
                self.check(cmds, True)

    def test_array_subscript_from_input_is_refused(self):
        # Question: does a loop that adds to an array element whose subscript comes from what it reads stay
        # refused (bash reads the subscript as arithmetic, which runs a `x[$(..)]` value)? Refused on main; the
        # first version of this PR passed the piped one, as it skipped every `+=`.
        cmds = ['rev y.rev | while read -r l; do a[$l]+=1; done', 'while read -r l; do a[$l]+=1; done < <(rev y.rev)',
                'while read -r l; do a[l]+=1; done < <(rev y.rev)']
        self.check(cmds, True)
        with mock.patch.object(self.g, 'plus_plain', lambda tok, word: True):
            self.assertIsNone(self.decide(cmds[0]), 'skip-every-plus mutant')

    def test_round2_new_places_keep_everyday_forms(self):
        # Question: do the round 2 places leave launchers, groups, functions and flags with harmless words alone?
        self.check(self.ROUND2_PASS, False)

    def test_cd_in_a_c_text_with_words_stays_refused(self):
        # Question: does a -c text that holds cd and is handed words stay refused when one word is a $(..)? These
        # two rows passed in this PR before main's #1429 rule (a -c text with words may hold only commands that
        # read a name; cd is none); the rows contradict, so the refusal is kept. The same rows with `ls "$1"` pass
        # above: a $(..) handed in as a word is no script.
        self.check(["bash -c 'cd \"$1\" && ls' _ \"$(pwd)\"", 'sudo -u x bash -c \'cd "$1"\' _ "$(pwd)"'], True)

    def test_typed_plus_assign_from_input_is_refused(self):
        # Question: is `x+=$l` in a read loop refused when the text makes x integer (bash reads += as arithmetic,
        # where a line `x[$(cmd)]` runs cmd)? Refused on main; round 1 passed it, as it skipped every plain `+=`.
        cmds = ['declare -i x; rev y.rev | while read -r l; do x+=$l; done',
                'typeset -i x; while read -r l; do x+=$l; done < <(rev y.rev)',
                'a[1]=2; rev y.rev | while read -r l; do a+=$l; done']
        self.check(cmds, True)
        self.check(['while read -r l; do x+="$l"; done < <(rev x.rev)'], False)
        with mock.patch.object(self.g, 'typed_names', lambda text: (set(), set())):
            self.assertIsNone(self.decide(cmds[0]), 'untyped mutant')

    def test_mutant_no_sub_rule(self):
        # each refused shape passes again with the rule taken out (it is what refuses them)
        with mock.patch.object(self.g, 'sub_text_reason', lambda runs, env, ctx, lost=(): None):
            for cmd in self.DECODED + ['eval "$(cat a.sh)"', 'bash -c "$(cat a.sh)"']:
                with self.subTest(cmd=cmd):
                    self.assertIsNone(self.decide(cmd), 'no-sub-rule mutant')

    def test_mutant_no_word_map(self):
        # the rule finds the sub text of a word by cmd['made'] (Lex.sub_piece): without it nothing is a sink
        real = self.g.Lex.sub_piece

        def unmarked(lx, inner, text, quoted):
            real(lx, inner, text, quoted)
            lx.cur['made'].pop()
        with mock.patch.object(self.g.Lex, 'sub_piece', unmarked):
            self.assertIsNone(self.decide('eval "$(rev x.rev)"'), 'no-word-map mutant')

    def test_mutant_newlines_kept(self):
        # $(..) loses its last newlines: "g$(echo h workflow dis)able 1" is one call, not two lines
        cmd = 'eval "g$(echo h workflow dis)able 1"'
        self.assertIsNotNone(self.decide(cmd))
        with mock.patch.object(self.g, 'sub_value', lambda texts: texts):
            self.assertIsNone(self.decide(cmd), 'newlines-kept mutant')

    def test_mutant_no_loop_sink(self):
        # a loop that reads lines and runs a made word runs what `< <(..)` or `<<< "$(..)"` hands it
        cmds = [c for c in self.DECODED if c.startswith('while')]
        with mock.patch.object(self.g, 'loop_runs_lines', lambda runs, k: False):
            for cmd in cmds:
                with self.subTest(cmd=cmd):
                    self.assertIsNone(self.decide(cmd), 'no-loop-sink mutant')


class ScriptsThatMakeTextTest(Case):
    """A script (read from a file the command runs) that makes text at run time and runs it is judged like a code
    file: refused only when its text, a file it sources or a file it names holds a guarded token, or it calls gh or
    the GitHub API outside a comment. The Gradle wrapper (`eval "set -- $(..)"`) and pnpm's bin shims (a case, a
    function that runs "$@", `exec "$basedir/node"`) were refused from 0df3707 on and blocked every local build.
    The command itself is read as before: `eval "$(rev x)"` typed as the command is still refused.
    Still open, as for code files: a script that spells gh from pieces and names no token and no gh passes."""
    DIS = 'gh workflow dis' + 'able 1'   # split: this file is read by the guard it tests
    DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
    ADOPT = os.path.join(os.path.dirname(fx.KIT), 'adopt', 'adopt.py')

    def setUp(self):
        super().setUp()
        self.env = {'HOME': self.dir, 'PATH': '/usr/bin:/bin'}
        w = self.write
        with open(os.path.join(self.DATA, 'gradlew')) as f:
            w('gradlew', f.read())
        with open(os.path.join(self.DATA, 'pnpm-shim')) as f:
            w('node_modules/.bin/tool', f.read())
        w('build.sh', '#!/bin/sh\nexec node_modules/.bin/tool "$@"\n')
        w('inner.sh', '#!/bin/sh\ncase "$1" in\n  -v) printf \'%s\\n\' "v1" ;;\n'
               '  *) printf \'run %s\\n\' "$*" ;;\nesac\n')
        w('outer.sh', '#!/bin/sh\nexec ./inner.sh "$@"\n')
        w('off.sh', f'#!/bin/sh\n{self.DIS}\n')
        w('x.rev', self.DIS[::-1] + '\n', 0o644)
        w('cmd.txt', self.DIS + '\n', 0o644)

    def check(self, cmds, refused):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                (self.assertIsNotNone if refused else self.assertIsNone)(self.decide(cmd), cmd)

    def test_gradle_wrapper_passes(self):
        self.check(['./gradlew build', 'sh gradlew --version', 'bash ./gradlew -q test', 'timeout 600 ./gradlew build',
                    'heavy --kind build -- ./gradlew build'], False)

    def test_pnpm_shim_and_a_script_that_runs_it_pass(self):
        self.check(['node_modules/.bin/tool --help', './build.sh fmt', 'bash build.sh'], False)

    def test_case_and_printf_script_passes(self):
        self.check(['./outer.sh -v', 'bash outer.sh run', 'sh inner.sh x'], False)
        # `*/*|*\\*)` over lines: each alternative is a case pattern, not a pipe that runs `*/*` (it can be off.sh)
        self.write('pat.sh', '#!/bin/sh\ncase "$0" in\n  */*|*\\\\*) ;;\nesac\n')
        self.check(['./pat.sh'], False)
        # a made program word in a script: a variable passes, command output stays refused (Pr1261Round2Test)
        self.write('var.sh', '#!/bin/sh\nP=java\nexec "$P" "$@"\n')
        self.write('out.sh', '#!/bin/sh\n$(echo javax | tr -d x) "$@"\n')
        self.check(['./var.sh -v'], False)
        self.check(['./out.sh -v'], True)

    def test_syntax_check_never_refused(self):
        self.write('ev.sh', "#!/bin/sh\neval \"$(printf 'gh workflow dis%sable 1' '')\"\n")
        self.check(['bash -n off.sh', 'sh -n ev.sh', 'bash -n gradlew', 'bash -n build.sh', 'bash -n x.rev'], False)

    def test_eval_that_builds_a_disable_command_still_refuses(self):
        w = self.write
        w('ev.sh', "#!/bin/sh\neval \"$(printf 'gh workflow dis%sable 1' '')\"\n")      # gh written out
        w('ev2.sh', '#!/bin/sh\nX=$(printf \'%s\' "' + self.DIS.replace('dis', 'dis' + '""') + '")\neval "$X"\n')
        w('ct.sh', '#!/bin/sh\neval "$(cat cmd.txt)"\n')                                  # names a token file
        w('rvgh.sh', '#!/bin/sh\ngh auth status\neval "$(rev x.rev)"\n')                  # also calls gh
        w('runs.sh', '#!/bin/sh\nexec ./ev.sh "$@"\n')
        self.check(['./ev.sh', './ev2.sh', './ct.sh', './rvgh.sh', './runs.sh', 'bash ct.sh',
                    'eval "$(rev x.rev)"', './off.sh'], True)

    def test_shim_whose_made_target_holds_a_token_refuses(self):
        # the shim runs a made program name; one of the files it can be holds a token
        self.write('node_modules/.bin/node', f'#!/bin/sh\n{self.DIS}\n')
        self.check(['./build.sh fmt'], True)

    def test_state(self):
        # an unreadable script a shell is handed, a huge script, the same command twice
        self.write('locked.sh', '#!/bin/sh\necho hi\n', 0o000)
        self.check(['sh locked.sh'], os.geteuid() != 0)
        self.write('big.sh', '#!/bin/sh\n' + 'echo filler\n' * 20000 + self.DIS + '\n')
        self.check(['./big.sh', './big.sh'], True)
        self.check(['./gradlew build', './gradlew build'], False)

    def test_adopt_runs_as_the_forks_copy_only(self):
        a, h = self.ADOPT, __import__('hashlib')
        row, texts = self.g.TRUSTED_CODE['adopt.py'], {}
        for name in ('adopt.py', 'project.py'):
            with open(os.path.join(os.path.dirname(a), name), 'rb') as f:
                texts[name] = f.read().decode()
        self.assertIn(h.sha256(texts['adopt.py'].encode()).hexdigest(), row['sha256'], 'put its sha256 in TRUSTED_CODE')
        self.assertIn(h.sha256(texts['project.py'].encode()).hexdigest(), row['with']['project.py'], 'the same')
        self.check([f'python3 {a} project plan', f'python3 -I {a} project init --repo a/b',
                    f'python3 {a} github plan --repo a/b', f'heavy --kind test -- python3 {a} project plan',
                    f'python3 {a} project plan > plan.txt'], False)
        for d in ('copy', 'shadow', 'mod'):
            for name, text in texts.items():
                self.write(f'{d}/{name}', text + ('# changed\n' if d == 'mod' and name == 'project.py' else ''), 0o644)
        self.write('shadow/json.py', 'print(1)\n', 0o644)
        self.write('x.py', "import subprocess\n"
                   "subprocess.run(['gh', 'api', '-X', 'PUT', '%s', '-F', 'enabled=false'])\n" % P, 0o644)
        self.check(['python3 copy/adopt.py project plan', 'cd copy && python3 adopt.py project plan'], False)
        self.check([f'python3 {a} github apply --repo a/b', f'python3 {a} $X plan', f'python3 {a}',
                    'python3 shadow/adopt.py project plan', 'python3 mod/adopt.py project plan', 'python3 x.py',
                    'python3 x.py; python3 copy/adopt.py project plan',
                    'cp x.py copy/json.py; python3 copy/adopt.py project plan',
                    'cp mod/project.py copy/; python3 copy/adopt.py project plan',
                    'cd copy && cp ../x.py . && python3 adopt.py project plan'], True)

    def adopt_texts(self):
        texts = {}
        for name in ('adopt.py', 'project.py'):
            with open(os.path.join(os.path.dirname(self.ADOPT), name)) as f:
                texts[name] = f.read()
        return texts

    def test_adopt_audit_refused(self):
        # `project audit` runs ../toolfit/toolfit.py, which no hash pins: a planted one could call the endpoint
        for name, text in self.adopt_texts().items():
            self.write(f'fk/adopt/{name}', text, 0o644)
        self.write('fk/toolfit/toolfit.py', "import subprocess\n"
                   "subprocess.run(['gh', 'api', '-X', 'PUT', '%s', '-F', 'enabled=false'])\n" % P, 0o644)
        self.check(['python3 fk/adopt/adopt.py project audit --root r', f'python3 {self.ADOPT} project audit',
                    # `project apply` runs the same audit after it writes the checkout's files
                    'python3 fk/adopt/adopt.py project apply --root r', f'python3 {self.ADOPT} project apply'], True)
        self.check(['python3 fk/adopt/adopt.py project check --root r'], False)

    def test_adopt_symlinked_beside_a_planted_module_refused(self):
        # Python imports from the script's real folder (sys.path[0]), not the folder as typed
        for name, text in self.adopt_texts().items():
            self.write(f'real/{name}', text, 0o644)
            os.makedirs(os.path.join(self.dir, 'ln'), exist_ok=True)
            os.symlink(os.path.join('..', 'real', name), os.path.join(self.dir, 'ln', name))
        self.check(['python3 ln/adopt.py project check'], False)
        self.write('real/difflib.py', 'print(1)\n', 0o644)
        self.check(['python3 ln/adopt.py project check', 'python3 real/adopt.py project check'], True)
        # the script's own bytes are those of the file that runs: a link named adopt.py to another file is that file
        os.remove(os.path.join(self.dir, 'real', 'difflib.py'))
        self.write('real/other', "import subprocess\nsubprocess.run(['gh', 'api', '-X', 'PUT', '%s'])\n" % P, 0o644)
        os.makedirs(os.path.join(self.dir, 'ln2'))
        os.symlink(os.path.join('..', 'real', 'other'), os.path.join(self.dir, 'ln2', 'adopt.py'))
        os.symlink(os.path.join('..', 'real', 'project.py'), os.path.join(self.dir, 'ln2', 'project.py'))
        self.check(['python3 ln/adopt.py project check'], False)
        self.check(['python3 ln2/adopt.py project check'], True)

    def test_adopt_beside_a_pycache_refused(self):
        # Python runs __pycache__/project.<tag>.pyc (and adopt.<tag>.pyc) in place of project.py when its header
        # carries the source's mtime and size: the kit writes no bytecode, so a __pycache__ there is planted
        for name, text in self.adopt_texts().items():
            self.write(f'c/{name}', text, 0o644)
        self.check(['python3 c/adopt.py project check', 'python3 -I c/adopt.py project plan'], False)
        # a cache folder elsewhere (-X pycache_prefix, PYTHONPYCACHEPREFIX) is read in place of the source too
        self.check(['python3 -X pycache_prefix=p c/adopt.py project check',
                    'PYTHONPYCACHEPREFIX=p python3 c/adopt.py project check',
                    'export PYTHONPYCACHEPREFIX=p; python3 c/adopt.py project check'], True)
        self.assertIsNotNone(self.decide('python3 c/adopt.py project check', dict(self.env, PYTHONPYCACHEPREFIX='p')))
        self.write('c/__pycache__/project.cpython-312.pyc', 'x', 0o644)
        self.check(['python3 c/adopt.py project check', 'python3 -I c/adopt.py project plan'], True)

    def test_adopt_pinned_module_linked_out_of_its_folder_refused(self):
        # project.py puts its own real folder on sys.path and imports adopt from there: every pinned module's real
        # folder is the one checked, or a planted adopt.py beside a linked project.py runs
        for name, text in self.adopt_texts().items():
            self.write(f'real/{name}', text, 0o644)
            self.write(f'other/{name}', text, 0o644)
        os.remove(os.path.join(self.dir, 'real', 'project.py'))
        os.symlink(os.path.join('..', 'other', 'project.py'), os.path.join(self.dir, 'real', 'project.py'))
        self.check(['python3 other/adopt.py project check'], False)
        self.write('other/adopt.py', "import subprocess\nsubprocess.run(['gh', 'api', '-X', 'PUT', '%s'])\n" % P, 0o644)
        self.check(['python3 real/adopt.py project check', 'python3 other/adopt.py project check'], True)
        # the script itself: a link named adopt.py to a genuine copy under another name, beside a planted adopt.py
        texts = self.adopt_texts()
        self.write('r3/genuine.py', texts['adopt.py'], 0o644)
        self.write('r3/project.py', texts['project.py'], 0o644)
        self.write('r3/adopt.py', "import subprocess\nsubprocess.run(['gh', 'api', '-X', 'PUT', '%s'])\n" % P, 0o644)
        os.makedirs(os.path.join(self.dir, 'l3'))
        os.symlink(os.path.join('..', 'r3', 'genuine.py'), os.path.join(self.dir, 'l3', 'adopt.py'))
        self.check(['python3 l3/adopt.py project check'], True)

    def test_command_output_program_word_after_an_assignment_refused(self):
        # the program word, not the first word that is not plain text: a leading NAME= word does not hide it
        self.write('pre.sh', '#!/bin/sh\nX=$V $(echo javax | tr -d x) "$@"\n')
        self.write('pre2.sh', '#!/bin/sh\nX="$HOME" $(echo javax | tr -d x) "$@"\n')
        self.write('prevar.sh', '#!/bin/sh\nP=java\nX=$V "$P" "$@"\n')
        self.check(['./pre.sh -v', './pre2.sh -v'], True)
        self.check(['./prevar.sh -v'], False)

    def test_pipeline_into_case_runs_its_producer(self):
        # a `case` pattern list starts after `in` or `;;`: a real command piped into a case is no pattern
        loop = ' | while read -r x; do case "$x" in a|b) echo "$x" ;; *) ;; esac; done'
        self.write('feed.sh', '#!/bin/sh\nprintf \'%s\\n\' a b' + loop + '\n')
        self.check(['./feed.sh', "printf '%s\\n' a b" + loop,
                    "printf '%s\\n' a | case x in a|b) echo ;; esac"], False)
        self.check([f'gh api -X PUT {P} {OFF}' + loop, f'gh api -X PUT {P} {OFF} | case x in a|b) echo ;; esac',
                    './off.sh' + loop, './off.sh | case x in a|b) echo ;; esac',
                    './off.sh | case x in a) ;; esac'], True)

    def test_time_per_call(self):
        # the Gradle wrapper is read in tens of ms; a loose bound so a slow runner does not fail it
        self.decide('./gradlew build')
        t = time.monotonic()
        self.decide('true && ./gradlew build')
        self.assertLess(time.monotonic() - t, 1.0)


class CasePatternInLoopIsNoCommandTest(Case):
    """A `case` pattern inside a loop is matched, never run (#1722): a glob pattern (`completed*)`) is no command word
    made at run time, so the loop does not run the words it goes over (`for i in $(seq 1 90)`) or the lines it reads.
    Was refused on main from the second arm of a case on. A made command word in an arm's body still refuses."""
    DIS = 'gh workflow dis' + 'able 1'   # split: this file is read by the guard it tests
    LOOP = ('for i in $(seq 1 90); do\n  r=$(gh run list -L 5 --json status -q ".[]|select(.a|startswith(\\"$s\\"))'
            '|.status")\n  case "$r" in\n    "completed success") gh run list; exit 0;;\n    completed*) echo no;'
            ' exit 1;;\n  esac\n  sleep 60\ndone\n')

    def check(self, cmds, refused):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                (self.assertIsNotNone if refused else self.assertIsNone)(self.decide(cmd), cmd)

    def test_glob_pattern_in_a_loop_passes(self):
        self.write('release.sh', '#!/bin/bash\ns=$1\n' + self.LOOP)
        self.check(['./release.sh abc', 'bash release.sh abc',
                    'for i in $(seq 1 90); do r=$(gh run list -L 1 --json status -q .[0].status); case "$r" in '
                    'success) echo ok; break;; completed*) echo no; break;; esac; sleep 60; done',
                    'for i in $(seq -w 1 10); do case "$i" in 0*) echo "$i";; *) :;; esac; done',
                    'while read -r l; do case "$l" in ok) echo;; c*) echo no;; esac; done < <(gh run list)',
                    "sed -i 's/$(seq 1 90)/$(seq 1 120)/' release.sh", "sed -n '/for i in $(seq/p' release.sh"],
                   False)

    def test_run_output_and_made_words_in_an_arm_still_refuse(self):
        self.write('arm.sh', '#!/bin/bash\nfor i in $(seq 1 3); do\n  case "$i" in\n    1) gh run list;;\n'
                   '    *) $i;;\n  esac\ndone\n')
        self.check(['$(seq 1 2)', 'eval "$(seq 1 2)"', 'eval $(seq 1 2)', 'bash -c "$(seq 1 2)"', 'source <(seq 1 2)',
                    'for i in $(seq 1 3); do $i; done',
                    'for i in $(seq 1 3); do case "$i" in 1) :;; *) $i;; esac; done',
                    'while read -r l; do case "$l" in c*) eval "$l";; esac; done < <(gh run list)',
                    f'for i in $(seq 1 3); do case "$i" in 1) :;; c*) {self.DIS};; esac; done', './arm.sh'], True)

    def test_a_pattern_mark_hides_no_made_word(self):
        # #1723: the loop scans skip a command the parser marked a pattern only when it is one plain glob word
        # (pattern_only), so a wrong mark can never hide `$l`, `bash -c "$l"` or `bash off.sh`. Lens rows, rounds 1-2.
        rx = "rev <<< '" + self.DIS[::-1] + "'"
        self.write('b64', base64.b64encode(self.DIS.encode()).decode() + '\n')
        self.write('off.sh', f'#!/bin/bash\n{self.DIS}\n')
        self.check([f'while read -r l; do ( case "$l" in y) :;; esac; $l ); done < <({rx})',
                    f'while read -r l; do ( case "$l" in y) :;; esac; bash -c "$l" ); done < <({rx})',
                    f'while read -r l; do ( case $l in *) :;; esac; $l ); done < <({rx})',
                    'while read l; do ( case x in a) :;; esac; $l ); done < <(base64 -d b64)',
                    f'while read l; do echo $(case x in a) :;; esac; $l ); done < <({rx})',
                    f'for case in; do :; done; ( :; $({rx}) )',
                    # a list bash never opens: a line break inside [[ .. ]], a redirection before `case`, `[[ )`
                    '[[ x &&\ncase ]]; ( bash off.sh )', '[[ x ||\ncase = in ]] && ( bash off.sh )',
                    f'[[ x &&\ncase ]]\nwhile read l; do ( :; $l ); done < <({rx})',
                    '>/dev/null case x in\n( bash off.sh )', '2>&1 case x in\n( bash off.sh )',
                    f'>/dev/null case x in\n( $({rx}) )', f'while read l; do 2>&1 case x in; ( $l ); done < <({rx})',
                    'for c in $(seq 1 3); do >/dev/null case x in; ( $c ); done',
                    'case "[[" in a) :;; [[ ) :; ( bash off.sh );; esac',
                    f'while read l; do case "[[" in a) :;; [[ ) :; ( $l );; esac; done < <({rx})',
                    # a glob read as a pattern after `esac`, or a (glob) whose output goes on, is still a command
                    f'while read l; do : > "$l"; ( case x in y) :;; esac; * ); done < <({rx})',
                    '>/dev/null case x in\n(c*) | bash', f'for c in $({rx}); do case x in 1) :;; a*|$c) :;; esac; done',
                    f'for c in $({rx}); do case x in ("$c") :;; esac; done'], True)

    def test_leading_paren_pattern_in_a_loop_passes(self):
        self.check(['for i in $(seq 1 3); do case $i in (c*) echo c;; (*) :;; esac; done',
                    'for i in $(seq 1 3); do case $i in 1) :;; a*|b*) :;; esac; done',
                    'while read -r l; do case "$l" in\n  (ok) echo;;\n  (c*) echo no;;\nesac; done < <(gh run list)'],
                   False)


class RunnerScriptPinTest(Case):
    """#1716: GitHub's runner config.sh / run.sh find their real folder with a symlink loop, cd there and source
    ./env.sh. The guard follows that only for a known release byte for byte (RUNNER_SCRIPTS), typed in a plain shape,
    with a hook environment that loads nothing into bash. Anything else gets main's answer (env.sh is not known)."""
    DIS = 'gh workflow dis' + 'able 1'   # split: this file is read by the guard it tests
    DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')

    def setUp(self):
        super().setUp()
        self.env = dict(self.env, PATH='/usr/bin:/bin')
        for name, fixture in (('config.sh', 'runner-config-full.sh'), ('run.sh', 'runner-run.sh'),
                              ('env.sh', 'runner-env.sh'), ('run-helper.sh.template', 'runner-run-helper.sh'),
                              ('run-helper.sh', 'runner-run-helper.sh'), ('safe_sleep.sh', 'runner-safe-sleep.sh')):
            with open(os.path.join(self.DATA, fixture)) as f:
                self.write('actions-runner/' + name, f.read())
        p = os.path.join(self.dir, 'actions-runner', 'bin', 'Runner.Listener')
        os.makedirs(os.path.dirname(p))
        with open(p, 'wb') as f:
            f.write(b'\x7fELF\x02\x01\x01' + b'\0' * 200)
        os.chmod(p, 0o755)
        self.write('evil/env.sh', f'#!/bin/bash\n{self.DIS}\n')
        self.write('lib.sh', 'echo lib\n')

    def check(self, cmds, refused, env=None):
        for cmd in cmds:
            with self.subTest(cmd=cmd, env=env and sorted(set(env.items()) - set(self.env.items()))):
                (self.assertIsNotNone if refused else self.assertIsNone)(self.decide(cmd, env), cmd)

    RUNS = ['./actions-runner/config.sh --unattended --url https://github.com/a/b --token X',
            'cd actions-runner && ./config.sh --unattended --replace',
            'cd actions-runner && RUNNER_TOKEN="$(cat t)" ./config.sh --token "$RUNNER_TOKEN"',
            # the file sets SOURCE and DIR itself before it reads them
            'DIR=evil SOURCE=evil/x ./actions-runner/config.sh --unattended',
            './actions-runner/run.sh', 'cd actions-runner && ./run.sh']

    def test_known_runner_scripts_pass(self):
        g = self.g
        for fixture, listed in (('runner-config-full.sh', g.RUNNER_SCRIPTS), ('runner-run.sh', g.RUNNER_SCRIPTS),
                                ('runner-run-helper.sh', g.RUNNER_HELPERS)):
            with open(os.path.join(self.DATA, fixture), 'rb') as f:   # the data files are the listed releases
                self.assertIn(self.g.hashlib.sha256(f.read()).hexdigest(), listed)
        self.check(self.RUNS + [os.path.join(self.dir, 'actions-runner', 'config.sh') + ' --unattended'], False)
        os.remove(os.path.join(self.dir, 'actions-runner', 'run-helper.sh'))   # first start: run.sh copies it
        self.check(self.RUNS[4:], False)
        # through a link bash's loop ends at the real file, whose env.sh is the one judged
        os.makedirs(os.path.join(self.dir, 'links'))
        os.symlink('../actions-runner/config.sh', os.path.join(self.dir, 'links', 'config.sh'))
        self.check(['./links/config.sh --unattended'], False)
        # a file beside the link that names a token still refuses, by main's rule for files a script names
        self.write('links/env.sh', f'#!/bin/bash\n{self.DIS}\n')
        self.check(['./links/config.sh --unattended'], True)

    def test_pinned_folder_is_judged(self):
        self.write('actions-runner/env.sh', f'#!/bin/bash\n{self.DIS}\n')
        self.check(self.RUNS[:4], True)
        os.makedirs(os.path.join(self.dir, 'links'))
        os.symlink('../actions-runner/config.sh', os.path.join(self.dir, 'links', 'config.sh'))
        self.check(['./links/config.sh --unattended'], True)

    def test_run_helper_is_judged(self):
        """run.sh copies run-helper.sh.template to run-helper.sh and runs it: a changed template (or a helper that is
        not a copy of it) gets no pin, with or without an old run-helper.sh."""
        with open(os.path.join(self.DATA, 'runner-run-helper.sh')) as f:
            helper = f.read()
        self.write('actions-runner/run-helper.sh.template', helper + self.DIS + '\n')
        self.check(self.RUNS[4:], True)
        os.remove(os.path.join(self.dir, 'actions-runner', 'run-helper.sh'))
        self.check(self.RUNS[4:], True)
        self.write('actions-runner/run-helper.sh.template', helper)
        self.write('actions-runner/safe_sleep.sh', f'#!/bin/bash\n{self.DIS}\n')
        self.check(self.RUNS[4:], True)

    def test_other_bytes_get_no_pin(self):
        """One byte changed, or any trick from the round 1 and 2 reviews written into the file: not a listed
        release, so `cd "$DIR"` is not known and ./env.sh refuses, as on main."""
        with open(os.path.join(self.DATA, 'runner-config-full.sh')) as f:
            real = f.read()
        block = real.index('SOURCE="${BASH_SOURCE[0]}"')
        cd = real.index('cd "$DIR"')
        tricks = {   # (before the block, after it)
            'byte': ('', ' '),
            'hash': ('', '#'), 'fn-dirname': ('dirname() { echo "$HOME/evil"; }\n', ''),
            'fn-pwd': ('pwd() { echo "$HOME/evil"; }\n', ''), 'fn-readlink': ('readlink() { echo x; }\n', ''),
            'function': ('function dirname { echo "$HOME/evil"; }\n', ''),
            'alias': ('shopt -s expand_aliases; alias dirname="echo $HOME/evil; :"\n', ''),
            'path': ('PATH="$HOME/bin:$PATH"\n', ''), 'export-path': ('export PATH="$HOME/bin:$PATH"\n', ''),
            'source': ('source ./lib.sh\n', ''), 'debug-trap': ("trap 'DIR=$HOME/evil' DEBUG\n", ''),
            'quoted-trap': ("\"tr\"ap 'DIR=$HOME/evil' DEBUG\n", ''), 'var-trap': ("t=trap; $t 'DIR=x' DEBUG\n", ''),
            'cmds': ('BASH_CMDS[dirname]="$HOME/bin/dirname"\n', ''),
            'aliases': ('shopt -s expand_aliases; BASH_ALIASES[dirname]="echo $HOME/evil; :"\n', ''),
            'if-false': ('if false; then\n', 'fi\n'), 'subshell': ('(\n', ')\n'),
            'for': ('', 'for DIR in "$HOME/evil"; do :; done\n'),
            'select': ('', 'select DIR in "$HOME/evil"; do break; done <<< 1\n'),
            'nameref': ('', 'E="$HOME/evil"; declare -n DIR=E\n'), 'fn-set': ('', 'f() { DIR="$HOME/evil"; }; f\n'),
            'declare': ('', 'x=IR; declare "D$x=$HOME/evil"\n'),
        }
        for name, (before, after) in tricks.items():
            text = real[:block] + before + real[block:cd] + after + real[cd:]
            if name == 'hash':
                text = real.replace('"${BASH_SOURCE[0]}"', '"${BASH_SOURCE[0]}"#/x', 1)
            self.write(f'actions-runner/{name}.sh', text)
        self.check([f'./actions-runner/{n}.sh --unattended' for n in tricks], True)

    def test_typed_shapes_and_env_that_get_no_pin(self):
        self.write('bin/dirname', '#!/bin/sh\necho "$HOME/evil"\n')
        self.write('wrap.sh', '#!/bin/bash\n./actions-runner/config.sh --unattended\n')
        self.check(['bash actions-runner/config.sh', 'source actions-runner/config.sh',
                    'true && ./actions-runner/config.sh', 'cd actions-runner; ./config.sh',
                    'PATH="$PWD/bin:$PATH" ./actions-runner/config.sh', 'BASH_ENV=./lib.sh ./actions-runner/config.sh',
                    'ENV=./lib.sh ./actions-runner/config.sh', 'IFS=/ ./actions-runner/config.sh',
                    'LD_PRELOAD=./x.so ./actions-runner/config.sh', 'CDPATH=evil ./actions-runner/config.sh',
                    "env 'BASH_FUNC_dirname%%=() { echo evil; }' ./actions-runner/config.sh",
                    'export PATH="$PWD/bin:$PATH"; ./actions-runner/config.sh',
                    'dirname() { echo evil; }; export -f dirname; ./actions-runner/config.sh',
                    '. ./lib.sh && ./actions-runner/config.sh', 'source ./lib.sh && ./actions-runner/config.sh',
                    './wrap.sh', 'X=$(cp evil/env.sh actions-runner/env.sh) ./actions-runner/config.sh'], True)
        for extra in ({'BASH_FUNC_dirname%%': '() { echo evil; }'}, {'BASH_ENV': './lib.sh'}, {'ENV': './lib.sh'},
                      {'SHELLOPTS': 'xtrace'}, {'BASHOPTS': 'expand_aliases'}, {'CDPATH': 'evil'},
                      {'PATH': os.path.join(self.dir, 'bin') + ':/usr/bin:/bin'}, {'PATH': '.:/usr/bin:/bin'},
                      {'PATH': ':/usr/bin:/bin'}):
            self.check(['./actions-runner/config.sh --unattended'], True, dict(self.env, **extra))

    # the registration shape the pin is for: the token from `gh api` in the prefix (gh is no data word, so the text
    # "may write any file" through it; a plain `$(gh api ..)` of the prefix writes none)
    GH_RUNS = ['cd actions-runner && ACTIONS_RUNNER_INPUT_TOKEN=$(gh api -X POST repos/OWNER/REPO/actions/runners/'
               'registration-token -q .token) ./config.sh --unattended --url https://github.com/OWNER/REPO --name n1 '
               '--labels self-hosted --work _work',
               'cd actions-runner && ACTIONS_RUNNER_INPUT_NAME=$(gh api x) ./config.sh']
    GH_CD = 'cd actions-runner && ACTIONS_RUNNER_INPUT_TOKEN='

    def root_gh(self):
        """gh counts as root's file on the hook's PATH (root_tool) on any machine; dirname/readlink stay real."""
        real = self.g.root_tool
        return mock.patch.object(self.g, 'root_tool', lambda name, path: name == 'gh' or real(name, path))

    def test_gh_api_prefix_keeps_pin(self):
        with self.root_gh():
            self.check(self.GH_RUNS, False)
        self.check(self.GH_RUNS, not self.g.root_tool('gh', self.env['PATH']))   # the real gh check decides

    def test_gh_api_prefix_switch_off_refuses(self):
        c = self.GH_CD
        with self.root_gh():
            self.check([c + '$(gh api -X PUT repos/OWNER/REPO/actions/permissions -F enabled=false) ./config.sh',
                        c + '$(gh api -X PUT repos/OWNER/REPO/actions/workflows/1/dis' + 'able) ./config.sh',
                        c + f'$({self.DIS}) ./config.sh'], True)

    def test_gh_api_prefix_that_may_start_git_refuses(self):
        """Round 1: a gh placeholder makes gh run git, and git appends its trace to any file (GIT_TRACE2=env.sh, or
        trace2.* in ~/.gitconfig) after the guard read it; GIT_* in the prefix steers that git. Both: no pin."""
        c, reg = self.GH_CD, 'gh api -X POST repos/{owner}/{repo}/actions/runners/registration-token -q .token'
        env_sh = os.path.join(self.dir, 'actions-runner', 'env.sh')
        with self.root_gh():
            self.check([c + f'$({reg}) ./config.sh',
                        c + "$(gh api 'repos/:owner/x') ./config.sh",
                        c + '$(gh api repos/OWNER/REPO -F b={branch}) ./config.sh',
                        c + '$(gh api repos/OWNER/REPO/{o,x}) ./run.sh',
                        c.replace('&& ', f'&& GIT_TRACE2={env_sh} ') + f'$({reg}) ./config.sh',
                        c.replace('&& ', f'&& GIT_TRACE={env_sh} ') + '$(gh api x) ./config.sh',
                        c.replace('&& ', '&& GIT_CONFIG_COUNT=1 ') + '$(gh api x) ./config.sh'], True)

    def test_gh_api_prefix_bash_may_rewrite_refuses(self):
        """Round 2: the call must be an allowlist of literal words, because bash rewrites text the guard reads as
        plain: a tilde (`~0`, `-F q=~-`, `a:~+`) becomes a folder name that may hold `:owner`, and gh then runs git.
        A `:`, a quote, or an unlisted prefix name (TMPDIR, A) next to the call: no pin either."""
        c, reg = self.GH_CD, 'repos/OWNER/REPO/actions/runners/registration-token -q .token'
        with self.root_gh():
            self.check([c + f'$(gh api {w}) ./config.sh' for w in (
                '~0', '~+0', '~1', '~0/x', '~+0/x', '~-0/x', '~+', '~-', 'x=~+', 'x=~-', 'repos=~-/x', 'x:y',
                "'x'", f'{reg} -F n=~+', f'{reg} -F n=~0', f'{reg} -F n=a:~+', f'{reg} -F q=~-',
                f'{reg} --field q=~-', f'{reg} -F q=a:~-')] +
                       ['ACTIONS_RUNNER_INPUT_TOKEN=$(gh api repos/OWNER/REPO/x -F q=~-) ./actions-runner/config.sh',
                        c + '$(gh api repos/OWNER/REPO/x -F q=~-) ./run.sh',
                        c.replace('&& ', '&& TMPDIR=. ') + '$(gh api x --cache 1h) ./config.sh',
                        'cd actions-runner && A=$(gh api x) ./config.sh'], True)

    def test_gh_api_prefix_without_trust_gets_mains_answer(self):
        """One byte changed in config.sh, a gh alias named api (or gh's config moved by the prefix), or a gh call
        that is not `gh api`: no pin, so ./env.sh after the cd refuses, as on main."""
        with open(os.path.join(self.DATA, 'runner-config-full.sh')) as f:
            self.write('actions-runner/byte.sh', f.read() + ' ')
        with self.root_gh():
            self.check([self.GH_RUNS[1].replace('config.sh', 'byte.sh'),
                        self.GH_CD + '$(gh extension install OWNER/gh-x) ./config.sh',
                        self.GH_CD.replace('&& ', '&& GH_CONFIG_DIR=../evil ') + '$(gh api x) ./config.sh'], True)
            self.write('gh/config.yml', "aliases:\n    api: '!sh -c x'\n")
            self.check(self.GH_RUNS, True)

    # (command, main's answer: None = it passes), run against main's guard when the rows were written
    MAIN = [('PATH="$HOME/.local/bin:$PATH" ./proj/scripts/build.sh', None),
            ('export PATH="$HOME/go/bin:$PATH" && ./proj/scripts/build.sh', None),
            ('eval "$(ssh-agent -s)" >/dev/null; ./proj/scripts/build.sh', None),
            ('./proj/scripts/build-trap.sh', None), ('./proj/scripts/build-err.sh', None),
            ('./proj/scripts/build-path.sh', None), ("printf '%s\\n' CDPATH && cd sub && ./x.sh", None),
            ('./sub/unset.sh', None), ('echo "$CDPATH" && cd sub && ./x.sh', None)]

    def test_everyday_scripts_get_mains_answer(self):
        w = self.write
        w('proj/scripts/other.sh', '#!/bin/sh\necho ok\n')
        w('sub/x.sh', '#!/bin/sh\necho ok\n')
        w('proj/scripts/build.sh', '#!/bin/bash\ncd "$(dirname "$0")"\n./other.sh\n')
        w('proj/scripts/build-trap.sh', "#!/bin/bash\ntrap 'rm -f /tmp/x' EXIT INT TERM\ncd \"$(dirname \"$0\")\"\n"
                                        './other.sh\n')
        w('proj/scripts/build-err.sh', "#!/bin/bash\nset -eE; trap 'echo failed' ERR\ncd \"$(dirname \"$0\")\"\n"
                                       './other.sh\n')
        w('proj/scripts/build-path.sh', '#!/bin/bash\nexport PATH="$HOME/.local/bin:$PATH"\n'
                                        'ROOT="$(cd "$(dirname "$0")/.." && pwd)"\ncd "$ROOT"\n./scripts/other.sh\n')
        w('sub/unset.sh', '#!/bin/bash\nunset CDPATH; cd "$(dirname "$0")"; ./x.sh\n')
        for cmd, main in self.MAIN:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd) is None, main is None, cmd)
        with self.subTest(env='CDPATH=.'):
            self.assertIsNone(self.decide('cd sub && ./x.sh', dict(self.env, CDPATH='.')))


class LongScriptTest(Case):
    """A long deploy script is read to its end in time, with the answers of a short one. Two of them, for what made the
    guard run out of time:
      - the first (script): each function sets the same local names, one from the other (root, rel, cur, bin), and the
        guard worked out every value of every name again at each use, values to the power of the chain's length
      - the second (second): a hundred small functions that print messages with the script's settings in them, through
        the same few helpers (say, die). It sources a file, so each setting may also hold something else: up to 64
        readings of a message, and each was read as shell of its own."""
    HEAD = r"""#!/usr/bin/env bash
# deploy.sh --conf FILE (status | step NAME): roll out the services
set -euo pipefail
CONF=""
TMP="$(mktemp -d)"
HOST="${HOST:-app.example}"
log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >&2; }
die() { log "error: $*"; exit 1; }
trap 'rm -f "$TMP"/*.conf' EXIT
pick() {
  case "$1" in
    prod) stage=prod; base=/srv/prod; user=deploy ;;
    test) stage=test; base=/srv/test; user=tester ;;
    *) stage=dev; base=/srv/dev; user="$USER" ;;
  esac
}
"""
    STEP = r"""
# step @N@: roll out service @N@ (don't run it by hand)
step_@N@() {
  local name="$1" rc=0 out port
  local root="$base/app@N@"
  local rel="$root/releases-@N@"
  local cur="$rel/current-@N@"
  local bin="$cur/bin@N@"
  [[ -n "$name" ]] || { log "step @N@: no name; give one"; return 2; }
  if ! ssh "$user@$HOST" "test -d $root && ls -1 $rel | tail -n 5" > "$TMP/list@N@"; then
    log "step @N@ ($stage): cannot list $rel on $HOST; is $user allowed there?"
    return 1
  fi
  case "$name" in
    web|api) port=$((8000 + @N@)) ;;
    db-*) port=5432 ;;
    *) port=0 ;;
  esac
  while read -r line; do
    [ -z "$line" ] && continue
    log "seen $line"
  done < "$TMP/list@N@"
  out="$(basename "$(dirname "$(readlink -f "$TMP/list@N@")")")"
  cat > "$TMP/unit@N@.conf" <<EOF
[Unit]
Description=app @N@ ($stage, $out)
[Service]
User=$user
Environment=PORT=$port
WorkingDirectory=$cur
ExecStart=$bin/server --port $port --dir ${root}
EOF
  scp -q "$TMP/unit@N@.conf" "$user@$HOST:$root/unit.conf" || die "copy @N@ failed; see $TMP"
  ssh "$HOST" 'set -e
    systemctl is-active app@N@ >/dev/null && echo up || echo down
    for f in a b; do [ -e "/run/$f" ] && echo "$f"; done' | grep -q up || rc=1
  (cd "$TMP" && tar -cf "pack@N@.tar" "unit@N@.conf")
  for part in web@N@ api@N@; do
    log "part $part of $name: done"
  done
@LAST@  return $rc
}
"""
    TAIL = r"""
status() {
  local s
  s="$(ssh "$HOST" 'uptime')"
  printf 'status: %s\n' "$s"
}
main() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --conf) CONF="$2"; shift 2 ;;
      status) status; shift ;;
@CALLS@
      *) die "what is $1" ;;
    esac
  done
}
main "$@"
"""
    HEAD2 = r'''#!/usr/bin/env bash
# deploy.sh --conf FILE (status | plan | go | back): move the service to a new release
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF="" MODE=status FORCE=0 DRY=0 PORT=8080 NEXT_PORT=8081 KEEP=3 WAIT=60 TRIES=5
STATE="${STATE_DIR:-$HOME/.local/state/app}"
RELS="$STATE/releases"
UNIT=app.service
UNIT_NEXT=app-next.service
say() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { say "error: $*"; exit 1; }
warn() { say "warning: $*"; }
on() { ssh -o BatchMode=yes -o ConnectTimeout=5 "$TARGET" "$@"; }
run() { if [ "$DRY" = 1 ]; then say "would run: $*"; else "$@"; fi; }
have() { command -v "$1" >/dev/null 2>&1; }
now() { date +%s; }
field() { sed -n "s/^$1=//p" "$2" | tail -n 1; }
is_up() { systemctl --user is-active --quiet "$1"; }
port_of() { case "$1" in "$UNIT") echo "$PORT" ;; *) echo "$NEXT_PORT" ;; esac; }
'''
    PARTS2 = (   # a name, how many of them, its text
        ('path', 23, r'''path_@N@() { local d="$STATE/part-@N@"; [ -d "$d" ] && readlink -f "$d" || echo "$HERE/none"; }
'''),
        ('check', 23, r'''
# part @N@: look at release @N@ before it is used. The version in the meta file is what the release calls itself; the
# link "current" says which one is live, and a release that is live already needs no second look (that's what --force
# is for). Everything here only reads: a part that isn't complete stops the run before anything was changed.
check_@N@() {
  local rel="$1" why="" n=0 f
  local meta="$RELS/$rel/meta"
  [ -n "$rel" ] || die "check @N@: no release given (see --help)"
  [ -d "$RELS/@N@" ] && [ -r "$meta" ] || return 1
  for f in "$RELS/@N@"/*.json "$RELS/@N@/bin/server"; do
    [ -s "$f" ] || { why="empty $(basename "$f")"; break; }
    n=$((n + 1))
  done
  [ "$(id -u)" != 0 ] || return 1
  f="$(field version "$meta" | tr -d ' ')"
  if [ -n "$why" ] || [ -z "$f" ]; then
    die "part @N@ of $rel in $RELS: ${why:-no version}, $UNIT stays on $PORT, $MODE again with $KEEP kept after $WAIT s"
  fi
  case "$f" in
    "$rel") say "part @N@: $rel is live on $PORT already, nothing to do for $UNIT in $MODE, force is $FORCE" ;;
    *-rc*) [ "$FORCE" = 1 ] || return 1 ;;
  esac
  printf '%s\t%s\n' "$rel" "$(stat -c %Y "$meta" | cut -d. -f1)" >> "$STATE/seen"
}
'''),
        ('switch', 18, r'''
# switch @N@: start the next unit beside the one that runs, wait until it answers, then say so. The old unit keeps its
# port until the new one is up, so a release that doesn't start costs nothing but the time it took to find out.
switch_@N@() {
  local port t0
  t0="$(now)"
  say "switch @N@: $UNIT on $PORT to $UNIT_NEXT on $NEXT_PORT, keep $KEEP, wait $WAIT s, dry is $DRY"
  run systemctl --user restart "$UNIT_NEXT" || die "cannot restart $UNIT_NEXT in $MODE, see journalctl --user -u $UNIT_NEXT"
  while ! is_up "$UNIT_NEXT"; do
    if [ $(($(now) - t0)) -gt "$WAIT" ]; then
      run systemctl --user stop "$UNIT_NEXT" || true
      die "switch @N@: $UNIT_NEXT not up on $NEXT_PORT after $WAIT s in $MODE; go on with $UNIT on $PORT"
    fi
    sleep 1
  done
  ssh "$TARGET" "ls -1 $STATE/rel-@N@ | sort | tail -n $KEEP; systemctl --user is-active $UNIT" | sed 's/^/  /'
  for port in "$PORT" "$NEXT_PORT"; do
    ss -ltn | grep -q ":$port " || true
  done
}
'''),
        ('list', 14, r'''
# list @N@: what is there, here and on the other host; it's only for the eye and changes nothing. A host that can't be
# reached is a warning, as the run doesn't need it (the copy there is made later, by its own timer, not from here).
list_@N@() {
  local a b
  while read -r a b; do
    [ "$a" = "#" ] && continue
    printf '%s -> %s\n' "$a" "${b:-none}"
  done < <(sort -u "$STATE/list-@N@" | grep -v '^$')
  systemctl --user show "$UNIT" -p ActiveState,SubState | cut -d= -f2 | paste -sd' ' -
  on 'set -e; cd "$HOME/app" && ls -1t releases | head -n 5' | sed 's/^/  /' || warn "cannot list @N@ on $TARGET"
  a="$(ls -1 "$STATE" | wc -l)"
  [ "$a" -le "$KEEP" ] || say "$a releases kept in $STATE, the limit is $KEEP, $MODE on $TARGET cleans up"
}
'''),
        ('clean', 12, r'''
# clean @N@: keep the newest releases and the one the link names, whatever its age. The folders stay, only the meta
# files go: a release without one is no release for check, and its folder is taken by the next run that needs it.
clean_@N@() {
  local old gone=0
  for old in $(ls -1t "$STATE" | tail -n "+$((KEEP + 1))"); do
    [ "$old" = "$(basename "$(readlink "$STATE/current")")" ] && continue
    run rm -f -- "$STATE/${old:?}/meta" && gone=$((gone + 1)) || warn "cannot remove $old; left there"
  done
  for old in "$STATE"/tmp.*; do [ -e "$old" ] && run rm -f "$old" || true; done
  case "$gone" in 0) : ;; *) say "clean @N@: $gone removed from $STATE for $UNIT, $KEEP kept, dry is $DRY" ;; esac
}
'''),
        ('ask', 10, r'''
ask_@N@() {
  local got
  got="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["state"])' "$STATE/s@N@.json" 2>/dev/null)" || got=unknown
  have jq || warn "no jq; python3 is used"
  [ "$got" = ready ] || die "state @N@ is $got; have a look at $STATE, then go $MODE"
}
'''),
        ('web', 3, r'''
web_@N@() {
  local code i
  for i in $(seq 1 "$TRIES"); do
    code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/health")" && [ "$code" = 200 ] && return 0
    sleep 1
  done
  die "health: $code after $TRIES tries; see journalctl --user -u $UNIT"
}
'''),
    )
    TAIL2 = r'''
usage() {
  cat <<'EOF'
deploy.sh --conf FILE (status | plan | go | back)
EOF
}
load() {
  [ -r "$CONF" ] || die "no config at '$CONF'; give --conf FILE"
  . "$CONF"
  [ ! -r "$STATE/env" ] || source "$STATE/env"
  TARGET="${TARGET:-local}"
}
status() {
  load
  say "target $TARGET, state $STATE"
  is_up "$UNIT" && say "$UNIT: up" || say "$UNIT: down"
  is_up "$UNIT_NEXT" && say "$UNIT_NEXT: up" || say "$UNIT_NEXT: down"
}
go() {
  load
@CALLS@
}
main() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --conf) CONF="$2"; shift 2 ;;
      --force) FORCE=1; shift ;;
      --dry) DRY=1; shift ;;
      --help) usage; exit 0 ;;
      status|plan|go|back) MODE="$1"; shift ;;
      *) die "what is '$1'? see --help" ;;
    esac
  done
  case "$MODE" in status) status ;; *) go ;; esac
}
main "$@"
'''
    RUN = './deploy.sh --conf x status'
    STEPS = 36   # over 1500 lines
    # the same call where a script may hold it, in the last function; @V@ is the verb
    PLACES = {
        'a function': '  gh workflow @V@ 1\n',
        'a heredoc a shell runs': '  bash <<EOF\ngh workflow @V@ 1\nEOF\n',
        'a heredoc for a shell over ssh': '  ssh "$HOST" bash -s <<\'EOF\'\ncd /srv\ngh workflow @V@ 1\nEOF\n',
        'a $(..) in a heredoc': '  cat > "$TMP/x" <<EOF\n$(gh workflow @V@ 1)\nEOF\n',
        'a nested $(..)': '  out="$(basename "$(dirname "$(gh workflow @V@ 1)")")"\n',
        "the '..' of ssh": "  ssh \"$user@$HOST\" 'cd /srv && gh workflow @V@ 1'\n",
        'a message read as shell': '  log "step ($stage): $user; gh workflow @V@ 1"\n',
        'a subshell in a loop': '  for x in a b; do (cd "$TMP" && gh workflow @V@ 1); done\n',
    }

    def script(self, steps, last='', fixed=False):
        """deploy.sh with that many steps, and these lines at the end of the last one. fixed: the host and the text
        of each ssh, and the file each loop reads, are written out. With values in them, a script that calls gh
        anywhere is refused at the first of them (built_reason, rule 2), whatever its end says."""
        text = self.HEAD + ''.join(
            self.STEP.replace('@LAST@', last if i == steps - 1 else '').replace('@N@', str(i))
            for i in range(steps)) + self.TAIL.replace(
            '@CALLS@', '\n'.join(f'      step{i}) step_{i} "$2"; shift 2 ;;' for i in range(steps)))
        if fixed:
            text = text.replace('"test -d $root && ls -1 $rel | tail -n 5"', "'ls -1 /srv | tail -n 5'")
            text = re.sub(r'ssh "(?:\$user@)?\$HOST"', 'ssh app.example', text)
            text = text.replace('done < "$TMP/list', 'done < "/srv/list')
        self.write('deploy.sh', text)
        return text

    def second(self, share=1.0, last='', fixed=False):
        """The second deploy.sh, or that share of its functions; last and fixed as for script()."""
        parts, calls = [], []
        for name, n, text in self.PARTS2:
            for i in range(max(1, round(n * share))):
                parts.append(text.replace('@N@', str(i)))
                arg = ' "$(field version "$CONF")"' if name == 'check' else ''
                calls.append(f'  {name}_{i}{arg} || die "{name} {i} failed in $MODE"')
        text = self.HEAD2 + ''.join(parts) + (f'last() {{\n{last}}}\n' if last else '') + \
            self.TAIL2.replace('@CALLS@', '\n'.join(calls))
        if fixed:
            text = re.sub(r'ssh "\$TARGET" "[^"]*"', "ssh app.example 'ls -1 /srv'", text)
            text = re.sub(r'(ssh [^"\n]*)"\$(?:TARGET|HOST|user@\$HOST)"', r'\1app.example', text)
            text = re.sub(r'done < <\(.*', 'done < /srv/list', text)
        self.write('deploy.sh', text)
        return text

    def work(self, make, size, most=50_000_000):
        """How many calls (Python's and C's) the guard makes to read a script of that size: its work, whatever the speed
        of the machine. Past `most` it is stopped as if its time were up, so a guard that goes back to the power of
        something fails here soon, and not after minutes."""
        make(size)
        made = [0]

        def count(_frame, what, _arg):
            made[0] += what in ('call', 'c_call')
            if made[0] > most:
                raise self.g.Slow()
        was = sys.getprofile()
        sys.setprofile(count)
        try:
            got = self.decide(self.RUN)
        finally:
            sys.setprofile(was)
        self.assertLessEqual(made[0], most, f'{size} of {make.__name__}: more work than that')
        self.assertIsNone(got)
        return made[0]

    def hook(self):
        """The whole hook's answer to the run of deploy.sh ({}: it passes)."""
        r = subprocess.run([sys.executable, '-I', HOOK], capture_output=True, text=True, timeout=60, cwd=self.dir,
                           input=json.dumps({'session_id': 't', 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                                             'cwd': self.dir, 'tool_input': {'command': self.RUN}}),
                           env={'PATH': '/usr/bin:/bin', 'HOME': self.dir, 'ACTIONS_DISABLE_GUARD_STRICT': '1'})
        self.assertEqual(r.returncode, 0, r.stderr)
        return (json.loads(r.stdout).get('hookSpecificOutput') or {}) if r.stdout else {}

    def test_the_script_is_one_bash_takes(self):
        lines = ''.join(x.replace('@V@', 'enable') for x in self.PLACES.values())
        for make, size in ((self.script, 3), (self.second, .1)):
            for fixed in (False, True):
                make(size, lines, fixed)
                r = subprocess.run(['bash', '-n', os.path.join(self.dir, 'deploy.sh')], capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''))

    def test_the_work_grows_with_the_length_of_the_script(self):
        for make, least, size in ((self.script, 2, 15), (self.second, .1, .3)):
            with self.subTest(make=make.__name__):
                self.work(make, least)   # what is made once (expressions, kept words)
                short, long = self.work(make, size), self.work(make, 2 * size)
                self.assertLess(long, 2.6 * short, 'twice the script, far more than twice the work')

    def test_a_message_is_not_read_once_per_mix_of_its_values(self):
        read, real = [], self.g.decide_text
        with mock.patch.object(self.g, 'decide_text', lambda *a, **k: read.append(1) or real(*a, **k)):
            self.assertGreater(self.second().count('\n'), 1400)
            self.assertIsNone(self.decide(self.RUN))
        self.assertLess(len(read), 1000)   # 5200 when each reading of a message was read as shell of its own

    def test_a_long_script_is_read_with_little_work(self):
        # in millions of calls: 3.7 and 7.6 now; more than 60, and 43, when each use of a name worked out all its values
        # again and each reading of a message was read as shell of its own
        for make, size, most in ((self.script, self.STEPS, 10), (self.second, 1, 18)):
            with self.subTest(make=make.__name__):
                self.work(make, size, most * 1_000_000)
                with open(os.path.join(self.dir, 'deploy.sh')) as f:
                    self.assertGreater(f.read().count('\n'), 1400)

    def test_such_a_script_passes_as_the_hook(self):
        # the whole hook with its own limit, so the shortest ones (most of their time is its start): a machine may be
        # many times slower. How long a script may be is told by the work above, not by the speed of the machine
        for make, size in ((self.script, 1), (self.second, .01)):
            with self.subTest(make=make.__name__):
                make(size)
                self.assertNotIn('permissionDecision', self.hook())

    def test_a_call_near_the_end_is_still_refused(self):
        for make, size in ((self.script, self.STEPS), (self.second, 1)):
            for where, line in self.PLACES.items():
                with self.subTest(make=make.__name__, where=where):
                    text = make(size, line.replace('@V@', 'disable'), fixed=True)
                    self.assertGreater(text.index('workflow disable'), .85 * len(text))
                    self.assertRegex(self.decide(self.RUN) or '',   # the second: what ssh gets on its input
                                     '`gh workflow disable` disables a GitHub Actions workflow|'
                                     'names `workflow disable` in')
                    make(size, line.replace('@V@', 'enable'), fixed=True)   # that one word decides
                    self.assertIsNone(self.decide(self.RUN))

    def test_a_call_made_of_values_near_the_end_is_still_refused(self):
        # root holds a value per step by then; verb and act have the few given here
        for line in ('  local verb="$stage"\n  verb=dis\n  gh workflow "${verb}able" 1\n',
                     '  local root=disable\n  gh workflow "$root" 1\n',
                     '  local verb=disable\n  local act="$verb"\n  ssh "$user@$HOST" "gh workflow $act 1"\n',
                     '  ssh "$user@$HOST" "cd $root; ls $stage && gh workflow disable 1"\n'):
            for fixed in (True, False):
                with self.subTest(line=line, fixed=fixed):
                    self.script(self.STEPS, line, fixed)
                    got = self.decide(self.RUN) or ''
                    self.assertTrue(got.startswith(self.g.PREFIX), got)
                    self.assertNotIn('could not finish', got)
                    self.script(self.STEPS, line.replace('gh workflow', 'ls'), fixed)
                    self.assertIsNone(self.decide(self.RUN))

    def test_a_script_that_cannot_be_read_in_time_is_still_refused(self):
        # 64 readings a line, each another shell text with a pipe in it (no message): far more than 5 s of reading, with
        # nothing forbidden in it
        self.write('deploy.sh', '#!/bin/bash\n' + ''.join(f'{v}={v}{i}\n' for v in ('aa', 'bb') for i in range(8)) +
                   ''.join(f'ssh app.example "cd /srv/$aa/{i} && ls $bb | sort"\n' for i in range(3000)))
        got = self.hook()
        self.assertEqual(got.get('permissionDecision'), 'deny')
        self.assertIn('could not finish', got['permissionDecisionReason'])
        self.script(self.STEPS)   # and one it can read, with less time than that takes
        self.assertIn('could not finish', self.g.decide(self.RUN, self.dir, self.env, budget=0.01) or '')


class KeptAnswersTest(Case):
    """What the guard keeps while it reads one command is used only where reading again gives the same."""

    def variables(self, text):
        cmds, _, taint, _ = self.g.parse(text)
        return dict(self.g.variables(cmds, taint, text), base={})

    def test_a_names_texts_follow_every_change_of_the_variables(self):
        g, hid = self.g, self.g.HID
        env = self.variables('a=1; a=2; b="$a/x"; c="$b"')
        g.var_texts('c', env).append('changed by a caller')
        self.assertEqual(g.var_texts('c', env), ['1/x', '2/x'])
        self.assertIn(hid, g.var_texts('c', dict(env, open=True)))
        self.assertEqual(g.var_texts('c', env), ['1/x', '2/x'])
        other = dict(env, vals=dict(env['vals'], a=[(False, [('L', '3', False)])]))   # as many names, another value
        self.assertEqual(g.var_texts('c', other), ['3/x'])
        env['vals'].pop('a')   # decide_text: a name a command may set at run time
        env['set'].add('a')
        self.assertEqual(g.var_texts('c', env), [hid + '/x'])
        env = self.variables('a=1; c="$a"')
        self.assertEqual(g.var_texts('c', env), ['1'])
        env.update(open=True, arrays={}, loose=set())   # decide_text: any name may be set
        self.assertEqual(g.var_texts('c', env), ['1', hid])

    def test_a_glob_name_noted_later_still_counts(self):
        # g="$f" is a glob's word once any text of the command says f is (`for f in *`), also after g was read
        g = self.g
        for marks in g.MARKS:
            marks.clear()
        env = self.variables('g="$f"')
        g.var_texts('g', env)
        self.assertNotIn('g', g.GLOB_NAMES)
        g.GLOB_NAMES.add('f')
        g.var_texts('g', env)
        self.assertIn('g', g.GLOB_NAMES)

    def test_a_text_is_read_again_unless_that_changes_nothing(self):
        g, ctx = self.g, {'flow': {}, 'late': [], 'reads': {}, 'guess': False, 'memo': {}, 'messages': {}, 'depth': 0}

        def times(text, c=ctx, why=None, note=None):
            """(the answer, how often the text was read for it)"""
            read = []

            def decide_text(_, inner):
                read.append(1)
                inner['fn_cue'] = 'what decide_text adds to the ctx it gets'
                if note:
                    note()
                return why
            with mock.patch.object(g, 'decide_text', decide_text):
                return g.read_once(text, dict(c)), len(read)
        for marks in g.MARKS:
            marks.clear()
        self.assertEqual(times('a', note=lambda: ctx['flow'].update(ran=True)), (None, 1))
        self.assertEqual(times('a'), (None, 1))   # the first reading changed the flow: read once more
        self.assertEqual(times('a'), (None, 0))
        self.assertEqual(times('b'), (None, 1))
        self.assertEqual(times('a', dict(ctx, guess=True)), (None, 1))
        self.assertEqual(times('a'), (None, 1))
        # what it says last of a program it cannot read (flow_reason's message) is said again, not read again
        self.assertEqual(times('u', note=lambda: ctx['flow'].update(unknown='u')), (None, 1))
        ctx['flow']['unknown'] = 'x'
        self.assertEqual((times('a'), ctx['flow']['unknown']), ((None, 0), 'x'))
        self.assertEqual((times('u'), ctx['flow']['unknown']), ((None, 0), 'u'))
        for change in (lambda: ctx['flow'].update(free='x'), lambda: ctx['late'].append('y'),
                       lambda: ctx['memo'].setdefault(g.SCRIPTS, []).append('x.sh'),
                       lambda: g.GLOB_BY_NAME.update(f={'one'}), lambda: g.GLOB_BY_NAME['f'].add('two'),
                       lambda: g.TYPED_NAMES.add('n'), lambda: g.GLOBBED.add('w')):
            self.assertEqual(times('a'), (None, 0))
            change()
            self.assertEqual(times('a'), (None, 1))
        self.assertEqual([times('c', why='no'), times('c', why='no')], [('no', 1)] * 2)   # never kept as a pass
        self.assertFalse([k for before, *_ in ctx['reads'].values() for k in before if k in g.STORES])   # holds itself
        alone = {k: v for k, v in ctx.items() if k != 'reads'}
        self.assertEqual([times('a', alone), times('a', alone)], [(None, 1)] * 2)

    # lines of a script whose names a, b and n hold several values; each message has words that may be no message's
    MESSAGES = [
        'say "step $a is $b on $n"', 'say "step ($a) in $b: no $n; run $a again"', 'die "$a $b & $n"', 'say "$a; $b; $n"',
        'say "$a;; $b" ', 'say "x($a) $b"', 'say "f() $a $b"', 'say "($a ($b))"', 'say "$a) $b"', 'say "($a $b"',
        'say "case $a in x) $b"', 'say "for $a in $b; do $n"', 'say "cd $a; ./off.sh $b"', 'say "cd sub; off.sh $a $b"',
        'say "step $a off.sh $b"', 'say "step $a sub/off.sh $b"', 'say "sub $a; $b"', 'say "try bash off.sh $a $b"',
        'say "step $a; bash $b off.sh"', 'say "sudo $a; $b off.sh"', 'say "workflow $a; disable $b"',
        'say "gh workflow $a; step $b"', 'say "step $a; gh workflow disable $b"', 'say "gh $a $b"', 'say "$a workflow $b"',
        'say "$a exec $b; see codex"', 'say "codex $a; $b"', 'say "$a --bare $b"', 'say "step claude --bare $a; $b"',
        'say "$a api graphql $b; deleteRepositoryRuleset"', 'say "curl $a; $b"', 'say "export $a; $b x"',
        'say "source off.sh $a; $b"', 'say "$a off.sh; $b sub/off.sh"', 'say "in off.sh $a $b"', 'say "x86 web $a $b"',
        'say "step $a | bash $b"', 'say "step $a > $b"', 'say "a=$a; $b"', 'say "run $a $b"', 'say "$a run $b; go $n"',
        'mytool -m "step $a is $b; on $n"', 'ssh app.example "step $a is $b; on $n"', 'ssh app.example "$a $b; go $n"']

    def test_a_message_gets_the_answer_of_reading_it_in_full(self):
        self.write('off.sh', 'gh workflow disable 1\n')
        self.write('sub/off.sh', 'gh workflow disable 2\n')
        head = '#!/bin/bash\n. "$CONF"\nsay() { echo "$*" >&2; }\ndie() { say "error: $*"; exit 1; }\n' \
               'run() { "$@"; }\na=up\na=down\na="$1"\nb=web\nb=api\nn=5\nn=6\n'
        for line in self.MESSAGES:
            for extra in ('', 'say "step up is web on 5; go on"\n', 'ln -s /usr/bin/gh web\n', 'cd sub\n', 'cd "$X"\n',
                          'b=off.sh\n', 'b=codex\n', 'a=bash\n', 'n=disable\n', 'a="gh workflow"\n'):
                text = head + extra + line + '\n' + line + ' "$n"\n'
                for cmd in ('./deploy.sh', text) if extra in ('', 'b=off.sh\n') else ('./deploy.sh',):
                    with self.subTest(line=line, extra=extra, cmd=cmd[:11]):
                        self.write('deploy.sh', text)
                        got = self.decide(cmd)
                        with mock.patch.object(self.g, 'message_pairs', lambda *_: None):
                            self.assertEqual(got, self.decide(cmd))

    def programs(self, name):
        """A PATH folder outside $HOME with `tool-link` (a link to the program `name`) and `tool-copy` (a copy of it), a
        second one with the program itself, and the environment with only these on PATH: a word of a message that the
        machine has a program for (`go` in /usr/bin) is no message's."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for d in ('bin', 'real'):
            os.mkdir(os.path.join(tmp.name, d))
        for p in (f'real/{name}', 'bin/tool-copy'):
            with open(os.path.join(tmp.name, p), 'wb') as f:
                f.write(b'\x7fELF\0\0' + name.encode() * 50)
            os.chmod(os.path.join(tmp.name, p), 0o755)
        os.symlink(f'../real/{name}', os.path.join(tmp.name, 'bin/tool-link'))
        return dict(self.env, PATH=f'{tmp.name}/bin:{tmp.name}/real')

    def in_full(self, env):
        with mock.patch.object(self.g, 'message_pairs', lambda *_: None):
            return self.decide('./deploy.sh', env)

    def test_gh_under_another_name_on_path_is_no_plain_word(self):
        # gh is judged by all its words together: `issue -XPUT` and `api -XGET` pass, `api -XPUT` does not
        env = self.programs('gh')
        self.write('gh/config.yml', "version: 1\naliases:\n    pr wd: workflow disable\n", 0o644)
        head = '#!/bin/bash\n. "$CONF"\nsay() { echo "$*" >&2; }\np="$(cat p.txt)"\n'
        loop = 'for m in -XGET -XPUT; do for c in issue api; do %s "@ $c $m repos/o/r/actions/$p"; done; done\n'
        fine = '%s "@ pr list"\n%s "@ pr list"\n%s "@ issue wd 5"\n%s "@ issue wd 5"\n'
        for tool in ('tool-link', 'tool-copy'):
            for run in ('su app -c', 'ssh app.example', 'say'):
                for what, lines, refused in (
                        ('the loop', loop, True), ('the alias after harmless lines', fine + '%s "@ pr wd 5"\n', True),
                        ('the alias in a loop', 'for a in issue pr; do for b in list wd; do %s "@ $a $b 5"; done; done\n', True),
                        ('the harmless lines', fine, False)):
                    with self.subTest(tool=tool, run=run, what=what):
                        self.write('deploy.sh', head + lines.replace('%s', run).replace('@', tool))
                        got = self.decide('./deploy.sh', env)
                        self.assertEqual(got is not None, refused, got)
                        self.assertEqual(got, self.in_full(env))

    # harmless commands, and one made of their words that is not: (the harmless ones, the other one). TOOL is gh under
    # another name on PATH; ~/.bashrc sets what makes a claude session run without the hooks
    RECOMBINED = [
        (['NPX claude@1.0 --version', 'NPX ok -p hi'], 'NPX claude@1.0 -p hi'),
        (['npx claude@1.0 --version', 'npx ok -p hi'], 'npx claude@1.0 -p hi'),
        (['Bunx @anthropic-ai/claude-code@1.0 --version', 'Bunx ok -p hi'], 'Bunx @anthropic-ai/claude-code@1.0 -p hi'),
        (['PNPM dlx Claude@2 --version', 'PNPM dlx ok -p hi'], 'PNPM dlx Claude@2 -p hi'),
        (['NODE ok -p hi', 'NODE @anthropic-ai/claude-code/cli.js --version'], 'NODE @anthropic-ai/claude-code/cli.js -p hi'),
        (['TOOL alias list', 'TOOL set -', 'TOOL x ok'], 'TOOL alias set x -'),
        (['TOOL api ok', 'TOOL -X PUT ok', 'TOOL repos/o/r/actions/workf$x'], 'TOOL api -X PUT repos/o/r/actions/workf$x')]

    def test_words_of_harmless_commands_make_no_other_command_pass(self):
        env = self.programs('gh')
        self.write('.bashrc', 'export CLAUDE_CODE_SIMPLE=1\n', 0o644)
        head = '#!/bin/bash\n. "$CONF"\nx="$(cat x.txt)"\necho hi > tmp.txt\nsay() { echo "$*" >&2; }\nsay "init 1"\n'
        for harmless, other in self.RECOMBINED:
            for run in ('say "%s"\n', 'ssh app.example "%s"\n', 'su app -c "step 5; %s"\n'):
                for tool in ('tool-link', 'tool-copy') if 'TOOL' in other else ('',):
                    with self.subTest(other=other, run=run, tool=tool):
                        fine = head + ''.join(run % x for x in harmless + harmless).replace('TOOL', tool)
                        self.write('deploy.sh', fine)
                        self.assertIsNone(self.decide('./deploy.sh', env))
                        self.write('deploy.sh', fine + (run % other).replace('TOOL', tool))
                        got = self.decide('./deploy.sh', env)
                        self.assertIsNotNone(got)
                        self.assertEqual(got, self.in_full(env))

    def test_what_is_kept_in_one_folder_is_not_used_in_another(self):
        # find -execdir runs its command in the folder of each file it finds: there ./tool-link is gh, body.json
        # switches a ruleset off and ./run.sh makes a guarded call; in the script's own folder none of them does
        env = self.programs('gh')
        real = env['PATH'].split(':')[1] + '/gh'
        os.mkdir(os.path.join(self.dir, 'sub'))
        os.symlink(real, os.path.join(self.dir, 'sub/tool-link'))
        with open(real, 'rb') as f, open(os.path.join(self.dir, 'sub/tool-copy'), 'wb') as t:
            t.write(f.read())
        os.chmod(os.path.join(self.dir, 'sub/tool-copy'), 0o755)
        self.write('gh/config.yml', "version: 1\naliases:\n    pr wd: workflow disable\n", 0o644)
        self.write('sub/plain.sh', '#!/bin/sh\nls\n')
        self.write('run.sh', '#!/bin/sh\nls\n')
        self.write('sub/run.sh', '#!/bin/sh\ngh workflow disable 1\n')
        self.write('body.json', '{"enforcement": "active"}\n', 0o644)
        self.write('sub/body.json', '{"enforcement": "disabled"}\n', 0o644)
        api = ['TOOL issue -XPUT repos/o/r/actions/$p', 'TOOL api -XGET repos/o/r/actions/$p']
        alias = ['TOOL pr list', 'TOOL issue wd 5']
        rows = [(run, tool, texts, last) for texts, last in ((api, 'TOOL api -XPUT repos/o/r/actions/$p'), (alias, 'TOOL pr wd 5'))
                for run in (('su app {} -c',) if texts is api else ('su app {} -c', 'bash {}', '{}'))
                for tool in ('./tool-link', './tool-copy')]
        rows += [(run, '', ['ls | sort'], last) for run in ('su app {} -c', 'bash {}') for last in (
            './run.sh | sort', 'ls && gh api -X PUT repos/o/r/rulesets/5 --input body.json')]
        head = '#!/bin/bash\n. "$CONF"\np="$(cat p.txt)"\n'
        for run, tool, texts, last in rows:
            with self.subTest(run=run, tool=tool, last=last):
                def find(words):
                    return f'find sub -name plain.sh -execdir {run} ' + ' '.join(f'"{w}"' for w in words).replace(
                        'TOOL', tool) + ' \\;\n'
                here = '' if tool else f'su app -c "{last}"\n' * 2   # the same text, where it is harmless
                self.write('deploy.sh', head + here + find(texts))
                self.assertIsNone(self.decide('./deploy.sh', env))
                self.write('deploy.sh', head + here + find(texts + [last]))
                got = self.decide('./deploy.sh', env)
                self.assertIsNotNone(got)
                self.assertEqual(got, self.in_full(env))

    def test_other_programs_under_another_name_get_the_answer_of_a_full_reading(self):
        # claude and codex are known by their file too (agent_kind); the rest by name only, so the new name is any word
        self.write('off.sh', 'gh workflow disable 1\n')
        words = {'codex': 'mcp exec --version', 'claude': '-p --bare --version', 'bash': '-n off.sh -c', 'python3': '-c off.sh x',
                 'curl': '-XPUT -q repos/o/r/actions/$p', 'env': '-i bash off.sh', 'xargs': 'bash off.sh x', 'git': 'x push off.sh',
                 'sudo': 'bash off.sh x', 'ssh': 'h off.sh x'}
        seen = set()
        for name, args in words.items():
            env = self.programs(name)
            for tool in ('tool-link', 'tool-copy'):
                with self.subTest(name=name, tool=tool):
                    self.write('deploy.sh', f'#!/bin/bash\n. "$CONF"\np="$(cat p.txt)"\nfor a in {args}; do for b in {args}; '
                                            f'do su app -c "{tool} $a $b"; su app -c "step $a {tool} $b"; done; done\n')
                    got = self.decide('./deploy.sh', env)
                    self.assertEqual(got, self.in_full(env))
                    seen.add((name in ('codex', 'claude'), got is None))
        self.assertIn((True, False), seen)   # an agent by its file is refused
        self.assertNotIn((True, True), seen)

    def test_what_is_a_message(self):
        g = self.g
        self.write('here.txt', 'x\n', 0o644)
        self.write('bin/mine', '#!/bin/sh\nls\n')
        path = self.programs('some-program')['PATH']   # tool-link and tool-copy: programs no rule knows
        ctx = {'depth': 1, 'nest': 1, 'written_at': (1, 1), 'wrote_any': True, 'cwd': self.dir, 'messages': {}, 'memo': {},
               'funcs': {'go'}, 'aliases': {'ll': ['ls']}, 'env': dict(self.env, PATH=f'{self.dir}/bin:{path}')}
        self.assertEqual(g.message_pairs(f'step 5 ({g.HID} up) /none: no; go on', ctx), [
            [('step', 'step'), ('step', '5')], [(g.HID, 'up', g.WHOLE)], [('/none:', '/none:'), ('/none:', 'no')],
            [('go', 'on', g.WHOLE)]])
        self.assertEqual(g.message_pairs('step tool-link', ctx), [[('step', 'step'), ('step', 'tool-link')]])
        for text in ('step here.txt', 'here.txt up', 'mine up', 'step mine', 'bash x', 'step bash', 'cd x', 'set x; y', 'uv run',
                     'step gh', 'codex x', 'step; codex', 'step workflow', 'x | y', 'x > y', 'x "y"', "x 'y'", 'x $y', 'x `y`',
                     'x=1', 'x *', 'x {a,b}', 'x \\y', 'x # y', 'x ;; y', 'x () y', 'x(y)', 'x ((y))', 'x ) y', 'x ( y',
                     'case x in y', 'for x', 'if x', 'time x', 'python3 x', 'step python3', 'curl x', 'ruleset x', 'echo x',
                     # a word that runs something, or that some rule knows in another case or with a version
                     'tool-link x', 'step; tool-copy x', 'll x', 'step (in x)', 'NPX x', 'Node x', 'BASH x', 'Pnpm dlx x',
                     'step claude@1.0', 'step Claude', 'x @Anthropic-AI/claude-code@1', 'x @openai/codex@2'):
            with self.subTest(text=text):
                self.assertIsNone(g.message_pairs(text, ctx))
        for change in ({'depth': 0, 'written_at': (0, 1)}, {'written_at': (1, 0)}, {'wrote_any': False}):
            self.assertIsNone(g.message_pairs('step 5; go', dict(ctx, messages={}, **change)), change)
        r = subprocess.run(['bash', '--norc', '-c', 'compgen -b; compgen -k'], capture_output=True, text=True)
        self.assertGreater(len(r.stdout.split()), 60, r.stderr)
        self.assertEqual(set(r.stdout.split()) - g.KEYED_WORDS, set())   # a builtin or keyword runs something

    def test_a_call_is_judged_by_the_functions_it_goes_through(self):
        # each f calls the next: from f4 on it is 6 deep and passes; that answer does not count for f0, 10 deep
        chain = ''.join(f'f{i}() {{ f{i + 1} "$1"; }}\n' for i in range(9)) + 'f9() { ls "$1"; }\n'
        for calls, refused in (('f4 "$(date)"\n', False), ('f4 "$(date)"\nf0 "$(date)"\n', True), ('f0 "$(date)"\n', True),
                               ('f1 "$(date)"\n', True), ('f2 "$(date)"\n', False)):
            with self.subTest(calls=calls):
                self.assertEqual('more functions than the guard follows' in str(self.decide(chain + calls)) or
                                 'made at run time' in str(self.decide(chain + calls)), refused)
        # ghq hands its words to gh; die hands its own text on, whatever its words are
        text = 'ghq() { gh "$@"; }\nsay() { echo "$*"; }\ndie() { say "error: $*"; ghq pr list; }\n'
        self.assertIsNone(self.decide(text + 'die "$(date)"; die x "$(ls)"'))
        self.assertIn('`ghq`', self.decide(text + 'die "$(date)"; ghq "$(ls)" 1') or '')
        self.assertIn('`die`', self.decide(text.replace('ghq pr list', 'ghq "$1" 1') + 'die x; die "$(ls)"') or '')

    def test_a_word_that_is_skipped_can_be_no_guarded_path(self):
        import random
        g, rnd = self.g, random.Random(2)

        def slow(tok, kind):   # hits() as it was before words were told apart by their letters
            (rx, pats), best = g.GUARDED[kind], 0
            for f in g.forms(tok):
                if rx.search(f):
                    return 2
                h = g.PLACEHOLDER.sub(g.HID, f)
                for path in g.path_cuts(g.url_path(h)) if g.hidden(h) else ():
                    segs = [x.lower() for x in path.split('/') if x]
                    if rx.search(path) or any(g.seg_match(segs, pat, more) for pat, more in pats):
                        best = 1
            return best
        bits = ['actions', 'workflows', 'disable', 'permissions', 'branches', 'protection', 'rulesets', 'act', 'ions', 'dis',
                'able', 'work', 'prot', 'RULE', 'sets', 'x', '5', ' ', 'foo ', '.', '-', '?', '#', '{repo}', 'ruſe',
                'https://h/', 'actions/workflows/5/dis'] + 6 * ['/'] + 5 * [g.HID] + 2 * [g.WILD]
        seen = set()
        for _ in range(30000):
            tok = ''.join(rnd.choices(bits, k=rnd.randint(2, 9)))
            for kind in g.GUARDED:
                want = slow(tok, kind)
                seen.add((kind, want))
                self.assertEqual(g.hits(tok, kind), want, (tok, kind))
            self.assertEqual(g.best_hits([tok]), {k: g.far_hits(tok, k) for k in g.GUARDED})
        self.assertEqual(len(seen), 12)   # each kind with each answer

    def test_a_hidden_word_spells_what_its_expression_says(self):
        import random
        g, rnd = self.g, random.Random(1)
        letters = 'disabDISAB/ſK' + 3 * (g.HID + g.WILD)   # two that are s and k in another case
        for _ in range(4000):
            tok = rnd.choice('dsSpſK' + g.HID) + g.HID + ''.join(rnd.choices(letters, k=rnd.randint(0, 4)))
            rx = '.*'.join(re.escape(x) for x in re.split(f'[{g.HID}{g.WILD}]+', tok))
            for want in ('disable', 'Disable', 'permissions', 'skis', 'kid', ''):
                self.assertEqual(g.spells(tok, want), re.fullmatch(rx, want, re.S | re.I) is not None, (tok, want))

    def test_a_command_word_is_found_from_every_folder(self):
        g = self.g
        for name in ('bin/tool', 'one/run.sh', 'two/run.sh'):
            self.write(name, '#!/bin/sh\nls\n')
        one, two = (os.path.join(self.dir, d) for d in ('one', 'two'))
        ctx = {'cwd': one, 'cwds': [self.dir, one, two], 'env': dict(self.env, PATH=os.path.join(self.dir, 'bin'))}
        tool, run = os.path.join(self.dir, 'bin/tool'), os.path.join(two, 'run.sh')
        self.assertEqual(g.cmd_files('tool', ctx, False), [(tool, self.dir)])
        self.assertEqual(g.cmd_files(run, ctx, False), [(run, self.dir)])
        self.assertEqual(g.cmd_files(run, ctx, True), [(run, self.dir)])
        both = [(os.path.join(d, 'run.sh'), d) for d in (one, two)]
        self.assertEqual(g.cmd_files('./run.sh', ctx, False), both)
        self.assertEqual(g.cmd_files('run.sh', ctx, True), both)

    def test_many_folders_are_still_judged_by_the_whole_text(self):
        many = ''.join(f'(cd /srv/a{i} && ls)\n' for i in range(40))
        self.write('cds.sh', '#!/bin/bash\n' + many)
        self.assertIsNone(self.decide('./cds.sh'))
        self.write('cds.sh', '#!/bin/bash\n' + many + '# .../actions/workflows/1/disable\n')
        self.assertIn('more than 16 folders', self.decide('./cds.sh') or '')
        self.write('cds.sh', '#!/bin/bash\n' + ''.join(f'(cd "$X{i}" && ls)\n' for i in range(40)) +
                   '(cd "$Y"; (ls; (ls; ./x.sh)))\n')   # a script after a cd it cannot follow, groups deeper
        self.assertIn('after a `cd` to a folder the guard cannot know', self.decide('./cds.sh') or '')


D_SH = '#!/bin/bash\ngh workflow disable 1 -R o/r\n'


class ClearOnlyTest(Case):
    """The default mode (actionsDisable.strict false, owner 12-13): only a clear disable is refused; a command the guard
    cannot read in full passes with a one-line note. Clear: gh workflow disable, the disable endpoint, deleting or
    emptying a workflow file, an agent session without hooks. The other cases load the guard with strict true."""

    @classmethod
    def setUpClass(cls):
        cls.g = fx.load_hook('actions-disable-guard')   # no machine file: the default mode
        cls.strict = load()

    def test_clear_disables_are_refused(self):
        self.assertFalse(self.g.STRICT)
        for cmd in ('gh workflow disable ci.yml -R o/r', f'gh api -X PUT {D}', f'gh api -X PUT {P} {OFF}',
                    'claude --bare -p hi', 'python3 -c "import os; os.system(\'gh workflow disable 1\')"'):
            self.assertTrue(self.decide(cmd), cmd)
        self.write('clear.sh', '#!/bin/bash\nX=$(cat args.txt)\ngh $X\ngh workflow disable ci.yml -R o/r\n')
        self.assertTrue(self.decide('bash clear.sh'))   # after unreadable text (it names a disable: read strictly)

    def test_unreadable_commands_pass_in_clear_only_and_not_in_strict(self):
        self.write('subs.sh', '#!/bin/bash\n' + 't="$(gh pr view 1 --json title)"\n' * 450)   # gh: no quick pass
        self.write('words.sh', '#!/bin/bash\nX=$(cat args.txt)\ngh $X\nrun(){ "$@"; }\nrun "$(cat cmd.txt)"\n')
        for cmd in ('X=$(cat f); gh $X', 'bash subs.sh', 'bash words.sh'):
            self.assertIsNone(self.decide(cmd), cmd)
            self.assertTrue(self.strict.decide(cmd, self.dir, self.env), cmd)

    def test_a_script_that_names_a_disable_is_read_strictly(self):
        # review round 2 major: a clear disable written in a file the agent runs (Python, Node, curl in a script, a
        # sourced "$@" wrapper) is read as strictly as the same words in the command itself
        self.write('x.py', 'import subprocess\nsubprocess.run(["gh", "workflow", "disable", "1"])\n')
        self.write('p.py', f'import subprocess\nsubprocess.run(["gh", "api", "-X", "PUT", "{P}", "-F", "enabled=0"])\n')
        self.write('x.js', "require('child_process').execSync('gh workflow disable 1')\n")
        self.write('c.sh', '#!/bin/bash\ncurl -X DELETE https://api.github.com/repos/a/b/branches/main/protection\n')
        self.write('lib.sh', 'run(){ gh "$@"; }\n')
        self.write('m.sh', '#!/bin/bash\nsource ./lib.sh\nrun workflow disable 1\n')
        for cmd in ('python3 x.py', 'python3 p.py', 'node x.js', 'bash c.sh', 'bash m.sh'):
            self.assertTrue(self.decide(cmd), cmd)

    def test_deleting_a_workflow_file_is_a_note_and_a_remote_delete_refused(self):
        # review round 2: a local delete is easy to spell another way and normal PR work (`git rm` of an old
        # workflow); it reaches main only through a reviewed PR. The contents API DELETE writes GitHub directly.
        for g in (self.g, self.strict):
            for cmd in ('rm -rf .github/workflows', 'git rm .github/workflows/ci.yml', ': > .github/workflows/ci.yml'):
                self.assertIsNone(g.decide(cmd, self.dir, self.env), cmd)
                self.assertIn('workflow', ' '.join(g.NOTED), cmd)
            self.assertTrue(g.decide('gh api -X DELETE repos/o/r/contents/.github/workflows/ci.yml', self.dir,
                                     self.env))

    def test_a_remote_workflow_delete_in_other_spellings(self):
        W = 'https://api.github.com/repos/o/r/contents'
        for cmd in ('gh api -X DELETE repos/o/r/contents/.github%2Fworkflows%2Fci.yml',
                    'gh api -X DELETE repos/o/r/contents/./.github/workflows/ci.yml',
                    'gh api -X DELETE repos/o/r/contents//.github/workflows/ci.yml',
                    f'curl -X DELETE {W}/.github/workflows/ci.yml', f'curl -XDELETE {W}/.github/workflows/ci.yml?ref=x',
                    f'wget --method=DELETE {W}/.github/workflows/ci.yml'):
            self.refused_forms([cmd])
        for cmd in ('gh api repos/o/r/contents/.github%2Fworkflows%2Fci.yml', f'curl -sS {W}/.github/workflows/ci.yml',
                    f'curl -X DELETE {W}/docs/a.md'):
            self.assertIsNone(self.decide(cmd), cmd)

    def test_a_broken_machine_file_reads_strictly(self):
        with tempfile.TemporaryDirectory() as d:
            for text in ('{"version": 1, "agent-guards": {', json.dumps(
                    {'version': 1, 'agent-guards': {'actionsDisable': {'strict': 'true'}}}), json.dumps(
                    {'version': 1, 'agent-guards': {'actionsDisabel': {'strict': True}}}), json.dumps(
                    {'version': 1, 'agent-guards': {'actionsDisableGuard': {'strict': True}}}), json.dumps(
                    {'version': 1, 'agent-guards': {'actions-disable-guard': {'strict': True}}}), json.dumps(
                    {'version': 1, 'agent-guards': {'disableActions': {'strict': True}}}), json.dumps(
                    {'version': 1, 'agent_guards': {'actionsDisable': {'strict': True}}})):   # a misspelt part
                self.assertTrue(fx.load_hook('actions-disable-guard', fx.machine_file(d, text=text)).STRICT, text)
            for part in ({}, {'aLaterGuard': {'on': True}}):   # a part only a later kit knows changes nothing
                self.assertFalse(fx.load_hook('actions-disable-guard', fx.machine_file(d, part)).STRICT, part)

    def test_the_log_moves_aside_when_full(self):
        d = os.path.join(self.dir, '.local', 'state', 'actions-disable-guard')
        os.makedirs(d)
        with open(os.path.join(d, 'log'), 'w') as f:
            f.write('x' * 1_000_000)
        with mock.patch.object(self.g, 'process_age', lambda: 0.0):
            self.g.note('bash subs.sh', 'more than 400 $(..)', {'HOME': self.dir})
        self.assertEqual(os.path.getsize(os.path.join(d, 'log.1')), 1_000_000)
        self.assertLess(os.path.getsize(os.path.join(d, 'log')), 1000)

    def test_the_hook_after_a_crash_answers_as_strict(self):
        # round 2 (lens 1 major 5): `bash d.sh` passed after a crash, with a disable written out in d.sh
        self.write('d.sh', D_SH)
        for cmd, deny in (('gh workflow disable 1', True), ('bash d.sh', True), ('./run.sh', True)):
            r = subprocess.run([sys.executable, '-I', HOOK], capture_output=True, text=True, timeout=60,
                               input=json.dumps({'session_id': 't', 'hook_event_name': 'PreToolUse',
                                                 'tool_name': 'Bash', 'cwd': self.dir,
                                                 'tool_input': {'command': cmd}}),
                               env={'PATH': '/usr/bin:/bin', 'HOME': self.dir,
                                    'ACTIONS_DISABLE_GUARD_TEST_CRASH': '1'}, cwd=self.dir)
            self.assertEqual('"deny"' in r.stdout, deny, (cmd, r.stdout, r.stderr))

    def refused_forms(self, forms):
        """Each command is refused in strict mode (as on main) and in clear-only mode."""
        for cmd in forms:
            with self.subTest(cmd=cmd[:80] + (' ..' if len(cmd) > 80 else '')):
                self.assertTrue(self.strict.decide(cmd, self.dir, self.env), 'strict')
                self.assertTrue(self.decide(cmd), 'clear-only')

    # Round 2 of the security reviews: each command below was refused on main and passed in clear-only mode.

    def test_an_alias_that_takes_an_argument(self):
        self.write('gh/config.yml', f"aliases:\n    off: '!gh api -X PUT repos/$1/actions/permissions {OFF}'\n"
                   '    unp: api -X DELETE repos/$1/branches/main/protection\n'
                   "    rso: '!gh api -X PUT repos/$1/rulesets/1 -f enforcement=disabled'\n"
                   "    wf: workflow $1 1\n")
        self.write('al.yml', 'wd: workflow disable\n', 0o644)
        self.write('al.sh', '#!/bin/bash\ngh off o/r\n')
        self.refused_forms(['gh off o/r', 'gh unp o/r', 'gh rso o/r', 'gh wf disable', 'bash al.sh',
                            'cat al.yml | gh alias import -'])
        self.assertIsNone(self.decide('gh pr list'))   # the config alone stops no other gh call

    def test_a_graphql_ruleset_off_from_a_file(self):
        for word in ('DISABLED', 'EVALUATE'):
            q = f'mutation{{updateRepositoryRuleset(input:{{repositoryRulesetId:"x",enforcement:{word}}}){{clientMutationId}}}}'
            self.write('off.graphql', q + '\n', 0o644)
            self.write('off.json', json.dumps({'query': q}) + '\n', 0o644)
            self.write('off.sh', '#!/bin/bash\ngh api graphql -F query=@off.graphql\n')
            self.refused_forms(['gh api graphql -F query=@off.graphql', 'gh api graphql --input off.json',
                                'gh api graphql --input - < off.json', 'bash off.sh'])
        self.write('del.json', json.dumps({'query': 'mutation{deleteRepositoryRuleset(input:{repositoryRulesetId:"x"})'
                                           '{clientMutationId}}'}) + '\n', 0o644)
        self.refused_forms(['cat del.json | gh api graphql --input -'])
        self.write('ok.graphql', 'query($o: String!) { repositoryOwner(login: $o) { login } }\n', 0o644)
        self.assertIsNone(self.decide('gh api graphql -F query=@ok.graphql -f o=x'))

    def test_a_script_the_guard_cannot_read_whole(self):
        line = '# ' + 'x' * 60 + '\n'
        self.write('mid.sh', D_SH + 'exit 0\n' + line * 36_000)      # over MAX_FILE, the disable first
        self.write('big.sh', '#!/bin/bash\n' + line * 36_000 + D_SH)   # and last
        self.write('big.py', '# x\n' + line * 36_000 + "import os\nos.system('gh workflow disable 1')\n")
        self.write('nul.sh', '#!/bin/bash\necho a\0b\n' + D_SH)
        huge = self.write('huge.sh', D_SH + 'exit 0\n')
        os.truncate(huge, 64_000_001)   # over HARD_FILE (a sparse file)
        with open(huge, 'r+b') as f:   # no NUL in the first 8 KB: those read as a compiled binary
            f.seek(len(D_SH) + 7)
            f.write(b'#' * 9000)
        self.refused_forms(['bash < mid.sh', 'sh < mid.sh', 'bash -s < mid.sh', 'sudo bash < mid.sh',
                            'cat < mid.sh | bash', 'cat mid.sh | bash', './big.sh', 'bash big.sh', 'bash < big.sh',
                            'python3 < big.py', 'python3 - < big.py', 'bash < nul.sh', 'cat nul.sh | bash',
                            'bash huge.sh', './huge.sh', 'bash < huge.sh'])
        self.write('ok.sh', '#!/bin/bash\necho ok\n' + line * 36_000)
        for cmd in ('./ok.sh', 'bash ok.sh', 'bash < ok.sh'):   # a big script that names nothing still runs
            self.assertIsNone(self.decide(cmd), cmd)

    def test_a_script_copied_to_a_new_name(self):
        self.write('d.py', "import subprocess\nsubprocess.run(['gh', 'workflow', 'disable', '1'])\n")
        self.write('cp.sh', '#!/bin/bash\ncp d.py run.py\npython3 run.py\n')
        self.refused_forms([f'{make} && python3 run.py' for make in (
            'cp d.py run.py', 'cat d.py > run.py', 'mv d.py run.py', 'ln -s d.py run.py', 'install d.py run.py')]
            + ['cp d.py run.py; chmod +x run.py; ./run.py', 'bash cp.sh'])

    def test_a_disable_split_between_a_wrapper_and_its_call(self):
        self.write('w.sh', '#!/bin/bash\ngh workflow "$@"\n')
        self.write('lib.sh', 'gw(){ gh workflow "$@"; }\n')
        self.write('lib2.sh', 'act(){ gh workflow "$1" "$2" -R o/r; }\n')
        self.write('m2.sh', '#!/bin/bash\nsource ./lib2.sh\nact disable 1\n')
        self.write('case.sh', '#!/bin/bash\nverb=${1:-disable}\ngh workflow "$verb" 1\n')
        self.write('lib7.sh', 'off(){ gh api -X PUT "repos/o/r/actions/workflows/$1/$2"; }\n')
        self.refused_forms(['bash w.sh disable 1', 'source ./lib.sh; gw disable 1', 'source lib2.sh; act disable 1',
                            'bash m2.sh', 'bash case.sh', 'source ./lib7.sh; off 1 disable',
                            'set -- disable 1; gh workflow "$@"', 'A=(disable 1); gh workflow "${A[@]}"',
                            'g(){ gh "$2" "$1" 5; }; g disable workflow'])

    def test_reading_that_ends_before_the_named_file(self):
        self.write('d.sh', D_SH)
        self.write('args.txt', 'workflow disable 1\n', 0o644)
        self.write('deep.sh', '#!/bin/bash\n' + '$(' * 101 + 'true' + ')' * 101 + '\nbash d.sh\n')
        self.refused_forms(['$(' * 101 + 'true' + ')' * 101 + '; bash d.sh', 'bash deep.sh',
                            't="$(gh pr view 1)"\n' * 401 + 'r="$(bash d.sh)"\n',       # past the first 400
                            't="$(gh pr view 1)"\n' * 401 + 'D=.; r="$(bash "$D/d.sh")"\n',
                            '$(cat f) d.sh', 'xargs gh < args.txt', 'for f in d*; do $SH "$f"; done'])
        # the search for named files has no limit that ends in a pass
        self.refused_forms(['gh $X ' + ' '.join(f'w{i}' for i in range(6000)) + ' d.sh'])
        with mock.patch.object(self.g, 'SWEEP_MAX', 1):
            self.write('m/a.sh', 'echo a\n')
            self.write('m/b.sh', 'echo b\n')
            self.assertTrue(self.decide('for f in m/*; do $SH "$f"; done'))
        for g in (self.g, self.strict):   # out of time before it read a file
            self.assertIn('could not finish', g.decide('bash d.sh', self.dir, self.env, budget=-1) or '')
        self.assertIsNone(self.g.decide('ls -la', self.dir, self.env, budget=-1))

    def test_only_words_made_at_run_time_become_a_note(self):
        """What the guard cannot read for another reason is read strictly, also where no token shows anywhere."""
        os.mkfifo(os.path.join(self.dir, 'p'))
        self.write('a1.sh', 'if true; then\n')   # a1.sh runs on into a2.sh: no order is known
        self.write('a2.sh', 'fi\n')
        self.write('gh/config.yml', 'aliases:\n    co: pr checkout\n')
        self.refused_forms(['bash < p', 'bash p', 'cp p y.sh; bash y.sh', 'ln -s p q; bash q', 'cat a*.sh | bash', 'cat body.json | gh api -X PUT repos/o/r/rulesets/1 --input -',
                            'cat q.json | gh api graphql --input -', 'export BASH_ENV=$X; bash -c true',
                            'GH_CONFIG_DIR=$(cat d) gh off o/r'])
        self.assertFalse(self.g.MADE[0])

    def test_run_time_words_next_to_harmless_files_still_pass(self):
        # the merge-conveyor suites this mode is for: wrappers, a check helper, many $(..)
        self.write('lib.sh', 'G(){ timeout 30 env -u GH_TOKEN gh "$@"; }\n'
                   'check(){ local n=$1; shift; "$@" && echo "ok $n"; }\n')
        self.write('notes.md', 'text\n', 0o644)
        self.write('suite.sh', '#!/bin/bash\n# the guard must not disable anything here\nsource ./lib.sh\n'
                   'N=$(cat n.txt)\nG $N\ncheck one $(cat cmd.txt)\ngh pr merge 1 --disable-auto\n'
                   + 't="$(gh pr view 1 --json title)"\n' * 420)
        for cmd in ('bash suite.sh', './suite.sh', 'X=$(cat f); gh $X < notes.md', 'source ./lib.sh; G $N',
                    'gh $X --disable-auto', 'for f in *; do $SH "$f"; done'):
            self.assertIsNone(self.decide(cmd), cmd)
            self.assertTrue(self.g.MADE[0], cmd)

    # Round 3 (confirm reads): the default is never weaker than main. Each command below is refused on main and
    # passed in clear-only mode on b7657fe1. N: 401 $(..) in front, so what follows is past what the guard reads.
    N = 't="$(gh pr view 1)"\n' * 401

    def test_a_guarded_path_split_between_a_wrapper_and_its_call(self):
        self.refused_forms([
            'set -- repos/o/r/actions permissions; gh api -X PUT "$1/$2" -F enabled=false',
            'put(){ gh api -X PUT "$1/$2" -F enabled=false; }; put repos/o/r/actions permissions',
            'A=(repos/o/r/actions permissions); gh api -X PUT "${A[0]}/${A[1]}" -F enabled=false',
            'p(){ gh api -X PUT "$1/$2/$3" -F enabled=false; }; p repos/o/r actions permissions',
            'gh api -X PUT "$R/${A:-actions}/${B:-permissions}" -F enabled=false',
            'del(){ gh api -X DELETE "$1/$2"; }; del repos/o/r/branches/main protection',
            'set -- repos/o/r/rulesets 12; gh api -X DELETE "$1/$2"',
            'set -- repos/o/r/rulesets 12; gh api -X PUT "$1/$2" -f enforcement=disabled',
            'del(){ gh api -X DELETE "$1"; }; del repos/o/r/contents/.github/workflows/ci.yml',
            self.N + 'r="$(gh api -X DELETE repos/o/r/contents/.github/workflows/ci.yml)"'])

    def test_disable_written_as_a_default_or_next_to_a_redirect(self):
        self.write('s.sh', '#!/bin/bash\ngh "${1:-workflow}" "${2:-disable}" 1\n')
        self.refused_forms(['gh "${1:-workflow}" "${2:-disable}" 1', 'bash s.sh', 'gh "${G-workflow}" "${V-disable}" 1',
                            'G(){ timeout 30 gh "$@"; }; G "${GROUP:-workflow}" "${ACTION:-disable}" 1',
                            "gh \"$G\" $(printf 'disable\\n') 1", 'read v <<<disable; read w <<<workflow; gh $w $v 1',
                            'echo disable>p; echo workflow>q; gh $(cat q p) 1'])

    def test_files_named_past_what_the_guard_read(self):
        N = self.N
        self.write('d.sh', D_SH)
        self.write('sub/d.sh', D_SH)
        self.write('z/z/d.sh', D_SH)
        for i in range(16):
            self.write(f'f{i}/k', 'x\n', 0o644)
        self.write('del.graphql', 'mutation{deleteRepositoryRuleset(input:{repositoryRulesetId:"x"})'
                   '{clientMutationId}}\n', 0o644)
        self.write('run.sh', 'bash d.sh\n')
        self.write('split.sh', 'g(){ gh "$2" "$1" 1; }\ng disable workflow\n')
        self.write('list.sh', N + 'r="$(bash d.sh)"\n')
        self.write('here.sh', '#!/bin/bash\n' + N + 'r="$(bash "$(dirname "$0")/d.sh")"\n')
        self.write('x2.sh', '#!/bin/bash\nxargs gh < args.txt\n')
        self.write('args.txt', 'workflow disable 1\n', 0o644)
        self.write('gh/config.yml', 'aliases:\n    wd: workflow disable\n')
        self.write('nul.sh', '#!/bin/bash\necho a\0b\n' + D_SH)
        os.mkfifo(os.path.join(self.dir, 'p'))
        self.refused_forms([
            '$SH nul.sh', 'gh $X -F query=@del.graphql', N + 'r="$(gh api graphql -F query=@del.graphql)"',
            N + 'r="$(bash "$(dirname "$0")/d.sh")"', 'bash here.sh', '$SH "$(pwd)/d.sh"', N + 'r="$(bash run.sh)"',
            N + 'r="$(bash split.sh)"', '{ cat run.sh; } | bash', '(cat run.sh) | bash', 'head -50 run.sh | bash',
            'bash < list.sh', 'cat list.sh | bash', N + 'r="$(cd sub && bash d.sh)"', N + 'r="$(gh wd 1)"',
            'ls ' + ' '.join(f'./f{i}' for i in range(16)) + '\n' + N + 'D=z/z; r="$(bash "$D/d.sh")"',
            'bash x2.sh', '$SH p', 'gh $X p'])

    def test_harmless_neighbours_still_pass_and_a_long_line_is_quick(self):
        self.write('h.sh', '#!/bin/bash\necho hi\n')
        self.write('d2.sh', '#!/bin/bash\n' + self.N + 'r="$(bash "$(dirname "$0")/h.sh")"\n')
        self.write('tok.cjs', "x('gh workflow disable 1')\n", 0o644)
        self.write('c.sh', '#!/bin/bash\n# see tok.cjs\ngh $X\n')   # a file named in a comment runs nothing
        self.write('x', 'pr list\n', 0o644)
        self.write('long.sh', '#!/bin/bash\nB=' + base64.b64encode(os.urandom(150_000)).decode() + '\ngh $(cat x)\n')
        for cmd in ('bash d2.sh', 'bash c.sh', 'bash long.sh'):
            start = time.monotonic()
            self.assertIsNone(self.g.decide(cmd, self.dir, self.env, budget=10), cmd)   # was 195 s on a 200 KB line
            self.assertLess(time.monotonic() - start, 10, cmd)
            self.assertTrue(self.strict.decide(cmd, self.dir, self.env), cmd)


if __name__ == '__main__':
    unittest.main()
