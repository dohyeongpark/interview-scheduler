// 화면 전체 상태. 대화 기록은 이 브라우저에만 남긴다 (서버 대화 맥락은 세션 id 로 이어짐).
import { api } from "./api.js";
import { storage } from "./util.js";

const { reactive } = Vue;
const KEY = "planner.sessions.v1";
const MAX_SESSIONS = 30;

const UI_KEY = "planner.ui.v1";
const PANEL_MIN = 360, SIDE_W = 264, CHAT_MIN = 480;
const savedUi = storage.get(UI_KEY, {});
const wideQuery = window.matchMedia("(min-width: 1024px)");

export const store = reactive({
  sessions: storage.get(KEY, []),      // [{id, title, updated, messages: [...]}], 최근 순
  currentId: null,                     // null = 새 대화
  toast: null,
  google: null,                        // /api/auth/google/status
  wide: wideQuery.matches,             // PC 폭 (1024px~): 오른쪽 지도 패널·왼쪽 메뉴를 쓴다
  ui: {                                // 이 브라우저에 기억하는 화면 설정
    sideCollapsed: !!savedUi.sideCollapsed,
    panelW: Number(savedUi.panelW) || null,   // null = 직접 조절하기 전 (화면 폭에 맞는 기본값)
  },
  // 오른쪽 분할 패널: items=[{id, title, subtitle, map?, calendar?, conflictsCount?}], tab="map"|"conflict"
  panel: { open: false, owner: null, items: [], active: 0, tab: "map", userClosed: false },
});
wideQuery.addEventListener("change", (e) => { store.wide = e.matches; });

function saveUi() { storage.set(UI_KEY, { sideCollapsed: store.ui.sideCollapsed, panelW: store.ui.panelW }); }

export function toggleSide() { store.ui.sideCollapsed = !store.ui.sideCollapsed; saveUi(); }

/** 지도 패널 너비. 직접 조절하기 전에는 화면 폭의 약 38% (1280px → 486px, 최대 640px) */
export const currentPanelW = () => store.ui.panelW || Math.round(Math.min(640, Math.max(420, window.innerWidth * 0.38)));

/** 지도 패널 너비 지정: 최소 PANEL_MIN, 대화 열이 CHAT_MIN 보다 좁아지지 않는 만큼까지 */
export function setPanelWidth(w) {
  const side = store.ui.sideCollapsed ? 64 : SIDE_W;
  const max = Math.max(PANEL_MIN, window.innerWidth - side - CHAT_MIN);
  store.ui.panelW = Math.round(Math.min(max, Math.max(PANEL_MIN, w)));
  saveUi();
}

/** 카드를 눌렀을 때(직접)는 늘 열고, 새 답이 왔을 때(auto)는 사용자가 접어 둔 뒤라면 열지 않는다 */
export function openPanel(owner, items, active = 0, { auto = false, tab = null } = {}) {
  const idx = Math.max(0, Math.min(active, Math.max(0, items.length - 1)));
  const item = items[idx] || {};
  const nextTab = tab || (item.conflictsCount > 0 ? "conflict" : (item.map ? "map" : "conflict"));
  Object.assign(store.panel, { owner, items, active: idx, tab: nextTab });
  if (auto && store.panel.userClosed) return;
  store.panel.open = true;
  if (!auto) store.panel.userClosed = false;
}

export function closePanel() { store.panel.open = false; store.panel.userClosed = true; }
export function setActive(i) {
  store.panel.active = i;
  const item = store.panel.items[i] || {};
  if (store.panel.tab === "map" && !item.map && item.calendar) store.panel.tab = "conflict";
  if (store.panel.tab === "conflict" && !item.calendar && item.map) store.panel.tab = "map";
}
export function setPanelTab(tab) { store.panel.tab = tab; }
/** 다른 대화로 옮기면 이전 대화의 지도는 닫는다 (접어 둔 선택은 기억) */
export function resetPanel() { Object.assign(store.panel, { open: false, owner: null, items: [], active: 0, tab: "map" }); }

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
