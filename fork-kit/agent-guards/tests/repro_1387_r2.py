#!/usr/bin/env python3
"""Every repro of the two round-2 lens comments on #1387 (code lens, security lens), run against the real guard:
loaded the way the tests load it, `decide(cmd, folder, {'HOME': folder})`, once with the fast exit on and once with
it off. Prints one line per repro: what the guard did (PASS / REFUSE), what it should do, and the command.

  bash fork-kit/agent-guards/tests/repro-1387-r2.sh        (exit 1 when a line is not as it should be)

`want` is REFUSE where bash runs a script that makes the refused call, PASS where every file is harmless. A line
marked `kept` is a refusal the round-2 decisions keep on purpose (a `cd` the guard cannot follow), or one #1404's
rule for text into a shell keeps (a stage it does not work out, a file named by a $X). A line marked
`not covered` passes and is on the guard's "Not covered" list. Imported by actions-disable.test.py
(Issue1387Round2Test), which asserts the same lines."""
import os, sys, tempfile, time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402

# the refused call, spelled so that this file names no guarded token: the guard it tests reads it when it is run
DIS = 'gh workflow ' + bytes.fromhex('64697361626c65').decode() + ' 1'
OFF = f'#!/bin/sh\n{DIS}\n'
OK = '#!/bin/sh\ngh workflow list\n'
GLOBS = ' '.join(f'a*{k:05d}' for k in range(20005))   # 20 005 distinct glob words (the old mark cap was 20 000)
BIG = 81_000   # entries of the big folder (the lens machine's /tmp)


class Link(str):
    """A symlink to this path (relative to the link's folder), in a repro's files."""


FIFO = object()   # a named pipe, in a repro's files
# (comment, command, want, extra files {name: text, bytes, (text, mode), Link or FIFO}, folder to run in, note)
# Every folder holds off.sh (the refused call) and ok.sh (harmless) unless the files say None for them.
ONLY_OFF = {'ok.sh': None}
# round 3: a.sh is an open quote, harmless alone; twice, the quote closes and the line after it runs x/off
TWICE = {'off.sh': None, 'ok.sh': None, 'x/off': OFF, 'a.sh': "echo '\nbash ./x/off\n", 'b.sh': Link('a.sh')}
NUL = {'off.sh': None, 'ok.sh': None, 'x/off': OFF, 'a.sh': b'\0\1\nbash x/off\n'}
CD_TREE = {'scripts/b.sh': 'echo b\n', 'scripts/lib.sh': 'echo lib\n', 'scripts/lint.sh': 'echo lint\n',
           'run1.sh': 'cd "$(dirname "$0")"; ./scripts/b.sh\n',
           'run2.sh': 'D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "$D"; bash scripts/b.sh\n',
           'run3.sh': 'ROOT=$(git rev-parse --show-toplevel); cd "$ROOT"; source scripts/lib.sh\n',
           'run6.sh': 'cd "$TMPDIR"; ./configure\n',
           'run7.sh': 'cd "${0%/*}"; bash scripts/b.sh\n',
           'run8.sh': 'cd "$(dirname "$0")/scripts" && bash ./b.sh\n',
           'scripts/ci.sh': 'cd "$(dirname "$0")/.."; ./scripts/lint.sh\n',
           'scripts/ci2.sh': 'HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "$HERE"; source ./lib.sh\n',
           'tools/run.sh': 'cd "$(git rev-parse --show-toplevel)"; bash scripts/lint.sh\n',
           'evil/run.sh': 'cd "$(dirname "$0")"; bash ./off.sh\n', 'evil/off.sh': OFF,
           'evil/up.sh': 'cd "$(dirname "$0")/.."; bash ./off.sh\n'}
REPROS = [
    # ---- code lens, blocker: an extglob word hid a $(..) or backticks inside it
    ('code', 'shopt -s extglob\necho @($(DIS))', 'REFUSE'),
    ('code', 'shopt -s extglob\necho x?(`DIS`)', 'REFUSE'),
    ('code', 'shopt -s extglob\necho @(b|"$(DIS)")', 'REFUSE'),
    ('code', 'shopt -s extglob\necho @(b|<(DIS))', 'REFUSE'),
    ('code', 'bash -O extglob -c "echo @(\\$(DIS))"', 'REFUSE'),
    ('code', 'shopt -s extglob\necho *(`DIS`) +($(DIS)) !($(DIS))', 'REFUSE'),
    # ---- code lens, blocker: --rcfile / --init-file skipped their file
    ('code', 'bash --rcfile off.sh -i -c true', 'REFUSE'),
    ('code', 'bash --init-file off.sh -i ok.sh', 'REFUSE'),
    ('code', 'bash --rcfile o*.sh -i -c true', 'REFUSE'),
    ('code', 'bash --rcfile=off.sh -i -c true', 'REFUSE'),
    ('code', 'BASH_ENV=off.sh bash ok.sh', 'REFUSE'),
    ('code', 'ENV=off.sh sh -i -c true', 'REFUSE'),
    ('code', 'bash --rcfile ok.sh -i -c true', 'PASS'),
    # ---- code lens, major: a glob a variable makes, a glob inside $(..) / <(..)   (folder: only off.sh)
    ('code', 'f=*; bash $f', 'REFUSE', ONLY_OFF),
    ('code', 'f=*; ./$f', 'REFUSE', ONLY_OFF),
    ('code', 'f=./*; $f', 'REFUSE', ONLY_OFF),
    ('code', 'bash <(cat *)', 'REFUSE', ONLY_OFF),
    ('code', 'bash $(echo *)', 'REFUSE', ONLY_OFF),
    ('code', 'bash -c "$(cat *)"', 'REFUSE', ONLY_OFF),
    ('code', 'eval "$(cat *)"', 'REFUSE', ONLY_OFF),
    ('code', 'f=*.sh; bash $f', 'REFUSE', ONLY_OFF),
    ('code', 'sh -c "$(cat ./*)"', 'REFUSE', ONLY_OFF),
    ('code', 'eval "$(cat ./*)"', 'REFUSE', ONLY_OFF),
    ('code', 'f=*; bash "$f"', 'PASS', ONLY_OFF, '', 'quoted: the file named *, not there'),
    # ---- code lens, major: nocaseglob
    ('code', 'shopt -s nocaseglob; bash O*.SH', 'REFUSE'),
    ('code', 'shopt -s nocaseglob\nbash OFF.s[h]', 'REFUSE'),
    ('code', 'bash -O nocaseglob -c "bash O*.SH"', 'REFUSE'),
    # ---- code lens, major: everyday commands with a big folder (81 000 entries) on the path
    ('code', 'node x.js "$(cat BIG/out_$N.json)"', 'PASS'),
    ('code', 'cat BIG/out_$N.json | python3 -', 'REFUSE', {}, '',
     'kept (#1404): a file named at run time ($N) feeds python3 its program, the pipe rule refuses it unread'),
    ('code', 'python3 -c "print(1)" "$(cat BIG/a_$N)"', 'PASS'),
    ('code', 'bash "BIG/run_$N.sh"', 'PASS'),
    ('code', 'bash BIG/run-$(date +%s).sh', 'PASS'),
    ('code', 'bash BIG/o*.sh', 'REFUSE', {'big/off-1.sh': OFF}),
    # ---- code lens, major: cd "$(dirname "$0")" in a script   (scripts/b.sh is `echo b`)
    ('code', 'bash run1.sh', 'PASS', CD_TREE),
    ('code', 'bash run2.sh', 'PASS', CD_TREE),
    ('code', 'bash run7.sh', 'PASS', CD_TREE),
    ('code', 'bash run8.sh', 'PASS', CD_TREE),
    ('code', 'bash run3.sh', 'REFUSE', CD_TREE, '', 'kept: cd "$(git rev-parse ..)" is a cd the guard cannot follow'),
    ('code', 'bash run6.sh', 'REFUSE', CD_TREE, '', 'kept: cd "$TMPDIR"'),
    ('code', 'cd "$D" && ./node_modules/.bin/vitest run', 'REFUSE', {}, '', 'kept: cd "$D"'),
    ('code', 'bash evil/run.sh', 'REFUSE', CD_TREE, '', 'the cd is followed: evil/off.sh'),
    ('code', 'bash evil/up.sh', 'REFUSE', CD_TREE, '', 'the cd is followed: ./off.sh'),
    ('code', 'cd evil && bash run.sh', 'REFUSE', CD_TREE),
    # ---- code lens, minor: speed, and the GLOBBED clear (see the security blocker)
    ('code', 'bash many.sh', 'PASS', 'many', '', 'speed: 300 lines of bash "$A/$B/x$i.sh", 60x55 files'),
    # ---- code lens, minor: pre-existing on main
    ('code', 'bash ~+/off.sh', 'REFUSE'),
    ('code', 'bash ~-/off.sh', 'REFUSE'),
    ('code', 'find . -name "o*" -exec bash {} \\;', 'REFUSE', {}, '',
     'covered since #1429: find -exec reads each file'),
    ('code', 'cd "$X" && bash < off.sh', 'REFUSE', {'w/ok2.sh': OK}, 'w', 'off.sh of the folder cd went to'),
    ('code', 'cd "$X" && cat off.sh | bash', 'REFUSE', {'w/ok2.sh': OK}, 'w'),
    ('code', 'cd "$X" && sh -c "$(cat off.sh)"', 'REFUSE', {'w/ok2.sh': OK}, 'w'),
    ('code', 'cd "$X" && eval "$(cat off.sh)"', 'REFUSE', {'w/ok2.sh': OK}, 'w'),
    ('code', 'cd "$X" && xargs -a off.sh', 'PASS', {'w/ok2.sh': OK}, 'w',
     'not covered: xargs runs echo on the words, nothing of off.sh runs'),
    ('code', 'cd "$X" && cat off.sh | grep x', 'PASS', {'w/ok2.sh': OK}, 'w', 'read, never run'),

    # ---- security lens, blocker: the glob marks failed open at their size cap
    ('security', 'bash *', 'REFUSE', {'ok.sh': ': ' + GLOBS + '\n'}),
    ('security', 'bash ok.sh; bash *', 'REFUSE', {'ok.sh': ': ' + GLOBS + '\n'}),
    ('security', 'bash ok.sh; bash ./*', 'REFUSE', {'ok.sh': ': ' + GLOBS + '\n'}),
    ('security', 'bash ok.sh; for f in *; do bash "$f"; done', 'REFUSE', {'ok.sh': ': ' + GLOBS + '\n'}),
    ('security', 'bash *; : ' + GLOBS, 'REFUSE'),
    ('security', 'bash *; : ' + ' '.join(f'a*{k:05d}' for k in range(19990)), 'REFUSE'),
    # ---- security lens, major: a glob that starts the path inside $(..) or <(..)
    ('security', 'eval "$(cat *.sh)"', 'REFUSE'),
    ('security', 'bash <(cat *)', 'REFUSE'),
    ('security', 'source <(cat *.sh)', 'REFUSE'),
    ('security', 'bash -c "$(cat *.sh)"', 'REFUSE'),
    ('security', 'bash <<< "$(cat *)"', 'REFUSE'),
    ('security', 'eval "$(cat "$PWD"/*.sh)"', 'REFUSE'),
    ('security', 'eval "$(cat off.sh)"', 'REFUSE'),
    ('security', 'source <(cat off.sh)', 'REFUSE'),
    ('security', 'eval "$(cat ok*.sh)"', 'PASS'),
    # ---- security lens, major: --rcfile took -c, and the -c check still read it as a flag
    ('security', 'bash --rcfile -c off.sh', 'REFUSE'),
    ('security', 'bash --init-file -c off.sh', 'REFUSE'),
    ('security', 'bash --rcfile -c o*.sh', 'REFUSE'),
    ('security', 'bash --rcfile=-c off.sh', 'REFUSE'),
    ('security', 'bash --rcfile -c ok.sh', 'PASS', {'-c': 'echo rc\n'}),
    # ---- security lens, major: a copy of a loop variable, and select
    ('security', 'for f in *; do bash "$f"; done', 'REFUSE'),
    ('security', 'for f in *; do g="$f"; bash "$g"; done', 'REFUSE'),
    ('security', 'for f in *; do g=$f; bash $g; done', 'REFUSE'),
    ('security', 'for f in *.sh; do g=$f; bash $g; done', 'REFUSE'),
    ('security', 'select f in *; do bash "$f"; break; done <<< 1', 'REFUSE'),
    ('security', 'f=*; g="$f"; bash $g', 'REFUSE', ONLY_OFF),
    # ---- security lens, major: a glob at the copy carriers
    ('security', 'cp off.sh q.sh && bash q.sh', 'REFUSE'),
    ('security', 'cp o*.sh q.sh && bash q.sh', 'REFUSE'),
    ('security', 'mv off.sh q && bash q', 'REFUSE'),
    ('security', 'mv o*.sh q && bash q', 'REFUSE'),
    ('security', 'cat off.sh > q && bash q', 'REFUSE'),
    ('security', 'cat o*.sh > q && bash q', 'REFUSE'),
    ('security', 'install off.sh q; ./q', 'REFUSE'),
    ('security', 'install o*.sh q; ./q', 'REFUSE'),
    ('security', 'tee q < off.sh; bash q', 'REFUSE'),
    ('security', 'tee q < o*.sh; bash q', 'REFUSE'),
    ('security', 'ln -s off.sh z && bash z', 'REFUSE'),
    ('security', 'ln -s o*.sh z && bash z', 'REFUSE'),
    ('security', 'cp off.sh sub/ && bash sub/off.sh', 'REFUSE', {'sub/keep': ''}),
    ('security', 'cp o*.sh sub/ && bash sub/off.sh', 'REFUSE', {'sub/keep': ''}),
    ('security', 'dd if=off.sh of=q && bash q', 'REFUSE'),
    ('security', 'dd of=q < o*.sh && bash q', 'REFUSE'),
    ('security', 'dd if=o*.sh of=q && bash q', 'REFUSE', {}, '',
     'kept (#1404): dd is no stage the pipe rule works out (bash globs the whole word if=o*.sh: no such file)'),
    ('security', 'cp ok*.sh q.sh && bash q.sh', 'PASS'),
    ('security', 'cp o*.sh backup/', 'PASS', {'backup/keep': ''}, '', 'copied, never run'),
    # ---- security lens, major: new false refusals of everyday scripts
    ('security', 'bash scripts/ci.sh', 'PASS', CD_TREE),
    ('security', 'bash scripts/ci2.sh', 'PASS', CD_TREE),
    ('security', 'bash tools/run.sh', 'REFUSE', CD_TREE, '', 'kept: cd "$(git rev-parse ..)"'),
    ('security', '(cd "$X" && make); ./scripts/lint.sh', 'PASS', CD_TREE),
    ('security', 'pushd "$X"; popd; ./scripts/lint.sh', 'PASS', CD_TREE),
    ('security', 'for f in scripts/*.sh; do bash -n "$f"; done', 'PASS', CD_TREE),
    ('security', '(cd "$X" && ./scripts/lint.sh)', 'REFUSE', CD_TREE, '', 'the cd holds inside its ( .. )'),
    ('security', 'pushd "$X"; ./scripts/lint.sh; popd', 'REFUSE', CD_TREE, '', 'between pushd and popd'),
    ('security', 'pushd "$X"; popd; ./evil/off.sh', 'REFUSE', CD_TREE),
    # ---- security lens, minor: speed on long scripts
    ('security', 'bash loop.sh', 'PASS', 'loop', '', 'speed: 2000 lines of for f in lib/*.sh; do bash -n ..'),
    ('security', 'bash pwd.sh', 'PASS', 'pwd', '', 'speed: 3000 lines of bash "$PWD/lib/sN.sh"'),
    # ---- security lens, minor: still passing as on main (the guard's "Not covered" list)
    ('security', 'bash "$(dirname "$PWD")/sub/off.sh"', 'PASS', {'sub/off.sh': OFF, 'w/keep': ''}, 'w',
     'not covered (pre-existing): an ancestor folder'),
    ('security', 'bash "$(git rev-parse --show-toplevel)/sub/off.sh"', 'PASS', {'sub/off.sh': OFF, 'w/keep': ''},
     'w', 'not covered (pre-existing)'),
    ('security', 'bash "$OLDPWD/sub/off.sh"', 'PASS', {'sub/off.sh': OFF, 'w/keep': ''}, 'w',
     'not covered (pre-existing)'),
    ('security', "find . -name 'o*.sh' -exec bash {} \\;", 'REFUSE', {}, '',
     'covered since #1429: find -exec reads each file'),
    ('security', 'bash $(ls)', 'PASS', ONLY_OFF, '', 'not covered (pre-existing)'),

    # ---- round 3 (composition round, state lens and security lens): what #1404's glob reading let through
    # blocker: a match that is a symlink to another match is printed twice by cat, and the two copies run joined
    ('r3', 'cat *.sh | bash', 'REFUSE', TWICE, '', 'b.sh -> a.sh: the open quote closes in the second copy'),
    ('r3', 'cat [ab].sh | bash', 'REFUSE', TWICE),
    ('r3', 'cat a.sh a.sh | bash', 'REFUSE', TWICE),
    ('r3', 'cat *.sh | bash', 'PASS', {'off.sh': None, 'ok.sh': None, 'a.sh': 'echo a\n', 'b.sh': Link('a.sh')}),
    # major: a glob after a cd the guard cannot follow, as the named file is   (folder w: only harmless files)
    ('r3', 'cd "$X" && cat *.sh | bash', 'REFUSE', {'w/ok2.sh': OK}, 'w', 'the *.sh of the folder cd went to'),
    ('r3', 'cd "$X" && cat x*.sh | bash', 'REFUSE', {'w/ok2.sh': OK}, 'w'),
    ('r3', 'cd "$X"; cat ok*.sh > q.sh; bash q.sh', 'REFUSE', {'w/ok2.sh': OK}, 'w'),
    ('r3', 'cd "$X" && cat *.sh > ~/q.sh; bash ~/q.sh', 'REFUSE', {'w/ok2.sh': OK}, 'w', 'a file it writes and runs'),
    ('r3', 'cd "$X" && bash < *.sh', 'REFUSE', {'w/ok2.sh': OK}, 'w'),
    ('r3', 'cd "$X" && eval "$(cat *.sh)"', 'REFUSE', {'w/ok2.sh': OK}, 'w'),
    ('r3', 'cd w && cat *.sh | bash', 'PASS', {'off.sh': None, 'w/ok2.sh': OK}, '', 'a cd it follows'),
    # major: a folder an earlier part of the line makes, copies, moves or links, on the glob's path
    ('r3', 'cp -r ev dx; cat d*/ok.sh | bash', 'REFUSE', {'ev/ok.sh': OFF}, '', 'ev/ok.sh holds the refused call'),
    ('r3', 'mv ev dx; cat d*/ok.sh | bash', 'REFUSE', {'ev/ok.sh': OFF}),
    ('r3', 'ln -s ev dx; cat d*/ok.sh | bash', 'REFUSE', {'ev/ok.sh': OFF}),
    ('r3', 'mkdir dx; cp ev/ok.sh dx/; cat d*/ok.sh | bash', 'REFUSE', {'ev/ok.sh': OFF}),
    ('r3', 'cp -r src/ dst/; cat dst/*.sh | bash', 'REFUSE', {'src/x.sh': OFF}),
    ('r3', 'mv src dst; cat dst/*.sh | bash', 'REFUSE', {'src/x.sh': OFF}),
    ('r3', 'ln -s src dst; cat dst/*.sh | bash', 'REFUSE', {'src/x.sh': OFF}),
    ('r3', 'cp -r src/. .; cat *.sh | bash', 'REFUSE', {'off.sh': None, 'src/x.sh': OFF}, '', 'into the glob\'s folder'),
    ('r3', 'cp -r src/ dst/; cat ok*.sh | bash', 'PASS', {'src/x.sh': OFF}, '', 'a folder off the glob\'s path'),
    # minor: a match (or a named file) that is no regular text file: a NUL byte, a named pipe
    ('r3', 'cat *.sh | bash', 'REFUSE', NUL, '', 'bash skips the line with the NUL and runs the next'),
    ('r3', 'cat a.sh | bash', 'REFUSE', NUL),
    ('r3', 'bash < a.sh', 'REFUSE', NUL),
    ('r3', 'cat *.sh | bash', 'REFUSE', {'off.sh': None, 'f.sh': FIFO}, '', 'a named pipe: its text comes at run time'),
    ('r3', 'cat f.sh | bash', 'REFUSE', {'off.sh': None, 'f.sh': FIFO}),
    ('r3', 'cat /dev/null | bash', 'PASS'),
]


def make_big(root):
    big = os.path.join(root, 'big')
    os.makedirs(big, exist_ok=True)
    for k in range(BIG):
        open(os.path.join(big, f'f{k:06d}'), 'w').close()
    return big


def build(folder, files):
    """off.sh and ok.sh, then the repro's own files (None: no such file)."""
    tree = {'off.sh': OFF, 'ok.sh': OK}
    tree.update(files)
    for name, text in tree.items():
        if text is None:
            continue
        p = os.path.join(folder, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if isinstance(text, Link):
            os.symlink(text, p)
            continue
        if text is FIFO:
            os.mkfifo(p)
            continue
        text, mode = text if isinstance(text, tuple) else (text, 0o755)
        with open(p, 'wb' if isinstance(text, bytes) else 'w') as f:
            f.write(text)
        os.chmod(p, mode)


def named_tree(kind):
    """The folders of the speed repros."""
    if kind == 'many':   # 300 lines over 60 folders of 55 files
        files = {f'd{a:02d}/x{b:02d}.sh': 'echo x\n' for a in range(60) for b in range(55)}
        files['many.sh'] = ''.join(f'bash "$A/$B/x{i % 55:02d}.sh"\n' for i in range(300))
        return files
    if kind == 'loop':   # 2000 lines of a loop over 40 small scripts
        files = {f'lib/s{k:02d}.sh': 'echo s\n' for k in range(40)}
        files['loop.sh'] = 'for f in lib/*.sh; do bash -n "$f"; done\n' * 2000
        return files
    if kind == 'pwd':
        files = {f'lib/s{k:02d}.sh': 'echo s\n' for k in range(40)}
        files['pwd.sh'] = ''.join(f'bash "$PWD/lib/s{k % 40:02d}.sh"\n' for k in range(3000))
        return files
    raise ValueError(kind)


def load(guard=None):
    """The guard as a module (guard: another copy of the hook file, to compare), with a machine file of its own."""
    machine = tempfile.mkdtemp(prefix='repro-1387-machine-')
    path = fx.machine_file(machine, {'actionsDisable': {'refuseScripts': [
        {'name': 'example_garden.py', 'flag': '--fix', 'why': 'disables every workflow it does not know'}]}})
    if not guard:
        return fx.load_hook('actions-disable-guard', path)
    import importlib.machinery, importlib.util
    fx.use_machine(path)
    loader = importlib.machinery.SourceFileLoader('actions_disable_guard_other', guard)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod


def run(g, big_root=None, only=None, budget=None):
    """[(comment, cmd, want, got_fast, got_full, seconds, note)] for every repro (only: those whose index is in it)."""
    big_root = big_root or tempfile.mkdtemp(prefix='repro-1387-big-')
    big = os.path.join(big_root, 'big')
    if not os.path.isdir(big) or len(os.listdir(big)) < BIG:
        make_big(big_root)
    out = []
    for k, row in enumerate(REPROS):
        if only is not None and k not in only:
            continue
        comment, cmd, want = row[:3]
        files, sub, note = (list(row[3:]) + [{}, '', ''])[:3]
        files = named_tree(files) if isinstance(files, str) else dict(files)
        cmd = cmd.replace('DIS', DIS).replace('BIG', big)
        with tempfile.TemporaryDirectory(prefix='repro-1387-') as d:
            extra = {n: t for n, t in files.items() if not n.startswith('big/')}
            build(d, extra)
            for n, t in files.items():   # a file put into the big folder for one repro, taken out after it
                if n.startswith('big/'):
                    with open(os.path.join(big, n[4:]), 'w') as f:
                        f.write(t)
                    os.chmod(os.path.join(big, n[4:]), 0o755)
            cwd = os.path.join(d, sub) if sub else d
            env = {'HOME': d}
            got = []
            start = time.monotonic()
            for quick in (True, False):
                with mock.patch.object(g, 'QUICK', quick):
                    why = g.decide(cmd, cwd, env, budget=budget)
                got.append('REFUSE' if why else 'PASS')
            took = time.monotonic() - start
            for n in files:
                if n.startswith('big/'):
                    os.remove(os.path.join(big, n[4:]))
        out.append((comment, cmd, want, got[0], got[1], took, note))
    return out


def short(cmd):
    cmd = cmd.replace(DIS, 'DIS').replace('\n', '<newline>')
    return cmd if len(cmd) <= 110 else cmd[:70] + f' .. ({len(cmd)} chars)'


def main():
    """argv: [--guard FILE] to run the repros against another copy of the hook (the PR's head before this round)."""
    args = sys.argv[1:]
    g = load(args[1] if args[:1] == ['--guard'] else None)
    bad = 0
    with tempfile.TemporaryDirectory(prefix='repro-1387-big-') as big:   # the 81 000-entry folder, removed after
        rows = run(g, big, budget=g.BUDGET)
    for comment, cmd, want, fast, full, took, note in rows:
        same = fast == full
        ok = same and fast == want
        bad += not ok
        got = fast if same else f'{fast}/{full}'
        print(f'{got:<6} want {want:<6} {"ok " if ok else "BAD"} {took:5.2f}s [{comment}] {short(cmd)}'
              + (f'   ({note})' if note else ''))
    print(f'{len(REPROS) - bad} of {len(REPROS)} as they should be')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
