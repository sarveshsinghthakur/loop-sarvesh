# syntax=docker/dockerfile:1
# ---------------------------------------------------------------------------
# LOOP — single container that serves the local API and the built GUI on :8765
#
#   docker build -t loop .
#   docker run --rm -p 8765:8765 -v loop-data:/data loop
#
# Data (SQLite, uploads, quarantine, logs, vault) lives in /data.
# ---------------------------------------------------------------------------

# --- stage 1: build the Next.js static export --------------------------------
FROM node:22-alpine AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund
COPY frontend/ ./
# production build -> static export in /app/frontend/out
RUN npm run build

# --- stage 2: runtime ---------------------------------------------------------
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LOOP_DATA_DIR=/data \
    LOOP_HOST=0.0.0.0 \
    LOOP_PORT=8765

WORKDIR /app
COPY requirements.txt pyproject.toml alembic.ini ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY cli ./cli
COPY --from=frontend /app/frontend/out ./frontend/out

RUN useradd --create-home --uid 10001 loop && mkdir -p /data && chown loop:loop /data
USER loop
VOLUME ["/data"]
EXPOSE 8765

# The CLI `loop serve` runs uvicorn on LOOP_HOST:LOOP_PORT.
CMD ["python", "-m", "cli.main", "serve"]
