#!/usr/bin/env python3
"""One generic LLM client. Providers are pluggable; nothing above this layer
knows which one is in use.

    from llm import get_provider, Message
    p = get_provider()                      # from ALPHA_LLM_PROVIDER
    r = p.complete([Message("user", "hi")], json_mode=True)

Design notes, each one deliberate:

* **stdlib only.** `urllib.request`, no vendor SDK. Every provider here is a URL,
  a header set and a request/response shape, so adding one is ~25 lines and the
  server needs no new package.
* **Neutral message shape.** `Message(role, text, images=[...])`. Each provider
  renders it into its own wire format — OpenAI wants `image_url` with a data
  URI, Anthropic wants `source.base64`. Callers never see that.
* **Keys never come from argv.** Only the environment or a `0600` file. A key in
  argv is readable by any `ps` on the box for the life of the process; that
  lesson is already in CLAUDE.md and this module is new code, so it does not
  repeat it.
* **An OpenAI-compatible `base_url` covers most of the field** — vLLM, Ollama,
  OpenRouter, Together, Groq, Azure. Point `ALPHA_LLM_BASE_URL` at them and the
  `openai` provider works unchanged.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_TIMEOUT = 120
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504}


class LLMError(RuntimeError):
    pass


@dataclass
class Message:
    role: str                       # "system" | "user" | "assistant"
    text: str
    images: list[str | Path] = field(default_factory=list)


@dataclass
class Result:
    text: str
    provider: str
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int = 0
    raw: dict | None = None

    @property
    def tokens(self) -> int:
        return (self.prompt_tokens or 0) + (self.completion_tokens or 0)


def _data_uri(p: str | Path) -> tuple[str, str]:
    p = Path(p)
    if not p.exists():
        raise LLMError(f"image not found: {p}")
    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    b64 = base64.b64encode(p.read_bytes()).decode()
    return mime, b64


def _post(url: str, headers: dict, body: dict, timeout: int,
          retries: int = 3) -> dict:
    data = json.dumps(body).encode()
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            detail = e.read().decode()[:600]
            last = LLMError(f"HTTP {e.code} from {url}: {detail}")
            if e.code not in RETRY_STATUS or attempt == retries:
                raise last
        except (urllib.error.URLError, TimeoutError) as e:
            last = LLMError(f"{type(e).__name__} calling {url}: {e}")
            if attempt == retries:
                raise last
        sleep = 2 ** attempt
        time.sleep(sleep)
    raise last or LLMError("unreachable")


def _read_key(env_names: tuple[str, ...], provider: str) -> str:
    for n in env_names:
        v = os.environ.get(n)
        if v:
            return v.strip()
    # a 0600 file is the other accepted source; still never argv
    path = os.environ.get("ALPHA_LLM_KEY_FILE")
    if path and Path(path).exists():
        return Path(path).read_text().strip()
    raise LLMError(
        f"no API key for provider '{provider}'. Set one of "
        f"{', '.join(env_names)} in the environment (on the server that is "
        f"/etc/alpha/alpha.env), or ALPHA_LLM_KEY_FILE=<path to a 0600 file>. "
        f"Never pass a key on the command line.")


class Provider:
    name = "abstract"

    def __init__(self, model: str, base_url: str | None = None,
                 timeout: int = DEFAULT_TIMEOUT,
                 temperature: float | None = None):
        if not model:
            raise LLMError(
                "no model set. Pass --model or set ALPHA_LLM_MODEL. There is "
                "deliberately no default: provider line-ups change, and a "
                "hardcoded model name silently becomes wrong.")
        self.model = model
        self.base_url = (base_url or self.DEFAULT_BASE).rstrip("/")
        self.timeout = timeout
        self.temperature = temperature

    def complete(self, messages: list[Message], *, json_mode: bool = False,
                 max_tokens: int = 4096, cache_key: str | None = None) -> Result:
        raise NotImplementedError


class OpenAIProvider(Provider):
    """Chat Completions. Also serves every OpenAI-compatible endpoint —
    set ALPHA_LLM_BASE_URL and this class is the whole integration."""
    name = "openai"
    DEFAULT_BASE = "https://api.openai.com/v1"
    KEY_ENV = ("ALPHA_LLM_API_KEY", "OPENAI_API_KEY")

    def _render(self, m: Message) -> dict:
        if not m.images:
            return {"role": m.role, "content": m.text}
        content: list[dict] = [{"type": "text", "text": m.text}]
        for img in m.images:
            mime, b64 = _data_uri(img)
            content.append({"type": "image_url",
                            "image_url": {"url": f"data:{mime};base64,{b64}"}})
        return {"role": m.role, "content": content}

    def complete(self, messages, *, json_mode=False, max_tokens=4096,
                 cache_key=None) -> Result:
        body = {
            "model": self.model,
            "messages": [self._render(m) for m in messages],
            "max_completion_tokens": max_tokens,
        }
        # Routing hint for the prompt cache. NOT what makes caching work — the
        # stable prefix has to be its own message; see the note in
        # note_analyze.build_messages. Measured: with the key but a variable
        # tail in the same message, cached_tokens stayed 0 across three calls.
        if cache_key:
            body["prompt_cache_key"] = cache_key
        # Only send temperature if it was explicitly asked for. Newer models
        # reject anything but the default and fail the whole request:
        #   "Unsupported value: 'temperature' does not support 0.2 with this
        #    model. Only the default (1) value is supported."
        # gpt-5.6-terra returned exactly that on the first live call, so a
        # hardcoded 0.2 made the provider unusable with it.
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        key = _read_key(self.KEY_ENV, self.name)
        r = _post(f"{self.base_url}/chat/completions",
                  {"Authorization": f"Bearer {key}",
                   "Content-Type": "application/json"},
                  body, self.timeout)
        try:
            text = r["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError):
            raise LLMError(f"unexpected response shape: {json.dumps(r)[:400]}")
        u = r.get("usage") or {}
        cached = ((u.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
        return Result(text, self.name, r.get("model") or self.model,
                      u.get("prompt_tokens"), u.get("completion_tokens"), cached, r)


class AnthropicProvider(Provider):
    name = "anthropic"
    DEFAULT_BASE = "https://api.anthropic.com/v1"
    KEY_ENV = ("ALPHA_LLM_API_KEY", "ANTHROPIC_API_KEY")

    def _render(self, m: Message) -> dict:
        if not m.images:
            return {"role": m.role, "content": m.text}
        content: list[dict] = [{"type": "text", "text": m.text}]
        for img in m.images:
            mime, b64 = _data_uri(img)
            content.append({"type": "image",
                            "source": {"type": "base64", "media_type": mime,
                                       "data": b64}})
        return {"role": m.role, "content": content}

    def complete(self, messages, *, json_mode=False, max_tokens=4096,
                 cache_key=None) -> Result:
        # Anthropic takes the system prompt as a top-level field, not a message.
        system = "\n\n".join(m.text for m in messages if m.role == "system")
        turns = [self._render(m) for m in messages if m.role != "system"]
        body = {"model": self.model, "messages": turns,
                "max_tokens": max_tokens}
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if system:
            body["system"] = system
        key = _read_key(self.KEY_ENV, self.name)
        r = _post(f"{self.base_url}/messages",
                  {"x-api-key": key, "anthropic-version": "2023-06-01",
                   "Content-Type": "application/json"},
                  body, self.timeout)
        try:
            text = "".join(b.get("text", "") for b in r["content"]
                           if b.get("type") == "text")
        except (KeyError, TypeError):
            raise LLMError(f"unexpected response shape: {json.dumps(r)[:400]}")
        u = r.get("usage") or {}
        return Result(text, self.name, r.get("model") or self.model,
                      u.get("input_tokens"), u.get("output_tokens"),
                      u.get("cache_read_input_tokens") or 0, r)


class FixtureProvider(Provider):
    """Offline provider: returns a recorded response instead of calling out.

    Exists so the whole analyse -> validate -> write path is testable with no
    key and no network, and so a prompt change can be diffed without spending
    tokens. Point ALPHA_LLM_FIXTURES at a directory of `<key>.json` files; the
    key is passed per call by the driver.
    """
    name = "fixture"
    DEFAULT_BASE = "file://"

    def __init__(self, model="fixture", base_url=None, timeout=0,
                 temperature=None):
        self.model = model or "fixture"
        self.base_url = os.environ.get("ALPHA_LLM_FIXTURES", "./fixtures")
        self.timeout = timeout
        self.temperature = temperature
        self.key: str | None = None
        self._calls: dict[str, int] = {}

    def complete(self, messages, *, json_mode=False, max_tokens=4096,
                 cache_key=None) -> Result:
        d = Path(self.base_url)
        f = d / f"{self.key}.json" if self.key else None
        if not f or not f.exists():
            raise LLMError(f"no fixture at {f} (ALPHA_LLM_FIXTURES={d})")
        payload = json.loads(f.read_text())
        # A fixture that is a LIST is a scripted sequence: reply n for call n.
        # Without it the repair loop is untestable offline, because a static
        # fixture returns the same invalid object forever.
        if isinstance(payload, list):
            i = self._calls.get(self.key, 0)
            self._calls[self.key] = i + 1
            payload = payload[min(i, len(payload) - 1)]
        return Result(json.dumps(payload), self.name, self.model, 0, 0, 0)


PROVIDERS = {p.name: p for p in (OpenAIProvider, AnthropicProvider,
                                 FixtureProvider)}


def get_provider(name: str | None = None, model: str | None = None,
                 base_url: str | None = None, timeout: int | None = None,
                 temperature: float | None = None) -> Provider:
    """Flags beat environment beats default. `openai` is the default provider."""
    name = (name or os.environ.get("ALPHA_LLM_PROVIDER") or "openai").lower()
    if name not in PROVIDERS:
        raise LLMError(f"unknown provider '{name}'. "
                       f"Available: {', '.join(sorted(PROVIDERS))}. "
                       f"For any OpenAI-compatible endpoint use "
                       f"provider=openai with ALPHA_LLM_BASE_URL.")
    return PROVIDERS[name](
        model=model or os.environ.get("ALPHA_LLM_MODEL") or "",
        base_url=base_url or os.environ.get("ALPHA_LLM_BASE_URL"),
        timeout=timeout or int(os.environ.get("ALPHA_LLM_TIMEOUT", DEFAULT_TIMEOUT)),
        # Unset by default: see the note in OpenAIProvider.complete.
        temperature=(temperature if temperature is not None
                     else (float(os.environ["ALPHA_LLM_TEMPERATURE"])
                           if os.environ.get("ALPHA_LLM_TEMPERATURE") else None)),
    )


def extract_json(text: str) -> dict:
    """Pull one JSON object out of a completion.

    JSON mode is requested, but not every provider honours it and some wrap the
    object in a ```json fence or a sentence. Try the whole string, then the
    outermost braces.
    """
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("```", 2)[1]
        t = t[4:] if t.lower().startswith("json") else t
        t = t.strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(t[i:j + 1])
        except json.JSONDecodeError as e:
            raise LLMError(f"model did not return JSON: {e}\n{t[:400]}")
    raise LLMError(f"model did not return JSON:\n{t[:400]}")
