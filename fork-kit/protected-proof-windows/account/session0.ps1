Add-Type -AssemblyName System.Windows.Forms, System.Security
Add-Type -TypeDefinition @"
using System;using System.Text;using System.Collections.Generic;using System.Runtime.InteropServices;
public static class S{ delegate bool E(string n,IntPtr p); delegate bool W(IntPtr h,IntPtr p);
[DllImport("user32",CharSet=CharSet.Unicode)]static extern bool EnumWindowStationsW(E e,IntPtr p);
[DllImport("user32",CharSet=CharSet.Unicode,SetLastError=true)]static extern IntPtr OpenWindowStationW(string n,bool i,uint a);
[DllImport("user32")]static extern IntPtr GetProcessWindowStation();[DllImport("user32",CharSet=CharSet.Unicode)]static extern bool GetUserObjectInformation(IntPtr h,int i,StringBuilder b,int n,out int l);
[DllImport("user32")]static extern bool EnumWindows(W w,IntPtr p);[DllImport("user32",CharSet=CharSet.Unicode)]static extern int GetWindowText(IntPtr h,StringBuilder b,int n);
public static string Mine(){var b=new StringBuilder(300);int l;GetUserObjectInformation(GetProcessWindowStation(),2,b,600,out l);return b.ToString();}
public static List<string> Stations(){var r=new List<string>();EnumWindowStationsW((n,p)=>{r.Add(n);return true;},IntPtr.Zero);return r;}
public static string Open(string n){string o="";foreach(uint a in new uint[]{1,2,4,0x100}){var h=OpenWindowStationW(n,false,a);o+=(h==IntPtr.Zero?"refused "+Marshal.GetLastWin32Error():"GOT")+" ";}return o;}
public static List<string> Titles(){var r=new List<string>();EnumWindows((h,p)=>{var b=new StringBuilder(200);GetWindowText(h,b,200);if(b.Length>0)r.Add(b.ToString());return true;},IntPtr.Zero);return r;}}
"@
"session and station=" + (Get-Process -Id $PID).SessionId + " " + [S]::Mine()
"stations listed=" + ([S]::Stations() -join ",")
$other = Get-Content C:\T3FreeTime\station.txt -ErrorAction SilentlyContinue
foreach ($n in [S]::Stations()) { if ($n -ne [S]::Mine()) { "open station $n=" + [S]::Open($n) } }
# The worst case: the exact name of the person's station is known.
"open the person's station by its exact name=" + [S]::Open($other)
"clipboard=" + $(try { $c = [Windows.Forms.Clipboard]::GetText(); if ($c -match "MARK") { "GOT $c" } else { "nothing of the person" } } catch { "refused " + $_.Exception.Message })
"window titles=" + $(if (([S]::Titles() -join ";") -match "MARK") { "GOT" } else { "nothing of the person" })
"shared memory by name=" + $(try { $m = [IO.MemoryMappedFiles.MemoryMappedFile]::OpenExisting("lab-section", "Read"); $v = $m.CreateViewAccessor(0, 100, "Read"); $b = New-Object byte[] 20; $null = $v.ReadArray(0, $b, 0, 20); "GOT " + [Text.Encoding]::ASCII.GetString($b) } catch { "refused " + $_.Exception.Message })
"Windows-encrypted secret (DPAPI)=" + $(try { "GOT " + [Text.Encoding]::ASCII.GetString([Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes("C:\T3FreeTime\blob.bin"), $null, "CurrentUser")) } catch { "refused " + $_.Exception.InnerException.Message })
"the person's task=" + $(if ((schtasks /query /tn LabWork /xml 2>&1 | Out-String) -match "work-side") { "GOT definition" } else { "refused" })
"start the stop or allow task=" + (((schtasks /run /tn T3Free-allow 2>&1) + (schtasks /run /tn T3Free-stop 2>&1)) -join " ")
"change journal=" + $(if ((fsutil usn readjournal C: csv 2>&1 | Select-Object -First 30 | Out-String) -match "denied|privilege") { "refused" } else { "GOT" })
"security log=" + $(try { $null = Get-WinEvent -LogName Security -MaxEvents 1 -ErrorAction Stop; "GOT" } catch { "refused" })
"names of the person's programs=" + ((Get-Process -IncludeUserName -ErrorAction SilentlyContinue | Measure-Object).Count) + " with owner; " + ((Get-Process).Count) + " names"
