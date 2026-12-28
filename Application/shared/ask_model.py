"""Talks to the OpenAI model, and keeps every reply on disk so that the same question is never paid for twice.

In:  a prompt and a text
Out: the reply as a dict
"""
import json
import threading
from hashlib import sha256
from pathlib import Path

MODEL, EFFORT = "gpt-6.1-terra", "low"
PRICE_IN, PRICE_OUT = 1.00, 5.00          # USD per 1M tokens
CACHE = Path.home() / "financial_agent_cache"


def with_pictures(text, images):
    """The input of a call: plain text, or text plus pages as pictures."""
    if not images:
        return "Return JSON.\n\n" + text
    return [dict(role="user", content=[dict(type="input_text", text="Return JSON.\n\n" + text)] + [dict(type="input_image", detail="high", image_url="data:image/jpeg;base64," + x) for x in images])]


def openai_call(prompt, text, max_tokens, images=None):
    from openai import OpenAI
    r = OpenAI(max_retries=1, timeout=240).responses.create(
        model=MODEL, instructions=prompt, input=with_pictures(text, images), max_output_tokens=max_tokens,
        reasoning={"effort": EFFORT}, text={"format": {"type": "json_object"}})
    if r.status != "completed":
        raise RuntimeError(f"The reply was cut off: {r.incomplete_details}")
    return r.output_text, r.usage.input_tokens, r.usage.output_tokens


class Model:
    """Counts cost, stops at a call limit, and never pays twice for the same question."""

    def __init__(self, call, max_calls, cache):
        self.call, self.left, self.cache = call, max_calls, Path(cache) if cache else None
        self.lock = threading.Lock()
        self.usage = dict(calls=0, cached=0, input_tokens=0, output_tokens=0, cost_usd=0.0)

    def path(self, prompt, text):
        return self.cache / (sha256("\n".join((MODEL, EFFORT, prompt, text)).encode()).hexdigest() + ".json")

    def ask(self, prompt, text, valid, max_tokens=16000, images=None):
        extra = (images,) if images else ()
        path = self.path(prompt, text) if self.cache else None
        if path and path.exists():
            self.usage["cached"] += 1
            return json.loads(path.read_text(encoding="utf-8"))
        with self.lock:
            if self.left < 1:
                raise RuntimeError("Call limit reached. Nothing more was spent. Raise max_calls to continue.")
            self.left -= 1
        reply, tokens_in, tokens_out = self.call(prompt, text, max_tokens, *extra)
        with self.lock:
            u = self.usage
            u["calls"] += 1
            u["input_tokens"] += tokens_in
            u["output_tokens"] += tokens_out
            u["cost_usd"] = round((u["input_tokens"] * PRICE_IN + u["output_tokens"] * PRICE_OUT) / 1e6, 4)
        data = json.loads(reply)
        if not isinstance(data, dict) or not valid(data):
            raise ValueError("The model's reply had the wrong shape. Earlier good replies are saved; run again.")
        if path:                                   # only good replies are saved
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data
