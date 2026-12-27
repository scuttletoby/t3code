<#
.SYNOPSIS
  clock kit: runs set-w32time.ps1 from each state a Windows host can be in when the script runs again, and checks
  every run exits 0 and leaves w32time running with the kit's settings. It changes this host's w32time: run it
  only on a throwaway Windows machine (the Fork kit Windows workflow runs it on a GitHub-hosted runner), elevated.

.DESCRIPTION
  The states, in order: a first run (trigger start, manual start, running); a second run (no trigger left); w32time
  stopped; w32time running; a run that stopped half-way (no trigger, start still manual, stopped); and settings
  already in but w32time stopped (automatic start, no trigger). After each run it checks: exit 0, w32time Running,
  start Automatic, no trigger, the peers (manual, NTP) and the poll values. Not the clock offset: a runner's NTP
  may not settle. Exits 1 if any run fails a check.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File check-set-w32time.ps1
#>
[CmdletBinding()]
param(
  # Empty: the kit's windows\set-w32time.ps1. Resolved below, not here: Windows PowerShell 5.1 leaves $PSScriptRoot
  # empty in a param default under powershell -File.
  [string]$Script = ''
)
$ErrorActionPreference = 'Stop'
if (-not $Script) {
  $kit = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
  $Script = Join-Path (Join-Path $kit 'windows') 'set-w32time.ps1'
}
if (-not (Test-Path -LiteralPath $Script)) {
  [Console]::Error.WriteLine("check-set-w32time: no script at '$Script'")
  exit 1
}
$peers = 'time.cloudflare.com,0x9 time.windows.com,0x9'

function Invoke-Sc([string[]]$Arguments) {
  $ErrorActionPreference = 'Continue'
  $out = & sc.exe @Arguments 2>&1 | ForEach-Object { "$_" } | Out-String
  if ($LASTEXITCODE -ne 0) { throw "sc.exe $($Arguments -join ' ') failed (exit $LASTEXITCODE): $($out.Trim())" }
  return $out
}

function Get-TriggerCount {
  $out = Invoke-Sc @('qtriggerinfo', 'w32time')
  return ([regex]::Matches($out, '[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}')).Count
}

function Set-Stopped {
  Stop-Service w32time -Force
  (Get-Service w32time).WaitForStatus('Stopped', [TimeSpan]::FromSeconds(60))
}

function Set-Running {
  Start-Service w32time
  (Get-Service w32time).WaitForStatus('Running', [TimeSpan]::FromSeconds(60))
}

function Get-Value([string]$Key, [string]$Name) {
  return (Get-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\W32Time\$Key" -Name $Name).$Name
}

# Each case: how to set the start state, and what that state must be before the run (so the case tests what it says)
$cases = @(
  @{ Name = 'first run: trigger start, manual start, running'
     Arrange = {
       Invoke-Sc @('config', 'w32time', 'start=', 'demand') | Out-Null
       Invoke-Sc @('triggerinfo', 'w32time', 'start/domainjoin', 'stop/domainleave') | Out-Null
       if ("$((Get-Service w32time).Status)" -ne 'Running') { Set-Running }
     }
     Expect = { (Get-TriggerCount) -gt 0 -and "$((Get-Service w32time).StartType)" -eq 'Manual' } },
  @{ Name = 'second run: no trigger left'
     Arrange = { }
     Expect = { (Get-TriggerCount) -eq 0 } },
  @{ Name = 'w32time stopped'
     Arrange = { Set-Stopped }
     Expect = { "$((Get-Service w32time).Status)" -eq 'Stopped' } },
  @{ Name = 'w32time running'
     Arrange = { if ("$((Get-Service w32time).Status)" -ne 'Running') { Set-Running } }
     Expect = { "$((Get-Service w32time).Status)" -eq 'Running' } },
  @{ Name = 'stopped half-way: no trigger, start still manual, stopped'
     Arrange = { Invoke-Sc @('config', 'w32time', 'start=', 'demand') | Out-Null; Set-Stopped }
     Expect = {
       (Get-TriggerCount) -eq 0 -and "$((Get-Service w32time).StartType)" -eq 'Manual' -and
         "$((Get-Service w32time).Status)" -eq 'Stopped'
     } },
  @{ Name = 'settings already in, stopped: no trigger, automatic start'
     Arrange = { Set-Stopped }
     Expect = {
       (Get-TriggerCount) -eq 0 -and "$((Get-Service w32time).StartType)" -eq 'Automatic' -and
         "$((Get-Service w32time).Status)" -eq 'Stopped' -and (Get-Value 'Parameters' 'NtpServer') -eq $peers
     } }
)

$failed = 0
$rows = @()
foreach ($case in $cases) {
  Write-Output ''
  Write-Output "=== $($case.Name)"
  $problems = @()
  & $case.Arrange
  if (-not (& $case.Expect)) {
    $problems += 'the start state is not the one this case names'
  }
  Write-Output "before: $((Get-Service w32time).Status), start $((Get-Service w32time).StartType), triggers $(Get-TriggerCount)"
  $ErrorActionPreference = 'Continue'
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Script 2>&1 | ForEach-Object { "  | $_" }
  $code = $LASTEXITCODE
  $ErrorActionPreference = 'Stop'
  $svc = Get-Service w32time
  $after = [ordered]@{
    'exit code'           = $code
    'status'              = "$($svc.Status)"
    'start'               = "$($svc.StartType)"
    'triggers'            = Get-TriggerCount
    'NtpServer'           = Get-Value 'Parameters' 'NtpServer'
    'Type'                = Get-Value 'Parameters' 'Type'
    'SpecialPollInterval' = Get-Value 'TimeProviders\NtpClient' 'SpecialPollInterval'
    'MinPollInterval'     = Get-Value 'Config' 'MinPollInterval'
    'MaxPollInterval'     = Get-Value 'Config' 'MaxPollInterval'
  }
  $want = [ordered]@{
    'exit code' = 0; 'status' = 'Running'; 'start' = 'Automatic'; 'triggers' = 0; 'NtpServer' = $peers; 'Type' = 'NTP'
    'SpecialPollInterval' = 1024; 'MinPollInterval' = 6; 'MaxPollInterval' = 10
  }
  foreach ($k in $want.Keys) {
    if ("$($after[$k])" -ne "$($want[$k])") { $problems += "$k is '$($after[$k])', not '$($want[$k])'" }
  }
  Write-Output "after: $(($after.Keys | ForEach-Object { "$_ $($after[$_])" }) -join '; ')"
  if ($problems) {
    $failed++
    foreach ($p in $problems) { Write-Output "FAILED: $p" }
  } else {
    Write-Output 'ok'
  }
  $rows += "| $($case.Name) | $code | $($after['status']) | $($after['start']) | $($after['triggers']) | $(if ($problems) { 'FAILED' } else { 'ok' }) |"
}

if ($env:GITHUB_STEP_SUMMARY) {
  @('| Case | Exit | w32time | Start | Triggers | Result |', '| --- | --- | --- | --- | --- | --- |') + $rows |
    Out-File -FilePath $env:GITHUB_STEP_SUMMARY -Append -Encoding utf8
}
Write-Output ''
if ($failed) {
  Write-Output "check-set-w32time: $failed of $($cases.Count) runs FAILED"
  exit 1
}
Write-Output "check-set-w32time: all $($cases.Count) runs ok"
exit 0
