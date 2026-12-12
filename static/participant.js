import { blockLabels, stageLabels, request, sessionPath, exportPath, watchSession } from "./experiment.js";

const get = (id) => document.getElementById(id);
const form = get("startForm");
const stageConfigs = window.EXPERIMENT_STAGES;
const materialRequest = request("/api/materials").catch(() => null);
let materials;
let state;
let fields = {};
let busy = false;
let draftTimer;
let draftQueue = Promise.resolve();

function showError(element, error) {
  element.textContent = error.message || "连接失败，请重试";
}

function phaseKey(subject) {
  return `experiment-draft:${subject.session_id}:${subject.step}:${Boolean(subject.pre_saved_at)}`;
}

function cacheDraft(key, value) {
  try {
    if (value === null) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, JSON.stringify(value));
  } catch {
    // The server still receives draft updates when browser storage is unavailable.
  }
}

function restoreDraft(subject) {
  try {
    return JSON.parse(sessionStorage.getItem(phaseKey(subject))) || subject.fields;
  } catch {
    return subject.fields;
  }
}

function returnToStart() {
  clearTimeout(draftTimer);
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith("experiment-draft:")) sessionStorage.removeItem(key);
    }
  } catch {
    // A new session uses a different draft key.
  }
  location.replace("/");
}

function awaitingHint() {
  return state.ai_enabled && Boolean(state.pre_saved_at) && !state.hints.length;
}

function renderActions() {
  const waiting = awaitingHint();
  const button = get("nextStageBtn");
  button.disabled = busy || waiting;
  if (busy) button.textContent = "正在保存…";
  else if (waiting) button.textContent = "等待 AI 提示";
  else if (state.ai_enabled) {
    button.textContent = state.pre_saved_at ? "保存终稿并进入下一阶段" : "保存初稿并请求 AI 辅助";
  } else if (state.stage === "L4") {
    button.textContent = state.trial_order === 4 ? "保存并完成实验" : "保存并进入下一题";
  } else button.textContent = "保存并进入下一阶段";
  for (const input of get("fieldsStack").querySelectorAll("textarea")) {
    input.readOnly = busy || waiting;
  }
}

function renderHints() {
  const area = get("aiContentArea");
  const heading = get("aiSectionTitle");
  heading.textContent = state.ai_enabled ? "AI 辅助" : "独立评价";
  area.replaceChildren();
  if (!state.ai_enabled || !state.hints.length) {
    const note = document.createElement("div");
    note.className = state.ai_enabled ? "ai-status-box available" : "ai-status-box";
    if (!state.ai_enabled) note.textContent = "请独立完成当前阶段的评价。";
    else if (awaitingHint()) note.textContent = "初稿已保存，正在等待 AI 提示。";
    else note.textContent = "先填写当前阶段的评价，再保存初稿并请求 AI 辅助。";
    area.append(note);
    return;
  }
  const hints = document.createElement("ol");
  hints.className = "hint-list";
  for (const hint of state.hints) {
    const card = document.createElement("li");
    card.className = "ai-prompt-card";
    card.textContent = hint.response_text;
    hints.append(card);
  }
  area.append(hints);
}

function renderMaterial() {
  const material = materials.find((item) => String(item.id) === state.material_id);
  get("materialSectionTitle").textContent = material.name;
  const image = document.createElement("img");
  image.src = material.image;
  image.alt = material.name;
  image.className = "material-preview-img";
  get("materialFrame").replaceChildren(image);
  const meta = get("materialMetaList");
  meta.replaceChildren();
  for (const [title, content] of [["任务描述", material.task], ["系统背景", material.background]]) {
    const item = document.createElement("div");
    item.className = "material-meta-item";
    const label = document.createElement("div");
    label.className = "material-meta-label";
    label.textContent = title;
    const value = document.createElement("div");
    value.className = "material-meta-value";
    value.textContent = content;
    item.append(label, value);
    meta.append(item);
  }
}

function renderPrevious() {
  const area = get("previousRecordsContainer");
  area.replaceChildren();
  if (!Object.keys(state.previous).length) return;
  const details = document.createElement("details");
  details.className = "previous-records";
  const summary = document.createElement("summary");
  summary.textContent = "查看本题前序阶段记录";
  details.append(summary);
  for (const [stage, responses] of Object.entries(state.previous)) {
    const section = document.createElement("section");
    const title = document.createElement("h3");
    title.textContent = stageLabels[stage];
    section.append(title);
    for (const field of stageConfigs[Number(stage[1]) - 1].fields) {
      if (!responses[field.id]?.trim()) continue;
      const answer = document.createElement("p");
      answer.textContent = `${field.label}：${responses[field.id]}`;
      section.append(answer);
    }
    details.append(section);
  }
  area.append(details);
}

function renderStage() {
  get("progressText").textContent = state.completed
    ? `${state.pid} · 已完成 4/4 题`
    : `${state.pid} · 第 ${state.trial_order}/4 题（${blockLabels[state.block]}）· ${stageLabels[state.stage]}`;
  get("experimentProgress").value = state.step;
  get("startCard").hidden = true;
  get("workspace").hidden = state.completed;
  get("completeCard").hidden = !state.completed;
  if (state.completed) {
    for (const format of ["csv", "json"]) {
      get(`download-${format}`).href = exportPath(state, format);
    }
    get("completeTitle").focus();
    return;
  }

  const config = stageConfigs[Number(state.stage[1]) - 1];
  get("workspaceTitle").textContent = config.workspaceTitle;
  get("stagePromptBox").textContent = config.prompt;
  renderMaterial();
  renderPrevious();

  const stack = get("fieldsStack");
  stack.replaceChildren();
  for (const field of config.fields) {
    const group = document.createElement("div");
    group.className = "field-group";
    const label = document.createElement("label");
    label.className = "field-label";
    label.htmlFor = `field_${field.id}`;
    label.textContent = field.label;
    const input = document.createElement("textarea");
    input.className = "field-textarea";
    input.id = label.htmlFor;
    input.rows = field.rows;
    input.placeholder = field.placeholder;
    input.value = fields[field.id] ?? "";
    input.addEventListener("input", () => {
      fields[field.id] = input.value;
      cacheDraft(phaseKey(state), fields);
      get("workspaceError").textContent = "";
      clearTimeout(draftTimer);
      draftTimer = setTimeout(queueDraftSave, 350);
    });
    group.append(label, input);
    stack.append(group);
  }
}

function applyState(next) {
  if (!next || (state && next.revision < state.revision)) return;
  const changedStage = !state || next.step !== state.step;
  const changedPhase = changedStage || phaseKey(next) !== phaseKey(state);
  const changedHints = changedPhase || next.ai_enabled !== state.ai_enabled || next.hints.length !== state.hints.length;
  state = next;
  if (changedPhase) {
    clearTimeout(draftTimer);
    fields = state.ai_enabled && state.pre_saved_at && !state.hints.length
      ? { ...state.fields } : { ...restoreDraft(state) };
    get("workspaceError").textContent = "";
    renderStage();
  }
  if (!state.completed) {
    if (changedHints) renderHints();
    renderActions();
  }
}

function queueDraftSave() {
  const key = phaseKey(state);
  const body = { step: state.step, fields: { ...fields }, pre_submitted: Boolean(state.pre_saved_at) };
  draftQueue = draftQueue.then(async () => {
    if (busy || key !== phaseKey(state) || awaitingHint()) return;
    try {
      const next = await request(sessionPath(state, "draft"), "PUT", body);
      if (key === phaseKey(state) && JSON.stringify(body.fields) === JSON.stringify(fields)) {
        cacheDraft(key, null);
      }
      applyState(next);
    } catch (error) {
      if (error.status === 410) returnToStart();
      else if (!busy && key === phaseKey(state)) showError(get("workspaceError"), error);
    }
  });
}

async function saveStage() {
  if (busy || awaitingHint()) return;
  if (!Object.values(fields).some((value) => value.trim())) {
    showError(get("workspaceError"), new Error("请先填写当前阶段的评价内容。"));
    get("fieldsStack").querySelector("textarea")?.focus();
    return;
  }
  busy = true;
  clearTimeout(draftTimer);
  get("workspaceError").textContent = "";
  renderActions();
  const key = phaseKey(state);
  const action = state.ai_enabled && !state.pre_saved_at ? "pre-ai" : "final";
  const body = { step: state.step, fields: { ...fields } };
  try {
    await draftQueue;
    const next = await request(sessionPath(state, action), "POST", body);
    cacheDraft(key, null);
    const moved = next.step !== body.step;
    applyState(next);
    if (moved && !state.completed) {
      get("workspaceTitle").focus();
      window.scrollTo(0, 0);
    }
  } catch (error) {
    if (error.status === 410) returnToStart();
    else showError(get("workspaceError"), error);
    if (error.status === 409) {
      const latest = await request(sessionPath(state)).catch(() => null);
      applyState(latest);
    }
  } finally {
    busy = false;
    if (!state.completed) renderActions();
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = get("startBtn");
  if (button.disabled) return;
  button.disabled = true;
  const pid = get("participantId").value.trim();
  const group = get("experimentGroup").value;
  get("startError").textContent = "";
  try {
    materials = await materialRequest || await request("/api/materials");
    const url = new URL(location.href);
    const sessionId = url.searchParams.get("session_id");
    const next = await request("/api/sessions", "POST", { pid, group, session_id: sessionId });
    url.searchParams.set("pid", next.pid);
    url.searchParams.set("group", next.group);
    url.searchParams.set("session_id", next.session_id);
    history.replaceState(null, "", url);
    applyState(next);
    watchSession(next, (message) => {
      if (message.event === "experiment_reset" || message.event === "session_expired") returnToStart();
      else applyState(message.subject);
    }, (connected) => {
      get("connectionStatus").textContent = connected || state.completed ? "" : "实时连接已断开，正在重连…";
    });
  } catch (error) {
    if (error.status === 410) returnToStart();
    else showError(get("startError"), error);
  } finally {
    button.disabled = false;
  }
});

get("nextStageBtn").addEventListener("click", saveStage);
const params = new URLSearchParams(location.search);
get("participantId").value = params.get("pid") ?? "";
get("experimentGroup").value = params.get("group") ?? "";
if (get("participantId").value.trim() && get("experimentGroup").value) form.requestSubmit();
