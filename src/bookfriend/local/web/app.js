const state = {
  health: null,
  sessions: [],
  current: null,
  currentId: null,
  source: null,
  live: "",
  running: false,
  busy: false,
  needsResume: false,
  pendingCount: 0,
  compactEnabled: true,
  sending: false,
  refreshTimer: null,
  noticeKind: "",
  approvals: [],
  approvalBusy: new Set(),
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
  resume: $("resume"),
  cancel: $("cancel"),
  notice: $("notice"),
  messages: $("messages"),
  composer: $("composer"),
  input: $("input"),
  send: $("send"),
  health: $("health"),
  approvals: $("approvals"),
  approvalList: $("approval-list"),
  runtimePanel: $("runtime-panel"),
  runtimeSummary: $("runtime-summary"),
  usageStats: $("usage-stats"),
  circuitStats: $("circuit-stats"),
  instructionsStats: $("instructions-stats"),
  subagentsList: $("subagents-list"),
  subagentsSummary: $("subagents-summary"),
  jobsList: $("jobs-list"),
  jobsSummary: $("jobs-summary"),
  subagentDialog: $("subagent-dialog"),
  subagentTitle: $("subagent-title"),
  subagentMeta: $("subagent-meta"),
  subagentMessages: $("subagent-messages"),
  subagentClose: $("subagent-close"),
};

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    let code = "";
    try {
      const body = await response.json();
      if (body && body.detail) message = String(body.detail);
      if (body && body.error && body.error.code) code = String(body.error.code);
    } catch {
      const text = await response.text().catch(() => "");
      if (text) message = text;
    }
    const error = new Error(code ? `${message}（${code}）` : message);
    error.code = code;
    error.status = response.status;
    throw error;
  }
  if (response.status === 204) return null;
  return response.json();
}

function node(tag, className = "", text = "") {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined && text !== null && text !== "") {
    item.textContent = String(text);
  }
  return item;
}

function showNotice(message, kind = "warn") {
  state.noticeKind = message ? kind : "";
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

function formatNumber(value) {
  return Number.isFinite(value) ? Number(value).toLocaleString() : "—";
}

function prettyJson(value) {
  if (value === undefined || value === null) return "";
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) return "";
    try {
      return JSON.stringify(JSON.parse(trimmed), null, 2);
    } catch {
      return value;
    }
  }
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function blocksText(content) {
  if (!Array.isArray(content)) return "";
  return content
    .filter((block) => block && block.type === "text" && typeof block.text === "string")
    .map((block) => block.text)
    .join("\n")
    .trim();
}

function messageText(message) {
  return blocksText(message?.content);
}

function sideEffectBadges(sideEffects) {
  const badges = [];
  if (!sideEffects || typeof sideEffects !== "object") return badges;
  badges.push(
    sideEffects.readOnly
      ? node("span", "tag tag-readonly", "只读")
      : node("span", "tag tag-write", "非只读"),
  );
  if (sideEffects.destructive) badges.push(node("span", "tag tag-danger", "破坏性"));
  if (sideEffects.openWorld) badges.push(node("span", "tag tag-warn", "开放世界"));
  if (sideEffects.requiresApproval) badges.push(node("span", "tag tag-warn", "需审批"));
  if (sideEffects.idempotent && !sideEffects.readOnly) {
    badges.push(node("span", "tag", "幂等"));
  }
  return badges;
}

function statusText(status) {
  switch (status) {
    case "running":
      return "调用中";
    case "error":
      return "失败";
    case "done":
      return "完成";
    default:
      return status || "未知";
  }
}

function jobStatusText(status) {
  switch (status) {
    case "running":
      return "运行中";
    case "stopping":
      return "正在终止";
    case "completed":
      return "完成";
    case "killed":
      return "已终止";
    case "failed":
      return "失败";
    default:
      return status || "未知";
  }
}

function subagentStatusText(status) {
  switch (status) {
    case "running":
      return "运行中";
    case "completed":
      return "完成";
    case "error":
      return "失败";
    case "aborted":
      return "已中止";
    case "max-tokens":
      return "输出上限";
    case "refusal":
      return "拒绝";
    case "missing":
      return "记录缺失";
    default:
      return "未知";
  }
}

function draftReasonText(reason) {
  switch (reason) {
    case "interrupted":
      return "会话中断";
    case "aborted":
      return "已中止";
    case "error":
      return "出错";
    default:
      return reason || "未完成";
  }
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
  const busyTurn = state.running || state.busy;
  el.input.disabled = !configured || state.needsResume;
  el.send.disabled = !configured || state.sending || state.needsResume;
  el.cancel.disabled = !busyTurn;
  el.compact.disabled =
    !configured ||
    busyTurn ||
    state.sending ||
    state.compactEnabled === false;
  el.resume.classList.toggle("hidden", !state.needsResume);
  el.resume.disabled = !configured || busyTurn || state.sending;
  if (!configured) {
    el.input.placeholder = "先配置模型环境变量后再使用";
  } else if (state.needsResume) {
    el.input.placeholder = "有待继续的输入，请先点击“继续”恢复";
  } else if (state.approvals.length) {
    el.input.placeholder = "等待审批；可先处理上方请求，输入消息会排队到当前回合结束后执行…";
  } else if (state.running) {
    el.input.placeholder = "输入消息将排队到当前回合结束后执行…";
  } else {
    el.input.placeholder = "输入消息，Enter 发送，Shift+Enter 换行…";
  }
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
  const threshold = view.compactThresholdTokens;
  el.contextWrap.classList.toggle(
    "warn",
    Boolean(view.compactEnabled) &&
      Number.isFinite(threshold) &&
      threshold > 0 &&
      tokens >= threshold,
  );
}

function currentStatusLabel() {
  if (state.approvals.length) {
    return state.running ? "等待审批 · 生成中" : "等待审批";
  }
  if (state.running) return "生成中";
  if (state.busy) return "压缩中";
  if (state.needsResume) return "待继续";
  return "空闲";
}

function updateMeta() {
  if (!state.current) return;
  el.meta.textContent = `${currentStatusLabel()} · ${state.current.eventCount || 0} 个事件`;
}

function sideEffectsFor(approval) {
  return approval?.sideEffects || {};
}

function appendDiffList(container, diffs) {
  if (!Array.isArray(diffs) || !diffs.length) return;
  for (const diff of diffs) {
    if (!diff || typeof diff !== "object") continue;
    const box = node("div", "diff-block");
    box.appendChild(node("div", "diff-path", diff.path || "(unknown)"));
    const oldText = typeof diff.old_text === "string" ? diff.old_text : "";
    const newText = typeof diff.new_text === "string" ? diff.new_text : "";
    if (oldText) {
      const old = node("pre", "diff-old");
      old.textContent = oldText
        .split("\n")
        .map((line) => `- ${line}`)
        .join("\n");
      box.appendChild(old);
    }
    if (newText) {
      const fresh = node("pre", "diff-new");
      fresh.textContent = newText
        .split("\n")
        .map((line) => `+ ${line}`)
        .join("\n");
      box.appendChild(fresh);
    }
    if (!oldText && !newText) {
      box.appendChild(node("div", "muted", "(空变更)"));
    }
    container.appendChild(box);
  }
}

function appendLocations(container, locations) {
  if (!Array.isArray(locations) || !locations.length) return;
  const row = node("div", "location-list");
  for (const location of locations) {
    if (!location || typeof location !== "object") continue;
    const suffix =
      location.line !== null && location.line !== undefined
        ? `:${location.line}`
        : "";
    row.appendChild(node("span", "tag", `${location.path || "?"}${suffix}`));
  }
  container.appendChild(row);
}

function appendTextBlocks(container, content) {
  const text = blocksText(content);
  if (text) container.appendChild(node("pre", "tool-pre", text));
}

function renderCallView(container, view) {
  container.appendChild(node("div", "tool-section-label", "调用"));
  if (!view || typeof view !== "object") {
    container.appendChild(node("div", "muted", "无调用视图"));
    return;
  }
  if (view.card === "diff") {
    appendDiffList(container, view.diffs);
    appendLocations(container, view.locations);
    return;
  }
  if (view.card === "terminal") {
    if (view.description) {
      container.appendChild(node("pre", "tool-pre", view.description));
    }
    if (view.cwd) {
      container.appendChild(node("div", "muted", `cwd: ${view.cwd}`));
    }
    return;
  }
  if (view.raw_input !== undefined && view.raw_input !== null) {
    const raw = typeof view.raw_input === "string" ? view.raw_input : prettyJson(view.raw_input);
    if (raw) container.appendChild(node("pre", "tool-pre", raw));
  }
  appendTextBlocks(container, view.content);
  appendLocations(container, view.locations);
}

function renderResultView(container, view) {
  if (!view || typeof view !== "object") return false;
  if (view.title) {
    container.appendChild(node("div", "result-title", view.title));
  }
  if (view.card === "diff") {
    appendDiffList(container, view.diffs);
    return true;
  }
  if (view.card === "terminal") {
    if (view.output) container.appendChild(node("pre", "tool-pre", view.output));
    const meta = [];
    if (view.exit_code !== null && view.exit_code !== undefined) {
      meta.push(`exit ${view.exit_code}`);
    }
    if (view.signal) meta.push(`signal ${view.signal}`);
    if (meta.length) {
      container.appendChild(node("div", "muted", meta.join(" · ")));
    }
    return true;
  }
  if (view.card === "search") {
    if (view.shape === "matches") {
      const matches = Array.isArray(view.matches) ? view.matches : [];
      if (!matches.length) {
        container.appendChild(node("div", "muted", "(无匹配)"));
      }
      for (const group of matches) {
        if (!group || typeof group !== "object") continue;
        container.appendChild(node("div", "diff-path", group.path || "(unknown)"));
        const lines = (group.matches || [])
          .map((match) => `${match.line_number ?? "?"}: ${match.line ?? ""}`)
          .join("\n");
        container.appendChild(node("pre", "tool-pre", lines));
      }
    } else {
      const paths = Array.isArray(view.paths) ? view.paths : [];
      if (!paths.length) {
        container.appendChild(node("div", "muted", "(无路径)"));
      }
      for (const path of paths) {
        container.appendChild(node("div", "path-row", path));
      }
    }
    return true;
  }
  if (view.card === "read") {
    if (view.path) container.appendChild(node("div", "muted", view.path));
    const lines = Array.isArray(view.lines) ? view.lines : [];
    if (!lines.length) {
      container.appendChild(node("div", "muted", "(空文件)"));
    } else {
      const pre = node("pre", "tool-pre read-lines");
      pre.textContent = lines
        .map((line) => `${String(line.number ?? "").padStart(4, " ")}  ${line.text ?? ""}`)
        .join("\n");
      container.appendChild(pre);
    }
    return true;
  }
  if (view.card === "web") {
    if (view.url) {
      const link = node("a", "web-link", view.url);
      link.href = view.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      container.appendChild(link);
    }
    return true;
  }
  appendTextBlocks(container, view.content);
  return true;
}

function makeToolCard(presentation, fallback = null) {
  const p = presentation || {};
  const name = p.name || fallback?.name || "tool";
  const args = p.arguments !== undefined ? p.arguments : fallback?.arguments;
  const callView = p.callView || null;
  const resultView = p.resultView || null;
  const status = p.status || "running";
  const sideEffects = p.sideEffects || {};
  const card = node(
    "article",
    `tool-card tool-${status === "error" ? "error" : status === "running" ? "running" : "done"}`,
  );
  const head = node("header", "tool-head");
  const statusTag = node(
    "span",
    `tag tool-status ${status === "error" ? "tag-danger" : status === "running" ? "tag-warn" : "tag-ok"}`,
    statusText(status),
  );
  const title = node(
    "strong",
    "tool-title",
    callView?.title || resultView?.title || name,
  );
  head.append(
    node("span", "tool-dot"),
    title,
    node("span", "tool-name", name),
    statusTag,
  );
  if (sideEffects.readOnly === false) {
    head.appendChild(node("span", "tag tag-write", "非只读"));
  }
  if (sideEffects.destructive) head.appendChild(node("span", "tag tag-danger", "破坏性"));
  if (sideEffects.openWorld) head.appendChild(node("span", "tag tag-warn", "开放世界"));
  card.appendChild(head);
  const body = node("div", "tool-body");
  if (callView) {
    renderCallView(body, callView);
  } else if (args !== undefined && args !== null && args !== "") {
    body.appendChild(node("div", "tool-section-label", "调用"));
    const raw = prettyJson(args);
    if (raw) body.appendChild(node("pre", "tool-pre", raw));
  }
  if (resultView) {
    const resultWrap = node("div", "tool-result");
    resultWrap.appendChild(node("div", "tool-section-label", "结果"));
    renderResultView(resultWrap, resultView);
    body.appendChild(resultWrap);
  } else if (p.error) {
    const error = typeof p.error === "object" ? p.error : { message: String(p.error) };
    const errorBox = node("div", "tool-error");
    errorBox.appendChild(node("div", "tool-section-label", "失败"));
    const text = error.message || p.resultText || "工具执行失败";
    errorBox.appendChild(node("pre", "tool-pre", text));
    if (error.code) {
      errorBox.appendChild(node("span", "tag tag-danger", error.code));
    }
    body.appendChild(errorBox);
  } else if (p.resultText) {
    const resultWrap = node("div", "tool-result");
    resultWrap.appendChild(node("div", "tool-section-label", "结果"));
    resultWrap.appendChild(node("pre", "tool-pre", p.resultText));
    body.appendChild(resultWrap);
  } else if (status === "running") {
    body.appendChild(node("div", "muted", "等待工具结果…"));
  }
  if (p.truncated) {
    const parts = ["输出已截断"];
    if (p.originalTokens !== undefined) {
      parts.push(`原始约 ${formatNumber(p.originalTokens)} tokens`);
    }
    if (p.omittedChars !== undefined) {
      parts.push(`省略 ${formatNumber(p.omittedChars)} 字符`);
    }
    if (p.spillPath) parts.push(`完整输出：${p.spillPath}`);
    body.appendChild(node("div", "truncation", parts.join(" · ")));
  }
  if (p.meta && typeof p.meta === "object" && Object.keys(p.meta).length) {
    const details = node("details", "meta-block");
    details.appendChild(node("summary", "", "元数据"));
    details.appendChild(node("pre", "tool-pre", prettyJson(p.meta)));
    body.appendChild(details);
  }
  card.appendChild(body);
  return card;
}

function toolCallsOf(message) {
  const calls = [];
  for (const block of message?.content || []) {
    if (block && block.type === "tool-call") {
      calls.push({
        id: block.id || "",
        name: block.name || "tool",
        arguments: block.arguments,
      });
    }
  }
  return calls;
}

function makeMessage(message, options = {}) {
  const role =
    message.role === "user"
      ? "user"
      : message.role === "tool"
        ? "tool-result"
        : "assistant";
  const interrupted =
    role === "assistant" && message.interrupted === true && !options.streaming;
  const wrap = node(
    "article",
    `message ${role}${options.streaming ? " streaming" : ""}${interrupted ? " interrupted" : ""}`,
  );
  const avatar = node(
    "div",
    "avatar",
    role === "user" ? "你" : role === "tool-result" ? "工" : "H",
  );
  const bubble = node("div", "bubble");
  const roleEl = node(
    "div",
    "role",
    role === "user"
      ? "你"
      : role === "tool-result"
        ? "工具结果"
        : interrupted
          ? "已中断的回复（未完成）"
          : "助手",
  );
  bubble.appendChild(roleEl);

  const text = options.streaming ? options.text || "" : messageText(message);
  if (text || options.streaming) {
    const textEl = node("div", "text", text);
    if (options.streaming) {
      const cursor = node("span", "cursor");
      textEl.appendChild(cursor);
    }
    bubble.appendChild(textEl);
  }
  if (interrupted) {
    bubble.appendChild(
      node("div", "draft-note", "回复在生成中被中断，以上为已输出的半成品；可继续发消息或重试。"),
    );
  }

  if (role === "assistant" && !options.streaming) {
    const calls = toolCallsOf(message);
    const presentations = options.presentations || new Map();
    for (const call of calls) {
      const card = presentations.get(call.id);
      if (card) {
        bubble.appendChild(makeToolCard(card, call));
      } else {
        const chips = node("div", "tool-chips");
        chips.appendChild(node("span", "tool-chip", call.name));
        bubble.appendChild(chips);
      }
    }
  }

  wrap.append(avatar, bubble);
  return wrap;
}

function makeInterruptedDraft(draft) {
  const wrap = node("article", "message assistant interrupted");
  const avatar = node("div", "avatar", "H");
  const bubble = node("div", "bubble");
  bubble.appendChild(node("div", "role", "已中断的回复（未完成）"));
  bubble.appendChild(node("div", "text", draft.text || ""));
  const turn = Number.isFinite(draft.turn) ? `第 ${draft.turn} 轮` : "";
  const reason = draftReasonText(draft.reason);
  bubble.appendChild(
    node(
      "div",
      "draft-note",
      `半成品已保存在会话中${turn ? ` · ${turn}` : ""} · ${reason}；可继续发消息或重试。`,
    ),
  );
  wrap.append(avatar, bubble);
  return wrap;
}

function renderEmpty() {
  el.messages.replaceChildren();
  const box = node("div", "empty");
  box.appendChild(node("h2", "", "本地单用户 Harness"));
  box.appendChild(node("p", "", "没有会话时，点击左侧“新对话”开始。"));
  box.appendChild(
    node("p", "", "当前直接连接本机模型；没有账号、配额、多用户和并发限制。"),
  );
  el.messages.appendChild(box);
}

function renderMessages() {
  const view = state.current;
  el.messages.replaceChildren();
  if (!view) {
    renderEmpty();
    return;
  }
  const presentations = new Map(
    (view.presentations || []).map((item) => [item.callId, item]),
  );
  const visible = (view.messages || []).filter((message) => message.role !== "system");
  const inlineCallIds = new Set();
  for (const message of visible) {
    if (message.role !== "assistant") continue;
    for (const call of toolCallsOf(message)) inlineCallIds.add(call.id);
  }
  const draft = view.interruptedDraft;
  const hasDraft = Boolean(draft && typeof draft.text === "string" && draft.text);
  if (
    !visible.length &&
    !state.live &&
    !state.running &&
    !hasDraft
  ) {
    renderEmpty();
    return;
  }
  for (const message of visible) {
    if (message.role === "tool") {
      const callId = message.toolCallId || message.source?.callId;
      if (callId && presentations.has(callId)) continue;
    }
    el.messages.appendChild(makeMessage(message, { presentations }));
  }
  const unmatched = (view.presentations || []).filter(
    (item) => !inlineCallIds.has(item.callId),
  );
  if (unmatched.length) {
    const log = node("section", "tool-log");
    log.appendChild(node("div", "tool-log-title", "工具记录"));
    for (const item of unmatched) {
      log.appendChild(makeToolCard(item));
    }
    el.messages.appendChild(log);
  }
  if (hasDraft && !state.running) {
    el.messages.appendChild(makeInterruptedDraft(draft));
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

function renderApprovals() {
  const pending = state.approvals || [];
  el.approvals.classList.toggle("hidden", !pending.length);
  el.approvalList.replaceChildren();
  for (const approval of pending) {
    const card = node("article", "approval-card");
    const head = node("header", "approval-head");
    head.appendChild(node("span", "tag tag-warn", "等待审批"));
    head.appendChild(node("strong", "approval-tool", approval.toolName || "tool"));
    head.appendChild(node("span", "tool-name", approval.callId || ""));
    card.appendChild(head);
    if (approval.reason) {
      card.appendChild(node("div", "approval-reason", approval.reason));
    }
    const args = prettyJson(approval.arguments);
    if (args) {
      const label = node("div", "tool-section-label", "参数");
      card.appendChild(label);
      card.appendChild(node("pre", "tool-pre approval-args", args));
    }
    const tags = node("div", "tag-row");
    for (const badge of sideEffectBadges(sideEffectsFor(approval))) {
      tags.appendChild(badge);
    }
    if (tags.childNodes.length) card.appendChild(tags);
    const actions = node("div", "approval-actions");
    const busy = state.approvalBusy.has(approval.id);
    const allow = node("button", "approve", "允许一次");
    allow.type = "button";
    allow.disabled = busy;
    allow.addEventListener("click", () => resolveApproval(approval.id, "allow"));
    const reject = node("button", "reject", "拒绝");
    reject.type = "button";
    reject.disabled = busy;
    reject.addEventListener("click", () => resolveApproval(approval.id, "reject"));
    actions.append(allow, reject);
    card.appendChild(actions);
    el.approvalList.appendChild(card);
  }
  updateMeta();
  updateControls();
}

async function resolveApproval(approvalId, decision) {
  if (!state.currentId || state.approvalBusy.has(approvalId)) return;
  state.approvalBusy.add(approvalId);
  renderApprovals();
  try {
    await api(
      `/api/sessions/${encodeURIComponent(state.currentId)}/approvals/${encodeURIComponent(approvalId)}`,
      { method: "POST", body: JSON.stringify({ decision }) },
    );
    state.approvals = state.approvals.filter((item) => item.id !== approvalId);
    showNotice("");
  } catch (error) {
    showNotice(error.message, "error");
  } finally {
    state.approvalBusy.delete(approvalId);
    renderApprovals();
    scheduleRefresh(30);
  }
}

function statRow(label, value) {
  const row = node("div", "stat-row");
  row.appendChild(node("span", "stat-label", label));
  row.appendChild(node("span", "stat-value", value));
  return row;
}

function renderUsage(usage) {
  el.usageStats.replaceChildren();
  const data = usage || {};
  const calls = data.calls || 0;
  if (!calls) {
    el.usageStats.appendChild(node("div", "muted", "尚无模型调用"));
    return;
  }
  const estimated = data.estimatedCalls || 0;
  el.usageStats.appendChild(
    statRow("调用", `${formatNumber(calls)} 次${estimated ? `（估算 ${estimated}）` : ""}`),
  );
  el.usageStats.appendChild(statRow("输入 tokens", formatNumber(data.inputTokens || 0)));
  el.usageStats.appendChild(statRow("输出 tokens", formatNumber(data.outputTokens || 0)));
  el.usageStats.appendChild(statRow("合计 tokens", formatNumber(data.totalTokens || 0)));
  el.usageStats.appendChild(
    statRow(
      "缓存",
      `读 ${formatNumber(data.cacheReadTokens || 0)} · 写 ${formatNumber(data.cacheWriteTokens || 0)}`,
    ),
  );
  el.usageStats.appendChild(
    statRow("推理 tokens", formatNumber(data.reasoningTokens || 0)),
  );
}

function renderCircuit(circuit) {
  el.circuitStats.replaceChildren();
  const data = circuit || {};
  const config = data.config || {};
  const counters = data.counters || {};
  const providers = data.providers || {};
  const names = Object.keys(providers);
  if (!config.enabled) {
    el.circuitStats.appendChild(node("div", "muted", "熔断未启用"));
    return;
  }
  el.circuitStats.appendChild(
    statRow(
      "策略",
      `失败 ${formatNumber(config.failureThreshold ?? 0)} 次打开 · 冷却 ${formatNumber(config.cooldownS ?? 0)}s`,
    ),
  );
  el.circuitStats.appendChild(
    statRow(
      "计数",
      `失败 ${formatNumber(counters.circuit_failures || 0)} · 跳过 ${formatNumber(counters.circuit_skips || 0)} · 打开 ${formatNumber(counters.circuit_open || 0)} · 探测 ${formatNumber(counters.circuit_probes || 0)} · 恢复 ${formatNumber(counters.circuit_recoveries || 0)}`,
    ),
  );
  if (!names.length) {
    el.circuitStats.appendChild(node("div", "muted", "尚无 provider 熔断记录"));
    return;
  }
  for (const name of names) {
    const info = providers[name] || {};
    const state = info.state || "unknown";
    const tag = node(
      "span",
      `tag ${state === "closed" ? "tag-ok" : state === "open" ? "tag-danger" : "tag-warn"}`,
      state,
    );
    const row = node("div", "provider-row");
    row.appendChild(node("span", "provider-name", name));
    row.appendChild(tag);
    row.appendChild(
      node(
        "span",
        "muted",
        `连续失败 ${formatNumber(info.consecutiveFailures || 0)} · 打开 ${formatNumber(info.opens || 0)} 次${info.cooldownRemainingS ? ` · 剩余 ${info.cooldownRemainingS}s` : ""}`,
      ),
    );
    el.circuitStats.appendChild(row);
  }
}

function renderInstructions(instructions) {
  el.instructionsStats.replaceChildren();
  const data = instructions || {};
  const files = Array.isArray(data.files) ? data.files : [];
  const chars = data.chars || 0;
  const maxBytes = data.maxBytes || 0;
  if (!files.length) {
    el.instructionsStats.appendChild(node("div", "muted", "未加载指令文件"));
  } else {
    const row = node("div", "tag-row");
    for (const file of files) {
      row.appendChild(node("span", "tag", file));
    }
    el.instructionsStats.appendChild(row);
    el.instructionsStats.appendChild(
      statRow("注入字符", `${formatNumber(chars)} / 上限 ${formatNumber(maxBytes)} bytes`),
    );
  }
  el.instructionsStats.appendChild(
    node("div", "muted", "启动时加载；修改指令文件后需重启本地服务。"),
  );
}

function renderSubagents(subagents) {
  el.subagentsList.replaceChildren();
  const data = subagents || {};
  const enabled = data.enabled !== false;
  const capacity = data.capacity || {};
  const children = Array.isArray(data.subagents) ? data.subagents : [];
  el.subagentsSummary.textContent = enabled
    ? `运行 ${capacity.active ?? 0}/${capacity.limit ?? "—"} · 本会话 ${capacity.forSession ?? 0}`
    : "未启用";
  if (!enabled) {
    el.subagentsList.appendChild(
      node("div", "muted", "子代理未启用（HARNESS_SUBAGENTS_ENABLED=off 或模型未配置）"),
    );
    return;
  }
  if (!children.length) {
    el.subagentsList.appendChild(node("div", "muted", "当前会话暂无子代理"));
    return;
  }
  for (const child of children) {
    const card = node("article", "record-card");
    const head = node("div", "record-head");
    head.appendChild(node("strong", "record-title", child.name || child.childId || "subagent"));
    if (child.label) head.appendChild(node("span", "record-label", child.label));
    const state = child.status || "unknown";
    head.appendChild(
      node(
        "span",
        `tag ${state === "completed" ? "tag-ok" : state === "running" ? "tag-warn" : "tag-danger"}`,
        subagentStatusText(state),
      ),
    );
    card.appendChild(head);
    const meta = [];
    if (child.mode) meta.push(child.mode);
    if (child.childId) meta.push(`id ${child.childId}`);
    if (child.startedAt) meta.push(`开始 ${formatTime(child.startedAt)}`);
    if (child.endedAt) meta.push(`结束 ${formatTime(child.endedAt)}`);
    if (meta.length) card.appendChild(node("div", "record-meta", meta.join(" · ")));
    if (child.interrupted) {
      card.appendChild(node("div", "draft-note", "子代理曾中断，可继续会话或重新委派。"));
    }
    if (child.diagnostic) {
      card.appendChild(node("pre", "tool-pre", child.diagnostic));
    }
    if (child.resultText) {
      card.appendChild(node("pre", "record-preview", child.resultText));
    }
    const actions = node("div", "record-actions");
    const detail = node("button", "ghost small", "查看记录");
    detail.type = "button";
    detail.addEventListener("click", () => openSubagentDetail(child.childId));
    actions.appendChild(detail);
    card.appendChild(actions);
    el.subagentsList.appendChild(card);
  }
}

function renderJobs(jobs) {
  el.jobsList.replaceChildren();
  const data = jobs || {};
  const enabled = data.enabled !== false;
  const items = Array.isArray(data.jobs) ? data.jobs : [];
  const running = items.filter((job) => job.status === "running").length;
  el.jobsSummary.textContent = enabled ? `${items.length} 个任务${running ? ` · ${running} 运行中` : ""}` : "未启用";
  if (!enabled) {
    el.jobsList.appendChild(
      node("div", "muted", "后台任务未启用（HARNESS_JOBS_ENABLED=off）"),
    );
    return;
  }
  if (!items.length) {
    el.jobsList.appendChild(node("div", "muted", "当前会话暂无后台任务"));
    return;
  }
  for (const job of items) {
    const card = node("article", "record-card");
    const head = node("div", "record-head");
    head.appendChild(node("strong", "record-title", job.label || job.id || "job"));
    head.appendChild(node("span", "record-label", job.kind || "job"));
    head.appendChild(
      node(
        "span",
        `tag ${job.status === "completed" ? "tag-ok" : job.status === "running" ? "tag-warn" : "tag-danger"}`,
        jobStatusText(job.status),
      ),
    );
    card.appendChild(head);
    const meta = [`id ${job.id}`];
    if (job.startedAt) meta.push(`开始 ${formatTime(job.startedAt)}`);
    if (job.finishedAt) meta.push(`结束 ${formatTime(job.finishedAt)}`);
    card.appendChild(node("div", "record-meta", meta.join(" · ")));
    if (job.detail) card.appendChild(node("div", "muted", job.detail));
    if (job.status === "running") {
      const actions = node("div", "record-actions");
      const kill = node("button", "danger small", "终止任务");
      kill.type = "button";
      kill.addEventListener("click", () => killJob(job.id));
      actions.appendChild(kill);
      card.appendChild(actions);
    }
    el.jobsList.appendChild(card);
  }
}

function renderRuntime(view) {
  const health = state.health || {};
  const usage =
    view?.usage ||
    (health.usage ? health.usage : null);
  const circuit = view?.circuit || health.circuit || null;
  const instructions = view?.instructions || health.instructions || null;
  const jobs =
    view?.jobs || {
      enabled: Boolean(health.orchestration?.jobs?.enabled),
      jobs: [],
    };
  const subagents =
    view?.subagents || {
      enabled: Boolean(health.orchestration?.subagents?.enabled),
      capacity: null,
      subagents: [],
    };
  renderUsage(usage);
  renderCircuit(circuit);
  renderInstructions(instructions);
  renderSubagents(subagents);
  renderJobs(jobs);
  const pieces = [];
  const usageData = usage || {};
  if (usageData.calls) pieces.push(`调用 ${usageData.calls} · ${formatNumber(usageData.totalTokens || 0)} tokens`);
  else pieces.push("暂无调用");
  const files = instructions?.files || [];
  pieces.push(`指令 ${files.length}`);
  const children = subagents.subagents || [];
  pieces.push(`子代理 ${children.length}`);
  const jobsItems = jobs.jobs || [];
  pieces.push(`任务 ${jobsItems.length}`);
  el.runtimeSummary.textContent = pieces.join(" · ");
}

async function killJob(jobId) {
  if (!state.currentId) return;
  try {
    await api(
      `/api/sessions/${encodeURIComponent(state.currentId)}/jobs/${encodeURIComponent(jobId)}/kill`,
      { method: "POST", body: JSON.stringify({ reason: "user" }) },
    );
    scheduleRefresh(40);
  } catch (error) {
    showNotice(error.message, "error");
    scheduleRefresh(40);
  }
}

async function openSubagentDetail(childId) {
  if (!state.currentId || !childId) return;
  const parentId = state.currentId;
  try {
    const detail = await api(
      `/api/sessions/${encodeURIComponent(parentId)}/subagents/${encodeURIComponent(childId)}`,
    );
    if (state.currentId !== parentId) return;
    el.subagentTitle.textContent = detail.title || `子代理 ${childId}`;
    const run = detail.run || {};
    el.subagentMeta.textContent = `${subagentStatusText(run.status)} · ${childId}${run.stopReason ? ` · ${run.stopReason}` : ""}`;
    el.subagentMessages.replaceChildren();
    el.subagentMessages.appendChild(node("div", "tool-log-title", "子代理对话记录（只读）"));
    for (const message of detail.messages || []) {
      if (message.role === "system") continue;
      el.subagentMessages.appendChild(makeMessage(message));
    }
    if (detail.interruptedDraft?.text) {
      el.subagentMessages.appendChild(makeInterruptedDraft(detail.interruptedDraft));
    }
    if (!el.subagentDialog.open) {
      if (typeof el.subagentDialog.showModal === "function") {
        el.subagentDialog.showModal();
      } else {
        el.subagentDialog.setAttribute("open", "");
      }
    }
  } catch (error) {
    showNotice(error.message, "error");
  }
}

function renderView(view) {
  state.current = view;
  state.currentId = view.id;
  state.running = view.status === "running";
  state.busy = Boolean(view.busy);
  state.needsResume = Boolean(view.needsResume);
  state.pendingCount = (view.pendingInputs || []).length;
  state.compactEnabled = view.compactEnabled !== false;
  state.approvals = Array.isArray(view.pendingApprovals)
    ? view.pendingApprovals
    : [];
  el.title.textContent = view.title || "新对话";
  updateMeta();
  if (view.needsResume) {
    showNotice(
      `有 ${state.pendingCount} 条待继续输入。点击“继续”显式恢复，恢复前发送新消息会被拒绝。`,
      "pending",
    );
  } else if (state.noticeKind === "pending") {
    showNotice("");
  }
  updateContext(view);
  renderApprovals();
  renderRuntime(view);
  updateControls();
  renderMessages();
}

function renderLiveDelta(delta) {
  if (!delta || !["text", "reasoning"].includes(delta.kind)) return;
  if (delta.kind === "reasoning") return;
  state.live += delta.delta || "";
  let streaming = el.messages.querySelector(".message.streaming");
  if (!streaming) {
    renderMessages();
    streaming = el.messages.querySelector(".message.streaming");
  }
  if (streaming) {
    const text = streaming.querySelector(".text");
    if (text) {
      text.replaceChildren(document.createTextNode(state.live));
      text.appendChild(node("span", "cursor"));
    }
  }
  el.messages.scrollTop = el.messages.scrollHeight;
}

async function loadSessions() {
  const data = await api("/api/sessions");
  state.sessions = data.sessions || [];
  el.sessions.replaceChildren();
  if (!state.sessions.length) {
    const empty = node("div", "side-note", "还没有会话");
    el.sessions.appendChild(empty);
    return;
  }
  for (const session of state.sessions) {
    const button = node(
      "button",
      `session-item${session.id === state.currentId ? " active" : ""}`,
    );
    button.type = "button";
    button.appendChild(node("span", "session-title", session.title || "新对话"));
    const meta = `${formatTime(session.updatedAt)}${session.status === "running" ? " · 生成中" : ""}`;
    button.appendChild(node("span", "session-meta", meta));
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
    if (view.status === "idle" && !view.interruptedDraft) state.live = "";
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

function upsertApproval(approval) {
  if (!approval || !approval.id) return;
  const others = state.approvals.filter((item) => item.id !== approval.id);
  others.push(approval);
  others.sort((a, b) => (a.createdAt || 0) - (b.createdAt || 0));
  state.approvals = others;
  renderApprovals();
}

function removeApproval(approvalId) {
  const next = state.approvals.filter((item) => item.id !== approvalId);
  if (next.length === state.approvals.length) return;
  state.approvals = next;
  renderApprovals();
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
      state.live = typeof message.liveText === "string" ? message.liveText : "";
      renderView(message);
      loadSessions().catch(() => {});
    } else if (message.type === "live") {
      if (message.sessionId !== state.currentId) return;
      renderLiveDelta(message.delta);
    } else if (message.type === "approval") {
      if (message.sessionId !== state.currentId) return;
      upsertApproval(message.approval);
    } else if (message.type === "approval_resolved") {
      if (message.sessionId !== state.currentId) return;
      removeApproval(message.approvalId);
      scheduleRefresh(30);
    } else if (message.type === "job_event" || message.type === "subagent_event") {
      if (message.sessionId !== state.currentId) return;
      scheduleRefresh(message.type === "subagent_event" ? 50 : 40);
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
      state.busy = message.status === "running";
      if (!state.running) {
        state.live = "";
      }
      updateMeta();
      updateControls();
      scheduleRefresh(30);
    } else if (message.type === "error") {
      const code = message.code ? `（${message.code}）` : "";
      showNotice(`${message.message || "执行出错"}${code}`, "error");
      scheduleRefresh();
    } else if (message.type === "warning") {
      const code = message.code ? `（${message.code}）` : "";
      showNotice(`${message.message || "上下文压缩未完成"}${code}`, "warn");
      scheduleRefresh();
    } else if (message.type === "closed") {
      source.close();
    }
  };
  source.onerror = () => {
    state.live = "";
    el.meta.textContent = "连接断开，正在重连…";
  };
}

async function selectSession(sessionId) {
  if (!sessionId) return;
  state.currentId = sessionId;
  state.live = "";
  state.running = false;
  state.busy = false;
  state.needsResume = false;
  state.approvals = [];
  state.approvalBusy.clear();
  if (el.subagentDialog.open) el.subagentDialog.close();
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
  if (!text || !state.currentId || state.sending || state.needsResume) return;
  const wasRunning = state.running;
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
    if (!wasRunning) state.live = "";
    state.running = true;
    state.needsResume = false;
    updateControls();
    updateMeta();
    if (wasRunning) el.meta.textContent = "生成中 · 已排队";
  } catch (error) {
    showNotice(error.message, "error");
    scheduleRefresh();
  } finally {
    state.sending = false;
    updateControls();
  }
}

async function cancelTurn() {
  if (!state.currentId || !(state.running || state.busy)) return;
  try {
    await api(`/api/sessions/${encodeURIComponent(state.currentId)}/cancel`, {
      method: "POST",
    });
    scheduleRefresh(30);
  } catch (error) {
    showNotice(error.message, "error");
    scheduleRefresh(30);
  }
}

async function compactSession() {
  if (
    !state.currentId ||
    state.running ||
    state.busy ||
    state.compactEnabled === false
  ) {
    return;
  }
  state.busy = true;
  updateControls();
  try {
    await api(`/api/sessions/${encodeURIComponent(state.currentId)}/compact`, {
      method: "POST",
    });
    showNotice("");
  } catch (error) {
    showNotice(error.message, "error");
  } finally {
    await refreshCurrent().catch(() => {});
    updateControls();
  }
}

async function resumeSession() {
  if (!state.currentId || !state.needsResume || state.sending) return;
  state.sending = true;
  updateControls();
  try {
    const result = await api(
      `/api/sessions/${encodeURIComponent(state.currentId)}/resume`,
      { method: "POST" },
    );
    showNotice("");
    if (result.resumed) {
      state.running = true;
      state.needsResume = false;
      updateMeta();
    }
    scheduleRefresh(30);
  } catch (error) {
    showNotice(error.message, "error");
  } finally {
    state.sending = false;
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
  renderRuntime(null);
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
el.resume.addEventListener("click", resumeSession);
el.compact.addEventListener("click", compactSession);
el.subagentClose.addEventListener("click", () => el.subagentDialog.close());
el.subagentDialog.addEventListener("click", (event) => {
  if (event.target === el.subagentDialog) el.subagentDialog.close();
});

init();
