"""Optional vision-LLM fallback for fields the programmatic pipeline could not read.

Design rules (CLAUDE.md):
- Used ONLY for missing / low-confidence fields, and only ever sent a small high-DPI crop, never a whole sheet.
- The app works fully without it: ``enabled()`` is False unless LLM_PROVIDER, LLM_API_KEY and LLM_MODEL are set.
- Cache-only mode (LLM_CACHE_ONLY=1): answers come only from the disk cache and the network is never used, so no
  key is needed. A question that isn't cached raises ``LLMUnavailable`` and the field stays "needs review". The
  public demo uses this to replay real answers recorded earlier, without a key on the server.
- In the public demo (DEMO_MODE=1) a real LLM is never called unless DEMO_ALLOW_LLM=1, so visitors can't spend the
  owner's quota; cache-only replays are allowed.

Every call goes through the same layers, in this order:
1. Disk cache: the key is a SHA-256 of provider, model, prompt and the image's *decoded pixels* (not the PNG
   bytes, so a different PNG encoder, e.g. another OpenCV version, still finds the same entry). The same question
   twice costs nothing (this also makes a retried job cheap: answers it already got come from the cache).
2. Token bucket: at most LLM_RPM requests per minute across all threads. If the next free slot is more than
   ~10 s away we don't block the worker: we raise ``RateLimited`` and the job runner reschedules the job.
3. HTTP with retries: on 429, 5xx or a network error we retry up to LLM_MAX_RETRIES times, waiting for the
   server's Retry-After when it sends one, otherwise exponential backoff with random jitter (so many clients
   don't retry in lock-step). A wait longer than ~30 s is not done inline: ``RateLimited`` is raised instead.
4. Still throttled after all retries -> ``RateLimited(retry_after)``. The runner puts the job in ``retry_wait``.

401/403/404 (bad key, no access, unknown model) can't be fixed by waiting: they raise ``LLMUnavailable`` at once,
and the pipeline degrades gracefully by marking the fields "needs review". So do persistent 5xx errors and replies
that aren't the JSON we asked for.

Providers: gemini (generateContent) and openrouter / groq (OpenAI-style chat completions). All are called with
httpx; the crop is sent inline as base64 PNG. Model names are not hard-coded: set LLM_MODEL.
"""
import base64
import email.utils
import hashlib
import json
import random
import re
import threading
import time
from pathlib import Path

import cv2
import httpx
import numpy as np

from app import config

PROVIDERS = ("gemini", "openrouter", "groq")
ENDPOINTS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
}
MAX_BUCKET_WAIT = 10.0     # longer than this for a token -> RateLimited instead of blocking
MAX_INLINE_WAIT = 30.0     # longer than this between retries -> RateLimited instead of sleeping
BACKOFF_BASE = 1.0
TIMEOUT = 60.0


class RateLimited(Exception):
    """The provider (or our own budget) says: try again later. Not a failure."""

    def __init__(self, retry_after: float, message: str = ""):
        self.retry_after = max(1.0, float(retry_after))
        super().__init__(message or f"rate limited, retry after {self.retry_after:.0f}s")


class LLMUnavailable(Exception):
    """The LLM can't help (bad key, no access, unknown model, server keeps failing, unusable reply)."""


# ------------------------------------------------------------------------------------------------------------
# Token bucket
# ------------------------------------------------------------------------------------------------------------
class TokenBucket:
    """`rpm` requests per minute, with bursts up to `rpm`. Thread-safe."""

    def __init__(self, rpm: int, clock=time.monotonic, sleep=time.sleep):
        self.capacity = max(1, rpm)
        self.rate = max(1, rpm) / 60.0          # tokens per second
        self.tokens = float(self.capacity)
        self.clock, self.sleep = clock, sleep
        self.last = clock()
        self.lock = threading.Lock()

    def acquire(self, max_wait: float = MAX_BUCKET_WAIT) -> None:
        with self.lock:
            now = self.clock()
            self.tokens = min(self.capacity, self.tokens + (now - self.last) * self.rate)
            self.last = now
            wait = 0.0 if self.tokens >= 1 else (1 - self.tokens) / self.rate
            if wait > max_wait:
                raise RateLimited(wait, f"local budget of {self.capacity} requests/min used up")
            self.tokens -= 1                    # reserve our token (may go negative while we wait)
        if wait > 0:
            self.sleep(wait)


# ------------------------------------------------------------------------------------------------------------
# Client
# ------------------------------------------------------------------------------------------------------------
def _parse_retry_after(value):
    """Retry-After header: seconds ("12") or an HTTP date. None if missing or unreadable."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(value)
            return max(0.0, when.timestamp() - time.time())
        except (TypeError, ValueError):
            return None


def _parse_json(text: str) -> dict:
    """The model's reply -> dict. Strips ```json fences. Anything else is unusable."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    try:
        data = json.loads(t)
    except json.JSONDecodeError as e:
        raise LLMUnavailable(f"reply was not valid JSON: {t[:120]!r}") from e
    if not isinstance(data, dict):
        raise LLMUnavailable("reply was JSON but not an object")
    return data


def cache_key(provider: str, model: str, prompt: str, png: bytes) -> str:
    """SHA-256 of provider, model, prompt and the image's decoded pixels (shape, dtype and raw values)."""
    h = hashlib.sha256(f"{provider}|{model}|{prompt}|".encode())
    img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED) if png else None
    if img is None:                    # not a decodable image: fall back to the raw bytes
        h.update(b"raw|" + png)
    else:
        h.update(f"{img.shape}|{img.dtype}|".encode() + np.ascontiguousarray(img).tobytes())
    return h.hexdigest()


class LLMClient:
    def __init__(self, provider, api_key, model, rpm=10, max_retries=4, cache_dir=None, transport=None,
                 sleep=time.sleep, bucket=None, cache_only=False):
        if provider not in PROVIDERS:
            raise ValueError(f"unknown LLM provider {provider!r}")
        self.provider, self.api_key, self.model = provider, api_key, model
        self.cache_only = cache_only
        self.max_retries = max_retries
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.sleep = sleep
        self.bucket = bucket or TokenBucket(rpm, sleep=sleep)
        self.http = httpx.Client(transport=transport, timeout=TIMEOUT)
        self.calls = 0                           # real HTTP requests made (useful in tests and logs)

    # -- request/response shapes per provider --------------------------------------------------------------
    def _request(self, prompt: str, png: bytes):
        b64 = base64.b64encode(png).decode()
        if self.provider == "gemini":
            url = ENDPOINTS["gemini"].format(model=self.model)
            headers = {"x-goog-api-key": self.api_key}
            payload = {"contents": [{"parts": [{"text": prompt},
                                               {"inline_data": {"mime_type": "image/png", "data": b64}}]}],
                       "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}
        else:
            url = ENDPOINTS[self.provider]
            headers = {"Authorization": f"Bearer {self.api_key}"}
            payload = {"model": self.model, "temperature": 0, "response_format": {"type": "json_object"},
                       "messages": [{"role": "user", "content": [
                           {"type": "text", "text": prompt},
                           {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}]}]}
        return url, headers, payload

    def _reply_text(self, data: dict) -> str:
        try:
            if self.provider == "gemini":
                return data["candidates"][0]["content"]["parts"][0]["text"]
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMUnavailable("unexpected response shape from provider") from e

    # -- HTTP with retries ----------------------------------------------------------------------------------
    def _post(self, url, headers, payload) -> dict:
        retry_after, last = None, "no response"
        for attempt in range(self.max_retries + 1):
            try:
                r = self.http.post(url, headers=headers, json=payload)
                self.calls += 1
            except httpx.TransportError as e:
                retry_after, last = None, f"network error: {e.__class__.__name__}"
            else:
                if r.status_code in (401, 403, 404):
                    raise LLMUnavailable(f"{self.provider} answered HTTP {r.status_code} (check key / model)")
                if r.status_code < 400:
                    return r.json()
                if r.status_code != 429 and r.status_code < 500:
                    raise LLMUnavailable(f"{self.provider} answered HTTP {r.status_code}: {r.text[:200]}")
                retry_after, last = _parse_retry_after(r.headers.get("Retry-After")), f"HTTP {r.status_code}"
            if attempt == self.max_retries:
                break
            delay = retry_after if retry_after is not None else \
                min(MAX_INLINE_WAIT, BACKOFF_BASE * 2 ** attempt) * random.uniform(0.5, 1.0)
            if delay > MAX_INLINE_WAIT:
                raise RateLimited(delay, f"{last}: server asked us to wait {delay:.0f}s")
            self.sleep(delay)
        if last == "HTTP 429":
            raise RateLimited(retry_after or BACKOFF_BASE * 2 ** self.max_retries, f"still HTTP 429 after retries")
        raise LLMUnavailable(f"{last} after {self.max_retries} retries")

    # -- one cached call ------------------------------------------------------------------------------------
    def ask(self, prompt: str, png: bytes) -> dict:
        key = cache_key(self.provider, self.model, prompt, png)
        cached = self.cache_dir / f"{key}.json" if self.cache_dir else None
        if cached and cached.exists():
            return json.loads(cached.read_text(encoding="utf-8"))
        if self.cache_only:
            raise LLMUnavailable("cache-only mode: no cached answer for this crop")
        self.bucket.acquire()
        url, headers, payload = self._request(prompt, png)
        result = _parse_json(self._reply_text(self._post(url, headers, payload)))
        if cached:
            from app.pipeline.ingest import write_json_atomic
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            write_json_atomic(cached, result)
        return result

    # -- the two questions we ask -----------------------------------------------------------------------------
    def read_title_block(self, png: bytes, fields) -> dict:
        prompt = (
            "This image is a crop of the title block of an engineering drawing. Read ONLY these fields: "
            + ", ".join(fields) + ". Meanings: part_number = part/drawing number; revision = REV; scale like 1:2; "
            "units like MM or IN; author = DRAWN BY; date as printed. Reply with JSON only, no prose, exactly one "
            "key per requested field, the value as printed in the image, or null if you cannot read it. "
            "Do not guess.")
        data = self.ask(prompt, png)
        return {f: (str(data[f]).strip() if data.get(f) not in (None, "") else None) for f in fields}

    def read_bom_rows(self, png: bytes) -> list[dict]:
        prompt = (
            "This image is a crop of one or more rows of a bill-of-materials table from an engineering drawing. "
            'Reply with JSON only: {"rows": [{"item_no": str, "part_number": str, "name": str, "qty": number, '
            '"material": str}]}. Use null for any cell you cannot read. Do not guess or invent rows.')
        rows = self.ask(prompt, png).get("rows") or []
        return [r for r in rows if isinstance(r, dict)]


# ------------------------------------------------------------------------------------------------------------
# Module-level helpers used by the pipeline
# ------------------------------------------------------------------------------------------------------------
_client = None
_client_lock = threading.Lock()


def enabled() -> bool:
    configured = config.LLM_PROVIDER in PROVIDERS and bool(config.LLM_MODEL) and \
        (bool(config.LLM_API_KEY) or config.LLM_CACHE_ONLY)
    if config.DEMO_MODE and not (config.DEMO_ALLOW_LLM or config.LLM_CACHE_ONLY):
        return False                   # public demo: never spend the owner's quota
    return configured


def get_client() -> LLMClient:
    """One shared client, so the token bucket really limits the whole process."""
    global _client
    with _client_lock:
        if _client is None:
            if not enabled():
                raise LLMUnavailable("no LLM configured (set LLM_PROVIDER, LLM_API_KEY and LLM_MODEL)")
            _client = LLMClient(config.LLM_PROVIDER, config.LLM_API_KEY, config.LLM_MODEL, rpm=config.LLM_RPM,
                                max_retries=config.LLM_MAX_RETRIES, cache_dir=config.LLM_CACHE_DIR,
                                cache_only=config.LLM_CACHE_ONLY)
        return _client
