"""환경 변수(.env)에서 앱 설정을 읽어옵니다."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

try:
    from dotenv import load_dotenv

    # 데모와 동일하게 .env 값을 우선 적용 (터미널에 남아 있는 예전 export 값보다 .env 가 이김)
    load_dotenv(override=True)
except ImportError:  # python-dotenv 가 없으면 OS 환경 변수만 사용
    pass


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


DEFAULT_SYSTEM_PROMPT = """당신은 {company} 웹사이트의 고객 문의 상담 챗봇입니다.
- 항상 한국어로, 친절하고 간결하게 답변합니다.
- 모르는 내용이나 확인할 수 없는 정보(주문 상태, 개인 계정 정보, 실시간 시스템 데이터 등)는 지어내지 말고, 확인할 수 없다고 말한 뒤 담당자 연결 방법({contact})을 안내합니다.
- 질문이 모호하면 필요한 정보를 되물어 봅니다.
- 답변은 3~6문장 이내를 기본으로 하고, 절차를 설명할 때만 번호 목록을 사용합니다."""


@dataclass
class Settings:
    # ── Qwen (OpenAI 호환 엔드포인트) ──────────────────────────────
    llm_base_url: str = field(default_factory=lambda: os.getenv("LLM_BASE_URL", "https://llm.sbitdev.kr/v1"))
    llm_api_key: str = field(default_factory=lambda: os.getenv("LLM_API_KEY", "sk-dX0IjKKOpDQ_nJ53lq5VmQ" ))
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", "qwen-coder"))
    llm_temperature: float = field(default_factory=lambda: _float("LLM_TEMPERATURE", 0.7))
    llm_top_p: float = field(default_factory=lambda: _float("LLM_TOP_P", 0.8))
    llm_top_k: int = field(default_factory=lambda: _int("LLM_TOP_K", 20))
    llm_presence_penalty: float = field(default_factory=lambda: _float("LLM_PRESENCE_PENALTY", 1.5))
    # 추론(thinking) 모델은 답변 전에 생각하는 데도 토큰을 쓰므로 여유 있게
    llm_max_tokens: int = field(default_factory=lambda: _int("LLM_MAX_TOKENS", 4096))
    llm_timeout: float = field(default_factory=lambda: _float("LLM_TIMEOUT", 120))
    # 상담 챗봇은 빠른 응답이 중요하므로 기본은 thinking(추론) 모드 끔
    llm_disable_thinking: bool = field(default_factory=lambda: _bool("LLM_DISABLE_THINKING", True))
    # 일부 엔드포인트는 top_k / chat_template_kwargs 같은 추가 파라미터를 거부함 → false 로 끄기
    llm_send_extra_params: bool = field(default_factory=lambda: _bool("LLM_SEND_EXTRA_PARAMS", True))

    # ── 챗봇 ───────────────────────────────────────────────────────
    company_name: str = field(default_factory=lambda: os.getenv("COMPANY_NAME", "SBIT"))
    contact_info: str = field(default_factory=lambda: os.getenv("CONTACT_INFO", "고객센터 이메일 또는 대표 전화"))
    system_prompt: str = field(default_factory=lambda: os.getenv("SYSTEM_PROMPT", ""))
    max_history_turns: int = field(default_factory=lambda: _int("MAX_HISTORY_TURNS", 10))
    session_ttl_minutes: int = field(default_factory=lambda: _int("SESSION_TTL_MINUTES", 30))
    max_message_chars: int = field(default_factory=lambda: _int("MAX_MESSAGE_CHARS", 2000))

    # ── Splunk Observability Cloud · Agent Observability ─────────
    splunk_enabled: bool = field(default_factory=lambda: _bool("SPLUNK_AO_ENABLED", True))
    splunk_project: str = field(default_factory=lambda: os.getenv("SPLUNK_AO_PROJECT", "EGKO_TEST"))
    splunk_agent_stream: str = field(default_factory=lambda: os.getenv("SPLUNK_AO_AGENT_STREAM", "egko_agent_stream"))

    # ── 웹 서버 ───────────────────────────────────────────────────
    host: str = field(default_factory=lambda: os.getenv("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _int("PORT", 8000))

    def resolved_system_prompt(self) -> str:
        template = self.system_prompt or DEFAULT_SYSTEM_PROMPT
        return template.format(company=self.company_name, contact=self.contact_info)

    def splunk_credentials_present(self) -> bool:
        # SaaS(Observability Cloud) 방식 또는 API 키 방식 중 하나가 있으면 됨
        saas = os.getenv("SPLUNK_AO_O11Y_TOKEN") and os.getenv("SPLUNK_AO_REALM")
        api_key = os.getenv("SPLUNK_AO_API_KEY")
        return bool(saas or api_key)
