#!/usr/bin/env bash
# LOOP — Linux / macOS setup script
#
#   bash scripts/setup-linux.sh
#   bash scripts/setup-linux.sh --skip-frontend
#
# Creates .venv, installs Python dependencies, installs the `loop` command in
# the venv, and builds the GUI if Node.js is available.
set -euo pipefail
cd "$(dirname "$0")/.."

SKIP_FRONTEND=0
SKIP_SCANNERS=0
for arg in "$@"; do
  case "$arg" in
    --skip-frontend) SKIP_FRONTEND=1 ;;
    --skip-scanners) SKIP_SCANNERS=1 ;;
    -h|--help) echo "usage: bash scripts/setup-linux.sh [--skip-frontend] [--skip-scanners]"; exit 0 ;;
    *) echo "unknown option: $arg"; exit 1 ;;
  esac
done

say() { printf '\n\033[1;36m==> %s\033[0m\n' "$1"; }
fail() { printf '\n\033[1;31mERROR: %s\033[0m\n' "$1" >&2; exit 1; }

# --- 1. locate Python 3.12+ ---------------------------------------------------
say "Locating Python 3.12+"
PY=""
for cand in python3.13 python3.12 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)'; then
      PY="$cand"; break
    fi
  fi
done
[ -n "$PY" ] || fail "Python 3.12+ not found. Debian/Ubuntu: sudo apt install python3 python3-venv"
echo "Using: $("$PY" --version)"

# --- 2. virtual environment ----------------------------------------------------
say "Creating virtual environment (.venv)"
[ -d .venv ] || "$PY" -m venv .venv
VENV_PY=".venv/bin/python"
"$VENV_PY" -m pip install --upgrade pip setuptools wheel >/dev/null 2>&1 || true

# --- 3. dependencies -----------------------------------------------------------
say "Installing dependencies"
"$VENV_PY" -m pip install -r requirements.txt
"$VENV_PY" -m pip install -e .
"$VENV_PY" -m pip install "pytest>=8" "pytest-asyncio>=0.23"

# --- 3b. optional real scanner engines + computer-use browser -----------------
if [ "${SKIP_SCANNERS:-0}" = "0" ]; then
  say "Installing optional scanner engines (yara-python, bandit, semgrep, pip-audit, playwright)"
  "$VENV_PY" -m pip install yara-python bandit semgrep pip-audit playwright || \
    echo "WARN: optional scanner install failed; built-in heuristics still work."
  "$VENV_PY" -m playwright install chromium || \
    echo "WARN: Playwright Chromium download failed; computer-use will report unavailable."
  if command -v freshclam >/dev/null 2>&1; then
    sudo freshclam || echo "WARN: freshclam failed; ClamAV will report unavailable until signatures exist."
  else
    echo "ClamAV not found. Debian/Ubuntu: sudo apt install clamav && sudo freshclam"
  fi
fi

# --- 4. webkit/lib extraction may need OS packages — just inform --------------
say "Optional system packages"
echo "Node.js 20+ is needed only to rebuild the GUI."
echo "Google Drive/Gmail OAuth uses a loopback browser flow — no extra libraries required."

# --- 5. frontend ---------------------------------------------------------------
if [ "$SKIP_FRONTEND" = "0" ]; then
  say "Building the GUI (Next.js static export)"
  if command -v node >/dev/null 2>&1; then
    ( cd frontend && npm install --no-audit --no-fund && npm run build )
  else
    echo "Node.js not found — skipping GUI build (API still works at /api/docs)."
    echo "Install Node.js 20+, then: cd frontend && npm install && npm run build"
  fi
else
  echo "Skipping GUI build (--skip-frontend)."
fi

cat <<EOF

LOOP is installed.
  source .venv/bin/activate
  loop serve                    # open http://127.0.0.1:8765
  loop files allow "\$HOME/Downloads"
  loop scan "\$HOME/Downloads" --recursive
EOF
