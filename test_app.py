"""외부 서비스 없이 동작을 확인하는 테스트 (가짜 Qwen 응답 + 가짜 Splunk 로거).

실행: python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ChatService, make_handler  # noqa: E402
from config import Settings  # noqa: E402
from llm import QwenClient, strip_thinking  # noqa: E402
from tracing import SplunkTracer  # noqa: E402


class FakeCompletions:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("endpoint down")
        last = kwargs["messages"][-1]["content"]
        msg = SimpleNamespace(content=f"<think>내부 추론</think>답변: {last}")
        usage = SimpleNamespace(prompt_tokens=12, completion_tokens=5, total_tokens=17)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")],
                               usage=usage, model=kwargs["model"])


class FakeOpenAI:
    def __init__(self, fail=False):
        self.chat = SimpleNamespace(completions=FakeCompletions(fail))


class FakeLogger:
    instances = []

    def __init__(self, reject_list_input=False, deny_sessions=False):
        self.events = []
        self.reject_list_input = reject_list_input
        self.deny_sessions = deny_sessions
        self._n = 0
        FakeLogger.instances.append(self)

    def start_session(self, **kw):
        if self.deny_sessions:
            raise RuntimeError("Galileo API returned HTTP status code 403. This action is not allowed.")
        self._n += 1
        self.events.append(("start_session", kw))
        return f"sess-{self._n}"

    def set_session(self, session_id):
        self.events.append(("set_session", {"id": session_id}))

    def start_trace(self, **kw):
        self.events.append(("start_trace", kw))

    def add_llm_span(self, **kw):
        if self.reject_list_input and isinstance(kw["input"], list):
            raise TypeError("list not supported")
        self.events.append(("add_llm_span", kw))

    def conclude(self, **kw):
        self.events.append(("conclude", kw))

    def flush(self):
        self.events.append(("flush", {}))


def make_service(fail=False, reject_list_input=False, deny_sessions=False):
    FakeLogger.instances.clear()
    settings = Settings()
    settings.max_history_turns = 2
    llm = QwenClient(settings, client=FakeOpenAI(fail))
    shared = FakeLogger(reject_list_input, deny_sessions)   # SDK 처럼 프로세스에 로거 하나
    tracer = SplunkTracer(settings, logger_factory=lambda: shared,
                          session_switcher=lambda lg, sid: lg.set_session(sid))
    return ChatService(settings, llm, tracer), settings


class ServiceTests(unittest.TestCase):
    def test_strip_thinking(self):
        self.assertEqual(strip_thinking("<think>a\nb</think>\n안녕"), "안녕")
        self.assertEqual(strip_thinking("생각중...</think>안녕"), "안녕")
        self.assertEqual(strip_thinking("그냥 답"), "그냥 답")

    def test_reply_logs_session_trace_span(self):
        svc, settings = make_service()
        out = svc.reply("abcdefgh1234", "요금제 알려줘")
        self.assertTrue(out["ok"])
        self.assertEqual(out["reply"], "답변: 요금제 알려줘")

        req = svc.llm._client.chat.completions.calls[0]
        self.assertEqual(req["model"], "Qwen/Qwen4-35B-A3B")
        self.assertEqual(req["messages"][0]["role"], "system")
        self.assertEqual(req["extra_body"]["chat_template_kwargs"], {"enable_thinking": False})

        log = FakeLogger.instances[0]
        names = [e[0] for e in log.events]
        self.assertEqual(names, ["start_session", "start_trace", "add_llm_span", "conclude", "flush"])
        self.assertEqual(log.events[0][1]["external_id"], "abcdefgh1234")
        span = log.events[2][1]
        self.assertEqual(span["input"][0]["role"], "system")
        self.assertEqual(span["num_input_tokens"], 12)
        self.assertEqual(span["status_code"], 200)

    def test_sessions_are_switched_per_chat_window(self):
        svc, _ = make_service()
        svc.reply("abcdefgh1234", "첫 질문")
        svc.reply("zzzzzzzz9999", "다른 창")
        svc.reply("abcdefgh1234", "두번째")
        msgs = svc.llm._client.chat.completions.calls[2]["messages"]
        self.assertEqual([m["role"] for m in msgs], ["system", "user", "assistant", "user"])
        ev = FakeLogger.instances[0].events
        self.assertEqual(sum(1 for e in ev if e[0] == "start_session"), 2)
        # 세 번째 질문은 첫 창의 세션(sess-1)으로 되돌아가서 기록
        self.assertIn(("set_session", {"id": "sess-1"}), ev)

    def test_session_permission_denied_falls_back_to_traces(self):
        svc, _ = make_service(deny_sessions=True)
        svc.reply("abcdefgh1234", "질문1")
        svc.reply("abcdefgh1234", "질문2")
        self.assertFalse(svc.tracer.sessions_enabled)
        names = [e[0] for e in FakeLogger.instances[0].events]
        self.assertEqual(names.count("start_trace"), 2)
        self.assertEqual(names.count("flush"), 2)

    def test_history_is_trimmed(self):
        svc, _ = make_service()
        for i in range(5):
            svc.reply("abcdefgh1234", f"q{i}")
        msgs = svc.llm._client.chat.completions.calls[-1]["messages"]
        self.assertEqual(len(msgs), 1 + 2 * 2 + 1)  # system + 2턴 + 현재 질문

    def test_llm_failure_is_logged_as_error(self):
        svc, _ = make_service(fail=True)
        out = svc.reply("abcdefgh1234", "질문")
        self.assertFalse(out["ok"])
        span = [e for e in FakeLogger.instances[0].events if e[0] == "add_llm_span"][0][1]
        self.assertEqual(span["status_code"], 500)
        self.assertIn("endpoint down", span["output"])

    def test_string_fallback_when_list_input_rejected(self):
        svc, _ = make_service(reject_list_input=True)
        svc.reply("abcdefgh1234", "질문")
        span = [e for e in FakeLogger.instances[0].events if e[0] == "add_llm_span"][0][1]
        self.assertIsInstance(span["input"], str)
        self.assertIn("[system]", span["input"])

    def test_tracer_disabled_without_credentials(self):
        for k in ("SPLUNK_AO_O11Y_TOKEN", "SPLUNK_AO_REALM", "SPLUNK_AO_API_KEY"):
            os.environ.pop(k, None)
        tracer = SplunkTracer(Settings())
        self.assertFalse(tracer.enabled)
        tracer.log_turn("abcdefgh1234", [], "x", None)  # 예외 없이 무시

    def test_end_session_starts_new_session_next_time(self):
        svc, _ = make_service()
        svc.reply("abcdefgh1234", "질문")
        svc.end("abcdefgh1234")
        svc.reply("abcdefgh1234", "새 대화")
        ev = FakeLogger.instances[0].events
        self.assertEqual(sum(1 for e in ev if e[0] == "start_session"), 2)


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.svc, settings = make_service()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.svc, settings))
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _post(self, path, payload):
        req = urllib.request.Request(self.base + path, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def _get(self, path):
        with urllib.request.urlopen(self.base + path) as r:
            return r.status, r.headers.get("Content-Type"), r.read()

    def test_static_pages(self):
        for p in ("/", "/widget.js", "/widget.css"):
            status, ctype, body = self._get(p)
            self.assertEqual(status, 200, p)
            self.assertTrue(len(body) > 100)
        self.assertIn("javascript", self._get("/widget.js")[1])

    def test_path_traversal_blocked(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(self.base + "/../app.py")
        self.assertEqual(cm.exception.code, 404)

    def test_chat_api(self):
        status, body = self._post("/api/chat", {"session_id": "abcdefgh1234", "message": "안녕"})
        self.assertEqual(status, 200)
        self.assertEqual(body["reply"], "답변: 안녕")

    def test_chat_validation(self):
        self.assertEqual(self._post("/api/chat", {"session_id": "bad", "message": "x"})[0], 400)
        self.assertEqual(self._post("/api/chat", {"session_id": "abcdefgh1234", "message": "  "})[0], 400)
        self.assertEqual(self._post("/api/chat", {"session_id": "abcdefgh1234", "message": "x" * 5000})[0], 400)

    def test_health_and_config(self):
        status, _, body = self._get("/healthz")
        data = json.loads(body)
        self.assertTrue(data["splunk_tracing"])
        self.assertEqual(data["splunk_project"], "EGKO_TEST")
        self.assertEqual(data["splunk_agent_stream"], "egko_agent_stream")
        _, _, cfg = self._get("/api/config")
        self.assertIn("greeting", json.loads(cfg))


if __name__ == "__main__":
    unittest.main()
