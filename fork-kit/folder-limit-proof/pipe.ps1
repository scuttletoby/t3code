# One named pipe that only this user and one AppContainer may open. Answers each line once.
param([string]$Name, [string]$Sid)
$ErrorActionPreference = 'Stop'
$security = New-Object System.IO.Pipes.PipeSecurity
foreach ($id in @([System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value, $Sid)) {
  $who = New-Object System.Security.Principal.SecurityIdentifier($id)
  $security.AddAccessRule((New-Object System.IO.Pipes.PipeAccessRule($who, 'ReadWrite', 'Allow')))
}
$pipe = New-Object System.IO.Pipes.NamedPipeServerStream($Name, 'InOut', 1, 'Byte', 'Asynchronous', 4096, 4096, $security)
[Console]::Out.WriteLine('ready')
$pipe.WaitForConnection()
$reader = New-Object System.IO.StreamReader($pipe)
$line = $reader.ReadLine()
$bytes = [System.Text.Encoding]::UTF8.GetBytes("host-answer:$line")
$pipe.Write($bytes, 0, $bytes.Length)
$pipe.Flush()
Start-Sleep -Seconds 5
