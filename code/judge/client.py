"""Model client with a response cache.

Provider and model come from configuration, not code:
  JUDGE_MODE   auto (default: call when credentials exist, else cache only) | cache | off
  JUDGE_MODEL  model ID (default au.anthropic.claude-sonnet-4-6, Claude Sonnet 4.6 on Bedrock)
  AWS_REGION   Bedrock region (default: the AWS profile's region)
Responses are cached by a hash of model, prompt version and packet, so a rerun
makes no calls and reproduces the same output.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

CACHE_DIR = Path(__file__).resolve().parents[1] / "cache" / "judgement"
USAGE_LOG = Path(__file__).resolve().parents[1] / "cache" / "usage.jsonl"
DEFAULT_MODEL = "au.anthropic.claude-sonnet-4-6"
_lock = threading.Lock()
_client = None


def mode() -> str:
    return os.environ.get("JUDGE_MODE", "auto").strip().lower()


def model_id() -> str:
    return os.environ.get("JUDGE_MODEL", DEFAULT_MODEL)


def cache_key(model: str, prompt_version: str, packet_text: str) -> str:
    return hashlib.sha256(f"{model}|{prompt_version}|{packet_text}".encode("utf-8")).hexdigest()


def cached(key: str) -> dict | None:
    p = CACHE_DIR / f"{key}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _store(key: str, rec: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_DIR / f"{key}.json.tmp"
    tmp.write_text(json.dumps(rec, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    tmp.replace(CACHE_DIR / f"{key}.json")


def credentials_available() -> bool:
    try:
        import boto3  # noqa: F401  (installed with anthropic[bedrock])
        return boto3.Session().get_credentials() is not None
    except Exception:  # noqa: BLE001 - no SDK or no credentials means cache-only
        return False


def _get_client():
    global _client
    with _lock:
        if _client is None:
            from anthropic import AnthropicBedrock
            import boto3
            region = os.environ.get("AWS_REGION") or boto3.Session().region_name
            _client = AnthropicBedrock(aws_region=region, max_retries=4, timeout=600)
    return _client


def call(case_id: str, key: str, system: str, content: list[dict], schema: dict, prompt_version: str) -> dict:
    """Return the cached record for ``key`` or make one call and cache it.

    The record holds the parsed JSON (``output``), the stop reason and usage.
    Raises RuntimeError when a call is needed but not allowed.
    """
    hit = cached(key)
    if hit is not None:
        return {**hit, "from_cache": True}
    if mode() != "auto" or not credentials_available():
        raise RuntimeError("needs_model_call")
    client = _get_client()
    t0 = time.time()
    resp = client.messages.create(
        model=model_id(),
        max_tokens=16000,
        thinking={"type": "adaptive"},
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": content}],
    )
    u = resp.usage
    usage = {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
             "cache_read_input_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
             "cache_creation_input_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0}
    output, error = None, None
    if resp.stop_reason == "refusal":
        error = "refusal"
    elif resp.stop_reason == "max_tokens":
        error = "max_tokens"
    else:
        text = next((b.text for b in resp.content if b.type == "text"), None)
        try:
            output = json.loads(text) if text else None
        except json.JSONDecodeError:
            error = "invalid_json"
    rec = {"case_id": case_id, "model": model_id(), "prompt_version": prompt_version, "stop_reason": resp.stop_reason,
           "output": output, "error": error, "usage": usage, "seconds": round(time.time() - t0, 1)}
    _store(key, rec)
    with _lock:
        USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(USAGE_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"case_id": case_id, "key": key, "model": rec["model"], **usage,
                                 "stop_reason": resp.stop_reason, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}) + "\n")
    return {**rec, "from_cache": False}
