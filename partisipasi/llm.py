"""DeepSeek chat client (OpenAI-compatible) with tool calling.

    DEEPSEEK_API_KEY=sk-...
    DEEPSEEK_MODEL=deepseek-chat      # deepseek-chat supports tools; deepseek-reasoner does not
    DEEPSEEK_BASE=https://api.deepseek.com

Only `deepseek-chat` is used for the action loop because it supports function
calling.  `deepseek-reasoner` can be plugged in for the planning step if wanted
(json mode only, no tools).
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

from .config import ARTIFACTS

USAGE_LOG = ARTIFACTS / "llm-usage.jsonl"


class LLMError(RuntimeError):
    pass


@dataclass
class ChatResult:
    content: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)

    @property
    def tool_name(self) -> str | None:
        return self.tool_calls[0]["function"]["name"] if self.tool_calls else None

    @property
    def tool_args(self) -> dict:
        if not self.tool_calls:
            return {}
        fn = self.tool_calls[0]["function"]
        try:
            return json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            return {"_raw": fn.get("arguments")}


class DeepSeek:
    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        temperature: float = 0.2,
        timeout: int = 120,
    ) -> None:
        self.api_key = api_key or os.getenv("DEEPSEEK_API_KEY", "").strip()
        self.model = model or os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip()
        self.base_url = (base_url or os.getenv("DEEPSEEK_BASE", "https://api.deepseek.com")).rstrip("/")
        self.temperature = temperature
        self.timeout = timeout
        self.usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0}

    # ------------------------------------------------------------------ state
    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def require(self) -> None:
        if not self.available:
            raise LLMError(
                "DEEPSEEK_API_KEY is not set. Add it to .env, or run with --no-llm "
                "to use the deterministic fallback."
            )

    # ------------------------------------------------------------------- call
    def chat(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        json_mode: bool = False,
        max_tokens: int = 2048,
        tool_choice: str | None = None,
    ) -> ChatResult:
        self.require()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        last_error = ""
        for attempt in range(3):
            try:
                resp = requests.post(
                    f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=self.timeout,
                )
            except requests.RequestException as e:
                last_error = f"network: {e}"
                time.sleep(1.5 * (attempt + 1))
                continue

            if resp.status_code == 200:
                data = resp.json()
                self._account(data)
                choice = (data.get("choices") or [{}])[0]
                message = choice.get("message") or {}
                return ChatResult(
                    content=message.get("content") or "",
                    tool_calls=message.get("tool_calls") or [],
                    raw=data,
                    usage=data.get("usage") or {},
                )

            last_error = f"{resp.status_code}: {resp.text[:300]}"
            if resp.status_code in (429, 500, 502, 503, 504):
                time.sleep(2 * (attempt + 1))
                continue
            break

        raise LLMError(f"DeepSeek call failed - {last_error}")

    def json(self, system: str, user: str, *, max_tokens: int = 1500) -> dict:
        """JSON-mode call.

        Reasoning models (deepseek-flash/v4) spend completion tokens on hidden
        reasoning first, so a tight budget comes back as an empty content string.
        We retry once with double the budget before giving up.
        """
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        budget = max_tokens
        for attempt in (1, 2):
            result = self.chat(messages, json_mode=True, max_tokens=budget)
            text = (result.content or "").strip()
            if not text and attempt == 1:
                budget = max(budget * 2, 2000)
                continue
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                start, end = text.find("{"), text.rfind("}")
                if start != -1 and end > start:
                    try:
                        return json.loads(text[start : end + 1])
                    except json.JSONDecodeError:
                        pass
            if attempt == 1:
                budget = max(budget * 2, 2000)
                continue
            raise LLMError(f"model did not return JSON: {text[:300] or '(empty)'}")
        raise LLMError("model did not return JSON after retry")

    # -------------------------------------------------------------- telemetry
    def _account(self, data: dict) -> None:
        usage = data.get("usage") or {}
        self.usage["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
        self.usage["completion_tokens"] += int(usage.get("completion_tokens") or 0)
        self.usage["calls"] += 1
        try:
            USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
            with USAGE_LOG.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": time.time(), "model": self.model, **usage}) + "\n")
        except OSError:
            pass

    def describe(self) -> str:
        return (
            f"{self.model} calls={self.usage['calls']} "
            f"tokens={self.usage['prompt_tokens']}+{self.usage['completion_tokens']}"
        )


def transcript_dir() -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = ARTIFACTS / "runs" / stamp
    path.mkdir(parents=True, exist_ok=True)
    return path
