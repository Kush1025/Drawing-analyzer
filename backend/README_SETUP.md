# Backend setup (Windows)

Short setup note. The full README is written in Phase 11.

```powershell
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# run the API (http://localhost:8000/docs)
uvicorn app.main:app --reload --port 8000

# run the tests
pytest -q
```

Settings come from environment variables (see `app/config.py`). Data such as the SQLite DB, uploads and renders
goes to `../data` by default. Change that with `DATA_DIR`.

Tesseract must be on PATH (`tesseract --version`). If it isn't, set `TESSERACT_CMD` to the full path of
`tesseract.exe`.
