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

function Test-Deferred {
    $settings = Get-Content -LiteralPath $Config -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($process in $settings.deferWhileRunning) {
        if (Get-Process -Name $process -ErrorAction SilentlyContinue) { return $true }
    }
    return $false
}

function Test-Capturing {
    $path = Join-Path $Store 'schedule.lock'
    if (!(Test-Path -LiteralPath $path)) { return $false }
    # Read the byte protected by msvcrt.locking without competing for the lock.
    $stream = [IO.File]::Open($path, 'Open', 'Read', 'ReadWrite')
    try { $null = $stream.ReadByte() }
    catch {
        if (($_.Exception.InnerException.HResult -band 65535) -eq 33) { return $true }
        throw
    } finally { $stream.Dispose() }
    return $false
}

function Get-ArchiveCondition {
    foreach ($file in 'inventory.key', 'originals.sqlite') {
        if (!(Test-Path -LiteralPath (Join-Path $Store $file) -PathType Leaf)) { return 'Store' }
    }
    $report = & $Python -IB $tool status $Store $Config | ConvertFrom-Json
    if ($report.incomplete) { return 'Incomplete' }
    if ($report.retry -ge 3) { return 'RetriesExhausted' }
    if ($report.failed -and $report.error -eq 'FileNotFoundError' -and
        !(Test-Path -LiteralPath (Join-Path $Store 'provider-archive-receipt.json'))) {
        $gap = 'Missing'
    } elseif ($report.stale) { $gap = 'Stale' }
    elseif ($report.retry) { $gap = 'Retry' }
    elseif ($LASTEXITCODE -eq 0 -and $report.ok -eq 1) { $gap = 'Green' }
    else { return 'Failed' }
    if (Test-Capturing) { return 'Running' }
    if ($deferred -and $gap -ne 'Green') { return 'Deferred' }
    return $gap
}

if ($Action -eq 'Monitor') {
    $state = "$Config.monitor.json"
    $previous = $null
    if (Test-Path -LiteralPath $state) {
        try { $previous = Get-Content -LiteralPath $state -Raw | ConvertFrom-Json }
        catch { $previous = $null }
    }
    try {
        $deferred = Test-Deferred
        $condition = Get-ArchiveCondition
    } catch { $condition = 'Failed' }
    if ($condition -eq 'Green') {
        if ($Notify -and (Test-Path -LiteralPath $state)) { Remove-Item -LiteralPath $state }
        Write-Output 'GREEN'
        exit 0
    }

    $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $since = if ($previous.since) { $previous.since } else { $now }
    $outage = if ($previous.outage) { $previous.outage } else { $since }
    $resume = $previous.resume
    $gap = if ($previous.lastMonitor) { $now - $previous.lastMonitor } else { 0 }
    # Exclude time offline from the 24-hour limit. Repeated deferrals still count.
    if ($gap -gt 900) { $outage += $gap }
    if ($gap -gt 900 -or $previous.condition -eq 'Deferred') {
        $since = $now
        $resume = $now
    }
    # Green keeps no state. The PC can be off between a retry receipt and the next monitor run.
    if ($Notify -and !$previous) { $resume = $now }
    $limit = switch ($condition) {
        'Running' { 7200 }
        'Deferred' { 86400 }
        'Retry' { 3600 }
        # The logon triggers can arrive in either order. Allow one capture wake.
        { $Notify -and $_ -in 'Missing', 'Stale' } { 900 }
        default { 0 }
    }
    $start = $since
    if ($condition -eq 'Retry') {
        $path = Join-Path $Store 'provider-archive-receipt.json'
        $written = ([DateTimeOffset](Get-Item -LiteralPath $path).LastWriteTimeUtc).ToUnixTimeSeconds()
        if ($written -gt $outage) { $outage = $written }
        if ($written -gt $since) { $since = $written }
        if ($resume -and $written -lt $resume) {
            $start = $resume
            $limit = 900
        } else { $start = $written }
    }
    $pending = $now -ge $start -and ($now - $start) -lt $limit -and
        $now -ge $outage -and ($now - $outage) -lt 86400
    $problem = if ($condition -in 'Missing', 'Stale', 'Running', 'Deferred') { 'Overdue' } else { $condition }
    $notified = $previous.notified
    if ($Notify) {
        if (!$pending -and !$deferred -and $notified -ne $problem) {
            $shell = New-Object -ComObject WScript.Shell
            $null = $shell.Popup("Check the capture task and its receipt. Archive status: $condition.",
                30, 'Provider archive RED', 16)
            $notified = $problem
        }
        @{
            condition = $condition
            since = $since
            outage = $outage
            lastMonitor = $now
            resume = $resume
            notified = $notified
        } | ConvertTo-Json | Set-Content -LiteralPath $state -Encoding ASCII
    }
    if ($pending) { Write-Output 'PENDING'; exit 0 }
    Write-Output 'RED'
    exit 1
}

if ($Action -eq 'Capture') {
    if (Test-Deferred) {
        Write-Output '{"deferred":1}'
        exit 0
    }
    $result = & $Python -IB $tool after-drain $Store $Config
    Write-Output $result
    $retry = ($result | ConvertFrom-Json).retry
    if ($retry -gt 0 -and $retry -lt 3) { exit 0 }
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
    $arguments = '--headless "{0}" -NoProfile -NonInteractive -File "{1}" {2} "{3}" "{4}" "{5}"' -f `
        $shell, $PSCommandPath, $phase, $Store, $Config, $Python
    if ($phase -eq 'Monitor') { $arguments += ' -Notify' }
    $command = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\conhost.exe" -Argument $arguments
    $task = New-ScheduledTask -Action $command -Settings $settings -Principal $principal -Trigger $logon,$timer
    $name = "Provider archive $phase $($user.User.Value)"
    if ($PSCmdlet.ShouldProcess($name, 'Register scheduled task')) {
        Register-ScheduledTask -TaskName $name -InputObject $task -Force
    }
}
