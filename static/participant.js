import { blockLabels, stageLabels, request, sessionPath, exportPath, watchSession, sentenceLines, promptSections } from "./experiment.js?v=sa-learning-9";

const get = (id) => document.getElementById(id);
const form = get("startForm");
const stageConfigs = window.EXPERIMENT_STAGES;
const learningPreview = location.pathname === "/learning";
const materialRequest = request("/api/materials").catch(() => null);
let materials;
let state;
let fields = {};
let busy = false;
let draftTimer;
let draftQueue = Promise.resolve();
let confirmedReadingKey;
const evaluationDurationMs = 10 * 60 * 1000;
let evaluationTimerId;
let evaluationTimerKey;
let evaluationDeadline;
let sendingQuestion = false;
let questionAttempt;
const acknowledgedMilestones = new Set();
const inputHints = {
  observationArea: "请输入你观察到的界面元素或信息，以及它们的位置…",
  visibleFeatures: "请输入对应元素的客观特征，如视觉特征、文字与信息内容等…",
  problemDefinition: "请输入你的判断，也可以说明不存在明显问题…",
  possibleCauses: "请输入具体界面证据，以及上述判断的原因与依据…",
  possibleUserBehavior: "请输入用户遇到问题后可能采取的行动及依据…",
  potentialConsequences: "请输入这些行动可能带来的结果及任务影响…",
};

function pendingMilestone() {
  if (!state) return 0;
  if (state.completed) return state.trial_count;
  if (!state.step || state.step % 4 !== 0) return 0;
  const finished = state.trial_order - 1;
  const key = `experiment-milestone:${state.session_id}:${finished}`;
  if (acknowledgedMilestones.has(key)) return 0;
  try { if (sessionStorage.getItem(key) === "true") return 0; } catch { /* Use memory. */ }
  return finished;
}

function renderMilestone(finished) {
  get("milestoneTitle").textContent = `恭喜你完成材料 ${finished}！`;
  get("milestoneDescription").textContent = state.completed
    ? `你已完成全部 ${state.trial_count} 份材料，作答已保存。感谢你的认真参与！`
    : `已完成 ${finished} / ${state.trial_count} 份材料，本份材料的作答已保存。准备好后继续下一篇。`;
  get("milestoneContinue").textContent = state.completed ? "谢谢，再会" : "继续下一篇材料";
  get("milestoneDownloads").hidden = !state.completed;
  for (const format of ["csv", "json"]) get(`milestone-${format}`).href = exportPath(state, format);
  const progress = get("milestoneProgress");
  progress.replaceChildren();
  for (let number = 1; number <= state.trial_count; number += 1) {
    const item = document.createElement("span");
    item.className = number <= finished ? "milestone-step done" : "milestone-step";
    item.textContent = `${number <= finished ? "✓ " : ""}材料 ${number}`;
    progress.append(item);
  }
  const confetti = get("milestoneConfetti");
  confetti.replaceChildren();
  for (let index = 0; index < 28; index += 1) {
    const piece = document.createElement("i");
    piece.style.left = `${(index * 37) % 100}%`;
    piece.style.background = ["#3b82f6", "#8b5cf6", "#f3b63d", "#34b399"][index % 4];
    piece.style.animationDelay = `${(index % 7) * 0.09}s`;
    confetti.append(piece);
  }
  get("milestoneTitle").focus();
}

function stopEvaluationTimer() {
  clearInterval(evaluationTimerId);
}

function renderEvaluationTimer() {
  stopEvaluationTimer();
  const key = `experiment-timer:${state.session_id}:${state.trial_order}`;
  if (evaluationTimerKey !== key) {
    evaluationTimerKey = key;
    evaluationDeadline = Date.now() + evaluationDurationMs;
    try {
      const saved = Number(sessionStorage.getItem(key));
      if (Number.isFinite(saved) && saved > 0) evaluationDeadline = saved;
      else sessionStorage.setItem(key, String(evaluationDeadline));
    } catch {
      // Keep the current timer in memory if browser storage is unavailable.
    }
  }
  const timer = get("evaluationTimer");
  const display = get("evaluationTimeLeft");
  const notice = get("evaluationTimerNotice");
  const tick = () => {
    const seconds = Math.max(0, Math.ceil((evaluationDeadline - Date.now()) / 1000));
    const minutes = String(Math.floor(seconds / 60)).padStart(2, "0");
    const remainder = String(seconds % 60).padStart(2, "0");
    display.textContent = `${minutes}:${remainder}`;
    display.dateTime = `PT${seconds}S`;
    timer.classList.toggle("timer-warning", seconds <= 60);
    const message = seconds === 0
      ? "本题已用时 10 分钟。请尽快完成本题并提交。"
      : seconds <= 60 ? "本题剩余不到 1 分钟。" : "";
    if (notice.textContent !== message) notice.textContent = message;
    if (seconds === 0) stopEvaluationTimer();
    return seconds;
  };
  if (tick() > 0) evaluationTimerId = setInterval(tick, 250);
}

function readingKey() {
  return `experiment-reading:${state.session_id}:${state.trial_order}`;
}

function needsReading() {
  if (state.completed || state.intro_required || state.stage !== "L1") return false;
  const key = readingKey();
  if (confirmedReadingKey === key) return false;
  try {
    return sessionStorage.getItem(key) !== "true";
  } catch {
    return true;
  }
}

function renderReading() {
  const material = materials.find((item) => String(item.id) === state.material_id);
  const title = material.name.replace(/^材料\s*\d+[：:]\s*/, "");
  get("readingTag").textContent = `材料 ${material.id}`;
  get("readingTitle").textContent = title;
  get("readingImage").src = material.image;
  get("readingImage").alt = title;
  get("readingTask").textContent = material.task;
  get("readingBackground").textContent = material.background;
  get("readingTitle").focus();
}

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
  stopEvaluationTimer();
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith("experiment-draft:") || key.startsWith("experiment-timer:")) sessionStorage.removeItem(key);
    }
  } catch {
    // A new session uses a different draft key.
  }
  location.replace("/");
}

function awaitingHint() {
  return state.ai_enabled && Boolean(state.pre_saved_at)
    && (!state.hints.length || Boolean(state.pending_ai_request_id));
}

function renderActions() {
  const waiting = awaitingHint();
  const button = get("nextStageBtn");
  button.disabled = busy || waiting;
  if (busy) button.textContent = "正在保存…";
  else if (waiting) button.textContent = state.pending_ai_request_id ? "等待 AI 回复" : "请先发送 AI 询问";
  else if (state.ai_enabled) {
    button.textContent = state.pre_saved_at ? "保存终稿并进入下一阶段" : "保存初稿，准备 AI 询问";
  } else if (state.stage === "L4") {
    button.textContent = state.trial_order === state.trial_count ? "提交回顾并完成实验" : "提交回顾并完成本份材料";
    get("reviewChoice").disabled = busy;
  } else button.textContent = "保存并进入下一阶段";
  for (const input of get("fieldsStack").querySelectorAll("textarea")) {
    input.readOnly = busy || waiting;
  }
  renderComposer();
}

function renderComposer() {
  const composer = get("aiQuestionForm");
  composer.hidden = !state.ai_enabled;
  get("participantAiPanel").classList.toggle("has-ai-composer", state.ai_enabled);
  if (!state.ai_enabled) return;
  const choice = get("aiQuestionChoice");
  const key = `${state.session_id}:${state.step}`;
  if (composer.dataset.phase !== key) {
    composer.dataset.phase = key;
    choice.replaceChildren(new Option("请选择询问内容…", ""));
    for (const question of state.ai_questions ?? []) choice.append(new Option(question.text, question.id));
    get("aiQuestionInput").value = "";
    get("aiQuestionError").textContent = "";
    questionAttempt = undefined;
  }
  const question = (state.ai_questions ?? []).find(item => item.id === choice.value);
  const pending = Boolean(state.pending_ai_request_id);
  choice.disabled = busy || sendingQuestion || pending;
  get("aiQuestionSend").disabled = busy || sendingQuestion || pending || !state.pre_saved_at || !question;
  get("aiQuestionSend").textContent = sendingQuestion ? "发送中…" : "发送";
  get("aiQuestionStatus").textContent = !state.pre_saved_at
    ? "请先在作答区保存初稿，再发送询问。"
    : pending ? "询问已发送，正在等待 AI 回复。" : question ? "点击发送，向 AI 请求辅助。" : "选择询问内容后点击发送。";
}

async function sendQuestion(event) {
  event.preventDefault();
  if (sendingQuestion || busy || state.pending_ai_request_id || !state.pre_saved_at) return;
  const question = (state.ai_questions ?? []).find(item => item.id === get("aiQuestionChoice").value);
  if (!question) return;
  const key = `${state.session_id}:${state.step}:${question.id}`;
  if (questionAttempt?.key !== key) {
    questionAttempt = { key, id: Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-") };
  }
  sendingQuestion = true;
  get("aiQuestionError").textContent = "";
  renderComposer();
  try {
    clearTimeout(draftTimer);
    queueDraftSave();
    await draftQueue;
    const next = await request(sessionPath(state, "ai-question"), "POST", {
      step: state.step, question_id: question.id, request_id: questionAttempt.id,
    });
    questionAttempt = undefined;
    get("aiQuestionChoice").value = "";
    get("aiQuestionInput").value = "";
    applyState(next);
  } catch (error) {
    if (error.status === 410) returnToStart();
    else showError(get("aiQuestionError"), error);
    if (error.status === 409) applyState(await request(sessionPath(state)).catch(() => null));
  } finally {
    sendingQuestion = false;
    renderComposer();
  }
}

function assistantMessage(number) {
  const message = document.createElement("li");
  message.className = "ai-chat-message";
  const avatar = document.createElement("span");
  avatar.className = "ai-chat-avatar";
  avatar.setAttribute("aria-hidden", "true");
  avatar.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" aria-hidden="true"><rect x="4" y="7" width="16" height="13" rx="4"/><path d="M12 3v4M2 12v4M22 12v4M9 17h6"/><circle cx="9" cy="12" r="1" fill="currentColor" stroke="none"/><circle cx="15" cy="12" r="1" fill="currentColor" stroke="none"/></svg>';
  const body = document.createElement("div");
  body.className = "ai-chat-body";
  const speaker = document.createElement("div");
  speaker.className = "ai-chat-speaker";
  const name = document.createElement("span");
  name.textContent = "AI 助理";
  speaker.append(name);
  if (number !== undefined) {
    const count = document.createElement("span");
    count.className = "ai-reading-number";
    count.textContent = `提示 ${String(number).padStart(2, "0")}`;
    speaker.append(count);
  }
  const bubble = document.createElement("div");
  bubble.className = "ai-prompt-card ai-chat-bubble";
  body.append(speaker, bubble);
  message.append(avatar, body);
  return { message, bubble };
}

function renderHints() {
  const area = get("aiContentArea");
  const heading = get("aiSectionTitle");
  const previousScroll = area.scrollTop;
  const previousCount = Number(area.dataset.messageCount || 0);
  const atBottom = area.scrollHeight - area.clientHeight - area.scrollTop < 32;
  heading.textContent = state.ai_enabled ? "AI 辅助" : "独立评价";
  area.replaceChildren();
  const questions = state.ai_requests ?? [];
  if (!state.ai_enabled || (!state.hints.length && !questions.length)) {
    const note = document.createElement("div");
    note.className = state.ai_enabled ? "ai-status-box available" : "ai-status-box";
    if (!state.ai_enabled) note.textContent = "请独立完成当前阶段的评价。";
    else if (state.pre_saved_at) note.textContent = "初稿已保存，请选择下方询问并点击发送。";
    else note.textContent = "先填写当前阶段的评价并保存初稿，再选择下方询问发送。";
    if (state.ai_enabled) {
      const list = document.createElement("ol");
      list.className = "hint-list";
      const { message, bubble } = assistantMessage();
      bubble.append(note);
      list.append(message);
      area.append(list);
    } else area.append(note);
    area.dataset.messageCount = "0";
    area.scrollTop = 0;
    return;
  }
  const hints = document.createElement("ol");
  hints.className = "hint-list";
  function appendHint(hint) {
    const index = state.hints.indexOf(hint);
    const { message, bubble: card } = assistantMessage(index + 1);
    const header = document.createElement("header");
    header.className = "ai-reading-header";
    if (hint.method_name) {
      const title = document.createElement("h3");
      title.className = "ai-reading-title";
      title.textContent = hint.method_name;
      header.append(title);
    }
    if (header.childElementCount) card.append(header);
    const parts = hint.method_name
      ? promptSections(hint) : { method: "", application: hint.response_text };
    for (const [kind, label, text] of [
      ["method", "通用方法", parts.method],
      ["application", hint.method_name ? "当前任务" : "辅助提示", parts.application],
    ]) {
      if (!text) continue;
      const section = document.createElement("section");
      section.className = `ai-reading-section ai-reading-${kind}`;
      const heading = document.createElement("h4");
      heading.className = "ai-reading-label";
      heading.textContent = label;
      const content = document.createElement("p");
      content.className = "ai-reading-text";
      content.textContent = sentenceLines(text);
      section.append(heading, content);
      card.append(section);
    }
    hints.append(message);
  }
  const requestIds = new Set(questions.map(question => question.id));
  for (const hint of state.hints) if (!requestIds.has(hint.ai_request_id)) appendHint(hint);
  for (const question of questions) {
    const { message, bubble } = assistantMessage();
    message.classList.add("ai-chat-user");
    message.querySelector(".ai-chat-avatar").textContent = "我";
    message.querySelector(".ai-chat-speaker span").textContent = "我";
    const content = document.createElement("p");
    content.className = "ai-user-question";
    content.textContent = sentenceLines(question.question_text);
    bubble.append(content);
    hints.append(message);
    for (const hint of state.hints) if (hint.ai_request_id === question.id) appendHint(hint);
  }
  if (state.pending_ai_request_id) {
    const { message, bubble } = assistantMessage();
    const note = document.createElement("p");
    note.className = "ai-waiting-note";
    note.textContent = "询问已发送，正在等待 AI 回复…";
    bubble.append(note);
    hints.append(message);
  }
  area.append(hints);
  const messageCount = state.hints.length + questions.length;
  area.dataset.messageCount = String(messageCount);
  area.scrollTop = messageCount > previousCount && atBottom
    ? area.scrollHeight : previousScroll;
}

function renderMaterial() {
  const material = materials.find((item) => String(item.id) === state.material_id);
  get("materialSectionTitle").textContent = material.name;
  const image = document.createElement("img");
  image.src = material.image;
  image.alt = material.name;
  image.className = "material-preview-img";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "image-zoom";
  button.setAttribute("aria-label", "放大 UI 截图");
  button.append(image);
  get("materialFrame").replaceChildren(button);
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
    const config = stageConfigs[Number(stage[1]) - 1];
    for (const field of [...config.fields, ...(config.legacyFields ?? [])]) {
      if (!responses[field.id]?.trim()) continue;
      const answer = document.createElement("p");
      answer.textContent = `${field.label}：${responses[field.id]}`;
      section.append(answer);
    }
    details.append(section);
  }
  area.append(details);
}

function renderReviewAnswers() {
  const area = get("previousRecordsContainer");
  area.replaceChildren();
  const list = document.createElement("div");
  list.className = "review-answers";
  for (const [stage, record] of Object.entries(state.review ?? {})) {
    const section = document.createElement("section");
    const heading = document.createElement("h3");
    heading.textContent = stageLabels[stage];
    section.append(heading);
    const config = stageConfigs[Number(stage[1]) - 1];
    const labels = Object.fromEntries(
      [...config.fields, ...(config.legacyFields ?? [])].map((field) => [field.id, field.label])
    );
    const snapshots = record.before_ai === null
      ? [["原始作答", record.answer]]
      : [["AI 介入前的作答", record.before_ai], ["AI 介入后的最终作答", record.answer]];
    for (const [label, answers] of snapshots) {
      const title = document.createElement("h4");
      title.textContent = label;
      section.append(title);
      for (const [id, value] of Object.entries(answers)) {
        if (!value.trim()) continue;
        const name = document.createElement("strong");
        name.textContent = labels[id] ?? id;
        const text = document.createElement("p");
        text.textContent = value;
        section.append(name, text);
      }
    }
    list.append(section);
  }
  area.append(list);
}

function scheduleDraftSave() {
  cacheDraft(phaseKey(state), fields);
  get("workspaceError").textContent = "";
  clearTimeout(draftTimer);
  draftTimer = setTimeout(queueDraftSave, 350);
}

function renderStage() {
  const milestone = pendingMilestone();
  const showIntro = Boolean(state.intro_required);
  const showReading = !milestone && needsReading();
  const reviewing = state.stage === "L4";
  if (state.completed || showIntro || showReading || milestone) stopEvaluationTimer();
  else renderEvaluationTimer();
  get("progressText").textContent = milestone
    ? `${state.pid} · 已完成 ${milestone}/${state.trial_count} 份材料`
    : state.completed
    ? `${state.pid} · 已完成 ${state.trial_count}/${state.trial_count} 题`
    : `${state.pid} · 第 ${state.trial_order}/${state.trial_count} 题（${blockLabels[state.block]}）· ${showIntro ? "前测前学习" : showReading ? "阅览材料" : stageLabels[state.stage]}`;
  get("experimentProgress").max = state.total_steps;
  get("experimentProgress").value = state.step;
  get("startCard").hidden = true;
  get("introPage").hidden = !showIntro;
  get("readingPage").hidden = !showReading;
  get("workspace").hidden = state.completed || showIntro || showReading || Boolean(milestone);
  get("completeCard").hidden = !state.completed || Boolean(milestone);
  get("milestonePage").hidden = !milestone;
  if (showIntro) {
    get("introTitle").focus();
    return;
  }
  if (milestone) {
    renderMilestone(milestone);
    return;
  }
  if (state.completed) {
    for (const format of ["csv", "json"]) {
      get(`download-${format}`).href = exportPath(state, format);
    }
    get("completeTitle").focus();
    return;
  }

  if (showReading) {
    renderReading();
    return;
  }

  const config = stageConfigs[Number(state.stage[1]) - 1];
  get("workspaceTitle").textContent = config.workspaceTitle;
  get("stagePromptBox").textContent = sentenceLines(config.prompt);
  renderMaterial();
  get("participantAiPanel").hidden = reviewing;
  get("workspaceGrid").classList.toggle("review-grid", reviewing);
  get("reviewChoice").hidden = !reviewing;

  const stack = get("fieldsStack");
  stack.replaceChildren();
  if (reviewing) {
    renderReviewAnswers();
    for (const radio of get("reviewChoice").querySelectorAll("input")) {
      radio.checked = radio.value === fields.reviewChoice;
    }
    get("reviewSupplement").value = fields.reviewSupplement ?? "";
    get("reviewSupplementGroup").hidden = fields.reviewChoice !== "supplement";
    return;
  }
  renderPrevious();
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
    input.placeholder = field.placeholder || inputHints[field.id] || "请输入本题的作答内容…";
    group.append(label);
    if (field.description) {
      const description = document.createElement("div");
      description.id = `${input.id}_description`;
      description.className = "field-description";
      description.textContent = sentenceLines(field.description);
      input.setAttribute("aria-describedby", description.id);
      group.append(description);
    }
    input.value = fields[field.id] ?? "";
    input.addEventListener("input", () => {
      fields[field.id] = input.value;
      scheduleDraftSave();
    });
    group.append(input);
    stack.append(group);
  }
}

function applyState(next) {
  if (!next || (state && next.revision < state.revision)) return;
  const changedStage = !state || next.step !== state.step;
  const changedPhase = changedStage || phaseKey(next) !== phaseKey(state);
  const changedIntro = !state || next.intro_required !== state.intro_required;
  const changedHints = changedPhase || next.ai_enabled !== state.ai_enabled || next.hints.length !== state.hints.length
    || JSON.stringify(next.ai_requests ?? []) !== JSON.stringify(state?.ai_requests ?? []);
  state = next;
  if (changedPhase || changedIntro) {
    clearTimeout(draftTimer);
    fields = state.ai_enabled && state.pre_saved_at && !state.hints.length
      ? { ...state.fields } : { ...restoreDraft(state) };
    get("workspaceError").textContent = "";
    renderStage();
  }
  if (!state.completed) {
    if (changedHints && state.stage !== "L4") renderHints();
    renderActions();
  }
}

function queueDraftSave() {
  if (state.intro_required || needsReading() || pendingMilestone()) return;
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
  if (busy || state.intro_required || needsReading() || pendingMilestone() || awaitingHint()) return;
  if (state.stage === "L4") {
    if (!fields.reviewChoice) {
      showError(get("workspaceError"), new Error("请先选择是否需要补充。"));
      get("reviewChoice").querySelector("input").focus();
      return;
    }
    if (fields.reviewChoice === "supplement" && !fields.reviewSupplement?.trim()) {
      showError(get("workspaceError"), new Error("请填写补充或修正内容。"));
      get("reviewSupplement").focus();
      return;
    }
  } else if (!Object.values(fields).some((value) => value.trim())) {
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
      get(pendingMilestone() ? "milestoneTitle" : needsReading() ? "readingTitle" : "workspaceTitle").focus();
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

document.querySelector("main").addEventListener("click", (event) => {
  const button = event.target.closest(".image-zoom");
  if (!button) return;
  const image = button.querySelector("img");
  get("zoomedImage").src = image.src;
  get("zoomedImage").alt = image.alt;
  get("imageDialog").showModal();
});
get("introConfirm").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (learningPreview) { location.assign("/"); return; }
  if (!state.intro_required || get("introContinue").disabled) return;
  get("introContinue").disabled = true;
  get("introError").textContent = "";
  try {
    applyState(await request(sessionPath(state, "intro"), "POST"));
    window.scrollTo(0, 0);
  } catch (error) {
    if (error.status === 410) returnToStart();
    else showError(get("introError"), error);
  } finally {
    get("introContinue").disabled = false;
  }
});
get("readingConfirm").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!needsReading()) return;
  confirmedReadingKey = readingKey();
  try {
    sessionStorage.setItem(confirmedReadingKey, "true");
  } catch {
    // The current page retains the confirmation in memory.
  }
  renderStage();
  renderActions();
  get("workspaceTitle").focus();
});
get("reviewChoice").addEventListener("change", (event) => {
  if (event.target.name !== "reviewChoice") return;
  fields.reviewChoice = event.target.value;
  get("reviewSupplementGroup").hidden = fields.reviewChoice !== "supplement";
  scheduleDraftSave();
});
get("reviewSupplement").addEventListener("input", (event) => {
  fields.reviewSupplement = event.target.value;
  scheduleDraftSave();
});
get("nextStageBtn").addEventListener("click", saveStage);
get("aiQuestionChoice").addEventListener("change", () => {
  const question = (state.ai_questions ?? []).find(item => item.id === get("aiQuestionChoice").value);
  get("aiQuestionInput").value = question?.text ?? "";
  get("aiQuestionError").textContent = "";
  renderComposer();
});
get("aiQuestionForm").addEventListener("submit", sendQuestion);
get("milestoneContinue").addEventListener("click", () => {
  if (state.completed) { returnToStart(); return; }
  const finished = pendingMilestone();
  if (!finished) return;
  const key = `experiment-milestone:${state.session_id}:${finished}`;
  acknowledgedMilestones.add(key);
  try { sessionStorage.setItem(key, "true"); } catch { /* Use memory. */ }
  renderStage();
  renderHints();
  renderActions();
  window.scrollTo(0, 0);
});
const params = new URLSearchParams(location.search);
get("participantId").value = params.get("pid") ?? "";
get("experimentGroup").value = params.get("group") ?? "";
if (learningPreview) {
  get("startCard").hidden = true;
  get("introPage").hidden = false;
  get("progressText").textContent = "前测前学习 · 图书馆座位预约示范";
  get("introContinue").textContent = "前往实验启动页 →";
  get("introTitle").focus();
} else if (get("participantId").value.trim() && get("experimentGroup").value) form.requestSubmit();
