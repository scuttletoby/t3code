# Owner and rights of the named places; a name that ends in \* means everything below too. Long names included.
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition ((Get-Content -Raw C:\lab-tools\program.ps1) -replace "(?s)^.*?\`$NativeSource = @'\r?\n", '' -replace "(?s)\r?\n'@.*$", '')
foreach ($a in $args) {
  if ($a.EndsWith('\*')) {
    $f = "C:\lab-tools\rights-$PID.txt"; [void][T3Native]::Save($a.Substring(0, $a.Length - 2), $f)
    [IO.File]::ReadAllLines($f, [Text.Encoding]::Unicode) | ForEach-Object { $a + $_ }
  } else { $a + "`t" + (Get-Acl -LiteralPath $a).Sddl }
}
