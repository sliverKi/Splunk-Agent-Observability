"""Qwen 고객 문의 채팅 앱 (웹사이트 우측 하단 채팅 위젯).

실행:  python app.py  →  http://127.0.0.1:8000
"""
from __future__ import annotations

import json
import logging
import mimetypes
import re
import signal
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from config import Settings
from llm import QwenClient
from tracing import SplunkTracer

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
log = logging.getLogger("app")

STATIC_DIR = Path(__file__).parent / "static"
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
FALLBACK_REPLY = "죄송합니다. 지금은 답변을 생성하지 못했어요. 잠시 후 다시 시도해 주세요."


@dataclass
class ChatSession:
    history: list[dict[str, str]] = field(default_factory=list)  # user/assistant 메시지만 저장
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_used: float = field(default_factory=time.time)


class ChatService:
    def __init__(self, settings: Settings, llm: QwenClient, tracer: SplunkTracer):
        self.settings = settings
        self.llm = llm
        self.tracer = tracer
        self._sessions: dict[str, ChatSession] = {}
        self._lock = threading.Lock()

    def _session(self, session_id: str) -> ChatSession:
        with self._lock:
            s = self._sessions.setdefault(session_id, ChatSession())
            s.last_used = time.time()
            return s

    def build_messages(self, history: list[dict[str, str]], user_message: str) -> list[dict[str, str]]:
        keep = self.settings.max_history_turns * 2
        recent = history[-keep:] if keep > 0 else []
        return (
            [{"role": "system", "content": self.settings.resolved_system_prompt()}]
            + recent
            + [{"role": "user", "content": user_message}]
        )

    def reply(self, session_id: str, user_message: str) -> dict[str, Any]:
        session = self._session(session_id)
        with session.lock:  # 같은 창에서 연속 전송 시 순서 보장
            messages = self.build_messages(session.history, user_message)
            started = time.perf_counter_ns()
            result, error = None, None
            try:
                result = self.llm.chat(messages)
                if not result.text:
                    error = (f"모델이 빈 응답을 반환함 (finish_reason={result.finish_reason}, "
                             f"output_tokens={result.output_tokens}) — 추론에 토큰을 다 썼다면 "
                             f"LLM_MAX_TOKENS 를 늘리거나 LLM_DISABLE_THINKING=true 로 설정")
                    log.error("LLM 빈 응답: %s", error)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                log.error("LLM 호출 실패: %s", error)
            total_ns = time.perf_counter_ns() - started

            reply_text = result.text if (result and result.text) else FALLBACK_REPLY
            if error is None:
                session.history += [
                    {"role": "user", "content": user_message},
                    {"role": "assistant", "content": reply_text},
                ]

        self.tracer.log_turn(session_id, messages, user_message, result if error is None else None,
                             error=error, total_duration_ns=total_ns)
        return {"reply": reply_text, "ok": error is None}

    def end(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)
        self.tracer.end_session(session_id)

    def expire_idle(self) -> None:
        ttl = self.settings.session_ttl_minutes * 60
        now = time.time()
        with self._lock:
            for sid in [k for k, v in self._sessions.items() if now - v.last_used > ttl]:
                self._sessions.pop(sid, None)
        self.tracer.expire_idle_sessions()


def make_handler(service: ChatService, settings: Settings):
    class Handler(BaseHTTPRequestHandler):
        server_version = "QwenSupportChat/1.0"

        def log_message(self, fmt, *args):  # 기본 접근 로그를 logging 으로
            log.info("%s %s", self.address_string(), fmt % args)

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 64_000:
                    return None
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                return self._json(200, {
                    "status": "ok",
                    "model": settings.llm_model,
                    "splunk_tracing": service.tracer.enabled,
                    "splunk_disabled_reason": service.tracer.disabled_reason or None,
                    "splunk_project": settings.splunk_project,
                    "splunk_agent_stream": settings.splunk_agent_stream,
                })
            if path == "/api/config":
                return self._json(200, {
                    "company": settings.company_name,
                    "greeting": f"안녕하세요! {settings.company_name} 고객지원 챗봇입니다. 무엇을 도와드릴까요?",
                    "max_chars": settings.max_message_chars,
                })
            if path in ("/", ""):
                path = "/index.html"
            file = (STATIC_DIR / path.lstrip("/")).resolve()
            if STATIC_DIR.resolve() not in file.parents or not file.is_file():
                return self._json(404, {"error": "not found"})
            data = file.read_bytes()
            ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            body = self._read_json()
            if body is None:
                return self._json(400, {"error": "잘못된 요청 형식입니다."})
            session_id = str(body.get("session_id", ""))
            if not SESSION_ID_RE.match(session_id):
                return self._json(400, {"error": "session_id 가 올바르지 않습니다."})

            if path == "/api/chat":
                message = str(body.get("message", "")).strip()
                if not message:
                    return self._json(400, {"error": "메시지를 입력해 주세요."})
                if len(message) > settings.max_message_chars:
                    return self._json(400, {"error": f"메시지는 {settings.max_message_chars}자 이내로 입력해 주세요."})
                return self._json(200, service.reply(session_id, message))

            if path == "/api/end":
                service.end(session_id)
                return self._json(200, {"ok": True})

            return self._json(404, {"error": "not found"})

    return Handler


def build_service(settings: Settings | None = None) -> ChatService:
    settings = settings or Settings()
    return ChatService(settings, QwenClient(settings), SplunkTracer(settings))


def main() -> None:
    settings = Settings()
    service = build_service(settings)
    if service.tracer.enabled:
        log.info("Splunk Agent Observability 연동: project=%s, agent_stream=%s",
                 settings.splunk_project, settings.splunk_agent_stream)
    else:
        log.warning("Splunk Agent Observability 연동 꺼짐: %s", service.tracer.disabled_reason)
    log.info("모델: %s @ %s", settings.llm_model, settings.llm_base_url)

    server = ThreadingHTTPServer((settings.host, settings.port), make_handler(service, settings))
    server.daemon_threads = True

    stop = threading.Event()

    def janitor():
        while not stop.wait(60):
            service.expire_idle()

    threading.Thread(target=janitor, daemon=True).start()

    def shutdown(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    log.info("채팅 앱 실행: http://%s:%s", settings.host, settings.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        log.info("종료 중… 남은 대화 기록을 Splunk 로 전송합니다.")
        service.tracer.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
