# Shared by the standard skill launcher and the legacy render-visio command.
function Resolve-VisioPython {
    $attempts = [Collections.Generic.List[string]]::new()
    # ASCII JSON transports the actual executable path across Windows PowerShell code pages.
    $probe = "import json,sys; print(json.dumps(['visio-python',sys.executable,list(sys.version_info[:3])]))"
    function Test-Interpreter($commandPath, [string[]]$selector) {
        try {
            $raw = & $commandPath @selector -I -B -S -c $probe 2>$null
            if ($LASTEXITCODE -eq 0) {
                $data = ConvertFrom-Json -InputObject ($raw -join "`n") -ErrorAction Stop
                if ($data.Count -eq 3 -and $data[0] -eq 'visio-python') {
                    $version = $data[2] -join '.'
                    $attempts.Add("$commandPath $selector -> $version")
                    if ($data[2][0] -eq 3 -and $data[2][1] -ge 11 -and
                        [IO.File]::Exists($data[1])) {
                        return [pscustomobject]@{status='READY'; executable=$data[1]; version=$version}
                    }
                    return
                }
            }
        } catch {
            # Launch failures and Windows Store placeholders do not identify an interpreter.
        }
        $attempts.Add("$commandPath $selector -> no usable interpreter response")
    }

    # Both generations of the Windows launcher can install runtimes on demand.
    # Disable that behavior only for these probes and restore the caller's settings.
    $saved = @{}
    foreach ($key in 'PYTHON_MANAGER_AUTOMATIC_INSTALL','PYLAUNCHER_ALLOW_INSTALL','PYLAUNCHER_ALWAYS_INSTALL') {
        $saved[$key] = [Environment]::GetEnvironmentVariable($key)
    }
    try {
        $env:PYTHON_MANAGER_AUTOMATIC_INSTALL = 'false'
        [Environment]::SetEnvironmentVariable('PYLAUNCHER_ALLOW_INSTALL', $null)
        [Environment]::SetEnvironmentVariable('PYLAUNCHER_ALWAYS_INSTALL', $null)
        foreach ($name in 'python.exe','py.exe') {
            foreach ($app in @(Get-Command $name -CommandType Application -All -ErrorAction SilentlyContinue)) {
                if ($name -eq 'python.exe') {
                    $selected = Test-Interpreter $app.Source @()
                } else {
                    $selected = Test-Interpreter $app.Source @('-3')
                    if (-not $selected) {
                        # A configured older default may hide another registered runtime.
                        try { $runtimes = & $app.Source -0p 2>$null } catch { $runtimes = @() }
                        foreach ($runtime in $runtimes) {
                            if ($runtime -match '^\s*(-(?:V:)?\S+)\s+') {
                                $selected = Test-Interpreter $app.Source @($Matches[1])
                                if ($selected) { break }
                            }
                        }
                    }
                }
                if ($selected) { return $selected }
            }
        }
    } finally {
        foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key]) }
    }
    [pscustomobject]@{
        status='MISSING'; component='Python'; required='Python 3.11 or later in the 3.x series'
        attempts=$attempts.ToArray()
        repair='Install Python from python.org with Add to PATH, or run: winget install --exact --id Python.Python.3.14'
        verify='Open a new PowerShell and run the selected Python with -B scripts/run.py check core from the skill directory.'
    }
}
