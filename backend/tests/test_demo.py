"""Public demo (DEMO_MODE=1): build-time seeding, protections and cache-only AI.

Demo settings are switched on with monkeypatch inside each test only, and the seeded documents are deleted again
at the end of this module, so the other test files see the database exactly as before. The scans are left out of
the seeding here (DEMO_INCLUDE_SCANS=0) to keep the suite fast; the Docker build seeds them too.
"""
import io

import cv2
import httpx
import numpy as np
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app import config, demo, main
from app.db import SessionLocal
from app.models import Diff, Document, Job
from app.pipeline import llm


def count(model) -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(model))


@pytest.fixture(scope="module")
def seeded(client):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(config, "DEMO_INCLUDE_SCANS", False)
        report = demo.build()
    assert report["problems"] == [], report
    yield report
    with SessionLocal() as db:                 # demo mode is off again here, so seeded documents can be deleted
        ids = [d.id for d in demo.seeded_docs(db).values()]
    for doc_id in ids:
        assert client.delete(f"/api/documents/{doc_id}").status_code == 200


@pytest.fixture(autouse=True)
def fresh_rate_limiter(monkeypatch):
    monkeypatch.setattr(main, "upload_limiter", main.UploadRateLimiter())


@pytest.fixture
def demo_on(monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", True)
    monkeypatch.setattr(config, "DEMO_INCLUDE_SCANS", False)


# ---------------------------------------------------------------------------------------------- seeding
def test_seeding_is_idempotent(seeded):
    assert all(s == "done" for s in seeded["documents"].values())
    assert set(seeded["diffs"]) == {label for label, _, _ in demo.PAIRS}
    assert all(s == "done" for s in seeded["diffs"].values())
    jobs_before, docs_before, diffs_before = count(Job), count(Document), count(Diff)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(config, "DEMO_INCLUDE_SCANS", False)
        with SessionLocal() as db:
            assert demo.seed_documents(db) == []
            assert demo.seed_diffs(db) == []
        again = demo.build()                   # what the runtime fallback / a rebuild on a seeded folder does
    assert again["new_jobs"] == 0 and again["problems"] == []
    assert (count(Job), count(Document), count(Diff)) == (jobs_before, docs_before, diffs_before)


def test_build_leaves_no_wal_files(seeded):
    demo.close_db()
    assert demo.leftover_wal_files() == []


def test_seeded_documents_cannot_be_deleted(client, seeded, demo_on):
    sample = next(d for d in client.get("/api/documents").json() if d["seeded"])
    r = client.delete(f"/api/documents/{sample['id']}")
    assert r.status_code == 403
    assert "sample" in r.json()["detail"]
    own = client.post("/api/documents", files={"file": ("mine_revA.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>",
                                                        "image/svg+xml")}).json()
    assert own["seeded"] is False
    assert client.delete(f"/api/documents/{own['id']}").status_code == 200


def test_health_reports_demo(client, demo_on):
    assert client.get("/api/health").json()["demo"] is True


# ---------------------------------------------------------------------------------------------- upload limits
def test_oversized_upload_is_rejected(client, demo_on, monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 1)
    before = set(config.UPLOAD_DIR.iterdir())
    big = b"%PDF-1.4\n" + b"0" * (1024 * 1024 + 512 * 1024)          # 1.5 MB
    r = client.post("/api/documents", files={"file": ("big.pdf", big, "application/pdf")})
    assert r.status_code == 413
    assert "1 MB" in r.json()["detail"]
    # The streaming check too (a client that sends no or a wrong Content-Length): stops and leaves no file.
    with SessionLocal() as db, pytest.raises(HTTPException) as e:
        main.create_document(db, io.BytesIO(big), "big.pdf", max_bytes=1024 * 1024)
    assert e.value.status_code == 413
    assert set(config.UPLOAD_DIR.iterdir()) == before


def test_upload_rate_limit(client, demo_on, monkeypatch):
    monkeypatch.setattr(config, "UPLOAD_RATE_PER_HOUR", 2)
    svg = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
    ids = []
    for i in range(2):
        r = client.post("/api/documents", files={"file": (f"rate{i}.svg", svg, "image/svg+xml")})
        assert r.status_code == 202
        ids.append(r.json()["id"])
    r = client.post("/api/documents", files={"file": ("rate2.svg", svg, "image/svg+xml")})
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0
    for doc_id in ids:
        client.delete(f"/api/documents/{doc_id}")


def test_limits_are_off_outside_demo(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 0)                   # would reject everything if it applied
    monkeypatch.setattr(config, "UPLOAD_RATE_PER_HOUR", 0)
    r = client.post("/api/documents", files={"file": ("free.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>",
                                                      "image/svg+xml")})
    assert r.status_code == 202
    client.delete(f"/api/documents/{r.json()['id']}")


# ---------------------------------------------------------------------------------------------- AI in the demo
def test_llm_forced_off_in_demo(client, monkeypatch):
    for name, value in [("LLM_PROVIDER", "gemini"), ("LLM_API_KEY", "secret"), ("LLM_MODEL", "some-model")]:
        monkeypatch.setattr(config, name, value)
    assert llm.enabled()                                              # configured, demo off: on
    monkeypatch.setattr(config, "DEMO_MODE", True)
    assert not llm.enabled()
    assert client.get("/api/health").json()["ai"]["enabled"] is False
    monkeypatch.setattr(config, "DEMO_ALLOW_LLM", True)
    assert llm.enabled()
    monkeypatch.setattr(config, "DEMO_ALLOW_LLM", False)
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.setattr(config, "LLM_CACHE_ONLY", True)                # replays need no key and spend nothing
    assert llm.enabled()
    assert client.get("/api/health").json()["ai"]["cache_only"] is True


def _png(compression, text="REV B"):
    img = np.full((40, 120), 255, np.uint8)
    cv2.putText(img, text, (5, 30), cv2.FONT_HERSHEY_SIMPLEX, 1, 0, 2)
    return cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, compression])[1].tobytes()


def test_cache_key_uses_pixels_not_png_bytes():
    fast, small = _png(0), _png(9)
    assert fast != small
    assert llm.cache_key("gemini", "m", "q", fast) == llm.cache_key("gemini", "m", "q", small)
    assert llm.cache_key("gemini", "m", "q", fast) != llm.cache_key("gemini", "other", "q", fast)


def test_cache_only_replays_and_never_calls_the_network(tmp_path):
    requests = []
    transport = httpx.MockTransport(lambda req: requests.append(req) or httpx.Response(500))
    client = llm.LLMClient("gemini", "", "m", cache_dir=tmp_path, transport=transport, cache_only=True)
    hit, miss = _png(6), _png(6, text="REV C")                       # miss: different pixels
    (tmp_path / f"{llm.cache_key('gemini', 'm', 'question', hit)}.json").write_text('{"revision": "B"}')
    assert client.ask("question", _png(1)) == {"revision": "B"}      # same pixels, other PNG encoding: a hit
    with pytest.raises(llm.LLMUnavailable, match="cache-only"):
        client.ask("question", miss)
    with pytest.raises(llm.LLMUnavailable, match="cache-only"):
        client.ask("another question", hit)
    assert requests == [] and client.calls == 0
