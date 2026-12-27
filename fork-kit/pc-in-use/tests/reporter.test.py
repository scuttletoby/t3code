"""The Windows reporter's rules (windows/PcInUse.cs) on Linux: compiled as the C# 5 that Windows' own compiler takes, its
rules called with made-up programs and windows. What needs Windows itself is not tested here (README.md, "On the PC").

  python3 -I -B fork-kit/pc-in-use/tests/reporter.test.py
"""
import json, os, re, shutil, subprocess, tempfile, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(KIT, 'windows', 'PcInUse.cs')
SETUP = os.path.join(KIT, 'windows', 'setup.ps1')

RULES = r'''
$ErrorActionPreference = 'Stop'
Add-Type -Path $args[0] -CompilerOptions '-langversion:5' -IgnoreWarnings -ReferencedAssemblies @((Get-ChildItem $PSHOME/ref/*.dll).FullName + "$PSHOME/Microsoft.Win32.SystemEvents.dll")
$set = [System.Collections.Generic.HashSet[string]]
$out = [ordered]@{}
$c = [PcInUse]::Read(@('# mine', '', 'game MyGame.exe', 'notgame Blender', 'gamefolder D:\Play\', 'slow T3 Code.exe', 'wsl agents', 'ssh -p 2222 me@host'))
function Game($path, $name) { [PcInUse]::IsGame($path, $name, $set::new([string[]]@('c:\odd\known.exe')), $c.Games, $c.Folders, $c.NotGames) }
$out.games = @(
  (Game 'C:\Program Files (x86)\Steam\steamapps\common\Some Game\game.exe' 'game.exe'),
  (Game 'C:\Odd\Known.exe' 'Known.exe'), (Game $null 'MYGAME.exe'), (Game 'D:\play\x\y.exe' 'y.exe'),
  (Game 'C:\Users\u\AppData\Roaming\.minecraft\runtime\j\bin\javaw.exe' 'javaw.exe'))
$out.notGames = @(
  (Game 'C:\Program Files\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe' 'EpicGamesLauncher.exe'),
  (Game 'C:\Steam\steamapps\common\Blender\blender.exe' 'blender.exe'), (Game $null 'protected.exe'),
  (Game 'C:\Program Files\Java\bin\javaw.exe' 'javaw.exe'), (Game 'C:\Windows\explorer.exe' 'explorer.exe'))
$out.windows = @('GLFW30', 'UnrealWindow', 'UnityWndClass', 'Chrome_WidgetWin_1' | ForEach-Object { [PcInUse]::IsGameWindow($_) })
$m = @(0, 0, 2560, 1440)
$out.full = @(
  [PcInUse]::IsFullScreen('AnyGame', $false, $false, $m, $m),                                       # borderless
  [PcInUse]::IsFullScreen('AnyGame', $false, $true, $m, $m),                                        # borderless, maximized
  [PcInUse]::IsFullScreen('AnyGame', $false, $false, @(-2560, 0, 0, 1440), @(-2560, 0, 0, 1440)))   # on a second screen
$out.notFull = @(
  [PcInUse]::IsFullScreen('WorkerW', $false, $false, $m, $m),                                       # the desktop itself
  [PcInUse]::IsFullScreen('Editor', $true, $true, @(-8, -8, 2568, 1408), $m),                       # maximized
  [PcInUse]::IsFullScreen('Editor', $true, $true, @(-8, -8, 2568, 1448), $m),                       # the taskbar hides itself
  [PcInUse]::IsFullScreen('Editor', $false, $true, @(-8, -8, 2568, 1448), $m),                      # its own title bar
  [PcInUse]::IsFullScreen('Player', $false, $false, @(0, 0, 1280, 720), $m))
$out.shell = @(0..8 | ForEach-Object {
  $look = [PcInUse+Look]::new($c, 'Clear')
  $look.Shell($_, $null)
  "$($look.State) $($look.Reason)"
})
function Foreground($program, $state, $background = '') {
  $look = [PcInUse+Look]::new($c, 'Clear')
  $look.Window($program, $false, $true)
  if ($background -eq 'process') { [void]$look.Program($null, 'MyGame.exe', $set::new(), $true) }
  if ($background -eq 'engine') { $look.Window('other', $true, $false) }
  if ($background -eq 'full') { $look.Window('other', $false, $true) }
  $look.Shell($state, $program)
  "$($look.State) $($look.Reason)"
}
$out.excepted = Foreground 'blender' 2
$out.defaults = @('t3 code (beta)', 't3 code (nightly)', 'snippingtool' | ForEach-Object { Foreground $_ 2 })
$out.process = Foreground 'blender' 2 'process'
$out.engine = Foreground 'blender' 2 'engine'
$out.otherFull = Foreground 'blender' 2 'full'
$out.direct = Foreground 'blender' 3
$out.presentation = Foreground 'blender' 4
$out.busy = @('other', $null | ForEach-Object {
  $look = [PcInUse+Look]::new($c, 'Clear')
  $look.Shell(2, $_)
  "$($look.State) $($look.Reason)"
})
$on = [PcInUse]::Read(@('lockedfree on'))
function Session($flag, $saver = 0, $console = 7, $id = 7, $connection = 0) {
  [PcInUse]::SessionRule(7, $console, $id, $connection, $flag, $saver)
}
function Reading($config, $session, $shell = 1, $match = '') {
  $look = [PcInUse+Look]::new($config, $session)
  if ($match -eq 'engine') { $look.Window('other', $true, $true) }
  if ($match -eq 'full') { $look.Window('other', $false, $true) }
  if ($match -eq 'failed') { $look.Says('unknown', 'Unreadable') }
  $listed = $set::new([string[]]@('c:\odd\known.exe'))
  if ($match -eq 'protected') { [void]$look.Program($null, 'app.exe', $listed, $true) }
  if ($match -eq 'system') { [void]$look.Program($null, 'service.exe', $listed, $false) }
  if ($match -eq 'store') { [void]$look.Program('D:\Steam\steamapps\common\x\app.exe', 'app.exe', $listed, $true) }
  if ($match -eq 'listed') { [void]$look.Program('C:\Odd\Known.exe', 'Known.exe', $listed, $true) }
  $look.Shell($shell, $null)
  "$($look.State) $($look.Reason)"
}
$locked = Session 0
$saver = Session 1 1
$out.off = Reading $c $locked
$out.explicitOff = Reading ([PcInUse]::Read(@('lockedfree off'))) $saver
$out.locked = Reading $on $locked
$out.saver = Reading $on $saver
$out.unproved = Reading $on (Session 1)
$out.ambiguous = @((Session -1), (Session 1 -1), (Session 0 0 -1), (Session 0 0 9), (Session 0 0 7 9),
                   (Session 0 0 7 7 4) | ForEach-Object { Reading $on $_ })
$out.other = Reading $on 'OtherUser'
$out.protected = Reading $on $locked 1 'protected'
$out.system = Reading $on $locked 1 'system'
$out.failure = Reading $on $locked 1 'failed'
$out.shellFailure = Reading $on $locked 0
$out.store = Reading $on $locked 1 'store'
$out.listed = Reading $on $locked 1 'listed'
$out.lockedEngine = Reading $on $locked 1 'engine'
$out.saverEngine = Reading $on $saver 1 'engine'
$out.unlock = @((Reading $on $locked 1 'full'), (Reading $on (Session 1) 5 'full'), (Reading $on (Session 1) 5))
$out.both = @([PcInUse]::Both('free', 'free'), [PcInUse]::Both('free', 'unknown'), [PcInUse]::Both('unknown', 'in use'))
$look = [PcInUse+Look]::new($c, 'Clear')
$look.Shell(1, $null)
$look.Says('in use', 'GameProcess', 'private.exe')
$look.Shell(2, $null)
$out.line = [PcInUse]::Line($look.State, $look.Reason, 12)
$folder = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid())
[void](New-Item -ItemType Directory $folder)
$j = [PcInUse+Journal]::new($folder)
$j.Start('v1'); $j.End('sign-out'); $j.Start('v2'); $j.Start('v3')        # the second one was killed
$out.log = @(Get-Content (Join-Path $folder 'pc-in-use.log') | ForEach-Object { $_ -replace '^\S+Z ' })
[IO.File]::WriteAllText((Join-Path $folder 'pc-in-use.log'), 'x' * ([PcInUse+Journal]::Most + 1))
$j.Say('one'); $j.Say('two')
$out.logs = @(Get-ChildItem $folder -Filter *.log | Sort-Object Name | ForEach-Object { $_.Length -gt [PcInUse+Journal]::Most })
Remove-Item -Recurse $folder
$out.sends = @($c.Sends | ForEach-Object { $_ -join '|' })
$out.refused = @('gmae x', 'game', 'wsl a -- evil', 'lockedfree maybe' | ForEach-Object { try { [void][PcInUse]::Read(@($_)); 'taken' } catch { 'refused' } })
# T3 (10) runs its window (11) and a shell (12) with a build (13); 20 is someone's own shell; 30 says its parent is 12,
# but started before it: an old number.
$parents = [System.Collections.Generic.Dictionary[int, int]]::new(); $names = [System.Collections.Generic.Dictionary[int, string]]::new()
foreach ($x in @(@(1, 0, 'explorer', 1), @(10, 1, 't3 code', 5), @(11, 10, 't3 code', 6), @(12, 10, 'bash', 7), @(13, 12, 'java', 8), @(20, 1, 'bash', 9), @(30, 12, 'old', 2))) { $parents[$x[0]] = $x[1]; $names[$x[0]] = $x[2] }
$started = [Func[int, long]] { param($p) @{ 1 = 1; 10 = 5; 11 = 6; 12 = 7; 13 = 8; 20 = 9; 30 = 2 }[$p] }
$out.below = @([PcInUse]::Below($parents, $names, $c.Slow, $started) | Sort-Object)
$env:PATH = "$($args[1]):$env:PATH"
$out.distros = @('0', '1' | ForEach-Object { $env:WSL_UTF8 = $_; "$([PcInUse]::NotRunning('Agents'))|$([PcInUse]::NotRunning('gone'))" })
$env:FAILS = '1'; $out.listFails = [PcInUse]::NotRunning('gone')
$out | ConvertTo-Json -Depth 4
'''

# wsl.exe's own lines: UTF-16, or UTF-8 when the user's environment has WSL_UTF8=1.
WSL = r'''#!/bin/sh
[ "$*" = '--list --running --quiet' ] || exit 9
[ -z "$FAILS" ] || exit 255
if [ "$WSL_UTF8" = 1 ]; then printf 'other\r\nagents\r\n'
else printf 'o\0t\0h\0e\0r\0\r\0\n\0a\0g\0e\0n\0t\0s\0\r\0\n\0'; fi
'''


# setup.ps1 as a whole against a made-up Windows. Programs: {id, path}; only the task starts one, and it stays the task's.
WINDOWS = r"""
param($Setup, $Folder)
$ErrorActionPreference = 'Stop'
$env:LOCALAPPDATA = $Folder; $env:WINDIR = "$Folder/win"
$global:Exe = "$Folder/pc-in-use/pc-in-use.exe"; $global:said = @(); $global:programs = @(); $global:xml = $null; $global:next = 10; $global:by = 0
function global:Program($path) {
  $global:next++
  $p = [pscustomobject]@{ Id = $global:next; Path = $path }
  $p | Add-Member ScriptMethod Kill { $id = $this.Id; $global:programs = @($global:programs | Where-Object { $_.Id -ne $id }) }
  $p | Add-Member ScriptMethod WaitForExit { $true }
  $global:programs += $p; $p.Id
}
function global:Get-Process { $global:programs }
function global:Start-Process { $global:said += 'a child of the setup' }
function global:Start-Sleep { }
function global:Register-ScheduledTask($TaskName, $Xml, [switch]$Force) { if ($global:refuse) { throw 'refused' }; $global:xml = [xml]$Xml; $global:said += 'task' }
function global:Start-ScheduledTask { if (-not @($global:programs | Where-Object Id -eq $global:by)) { $global:by = Program $global:Exe } }
function global:Get-ScheduledTask { if ($global:xml) { [pscustomobject]@{ State = $(if (@($global:programs | Where-Object Id -eq $global:by)) { 'Running' } else { 'Ready' }) } } }
function global:Unregister-ScheduledTask { $global:xml = $null }
function Setup([hashtable]$with = @{}) {
  $global:LASTEXITCODE = 0
  $end = try { (& $Setup @with | Select-Object -Last 1) -replace '[(:].*' } catch { $_.Exception.Message -replace '[(;,].*' }
  $log = "$Folder/pc-in-use/pc-in-use.log"
  [ordered]@{ end = $end; reporters = @($global:programs | Where-Object Path -eq $global:Exe).Count; all = $global:programs.Count
    shortcut = (Test-Path "$Folder/pc-in-use.lnk"); said = @($global:said); log = @(if (Test-Path $log) { Get-Content $log | ForEach-Object { $_ -replace '^\S+ ' } })
    files = @(Get-ChildItem "$Folder/pc-in-use" -Name | Sort-Object) }
  $global:said = @()
}
[void](Program "$Folder/other/pc-in-use.exe"); [void](Program $global:Exe)      # another program, and a copy started by hand
$out = [ordered]@{}
$global:refuse = $true; $out.refused = Setup; $global:refuse = $false
$out.first = Setup
$out.again = Setup
$x = $global:xml.Task
$out.task = @($x.Triggers.TimeTrigger.Repetition.Interval, $x.Settings.MultipleInstancesPolicy, $x.Settings.ExecutionTimeLimit,
  $x.Principals.Principal.LogonType, $x.Principals.Principal.RunLevel, $x.Triggers.LogonTrigger.UserId, $x.Actions.Exec.Command)
$out.gone = Setup @{ Uninstall = $true }
$out | ConvertTo-Json -Depth 5
"""


def pwsh(text, *args):
    with tempfile.TemporaryDirectory() as d:
        script = os.path.join(d, 'script.ps1')
        with open(script, 'w', encoding='utf-8') as f:
            f.write(text)
        r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File', script, *args], capture_output=True,
                           text=True, timeout=120)
    if r.returncode:
        raise AssertionError(r.stdout + r.stderr)
    return json.loads(r.stdout)


@unittest.skipUnless(shutil.which('pwsh'), 'pwsh is not installed')
class Reporter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'wsl.exe'), 'w') as f:
                f.write(WSL)
            os.chmod(os.path.join(d, 'wsl.exe'), 0o755)
            cls.got = pwsh(RULES, SOURCE, d)

    def test_the_rules_as_windows_compiler_takes_them(self):
        got = self.got
        self.assertEqual(got['games'], [True] * 5)
        self.assertEqual(got['notGames'], [False] * 5)
        self.assertEqual(got['windows'], [True, True, True, False])
        self.assertEqual(got['full'], [True] * 3)
        self.assertEqual(got['notFull'], [False] * 5)
        self.assertEqual(got['both'], ['free', 'unknown', 'in use'])
        wsl, ssh = (s.split('|') for s in got['sends'])
        self.assertEqual((wsl[0], wsl[2]), ('wsl.exe', 'agents'))
        self.assertTrue(wsl[1].endswith('/sbin/pc-agents give-way'))
        self.assertTrue(ssh[0] == 'ssh.exe' and 'BatchMode=yes' in ssh[1] and ssh[1].endswith(' -p 2222 me@host'))
        self.assertEqual(got['refused'], ['refused'] * 4)
        self.assertEqual(got['below'], [12, 13])          # never T3 itself, its window, or another program's

    def test_a_running_distro_is_found_whatever_wsl_utf8_says_and_a_missing_one_has_a_reason(self):
        self.assertEqual(self.got['distros'], ['|the distro is not one of the 2 that run for this Windows user'] * 2)
        self.assertEqual(self.got['listFails'], 'listing the distros ended with code 255')

    def test_the_log_says_when_the_last_one_was_killed_and_has_a_limit(self):
        self.assertEqual(self.got['log'], ['start, version v1', 'end: sign-out', 'start, version v2',
                                           'start, version v3; the last one did not end normally'])
        self.assertEqual(self.got['logs'], [False, True])          # pc-in-use.log, and the one before it

    def test_shell_rules_are_distinguishable(self):
        self.assertEqual(self.got['shell'], ['unknown Unreadable', 'unknown NotPresent', 'in use Busy',
                                            'in use Direct3D', 'in use Presentation'] + ['free Clear'] * 3 +
                         ['unknown Unreadable'])

    def test_excepted_full_screen_with_busy_is_free(self):
        self.assertEqual(self.got['excepted'], 'free Clear')

    def test_desktop_exceptions_need_no_config(self):
        self.assertEqual(self.got['defaults'], ['free Clear'] * 3)

    def test_background_game_process_still_counts(self):
        self.assertEqual(self.got['process'], 'in use GameProcess')

    def test_background_engine_still_counts(self):
        self.assertEqual(self.got['engine'], 'in use GameWindow')

    def test_another_full_screen_window_still_counts(self):
        self.assertEqual(self.got['otherFull'], 'in use FullScreen')

    def test_direct3d_still_counts(self):
        self.assertEqual(self.got['direct'], 'in use Direct3D')

    def test_presentation_still_counts(self):
        self.assertEqual(self.got['presentation'], 'in use Presentation')

    def test_busy_counts_for_unknown_or_unreadable_foreground(self):
        self.assertEqual(self.got['busy'], ['in use Busy'] * 2)

    def test_locked_free_is_opt_in(self):
        self.assertEqual(self.got['off'], 'unknown Locked')
        self.assertEqual(self.got['explicitOff'], 'unknown ScreenSaver')

    def test_confirmed_console_lock_can_be_free(self):
        self.assertEqual(self.got['locked'], 'free Locked')

    def test_confirmed_screen_saver_can_be_free_without_locking(self):
        self.assertEqual(self.got['saver'], 'free ScreenSaver')

    def test_not_present_alone_cannot_prove_a_lock(self):
        self.assertEqual(self.got['unproved'], 'unknown NotPresent')

    def test_unreadable_or_mismatched_session_never_frees_the_pc(self):
        self.assertEqual(self.got['ambiguous'], ['unknown Unreadable'] * 6)

    def test_another_user_blocks_work(self):
        self.assertEqual(self.got['other'], 'unknown OtherUser')

    def test_unreadable_user_path_blocks_locked_work(self):
        self.assertEqual(self.got['protected'], 'unknown Unreadable')

    def test_protected_system_service_does_not_block_locked_work(self):
        self.assertEqual(self.got['system'], 'free Locked')

    def test_incomplete_game_scan_blocks_work(self):
        self.assertEqual(self.got['failure'], 'unknown Unreadable')

    def test_unreadable_shell_blocks_work(self):
        self.assertEqual(self.got['shellFailure'], 'unknown Unreadable')

    def test_locked_with_store_game_is_in_use(self):
        self.assertEqual(self.got['store'], 'in use GameProcess')

    def test_locked_with_listed_game_is_in_use(self):
        self.assertEqual(self.got['listed'], 'in use GameProcess')

    def test_locked_with_engine_window_is_in_use(self):
        self.assertEqual(self.got['lockedEngine'], 'in use GameWindow')

    def test_screen_saver_with_engine_window_is_in_use(self):
        self.assertEqual(self.got['saverEngine'], 'in use GameWindow')

    def test_unlock_restores_normal_window_rules_immediately(self):
        self.assertEqual(self.got['unlock'], ['free Locked', 'in use FullScreen', 'free Clear'])

    def test_only_the_winning_rule_leaves_the_pc(self):
        self.assertEqual(json.loads(self.got['line']), {'v': 1, 'state': 'in use', 'why': 'GameProcess', 'up': 12})


class Source(unittest.TestCase):
    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh is not installed')
    def test_setup_leaves_one_reporter_that_the_task_started(self):
        with tempfile.TemporaryDirectory() as d:
            for folder in ('pc-in-use', 'kit', 'win/Microsoft.NET/Framework64/v4.0.30319'):
                os.makedirs(os.path.join(d, folder))
            for name in ('pc-in-use/config.txt', 'pc-in-use/pc-in-use.running', 'pc-in-use.lnk'):
                open(os.path.join(d, name), 'w').close()
            csc = os.path.join(d, 'win/Microsoft.NET/Framework64/v4.0.30319/csc.exe')
            with open(csc, 'w') as f:                              # what it builds is a program that ends well
                f.write('#!/bin/sh\nfor a; do case $a in /out:*) printf "#!/bin/sh\\n" >"${a#/out:}"; chmod +x "${a#/out:}";; esac; done\n')
            os.chmod(csc, 0o755)
            shutil.copy(SOURCE, os.path.join(d, 'kit'))
            with open(SETUP) as f:
                setup = f.read()
            for real, fake in (("[Environment]::GetFolderPath('Startup')", '$env:LOCALAPPDATA'),
                               ('[Security.Principal.WindowsIdentity]::GetCurrent().User.Value', "'S-1-5-21-7'")):
                self.assertEqual(setup.count(real), 1)
                setup = setup.replace(real, fake)
            with open(os.path.join(d, 'kit', 'setup.ps1'), 'w') as f:
                f.write(setup)
            got = pwsh(WINDOWS, os.path.join(d, 'kit', 'setup.ps1'), d)
        self.assertEqual((got['refused']['end'], got['refused']['reporters'], got['refused']['shortcut'], got['refused']['log']),
                         ('refused', 1, True, []))                 # no task: what was there goes on
        for run, stops in (('first', 1), ('again', 2)):
            with self.subTest(run):
                self.assertEqual((got[run]['end'].strip(), got[run]['reporters'], got[run]['all'], got[run]['shortcut']),
                                 ('The reporter runs', 1, 2, False))
                self.assertEqual(got[run]['said'], ['task'])
                self.assertEqual(got[run]['log'], ['end: stopped by setup'] * stops)
                self.assertNotIn('pc-in-use.running', got[run]['files'])
        self.assertEqual(got['task'], ['PT1M', 'IgnoreNew', 'PT0S', 'InteractiveToken', 'LeastPrivilege', 'S-1-5-21-7',
                                       os.path.join(d, 'pc-in-use/pc-in-use.exe')])
        self.assertEqual((got['gone']['reporters'], got['gone']['all']), (0, 1))
        self.assertLessEqual(set(got['gone']['files']), {'config.txt'})

    def test_the_source_sends_no_name_and_the_setup_parses(self):
        with open(SOURCE, encoding='utf-8') as f:
            code = f.read()
        self.assertNotRegex(code, r'GetWindowText|SetForegroundWindow|SetWindowsHook|runas')
        self.assertEqual(re.findall(r'\.Send\((.*)\);', code), ['Line(state, reason, (long)GetTickCount64())'])
        self.assertNotRegex(code, r'(Say|End)\(.*(Message|to\[[01]\]|Why)')        # nor does its log
        with open(SETUP, 'rb') as f:
            raw = f.read()
        self.assertTrue(raw.isascii())                    # Windows PowerShell 5.1 reads a file without a BOM as ANSI
        if shutil.which('pwsh'):
            r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-Command',
                                '$e = $null; [void][Management.Automation.Language.Parser]::ParseFile($env:F, [ref]$null, [ref]$e); $e; exit $e.Count'],
                               capture_output=True, text=True, env={**os.environ, 'F': SETUP})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
