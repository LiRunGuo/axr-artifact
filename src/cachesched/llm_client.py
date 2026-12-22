"""OpenAI-compatible chat client for DeepSeek with per-call usage logging.

Every call appends one JSON line (timestamps, latency, token usage incl. cache
hit/miss, prompt hash) to the log file, so all cost numbers in results can be
recomputed from raw logs. The API key is read from the environment and never logged.
"""
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.deepseek.com/chat/completions"
_ROOT = Path(__file__).resolve().parents[2]
PRICING = json.load(open(_ROOT / "configs" / "pricing.json"))


def is_peak(ts=None):
    t = datetime.fromtimestamp(ts or time.time(), tz=timezone.utc)
    if t.weekday() >= 5:
        return False
    return 1 <= t.hour < 4 or 6 <= t.hour < 10


def cost_usd(model, hit, miss, out, peak):
    p = PRICING[model]
    c = (hit * p["input_hit"] + miss * p["input_miss"] + out * p["output"]) / 1e6
    return c if peak else c * 0.5


class DeepSeekClient:
    def __init__(self, model="deepseek-flash", log_path=None, max_retries=6, transport="urllib", pool_size=64):
        """transport='urllib': a new HTTPS connection per request (default).
        transport='httpx'  : one shared keep-alive connection pool (what OpenAI SDK / LiteLLM clients do)."""
        self.model = model
        self.transport = transport
        self._http = None
        if transport == "httpx":
            import httpx
            self._http = httpx.Client(timeout=300, limits=httpx.Limits(max_connections=pool_size,
                                                                        max_keepalive_connections=pool_size))
        self.key = os.environ["DEEPSEEK_API_KEY"]
        self.max_retries = max_retries
        self.log_path = Path(log_path) if log_path else None
        self._lock = threading.Lock()

    def chat(self, messages, max_tokens=1, logprobs=False, top_logprobs=None, tag=None, timeout=300,
             temperature=0.0, tools=None):
        body = {"model": self.model, "messages": messages, "max_tokens": max_tokens,
                "temperature": temperature, "thinking": {"type": "disabled"}}
        if tools:
            body["tools"] = tools
        if logprobs:
            body["logprobs"] = True
            if top_logprobs:
                body["top_logprobs"] = top_logprobs
        data = json.dumps(body).encode()
        for attempt in range(self.max_retries):
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"}
            t_send = time.time()
            try:
                if self._http is not None:
                    hr = self._http.post(API, content=data, headers=headers, timeout=timeout)
                    if hr.status_code in (429, 500, 502, 503, 504) and attempt < self.max_retries - 1:
                        time.sleep(2 ** attempt)
                        continue
                    hr.raise_for_status()
                    resp = hr.json()
                    break
                req = urllib.request.Request(API, data=data, method="POST", headers=headers)
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    resp = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < self.max_retries - 1:
                    time.sleep(2 ** attempt)
                    continue
                raise
            except (urllib.error.URLError, TimeoutError):
                if attempt < self.max_retries - 1:
                    time.sleep(2 ** attempt)
                    continue
                raise
        t_done = time.time()
        u = resp.get("usage", {})
        hit, miss = u.get("prompt_cache_hit_tokens", 0), u.get("prompt_cache_miss_tokens", 0)
        out = u.get("completion_tokens", 0)
        peak = is_peak(t_send)
        rec = {"tag": tag, "model": self.model, "transport": self.transport, "t_send": t_send, "t_done": t_done, "latency_s": t_done - t_send,
               "prompt_sha1": hashlib.sha1(json.dumps(messages).encode()).hexdigest()[:16],
               "prompt_tokens": u.get("prompt_tokens"), "hit": hit, "miss": miss, "completion_tokens": out,
               "peak": peak, "cost_usd": cost_usd(self.model, hit, miss, out, peak), "retries": attempt}
        if self.log_path:
            with self._lock, open(self.log_path, "a") as f:
                f.write(json.dumps(rec) + "\n")
        choice = resp["choices"][0]
        return {"content": choice["message"].get("content"), "logprobs": choice.get("logprobs"), "usage": rec,
                "message": choice["message"], "finish_reason": choice.get("finish_reason")}
