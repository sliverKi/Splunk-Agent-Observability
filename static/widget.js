/* 고객 문의 채팅 위젯 */
(function () {
  "use strict";

  var API = ""; // 같은 서버에서 제공. 다른 사이트에 붙일 땐 "https://chat.example.com" 처럼 지정
  var QUICK_QUESTIONS = ["제품에 대해 궁금해요.", "기술 지원은 어떻게 받나요?", "담당자와 연결하고 싶어요."];

  function store(key, value) {
    try {
      if (value === undefined) return window.sessionStorage.getItem(key);
      window.sessionStorage.setItem(key, value);
    } catch (e) { /* 저장소를 쓸 수 없는 환경이면 무시 */ }
    return null;
  }

  function newId() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID().replace(/-/g, "");
    return (Date.now().toString(36) + Math.random().toString(36).slice(2, 12)).padEnd(16, "0");
  }

  var sessionId = store("qc_session") || newId();
  store("qc_session", sessionId);

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function nowLabel() {
    var d = new Date();
    return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  }

  // ── UI ─────────────────────────────────────────────────────────
  var launcher = el("button", "qc-launcher");
  launcher.setAttribute("aria-label", "채팅 상담 열기");
  launcher.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/></svg>';

  var panel = el("section", "qc-panel");
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", "채팅 상담");
  panel.innerHTML =
    '<div class="qc-head">' +
    '  <div class="qc-avatar">AI</div>' +
    '  <div class="qc-title"><strong class="qc-name">고객지원 챗봇</strong><span>보통 3분 안에 답변해요.</span></div>' +
    '  <button class="qc-icon-btn qc-reset" title="새 대화" aria-label="새 대화">' +
    '    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg></button>' +
    '  <button class="qc-icon-btn qc-close" title="닫기" aria-label="닫기">' +
    '    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 6 6 18M6 6l12 12"/></svg></button>' +
    '</div>' +
    '<div class="qc-body" aria-live="polite"></div>' +
    '<div class="qc-foot">' +
    '  <textarea class="qc-input" rows="1" placeholder="문의 내용을 입력하세요"></textarea>' +
    '  <button class="qc-send" aria-label="보내기"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 2 11 13"/><path d="M22 2 15 22l-4-9-9-4 20-7z"/></svg></button>' +
    '</div>' +
    '<div class="qc-note">AI 답변은 오래 걸릴 수 있으며, 품질 관리를 위해 기록됩니다.</div>';

  document.body.appendChild(launcher);
  document.body.appendChild(panel);

  var body = panel.querySelector(".qc-body");
  var input = panel.querySelector(".qc-input");
  var sendBtn = panel.querySelector(".qc-send");
  var config = { greeting: "안녕하세요! 무엇을 도와드릴까요?", max_chars: 2000, company: "" };
  var busy = false;
  var started = false;

  function scrollDown() { body.scrollTop = body.scrollHeight; }

  function addMessage(text, who, isError) {
    var m = el("div", "qc-msg " + (who === "user" ? "qc-user" : "qc-bot") + (isError ? " qc-error" : ""), text);
    body.appendChild(m);
    body.appendChild(el("div", "qc-time" + (who === "user" ? " qc-right" : ""), nowLabel()));
    scrollDown();
  }

  function addChips() {
    var wrap = el("div", "qc-chips");
    QUICK_QUESTIONS.forEach(function (q) {
      var c = el("button", "qc-chip", q);
      c.addEventListener("click", function () { wrap.remove(); send(q); });
      wrap.appendChild(c);
    });
    body.appendChild(wrap);
    scrollDown();
  }

  function greet() {
    body.innerHTML = "";
    addMessage(config.greeting, "bot");
    addChips();
  }

  function setBusy(b) {
    busy = b;
    sendBtn.disabled = b;
  }

  function send(text) {
    text = (text || "").trim();
    if (!text || busy) return;
    if (text.length > config.max_chars) {
      addMessage("메시지는 " + config.max_chars + "자 이내로 입력해 주세요.", "bot", true);
      return;
    }
    var chips = body.querySelector(".qc-chips");
    if (chips) chips.remove();
    addMessage(text, "user");
    input.value = "";
    autoGrow();
    setBusy(true);
    var typing = el("div", "qc-typing");
    typing.innerHTML = "<i></i><i></i><i></i>";
    body.appendChild(typing);
    scrollDown();

    fetch(API + "/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, message: text })
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        typing.remove();
        if (!res.ok) addMessage(res.j.error || "요청을 처리하지 못했어요.", "bot", true);
        else addMessage(res.j.reply, "bot", !res.j.ok);
      })
      .catch(function () {
        typing.remove();
        addMessage("서버에 연결하지 못했어요. 잠시 후 다시 시도해 주세요.", "bot", true);
      })
      .then(function () { setBusy(false); input.focus(); });
  }

  function endSession(id) {
    var payload = JSON.stringify({ session_id: id });
    if (navigator.sendBeacon) {
      navigator.sendBeacon(API + "/api/end", new Blob([payload], { type: "application/json" }));
    } else {
      fetch(API + "/api/end", { method: "POST", headers: { "Content-Type": "application/json" }, body: payload, keepalive: true });
    }
  }

  function autoGrow() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 120) + "px";
  }

  // ── 이벤트 ─────────────────────────────────────────────────────
  launcher.addEventListener("click", function () {
    var open = panel.classList.toggle("qc-open");
    if (open && !started) { started = true; greet(); }
    if (open) input.focus();
  });
  panel.querySelector(".qc-close").addEventListener("click", function () { panel.classList.remove("qc-open"); });
  panel.querySelector(".qc-reset").addEventListener("click", function () {
    if (busy) return;
    endSession(sessionId);              // 이전 대화를 Splunk 세션으로 마감
    sessionId = newId();
    store("qc_session", sessionId);
    greet();
  });
  sendBtn.addEventListener("click", function () { send(input.value); });
  input.addEventListener("input", autoGrow);
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(input.value); }
  });

  fetch(API + "/api/config")
    .then(function (r) { return r.json(); })
    .then(function (c) {
      config = c;
      panel.querySelector(".qc-name").textContent = (c.company ? c.company + " " : "") + "고객지원 챗봇";
      var brand = document.getElementById("brand");
      if (brand && c.company) brand.textContent = c.company;
      if (started) greet();
    })
    .catch(function () {});
})();
