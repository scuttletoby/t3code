# In the disposable virtual machine: first start sets up, second start (nobody signed in) only collects what the person's own start-up task did.
$env:GITHUB_ACTIONS = "1"; $log = "C:\lab-tools\driver.log"; $node = "C:\lab-tools\node\node.exe"
"$(Get-Date -Format s) start, boot $((Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToString('s')), signed in: $(quser 2>&1 | Out-String)" | Add-Content $log
if (-not (Test-Path C:\lab-tools\second)) {
  Start-Sleep 20; & $node C:\lab-tools\account\service.mjs boot1 *> C:\lab-tools\boot1.log
  Remove-Item C:\lab-work\phase.txt; Get-ChildItem C:\T3FreeTime\out | Remove-Item -Force
  New-Item C:\lab-tools\second | Out-Null; "$(Get-Date -Format s) restart" | Add-Content $log; shutdown /r /t 3 /f
} else {
  for ($i = 0; $i -lt 240 -and -not (Test-Path C:\lab-work\out-boot.txt); $i++) { Start-Sleep 1 }
  "$(Get-Date -Format s) answer there: $(Test-Path C:\lab-work\out-boot.txt); tasks: $((Get-ScheduledTask LabWork, T3FreeTime | ForEach-Object { $_.TaskName + ' ' + $_.State }) -join ', '); last $((Get-ScheduledTaskInfo LabWork).LastTaskResult)" | Add-Content $log
  shutdown /s /t 3 /f
}
