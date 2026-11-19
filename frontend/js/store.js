// 화면 전체 상태. 대화 기록은 이 브라우저에만 남긴다 (서버 대화 맥락은 세션 id 로 이어짐).
import { api } from "./api.js";
import { storage } from "./util.js";

const { reactive } = Vue;
const KEY = "planner.sessions.v1";
const MAX_SESSIONS = 30;

export const store = reactive({
  sessions: storage.get(KEY, []),      // [{id, title, updated, messages: [...]}], 최근 순
  currentId: null,                     // null = 새 대화
  toast: null,
  google: null,                        // /api/auth/google/status
});

export function currentSession() {
  return store.sessions.find((s) => s.id === store.currentId) || null;
}

export function saveSessions() {
  // 첨부 미리보기(objectURL)는 저장하지 않는다
  const slim = store.sessions.slice(0, MAX_SESSIONS).map((s) => ({
    ...s, messages: s.messages.map((m) => ({ ...m, previews: undefined, pending: false, live: [] })),
  }));
  storage.set(KEY, slim);
}

export function upsertSession(id, firstText) {
  let s = store.sessions.find((x) => x.id === id);
  if (!s) {
    s = { id, title: (firstText || "새 대화").slice(0, 40), updated: Date.now(), messages: [] };
    store.sessions.unshift(s);
  }
  return s;
}

export function touch(s) {
  s.updated = Date.now();
  store.sessions.sort((a, b) => b.updated - a.updated);
  saveSessions();
}

export function removeSession(id) {
  store.sessions = store.sessions.filter((s) => s.id !== id);
  if (store.currentId === id) store.currentId = null;
  saveSessions();
}

let toastTimer;
export function toast(text) {
  store.toast = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { store.toast = null; }, 3200);
}

export async function loadGoogle() {
  try { store.google = await api.get("/api/auth/google/status"); } catch { store.google = null; }
  return store.google;
}

export const isLocalHost = () => ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
