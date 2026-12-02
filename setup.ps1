[CmdletBinding()]
param([string] $Python)

$ErrorActionPreference = 'Stop'
$envPath = Join-Path $PSScriptRoot '.venv'
$envPython = Join-Path $envPath 'Scripts\python.exe'
$versionTest = 'import sys, struct, platform; sys.exit(0 if sys.version_info >= (3, 10) and sys.platform == "win32" and struct.calcsize("P") == 8 and platform.machine().lower() in ("amd64", "x86_64") else 1)'

function Test-CompatiblePython([string] $Executable) {
    if (-not $Executable) { return $false }
    # Use stdin so the same probe works under Windows PowerShell 5.1 and PowerShell 7.
    $versionTest | & $Executable -
    return $LASTEXITCODE -eq 0
}

if (Test-Path -LiteralPath $envPython -PathType Leaf) {
    if (-not (Test-CompatiblePython $envPython)) {
        throw 'The existing .venv needs Python 3.10 or newer for Windows x64. Use a fresh extract or move that environment first.'
    }
} else {
    if (-not $Python) {
        $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
        if ($launcher) {
            # winsdk has wheels through Python 3.12; prefer versions that support OCR.
            foreach ($version in @('-3.12', '-3.11', '-3.10', '-3')) {
                $resolved = & {
                    $ErrorActionPreference = 'Continue'
                    & $launcher.Source $version -c 'import sys; print(sys.executable)' 2>$null
                }
                if ($resolved -and (Test-CompatiblePython $resolved)) {
                    $Python = $resolved
                    break
                }
            }
        }
        if (-not $Python) {
            $candidate = Get-Command python.exe -ErrorAction SilentlyContinue
            if ($candidate) { $Python = $candidate.Source }
        }
    }
    if (-not (Test-CompatiblePython $Python)) {
        throw 'Install 64-bit CPython 3.12 for Windows x64, or pass -Python "path\to\python.exe". Python 3.10+ supports plan-based editing.'
    }
    & $Python -m venv $envPath
    if ($LASTEXITCODE -ne 0) { throw 'Python could not create the local .venv.' }
}
& $envPython -m pip install --disable-pip-version-check -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Package installation failed. Fix the reported error and rerun setup.' }
& $envPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'The installed Python packages have conflicting dependencies.' }
Write-Host 'Ready. Run .\delta-cut.cmd --help to see the editing options.'
