# Run as the interactive account that owns the provider profiles.
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory, Position=0)]
    [ValidateSet('Install', 'Capture', 'Monitor')]
    [string] $Action,
    [Parameter(Mandatory, Position=1)] [string] $Store,
    [Parameter(Mandatory, Position=2)] [string] $Config,
    [Parameter(Mandatory, Position=3)] [string] $Python,
    [switch] $Notify
)

$ErrorActionPreference = 'Stop'
[System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = 'BelowNormal'
$tool = Join-Path (Split-Path -Parent $PSScriptRoot) 'bin\provider-archive'

if ($Action -eq 'Monitor') {
    try {
        $report = & $Python -IB $tool status $Store $Config
        if ($LASTEXITCODE -eq 0 -and ($report | ConvertFrom-Json).ok -eq 1) {
            Write-Output 'GREEN'
            exit 0
        }
    } catch {
        # A missing interpreter or unreadable report must also alert.
    }
    Write-Output 'RED'
    if ($Notify) {
        $shell = New-Object -ComObject WScript.Shell
        $null = $shell.Popup('Check the capture task and its receipt. Coverage is missing, incomplete or overdue.',
            30, 'Provider archive RED', 16)
    }
    exit 1
}

if ($Action -eq 'Capture') {
    $settings = Get-Content -LiteralPath $Config -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($process in $settings.deferWhileRunning) {
        if (Get-Process -Name $process -ErrorAction SilentlyContinue) {
            Write-Output '{"deferred":1}'
            exit 0
        }
    }
    & $Python -IB $tool after-drain $Store $Config
    exit $LASTEXITCODE
}

$Store = (Get-Item -LiteralPath $Store).FullName
$Config = (Get-Item -LiteralPath $Config).FullName
$Python = (Get-Item -LiteralPath $Python).FullName
& $Python -IB $tool --help | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Use an absolute path to Python 3.14 or newer.' }

$user = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-ScheduledTaskPrincipal -UserId $user.Name -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Priority 7 -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$shell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user.Name
foreach ($phase in 'Capture', 'Monitor') {
    $minutes = if ($phase -eq 'Capture') { 15 } else { 5 }
    $start = if ($phase -eq 'Capture') { 1 } else { 5 }
    $timer = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes($start) `
        -RepetitionInterval (New-TimeSpan -Minutes $minutes)
    $arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -File "{0}" {1} "{2}" "{3}" "{4}"' -f `
        $PSCommandPath, $phase, $Store, $Config, $Python
    if ($phase -eq 'Monitor') { $arguments += ' -Notify' }
    $command = New-ScheduledTaskAction -Execute $shell -Argument $arguments
    $task = New-ScheduledTask -Action $command -Settings $settings -Principal $principal -Trigger $logon,$timer
    $name = "Provider archive $phase $($user.User.Value)"
    if ($PSCmdlet.ShouldProcess($name, 'Register scheduled task')) {
        Register-ScheduledTask -TaskName $name -InputObject $task -Force
    }
}
