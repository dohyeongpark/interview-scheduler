// 백엔드 API (SPEC §6.4). 같은 출처라 CORS 설정 없음.
// 오류 응답은 {error:{code, message, ...}} 만 온다 (NFR-02) → ApiError 로 바꿔 화면이 message 를 그대로 보여 준다.

export class ApiError extends Error {
  constructor(status, code, message, extra = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.extra = extra;
  }
}

async function parse(res) {
  if (res.status === 204) return null;
  let body = null;
  try { body = await res.json(); } catch { /* 본문 없음 */ }
  if (!res.ok) {
    const e = (body && body.error) || {};
    const { code, message, ...extra } = e;
    throw new ApiError(res.status, code || `HTTP_${res.status}`, message || "요청을 처리하지 못했습니다.", extra);
  }
  return body;
}

export async function request(method, path, body) {
  const opt = { method, headers: {} };
  if (body instanceof FormData) opt.body = body;
  else if (body !== undefined) {
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opt);
  } catch {
    throw new ApiError(0, "NETWORK", "서버에 연결할 수 없습니다. 서버가 켜져 있는지 확인해 주세요.");
  }
  return parse(res);
}

export const api = {
  get: (p) => request("GET", p),
  post: (p, b) => request("POST", p, b),
  put: (p, b) => request("PUT", p, b),
  patch: (p, b) => request("PATCH", p, b),
  del: (p) => request("DELETE", p),
};

/** 한 턴 실행. 첨부가 있으면 multipart POST, 긴 글은 POST (4,000자 초과는 notice_text 로 분리),
 *  그 밖은 SSE(진행 단계 표시) — SSE 가 안 되면 POST 로 다시 보낸다. */
export function sendChat({ sessionId, message, files = [] }, onStep, onSession) {
  if (files.length) {
    const fd = new FormData();
    fd.append("message", message.slice(0, 4000));
    if (sessionId) fd.append("session_id", sessionId);
    files.forEach((f) => fd.append("files", f, f.name));
    return api.post("/api/chat", fd);
  }
  if (message.length > 4000) {
    return api.post("/api/chat", {
      session_id: sessionId,
      message: "붙여넣은 면접 안내를 확인해 줘",
      notice_text: message.slice(0, 20000),
    });
  }
  if (typeof EventSource === "undefined" || message.length > 1500) {
    return api.post("/api/chat", { session_id: sessionId, message });
  }

  return new Promise((resolve, reject) => {
    const q = new URLSearchParams({ message });
    if (sessionId) q.set("session_id", sessionId);
    const es = new EventSource(`/api/chat/stream?${q}`);
    let gotAny = false;
    const done = (fn, v) => { es.close(); fn(v); };
    es.addEventListener("session", (ev) => { gotAny = true; onSession && onSession(JSON.parse(ev.data).session_id); });
    es.addEventListener("step", (ev) => { gotAny = true; onStep && onStep(JSON.parse(ev.data)); });
    es.addEventListener("answer", (ev) => done(resolve, JSON.parse(ev.data)));
    es.addEventListener("error", (ev) => {
      if (ev.data) {   // 서버가 보낸 error 이벤트
        const e = JSON.parse(ev.data);
        return done(reject, new ApiError(500, e.code, e.message));
      }
      es.close();       // 연결 오류: 한 번도 못 받았으면 POST 로 대체 (SSE 가 막힌 환경)
      if (!gotAny) api.post("/api/chat", { session_id: sessionId, message }).then(resolve, reject);
      else reject(new ApiError(0, "STREAM_CLOSED", "연결이 끊겼습니다. 다시 보내 주세요."));
    });
  });
}
