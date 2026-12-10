"""Shared test setup.

Everything runs against a throwaway data folder, so the real data/ folder and database are never touched:
- the environment variables are set BEFORE any `app` module is imported (config reads them at import time);
- the background worker is off (START_WORKER=0): tests run jobs synchronously with jobs.run_pending_once();
- no LLM provider is configured, so no network calls are ever made (tests that need an LLM fake it).

The session fixture `samples` uploads every sample file once through the real API and processes it, so most tests
just read results. Tests that change data upload their own fresh copy with `upload_and_process`.
"""
import json
import os
import sys
import tempfile
import warnings
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="da_tests_"))
os.environ["DATA_DIR"] = str(_TMP)
os.environ["START_WORKER"] = "0"
os.environ["LLM_PROVIDER"] = "none"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))          # make `import app` work from anywhere
# Starlette's TestClient warns that it still uses httpx; nothing in our code can change that.
warnings.filterwarnings("ignore", message="Using `httpx`")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import jobs  # noqa: E402
from app.main import app  # noqa: E402

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
ALL_SAMPLES = ["bracket_revA.pdf", "bracket_revB.pdf", "bracket_revA_scan.png", "bracket_revB_scan.png",
               "floorplan_revA.svg", "floorplan_revB.svg", "block_revA.stl", "block_revB.stl"]


def pytest_configure(config):
    config.addinivalue_line("filterwarnings", "ignore:Using `httpx`")


def pytest_unconfigure(config):
    import shutil
    from app.db import engine
    engine.dispose()                                   # release the SQLite file so Windows lets us delete it
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:          # runs the lifespan: creates the tables in the temp DATA_DIR
        yield c


@pytest.fixture(scope="session")
def expected():
    return json.loads((SAMPLES / "expected.json").read_text(encoding="utf-8"))


def upload(client, name, process=True):
    """Upload a sample through the API; optionally run the queued job(s) right away. Returns the document dict."""
    with open(SAMPLES / name, "rb") as f:
        r = client.post("/api/documents", files={"file": (name, f)})
    assert r.status_code == 202, r.text
    if process:
        jobs.run_pending_once()
    return client.get(f"/api/documents/{r.json()['id']}").json()


@pytest.fixture(scope="session")
def samples(client):
    """{filename: full document dict} for every sample, uploaded and processed once per test session."""
    ids = {}
    for name in ALL_SAMPLES:
        ids[name] = upload(client, name, process=False)["id"]
    jobs.run_pending_once()
    docs = {name: client.get(f"/api/documents/{i}").json() for name, i in ids.items()}
    for name, d in docs.items():
        assert d["status"] == "done", f"{name}: {d['job']}"
    return docs


@pytest.fixture
def upload_and_process(client):
    return lambda name: upload(client, name)
