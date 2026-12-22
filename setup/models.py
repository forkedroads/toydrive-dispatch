"""Model presets + OpenClaw model-config fragment generation.

The setup wizard lets each user choose their own model provider/chain instead
of inheriting a hard-coded one. This module validates that choice, derives the
inference hosts OpenShell must allow, and renders an ``openclaw.models.json``
fragment that the deploy step merges into ``~/.openclaw/openclaw.json``.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

DEFAULT_PRIMARY = "meta/muse-ember-1.1"
DEFAULT_FALLBACKS = [
    "openrouter/nvidia/nemotron-3.5-lightning:free",
    "openrouter/z-ai/glm-5.3:free",
    "openrouter/deepseek/deepseek-v4.1-flash-1214",
    "google/gemini-3.8-flash",
]
DEFAULT_META_PROVIDER = {
    "baseUrl": "https://api.meta.ai/v1",
    "api": "openai-completions",
    "apiKey": "${MODEL_API_KEY}",
    "models": [{"id": "muse-ember-1.1", "name": "Meta Muse Ember 1.1 (direct)"}],
}

MODEL_PRESETS: dict[str, dict[str, str]] = {
    "default": {
        "label": "Default chain",
        "description": "Meta Ember -> OpenRouter free tiers -> Gemini (needs provider keys)",
    },
    "openrouter": {
        "label": "OpenRouter only",
        "description": "One OpenRouter model (free or paid), one key",
    },
    "openai_compatible": {
        "label": "OpenAI-compatible endpoint",
        "description": "Custom base URL + model ID (hosted or self-hosted)",
    },
    "local": {
        "label": "Local model",
        "description": "Ollama / llama.cpp / vLLM OpenAI-compatible URL, no key",
    },
    "skip": {
        "label": "Skip for now",
        "description": "No model config yet; local board still works",
    },
}

# env var name -> key file name (mirrors wizard.KEY_FILES / cli.KEY_FILE_ENV_VARS)
ENV_TO_KEY_FILE = {
    "OPENROUTER_API_KEY": "openrouter",
    "MODEL_API_KEY": "meta_model",
    "GEMINI_API_KEY": "gemini_key",
    "CUSTOM_MODEL_API_KEY": "custom_model",
}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-") or "custom"


def validate_model_id(value: str) -> str | None:
    text = str(value or "").strip()
    if not text:
        return "Model ID is required (e.g. nvidia/nemotron-3.5-lightning:free)."
    if any(ch.isspace() for ch in text):
        return "Model ID must not contain spaces."
    return None


def validate_base_url(value: str) -> str | None:
    text = str(value or "").strip()
    if not text:
        return "Base URL is required (e.g. https://api.example.com/v1)."
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "Enter a full http(s) URL with a hostname."
    try:
        parsed.port  # noqa: B018 - raises ValueError on invalid port
    except ValueError:
        return "Base URL has an invalid port."
    return None


def endpoint_from_url(url: str) -> dict[str, Any]:
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return {"host": host, "port": int(port)}


def normalize_models(raw: Any, *, keys: dict[str, str] | None = None) -> dict[str, Any]:
    """Validate answers['models'] and return the canonical model plan."""
    keys = keys or {}
    if raw is None:
        raw = {"preset": "default"}
    if isinstance(raw, str):
        raw = {"preset": raw}
    if not isinstance(raw, dict):
        raise ValueError("'models' must be an object with a 'preset'.")

    preset = str(raw.get("preset") or "default").strip().lower()
    if preset not in MODEL_PRESETS:
        raise ValueError(
            f"Unknown models preset {preset!r}; choose one of: {', '.join(MODEL_PRESETS)}."
        )

    out: dict[str, Any] = {
        "preset": preset,
        "primary": "",
        "fallbacks": [],
        "providers": {},
        "env": [],
        "inference_endpoints": [],
    }

    def _env_for(names: list[str]) -> list[str]:
        return [name for name in names if keys.get(ENV_TO_KEY_FILE.get(name, ""), "")]

    if preset == "default":
        out["primary"] = DEFAULT_PRIMARY
        out["fallbacks"] = list(DEFAULT_FALLBACKS)
        out["providers"] = {"meta": json.loads(json.dumps(DEFAULT_META_PROVIDER))}
        out["env"] = _env_for(["OPENROUTER_API_KEY", "MODEL_API_KEY", "GEMINI_API_KEY"])
        out["inference_endpoints"] = [
            {"host": "api.meta.ai", "port": 443},
            {"host": "openrouter.ai", "port": 443},
            {"host": "generativelanguage.googleapis.com", "port": 443},
        ]
    elif preset == "openrouter":
        model_id = str(raw.get("model_id") or raw.get("model") or "nvidia/nemotron-3.5-lightning:free").strip()
        problem = validate_model_id(model_id)
        if problem:
            raise ValueError(f"OpenRouter model: {problem}")
        out["primary"] = f"openrouter/{model_id}"
        out["env"] = _env_for(["OPENROUTER_API_KEY"])
        out["inference_endpoints"] = [{"host": "openrouter.ai", "port": 443}]
    elif preset in ("openai_compatible", "local"):
        if preset == "local":
            base_url = str(raw.get("base_url") or "http://host.docker.internal:11434/v1").strip()
            model_id = str(raw.get("model_id") or raw.get("model") or "llama3.1").strip()
            provider_id = _slug(raw.get("provider_id") or "local")
            provider_name = str(raw.get("name") or "Local model").strip()
        else:
            base_url = str(raw.get("base_url") or "").strip()
            model_id = str(raw.get("model_id") or raw.get("model") or "").strip()
            provider_id = _slug(raw.get("provider_id") or "custom")
            provider_name = str(raw.get("name") or model_id or "Custom model").strip()
        url_problem = validate_base_url(base_url)
        if url_problem:
            raise ValueError(f"Model base URL: {url_problem}")
        model_problem = validate_model_id(model_id)
        if model_problem:
            raise ValueError(f"Model ID: {model_problem}")
        provider: dict[str, Any] = {
            "baseUrl": base_url,
            "api": str(raw.get("api") or "openai-completions"),
            "models": [{"id": model_id, "name": provider_name}],
        }
        has_key = bool(keys.get("custom_model"))
        if preset == "openai_compatible" and has_key:
            provider["apiKey"] = "${CUSTOM_MODEL_API_KEY}"
        out["providers"] = {provider_id: provider}
        out["primary"] = f"{provider_id}/{model_id}"
        out["env"] = _env_for(["CUSTOM_MODEL_API_KEY"]) if preset == "openai_compatible" else []
        out["inference_endpoints"] = [endpoint_from_url(base_url)]
    # preset == "skip": leave everything empty

    # de-duplicate inference endpoints while preserving order
    seen: set[tuple[str, int]] = set()
    unique: list[dict[str, Any]] = []
    for ep in out["inference_endpoints"]:
        key = (ep["host"], int(ep["port"]))
        if key not in seen:
            seen.add(key)
            unique.append(ep)
    out["inference_endpoints"] = unique
    return out


def model_chain_label(models: dict[str, Any]) -> str:
    preset = models.get("preset") or "skip"
    if preset == "skip" or not models.get("primary"):
        return "skipped (configure later)"
    primary = models["primary"]
    fallbacks = models.get("fallbacks") or []
    if fallbacks:
        return f"{primary} (+{len(fallbacks)} fallback{'s' if len(fallbacks) != 1 else ''})"
    return primary


def generate_openclaw_models(models: dict[str, Any]) -> str:
    """Render the OpenClaw config fragment (pure JSON, mergeable)."""
    fragment: dict[str, Any] = {}
    env = models.get("env") or []
    if env:
        fragment["env"] = {name: f"${{{name}}}" for name in env}
    providers = models.get("providers") or {}
    if providers:
        fragment["models"] = {"providers": providers}
    primary = models.get("primary") or ""
    if primary:
        fallbacks = list(models.get("fallbacks") or [])
        model_cfg: dict[str, Any] = {"primary": primary}
        if fallbacks:
            model_cfg["fallbacks"] = fallbacks
        refs = [primary, *fallbacks]
        fragment["agents"] = {
            "defaults": {
                "model": model_cfg,
                "models": {ref: {} for ref in refs},
            }
        }
    return json.dumps(fragment, indent=2) + "\n"
