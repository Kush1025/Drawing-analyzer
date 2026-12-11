"""Application settings.

Every setting is read once from an environment variable, with a sensible default, so the app runs with zero
configuration. Other modules simply do `from app import config` and use e.g. `config.CROP_DPI`.

`ensure_dirs()` creates the data folders (uploads, renders, work, llm_cache) under DATA_DIR.
"""
import os
from pathlib import Path


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")


# Repo root = two levels above this file (backend/app/config.py -> repo/)
ROOT_DIR = Path(__file__).resolve().parents[2]

# --- storage -----------------------------------------------------------------
DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT_DIR / "data"))).resolve()
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{(DATA_DIR / 'app.db').as_posix()}")

UPLOAD_DIR = DATA_DIR / "uploads"      # original uploaded files
RENDER_DIR = DATA_DIR / "renders"      # per-sheet display PNGs + extracted JSON
WORK_DIR = DATA_DIR / "work"           # job checkpoints: work/job_<id>/<step>.json
LLM_CACHE_DIR = DATA_DIR / "llm_cache" # cached LLM responses

# --- rendering / OCR -----------------------------------------------------------
DISPLAY_DPI = _int("DISPLAY_DPI", 110)        # DPI of the PNG shown in the browser
CROP_DPI = _int("CROP_DPI", 300)              # DPI for high-res region crops (OCR re-reads, LLM)
MAX_DISPLAY_PX = _int("MAX_DISPLAY_PX", 6000) # cap on the longest side of a display PNG
OCR_TILE_PX = _int("OCR_TILE_PX", 2000)       # OCR tile size in pixels
OCR_TILE_OVERLAP = _int("OCR_TILE_OVERLAP", 200)
TESSERACT_CMD = os.getenv("TESSERACT_CMD", "")  # optional full path to tesseract.exe

# --- LLM (optional; app works fully with LLM_PROVIDER=none) ---------------------
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "none").strip().lower()
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "")
LLM_RPM = _int("LLM_RPM", 10)                 # requests per minute (token bucket)
LLM_MAX_RETRIES = _int("LLM_MAX_RETRIES", 4)
LLM_CACHE_ONLY = _bool("LLM_CACHE_ONLY", False)  # answer only from the disk cache, never the network (no key needed)

# --- public demo (see app/demo.py); everything here is off unless DEMO_MODE=1 -----------------------------
DEMO_MODE = _bool("DEMO_MODE", False)          # seed samples, protect them, limit uploads, show the demo banner
DEMO_INCLUDE_SCANS = _bool("DEMO_INCLUDE_SCANS", False)  # also seed the (slow to OCR) scanned samples
DEMO_ALLOW_LLM = _bool("DEMO_ALLOW_LLM", False)  # let a demo call a real LLM (otherwise only cache replays)
MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 15)      # demo mode: bigger uploads get 413
UPLOAD_RATE_PER_HOUR = _int("UPLOAD_RATE_PER_HOUR", 10)  # demo mode: uploads per client IP per hour (429 above)
SAMPLES_DIR = Path(os.getenv("SAMPLES_DIR", str(ROOT_DIR / "samples"))).resolve()

# --- jobs ----------------------------------------------------------------------
JOB_MAX_ATTEMPTS = _int("JOB_MAX_ATTEMPTS", 6)
START_WORKER = _bool("START_WORKER", True)    # start background worker thread in the API process


def ensure_dirs() -> None:
    """Create all data folders if they don't exist yet."""
    for d in (DATA_DIR, UPLOAD_DIR, RENDER_DIR, WORK_DIR, LLM_CACHE_DIR):
        d.mkdir(parents=True, exist_ok=True)
