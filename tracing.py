"""Splunk Observability Cloud · Agent Observability 로 대화 기록을 전송합니다.

기록 방식은 test 프로젝트에서 동작이 확인된 데모(splunk-ao-chatbot-demo)와 같습니다.
  - splunk_ao_context.get_logger_instance() 로 SDK 가 관리하는 로거를 사용 (Ingest 토큰만으로 동작)
  - 질문 1개마다 start_trace → LLM span → conclude → flush

구조 (관리자가 Splunk 화면에서 보는 단위)
  Session  = 웹 채팅창 하나의 전체 대화  (세션 생성 권한이 없으면 자동으로 생략)
    └ Trace = 사용자 질문 1개 → 챗봇 답변 1개
        └ LLM span = LLM 호출 1회 (시스템 프롬프트 + 대화 이력 + 답변, 토큰, 지연시간)
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from config import Settings
from llm import LLMResult

log = logging.getLogger("tracing")

_PERMISSION_HINTS = ("403", "not allowed", "permission", "invalid credentials")


def _is_permission_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(h in text for h in _PERMISSION_HINTS)


def _default_logger_factory(settings: Settings) -> Callable[[], Any]:
    """데모와 동일하게 splunk_ao_context 의 로거를 사용."""
    from splunk_ao import splunk_ao_context  # type: ignore

    try:
        # 프로젝트/Agent Stream 을 명시 (환경 변수 SPLUNK_AO_PROJECT / SPLUNK_AO_AGENT_STREAM 과 동일한 값)
        splunk_ao_context.init(project=settings.splunk_project, agent_stream=settings.splunk_agent_stream)
    except TypeError:
        pass  # 구버전 SDK: 환경 변수만으로 초기화
    except Exception as exc:
        log.warning("splunk_ao_context.init 실패, 환경 변수로 계속 진행: %s", exc)
    return splunk_ao_context.get_logger_instance


def _session_switcher() -> Callable[[Any, str], None] | None:
    """여러 채팅창이 동시에 열려도 세션이 섞이지 않도록, 기록 직전에 해당 세션을 활성화하는 함수."""
    def via_logger(logger: Any, session_id: str) -> None:
        logger.set_session(session_id)

    try:
        from splunk_ao.session_context import set_session_context  # type: ignore

        def via_context(logger: Any, session_id: str) -> None:
            if hasattr(logger, "set_session"):
                logger.set_session(session_id)
            set_session_context(session_id)

        return via_context
    except ImportError:
        return via_logger


class SplunkTracer:
    def __init__(self, settings: Settings, logger_factory: Callable[[], Any] | None = None,
                 session_switcher: Callable[[Any, str], None] | None = None):
        self.settings = settings
        self.enabled = False
        self.disabled_reason = ""
        self.sessions_enabled = True
        self._sessions: dict[str, tuple[str | None, float]] = {}   # 채팅 세션 → (Splunk 세션 ID, 마지막 사용)
        self._lock = threading.Lock()   # SDK 로거는 프로세스에 하나 → 기록 구간을 직렬화
        self._factory = logger_factory
        self._switch = session_switcher
        self._logger: Any = None
        self._first_ok_logged = False

        if not settings.splunk_enabled:
            self.disabled_reason = "SPLUNK_AO_ENABLED=false"
            return
        if logger_factory is None:
            if not settings.splunk_credentials_present():
                self.disabled_reason = "SPLUNK_AO_O11Y_TOKEN / SPLUNK_AO_REALM 이 설정되지 않음"
                return
            try:
                self._factory = _default_logger_factory(settings)
            except ImportError as exc:
                self.disabled_reason = f"splunk-ao 패키지 없음 ({exc})"
                return
            self._switch = _session_switcher()
        self.enabled = True

    # ── 내부 ─────────────────────────────────────────────────────
    def _get_logger(self) -> Any:
        if self._logger is None:
            self._logger = self._factory()
        return self._logger

    def _session_for(self, logger: Any, chat_session_id: str) -> str | None:
        """채팅창에 대응하는 Splunk 세션을 만들거나 활성화. 권한이 없으면 세션 기능을 끔."""
        if not self.sessions_enabled:
            return None
        entry = self._sessions.get(chat_session_id)
        if entry is None:
            try:
                session_id = logger.start_session(
                    name=f"web-chat {time.strftime('%Y-%m-%d %H:%M:%S')}",
                    external_id=chat_session_id,
                )
            except Exception as exc:
                if _is_permission_error(exc):
                    self.sessions_enabled = False
                    log.warning("Splunk 세션 생성 권한이 없어 세션 없이 질문별 Trace 로만 기록합니다: %s", exc)
                    return None
                raise
            self._sessions[chat_session_id] = (session_id, time.time())
            return session_id

        session_id, _ = entry
        self._sessions[chat_session_id] = (session_id, time.time())
        if session_id and self._switch is not None:
            try:
                self._switch(logger, session_id)
            except Exception as exc:  # 세션 전환을 지원하지 않으면 섞이지 않도록 세션 기능을 끔
                self.sessions_enabled = False
                log.warning("Splunk 세션 전환을 지원하지 않아 세션 기능을 끕니다: %s", exc)
                return None
        return session_id

    # ── 세션 관리 ───────────────────────────────────────────────
    def end_session(self, chat_session_id: str) -> None:
        with self._lock:
            self._sessions.pop(chat_session_id, None)

    def expire_idle_sessions(self) -> int:
        ttl = self.settings.session_ttl_minutes * 60
        now = time.time()
        with self._lock:
            idle = [sid for sid, (_, used) in self._sessions.items() if now - used > ttl]
            for sid in idle:
                self._sessions.pop(sid, None)
        return len(idle)

    def shutdown(self) -> None:
        if not self.enabled or self._logger is None:
            return
        with self._lock:
            self._safe_flush(self._logger)

    # ── 기록 ─────────────────────────────────────────────────────
    def log_turn(
        self,
        chat_session_id: str,
        messages: list[dict[str, str]],
        user_message: str,
        result: LLMResult | None,
        error: str | None = None,
        total_duration_ns: int | None = None,
    ) -> None:
        """질문 1개에 대한 Trace + LLM span 을 기록하고 즉시 전송합니다. 실패해도 채팅은 계속됩니다."""
        if not self.enabled:
            return
        try:
            with self._lock:
                logger = self._get_logger()
                self._session_for(logger, chat_session_id)

                status = 200 if error is None else 500
                output = result.text if result else f"[ERROR] {error}"

                logger.start_trace(
                    input=user_message,
                    name="customer-inquiry",
                    metadata={"chat_session_id": chat_session_id, "channel": "web-widget"},
                    tags=["web-widget"],
                )
                span_kwargs = dict(
                    output=output,
                    model=(result.model if result else self.settings.llm_model),
                    name="llm-chat",
                    duration_ns=(result.duration_ns if result else None),
                    num_input_tokens=(result.input_tokens if result else None),
                    num_output_tokens=(result.output_tokens if result else None),
                    total_tokens=(result.total_tokens if result else None),
                    temperature=self.settings.llm_temperature,
                    status_code=status,
                )
                try:
                    # 채팅 형식(시스템 프롬프트 + 대화 이력)이어야 Instruction Adherence 가 시스템 지시 기준으로 평가
                    logger.add_llm_span(input=messages, **span_kwargs)
                except (TypeError, ValueError) as exc:
                    log.debug("메시지 리스트 입력이 거부되어 문자열로 재시도: %s", exc)
                    logger.add_llm_span(input=_messages_to_text(messages), **span_kwargs)
                logger.conclude(output=output, duration_ns=total_duration_ns, status_code=status)
                logger.flush()

            if not self._first_ok_logged:
                self._first_ok_logged = True
                log.info("Splunk Agent Observability 전송 성공 (project=%s, agent_stream=%s)",
                         self.settings.splunk_project, self.settings.splunk_agent_stream)
        except Exception as exc:  # 관측 실패가 사용자 응답을 막으면 안 됨
            log.warning("Splunk Agent Observability 전송 실패: %s", exc)

    @staticmethod
    def _safe_flush(logger: Any) -> None:
        try:
            logger.flush()
        except Exception as exc:
            log.warning("Splunk flush 실패: %s", exc)


def _messages_to_text(messages: list[dict[str, str]]) -> str:
    return "\n\n".join(f"[{m['role']}]\n{m['content']}" for m in messages)
