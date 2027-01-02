# Linux inside Windows, on the hosted Windows runner: only that it refuses, with its reason, and changes nothing.
$ErrorActionPreference = 'Continue'; $env:WSL_UTF8 = '1'
wsl --install -d Ubuntu-24.04 --no-launch 2>&1 | Select-Object -Last 3
if ((wsl -d Ubuntu-24.04 -u root -- echo works) -notmatch 'works') {
  '## no WSL 2 here, trying WSL 1'; wsl --set-default-version 1; wsl --unregister Ubuntu-24.04; wsl --install -d Ubuntu-24.04 --no-launch --version 1 2>&1 | Select-Object -Last 3
}
$program = (Resolve-Path "$PSScriptRoot\..\..\apps\server\src\fork\protectedLinux\program.raw.py").Path
$here = (wsl -d Ubuntu-24.04 -u root -- wslpath -a ($program -replace '\\','/')).Trim()
wsl -d Ubuntu-24.04 -u root -- bash -c "printf '[boot]\nsystemd=true\n' > /etc/wsl.conf; useradd -m p; mkdir /home/p/x; chown p /home/p/x; tr -d '\r' < '$here' > /root/program.py"
wsl --terminate Ubuntu-24.04; Start-Sleep 3
$out = wsl -d Ubuntu-24.04 -u root -- bash -c "uname -r; cat /proc/1/comm; python3 -I /root/program.py setup --person p --account codex/codex /home/p/x; ls -d /etc/t3code /var/lib/t3code-free; id t3-free-time"
$out; if (($out -join "`n") -match 'kind-not-built.*WSL' -and ($out -join "`n") -notmatch 'uid=') { exit 0 } else { exit 1 }
