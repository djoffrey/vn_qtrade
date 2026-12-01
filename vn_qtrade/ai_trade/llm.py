"""Model seam: any OpenAI-compatible /v1/chat/completions endpoint.

This is the only file that talks to a model. vLLM, Ollama, llama.cpp, LM Studio and any
hosted OpenAI-compatible API all work unchanged. Structured output is attempted with
response_format=json_schema, then without it, then a fence-stripping parse. A model that
cannot emit JSON still cannot break the pipeline: validation rejects and the caller falls
back to a deterministic proposal.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path


class ModelError(RuntimeError):
    pass


class Llm:
    def __init__(self, base_url, model, api_key="local", timeout=120, temperature=0.2,
                 cache_dir=None, offline=False):
        self.base = base_url.rstrip("/")
        self.model = model
        self.key = api_key
        self.timeout = timeout
        self.temperature = temperature
        self.cache = Path(cache_dir) / "llm" if cache_dir else None
        self.offline = offline
        self.calls = 0

    def _post(self, body):
        req = urllib.request.Request(
            self.base + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer {}".format(self.key)},
        )
        last = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                msg = e.read().decode(errors="ignore")[:300]
                if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(2 ** attempt * 2)
                    last = msg
                    continue
                raise ModelError("HTTP {}: {}".format(e.code, msg[:200]))
            except (urllib.error.URLError, TimeoutError) as e:
                last = str(e)
                if attempt < 2:
                    time.sleep(2 ** attempt * 2)
                    continue
                raise ModelError("cannot reach {}: {}".format(self.base, e))
        raise ModelError("gave up: {}".format(last))

    def ask(self, role, system, prompt, schema=None):
        if self.offline:
            raise ModelError("offline mode: no model calls")
        key = hashlib.sha256(json.dumps([self.model, system, prompt, schema]).encode()).hexdigest()[:20]
        cp = self.cache / (key + ".json") if self.cache else None
        if cp and cp.exists():
            return json.loads(cp.read_text(encoding="utf-8"))["text"]
        body = {
            "model": self.model,
            "temperature": self.temperature,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": prompt}],
        }
        if schema:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": role, "schema": schema, "strict": False}}
        try:
            data = self._post(body)
        except ModelError as e:
            if schema and ("response_format" in str(e).lower() or "400" in str(e)):
                body.pop("response_format", None)
                data = self._post(body)
            else:
                raise
        self.calls += 1
        text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        if cp:
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps({"model": self.model, "text": text}), encoding="utf-8")
        return text


def parse_json(text):
    """Fences, leading prose, trailing prose: all stripped. Unparseable input raises."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    for cand in reversed(re.findall(r"\{.*\}", t, flags=re.S)):
        try:
            j = json.loads(cand)
            if isinstance(j, dict):
                return j
        except json.JSONDecodeError:
            continue
    raise ValueError("no JSON object in model output ({} chars)".format(len(t)))