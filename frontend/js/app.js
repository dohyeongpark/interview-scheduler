// 진입점: 틀(왼쪽 메뉴 | 위쪽 탭 | 아래쪽 탭)과 해시 라우팅 (#/chat[/session], #/plans[/id], #/logs[/session], #/settings)
import { Icon } from "./components/common.js";
import { store } from "./store.js";
import { ChatView } from "./views/chat.js";
import { LogsView } from "./views/logs.js";
import { PlansView } from "./views/plans.js";
import { SettingsView } from "./views/settings.js";

const { createApp, ref, computed, onMounted, onBeforeUnmount } = Vue;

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
  components: { Icon, ChatView, PlansView, LogsView, SettingsView },
  setup() {
    const route = ref(parseHash());
    const syncChat = () => {   // #/chat/<세션> 이면 그 대화를 연다 (새로고침해도 유지)
      if (route.value.page !== "chat") return;
      const id = route.value.arg;
      store.currentId = id && store.sessions.some((s) => s.id === id) ? id : null;
    };
    syncChat();
    const onHash = () => { route.value = parseHash(); syncChat(); window.scrollTo(0, 0); };
    onMounted(() => window.addEventListener("hashchange", onHash));
    onBeforeUnmount(() => window.removeEventListener("hashchange", onHash));

    const planId = computed(() => (route.value.page === "plans" && route.value.arg ? Number(route.value.arg) : null));
    const logSession = computed(() => (route.value.page === "logs" ? route.value.arg : null));
    const title = computed(() => (NAV.find((n) => n.key === route.value.page) || NAV[0]).label);

    function newChat() { store.currentId = null; location.hash = "#/chat"; }
    function openSession(id) { location.hash = `#/chat/${encodeURIComponent(id)}`; }

    // 대화 탭으로 돌아오면 보던 대화를 그대로
    const navHref = (key) => (key === "chat" && store.currentId ? `#/chat/${encodeURIComponent(store.currentId)}` : `#/${key}`);
    return { route, planId, logSession, title, NAV, store, newChat, openSession, navHref };
  },
  template: `
  <div class="shell">
    <aside class="side" aria-label="메뉴">
      <div class="brand"><span class="brand-mark">✦</span>면접 이동 플래너</div>
      <button class="side-item" style="color:var(--text);font-weight:600" @click="newChat"><Icon name="plus" :size="18"/> 새 대화</button>
      <nav class="side-nav">
        <a v-for="n in NAV" :key="n.key" :href="navHref(n.key)" :class="{ on: route.page === n.key }"><Icon :name="n.icon" :size="18"/>{{ n.label }}</a>
      </nav>
      <div class="side-label">최근 대화</div>
      <div class="side-recent">
        <button v-for="s in store.sessions" :key="s.id" class="side-item" :class="{ on: s.id === store.currentId && route.page === 'chat' }"
          :title="s.title" @click="openSession(s.id)">{{ s.title }}</button>
        <div v-if="!store.sessions.length" class="side-foot">아직 대화가 없습니다</div>
      </div>
      <div class="side-foot">대화 내용은 이 브라우저에만 남습니다</div>
    </aside>

    <header class="topbar">
      <div class="brand"><span class="brand-mark">✦</span><span>{{ title }}</span></div>
      <nav class="top-tabs" aria-label="화면">
        <a v-for="n in NAV" :key="n.key" :href="navHref(n.key)" :class="{ on: route.page === n.key }">{{ n.label }}</a>
      </nav>
      <span class="spacer"></span>
      <button v-if="route.page === 'chat'" class="icon-btn" aria-label="새 대화" title="새 대화" @click="newChat"><Icon name="plus"/></button>
    </header>

    <main class="main">
      <ChatView v-if="route.page === 'chat'" :key="'chat'"/>
      <PlansView v-else-if="route.page === 'plans'" :plan-id="planId"/>
      <LogsView v-else-if="route.page === 'logs'" :session-id="logSession"/>
      <SettingsView v-else :query="route.query"/>
    </main>

    <nav class="bottom-tabs" aria-label="화면">
      <a v-for="n in NAV" :key="n.key" :href="navHref(n.key)" :class="{ on: route.page === n.key }"><Icon :name="n.icon"/>{{ n.label }}</a>
    </nav>
    <div v-if="store.toast" class="toast" role="status">{{ store.toast }}</div>
  </div>`,
};

createApp(App).mount("#app");
