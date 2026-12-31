param([Parameter(Mandatory)][string]$Output,[string]$Archives)
$ErrorActionPreference='Stop'
if ($PSVersionTable.PSVersion.Major -lt 7 -or !$IsWindows -or [Runtime.InteropServices.RuntimeInformation]::ProcessArchitecture -ne 'X64'){throw 'Requires Windows x64 pwsh 7'}
$csc=Get-Item -LiteralPath "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
Write-Host "pwsh=$($PSVersionTable.PSVersion) csc=$($csc.VersionInfo.FileVersion)"
$opts=@()
if ($PSBoundParameters.ContainsKey('Archives')) {$opts=@('--archives',(Resolve-Path -LiteralPath $Archives -ErrorAction Stop).Path)}
& python -I -B -X utf8 -u "$PSScriptRoot/package.py" $Output @opts
if ($LASTEXITCODE -ne 0) {throw "Offline build failed ($LASTEXITCODE)"}
