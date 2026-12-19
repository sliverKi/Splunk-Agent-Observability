"""Qwen 모델 호출"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

from config import Settings

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def strip_thinking(text: str) -> str:
    """모델이 추론 과정을 <think> 태그로 내보낸 경우 사용자에게 보이지 않도록 제거."""
    text = _THINK_BLOCK.sub("", text or "")
    # 닫는 태그만 있고 여는 태그가 템플릿에 포함된 경우
    if "</think>" in text.lower():
        text = re.split(r"</think>", text, flags=re.IGNORECASE)[-1]
    return text.strip()


@dataclass
class LLMResult:
    text: str
    model: str
    duration_ns: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    finish_reason: str | None = None


class QwenClient:
    def __init__(self, settings: Settings, client: Any | None = None):
        self.settings = settings
        if client is None:
            from openai import OpenAI

            client = OpenAI(
                base_url=settings.llm_base_url,
                api_key=settings.llm_api_key or "not-needed",  # Ollama/vLLM 로컬은 키가 필요 없음
                timeout=settings.llm_timeout,
            )
        self._client = client

    def _request_kwargs(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        s = self.settings
        kwargs: dict[str, Any] = {
            "model": s.llm_model,
            "messages": messages,
            "temperature": s.llm_temperature,
            "top_p": s.llm_top_p,
            "presence_penalty": s.llm_presence_penalty,
            "max_tokens": s.llm_max_tokens,
        }
        extra: dict[str, Any] = {}
        if s.llm_send_extra_params:
            extra["top_k"] = s.llm_top_k
        if s.llm_disable_thinking:
            # vLLM / SGLang / LiteLLM 게이트웨이 등 Qwen 서빙에서 thinking(추론) 끄는 표준 방식
            extra["chat_template_kwargs"] = {"enable_thinking": False}
        if extra:
            kwargs["extra_body"] = extra
        return kwargs

    def chat(self, messages: list[dict[str, str]]) -> LLMResult:
        start = time.perf_counter_ns()
        response = self._client.chat.completions.create(**self._request_kwargs(messages))
        duration = time.perf_counter_ns() - start

        choice = response.choices[0]
        content = getattr(choice.message, "content", "") or ""
        if isinstance(content, list):  # 일부 게이트웨이는 content 를 파트 목록으로 반환
            content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
        text = strip_thinking(content)
        usage = getattr(response, "usage", None)
        return LLMResult(
            text=text,
            model=getattr(response, "model", None) or self.settings.llm_model,
            duration_ns=duration,
            input_tokens=getattr(usage, "prompt_tokens", None),
            output_tokens=getattr(usage, "completion_tokens", None),
            total_tokens=getattr(usage, "total_tokens", None),
            finish_reason=getattr(choice, "finish_reason", None),
        )
