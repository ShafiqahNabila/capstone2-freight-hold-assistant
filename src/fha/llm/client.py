"""Model client with the harness around it.

* One OpenAI-compatible endpoint (OpenAI, Gemini's OpenAI endpoint, Ollama).
* Privacy: assert_clean() runs on every prompt; residual personal data = call blocked.
* Load: a per-process rate limiter, timeouts, retries with backoff, a circuit
  breaker, and a response cache keyed by the masked prompt.
* Tracing: every call is written to llm_traces with prompt version, tokens, cost.
* When LLM_PROVIDER=none or the model fails, callers fall back to templates.
"""
import hashlib
import json
import threading
import time
import uuid

import requests

from .. import config, db
from ..privacy.gateway import PrivacyViolation, assert_clean


class LLMUnavailable(Exception):
    pass


_lock = threading.Lock()
_calls = []
_breaker = {"fails": 0, "open_until": 0.0}
# Newer reasoning models (e.g. OpenAI gpt-5/gpt-6 families) reject `temperature` and `max_tokens`.
# On the first such HTTP 400 we switch to `max_completion_tokens` and drop temperature for this process.
_compat = {"reasoning_params": False}


def enabled() -> bool:
    return config.LLM_PROVIDER == "openai_compatible" and bool(config.LLM_API_KEY or "11434" in config.LLM_BASE_URL)


def _rate_limit():
    with _lock:
        now = time.time()
        while _calls and now - _calls[0] > 60:
            _calls.pop(0)
        if len(_calls) >= config.LLM_MAX_CALLS_PER_MIN:
            raise LLMUnavailable("rate limit reached - using fallback")
        _calls.append(now)


def _headers():
    h = {"Content-Type": "application/json"}
    if config.LLM_API_KEY:
        h["Authorization"] = f"Bearer {config.LLM_API_KEY}"
    return h


def chat_json(system: str, user: str, purpose: str, prompt_version: str, known_names=None, max_tokens=700):
    """Returns (parsed_json, trace_id). Raises LLMUnavailable / PrivacyViolation."""
    con = db.connect()
    trace_id = uuid.uuid4().hex[:12]
    prompt = system + "\n---\n" + user
    try:
        assert_clean(prompt, known_names)
    except PrivacyViolation as e:
        # never store the blocked prompt: it is exactly the text that contains personal data
        _trace(con, trace_id, purpose, prompt_version, "[prompt withheld: blocked by privacy gateway]", str(e), 0, 0, 0, "blocked_privacy")
        raise
    key = hashlib.sha256((config.LLM_MODEL + prompt_version + prompt).encode()).hexdigest()
    hit = con.execute("SELECT v FROM cache WHERE k=?", (key,)).fetchone()
    if hit:
        _trace(con, trace_id, purpose, prompt_version, prompt, hit[0], 0, 0, 0, "cache_hit")
        return json.loads(hit[0]), trace_id
    if not enabled():
        raise LLMUnavailable("no model configured")
    if time.time() < _breaker["open_until"]:
        raise LLMUnavailable("circuit open after repeated failures")
    _rate_limit()
    def make_body():
        b = dict(model=config.LLM_MODEL, response_format={"type": "json_object"},
                 messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
        if _compat["reasoning_params"]:
            b["max_completion_tokens"] = max(max_tokens * 4, 3000)  # reasoning tokens count against this
        else:
            b.update(temperature=0.1, max_tokens=max_tokens)
        return b

    last = None
    for attempt in range(config.LLM_MAX_RETRIES + 1):
        t0 = time.time()
        try:
            r = requests.post(config.LLM_BASE_URL.rstrip("/") + "/chat/completions", json=make_body(),
                              headers=_headers(), timeout=config.LLM_TIMEOUT_S)
            if r.status_code == 400 and not _compat["reasoning_params"] and \
                    any(k in r.text for k in ("max_tokens", "max_completion_tokens", "temperature")):
                _compat["reasoning_params"] = True  # retry at once with the newer parameter names
                r = requests.post(config.LLM_BASE_URL.rstrip("/") + "/chat/completions", json=make_body(),
                                  headers=_headers(), timeout=config.LLM_TIMEOUT_S)
            if r.status_code in (429, 500, 502, 503, 504):
                raise LLMUnavailable(f"HTTP {r.status_code}")
            r.raise_for_status()
            data = r.json()
            text = data["choices"][0]["message"]["content"] or ""
            if not text.strip():
                raise ValueError("empty answer (token budget used up by reasoning?)")
            usage = data.get("usage", {})
            tin, tout = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
            out = json.loads(text)
            assert_clean(text)  # the answer must be clean too
            _breaker["fails"] = 0
            _trace(con, trace_id, purpose, prompt_version, prompt, text, tin, tout, int((time.time() - t0) * 1000), "ok")
            con.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?)", (key, text, db.now_iso()))
            return out, trace_id
        except (requests.RequestException, LLMUnavailable, ValueError, KeyError) as e:
            last = e
            time.sleep(min(2 ** attempt, 8))
    _breaker["fails"] += 1
    if _breaker["fails"] >= 3:
        _breaker["open_until"] = time.time() + 60
    _trace(con, trace_id, purpose, prompt_version, prompt, repr(last), 0, 0, 0, "failed")
    raise LLMUnavailable(f"model call failed: {last}")


def _trace(con, tid, purpose, pv, prompt, out, tin, tout, ms, status):
    cost = tin / 1e6 * config.LLM_PRICE_IN_PER_M + tout / 1e6 * config.LLM_PRICE_OUT_PER_M
    con.execute("INSERT INTO llm_traces VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (tid, db.now_iso(), purpose, pv, config.LLM_MODEL, prompt[:20000], (out or "")[:8000], tin, tout, ms, status, cost))


def embed(texts):
    """Embeddings for masked chunks only (called from fha.rag.search)."""
    for t in texts:
        assert_clean(t)
    out = []
    for i in range(0, len(texts), 64):
        r = requests.post(config.LLM_BASE_URL.rstrip("/") + "/embeddings", headers=_headers(), timeout=60,
                          json=dict(model=config.EMBED_MODEL, input=texts[i:i + 64]))
        r.raise_for_status()
        out += [d["embedding"] for d in r.json()["data"]]
    return out


def load_prompt(name: str):
    """Prompts are versioned files: prompts/<name>_vN.txt. Returns (text, version id)."""
    files = sorted((config.ROOT / "prompts").glob(f"{name}_v*.txt"))
    p = files[-1]
    text = p.read_text(encoding="utf-8")
    return text, f"{p.stem}#{hashlib.sha256(text.encode()).hexdigest()[:8]}"
