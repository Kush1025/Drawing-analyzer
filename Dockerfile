# Engineering Drawing Analyzer: one container serving the API, the background worker and the built frontend.
#
# Stage 1 builds the React frontend with Node. Stage 2 is the Python runtime with Tesseract; it copies only the
# built frontend (frontend/dist) from stage 1, so the final image has no Node or node_modules in it.
#
# The public demo (render.yaml) also needs its sample drawings ready the moment the server wakes. So, unless
# built with --build-arg DEMO_SEED=0, the image processes every sample (scans included) and its A -> B diffs at
# BUILD time (python -m app.demo --build) into /app/data, which is also the runtime path. The build never calls an
# LLM over the network: it only replays answers committed in samples/llm_cache_seed/ (LLM_CACHE_ONLY=1).
#
#   docker build -t drawing-analyzer .
#   docker run -p 8000:8000 -v drawing-data:/app/data drawing-analyzer      -> http://localhost:8000

# ---------- stage 1: frontend build ----------
FROM node:22-slim AS frontend
WORKDIR /app/frontend
# Copy only the package files first, so `npm ci` is cached until dependencies change.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- stage 2: Python runtime ----------
FROM python:3.12-slim

# tesseract-ocr: OCR for scans. libglib2.0-0: needed by OpenCV even in its headless build.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/data

WORKDIR /app/backend
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./
COPY samples/ /app/samples/
# main.py serves the frontend from <repo root>/frontend/dist, i.e. /app/frontend/dist here.
COPY --from=frontend /app/frontend/dist /app/frontend/dist

# Build-time demo seed. Set DEMO_SEED_LLM_PROVIDER / DEMO_SEED_LLM_MODEL once samples/llm_cache_seed/ holds real
# answers recorded with that model (see its README); with provider "none" the AI step is skipped.
ARG DEMO_SEED=1
ARG DEMO_SEED_LLM_PROVIDER=none
ARG DEMO_SEED_LLM_MODEL=
RUN if [ "$DEMO_SEED" = "1" ]; then \
      mkdir -p /app/data/llm_cache \
   && find /app/samples/llm_cache_seed -maxdepth 1 -name '*.json' -exec cp {} /app/data/llm_cache/ \; \
   && DEMO_INCLUDE_SCANS=1 START_WORKER=0 LLM_CACHE_ONLY=1 LLM_API_KEY= \
      LLM_PROVIDER="$DEMO_SEED_LLM_PROVIDER" LLM_MODEL="$DEMO_SEED_LLM_MODEL" \
      python -m app.demo --build; \
    fi

# Run as a normal user; /app/data holds uploads, renders, checkpoints and the SQLite file.
RUN useradd --create-home --uid 1000 app \
 && mkdir -p /app/data \
 && chown -R app:app /app/data
USER app
# Declared only now: anything a build step writes into a volume declared earlier would be thrown away.
VOLUME ["/app/data"]

# Render tells the service which port to listen on in $PORT; 8000 everywhere else.
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://localhost:{os.getenv(\"PORT\", \"8000\")}/api/health', timeout=4)"

CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
