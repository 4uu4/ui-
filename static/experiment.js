export const blockLabels = {
  pre_test: "前测",
  mid_test: "中测",
  mid_test_1: "中测1",
  mid_test_2: "中测2",
  post_test: "后测",
};

export const stageLabels = { L1: "01 感知", L2: "02 理解", L3: "03 预测", L4: "04 综合回顾与补充" };

export function sentenceLines(text) {
  return String(text ?? "").trim().replace(/([。！？；])([”’」』）】]*)\s*(?=\S)/g, "$1$2\n");
}

export function promptSections(script) {
  const text = String(script.response_text ?? "").trim();
  const sentences = text.match(/[^。！？]+[。！？]?/g) ?? [];
  // Expert-review prompts end with the application to the current material.
  // Keep the original response unchanged for sending and historical records.
  if (!script.method_name || sentences.length < 2) return { method: text, application: "" };
  return { method: sentences.slice(0, -1).join(""), application: sentences.at(-1) };
}

export async function request(url, method = "GET", body) {
  const response = await fetch(url, {
    method,
    cache: "no-store",
    ...(body === undefined ? {} : {
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = new Error(typeof data.detail === "string" ? data.detail : "请求失败，请检查输入后重试");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

export function sessionPath(subject, action) {
  const path = `/api/sessions/${encodeURIComponent(subject.pid)}`;
  const filters = new URLSearchParams({ group: subject.group, session_id: subject.session_id });
  return `${action ? `${path}/${action}` : path}?${filters}`;
}

export function exportPath(subject, format) {
  const filters = new URLSearchParams({ pid: subject.pid, group: subject.group, session_id: subject.session_id });
  return `/api/logs.${format}?${filters}`;
}

export function watchSession(subject, onMessage, onConnection) {
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const url = new URL("/ws", `${protocol}//${location.host}`);
  if (subject) {
    url.searchParams.set("pid", subject.pid);
    url.searchParams.set("group", subject.group);
    url.searchParams.set("session_id", subject.session_id);
  }

  function connect() {
    const socket = new WebSocket(url);
    socket.onopen = () => onConnection(true);
    socket.onmessage = (event) => onMessage(JSON.parse(event.data));
    socket.onclose = () => {
      onConnection(false);
      setTimeout(connect, 1500);
    };
  }

  connect();
}
