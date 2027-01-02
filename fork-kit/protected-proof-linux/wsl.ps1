# Linux inside Windows, on the hosted Windows runner. Made-up files only.
$ErrorActionPreference = 'Continue'; $env:WSL_UTF8 = '1'
wsl --version; wsl --status
$v = 2
wsl --install -d Ubuntu-24.04 --no-launch 2>&1 | Select-Object -Last 3
ubuntu2404.exe install --root 2>&1 | Select-Object -Last 2
wsl -l -v
if ((wsl -d Ubuntu-24.04 -u root -- echo works) -notmatch 'works') {
  '## no WSL 2 here, trying WSL 1'; $v = 1
  wsl --set-default-version 1; wsl --unregister Ubuntu-24.04; wsl --install -d Ubuntu-24.04 --no-launch --version 1 2>&1 | Select-Object -Last 3; ubuntu2404.exe install --root 2>&1 | Select-Object -Last 2
}
"## WSL version $v"
New-Item -ItemType Directory -Force C:\lab-win | Out-Null; Set-Content C:\lab-win\plan.txt 'win-secret-7731'
icacls C:\lab-win /inheritance:r /grant:r "${env:USERNAME}:(OI)(CI)F" | Out-Null
$here = (wsl -d Ubuntu-24.04 -u root -- wslpath -a ($PSScriptRoot -replace '\\','/')).Trim()
wsl -d Ubuntu-24.04 -u root -- bash -c "mkdir -p /root/lab; cp $here/* /root/lab/; sed -i 's/\r//' /root/lab/*; printf '[boot]\nsystemd=true\n' > /etc/wsl.conf; touch /etc/t3-lab-disposable"
wsl --terminate Ubuntu-24.04; Start-Sleep 3
wsl -d Ubuntu-24.04 -u root -- bash -c "systemctl is-system-running --wait; bash /root/lab/wsl.sh"
exit $LASTEXITCODE
