# ALEX installer for Windows (PowerShell). User level only: no admin rights, nothing outside your user profile.
#
#   powershell -ExecutionPolicy Bypass -File install.ps1              # use this folder, add bin to your user PATH (asks), run setup
#   powershell -ExecutionPolicy Bypass -File install.ps1 -CopyTo "$env:LOCALAPPDATA\alex"
#   ... -NoSetup   skip the setup wizard (run `alex setup` later)
#   ... -Yes       answer yes to the PATH question (setup still asks its own questions)
param(
    [string]$CopyTo = "",
    [switch]$NoSetup,
    [switch]$Yes
)
$ErrorActionPreference = "Stop"

function Ask([string]$Question) {
    if ($Yes) { return $true }
    $reply = Read-Host "$Question [y/N]"
    return $reply -match '^(y|yes)$'
}

# 1. Python 3.9+
$py = $null
foreach ($cand in @(@("py", "-3"), @("python"), @("python3"))) {
    $exe = $cand[0]
    if (Get-Command $exe -ErrorAction SilentlyContinue) {
        $args0 = @()
        if ($cand.Length -gt 1) { $args0 = $cand[1..($cand.Length - 1)] }
        & $exe @args0 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) { $py = $cand; break }
    }
}
if (-not $py) {
    Write-Host "ALEX needs Python 3.9 or newer. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH')"
    Write-Host "or run: winget install Python.Python.3.12   then open a new PowerShell and run this again."
    exit 1
}
$pyExe = $py[0]
$pyArgs = @()
if ($py.Length -gt 1) { $pyArgs = $py[1..($py.Length - 1)] }
$ver = & $pyExe @pyArgs -c "import sys; print(sys.version.split()[0])"
Write-Host "Python: $ver ($pyExe)"

# 2. Where the code lives
$src = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not (Test-Path (Join-Path $src "bin\alex.py"))) {
    Write-Error "install.ps1 must be run from the ALEX folder (git clone it first)."
}
$root = $src
if ($CopyTo) {
    if ((Test-Path $CopyTo) -and (Get-ChildItem $CopyTo -Force | Select-Object -First 1)) {
        Write-Error "$CopyTo exists and is not empty; choose another folder."
    }
    New-Item -ItemType Directory -Force -Path $CopyTo | Out-Null
    Get-ChildItem $src -Force | Where-Object { $_.Name -notin @(".git", "__pycache__", ".pytest_cache") } |
        Copy-Item -Destination $CopyTo -Recurse -Force
    $root = (Resolve-Path $CopyTo).Path
    Write-Host "Copied to $root"
}
$bin = Join-Path $root "bin"

# 3. `alex` on your user PATH
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not $userPath) { $userPath = "" }
$parts = $userPath.Split(";") | Where-Object { $_ -ne "" }
if ($parts -contains $bin) {
    Write-Host "PATH: $bin is already on your user PATH"
} else {
    Write-Host "To run 'alex' from any terminal, $bin must be on your user PATH."
    Write-Host "  The change: [Environment]::SetEnvironmentVariable('Path', <your user PATH> + ';$bin', 'User')"
    if (Ask "Add $bin to your user PATH now?") {
        $new = (($parts + $bin) -join ";")
        [Environment]::SetEnvironmentVariable("Path", $new, "User")
        $env:Path = "$env:Path;$bin"
        Write-Host "Added. New terminals will find 'alex'."
    } else {
        Write-Host "Not changed. You can always run: $bin\alex.cmd"
    }
}

# 4. Setup wizard
if (-not $NoSetup) {
    Write-Host ""
    & $pyExe @pyArgs (Join-Path $bin "alex.py") setup
} else {
    Write-Host "Next: alex setup"
}
