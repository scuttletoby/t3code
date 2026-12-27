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
Add-Type -Path $args[0] -CompilerOptions '-langversion:5' -IgnoreWarnings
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
$out.sends = @($c.Sends | ForEach-Object { $_ -join '|' })
$out.refused = @('gmae x', 'game', 'wsl a -- evil', 'lockedfree maybe' | ForEach-Object { try { [void][PcInUse]::Read(@($_)); 'taken' } catch { 'refused' } })
# T3 (10) runs its window (11) and a shell (12) with a build (13); 20 is someone's own shell; 30 says its parent is 12,
# but started before it: an old number.
$parents = [System.Collections.Generic.Dictionary[int, int]]::new(); $names = [System.Collections.Generic.Dictionary[int, string]]::new()
foreach ($x in @(@(1, 0, 'explorer', 1), @(10, 1, 't3 code', 5), @(11, 10, 't3 code', 6), @(12, 10, 'bash', 7), @(13, 12, 'java', 8), @(20, 1, 'bash', 9), @(30, 12, 'old', 2))) { $parents[$x[0]] = $x[1]; $names[$x[0]] = $x[2] }
$started = [Func[int, long]] { param($p) @{ 1 = 1; 10 = 5; 11 = 6; 12 = 7; 13 = 8; 20 = 9; 30 = 2 }[$p] }
$out.below = @([PcInUse]::Below($parents, $names, $c.Slow, $started) | Sort-Object)
$out | ConvertTo-Json -Depth 4
'''


# setup.ps1's own functions against a made-up Windows: $reporters run after explorer.exe opened the shortcut.
START = r'''
$ErrorActionPreference = 'Stop'
$ast = [Management.Automation.Language.Parser]::ParseFile($args[0], [ref]$null, [ref]$null)
$ast.FindAll({ param($x) $x -is [Management.Automation.Language.FunctionDefinitionAst] }, $false) | ForEach-Object { . ([scriptblock]::Create($_.Extent.Text)) }
$Exe = 'C:\here\pc-in-use.exe'; $Lnk = 'C:\Start Menu\pc-in-use.lnk'
function Start-Sleep { }
function Start-Process($file, $ArgumentList, [switch]$PassThru) { $script:opened += "$file $ArgumentList"; [pscustomobject]@{ Id = 50 } }
function Get-Process($name) { $script:reporters }
function Get-CimInstance { [pscustomobject]@{ ParentProcessId = $script:parent } }
function Try-Start($count, $by) {
  $script:opened = @(); $script:parent = $by
  $script:reporters = @([pscustomobject]@{ Id = 9; Path = 'C:\other\pc-in-use.exe' }) + @(for ($i = 0; $i -lt $count; $i++) { [pscustomobject]@{ Id = 60 + $i; Path = $Exe } })
  try { Start-Reporter; "ok $opened" } catch { $_.Exception.Message.Split(':')[0] }
}
@((Try-Start 1 70), (Try-Start 0 70), (Try-Start 2 70), (Try-Start 1 $PID), (Try-Start 1 50)) | ConvertTo-Json
'''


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
        cls.got = pwsh(RULES, SOURCE)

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
    def test_the_setup_has_the_desktop_start_one_reporter_never_a_child_of_its_own(self):
        child = 'the reporter runs, but may end with this session'
        self.assertEqual(pwsh(START, SETUP), ['ok explorer.exe "C:\\Start Menu\\pc-in-use.lnk"', '0 reporters run, not 1',
                                              '2 reporters run, not 1', child, child])

    def test_the_source_sends_no_name_and_the_setup_parses(self):
        with open(SOURCE, encoding='utf-8') as f:
            code = f.read()
        self.assertNotRegex(code, r'GetWindowText|SetForegroundWindow|SetWindowsHook|runas')
        self.assertEqual(re.findall(r'\.Send\((.*)\);', code), ['Line(state, reason, (long)GetTickCount64())'])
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
