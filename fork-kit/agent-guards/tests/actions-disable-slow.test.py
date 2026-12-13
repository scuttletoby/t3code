#!/usr/bin/env python3
"""The slow tests of fork-kit/agent-guards/bin/actions-disable-guard, in a file of their own: the sweep of every
string of the guards' tests and the long deploy scripts. In actions-disable.test.py they made that one file the
longest of all Fork tests (331 s on CI, its shard 100 s longer than any other); here the runner starts them in a
slot of their own, beside the rest. The cases, helpers and files are actions-disable.test.py's (loaded as a module).

  node .github/scripts/fork-ci-tests.cjs fork-kit/agent-guards/

(a test runner handed the folder, not `python3 this-file` from an agent's shell: the guard reads the script files an
agent runs, and this one is full of the patterns it refuses.)"""
import ast, importlib.machinery, json, os, re, subprocess, sys, types, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def suite(name):
    """A test file of this folder as a module (its test classes are used by attribute, never by name, so this file
    does not run them a second time)."""
    mod = name.replace('-', '_').replace('.', '_')
    loader = importlib.machinery.SourceFileLoader(mod, os.path.join(HERE, name))
    m = types.ModuleType(mod)
    m.__file__ = loader.path
    loader.exec_module(m)
    return m


AD = suite('actions-disable.test.py')
Case, HOOK = AD.Case, AD.HOOK


class WrappedStringsTest(Case):
    """A lens finding of PR 1041 round 2 (Pr1041Round2Test in actions-disable.test.py has the others)."""
    # what the test had as a method of Pr1041Round2Test (its files() reads T through the classes it builds on)
    R2 = AD.Pr1041Round2Test
    refused, passes, T, pipe, event, files = R2.refused, R2.passes, R2.T, R2.pipe, R2.event, R2.files

    def test_no_command_of_the_tests_crashes_in_a_group_redirect_or_substitution(self):
        """Every string of the guard's tests (actions-disable.test.py, this file, capacity-pipe.test.py), wrapped as
        the lens did (a group fed a file, a `$(< f 2>/dev/null)` in front, a { } group fed a file, a subshell, eval,
        bash -c), decides without an exception."""
        env = self.files()
        here = os.path.dirname(os.path.abspath(__file__))
        seen = {}
        for name in ('actions-disable.test.py', 'actions-disable-slow.test.py', 'capacity-pipe.test.py'):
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


if __name__ == '__main__':
    unittest.main()
