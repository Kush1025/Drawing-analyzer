# LLM cache seed (AI replays for the public demo)

The public demo has no API key on the server. To still show what the optional AI fallback does, the Docker build
copies the `*.json` files in this folder into `data/llm_cache/` and seeds the samples with `LLM_CACHE_ONLY=1`:
answers that were recorded from a real LLM call are replayed, and nothing is ever sent over the network. A crop
with no recorded answer stays "needs review", exactly as without AI.

**This folder holds no answers yet**, so the demo currently runs without AI.

## Filling it (once, on your own machine, with your own key)

Which samples ask the AI: the two bracket **scans** (low-confidence title-block fields) and the **FloorPlanCAD**
pair (no title block at all). The vector samples read every field themselves and never ask.

```powershell
cd backend; .venv\Scripts\activate
$env:DATA_DIR = "$env:TEMP\llm_seed_run"        # a fresh, empty folder
$env:LLM_PROVIDER = "gemini"
$env:LLM_MODEL = "gemini-2.0-flash"             # remember the exact name: it is part of the cache key
$env:LLM_API_KEY = "<your key>"
$env:DEMO_INCLUDE_SCANS = "1"
python -m app.demo --build                       # the real calls happen here (a handful of small crops)
Copy-Item "$env:DATA_DIR\llm_cache\*.json" ..\samples\llm_cache_seed\
```

Then:
1. In the `Dockerfile`, set `ARG DEMO_SEED_LLM_PROVIDER=gemini` and `ARG DEMO_SEED_LLM_MODEL=<the same model>`.
2. In `render.yaml`, set `LLM_PROVIDER=gemini`, add `LLM_MODEL=<the same model>` and `LLM_CACHE_ONLY=1`
   (the header pill then reads "AI: gemini · cached replay"; visitor uploads never reach a real LLM).
3. In the README's "Live demo" section, fill in the date: "AI results replayed from a cached real Gemini call
   made on <date>."
4. Commit the `*.json` files and push.

The cache key is a hash of the provider, the model, the question and the crop's **decoded pixels** (not the PNG
bytes), so it matches on the Linux build even though the crops were made on Windows. The cache files contain only
the model's JSON answers, never the key.
