"""start-desk.ps1, without Windows: its in-distro part run on a fake root (twice) and read by the real WSL2 walls,
and the rules a script for Windows PowerShell 5.1 must keep. With pwsh on PATH, it is also parsed.

  python3 -I -B fork-kit/desk/tests/windows.test.py
"""
import importlib.machinery, importlib.util, os, re, shutil, subprocess, sys, tempfile, time, unittest, unittest.mock

sys.dont_write_bytecode = True   # the CI runner has no -B: a __pycache__ in the walls folder fails install.test.py

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(KIT))
PS1 = os.path.join(KIT, 'windows', 'start-desk.ps1')
WSL2 = os.path.join(REPO, '.github', 'scripts', 'fork-fleet-walls', 'wsl2')


def slurp(path):
    with open(path) as f:
        return f.read()


def put(path, s):
    with open(path, 'w') as f:
        f.write(s)


def text():
    with open(PS1, 'rb') as f:
        return f.read()


def prepare(name='Prepare'):
    m = re.search(r"\$" + name + r" = @'\r?\n(.*?)\r?\n'@", text().decode('ascii'), re.S)
    return m.group(1)


def wslconfig_part():
    src = text().decode('ascii')
    return src[src.index('# --- wslconfig ---'):src.index('# --- end wslconfig ---')]


def wsl_reads(text):
    """WSL's own .wslconfig parser, ported statement by statement to be the tests' oracle: ParseConfigFile in parse
    mode (microsoft/WSL src/shared/configfile/configfile.cpp at db6dc6cb, lines 239-825), with the
    CFG_SKIP_INVALID_LINES that src/windows/common/WslCoreConfig.cpp:150 passes. It returns the (key, value) pairs it
    hands SetConfig, in order; ConfigKey::Parse (configfile.cpp:187) keeps the first one of each key. WSL opens the
    file as text (WslCoreConfig.cpp:136, rt,ccs=UTF-8), so CR LF reads as LF and a lone CR stays."""
    s = text.replace('\r\n', '\n')
    st = {'pos': 0, 'eof': False}

    def getc():   # fgetwc; None is WEOF
        if st['pos'] < len(s):
            st['pos'] += 1
            return s[st['pos'] - 1]
        st['eof'] = True
        return None

    def hspace(c):
        return c == ' ' or c == '\t'

    def alpha(c):   # isalpha/isalnum in the C locale: ASCII only
        return c is not None and c.isascii() and c.isalpha()

    def alnum(c):
        return c is not None and c.isascii() and c.isalnum()

    def cstr(x):   # SetConfig gets key.c_str(): a NUL ends it
        return x.split('\0')[0]

    calls, ch, section_length, key, label = [], 0, 0, '', 'NewLine'
    while True:
        if label == 'NewLine':
            while True:
                if ch == '#':   # skip a pending comment
                    while True:
                        ch = getc()
                        if ch == '\r':
                            ch = getc()
                        if ch == '\n' or ch is None:
                            break
                if st['eof']:
                    return calls
                ch = getc()
                while hspace(ch):
                    ch = getc()
                if ch is None or ch == '\n' or ch == '#':
                    continue
                if ch == '\r':
                    if getc() not in ('\n', None):
                        st['pos'] -= 1   # ungetwc
                    continue
                label = 'ParseSection' if ch == '[' else 'ParseKeyValue' if alpha(ch) else 'InvalidLine'
                break
        elif label == 'ParseSection':
            ch = getc()
            if not alpha(ch):
                label = 'InvalidLine'
                continue
            key = ''
            while True:
                key += ch
                ch = getc()
                if not alnum(ch):
                    break
            if ch != ']':
                label = 'InvalidLine'
                continue
            ch = getc()
            while hspace(ch):
                ch = getc()
            if not (ch is None or ch in ('\n', '\r', '#')):
                label = 'InvalidLine'
                continue
            section_length = len(key)
            label = 'NewLine'
        elif label == 'ParseKeyValue':
            key = (key + '\0' * section_length)[:section_length] + ('.' if section_length else '')   # key.resize
            while True:
                key += ch
                ch = getc()
                if not alnum(ch):
                    break
            while hspace(ch):
                ch = getc()
            if ch != '=':
                label = 'InvalidLine'
                continue
            ch = getc()
            while hspace(ch):
                ch = getc()
            value, trimmed, in_quote, invalid = [], 0, False, False
            while ch is not None and ch != '\n' and ch != '\r':
                if ch == '"':
                    in_quote = not in_quote
                elif ch == '\\':
                    ch2 = getc()
                    if ch2 in ('\\', '"'):
                        value.append(ch2)
                    elif ch2 in ('b', 'n', 't'):
                        value.append({'b': '\b', 'n': '\n', 't': '\t'}[ch2])
                    elif ch2 != '\n':   # '\n': the line goes on
                        invalid = True
                        break
                elif ch == '#' and not in_quote:
                    break
                else:
                    value.append(ch)
                if not hspace(ch):
                    trimmed = len(value)
                ch = getc()
            if invalid or in_quote:
                label = 'InvalidLine'
                continue
            calls.append((cstr(key), cstr(''.join(value[:trimmed]))))
            label = 'NewLine'
        else:   # InvalidLine
            while ch is not None and ch != '\n':
                ch = getc()
            label = 'NewLine'


# The names WSL reads each key the desk manages under (WslCoreConfig.cpp:116-117: the old [experimental] names are
# the same key, so whichever comes first in the file is the one used).
WSL_NAMES = {'memory': ('wsl2.memory',), 'swap': ('wsl2.swap',), 'guiapplications': ('wsl2.guiapplications',),
             'networkingmode': ('wsl2.networkingmode', 'experimental.networkingmode'),
             'dnstunneling': ('wsl2.dnstunneling', 'experimental.dnstunneling')}


def wsl_value(calls, name):
    """The value WSL uses for one key: the first line of it, even one whose value WSL then rejects. None: not set."""
    for k, v in calls:
        if k.lower() in WSL_NAMES[name.lower()]:
            return v
    return None


def wsl_others(calls):
    """What WSL reads besides the keys the desk manages: these must be the same before and after a merge."""
    managed = {n for names in WSL_NAMES.values() for n in names}
    return [(k.lower(), v) for k, v in calls if k.lower() not in managed]


def wsl_same(value, want):
    """Whether WSL reads value as want: a size exactly (ParseMemorySize: case matters), a word in any ASCII case."""
    return value == want or (want.isalpha() and value is not None and value.isascii() and value.lower() == want)


def walls(root):
    os.environ['FORK_FLEET_WALLS_ROOT'] = root
    try:
        loader = importlib.machinery.SourceFileLoader('wsl2_walls', WSL2)
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader('wsl2_walls', loader))
        loader.exec_module(mod)
        return mod
    finally:
        del os.environ['FORK_FLEET_WALLS_ROOT']


class Walls(unittest.TestCase):
    def test_reading_the_walls_file_leaves_nothing_beside_it(self):
        """The walls folder is a list of files to install.test.py and desk-install: a __pycache__ that walls() left in
        the checkout failed install.test.py whenever this file ran before it."""
        tmp = tempfile.mkdtemp(prefix='desk-windows-test-')
        self.addCleanup(shutil.rmtree, tmp, True)
        shutil.copy(WSL2, tmp)
        with unittest.mock.patch.dict(globals(), WSL2=os.path.join(tmp, 'wsl2')):
            walls(tmp)
        self.assertEqual(os.listdir(tmp), ['wsl2'])


class Prepare(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix='desk-windows-test-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        os.makedirs(self.root + '/etc')
        os.makedirs(self.root + '/proc/sys/fs/binfmt_misc')
        put(self.root + '/proc/sys/fs/binfmt_misc/status', 'enabled\n')

    def run_prepare(self):
        # as InDistro sends it: LF only, then '# end' and the CR LF Windows PowerShell adds
        r = subprocess.run(['bash', '-s'], input=prepare() + '\n# end\r\n', text=True, capture_output=True,
                           env={'PATH': '/usr/bin:/bin', 'ROOT': self.root})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_the_wsl2_walls_pass_after_it_and_a_second_run_changes_nothing(self):
        # as WSL leaves a new distro: interop on, resolv.conf a link into /mnt/wsl
        put(self.root + '/etc/wsl.conf', '[boot]\nsystemd=true\n[user]\ndefault=someone\n')
        os.symlink('/mnt/wsl/resolv.conf', self.root + '/etc/resolv.conf')
        w = walls(self.root)
        self.assertIsNotNone(w.interop_wall())
        self.assertIsNotNone(w.resolv_wall())
        out = self.run_prepare()
        self.assertIn('changed: /etc/wsl.conf', out)
        self.assertEqual(slurp(self.root + '/etc/resolv.conf'), 'nameserver 10.255.255.254\n')
        backups = [n for n in os.listdir(self.root + '/etc') if n.startswith('wsl.conf.bak-')]
        self.assertEqual(len(backups), 1)
        w = walls(self.root)
        for wall in (w.interop_wall, w.path_wall, w.resolv_wall):
            self.assertIsNone(wall(), wall.__name__)
        self.assertEqual(w.wsl_conf('boot', 'systemd'), 'true')
        self.assertEqual(w.wsl_conf('automount', 'enabled'), 'false')
        before = self.etc()
        self.assertEqual(self.run_prepare(), '')
        self.assertEqual(self.etc(), before)

    def etc(self):
        out = {}
        for dirpath, _, files in os.walk(self.root + '/etc'):
            for n in files:
                full = os.path.join(dirpath, n)
                out[full] = os.readlink(full) if os.path.islink(full) else slurp(full)
        return out

    def test_check_only_says_whether_wsl_conf_changes_and_writes_nothing(self):
        def check_only():
            r = subprocess.run(['bash', '-s'], input='CHECK_ONLY=1\n' + prepare() + '\n# end\r\n', text=True,
                               capture_output=True, env={'PATH': '/usr/bin:/bin', 'ROOT': self.root})
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout
        before = self.etc()
        self.assertEqual(check_only(), 'differs: /etc/wsl.conf\n')
        self.assertEqual(self.etc(), before)
        self.assertFalse(os.path.exists(self.root + '/etc/binfmt.d'))
        self.run_prepare()
        self.assertEqual(check_only(), '')

    def test_an_empty_distro(self):
        self.assertIn('changed: /etc/resolv.conf', self.run_prepare())
        self.assertFalse([n for n in os.listdir(self.root + '/etc') if '.bak-' in n])
        self.assertIsNone(walls(self.root).interop_wall())

    def live(self, env=None):
        # a wslinfo that answers nat first on PATH: inside a WSL with mirrored networking the real one would answer
        fake = os.path.join(self.root, 'nat-bin')
        if not os.path.exists(fake):
            os.makedirs(fake)
            put(fake + '/wslinfo', '#!/bin/sh\necho nat\n')
            os.chmod(fake + '/wslinfo', 0o755)
        r = subprocess.run(['bash', '-s'], input=prepare('Live') + '\n# end\r\n', text=True, capture_output=True,
                           env={'PATH': fake + ':/usr/bin:/bin', 'ROOT': self.root, **(env or {})})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def started(self, at):
        """PID 1 started at `at` (seconds since the epoch): /proc/stat's btime plus field 22 of /proc/1/stat."""
        os.makedirs(self.root + '/proc/1', exist_ok=True)
        tick, boot = os.sysconf('SC_CLK_TCK'), int(at) - 500
        put(self.root + '/proc/stat', f'cpu  1 2 3 4\nbtime {boot}\nprocesses 9\n')
        fields = ['1', '(sys temd)', 'S'] + ['0'] * 49   # a name with a space: the fields count from its ')'
        fields[21] = str(500 * tick)
        put(self.root + '/proc/1/stat', ' '.join(fields) + '\n')

    def test_the_restart_decision_reads_the_live_state(self):
        # a run stopped after it wrote wsl.conf, before its `wsl --shutdown`: the next run changes nothing, but the
        # running distro still has the old settings, so it restarts
        os.makedirs(self.root + '/proc/1')
        put(self.root + '/proc/1/comm', 'systemd\n')
        put(self.root + '/proc/meminfo', 'MemTotal:        8000000 kB\n')
        self.run_prepare()
        past = time.time() - 3600
        self.started(past)
        self.assertIn('restart: /etc/wsl.conf is newer than the running distro', self.live())
        os.utime(self.root + '/etc/wsl.conf', (past - 60, past - 60))
        self.assertEqual(self.live({'WANT_KB': '8388608'}), '')
        put(self.root + '/proc/sys/fs/binfmt_misc/WSLInterop', 'enabled\n')
        put(self.root + '/proc/1/comm', 'init\n')
        out = self.live({'WANT_KB': '4194304'})
        for why in ('PID 1 is not systemd', 'WSL interop is live (WSLInterop)', 'above the cap'):
            self.assertIn(why, out)
        os.unlink(self.root + '/proc/sys/fs/binfmt_misc/WSLInterop')
        put(self.root + '/proc/1/comm', 'systemd\n')
        fake = os.path.join(self.root, 'bin')
        os.makedirs(fake)
        put(fake + '/wslinfo', '#!/bin/sh\necho mirrored\n')
        os.chmod(fake + '/wslinfo', 0o755)
        self.assertIn('the networking mode is mirrored, not nat', self.live({'PATH': fake + ':/usr/bin:/bin'}))

    def test_the_start_of_pid_1_is_read_from_proc_stat_not_the_mtime_of_proc_1(self):
        os.makedirs(self.root + '/proc/1')
        put(self.root + '/proc/1/comm', 'systemd\n')
        self.run_prepare()
        now = time.time()
        os.utime(self.root + '/etc/wsl.conf', (now - 600, now - 600))
        self.started(now - 300)                    # PID 1 started after the write ...
        os.utime(self.root + '/proc/1', (now - 3600, now - 3600))   # ... whatever the mtime of /proc/1 says
        self.assertEqual(self.live(), '')
        self.started(now - 900)                    # PID 1 older than the write: it still runs the old settings
        os.utime(self.root + '/proc/1', (now, now))
        self.assertIn('restart: /etc/wsl.conf is newer than the running distro', self.live())
        os.unlink(self.root + '/proc/stat')        # unreadable: restart, never a guess
        self.assertIn('restart: the start time of PID 1 cannot be read', self.live())

    def test_a_mounted_windows_drive_restarts(self):
        os.makedirs(self.root + '/proc/1')
        put(self.root + '/proc/1/comm', 'systemd\n')
        self.started(time.time())
        put(self.root + '/proc/mounts', 'none /usr/lib/wsl/drivers 9p ro 0 0\n/dev/sdc / ext4 rw 0 0\n')
        self.assertEqual(self.live(), '')   # WSL's own driver share is not a Windows drive
        put(self.root + '/proc/mounts', 'C:\\134 /mnt/c 9p rw 0 0\n')
        self.assertIn('restart: Windows drives are mounted under /mnt', self.live())

    def test_a_resolv_conf_of_its_own_is_kept(self):
        put(self.root + '/etc/resolv.conf', 'nameserver 192.0.2.1\n')
        self.run_prepare()
        self.assertEqual(slurp(self.root + '/etc/resolv.conf'), 'nameserver 192.0.2.1\n')


class Script(unittest.TestCase):
    def test_windows_powershell_reads_it(self):
        raw = text()
        self.assertTrue(raw.isascii(), 'Windows PowerShell 5.1 reads a file without a BOM as ANSI: ASCII only')
        self.assertNotIn(b'\t', raw)
        src = raw.decode('ascii')
        for a, b in (('{', '}'), ('(', ')'), ('[', ']')):
            self.assertEqual(src.count(a), src.count(b), a)
        if shutil.which('pwsh'):
            # the path inside the command: words after -Command join the command, they never reach $args
            path = PS1.replace("'", "''")
            r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-Command',
                                f"$e=$null; [System.Management.Automation.Language.Parser]::ParseFile('{path}', "
                                "[ref]$null, [ref]$e) | Out-Null; if ($e) { $e | Out-String; exit 1 }"],
                               capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_it_asks_before_it_changes_anything(self):
        src = text().decode('ascii')
        body = src[src.index('try {'):]
        first_change = min(body.index(x) for x in ('wsl.exe --install', 'Merge-WslConfig $WslConfig',
                                                   'Unregister-ScheduledTask', 'InDistro', 'Register-ScheduledTask',
                                                   'wsl.exe --shutdown'))
        self.assertIn("Read-Host", body[:first_change])

    def test_a_distro_it_did_not_make_is_named_and_must_be_typed(self):
        src = text().decode('ascii')
        body = src[src.index('try {'):]
        ask = body.index("if ($have -and -not $ours) {\n    Write-Host")
        self.assertLess(ask, body.index('wsl.exe --install'))
        self.assertIn("-cne $Distro", body[ask:ask + 800])
        self.assertIn('/etc/wsl.conf is REPLACED', body[ask:ask + 800])
        self.assertIn('/etc/fork-kit/desk-distro', prepare())   # the mark of a distro it made or took over

    def test_wsl1_is_refused_before_anything_changes_and_a_new_distro_is_wsl2(self):
        src = text().decode('ascii')
        body = src[src.index('try {'):]
        install = [x for x in body.splitlines() if 'wsl.exe --install' in x]
        self.assertEqual(len(install), 1)
        self.assertIn('--version 2', install[0])
        refuse = body.index('if ($have -and $version -ne 2) { throw')
        for later in ("Read-Host 'Type yes", 'Merge-WslConfig $WslConfig', 'wsl.exe --shutdown', 'Mark $Made',
                      "InDistro \"the distro's settings\""):
            self.assertLess(refuse, body.index(later), later)
        self.assertLess(body.index('wsl.exe --install'), body.index('if ($version -ne 2) { throw'))
        self.assertLess(body.index('if ($version -ne 2) { throw'), body.index('wsl.exe --shutdown'))
        self.assertIn('WslVersion @(wsl.exe -l -v) $Distro', body)
        self.assertNotIn('wsl.exe -l -q', body)

    def test_inputs_are_checked_before_the_question(self):
        src = text().decode('ascii')
        body = src[src.index('if (-not $MachineFile)'):]
        ask = min(body.index("Read-Host 'Type yes"), body.index('Read-Host "Type the distro'))
        self.assertLess(body.index('Test-Path -LiteralPath $MachineFile -PathType Leaf'), ask)
        self.assertLess(body.index('Test-Path -LiteralPath $FleetConfig -PathType Leaf'), ask)
        self.assertIn("-cmatch '^[0-9a-f]{40}$'", src.split('try {')[0])   # an uppercase -Sha is refused too

    def test_a_stopped_run_keeps_its_marks(self):
        src = text().decode('ascii')
        body = src[src.index('try {'):]
        self.assertLess(body.index('Mark $Made'), body.index('wsl.exe --install'))
        self.assertIn('Merge-WslConfig $WslConfig $want { Mark $Owed }', body)
        self.assertIn('& $before', wslconfig_part())
        self.assertLess(wslconfig_part().index('& $before'), wslconfig_part().index('WriteAllText("$path.new"'))
        shutdown = body.index('Run \'wsl --shutdown\'')
        self.assertLess(body.index('if (Test-Path -LiteralPath $Owed)'), shutdown)
        self.assertGreater(body.index('Remove-Item -LiteralPath $Owed -ErrorAction'), shutdown)
        self.assertIn('wsl --unregister $Distro (removes it and all in it)', body)
        uninstall = body[body.index('if ($Uninstall)'):]
        self.assertLess(uninstall.index('Stop-ScheduledTask'), uninstall.index('Unregister-ScheduledTask'))
        self.assertIn('.wslconfig as it was before the first run', uninstall)

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh is not installed')
    def test_wsl_version_is_read_from_the_list(self):
        d = tempfile.mkdtemp(prefix='desk-wslversion-test-')
        self.addCleanup(shutil.rmtree, d, True)
        script = os.path.join(d, 'v.ps1')
        with open(script, 'w', encoding='ascii') as f:
            f.write(wslconfig_part() + '\n$l = @("  NAME      STATE    VERSION", "* Ubuntu    Running  2", '
                    '"  fork-desk Stopped  1")\n"$(WslVersion $l fork-desk) $(WslVersion $l Ubuntu) '
                    '$(WslVersion $l none)"\n')
        r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File', script], capture_output=True,
                           text=True, timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.strip(), '1 2 0')

    def test_old_experimental_networking_keys_are_removed_named_and_checked(self):
        part = wslconfig_part()
        self.assertIn("$Experimental = @('networkingMode', 'dnsTunneling')", part)
        merge = part[part.index('function MergeLines'):part.index('function WslVersion')]
        self.assertIn("foreach ($k in $Experimental) { $old[$k.ToLowerInvariant()] = 1 }", merge)
        self.assertIn("elseif ($e.Sec -ceq 'experimental' -and $old.ContainsKey($lk)) {", merge)
        self.assertIn(': removed (the [wsl2] one is used)"); Drop $e.First $e.Last }', merge)
        src = text().decode('ascii')
        body = src[src.index('try {'):]
        ask = min(body.index("Read-Host 'Type yes"), body.index('Read-Host "Type the distro'))
        self.assertLess(body.index('$changes = @(Changes (Read-WslConfig $WslConfig) $want)'), ask)
        check = body[body.index("Head 'check'"):]
        self.assertIn("SectionKeys (Read-WslConfig $WslConfig) 'experimental'", check)
        self.assertIn('FAIL  wslconfig  [experimental] $k=', check)
        self.assertIn('if (SameValue $cfg[$k] $want[$k]) { "PASS  wslconfig', check)   # as WSL compares (#387)

    def test_the_question_and_the_merge_decide_the_same_way(self):
        """lens d8min r3 N2: the question compared trimmed values, the merge whole text, so "no change" could be shown
        while the file was rewritten. Both now come from MergeLines: the file is written only when it has a note."""
        part = wslconfig_part()
        self.assertIn('function Changes([string[]]$lines, $want) { (MergeLines $lines $want).Notes }', part)
        merge = part[part.index('function Merge-WslConfig'):part.index('function WslVersion')]
        self.assertIn('$merged = MergeLines (Read-WslConfig $path) $want', merge)
        self.assertIn('if ($merged.Notes.Count -eq 0) { return $false }', merge)
        self.assertNotIn('-join', merge)   # no second, text-wide test

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh is not installed')
    def test_no_change_means_the_file_is_left_alone(self):
        d = tempfile.mkdtemp(prefix='desk-wslconfig-test-')
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, '.wslconfig')
        for old, notes in (('[wsl2]\nmemory = 9GB\nNetworkingMode=NAT\n', []),
                           ('[wsl2]\nmemory=9GB\nnetworkingMode=nat\nmemory=12GB\n',
                            ['[wsl2] memory=12GB: a repeated line, removed']),
                           # WSL trims space and tab only: a key after a non-breaking space or a form feed is not
                           # networkingMode to WSL, so it is not removed (and the check does not FAIL on it either)
                           ('[wsl2]\nmemory=9GB\nnetworkingMode=nat\n[experimental]\n networkingMode=mirrored\n'
                            '\fdnsTunneling=true\n', [])):
            with self.subTest(old):
                with open(path, 'w', encoding='utf-8', newline='\n') as f:
                    f.write(old)
                script = os.path.join(d, 'merge.ps1')
                with open(script, 'w', encoding='ascii') as f:
                    f.write(wslconfig_part() + '\n$want = [ordered]@{ memory = "9GB"; networkingMode = "nat" }\n'
                            '"notes=$(@(Changes (Read-WslConfig $args[0]) $want) -join \'|\')"\n'
                            '"changed=$(Merge-WslConfig $args[0] $want)"\n')
                r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File', script, path],
                                   capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(f'changed={bool(notes)}', r.stdout)
                for n in notes:
                    self.assertIn(n, r.stdout)
                if not notes:
                    self.assertIn('notes=\n', r.stdout)
                    self.assertEqual(slurp(path), old)
                for n in os.listdir(d):
                    if n.startswith('.wslconfig.bak-'):
                        os.unlink(os.path.join(d, n))

    def test_the_owed_mark_goes_before_wsl_conf_changes(self):
        """lens d8min r3 N1: the start of PID 1 is read from the VM's clock, which skips the PC's sleep, so a run
        stopped after writing wsl.conf could look restarted. The owed mark now goes first when wsl.conf will change."""
        src = text().decode('ascii')
        body = src[src.index("Head \"the distro's own settings\""):]
        self.assertLess(body.index('if (InDistro \'reading /etc/wsl.conf\' ("CHECK_ONLY=1`n" + $Prepare)) { Mark $Owed }'),
                        body.index("$changed = InDistro \"the distro's settings\" $Prepare"))

    def test_it_waits_for_dns_after_the_shutdown_and_fails_closed(self):
        """11-30: right after a `wsl --shutdown` the VM's DNS is not up and apt-get update failed. The run waits for
        an IPv4 answer for apt's own host before the packages, and stops (nothing installed) when none comes."""
        src = text().decode('ascii')
        at = src.index("InDistro 'waiting for DNS in the distro' (\"DESK='$Distro'`n\" + $Dns)")
        self.assertLess(src.index("Run 'wsl --shutdown'"), at)
        self.assertLess(at, src.index("InDistro 'the packages the fleet needs' $Packages"))
        root = os.path.realpath(tempfile.mkdtemp(prefix='desk-dns-test-'))
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(root + '/etc/apt/sources.list.d')
        os.makedirs(root + '/bin')
        put(root + '/etc/apt/sources.list.d/ubuntu.sources',
            '# URIs: http://not-this.test/\nTypes: deb\nURIs: http://archive.example.test/ubuntu/\nSuites: noble\n')
        put(root + '/bin/getent', '#!/bin/sh\nn=$(($(cat "$ROOT/count" 2>/dev/null || echo 0) + 1)); echo $n > "$ROOT/count"\n'
            'echo "$*" >> "$ROOT/asked"\n[ "$n" -ge "$ANSWER_AT" ] && echo "192.0.2.1 STREAM $2"\n')
        os.chmod(root + '/bin/getent', 0o755)
        for answer_at, code in ((2, 0), (99, 3)):   # DNS up at the second try; never up
            with self.subTest(answer_at=answer_at):
                for f in ('count', 'asked'):
                    if os.path.exists(f'{root}/{f}'):
                        os.remove(f'{root}/{f}')
                r = subprocess.run(['bash', '-s'], input="DESK='fork-desk'\n" + prepare('Dns') + '\n# end\r\n',
                                   text=True, capture_output=True, timeout=60,
                                   env={'PATH': root + '/bin:/usr/bin:/bin', 'ROOT': root, 'DNS_WAIT': '3',
                                        'ANSWER_AT': str(answer_at)})
                self.assertEqual(r.returncode, code, r.stdout + r.stderr)
                self.assertEqual(set(slurp(root + '/asked').splitlines()), {'ahostsv4 archive.example.test'})
                if code:
                    self.assertIn('fork-desk has no DNS after ', r.stderr)
                    self.assertIn('; nothing installed; run again', r.stderr)
                else:
                    self.assertIn('DNS: archive.example.test answers', r.stdout)

    def test_the_owed_shutdown_mark_is_shared_like_wslconfig(self):
        src = text().decode('ascii')
        self.assertIn("$Owed = Join-Path $Marks 'wslconfig.restart'", src)
        uninstall = src[src.index('if ($Uninstall)'):src.index("if (-not $MachineFile)")]
        self.assertNotIn('$Owed', uninstall)   # another distro's run still owes the shutdown

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh is not installed')
    def test_wslconfig_merge_removes_old_experimental_networking_keys(self):
        d = tempfile.mkdtemp(prefix='desk-wslconfig-test-')
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, '.wslconfig')
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write('[wsl2]\nmemory=24GB\nguiApplications=true\n[experimental]\nnetworkingMode=mirrored\n'
                    'sparseVhd=true\ndnsTunneling=false\n')
        script = os.path.join(d, 'merge.ps1')
        with open(script, 'w', encoding='ascii') as f:
            f.write(wslconfig_part() + '\n$want = [ordered]@{ memory = "9GB"; networkingMode = "nat"; '
                    'guiApplications = "false" }\nChanges (Read-WslConfig $args[0]) $want\n'
                    '"changed=$(Merge-WslConfig $args[0] $want)"\n'
                    '"left=$((SectionKeys (Read-WslConfig $args[0]) \'experimental\').Keys -join \',\')"\n'
                    '"after=$(@(Changes (Read-WslConfig $args[0]) $want).Count)"\n')
        r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File', script, path], capture_output=True,
                           text=True, timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for line in ('[wsl2] memory: 24GB -> 9GB', '[wsl2] networkingMode: (not set) -> nat',
                     '[wsl2] guiApplications: true -> false', '[experimental] networkingMode=mirrored: removed',
                     '[experimental] dnsTunneling=false: removed', 'changed=True', 'left=sparseVhd', 'after=0'):
            self.assertIn(line, r.stdout)

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh is not installed')
    def test_section_headers_are_read_as_wsl_reads_them(self):
        """lens #354: WSL's ParseSection (configfile.cpp) takes space or tab, '[', a letter then letters or digits,
        ']', space or tab, then the end or a '#' comment, in any case. On a '[' line it rejects, the keys after it go
        under the old section's length of the letters it had read: none read keeps the section."""
        d = tempfile.mkdtemp(prefix='desk-wslconfig-test-')
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, '.wslconfig')
        want = '[wsl2]\nmemory=9GB\nnetworkingMode=nat\nguiApplications=false\n'
        # (old file, the [wsl2] memory WSL reads, [experimental] keys WSL reads, the file after the merge)
        rows = (
            ('[wsl2]\nmemory=9GB\n[experimental] # from an old guide\ndnsTunneling=false\n', '9GB', 'dnsTunneling',
             want + '[experimental] # from an old guide\n'),
            ('[experimental]\nautoProxy=true\n[ wsl2 ]\nmemory=4GB\n', '', 'autoProxy,memory',
             '[experimental]\nautoProxy=true\n[ wsl2 ]\nmemory=4GB\n' + want),
            ('[WSL2]\nmemory=9GB\nnetworkingMode=nat\nguiApplications=false\n', '9GB', '', None),
            ('\t[wsl2]\nmemory=9GB\nnetworkingMode=nat\nguiApplications=false\n', '9GB', '', None),
            # a vertical tab is not space to WSL: the line is rejected, so this is a repeated [wsl2] key
            (want + '\v[experimental]\nnetworkingMode=mirrored\n', '9GB', '', want + '\v[experimental]\n'),
            # rejected after the name: WSL keeps the old section's length (4) of it, 'expe' here, so neither section
            ('[wsl2]\nmemory=9GB\n[experimental] old\nnetworkingMode=mirrored\n', '9GB', '',
             want + '[experimental] old\nnetworkingMode=mirrored\n'),
            # ... and from [boot] (also 4 letters) into wsl2
            ('[boot]\nsystemd=true\n[wsl2] old\nmemory=9GB\nnetworkingMode=nat\nguiApplications=false\n', '9GB', '',
             None),
            # ... and from a longer one into 'wsl2' padded past its length, which is no section (lens re-check: a NUL
            # pad compared equal to 'wsl2' in PowerShell). WSL takes no comment but '#' on a header.
            ('[experimental]\nautoMemoryReclaim=gradual\n[wsl2] ; set by hand\nmemory=20GB\n', '', 'autoMemoryReclaim',
             '[experimental]\nautoMemoryReclaim=gradual\n[wsl2] ; set by hand\nmemory=20GB\n' + want),
            # only space or tab after ']': a form feed rejects the header after its name
            ('[experimental]\nautoProxy=true\n[wsl2]\f\nmemory=9GB\nnetworkingMode=nat\nguiApplications=false\n', '',
             'autoProxy', '[experimental]\nautoProxy=true\n[wsl2]\f\nmemory=9GB\nnetworkingMode=nat\nguiApplications=false\n'
             + want),
            # a name starts with a letter: none read, so the keys stay in [wsl2]
            ('[wsl2]\nmemory=9GB\n[1x]\nnetworkingMode=nat\nguiApplications=false\n', '9GB', '', None),
            # names are ASCII any case (strcasecmp): under a Turkish culture .ToLower() makes this 'experımental'
            (want + '[EXPERIMENTAL]\nnetworkingMode=mirrored\n', '9GB', 'networkingMode', want + '[EXPERIMENTAL]\n'),
        )
        script = os.path.join(d, 'merge.ps1')
        with open(script, 'w', encoding='ascii') as f:
            f.write(wslconfig_part() + '\n$want = [ordered]@{ memory = "9GB"; networkingMode = "nat"; '
                    'guiApplications = "false" }\n$l = Read-WslConfig $args[0]\n'
                    '"memory=$((Wsl2Keys $l)[\'memory\'])"\n'
                    '"experimental=$((SectionKeys $l \'experimental\').Keys | Sort-Object | Join-String -Separator \',\')"\n'
                    '"changed=$(Merge-WslConfig $args[0] $want)"\n'
                    '"after=$(@(Changes (Read-WslConfig $args[0]) $want).Count)"\n'
                    '"now=$((Wsl2Keys (Read-WslConfig $args[0]))[\'memory\'])"\n')
        for (old, memory, experimental, new), culture in ((row, c) for c in ('C', 'tr_TR.UTF-8') for row in rows):
            with self.subTest(old, culture=culture):   # .NET takes its culture from LC_ALL (tr: I lowers to dotless ı)
                with open(path, 'w', encoding='utf-8', newline='\n') as f:
                    f.write(old)
                r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File', script, path],
                                   capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                                   env={**os.environ, 'LC_ALL': culture})
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                out = r.stdout.splitlines()
                self.assertIn(f'memory={memory}', out)   # what the check at the end reads
                self.assertIn(f'experimental={experimental}', out)
                self.assertIn(f'changed={new is not None}', out)
                self.assertEqual(slurp(path), old if new is None else new)
                self.assertIn('after=0', out)
                self.assertIn('now=9GB', out)
                for n in os.listdir(d):
                    if n.startswith('.wslconfig.bak-'):
                        os.unlink(os.path.join(d, n))

    # The desk's own keys (start-desk.ps1's $want), for the merge: 8 GB wanted, a cap set by hand kept from 8 to 30 GB.
    VALUES_SCRIPT = ('\nforeach ($path in $args) {\n  try {\n'
                     '    $want = [ordered]@{ memory = (WantMemory $path 8 8 30); swap = "4GB"; networkingMode = "nat"; '
                     'dnsTunneling = "true"; guiApplications = "false" }\n'
                     '    $k = Wsl2Keys (Read-WslConfig $path); $x = SectionKeys (Read-WslConfig $path) "experimental"\n'
                     '    $o = [ordered]@{ path = $path; want = $want.memory; memory = $k["memory"]; swap = $k["swap"]; '
                     'networkingMode = $k["networkingMode"]; dnsTunneling = $k["dnsTunneling"]; '
                     'guiApplications = $k["guiApplications"]; experimental = @($x.Keys | Sort-Object) }\n'
                     '    try { $o.changed = Merge-WslConfig $path $want; $o.after = @(Changes (Read-WslConfig $path) $want).Count;'
                     ' $o.again = Merge-WslConfig $path $want } catch { $o.refused = $_.Exception.Message }\n'
                     '  } catch { $o = @{ path = $path; error = "$_" } }\n'
                     '  $o | ConvertTo-Json -Compress\n}\n')
    WANT = {'swap': '4GB', 'networkingMode': 'nat', 'dnsTunneling': 'true', 'guiApplications': 'false'}

    def run_values(self, files, culture='C'):
        """Each file (None: no file) merged by the real Read-WslConfig/Wsl2Keys/WantMemory/Merge-WslConfig, in one
        pwsh; for each: what the script read, its merge, and the file after it."""
        import json
        d = tempfile.mkdtemp(prefix='desk-wslconfig-test-')
        self.addCleanup(shutil.rmtree, d, True)
        script = os.path.join(d, 'values.ps1')
        with open(script, 'w', encoding='ascii') as f:
            f.write(wslconfig_part() + self.VALUES_SCRIPT)
        paths = []
        for i, old in enumerate(files):
            os.mkdir(os.path.join(d, str(i)))
            paths.append(os.path.join(d, str(i), '.wslconfig'))
            if old is not None:
                with open(paths[-1], 'w', encoding='utf-8', newline='') as f:
                    f.write(old)
        r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File', script] + paths, capture_output=True,
                           text=True, timeout=600, stdin=subprocess.DEVNULL, env={**os.environ, 'LC_ALL': culture})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = [json.loads(line) for line in r.stdout.splitlines() if line.startswith('{')]
        self.assertEqual([o['path'] for o in out], paths, r.stdout + r.stderr)
        for o, path in zip(out, paths):
            o['dir'] = os.path.dirname(path)
            if os.path.exists(path):
                with open(path, encoding='utf-8-sig', newline='') as f:
                    o['new'] = f.read()
            else:
                o['new'] = None
        return out

    def check_merge(self, old, o):
        """What WSL itself reads (the oracle) agrees with the script before the merge and after it."""
        before = wsl_reads(old or '')
        self.assertNotIn('error', o)
        for k in ('memory', 'swap', 'networkingMode', 'dnsTunneling', 'guiApplications'):   # the [wsl2] line WSL uses
            self.assertEqual(o[k], next((v for n, v in before if n.lower() == 'wsl2.' + k.lower()), None), k)
        self.assertEqual(o['experimental'], sorted({n.split('.', 1)[1] for n, _ in before
                                                    if n.lower().startswith('experimental.')}, key=str.lower))
        leftovers = [n for n in os.listdir(o['dir']) if n != '.wslconfig' and not n.startswith('.wslconfig.bak-')]
        self.assertEqual(leftovers, [])
        if 'refused' in o:   # refused before anything changed
            self.assertEqual(o['new'], old)
            return
        after = wsl_reads(o['new'])
        for k, w in {'memory': o['want'], **self.WANT}.items():
            self.assertTrue(wsl_same(wsl_value(after, k), w), f'{k}: WSL reads {wsl_value(after, k)!r}, not {w}')
        self.assertEqual(wsl_others(after), wsl_others(before))   # every other key WSL reads, as it was
        self.assertEqual(o['after'], 0)   # run again: nothing to change, file left alone
        self.assertIs(o['again'], False)
        backups = [n for n in os.listdir(o['dir']) if n.startswith('.wslconfig.bak-')]
        self.assertEqual(len(backups), int(o['changed'] and old is not None))   # a dated copy of a file that was there

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh is not installed')
    def test_values_are_read_as_wsl_reads_them(self):
        """#387: the value of a key=value line as WSL's parser reads it (configfile.cpp): the first line of a key is the
        one used (ConfigKey::Parse warns of a later one and skips it), a # outside quotes starts a comment, quotes are
        dropped, and a \\ at the end of a line goes on to the next line, which then is no key of its own."""
        w = 'swap=4GB\nnetworkingMode=nat\ndnsTunneling=true\nguiApplications=false\n'
        # (old file (None: no file), the [wsl2] memory WSL reads, the file after the merge: None unchanged, or REFUSED)
        rows = (
            # repeated key: WSL uses the first, so a cap raised by hand above an older one is kept
            ('[wsl2]\nmemory=20GB\n' + w + 'memory=12GB\n', '20GB', '[wsl2]\nmemory=20GB\n' + w),
            # ... even one WSL rejects: it then runs on its default, and the later line is not read
            ('[wsl2]\nmemory=26 GB\n' + w + 'memory=20GB\n', '26 GB', '[wsl2]\nmemory=8GB\n' + w),
            # a comment after the value
            ('[wsl2]\nmemory=20GB # raised by hand\n' + w, '20GB', None),
            ('[wsl2]\nmemory=20GB#raised\n' + w, '20GB', None),
            ('[wsl2]\r\nmemory=20GB # raised\r\n' + w.replace('\n', '\r\n'), '20GB', None),
            # quotes are dropped; a # inside them is part of the value (WSL then rejects this one)
            ('[wsl2]\nmemory="20GB"\n' + w, '20GB', None),
            ('[wsl2]\nmemory="20GB # raised"\n' + w, '20GB # raised', '[wsl2]\nmemory=8GB\n' + w),
            # a \ at the end goes on: memory= is part of kernelCommandLine, not a key, so the cap is added
            ('[wsl2]\nkernelCommandLine=quiet \\\nmemory=20GB\n' + w, None,
             '[wsl2]\nkernelCommandLine=quiet \\\nmemory=20GB\n' + w + 'memory=8GB\n'),
            # ... and a header too: the keys after it are still [wsl2]'s
            ('[wsl2]\nmemory=20GB\nkernelCommandLine=quiet \\\n[experimental]\n' + w, '20GB', None),
            # ... on the last line: an empty line ends it before the [wsl2] added after it
            ('[experimental]\nautoProxy=true\nignoredPorts=1,2 \\\n', None,
             '[experimental]\nautoProxy=true\nignoredPorts=1,2 \\\n\n[wsl2]\nmemory=8GB\n' + w),
            # ... with no LF after it, WSL drops the line; a line added after it would be read: refused
            ('[wsl2]\nmemory=20GB\nswap=4GB\nnetworkingMode=nat\ndnsTunneling=true\nkernelCommandLine=quiet \\',
             '20GB', 'REFUSED'),
            # an escaped \ (\\) at the end does not go on
            ('[wsl2]\nkernelCommandLine=quiet \\\\\nmemory=20GB\n' + w, '20GB', None),
            # a line WSL drops (an unknown \ escape, a quote left open) is not read and left as it is
            ('[wsl2]\nmemory=20\\GB\nmemory=12GB\n' + w, '12GB', None),
            ('[wsl2]\nmemory="20GB\n' + w, None, '[wsl2]\nmemory="20GB\n' + w + 'memory=8GB\n'),
            # ... a quote left open drops the line up to its LF, past a lone CR: swap= after it is not read either
            ('[wsl2]\nmemory="2GB\rswap=1GB\nkernel=y\n', None,
             '[wsl2]\nmemory="2GB\rswap=1GB\nkernel=y\nmemory=8GB\n' + w),
            # a key replaced with the lines its value goes on to (\ at the end), so none of them is read as a key
            ('[wsl2]\nmemory=2\\\nGB\nswap=1\\\nkernel=x\n', '2GB', '[wsl2]\nmemory=8GB\n' + w),
            # a lone CR does not end a comment (it ends a value or a header)
            ('[wsl2]\n# raised\rmemory=20GB\n' + w, None, '[wsl2]\n# raised\rmemory=20GB\n' + w + 'memory=8GB\n'),
            # ... a lone CR between two keys on one line: replacing memory= would delete the kernel= WSL reads: refused
            ('[wsl2]\nmemory=2GB\rkernel=C:\\\\k\\\\bz\n' + w, '2GB', 'REFUSED'),
            # sizes are compared exactly (ParseMemorySize: 4gb is rejected), words in any case
            ('[wsl2]\nmemory=20GB\nswap=4gb\nnetworkingMode=NAT\ndnsTunneling=TRUE\nguiApplications=False\n', '20GB',
             '[wsl2]\nmemory=20GB\nswap=4GB\nnetworkingMode=NAT\ndnsTunneling=TRUE\nguiApplications=False\n'),
            # old or empty state: an empty file, no file, no LF at the end
            ('', None, '[wsl2]\nmemory=8GB\n' + w),
            (None, None, '[wsl2]\nmemory=8GB\n' + w),
            ('[wsl2]\nmemory=20GB', '20GB', '[wsl2]\nmemory=20GB\n' + w),
        )
        for culture in ('C', 'tr_TR.UTF-8'):
            for (old, memory, new), o in zip(rows, self.run_values([r[0] for r in rows], culture)):
                with self.subTest(old, culture=culture):
                    self.assertEqual(o['memory'], memory)
                    self.assertEqual(wsl_value(wsl_reads(old or ''), 'memory'), memory)   # the row is WSL's
                    self.check_merge(old, o)
                    if new == 'REFUSED':
                        self.assertIn('nothing was changed', o.get('refused', ''))
                    else:
                        self.assertNotIn('refused', o)
                        self.assertEqual(o['new'], old if new is None else new)
                        self.assertIs(o['changed'], new is not None)

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh is not installed')
    def test_random_files_are_read_and_merged_as_wsl_reads_them(self):
        """The approach of the #354 re-check: random files from lines that WSL reads in odd ways; the script's view
        must be WSL's (the oracle above), and after a merge WSL must read the desk's keys and every other key as it
        did. A refusal must leave the file alone."""
        import random
        rnd = random.Random(387)
        parts = ['[wsl2]', '[WSL2]', '[experimental]', '[boot]', '[wsl2] # c', '[ wsl2 ]', '[wsl2] x', '\t[wsl2]',
                 '[experimental] ;c', '[1x]', 'memory=20GB', 'memory = 9GB', 'memory=20GB # c', 'memory="20GB"',
                 'memory="20GB # c"', 'memory=12GB', 'memory=lots', 'memory=20\\GB', 'memory="20GB', 'memory=9GB\\n',
                 'swap=4GB', 'swap=4gb', 'networkingMode=nat', 'networkingMode=mirrored', 'NetworkingMode=NAT',
                 'dnsTunneling=true', 'guiApplications=false', 'kernelCommandLine=quiet \\', 'kernel=C:\\\\k\\\\',
                 'autoProxy=true', 'sparseVhd=true # c', '# comment \\', '# c\rmemory=7GB', 'x', '', '  ',
                 'memory=10GB\rswap=2GB', 'swap=1GB\rautoProxy=true', 'firewall=true']
        files = []
        for _ in range(240):
            eol = rnd.choice(['\n', '\r\n'])
            lines = [rnd.choice(parts) for _ in range(rnd.randint(0, 9))]
            files.append(eol.join(lines) + rnd.choice([eol, eol, '']))
        refused = 0
        for old, o in zip(files, self.run_values(files)):
            with self.subTest(old):
                self.check_merge(old, o)
                refused += 'refused' in o
        # the two known kinds (a lone CR between two keys, a \ at the end with no LF) refuse these: a new kind shows
        self.assertEqual(refused, 5)

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh is not installed')
    def test_a_rewrite_stopped_half_way_is_done_again(self):
        """A run stopped while rewriting .wslconfig, before its move: the old file is still there, with a half-written
        .new beside it. The next run merges the old file as a clean run does, and its own .new replaces that one."""
        old = '[wsl2]\nmemory=20GB # raised\nswap=1GB\n'
        clean = self.run_values([old])[0]['new']
        d = tempfile.mkdtemp(prefix='desk-wslconfig-test-')
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, '.wslconfig')
        put(path, old)
        put(path + '.new', '[wsl2]\nmemory=2GB\n')
        script = os.path.join(d, 'merge.ps1')
        with open(script, 'w', encoding='ascii') as f:
            f.write(wslconfig_part() + '\n$want = [ordered]@{ memory = (WantMemory $args[0] 8 8 30); swap = "4GB"; '
                    'networkingMode = "nat"; dnsTunneling = "true"; guiApplications = "false" }\n'
                    '"changed=$(Merge-WslConfig $args[0] $want)"\n')
        r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File', script, path], capture_output=True,
                           text=True, timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('changed=True', r.stdout)
        self.assertEqual(slurp(path), clean)
        self.assertFalse(os.path.exists(path + '.new'))
        self.assertEqual(wsl_value(wsl_reads(clean), 'memory'), '20GB')   # the raised cap, as WSL reads it

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh is not installed')
    def test_the_memory_cap_kept_is_one_wsl_reads_within_its_bounds(self):
        """Without -MemoryGB the cap is at most half the RAM (16 GB here): the PC stays its person's, since WSL's page
        cache fills the VM to its cap and is slow to give it back (12-18: a 23 GB cap, three quarters of a 31 GB PC,
        left the person's games and apps 8 GB and froze it). A lower cap a person set is neither raised (one under
        4 GB only to 4 GB) nor a FAIL, nor a `wsl --shutdown` on every run (the live check's cap is the one kept); a higher one is lowered.
        With -MemoryGB, that is the cap. A value WSL itself cannot read (it then runs on half the RAM) is rewritten:
        its parser takes a number and B, K, KB, M, MB, G, GB, T or TB exactly, no space, upper case (#296)."""
        d = tempfile.mkdtemp(prefix='desk-wslconfig-test-')
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, '.wslconfig')
        script = os.path.join(d, 'memory.ps1')
        with open(script, 'w', encoding='ascii') as f:   # as start-desk.ps1 calls it: the cap, the least kept, the cap
            f.write(wslconfig_part() + '\n$want = [ordered]@{ memory = (WantMemory $args[0] $args[1] $args[2] $args[1]); '
                    'swap = "4GB" }\n'
                    '"want=$($want.memory) kb=$(CapKb $want.memory)"\n'
                    '"notes=$(@(Changes (Read-WslConfig $args[0]) $want) -join \'|\')"\n'
                    '$null = Merge-WslConfig $args[0] $want\n$cfg = Wsl2Keys (Read-WslConfig $args[0])\n'
                    '"check=$(@($want.Keys | Where-Object { $cfg[$_] -ne $want[$_] }).Count)"\n')
        for old, cap, least, want, kb, note in (
                ('memory=12GB', 16, 4, '12GB', 12582912, ''),   # lowered by hand: kept, no change, no FAIL
                ('memory=4GB', 16, 4, '4GB', 4194304, ''),
                ('memory = 4096MB', 16, 4, '4096MB', 4194304, ''),
                ('memory=9G', 16, 4, '9G', 9437184, ''),
                ('memory=16GB', 16, 4, '16GB', 16777216, ''),
                ('memory=16384MB', 16, 4, '16384MB', 16777216, ''),
                ('memory=23GB', 16, 4, '16GB', 16777216, '[wsl2] memory: 23GB -> 16GB'),   # the old default: lowered
                ('memory=16385MB', 16, 4, '16GB', 16777216, '[wsl2] memory: 16385MB -> 16GB'),
                ('memory=64GB', 16, 4, '16GB', 16777216, '[wsl2] memory: 64GB -> 16GB'),   # from a bigger PC
                ('memory=16777216TB', 16, 4, '16GB', 16777216, '[wsl2] memory: 16777216TB -> 16GB'),   # WSL: 0
                ('memory=12 GB', 16, 4, '16GB', 16777216, '[wsl2] memory: 12 GB -> 16GB'),   # WSL rejects these two
                ('memory=12288mb', 16, 4, '16GB', 16777216, '[wsl2] memory: 12288mb -> 16GB'),
                ('memory=12Gb', 16, 4, '16GB', 16777216, '[wsl2] memory: 12Gb -> 16GB'),   # the unit is case-sensitive
                # WSL trims only space and tab: a non-breaking space (pasted from a web page) or a form feed after
                # the unit stays in its value, and it rejects that (#321)
                ('memory=12GB\u00a0', 16, 4, '16GB', 16777216, '[wsl2] memory: 12GB\u00a0 -> 16GB'),
                ('memory=12GB\f', 16, 4, '16GB', 16777216, '[wsl2] memory: 12GB\f -> 16GB'),
                ('memory=\u00a012GB', 16, 4, '16GB', 16777216, '[wsl2] memory: \u00a012GB -> 16GB'),
                ('memory=3GB', 16, 4, '4GB', 4194304, '[wsl2] memory: 3GB -> 4GB'),   # too little for a desk: the least
                ('memory=4095MB', 16, 4, '4GB', 4194304, '[wsl2] memory: 4095MB -> 4GB'),
                ('memory=0', 16, 4, '16GB', 16777216, '[wsl2] memory: 0 -> 16GB'),   # WSL's own default
                ('memory=lots', 16, 4, '16GB', 16777216, '[wsl2] memory: lots -> 16GB'),
                ('', 16, 4, '16GB', 16777216, '[wsl2] memory: (not set) -> 16GB'),
                ('memory=12GB', 8, 8, '8GB', 8388608, '[wsl2] memory: 12GB -> 8GB'),   # -MemoryGB 8 lowers it
                ('memory=6GB', 8, 8, '8GB', 8388608, '[wsl2] memory: 6GB -> 8GB'),   # ... and raises it
                ('memory=8192MB', 8, 8, '8192MB', 8388608, '')):   # -MemoryGB 8, the same size: left as written
            with self.subTest(old=old, cap=cap, least=least):
                with open(path, 'w', encoding='utf-8', newline='\n') as f:
                    f.write(f'[wsl2]\n{old}\nswap=4GB\n')
                r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File', script, path, str(cap), str(least)],
                                   capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(f'want={want} kb={kb}\n', r.stdout)
                self.assertIn(f'notes={note and "  " + note}\n', r.stdout)   # a note is indented
                self.assertIn('check=0\n', r.stdout)
                if not note:
                    self.assertEqual(slurp(path), f'[wsl2]\n{old}\nswap=4GB\n')   # left alone

    def test_the_memory_cap_decides_through_wantmemory(self):
        src = text().decode('ascii')
        body = src[src.index('try {'):]
        # not given: half the RAM, a lower one a person set kept down to 4 GB; given: it is the cap
        self.assertIn('if (-not $asked) { $MemoryGB = [math]::Max(4, [math]::Floor($ram / 2)) }', body)
        self.assertIn('$least = if ($asked) { $MemoryGB } else { 4 }', body)
        self.assertIn('$want = [ordered]@{ memory = (WantMemory $WslConfig $MemoryGB $least $MemoryGB);', body)
        self.assertIn('("WANT_KB=$(CapKb $want.memory)`n" + $Live)', body)   # the cap kept, not -MemoryGB
        self.assertNotIn('$MemoryGB * 1048576', body)

    def test_wslconfig_is_utf8_without_a_bom_never_ascii(self):
        src = text().decode('ascii')
        self.assertNotRegex(src, r'(?i)-Encoding\s+ascii')
        self.assertNotRegex(src, r'(?i)(Get|Set)-Content[^\n]*\$WslConfig')
        self.assertIn('[Text.UTF8Encoding]::new($false)', wslconfig_part())

    def test_the_wslconfig_parser_searches_ordinally(self):
        """lens #414 nit 6: a string IndexOf compares by culture, and under ICU "\r\n".IndexOf("\n") can be -1, which
        would skip the rest of the file after a lone CR; a [char] search is ordinal."""
        part = wslconfig_part()
        self.assertIn('$t.IndexOf([char]10, $i)', part)
        self.assertNotRegex(part, r'\.IndexOf\("')

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh is not installed')
    def test_wslconfig_merge_keeps_every_other_letter_and_key(self):
        d = tempfile.mkdtemp(prefix='desk-wslconfig-test-')
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, '.wslconfig')
        old = '[wsl2]\nkernel=D:\\kernels\\Jos\u00e9\\bzImage\nmemory=2GB\n[experimental]\nsparseVhd=true\nmemory=9GB\n'
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(old)
        script = os.path.join(d, 'merge.ps1')
        with open(script, 'w', encoding='ascii') as f:
            f.write(wslconfig_part() + '\n$want = [ordered]@{ memory = "6GB"; swap = "4GB" }\n'
                    '"changed=$(Merge-WslConfig $args[0] $want)"\n"again=$(Merge-WslConfig $args[0] $want)"\n'
                    '$k = Wsl2Keys (Read-WslConfig $args[0]); "memory=$($k[\'memory\'])"\n')
        r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File', script, path], capture_output=True,
                           text=True, timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('changed=True', r.stdout)
        self.assertIn('again=False', r.stdout)
        self.assertIn('memory=6GB', r.stdout)   # the [wsl2] one, not [experimental]'s
        with open(path, 'rb') as f:
            raw = f.read()
        self.assertFalse(raw.startswith(b'\xef\xbb\xbf'))
        new = raw.decode('utf-8').replace('\r\n', '\n')
        self.assertIn('kernel=D:\\kernels\\Jos\u00e9\\bzImage\n', new)
        self.assertIn('[wsl2]\nkernel=D:\\kernels\\Jos\u00e9\\bzImage\nmemory=6GB\nswap=4GB\n[experimental]', new)
        self.assertIn('sparseVhd=true\nmemory=9GB', new)
        backups = [n for n in os.listdir(d) if n.startswith('.wslconfig.bak-')]
        self.assertEqual(len(backups), 1)

    def test_text_piped_into_the_distro_ends_in_a_comment(self):
        src = text().decode('ascii')
        self.assertIn('''function Script([string]$s) { ($s -replace "`r", '') + "`n# end" }''', src)
        for line in src.splitlines():
            if '| wsl.exe' in line and 'Script ' not in line:
                self.assertIn('$text |', line)   # Into: data (JSON), where a trailing CR LF is only white space
        self.assertNotIn('`"', src.split('try {')[0].split('$Prepare')[0])   # no quotes inside native arguments

    def test_the_kit_it_runs_is_this_one(self):
        src = text().decode('ascii')
        self.assertIn('/fork-kit/desk/bootstrap.sh', src)
        self.assertTrue(os.path.isfile(os.path.join(KIT, 'bootstrap.sh')))
        self.assertIn('/opt/fork-fleet/desk-install check', src)

    def test_the_linux_desktop_guide_names_every_package_it_installs(self):
        """#929 item 10: a Linux desktop (not WSL) has no starter, so its owner installs by hand what this script's
        $Packages installs in the distro; the README's Linux section must name each one."""
        packages = re.search(r"for p in ([a-z0-9. -]+); do dpkg -s", text().decode('ascii')).group(1).split()
        readme = slurp(os.path.join(KIT, 'README.md'))
        section = readme[readme.index('## A Linux desktop (not WSL)'):]
        section = section[:section.index('\n## ', 1)]
        for p in packages:
            self.assertRegex(section, r'(?<![\w-])' + re.escape(p) + r'(?![\w-])', p)


if __name__ == '__main__':
    unittest.main()
