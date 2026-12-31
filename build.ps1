param([Parameter(Mandatory=$true)][string]$Output,[switch]$PrepareLock)
$ErrorActionPreference='Stop'
$compiler=Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (!(Test-Path -LiteralPath $compiler -PathType Leaf)) {throw 'Requires Framework64 csc'}
$flags=@()
if ($PrepareLock) {$flags+='--prepare-lock'}
& python -I -B -X utf8 (Join-Path $PSScriptRoot 'build.py') $Output --compiler $compiler @flags
if ($LASTEXITCODE -ne 0) {throw "Build failed ($LASTEXITCODE)"}

