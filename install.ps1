# LOOP installer (Windows PowerShell)
# Usage: irm https://raw.githubusercontent.com/sarveshsinghthakur/loop-sarvesh/main/install.ps1 | iex

$ErrorActionPreference = 'Stop'
$RepoUrl = 'https://github.com/sarveshsinghthakur/loop-sarvesh'
$PypiPkg = 'loop-sarvesh'

Write-Host '==> Installing LOOP (autonomous AI agent)' -ForegroundColor Cyan

$python = $null
foreach ($c in @('python', 'python3', 'py')) {
    if (Get-Command $c -ErrorAction SilentlyContinue) { $python = $c; break }
}
if (-not $python) {
    Write-Host 'Python 3.12+ is required. Install from https://www.python.org/downloads/ and re-run.' -ForegroundColor Red
    exit 1
}
$pyver = & $python -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")'
Write-Host "Found Python $pyver"

if (-not (& $python -m pip --version 2>$null)) {
    Write-Host 'pip not found; attempting ensurepip...'
    & $python -m ensurepip --upgrade
    if ($LASTEXITCODE -ne 0) { Write-Host 'pip unavailable. Install pip and re-run.' -ForegroundColor Red; exit 1 }
}

Write-Host "==> Installing $PypiPkg from PyPI" -ForegroundColor Cyan
& $python -m pip install --upgrade $PypiPkg
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host ''
Write-Host '==> Done. Start LOOP:' -ForegroundColor Green
Write-Host '    loop            # interactive terminal agent'
Write-Host '    loop --gui      # local web GUI at http://127.0.0.1:8765'
Write-Host ''
Write-Host "Docs: $RepoUrl"
Write-Host 'Website: https://loop-agentic-ai.vercel.app/'
