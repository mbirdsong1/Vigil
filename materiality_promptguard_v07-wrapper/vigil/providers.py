"""One interface over OpenAI, Claude, Gemini, LM Studio and Ollama."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import requests

KEY_FILE = Path(__file__).resolve().parent / "provider_keys.json"

PROVIDERS: dict[str, dict[str, Any]] = {
    "freellm": {"label": "FreeLLMAPI", "local": False, "base": "http://127.0.0.1:31415/v1",
                "key_env": "FREELLMAPI_API_KEY", "base_env": "FREELLMAPI_BASE_URL"},
    "openai": {"label": "OpenAI", "local": False, "base": "https://api.openai.com/v1", "key_env": "OPENAI_API_KEY"},
    "anthropic": {"label": "Claude", "local": False, "base": "https://api.anthropic.com/v1", "key_env": "ANTHROPIC_API_KEY"},
    "gemini": {"label": "Gemini", "local": False, "base": "https://generativelanguage.googleapis.com/v1beta/openai",
               "key_env": "GEMINI_API_KEY"},
    "lmstudio": {"label": "LM Studio", "local": True, "base": "http://127.0.0.1:1234/v1",
                 "key_env": "LMSTUDIO_API_KEY", "base_env": "LMSTUDIO_BASE_URL", "default_key": "lm-studio"},
    "ollama": {"label": "Ollama", "local": True, "base": "http://127.0.0.1:11434/v1",
               "key_env": "OLLAMA_API_KEY", "base_env": "OLLAMA_BASE_URL", "default_key": "ollama"},
}

# OpenAI's model list also contains models that cannot answer a text chat.
OPENAI_SKIP = ("embedding", "whisper", "tts", "audio", "realtime", "transcribe", "image", "dall-e",
               "moderation", "sora", "davinci", "babbage", "search", "instruct", "computer-use")


class ProviderError(Exception):
    pass


def _saved() -> dict[str, Any]:
    try:
        return json.loads(KEY_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def config(provider: str) -> tuple[str, str]:
    """Return (base_url, api_key). A key saved in the app wins over .env."""
    if provider not in PROVIDERS:
        raise ProviderError(f"Unknown provider: {provider}")
    spec, saved = PROVIDERS[provider], _saved().get(provider, {})
    base = spec["base"]
    if spec.get("base_env"):  # Cloud endpoints are fixed so a saved key can only go to its own provider.
        base = saved.get("base_url") or os.getenv(spec["base_env"]) or base
    key = saved.get("api_key") or os.getenv(spec["key_env"], "") or spec.get("default_key", "")
    return base.rstrip("/"), key


def save(provider: str, api_key: str | None = None, base_url: str | None = None) -> None:
    """None keeps the current value; an empty string removes it."""
    if provider not in PROVIDERS:
        raise ProviderError(f"Unknown provider: {provider}")
    data = _saved()
    entry = data.setdefault(provider, {})
    for field, value in (("api_key", api_key), ("base_url", base_url)):
        if value is None:
            continue
        if value.strip():
            entry[field] = value.strip()
        else:
            entry.pop(field, None)
    KEY_FILE.write_text(json.dumps(data, indent=2), "utf-8")
    try:
        os.chmod(KEY_FILE, 0o600)
    except OSError:
        pass


def saved_secrets() -> list[str]:
    return [v["api_key"] for k, v in _saved().items()
            if k in PROVIDERS and not PROVIDERS[k]["local"] and v.get("api_key")]


def _headers(provider: str, key: str) -> dict[str, str]:
    if provider == "anthropic":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    return {"Authorization": f"Bearer {key}"}


def _request(method: str, provider: str, url: str, key: str, timeout: Any, body: dict | None = None) -> dict:
    label = PROVIDERS[provider]["label"]
    try:
        r = requests.request(method, url, headers=_headers(provider, key), json=body, timeout=timeout)
    except requests.RequestException as exc:
        raise ProviderError(f"Could not reach {label} ({type(exc).__name__}).")
    if r.status_code >= 400:
        try:
            payload = r.json()
            if isinstance(payload, list):
                payload = payload[0]
            error = payload.get("error", payload)
            message = error.get("message", error) if isinstance(error, dict) else error
        except (ValueError, AttributeError, IndexError):
            message = r.text
        message = str(message)
        if key:
            message = message.replace(key, "[key]")
        raise ProviderError(f"{label} returned {r.status_code}: {message[:400]}")
    try:
        return r.json()
    except ValueError:
        raise ProviderError(f"{label} returned a response that was not JSON.")


def list_models(provider: str) -> list[str]:
    base, key = config(provider)
    spec = PROVIDERS[provider]
    if not key:
        raise ProviderError("Add an API key to connect.")
    url = base + "/models" + ("?limit=1000" if provider == "anthropic" else "")
    data = _request("GET", provider, url, key, (3, 6) if spec["local"] else (5, 15))
    ids = [str(m.get("id", "")).removeprefix("models/") for m in data.get("data") or []]
    if provider == "openai":
        ids = sorted((i for i in ids if i.startswith(("gpt-", "o1", "o3", "o4", "chat"))
                      and not any(word in i for word in OPENAI_SKIP)), reverse=True)
    elif provider == "gemini":
        ids = sorted((i for i in ids if i.startswith("gemini")
                      and not any(word in i for word in ("embedding", "image", "tts", "audio", "live"))), reverse=True)
    elif spec["local"]:
        ids = [i for i in ids if "embed" not in i.lower()]
    if provider == "freellm":  # "auto" lets FreeLLMAPI choose, so it is offered first.
        ids = ["auto"] + [i for i in ids if i != "auto" and not any(w in i.lower() for w in ("embed", "tts", "whisper"))]
    return [i for i in ids if i]


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def complete(provider: str, model: str, messages: list[dict[str, str]], system: str = "",
             utility: bool = False, timeout: int = 300) -> str:
    """Send a conversation and return the reply text.

    utility=True is for the scanner and the decision reader: deterministic where the server allows it.
    Sampling settings are never sent to cloud providers because many current models reject them.
    """
    base, key = config(provider)
    if not key:
        raise ProviderError(f"Add an API key for {PROVIDERS[provider]['label']} on the Models page.")
    truncated = False
    if provider == "openai":
        body: dict[str, Any] = {"model": model, "input": messages, "store": False}
        if system:
            body["instructions"] = system
        data = _request("POST", provider, base + "/responses", key, (10, timeout), body)
        answer = "".join(c.get("text", "") or c.get("refusal", "")
                         for item in data.get("output") or [] if item.get("type") == "message"
                         for c in item.get("content") or [])
        truncated = data.get("status") == "incomplete"
    elif provider == "anthropic":
        body = {"model": model, "max_tokens": 8192, "messages": messages}
        if system:
            body["system"] = system
        data = _request("POST", provider, base + "/messages", key, (10, timeout), body)
        answer = "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text")
        truncated = data.get("stop_reason") == "max_tokens"
    else:
        full = ([{"role": "system", "content": system}] if system else []) + messages
        body = {"model": model, "messages": full, "stream": False}
        if utility and PROVIDERS[provider]["local"]:
            body["temperature"] = 0
        data = _request("POST", provider, base + "/chat/completions", key, (10, timeout), body)
        choice = (data.get("choices") or [{}])[0]
        answer = _text((choice.get("message") or {}).get("content"))
        truncated = choice.get("finish_reason") == "length"
    if not answer.strip():
        raise ProviderError("The model returned no text." + (" It hit its output limit." if truncated else ""))
    return answer + ("\n\n[Reply cut off at the model's output limit.]" if truncated and not utility else "")
