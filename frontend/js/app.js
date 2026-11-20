// 진입점: 틀(왼쪽 메뉴 | 위쪽 탭 | 아래쪽 탭)과 해시 라우팅 (#/chat[/session], #/plans[/id], #/logs[/session], #/settings)
import { api } from "./api.js";
import { panelItems } from "./components/cards.js";
import { Icon } from "./components/common.js";
import { MapPanel } from "./components/panel.js";
import { currentSession, openPanel, removeSession, resetPanel, store, toast, toggleSide } from "./store.js";
import { ChatView } from "./views/chat.js";
import { LogsView } from "./views/logs.js";
import { PlansView } from "./views/plans.js";
import { SettingsView } from "./views/settings.js";

const { createApp, ref, computed, watch, onMounted, onBeforeUnmount } = Vue;

const NAV = [
  { key: "chat", label: "대화", icon: "chat" },
  { key: "plans", label: "계획", icon: "plan" },
  { key: "logs", label: "로그", icon: "log" },
  { key: "settings", label: "설정", icon: "gear" },
];

function parseHash() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [path, qs] = raw.split("?");
  const [page, arg] = path.split("/");
  return { page: NAV.some((n) => n.key === page) ? page : "chat", arg: arg ? decodeURIComponent(arg) : null,
    query: Object.fromEntries(new URLSearchParams(qs || "")) };
}

const App = {
  components: { Icon, MapPanel, ChatView, PlansView, LogsView, SettingsView },
  setup() {
    const route = ref(parseHash());
    const historyOpen = ref(false);
    const syncChat = () => {   // #/chat/<세션> 이면 그 대화를 연다 (새로고침해도 유지)
      if (route.value.page !== "chat") return;
      const id = route.value.arg;
      store.currentId = id && store.sessions.some((s) => s.id === id) ? id : null;
    };
    syncChat();
    const onHash = () => { route.value = parseHash(); historyOpen.value = false; syncChat(); window.scrollTo(0, 0); };
    const onKey = (e) => { if (e.key === "Escape" && historyOpen.value) historyOpen.value = false; };
    onMounted(() => { window.addEventListener("hashchange", onHash); window.addEventListener("keydown", onKey); });
    onBeforeUnmount(() => { window.removeEventListener("hashchange", onHash); window.removeEventListener("keydown", onKey); });
    watch(() => store.wide, (w) => { if (w) historyOpen.value = false; });

    const planId = computed(() => (route.value.page === "plans" && route.value.arg ? Number(route.value.arg) : null));
    const logSession = computed(() => (route.value.page === "logs" ? route.value.arg : null));
    const title = computed(() => (NAV.find((n) => n.key === route.value.page) || NAV[0]).label);

    // 이 대화에서 가장 최근 동선 답변의 지도 항목 (새로고침·지난 대화를 열어도 지도를 찾을 수 있게)
    function latestPlan() {
      const s = currentSession();
      if (!s) return null;
      for (let i = s.messages.length - 1; i >= 0; i--) {
        const m = s.messages[i];
        if (m.role === "ai" && m.response && m.response.kind === "plan") {
          const items = panelItems(m.response);
          return items.length ? { owner: `${s.id}:${m.run_id}`, items } : null;
        }
      }
      return null;
    }
    function syncPanel() {
      if (!store.wide) return;
      if (route.value.page === "chat") {
        if (store.panel.owner && !store.panel.owner.startsWith(`${store.currentId}:`)) resetPanel();
        const lp = latestPlan();
        if (lp && store.panel.owner !== lp.owner) openPanel(lp.owner, lp.items, 0, { auto: true });
      } else if (route.value.page !== "plans") {
        resetPanel();
      }
    }
    watch(() => store.currentId, () => { resetPanel(); syncPanel(); });   // 다른 대화로 옮기면 이전 지도는 닫고 그 대화의 지도를 연다
    watch(() => [store.wide, route.value.page], syncPanel);
    syncPanel();
    const reopen = computed(() => (store.wide && route.value.page === "chat" && !store.panel.open ? latestPlan() : null));
    function newChat() { store.currentId = null; historyOpen.value = false; location.hash = "#/chat"; }
    function openSession(id) { historyOpen.value = false; location.hash = `#/chat/${encodeURIComponent(id)}`; }
    async function deleteSession(s) {   // 이 브라우저의 대화 + 서버에 남은 맥락·실행 기록 (저장한 면접·계획은 그대로)
      if (!confirm(`'${s.title}' 대화를 삭제할까요?
저장한 면접·계획은 지워지지 않습니다.`)) return;
      const wasOpen = s.id === store.currentId;
      try { await api.del(`/api/chat/${encodeURIComponent(s.id)}`); } catch (e) { toast("서버 기록은 지우지 못했습니다: " + e.message); }
      removeSession(s.id);
      if (wasOpen && route.value.page === "chat") location.hash = "#/chat";
    }

    // 대화 탭으로 돌아오면 보던 대화를 그대로
    const navHref = (key) => (key === "chat" && store.currentId ? `#/chat/${encodeURIComponent(store.currentId)}` : `#/${key}`);
    return { route, planId, logSession, title, NAV, store, historyOpen, newChat, openSession, deleteSession, navHref, toggleSide, reopen, openPanel };
  },
  template: `
  <div class="shell">
    <aside class="side" :class="{ collapsed: store.ui.sideCollapsed }" aria-label="메뉴">
      <div class="side-top">
        <div class="brand"><span class="brand-mark">✦</span><span class="lbl">면접 이동 플래너</span></div>
        <button class="icon-btn" :aria-label="store.ui.sideCollapsed ? '메뉴 펴기' : '메뉴 접기'" :title="store.ui.sideCollapsed ? '메뉴 펴기' : '메뉴 접기'"
          @click="toggleSide"><Icon name="sidebar"/></button>
      </div>
      <button class="side-item" style="color:var(--text);font-weight:600" title="새 대화" @click="newChat"><Icon name="plus" :size="18"/><span class="lbl">새 대화</span></button>
      <nav class="side-nav">
        <a v-for="n in NAV" :key="n.key" :href="navHref(n.key)" :title="n.label" :class="{ on: route.page === n.key }"><Icon :name="n.icon" :size="18"/><span class="lbl">{{ n.label }}</span></a>
      </nav>
      <div class="side-label lbl">최근 대화</div>
      <div class="side-recent lbl">
        <div v-for="s in store.sessions" :key="s.id" class="side-row">
          <button class="side-item" :class="{ on: s.id === store.currentId && route.page === 'chat' }"
            :title="s.title" @click="openSession(s.id)">{{ s.title }}</button>
          <button class="side-del" aria-label="대화 삭제" title="대화 삭제" @click="deleteSession(s)"><Icon name="trash" :size="15"/></button>
        </div>
        <div v-if="!store.sessions.length" class="side-foot">아직 대화가 없습니다</div>
      </div>
      <div class="side-foot lbl">대화 내용은 이 브라우저에만 남습니다</div>
    </aside>

    <header class="topbar">
      <div class="brand"><span class="brand-mark">✦</span><span class="brand-full">면접 이동 플래너</span><span class="brand-page">{{ title }}</span></div>
      <nav class="top-tabs" aria-label="화면">
        <a v-for="n in NAV" :key="n.key" :href="navHref(n.key)" :class="{ on: route.page === n.key }">{{ n.label }}</a>
      </nav>
      <span class="spacer"></span>
      <button v-if="route.page === 'chat'" class="icon-btn" aria-label="최근 대화" title="최근 대화" @click="historyOpen = true"><Icon name="history"/></button>
      <button v-if="route.page === 'chat'" class="icon-btn" aria-label="새 대화" title="새 대화" @click="newChat"><Icon name="plus"/></button>
    </header>

    <div v-if="historyOpen" class="drawer-backdrop" @click.self="historyOpen = false">
      <aside class="drawer" role="dialog" aria-modal="true" aria-label="최근 대화">
        <header class="drawer-head">
          <strong>최근 대화</strong>
          <button class="icon-btn" aria-label="닫기" @click="historyOpen = false"><Icon name="x"/></button>
        </header>
        <div class="drawer-body">
          <button class="btn primary" style="width:100%" @click="newChat"><Icon name="plus" :size="18"/> 새 대화</button>
          <div class="drawer-list">
            <div v-for="s in store.sessions" :key="s.id" class="drawer-row">
              <button class="drawer-item" :class="{ on: s.id === store.currentId && route.page === 'chat' }"
                :title="s.title" @click="openSession(s.id)">{{ s.title }}</button>
              <button class="icon-btn" aria-label="대화 삭제" title="대화 삭제" @click.stop="deleteSession(s)"><Icon name="trash" :size="16"/></button>
            </div>
            <div v-if="!store.sessions.length" class="small muted" style="padding:16px 4px">아직 대화가 없습니다.</div>
          </div>
          <div class="small faint">대화 내용은 이 브라우저에만 남습니다</div>
        </div>
      </aside>
    </div>

    <main class="main">
      <ChatView v-if="route.page === 'chat'" :key="'chat'"/>
      <PlansView v-else-if="route.page === 'plans'" :plan-id="planId"/>
      <LogsView v-else-if="route.page === 'logs'" :session-id="logSession"/>
      <SettingsView v-else :query="route.query"/>
    </main>

    <MapPanel v-if="store.wide && (route.page === 'chat' || route.page === 'plans') && store.panel.open"/>
    <button v-if="reopen" class="btn map-reopen" @click="openPanel(reopen.owner, reopen.items, 0)">
      <Icon :name="reopen.items[0] && reopen.items[0].conflictsCount ? 'calendar' : 'map'" :size="16"/>
      {{ reopen.items[0] && reopen.items[0].conflictsCount ? '일정·지도 열기' : '지도 열기' }}
    </button>

    <nav class="bottom-tabs" aria-label="화면">
      <a v-for="n in NAV" :key="n.key" :href="navHref(n.key)" :class="{ on: route.page === n.key }"><Icon :name="n.icon"/>{{ n.label }}</a>
    </nav>
    <div v-if="store.toast" class="toast" role="status">{{ store.toast }}</div>
  </div>`,
};

createApp(App).mount("#app");
