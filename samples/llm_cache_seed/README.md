# LLM cache seed (AI replays for the public demo)

The public demo has no API key on the server. To still show what the optional AI fallback does, the Docker build
copies the `*.json` files in this folder into `data/llm_cache/` and seeds the samples with `LLM_CACHE_ONLY=1`:
answers that were recorded from a real LLM call are replayed, and nothing is ever sent over the network. A crop
with no recorded answer stays "needs review", exactly as without AI.

**This folder holds no answers yet**, so the demo currently runs without AI.

## Filling it (once, on GitHub, with your own key)

Which samples ask the AI: the two bracket **scans** (low-confidence title-block fields and BOM rows) and the
**FloorPlanCAD** pair (no title block at all). The vector samples read every field themselves and never ask.

The answers must be recorded with **the same Docker image** that Render builds. A scan's crop box comes from where
OCR found the title-block fields, and a different Tesseract build (e.g. Windows vs Linux) reads slightly
differently, so crops recorded elsewhere would not match. The manual workflow
`.github/workflows/record-llm-cache.yml` does exactly that:

1. Get a Gemini API key at https://aistudio.google.com (API keys). Note the exact name of the model you want
   (a current Flash model is enough; the run makes only a handful of small requests).
2. On GitHub: the repo → **Settings → Secrets and variables → Actions → New repository secret**, with the name
   `GEMINI_API_KEY` and your key as the value.
3. **Actions → Record LLM cache → Run workflow**, then type the model name and run it.
4. In the run's log, the step "Process the demo samples…" lists every document with `AI: done` (answered) or
   `AI: unavailable` (with the reason, e.g. a wrong model name). At the bottom of the run page, download the
   artifact `llm-cache-<model>`.
5. Unzip the `*.json` files into this folder.

Then:
1. In the `Dockerfile`, set `ARG DEMO_SEED_LLM_PROVIDER=gemini` and `ARG DEMO_SEED_LLM_MODEL=<the same model>`.
2. In `render.yaml`, set `LLM_PROVIDER=gemini`, add `LLM_MODEL=<the same model>` and `LLM_CACHE_ONLY=1`
   (the header pill then reads "AI: gemini · cached replay"; visitor uploads never reach a real LLM).
3. In the README's "Live demo" section, fill in the date: "AI results replayed from a cached real Gemini call
   made on <date>."
4. Commit and push. The build log's seed summary should then show `AI: done` for the scans and FloorPlanCAD.

The cache key is a hash of the provider, the model, the question and the crop's **decoded pixels** (not the PNG
bytes), so a different PNG encoder (another OpenCV or zlib version) still finds the same entry. The cache files contain only
the model's JSON answers, never the key.
