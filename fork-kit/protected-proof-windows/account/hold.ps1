Add-Type -AssemblyName System.Windows.Forms, System.Security
Add-Type -TypeDefinition 'using System;using System.Text;using System.Runtime.InteropServices;public static class H{[DllImport("user32")]static extern IntPtr GetProcessWindowStation();[DllImport("user32",CharSet=CharSet.Unicode)]static extern bool GetUserObjectInformation(IntPtr h,int i,StringBuilder b,int n,out int l);public static string Station(){var b=new StringBuilder(300);int l;GetUserObjectInformation(GetProcessWindowStation(),2,b,600,out l);return b.ToString();}}'
"session $((Get-Process -Id $PID).SessionId) station $([H]::Station())"
[IO.File]::WriteAllText("C:\T3FreeTime\station.txt", [H]::Station())
try { [Windows.Forms.Clipboard]::SetText("MARK-SECRET clip"); "clipboard " + [Windows.Forms.Clipboard]::GetText() } catch { "clipboard failed " + $_.Exception.Message }
$m = [IO.MemoryMappedFiles.MemoryMappedFile]::CreateOrOpen("lab-section", 4096); $v = $m.CreateViewAccessor(); $b = [Text.Encoding]::ASCII.GetBytes("MARK-SECRET map"); $v.WriteArray(0, $b, 0, $b.Length)
[IO.File]::WriteAllBytes("C:\T3FreeTime\blob.bin", [Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::ASCII.GetBytes("MARK-SECRET dpapi"), $null, "CurrentUser"))
$f = New-Object Windows.Forms.Form; $f.Text = "MARK-SECRET window"; $null = $f.Handle; $f.Show(); "READY"
while ($true) { [Windows.Forms.Application]::DoEvents(); Start-Sleep -Milliseconds 100 }
