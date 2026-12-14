import { blockLabels, stageLabels, request, sessionPath, exportPath, watchSession, sentenceLines, promptSections } from "./experiment.js?v=v4-intro-8";

const get = (id) => document.getElementById(id);
const users = new Map();
const pending = new Set();
const resetSessions = new Set();
let selected = null;
let conf = {};
const qualificationDrafts = new Map();
let qualificationBusy = false;
let operatorPreference = "";
try { operatorPreference = localStorage.getItem("experiment-operator") || ""; } catch { /* Use memory. */ }
const fieldLabels = {
  observationArea: "观察区域", visibleFeatures: "可见特征", interfaceEvidence: "界面证据",
  interfaceCues: "界面线索", problemDefinition: "问题定义", possibleCauses: "可能原因", evaluationEvidence: "评价依据",
  possibleUserBehavior: "可能的用户行为", immediateConsequences: "直接后果",
  potentialConsequences: "潜在后果", severityAssessment: "严重程度评估",
  mainUsabilityProblems: "核心可用性问题", overallEvaluation: "综合评价", improvementSuggestions: "改进建议",
};

function position(user) {
  const stage = user.completed ? "实验已完成" : stageLabels[user.stage];
  return `${user.pid} / ${user.group} / ${blockLabels[user.block]} / ${user.trial_order}/${user.trial_count} / 材料 ${user.material_id} / ${stage}`;
}

function updateUser(user) {
  if (resetSessions.has(user.session_id)) return;
  const previous = users.get(user.session_id);
  if (previous && previous.revision > user.revision) return;
  if (selected === user.session_id && previous?.step !== user.step) get("sendError").textContent = "";
  users.set(user.session_id, user);
}

function scriptKeywords(script) {
  return (script.keywords ?? []).filter((term) => typeof term === "string" && term.trim());
}

function highlightDraft(content, text, materialId) {
  const terms = [...new Set((conf.scripts ?? [])
    .filter((script) => String(script.material_id) === materialId)
    .flatMap(scriptKeywords))].sort((a, b) => b.length - a.length);
  if (!terms.length) {
    content.textContent = text;
    return;
  }
  const pattern = new RegExp(terms.map((term) => term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|"), "gi");
  let cursor = 0;
  for (const match of text.matchAll(pattern)) {
    const mark = document.createElement("mark");
    mark.textContent = match[0];
    content.append(text.slice(cursor, match.index), mark);
    cursor = match.index + match[0].length;
  }
  content.append(text.slice(cursor));
}

function replyQuestionId(user) {
  return user.pending_ai_request_id ?? user.ai_requests?.at(-1)?.id ?? null;
}

function qualificationDraft(user) {
  const key = `${user.session_id}:${user.step}`;
  if (!qualificationDrafts.has(key)) qualificationDrafts.set(key, {
    operator_id: user.qualification?.operator_id || operatorPreference,
    eligible_script_ids: [...(user.qualification?.eligible_script_ids ?? [])],
    withheld_reason: user.qualification?.withheld_reason || "",
  });
  return qualificationDrafts.get(key);
}

async function saveQualification(user) {
  const draft = qualificationDraft(user);
  if (!draft.operator_id.trim()) throw new Error("请先填写主试编号。");
  const updated = await request(sessionPath(user, "qualification"), "PUT", { step: user.step, ...draft });
  updateUser(updated);
  operatorPreference = draft.operator_id.trim();
  try { localStorage.setItem("experiment-operator", operatorPreference); } catch { /* Use memory. */ }
  return updated;
}

function renderPeople() {
  const people = get("people");
  people.replaceChildren();
  if (!users.size) people.textContent = "等待被试启动实验";
  for (const user of users.values()) {
    const row = document.createElement("div");
    row.className = "person";
    const head = document.createElement("div");
    head.className = "person-head";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "person-select";
    button.textContent = position(user);
    button.setAttribute("aria-pressed", String(selected === user.session_id));
    button.onclick = () => {
      selected = user.session_id;
      get("sendError").textContent = "";
      render();
    };
    head.append(button);
    if (user.ai_enabled) {
      const badge = document.createElement("span");
      badge.className = user.pending_ai_request_id ? "hint-badge" : "submit-time";
      if (!user.pre_saved_at) badge.textContent = "未提交 pre_ai 初稿";
      else if (user.pending_ai_request_id) badge.textContent = "被试已发送询问，等待回复";
      else if (user.hints.length) badge.textContent = `已回复 ${user.hints.length} 条提示 · 可继续补充`;
      else badge.textContent = "已提交初稿，等待被试发送询问";
      head.append(badge);
    } else if (!user.completed) {
      const badge = document.createElement("span");
      badge.className = "submit-time";
      badge.textContent = "独立评价 · 无需提交初稿";
      head.append(badge);
    }
    row.append(head);
    if (selected === user.session_id && !user.completed) {
      const grid = document.createElement("div");
      grid.className = "draft-grid";
      if (!Object.values(user.fields).some((value) => value.trim())) {
        grid.textContent = "被试尚未输入评价内容";
        grid.classList.add("muted");
      }
      for (const [key, value] of Object.entries(user.fields)) {
        if (!value.trim()) continue;
        const card = document.createElement("div");
        card.className = "draft-card";
        const label = document.createElement("div");
        label.className = "draft-label";
        label.textContent = fieldLabels[key] || key;
        const content = document.createElement("div");
        content.className = "draft-value";
        highlightDraft(content, value, user.material_id);
        card.append(label, content);
        grid.append(card);
      }
      row.append(grid);
      if (user.ai_enabled && user.pre_saved_at) {
        const records = document.createElement("details");
        records.className = "prior-reference";
        records.open = true;
        const summary = document.createElement("summary");
        summary.textContent = "资格核对依据（初稿与前序自主记录）";
        records.append(summary);
        const entries = [["当前阶段初稿（保留原文）", user.pre_ai_draft],
          ...Object.entries(user.qualification_previous ?? {}).map(([stage, answer]) => [`${stageLabels[stage]}自主记录`, answer])];
        for (const [title, answer] of entries) {
          if (!answer) continue;
          const heading = document.createElement("h4");
          heading.textContent = title;
          records.append(heading);
          for (const [key, value] of Object.entries(answer)) {
            const content = document.createElement("p");
            content.textContent = `${fieldLabels[key] || key}：\n${value}`;
            records.append(content);
          }
        }
        row.append(records);
      }
      for (const question of user.ai_requests ?? []) {
        const requestCard = document.createElement("div");
        requestCard.className = `question-reference${question.answered ? " answered" : ""}`;
        const label = document.createElement("strong");
        label.textContent = question.answered ? "被试询问 · 已回复" : "被试询问 · 待回复";
        const content = document.createElement("p");
        content.textContent = question.question_text;
        requestCard.append(label, content);
        row.append(requestCard);
      }
    }
    people.append(row);
  }
}

async function sendHint(script, user, key) {
  if (pending.has(key)) return;
  pending.add(key);
  get("sendError").textContent = "";
  renderScripts();
  try {
    user = await saveQualification(user);
    const id = Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
    const updated = await request(sessionPath(user, "woz"), "POST", {
      step: user.step,
      script_id: script.script_id,
      request_id: id,
      ai_request_id: replyQuestionId(user),
    });
    updateUser(updated);
  } catch (error) {
    if (selected === user.session_id && !resetSessions.has(user.session_id)) {
      get("sendError").textContent = error.message;
    }
  } finally {
    pending.delete(key);
    render();
  }
}

function makeScriptCard(script, user, isFallback) {
  const card = document.createElement("article");
  card.className = `script-card${isFallback ? " fallback-card" : ""}`;
  const heading = document.createElement("header");
  heading.className = "script-heading";
  const titleGroup = document.createElement("div");
  const code = document.createElement("div");
  code.className = "script-code";
  code.textContent = script.script_id;
  const title = document.createElement("h3");
  title.className = "script-title";
  title.textContent = script.method_name || (isFallback ? "通用备用提示" : "材料专属提示");
  titleGroup.append(code, title);
  heading.append(titleGroup);
  const footer = document.createElement("div");
  footer.className = "script-footer";
  if (!isFallback) {
    const text = Object.values(user.fields).join("\n").toLocaleLowerCase();
    const hits = scriptKeywords(script).filter((term) => text.includes(term.toLocaleLowerCase()));
    const lamp = document.createElement("span");
    lamp.className = "lamp";
    lamp.setAttribute("aria-hidden", "true");
    lamp.textContent = hits.length ? "🟢" : "🔴";
    const match = document.createElement("div");
    match.className = hits.length ? "hit-words" : "no-hits";
    match.textContent = hits.length ? `检索参考：${hits.join("、")}（仍须人工核对资格）` : "未命中关键词（仍须人工核对资格）";
    heading.append(lamp);
    footer.append(match);
  }
  const trigger = document.createElement("div");
  trigger.className = "trigger";
  trigger.textContent = sentenceLines(`触发条件：${script.trigger_condition || "通用提示"}`);
  const cue = document.createElement("div");
  cue.className = "cue-reference";
  cue.textContent = script.screenshot_cue ? `${script.target_problems.join("、")} · ${script.cue_title}\n截图线索（仅主试可见）：${script.screenshot_cue}` : "";
  cue.hidden = !script.screenshot_cue;
  const checkLabel = document.createElement("label");
  checkLabel.className = "qualification-check";
  checkLabel.hidden = isFallback;
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.setAttribute("aria-label", `${script.script_id} 已核对全部资格`);
  checkbox.checked = qualificationDraft(user).eligible_script_ids.includes(script.script_id);
  checkbox.disabled = user.hints.some(hint => hint.script_id === script.script_id)
    && Boolean(user.qualification?.eligible_script_ids.includes(script.script_id));
  checkbox.addEventListener("change", () => {
    const draft = qualificationDraft(user);
    draft.eligible_script_ids = checkbox.checked
      ? [...new Set([...draft.eligible_script_ids, script.script_id])]
      : draft.eligible_script_ids.filter(id => id !== script.script_id);
    renderScripts();
  });
  checkLabel.append(checkbox, "已核对全部资格；若仅部分子线索符合，请跳过整条。");
  const response = document.createElement("div");
  response.className = "response-text";
  const sections = promptSections(script);
  for (const [key, label, text] of [
    ["method", isFallback ? "通用提示" : "通用方法", sections.method],
    ["application", "当前材料应用", sections.application],
  ]) {
    if (!text) continue;
    const section = document.createElement("section");
    section.className = `prompt-section ${key}-section`;
    const name = document.createElement("h4");
    name.className = "response-label";
    name.textContent = label;
    const content = document.createElement("p");
    content.className = `${key}-text`;
    content.textContent = sentenceLines(text);
    section.append(name, content);
    response.append(section);
  }
  const button = document.createElement("button");
  const count = user.hints.filter((hint) => hint.script_id === script.script_id).length;
  const key = JSON.stringify([user.session_id, user.step, script.script_id]);
  button.type = "button";
  button.className = `send-button${isFallback ? " fallback-button" : ""}`;
  button.disabled = pending.has(key) || qualificationBusy || (!isFallback && !checkbox.checked);
  button.textContent = pending.has(key) ? "正在发送…" : !isFallback && !checkbox.checked ? "请先核对资格" : count ? `再次发送（已发 ${count} 次）` : "发送给被试";
  button.onclick = () => sendHint(script, user, key);
  footer.append(button);
  card.append(heading, cue, trigger, checkLabel, response, footer);
  return card;
}

function renderScripts() {
  const user = users.get(selected);
  const scripts = get("scripts");
  const fallback = get("fallback");
  const target = get("target");
  scripts.replaceChildren();
  fallback.replaceChildren();
  get("fallbackSection").hidden = true;
  const canQualify = user && user.ai_enabled && user.pre_saved_at;
  get("qualificationPanel").hidden = !canQualify;
  if (canQualify) {
    const draft = qualificationDraft(user);
    get("operatorId").value = draft.operator_id;
    get("withheldReason").value = draft.withheld_reason;
  }
  target.textContent = user ? position(user) : "等待选择被试";
  if (!user) return;

  let note = "";
  if (user.completed) note = "该被试已完成实验。";
  else if (user.block === "pre_test" || user.block === "post_test") {
    note = `当前为${blockLabels[user.block]}独立评价阶段，不发送 WoZ。`;
  } else if (!user.ai_enabled) note = "当前为独立评价阶段，不发送 WoZ。";
  else if (!user.pre_saved_at) note = "等待被试提交初稿后再发送 WoZ 提示。";
  else if (!replyQuestionId(user)) note = "等待被试在 AI 对话框发送询问。";
  if (note) {
    const message = document.createElement("div");
    message.className = "non-intervention";
    message.textContent = note;
    scripts.append(message);
    return;
  }

  const items = (conf.scripts ?? []).filter((script) =>
    script.is_active !== false && String(script.material_id) === user.material_id &&
    script.stage === user.stage && script.group === user.group)
    .sort((a, b) => a.script_id.localeCompare(b.script_id));
  const question = (user.ai_requests ?? []).find(item => item.id === replyQuestionId(user));
  if (question) {
    const reference = document.createElement("div");
    reference.className = "question-reference";
    const title = document.createElement("strong");
    title.textContent = question.answered ? "本次询问（可继续发送提示）" : "本次待回复的询问";
    const text = document.createElement("p");
    text.textContent = question.question_text;
    reference.append(title, text);
    scripts.append(reference);
  }
  for (const script of items) scripts.append(makeScriptCard(script, user, false));
  for (const script of conf.fallback_scripts ?? []) fallback.append(makeScriptCard(script, user, true));
  get("fallbackSection").hidden = !fallback.childElementCount;
}

function render() {
  renderPeople();
  renderScripts();
  get("selectedExport").hidden = !selected;
  if (selected) {
    for (const format of ["csv", "json"]) {
      get(`selected-${format}`).href = exportPath(users.get(selected), format);
    }
  }
}

function removeSessions(ids) {
  for (const id of ids) {
    resetSessions.add(id);
    users.delete(id);
  }
  if (!users.has(selected)) {
    selected = users.keys().next().value ?? null;
    get("sendError").textContent = "";
  }
}

get("operatorId").addEventListener("input", () => {
  const user = users.get(selected);
  if (user) qualificationDraft(user).operator_id = get("operatorId").value;
});
get("withheldReason").addEventListener("input", () => {
  const user = users.get(selected);
  if (user) qualificationDraft(user).withheld_reason = get("withheldReason").value;
});
get("qualificationPanel").addEventListener("submit", async event => {
  event.preventDefault();
  const user = users.get(selected);
  if (!user || qualificationBusy) return;
  qualificationBusy = true;
  get("saveQualification").disabled = true;
  get("qualificationStatus").textContent = "正在保存…";
  try {
    await saveQualification(user);
    get("qualificationStatus").textContent = "资格核对与未发原因已保存。";
  } catch (error) {
    get("qualificationStatus").textContent = error.message;
  } finally {
    qualificationBusy = false;
    get("saveQualification").disabled = false;
    render();
  }
});

get("resetExperiments").addEventListener("click", async () => {
  if (!window.confirm("清空所有组别的实验进度、作答和 WoZ 提示，并将被试页返回启动页？此操作不可撤销。")) return;
  const button = get("resetExperiments");
  const status = get("resetStatus");
  button.disabled = true;
  status.textContent = "";
  try {
    const result = await request("/api/sessions", "DELETE");
    removeSessions(result.session_ids);
    render();
    status.textContent = `已清空 ${result.session_ids.length} 场实验。`;
  } catch (error) {
    status.textContent = `重置失败：${error.message}`;
  } finally {
    button.disabled = false;
  }
});

watchSession(null, (message) => {
  if (message.event === "welcome") {
    conf = message.scripts;
    get("executionRules").replaceChildren();
    for (const rule of conf.execution_rules ?? []) {
      const item = document.createElement("li");
      item.textContent = rule;
      get("executionRules").append(item);
    }
    get("procedureText").textContent = `所有组统一程序澄清：${conf.procedure_prompts?.[0]?.response_text || ""}`;
    const ids = new Set(message.subjects.map((user) => user.session_id));
    removeSessions([...users.keys()].filter((id) => !ids.has(id)));
    for (const user of message.subjects) updateUser(user);
    if (!selected) {
      selected = message.subjects.find((user) => !user.completed)?.session_id ?? message.subjects[0]?.session_id;
    }
  } else if (message.event === "subject_update") {
    updateUser(message.subject);
    if (!selected && users.has(message.subject.session_id)) selected = message.subject.session_id;
  } else if (message.event === "experiment_reset") {
    removeSessions(message.session_ids);
  }
  render();
}, (connected) => {
  get("connectionStatus").textContent = connected ? "" : "实时连接已断开，正在重连…";
});
