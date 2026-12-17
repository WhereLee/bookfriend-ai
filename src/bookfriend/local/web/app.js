const state = {
  health: null,
  sessions: [],
  current: null,
  currentId: null,
  source: null,
  live: "",
  running: false,
  sending: false,
  refreshTimer: null,
};

const $ = (id) => document.getElementById(id);
const el = {
  sessions: $("sessions"),
  newChat: $("new-chat"),
  title: $("session-title"),
  meta: $("session-meta"),
  contextWrap: $("context-wrap"),
  contextLabel: $("context-label"),
  contextFill: $("context-fill"),
  compact: $("compact"),
  cancel: $("cancel"),
  notice: $("notice"),
  messages: $("messages"),
  composer: $("composer"),
  input: $("input"),
  send: $("send"),
  health: $("health"),
};

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try {
      const body = await response.json();
      if (body && body.detail) message = String(body.detail);
    } catch {
      const text = await response.text().catch(() => "");
      if (text) message = text;
    }
    throw new Error(message);
  }
  if (response.status === 204) return null;
  return response.json();
}

function showNotice(message, kind = "warn") {
  if (!message) {
    el.notice.classList.add("hidden");
    el.notice.textContent = "";
    el.notice.classList.remove("error");
    return;
  }
  el.notice.textContent = message;
  el.notice.classList.remove("hidden");
  el.notice.classList.toggle("error", kind === "error");
}

function formatTime(ts) {
  if (!ts) return "";
  const date = new Date(ts);
  const now = new Date();
  const sameDay = date.toDateString() === now.toDateString();
  return sameDay
    ? date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : date.toLocaleDateString([], { month: "2-digit", day: "2-digit" });
}

function updateHealth() {
  if (!state.health) {
    el.health.textContent = "连接失败";
    el.health.className = "health warn";
    return;
  }
  if (state.health.modelConfigured) {
    el.health.textContent = `${state.health.provider} · ${state.health.model}`;
    el.health.className = "health ok";
  } else {
    el.health.textContent = "模型未配置";
    el.health.className = "health warn";
  }
}

function updateControls() {
  const configured = Boolean(state.health && state.health.modelConfigured);
  el.input.disabled = !configured;
  el.send.disabled = !configured || state.running || state.sending;
  el.cancel.disabled = !state.running;
  el.compact.disabled = !configured || state.running || state.sending;
  el.input.placeholder = configured
    ? "输入消息，Enter 发送，Shift+Enter 换行…"
    : "先配置模型环境变量后再使用";
}

function updateContext(view) {
  const tokens = view.contextTokens;
  const windowSize = view.contextWindow;
  if (!Number.isFinite(tokens) || !Number.isFinite(windowSize) || windowSize <= 0) {
    el.contextLabel.textContent = "上下文 —";
    el.contextFill.style.width = "0%";
    el.contextWrap.classList.remove("warn");
    return;
  }
  const percent = Math.min(100, Math.round((tokens / windowSize) * 100));
  el.contextLabel.textContent = `上下文 ${tokens.toLocaleString()} / ${windowSize.toLocaleString()} · ${percent}%`;
  el.contextFill.style.width = `${percent}%`;
  el.contextWrap.classList.toggle("warn", percent >= 75);
}

function messageParts(message) {
  const texts = [];
  const tools = [];
  for (const block of message.content || []) {
    if (!block || typeof block !== "object") continue;
    if (block.type === "text" && typeof block.text === "string") {
      texts.push(block.text);
    } else if (block.type === "tool-call") {
      tools.push(block.name || "tool");
    }
  }
  return { text: texts.join("\n").trim(), tools };
}

function makeMessage(message, options = {}) {
  const role = message.role === "user" ? "user" : "assistant";
  const wrap = document.createElement("article");
  wrap.className = `message ${role}${options.streaming ? " streaming" : ""}`;

  const avatar = document.createElement("div");
  avatar.className = "avatar";
  avatar.textContent = role === "user" ? "你" : "H";

  const bubble = document.createElement("div");
  bubble.className = "bubble";

  const roleEl = document.createElement("div");
  roleEl.className = "role";
  roleEl.textContent =
    message.role === "tool" ? "工具" : role === "user" ? "你" : "助手";
  bubble.appendChild(roleEl);

  const textEl = document.createElement("div");
  textEl.className = "text";
  const { text, tools } = messageParts(message);
  textEl.textContent = options.streaming ? options.text || "" : text;
  bubble.appendChild(textEl);

  if (options.streaming) {
    const cursor = document.createElement("span");
    cursor.className = "cursor";
    textEl.appendChild(cursor);
  }

  if (tools.length) {
    const chips = document.createElement("div");
    chips.className = "tool-chips";
    for (const name of tools) {
      const chip = document.createElement("span");
      chip.className = "tool-chip";
      chip.textContent = name;
      chips.appendChild(chip);
    }
    bubble.appendChild(chips);
  }

  wrap.append(avatar, bubble);
  return wrap;
}

function renderEmpty() {
  el.messages.replaceChildren();
  const box = document.createElement("div");
  box.className = "empty";
  const title = document.createElement("h2");
  title.textContent = "本地单用户 Harness";
  const line1 = document.createElement("p");
  line1.textContent = "没有会话时，点击左侧“新对话”开始。";
  const line2 = document.createElement("p");
  line2.textContent = "当前直接连接本机模型；没有账号、配额、多用户和并发限制。";
  box.append(title, line1, line2);
  el.messages.appendChild(box);
}

function renderView(view) {
  state.current = view;
  state.currentId = view.id;
  state.running = view.status === "running";
  el.title.textContent = view.title || "新对话";
  el.meta.textContent = `${state.running ? "生成中" : "空闲"} · ${view.eventCount || 0} 个事件`;
  updateContext(view);
  updateControls();

  el.messages.replaceChildren();
  const visible = (view.messages || []).filter((message) => message.role !== "system");
  if (!visible.length && !state.live && !state.running) {
    renderEmpty();
    return;
  }
  for (const message of visible) {
    el.messages.appendChild(makeMessage(message));
  }
  if (state.live || state.running) {
    const streaming = makeMessage(
      { role: "assistant" },
      { streaming: true, text: state.live },
    );
    el.messages.appendChild(streaming);
  }
  el.messages.scrollTop = el.messages.scrollHeight;
}

function renderLiveDelta(delta) {
  if (!delta || !["text", "reasoning"].includes(delta.kind)) return;
  if (delta.kind === "reasoning") return;
  state.live += delta.delta || "";
  let streaming = el.messages.querySelector(".message.streaming");
  if (!streaming) {
    el.messages.replaceChildren();
    const visible = (state.current?.messages || []).filter(
      (message) => message.role !== "system",
    );
    for (const message of visible) {
      el.messages.appendChild(makeMessage(message));
    }
    streaming = makeMessage(
      { role: "assistant" },
      { streaming: true, text: state.live },
    );
    el.messages.appendChild(streaming);
  } else {
    const text = streaming.querySelector(".text");
    text.textContent = state.live;
    const cursor = document.createElement("span");
    cursor.className = "cursor";
    text.appendChild(cursor);
  }
  el.messages.scrollTop = el.messages.scrollHeight;
}

async function loadSessions() {
  const data = await api("/api/sessions");
  state.sessions = data.sessions || [];
  el.sessions.replaceChildren();
  if (!state.sessions.length) {
    const empty = document.createElement("div");
    empty.className = "side-note";
    empty.textContent = "还没有会话";
    el.sessions.appendChild(empty);
    return;
  }
  for (const session of state.sessions) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `session-item${session.id === state.currentId ? " active" : ""}`;
    const title = document.createElement("span");
    title.className = "session-title";
    title.textContent = session.title || "新对话";
    const meta = document.createElement("span");
    meta.className = "session-meta";
    meta.textContent = `${formatTime(session.updatedAt)}${session.status === "running" ? " · 生成中" : ""}`;
    button.append(title, meta);
    button.addEventListener("click", () => selectSession(session.id));
    el.sessions.appendChild(button);
  }
}

function closeSource() {
  if (state.source) {
    state.source.close();
    state.source = null;
  }
}

async function refreshCurrent() {
  if (!state.currentId) return;
  try {
    const view = await api(`/api/sessions/${encodeURIComponent(state.currentId)}`);
    if (view.id !== state.currentId) return;
    state.running = view.status === "running";
    if (view.status === "idle") state.live = "";
    renderView(view);
  } catch (error) {
    showNotice(error.message, "error");
  }
}

function scheduleRefresh(delay = 80) {
  if (state.refreshTimer) clearTimeout(state.refreshTimer);
  state.refreshTimer = setTimeout(() => {
    state.refreshTimer = null;
    refreshCurrent();
  }, delay);
}

function connectEvents(sessionId) {
  closeSource();
  const source = new EventSource(
    `/api/sessions/${encodeURIComponent(sessionId)}/events`,
  );
  state.source = source;
  source.onmessage = (event) => {
    let message;
    try {
      message = JSON.parse(event.data);
    } catch {
      return;
    }
    if (message.type === "snapshot") {
      if (message.id !== state.currentId) return;
      if (message.status === "idle") state.live = "";
      renderView(message);
      loadSessions().catch(() => {});
    } else if (message.type === "live") {
      if (message.sessionId !== state.currentId) return;
      renderLiveDelta(message.delta);
    } else if (message.type === "event") {
      if (message.sessionId !== state.currentId) return;
      const kind = message.event?.type;
      if (kind === "assistant/message" || kind === "turn/end") {
        state.live = "";
      }
      scheduleRefresh();
    } else if (message.type === "status") {
      if (message.sessionId !== state.currentId) return;
      state.running = message.status === "running";
      if (!state.running) {
        state.live = "";
      }
      updateControls();
      scheduleRefresh(30);
    } else if (message.type === "error") {
      showNotice(message.message || "执行出错", "error");
      scheduleRefresh();
    } else if (message.type === "closed") {
      source.close();
    }
  };
  source.onerror = () => {
    el.meta.textContent = "连接断开，正在重连…";
  };
}

async function selectSession(sessionId) {
  if (!sessionId) return;
  state.currentId = sessionId;
  state.live = "";
  state.running = false;
  closeSource();
  try {
    const view = await api(`/api/sessions/${encodeURIComponent(sessionId)}`);
    renderView(view);
    connectEvents(sessionId);
    await loadSessions();
    history.replaceState(null, "", `#${sessionId}`);
    el.input.focus();
  } catch (error) {
    showNotice(error.message, "error");
  }
}

async function createSession() {
  try {
    const view = await api("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ title: "" }),
    });
    await loadSessions();
    await selectSession(view.id);
  } catch (error) {
    showNotice(error.message, "error");
  }
}

async function sendMessage() {
  const text = el.input.value.trim();
  if (!text || !state.currentId || state.running || state.sending) return;
  state.sending = true;
  updateControls();
  showNotice("");
  try {
    await api(`/api/sessions/${encodeURIComponent(state.currentId)}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
    });
    el.input.value = "";
    autoResize();
    state.live = "";
    state.running = true;
    updateControls();
    el.meta.textContent = "生成中";
  } catch (error) {
    showNotice(error.message, "error");
  } finally {
    state.sending = false;
    updateControls();
  }
}

async function cancelTurn() {
  if (!state.currentId || !state.running) return;
  try {
    await api(`/api/sessions/${encodeURIComponent(state.currentId)}/cancel`, {
      method: "POST",
    });
  } catch (error) {
    showNotice(error.message, "error");
  }
}

async function compactSession() {
  if (!state.currentId || state.running) return;
  el.compact.disabled = true;
  try {
    await api(`/api/sessions/${encodeURIComponent(state.currentId)}/compact`, {
      method: "POST",
    });
    showNotice("");
    await refreshCurrent();
  } catch (error) {
    showNotice(error.message, "error");
  } finally {
    updateControls();
  }
}

function autoResize() {
  el.input.style.height = "auto";
  el.input.style.height = `${Math.min(el.input.scrollHeight, 220)}px`;
}

async function init() {
  try {
    state.health = await api("/api/health");
  } catch {
    state.health = null;
  }
  updateHealth();
  updateControls();
  if (state.health && !state.health.modelConfigured) {
    showNotice(
      "模型未配置：请设置 HARNESS_API_KEY、HARNESS_BASE_URL、HARNESS_MODEL 等环境变量后重启。",
      "warn",
    );
  }
  try {
    await loadSessions();
  } catch (error) {
    showNotice(error.message, "error");
    return;
  }
  const fromHash = location.hash.replace(/^#/, "");
  const chosen =
    state.sessions.find((session) => session.id === fromHash) ||
    state.sessions[0] ||
    null;
  if (chosen) {
    await selectSession(chosen.id);
  } else {
    renderEmpty();
    await createSession();
  }
}

el.newChat.addEventListener("click", createSession);
el.composer.addEventListener("submit", (event) => {
  event.preventDefault();
  sendMessage();
});
el.input.addEventListener("input", autoResize);
el.input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    sendMessage();
  }
});
el.cancel.addEventListener("click", cancelTurn);
el.compact.addEventListener("click", compactSession);

init();
