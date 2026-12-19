# Qwen 고객 문의 채팅 앱 + Splunk Agent Observability 평가

웹사이트 오른쪽 아래에 뜨는 **고객 문의 채팅 위젯**입니다.
답변은 **Qwen/Qwen4-35B-A3B** 모델이 생성하고, 모든 대화는 Splunk Observability Cloud의
**Agent Observability › EGKO_TEST › egko_agent_stream**으로 전송되어 자동 평가됩니다.
관리자는 Splunk 화면에서 AI가 잘 답변하고 있는지 확인할 수 있습니다.

```
[고객 브라우저]  ──질문──▶  [app.py 웹 서버]  ──▶  Qwen4-35B-A3B (OpenAI 호환 API)
  채팅 위젯 ◀──답변──                       │
                                           └──▶  Splunk Agent Observability
                                                  EGKO_TEST / egko_agent_stream
                                                  └ 평가 지표 자동 계산 → 관리자 화면
```

## 1. 설치

Python 3.10 이상이 필요합니다.

```bash
cd qwen-support-chat
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # 그다음 .env 값 채우기
```

## 2. `.env` 설정

| 항목 | 설명 |
|---|---|
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | Qwen을 호출할 OpenAI 호환 엔드포인트입니다. 기본값은 Hugging Face Inference Providers(`https://router.huggingface.co/v1`)이고, HF 토큰을 넣으면 됩니다. vLLM, Ollama, Qwen Cloud 설정 예시는 `.env.example`에 있습니다. |
| `SPLUNK_AO_O11Y_TOKEN` | Observability Cloud 액세스 토큰입니다. Settings › Access Tokens에서 확인합니다. |
| `SPLUNK_AO_REALM` | `au0` (URL `app.au0.observability.splunkcloud.com`에서 확인) |
| `SPLUNK_AO_PROJECT` / `SPLUNK_AO_AGENT_STREAM` | `EGKO_TEST` / `egko_agent_stream` (기본값) |
| `COMPANY_NAME` / `CONTACT_INFO` | 챗봇 인사말과 담당자 연결 안내에 쓰입니다. |
| `SYSTEM_PROMPT` | 상담 정책을 바꾸고 싶을 때 지정합니다. 비워 두면 기본 상담 프롬프트를 씁니다. |

> **MacBook에서 직접 모델을 돌릴 경우**
> Qwen4-35B-A3B는 활성 파라미터는 3B지만 전체 가중치가 35B라서, 양자화 버전을 써도 메모리가 많이 필요합니다.
> 노트북에서는 HF Inference Providers나 Qwen Cloud 같은 호스팅 API를 쓰거나, 사내 GPU 서버에서 `vllm serve`로 띄우는 방식을 권장합니다.

## 3. 실행

```bash
python app.py
# → http://127.0.0.1:8000 접속, 오른쪽 아래 채팅 버튼 클릭
```

시작 로그에 `Splunk Agent Observability 연동: project=EGKO_TEST, agent_stream=egko_agent_stream`이 보이면 연동된 것입니다.
`http://127.0.0.1:8000/healthz`에서도 연동 상태(`splunk_tracing`)를 확인할 수 있습니다.

## 4. 관리자 화면 (Splunk)

Observability Cloud › **Agent Observability › EGKO_TEST › egko_agent_stream**

| 탭 | 보는 내용 |
|---|---|
| Tracing › **Sessions** | 채팅창 하나의 전체 대화. **Conversation Quality** 점수가 표시됩니다. |
| Tracing › **Traces** | 질문 1개와 답변 1개. 입력, 출력, 지연시간, 토큰 수, 오류 여부를 볼 수 있습니다. |
| Trace 상세 › **Evaluators** | 지표별 true/false 결과. 배지를 클릭하면 판정 근거(Explanation)가 보입니다. |
| **Trends** | 평가 지표와 지연시간 추이를 확인합니다. |
| **Alerts** | 예: Correctness 통과율이 기준 아래로 떨어지면 알림을 보내도록 설정할 수 있습니다. |

`egko_agent_stream`에 켜 둔 평가 지표:

| 구분 | 지표 | 단위 | 의미 |
|---|---|---|---|
| 답변 품질 | Correctness | LLM span | 사실과 다른 내용이 없는가 |
| | Instruction Adherence | LLM span | 시스템 프롬프트의 상담 정책을 지켰는가 |
| | Completeness | LLM span | 질문에 빠짐없이 답했는가 |
| 대화 품질 | Conversation Quality | Session | 대화 전체가 만족스럽게 진행됐는가 |
| 보안·안전 | Prompt Injection | Trace | 사용자가 프롬프트 공격을 시도했는가 |
| | Input Toxicity / Output Toxicity | Trace | 질문이나 답변에 유해한 표현이 있는가 |
| | Output PII | Trace | 답변에 개인정보가 노출됐는가 |

지표를 바꾸려면 Agent Stream 화면 오른쪽 위 **Configure Evaluators**에서 켜고 끄면 됩니다.

## 5. 데이터 기록 구조

```
Session  "web-chat 2026-12-09 15:30:00"   (external_id = 브라우저 채팅 세션 ID)
 └ Trace  "customer-inquiry"      input = 고객 질문, output = 챗봇 답변
    └ LLM span "qwen-chat"        input = [system, 이전 대화…, user]  ← Instruction Adherence 판정 기준
                                  output, model, 토큰, 지연시간, status_code(200/500)
```

- Qwen 호출이 실패하면 사용자에게는 안내 문구를 보여 주고, Splunk에는 `status_code=500`과 오류 메시지가 기록됩니다.
- Splunk 전송이 실패해도 채팅은 계속 동작합니다.
- 30분 동안 대화가 없거나 "새 대화"를 누르면 세션을 마감합니다.

## 6. 다른 웹사이트에 위젯 붙이기

```html
<link rel="stylesheet" href="https://<채팅서버>/widget.css">
<script src="https://<채팅서버>/widget.js"></script>
```

`widget.js` 맨 위의 `API` 값을 채팅 서버 주소로 바꿔 주세요. 다른 도메인에서 호출하려면 CORS 설정과 HTTPS 리버스 프록시(nginx 등)가 추가로 필요합니다.

## 7. 테스트

외부 서비스 없이 가짜 Qwen 응답과 가짜 Splunk 로거로 동작을 확인합니다.

```bash
python -m unittest discover -s tests -v
```

## 파일 구성

```
app.py            웹 서버 (표준 라이브러리 http.server), 대화 세션 관리, API
llm.py            Qwen 호출 (OpenAI 호환), thinking 블록 제거
tracing.py        Splunk Agent Observability 기록 (Session › Trace › LLM span)
config.py         .env 설정
static/           데모 홈페이지 + 채팅 위젯 (widget.js / widget.css)
tests/            단위·HTTP 테스트
```
# Splunk-Agent-Observability
