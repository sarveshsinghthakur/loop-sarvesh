#!/usr/bin/env bash
set -euo pipefail

# LOOP installer (Linux / macOS)
# Usage: curl -fsSL https://raw.githubusercontent.com/sarveshsinghthakur/loop-sarvesh/main/install.sh | bash

REPO_URL="https://github.com/sarveshsinghthakur/loop-sarvesh"
PYPI_PKG="loop-sarvesh"

printf '%s\n' "==> Installing LOOP (autonomous AI agent)"

PYTHON=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then PYTHON="$c"; break; fi
done
if [ -z "$PYTHON" ]; then
  printf '%s\n' "Python 3.12+ is required. Install Python from https://www.python.org/downloads/ and re-run." >&2
  exit 1
fi
PYVER=$("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
printf 'Found Python %s\n' "$PYVER"

if ! "$PYTHON" -m pip --version >/dev/null 2>&1; then
  printf '%s\n' "pip not found; attempting ensurepip..."
  "$PYTHON" -m ensurepip --upgrade || { printf '%s\n' "pip unavailable. Install pip and re-run." >&2; exit 1; }
fi

printf '%s\n' "==> Installing $PYPI_PKG from PyPI"
"$PYTHON" -m pip install --upgrade "$PYPI_PKG"

printf '\n%s\n' "==> Done. Start LOOP:"
printf '    loop            # interactive terminal agent\n'
printf '    loop --gui      # local web GUI at http://127.0.0.1:8765\n'
printf '\nDocs: %s\n' "$REPO_URL"
printf 'Website: https://loop-agentic-ai.vercel.app/\n'
