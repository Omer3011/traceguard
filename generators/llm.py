"""Model-agnostic chat client for the browser agent.

The agent needs one thing from a model: given messages and a JSON schema, return one
JSON action. Two backends cover almost every provider:

  * ollama   local models (default; http://127.0.0.1:11434, override with OLLAMA_URL)
  * openai   any OpenAI-compatible /chat/completions endpoint: OpenAI, Groq, OpenRouter,
             Together, vLLM, LM Studio... (OPENAI_BASE_URL, OPENAI_API_KEY)

    client = make_client("openai", "llama-3.3-70b-versatile")
    action, seconds = client.ask_json(messages, schema, temperature=0.3)
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Protocol

import httpx


class LLMClient(Protocol):
    name: str

    def complete(self, messages: list[dict], schema: dict, temperature: float) -> str: ...


def _parse_json(text: str) -> dict | None:
    """Models sometimes wrap JSON in prose or code fences: take the first object."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                return None
    return None


def ask_json(client: LLMClient, messages: list[dict], schema: dict, temperature: float) -> tuple[dict, float]:
    """One structured action and the seconds it took. Never raises on a bad reply."""
    t0 = time.time()
    text = client.complete(messages, schema, temperature)
    data = _parse_json(text)
    if not isinstance(data, dict):
        data = {"thought": "unparseable reply", "action": "done", "id": 0, "value": text[:80]}
    return data, time.time() - t0


def _with_retries(fn, attempts: int = 6, wait_s: float = 20.0):
    for attempt in range(attempts):  # ride out a model-server restart instead of burning the run
        try:
            return fn()
        except httpx.TransportError:
            if attempt == attempts - 1:
                raise
            time.sleep(wait_s)
    return None


class OllamaClient:
    def __init__(self, model: str, url: str | None = None):
        self.model = model
        self.url = (url or os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")).rstrip("/") + "/api/chat"
        self.name = f"ollama:{model}"

    def complete(self, messages, schema, temperature):
        body = {"model": self.model, "messages": messages, "format": schema, "stream": False,
                "think": False, "options": {"temperature": temperature, "num_predict": 120}}
        r = _with_retries(lambda: httpx.post(self.url, json=body, timeout=300))
        r.raise_for_status()
        return r.json()["message"]["content"]


class OpenAICompatClient:
    def __init__(self, model: str, base_url: str | None = None, api_key: str | None = None):
        self.model = model
        self.url = (base_url or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/") + "/chat/completions"
        self.key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.name = f"openai-compatible:{model}"
        self._structured = True  # json_schema first; fall back to json_object if the server rejects it

    def complete(self, messages, schema, temperature):
        def call(fmt):
            body = {"model": self.model, "messages": messages, "temperature": temperature,
                    "max_tokens": 200, "response_format": fmt}
            return _with_retries(lambda: httpx.post(self.url, json=body, timeout=120,
                                                    headers={"Authorization": f"Bearer {self.key}"}), wait_s=5)

        if self._structured:
            r = call({"type": "json_schema", "json_schema": {"name": "action", "schema": schema}})
            if r.status_code == 400:
                self._structured = False
        if not self._structured:
            r = call({"type": "json_object"})
        if r.status_code == 429:  # free tiers rate-limit hard: wait once and retry
            time.sleep(float(r.headers.get("retry-after", 10)))
            r = call({"type": "json_object"} if not self._structured else
                     {"type": "json_schema", "json_schema": {"name": "action", "schema": schema}})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"] or ""


def make_client(provider: str, model: str, base_url: str | None = None) -> LLMClient:
    if provider == "ollama":
        return OllamaClient(model, base_url)
    if provider == "openai":
        return OpenAICompatClient(model, base_url)
    raise ValueError(f"unknown provider {provider!r} (use 'ollama' or 'openai')")
