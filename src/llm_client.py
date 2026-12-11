"""One interface for every LLM, via OpenRouter's OpenAI-compatible Chat Completions API.

Models are chosen in .env (MODEL_A, MODEL_B), so the Task 5a comparison is a flag, not new code.
Every call is logged with tokens, cost, latency, model, purpose and settings.
"""
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

import requests

import logger

API_URL = "https://openrouter.ai/api/v1/chat/completions"
ROOT = Path(__file__).resolve().parent.parent


def _load_env(path: Path = ROOT / ".env") -> None:
    """Tiny .env reader (KEY=value lines), so no extra dependency is needed."""
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"'))


_load_env()


@dataclass
class LLMResult:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost: float | None
    latency_ms: float
    reasoning_tokens: int = 0


def resolve_model(name: str | None) -> str:
    """'A' / 'B' / None -> model id from .env; any other string is used as the id itself."""
    if name in (None, "A"):
        return os.environ.get("MODEL_A", "unset-model-a")
    if name == "B":
        return os.environ.get("MODEL_B", "unset-model-b")
    return name


# Tests replace this with a fake function so they run without network or cost.
_fake = None


def use_fake(fn) -> None:
    global _fake
    _fake = fn


def chat(messages: list[dict], *, purpose: str, model: str | None = None,
         temperature: float = 0.0, max_tokens: int = 400, json_mode: bool = False,
         prompt_version: str | None = None, retries: int = 2) -> LLMResult:
    model_id = resolve_model(model)
    if _fake is not None:
        text = _fake(messages, purpose)
        pt = sum(len(m["content"]) for m in messages) // 4      # rough estimate for offline tests
        result = LLMResult(text, "fake", pt, len(text) // 4, 0.0, 1.0)
    else:
        body = {"model": model_id, "messages": messages,
                "temperature": temperature, "max_tokens": max_tokens}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        effort = os.environ.get("REASONING_EFFORT", "low")
        if effort != "none":
            # Reasoning models (e.g. gpt-oss) spend hidden "thinking" tokens out of max_tokens.
            # Low effort keeps that small so the actual answer is not cut off.
            body["reasoning"] = {"effort": effort}
        headers = {"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
                   "Content-Type": "application/json"}
        last_error = None
        for attempt in range(retries + 1):
            start = time.perf_counter()
            try:
                resp = requests.post(API_URL, headers=headers, data=json.dumps(body), timeout=60)
                latency = (time.perf_counter() - start) * 1000
                if resp.status_code in (429, 500, 502, 503) and attempt < retries:
                    time.sleep(1.5 * (attempt + 1))                 # brief back-off, then retry
                    continue
                resp.raise_for_status()
                data = resp.json()
                usage = data.get("usage", {})
                content = data["choices"][0]["message"].get("content") or ""
                if not content.strip() and attempt < retries:
                    # Empty answer: the token budget went on reasoning. Log it, retry with more room.
                    logger.log_event("empty_llm_output", purpose=purpose, model=model_id,
                                     completion_tokens=usage.get("completion_tokens"),
                                     max_tokens=body["max_tokens"])
                    body["max_tokens"] *= 2
                    continue
                result = LLMResult(
                    text=content,
                    model=data.get("model", model_id),
                    prompt_tokens=usage.get("prompt_tokens", 0),
                    completion_tokens=usage.get("completion_tokens", 0),
                    cost=usage.get("cost"),
                    latency_ms=latency,
                    reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0))
                break
            except (requests.RequestException, KeyError, ValueError) as e:
                last_error = e
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
        else:
            logger.log_llm(purpose=purpose, model=model_id, ok=False, error=str(last_error))
            raise RuntimeError(f"LLM call failed after {retries + 1} attempts: {last_error}")

    logger.log_llm(purpose=purpose, model=result.model, prompt_version=prompt_version,
                   temperature=temperature, json_mode=json_mode,
                   prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens,
                   reasoning_tokens=result.reasoning_tokens,
                   cost=result.cost, latency_ms=round(result.latency_ms, 1), ok=True,
                   output=result.text[:500])
    return result
