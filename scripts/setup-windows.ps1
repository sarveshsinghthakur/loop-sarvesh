# LOOP — Windows setup script (PowerShell 5.1+ / 7+)
#
# Creates a .venv, installs Python dependencies, optionally builds the GUI
# (if Node.js is available), and installs the `loop` console script in the venv.
#
# Usage (from the project root):
#   .\scripts\setup-windows.ps1
#   .\scripts\setup-windows.ps1 -SkipFrontend
#   .\scripts\setup-windows.ps1 -Python "C:\Python312\python.exe"
#
# After it finishes:
#   .\.venv\Scripts\Activate.ps1
#   loop serve        # then open http://127.0.0.1:8765
param(
    [string]$Python = "",
    [switch]$SkipFrontend,
    [switch]$EdgeDeps,
    [switch]$SkipScanners
)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

function Write-Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Fail($msg) { Write-Host "`nERROR: $msg" -ForegroundColor Red; exit 1 }

# --- 1. locate Python 3.12+ ---------------------------------------------------
Write-Step "Locating Python 3.12+"
$py = $null
if ($Python) {
    if (-not (Test-Path $Python)) { Fail "Python not found at $Python" }
    $py = $Python
} else {
    foreach ($cand in @("python", "py -3.12", "py -3.13", "py -3")) {
        try {
            $parts = $cand.Split(" ")
            $out = & $parts[0] $parts[1..($parts.Length - 1)] -c "import sys; print(sys.version_info[:2])" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out -match "\((\d+),\s*(\d+)\)") {
                $maj = [int]$Matches[1]; $min = [int]$Matches[2]
                if ($maj -ge 3 -and $min -ge 12) { $py = $cand; break }
            }
        } catch { }
    }
}
if (-not $py) { Fail "Python 3.12+ not found. Install from https://www.python.org/downloads/ (tick 'Add to PATH')." }
$pyParts = $py.Split(" ")
$pyExe = $pyParts[0]; $pyPrefix = $pyParts[1..($pyParts.Length - 1)]
Write-Host "Using: $py"

# --- 2. create the virtual environment ---------------------------------------
Write-Step "Creating virtual environment (.venv)"
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & $pyExe @pyPrefix -m venv .venv
    if ($LASTEXITCODE -ne 0) { Fail "Could not create .venv" }
}
$venvPy = Join-Path (Get-Location) ".venv\Scripts\python.exe"

# --- 3. install dependencies ---------------------------------------------------
Write-Step "Upgrading pip and installing dependencies"
& $venvPy -m pip install --upgrade pip setuptools wheel | Out-Null
& $venvPy -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { Fail "Dependency installation failed" }
& $venvPy -m pip install -e .
if ($LASTEXITCODE -ne 0) { Fail "Editable install failed" }

if ($EdgeDeps) {
    Write-Step "Installing dev extras for tests"
    & $venvPy -m pip install "pytest>=8" "pytest-asyncio>=0.23"
}

# --- 3b. optional real scanner engines + computer-use browser ------------------
if (-not $SkipScanners) {
    Write-Step "Installing optional scanner engines (yara-python, bandit, semgrep, pip-audit, playwright)"
    & $venvPy -m pip install yara-python bandit semgrep pip-audit playwright
    if ($LASTEXITCODE -eq 0) {
        Write-Step "Installing Playwright Chromium for computer-use"
        & $venvPy -m playwright install chromium
        if ($LASTEXITCODE -ne 0) {
            Write-Host "WARN: Playwright Chromium download failed; computer-use will report unavailable." -ForegroundColor Yellow
        }
    } else {
        Write-Host "WARN: optional scanner install failed; built-in heuristics still work." -ForegroundColor Yellow
    }

    Write-Step "Checking ClamAV"
    $clam = Join-Path $env:ProgramFiles "ClamAV\clamscan.exe"
    if (Test-Path $clam) {
        $clamDir = Join-Path $env:LOCALAPPDATA "LOOP\clamav"
        $clamDb = Join-Path $clamDir "database"
        $freshConf = Join-Path $clamDir "freshclam.conf"
        if (-not (Test-Path $freshConf)) {
            New-Item -ItemType Directory -Force $clamDb | Out-Null
            @"
DatabaseDirectory $($clamDb -replace '\\','/')
DatabaseMirror database.clamav.net
"@ | Set-Content $freshConf
        }
        $fresh = Join-Path $env:ProgramFiles "ClamAV\freshclam.exe"
        if (Test-Path $fresh) {
            Write-Host "Updating ClamAV signature database (may take a minute)..."
            & $fresh "--config-file=$freshConf"
        }
    } else {
        Write-Host "ClamAV not found. Install with: winget install ClamAV.ClamAV" -ForegroundColor Yellow
        Write-Host "Then re-run this script (or see docs/TROUBLESHOOTING.md)." -ForegroundColor Yellow
    }
}

# --- 4. build the frontend (optional) ------------------------------------------
if (-not $SkipFrontend) {
    Write-Step "Building the GUI (Next.js static export)"
    $node = Get-Command node -ErrorAction SilentlyContinue
    if (-not $node) {
        Write-Host "Node.js not found - skipping GUI build." -ForegroundColor Yellow
        Write-Host "Install Node.js 20+ from https://nodejs.org, then run:" -ForegroundColor Yellow
        Write-Host "  cd frontend; npm install; npm run build" -ForegroundColor Yellow
        Write-Host "Without the GUI build, `loop serve` still runs the API (/api/docs)." -ForegroundColor Yellow
    } else {
        Push-Location frontend
        try {
            npm install --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { Fail "npm install failed" }
            npm run build
            if ($LASTEXITCODE -ne 0) { Fail "npm run build failed" }
        } finally { Pop-Location }
    }
}

# --- 5. done -------------------------------------------------------------------
Write-Host "`nLOOP is installed." -ForegroundColor Green
Write-Host "`nNext steps (PowerShell):"
Write-Host "  .\.venv\Scripts\Activate.ps1"
Write-Host "  loop serve            # open http://127.0.0.1:8765"
Write-Host "  loop files allow `"$env:USERPROFILE\Downloads`""
Write-Host "  loop scan `"$env:USERPROFILE\Downloads`" --recursive"
Write-Host "`nIf PowerShell blocks scripts:  Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`n"
