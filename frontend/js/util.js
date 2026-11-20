// 서식·마크다운·아이콘. 답변 마크다운은 HTML 을 먼저 이스케이프한 뒤 굵게·목록·링크(http/https)만 살린다.

const WEEK = "일월화수목금토";

export function parseDate(v) {
  if (!v) return null;
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? null : d;
}

// 시각은 모두 Asia/Seoul 로 보여 준다 (서버 값이 +09:00)
const kst = (d) => new Date(d.getTime() + (9 * 60 + d.getTimezoneOffset()) * 60000);

export function hm(v) {
  const d = parseDate(v);
  if (!d) return "-";
  const k = kst(d);
  return `${String(k.getHours()).padStart(2, "0")}:${String(k.getMinutes()).padStart(2, "0")}`;
}

export function md(v) {
  const d = parseDate(v);
  if (!d) return "-";
  const k = kst(d);
  return `${k.getMonth() + 1}/${k.getDate()}(${WEEK[k.getDay()]})`;
}

export const mdhm = (v) => (parseDate(v) ? `${md(v)} ${hm(v)}` : "-");

export function dateOnly(s) {
  if (!s) return "-";
  const [y, m, d] = s.split("-").map(Number);
  const w = new Date(Date.UTC(y, m - 1, d)).getUTCDay();
  return `${m}/${d}(${WEEK[w]})`;
}

export function daysUntil(dateStr) {
  if (!dateStr) return null;
  const [y, m, d] = dateStr.split("-").map(Number);
  const now = kst(new Date());
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.round((Date.UTC(y, m - 1, d) - today) / 86400000);
}

export const won = (n) => (n === null || n === undefined ? "요금 미확인" : `${Number(n).toLocaleString("ko-KR")}원`);

/** <input type="datetime-local"> 값 ↔ 서버 ISO(+09:00) */
export function toLocalInput(v) {
  const d = parseDate(v);
  if (!d) return "";
  const k = kst(d);
  const p = (n) => String(n).padStart(2, "0");
  return `${k.getFullYear()}-${p(k.getMonth() + 1)}-${p(k.getDate())}T${p(k.getHours())}:${p(k.getMinutes())}`;
}
export const fromLocalInput = (s) => (s ? `${s}:00+09:00` : null);

const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function inline(s) {
  let out = esc(s);
  // 외부 링크(http/https)와 예약 중간 페이지(/go/…, 같은 출처)만 링크로 만든다
  out = out.replace(/\[([^\]]+)\]\(((?:https?:\/\/|\/go\/)[^)\s]+)\)/g, (_, t, u) => `<a href="${u}" target="_blank" rel="noopener noreferrer">${t}</a>`);
  out = out.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, (_, pre, u) => `${pre}<a href="${u}" target="_blank" rel="noopener noreferrer">링크</a>`);
  out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  return out;
}

/** 아주 작은 마크다운: 제목(#~###), 문단, "- " 목록(들여쓰기 이어짐), **굵게**, [글](url) */
export function renderMarkdown(text) {
  const lines = String(text || "").split(/\r?\n/);
  const html = [];
  let list = null;
  let para = [];
  const flushPara = () => { if (para.length) { html.push(`<p>${para.map(inline).join("<br>")}</p>`); para = []; } };
  const flushList = () => { if (list) { html.push(`<ul>${list.map((li) => `<li>${li}</li>`).join("")}</ul>`); list = null; } };
  for (const raw of lines) {
    const line = raw.replace(/\s+$/, "");
    const h = line.match(/^\s*(#{1,6})\s+(.*)$/);
    if (h) {
      flushPara(); flushList();
      const tag = h[1].length <= 2 ? "h3" : "h4";
      html.push(`<${tag}>${inline(h[2])}</${tag}>`);
      continue;
    }
    const m = line.match(/^\s*[-*•]\s+(.*)$/);
    if (m) { flushPara(); (list ||= []).push(inline(m[1])); continue; }
    if (!line.trim()) { flushPara(); flushList(); continue; }
    if (list && /^\s{2,}/.test(raw)) { list[list.length - 1] += `<br>${inline(line.trim())}`; continue; }
    flushList();
    para.push(line);
  }
  flushPara(); flushList();
  return html.join("");
}

// 아이콘 (선 하나짜리 SVG, currentColor)
const P = {
  chat: '<path d="M4 5h16v11H8l-4 4z"/>',
  plan: '<rect x="4" y="5" width="16" height="15" rx="2"/><path d="M4 10h16M9 3v4M15 3v4"/>',
  log: '<path d="M5 6h14M5 12h14M5 18h9"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M2 12h3M19 12h3M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  clip: '<path d="M20 11.5 12.5 19a5 5 0 0 1-7-7L13 4.5a3.3 3.3 0 0 1 4.7 4.7l-7.4 7.4a1.7 1.7 0 0 1-2.4-2.4L15 7.1"/>',
  mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
  send: '<path d="M12 19V5M5 12l7-7 7 7"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  chev: '<path d="m6 9 6 6 6-6"/>',
  back: '<path d="m15 6-6 6 6 6"/>',
  ext: '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
  check: '<path d="m5 12 5 5 9-10"/>',
  fit: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
  sidebar: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
  history: '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l3 2"/>',
  calendar: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
  map: '<path d="M12 21s7-6.2 7-11a7 7 0 1 0-14 0c0 4.8 7 11 7 11z"/><circle cx="12" cy="10" r="2.5"/>',
};
export const icon = (name, size = 20) =>
  `<svg class="ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${P[name] || ""}</svg>`;

// localStorage 는 실패할 수 있다 (사생활 보호 모드 등) → 늘 try/catch, 없으면 메모리에만
export const storage = {
  get(key, fallback) {
    try { const v = localStorage.getItem(key); return v ? JSON.parse(v) : fallback; } catch { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* 저장 못 해도 화면은 동작 */ }
  },
};
