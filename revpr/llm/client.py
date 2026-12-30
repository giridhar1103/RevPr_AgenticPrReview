"""Provider-agnostic model client (ADR 0009), built on LangChain chat models.

Providers and role assignments come from a JSON file outside the repository
(`REVPR_PROVIDERS`). Two provider types are supported:

- `anthropic`: the Claude API through `ChatAnthropic`.
- `openai`: the OpenAI API, or any compatible endpoint with a `base_url`, through `ChatOpenAI`.

API keys are read from the environment variable each provider names. Every call is traced as an
OpenInference LLM span.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Callable


from ..config import settings
from ..tracing import span

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

_sema = threading.BoundedSemaphore(int(os.environ.get("REVPR_LLM_CONCURRENCY", "2")))


class LLMError(Exception):
    pass


class SchemaError(LLMError):
    """The model could not produce output that matches the schema it was given."""


@dataclass
class LLMResult:
    text: str
    model: str
    latency_ms: int
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: float | None = None


def _load_config() -> dict:
    path = settings.providers_file
    if not os.path.isfile(path):
        raise LLMError(f"no provider config at {path}")
    with open(path) as fh:
        return json.load(fh)


_config: dict | None = None


def config() -> dict:
    global _config
    if _config is None:
        _config = _load_config()
    return _config


def role_label(role: str) -> str:
    cfg = config()
    pid = cfg["roles"].get(role, cfg["roles"].get("default"))
    return cfg["providers"][pid].get("label", pid)


# -- chat models --------------------------------------------------------------------------

KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}

# Stop reasons that mean the reply is incomplete or was declined.
UNUSABLE = {"refusal", "content_filter", "max_tokens", "length", "model_context_window_exceeded"}


def chat_model(p: dict) -> BaseChatModel:
    """The LangChain chat model for one provider entry. Vendor packages take seconds to load, so
    only the one in use is imported, at its first call."""
    return _build(json.dumps(p, sort_keys=True))


@lru_cache(maxsize=16)
def _build(entry: str) -> BaseChatModel:
    p = json.loads(entry)
    kind = p.get("type")
    if kind not in KEY_ENV:
        raise LLMError(f"unknown provider type {kind!r}; use anthropic or openai")
    key_env = p.get("api_key_env", KEY_ENV[kind])
    key = os.environ.get(key_env)
    if not key:
        if kind == "anthropic" or not p.get("base_url"):
            raise LLMError(f"set {key_env} to use {p['model']}")
        key = "unused"  # a local endpoint without authentication
    # complete() does the retrying, so the client does not retry underneath it.
    args: dict[str, Any] = {"model": p["model"], "api_key": key, "max_retries": 0,
                            "timeout": p.get("timeout", 240)}
    if p.get("base_url"):
        args["base_url"] = p["base_url"]
    if kind == "anthropic":
        if p.get("effort"):
            args["effort"] = p["effort"]
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(max_tokens=p.get("max_tokens", 16000), **args)
    if p.get("effort"):
        args["reasoning_effort"] = p["effort"]
    if p.get("max_tokens"):
        args["max_tokens"] = p["max_tokens"]
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(**args)


def has_open_map(schema: Any) -> bool:
    """Whether a schema holds an object with no listed keys. Structured output returns those
    empty without an error, so such a schema is left to the prompt and validated here."""
    if isinstance(schema, list):
        return any(has_open_map(v) for v in schema)
    if not isinstance(schema, dict):
        return False
    if schema.get("type") == "object" and not schema.get("properties"):
        return True
    return any(has_open_map(v) for v in schema.values())


def _call(p: dict, system: str, prompt: str, schema: dict | None) -> LLMResult:
    llm = chat_model(p)
    messages = [("system", system), ("human", prompt)]
    enforce = schema is not None and p.get("json_schema", True) and not has_open_map(schema)
    t0 = time.monotonic()
    try:
        if enforce:
            out = llm.with_structured_output({"title": "result", **schema}, method="json_schema",
                                             include_raw=True).invoke(messages)
            reply, parsed = out["raw"], out["parsed"]
        else:
            reply, parsed = llm.invoke(messages), None
    except Exception as e:  # noqa: BLE001 - each vendor SDK has its own error classes
        status = getattr(e, "status_code", None)
        raise LLMError(f"{p['model']} HTTP {status}: {str(e)[:300]}" if status
                       else f"{p['model']} {type(e).__name__}: {str(e)[:300]}") from e
    ms = int((time.monotonic() - t0) * 1000)
    meta = reply.response_metadata
    stop = str(meta.get("stop_reason") or meta.get("finish_reason") or "")
    if stop == "schema_enforcement_failed":
        raise SchemaError("the output did not match the schema")
    if stop in UNUSABLE:
        raise LLMError(f"unusable reply: {stop}")
    usage = reply.usage_metadata or {}
    tin, tout = usage.get("input_tokens"), usage.get("output_tokens")
    return LLMResult(json.dumps(parsed) if parsed is not None else reply.text, p["model"], ms,
                     tin, tout, _cost(p, tin, tout))


def _cost(p: dict, tokens_in: int | None, tokens_out: int | None) -> float | None:
    """Cost in dollars when the provider entry has `price_per_mtok`."""
    price = p.get("price_per_mtok")
    if not price or tokens_in is None:
        return None
    return (tokens_in * price["input"] + (tokens_out or 0) * price["output"]) / 1_000_000


# -- public API ---------------------------------------------------------------------------

def complete(role: str, system: str, prompt: str, schema: dict | None = None,
             enforce_schema: bool = True) -> LLMResult:
    cfg = config()
    pid = cfg["roles"].get(role, cfg["roles"].get("default"))
    p = cfg["providers"][pid]
    with span(f"llm.{role}", "LLM", input=prompt[-6000:]) as s:
        s.set("llm.model_name", p.get("label", pid))
        s.set("llm.provider", p.get("vendor", "unknown"))
        s.set("llm.system", system[:2000])
        res = None
        for attempt in range(3):
            try:
                with _sema:
                    res = _call(p, system, prompt, schema if enforce_schema else None)
                break
            except LLMError as e:
                s.set(f"retry_{attempt + 1}", str(e)[:300])
                if attempt == 2 or isinstance(e, SchemaError):
                    raise
                time.sleep(5 * (attempt + 1) ** 2)
        s.output(res.text[:8000])
        if res.tokens_in is not None:
            s.set("llm.token_count.prompt", res.tokens_in)
        if res.tokens_out is not None:
            s.set("llm.token_count.completion", res.tokens_out)
        if res.cost_usd is not None:
            s.set("llm.cost_usd", res.cost_usd)
        s.set("latency_ms", res.latency_ms)
    return res


def extract_json(text: str) -> Any:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise LLMError("no JSON object in model output")
    return json.loads(text[start:end + 1])


def complete_json(role: str, system: str, prompt: str, schema: dict,
                  validate: Callable[[Any], Any] | None = None) -> tuple[Any, LLMResult]:
    """Call a model for a JSON object; retry once with the validation error appended."""
    last_err = ""
    prompt = (f"{prompt}\n\nReply with a single JSON object that validates against this JSON "
              f"schema. No prose before or after it.\n{json.dumps(schema)}")
    for attempt in range(2):
        p = prompt if attempt == 0 else (
            prompt + f"\n\nYour previous reply was invalid: {last_err}\n"
                     "Reply again with one JSON object that matches the schema.")
        try:
            res = complete(role, system, p, schema)
        except SchemaError:
            # Ask again without enforcement and validate the parsed JSON ourselves.
            res = complete(role, system, p, schema, enforce_schema=False)
        try:
            obj = extract_json(res.text)
            return (validate(obj) if validate else obj), res
        except Exception as e:  # noqa: BLE001
            last_err = str(e)[:300]
    raise LLMError(f"invalid JSON after retry: {last_err}")
