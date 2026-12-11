# Engineering Drawing Analyzer: one container serving the API, the background worker and the built frontend.
#
# Stage 1 builds the React frontend with Node. Stage 2 is the Python runtime with Tesseract; it copies only the
# built frontend (frontend/dist) from stage 1, so the final image has no Node or node_modules in it.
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
# main.py serves the frontend from <repo root>/frontend/dist, i.e. /app/frontend/dist here.
COPY --from=frontend /app/frontend/dist /app/frontend/dist

# Run as a normal user; /app/data holds uploads, renders, checkpoints and the SQLite file.
RUN useradd --create-home --uid 1000 app \
 && mkdir -p /app/data \
 && chown -R app:app /app/data
USER app
VOLUME ["/app/data"]

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health', timeout=4)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
