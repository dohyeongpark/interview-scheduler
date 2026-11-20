// 설정 화면 (SPEC §6.5): 출발지·예산·여유 시간, Google 연결. 토큰 값은 서버가 보내지 않는다.
import { api } from "../api.js";
import { Icon } from "../components/common.js";
import { isLocalHost, loadGoogle, store, toast } from "../store.js";
import { mdhm } from "../util.js";

const { ref, reactive, computed, onMounted } = Vue;
const REASON = {
  ACCESS_DENIED: "Google 동의 화면에서 허용하지 않았습니다.", SCOPES_MISSING: "Gmail·Calendar 권한을 모두 체크해 주세요.",
  NO_REFRESH_TOKEN: "갱신 토큰을 받지 못했습니다. 다시 연결해 주세요.", INVALID_STATE: "연결 시간이 지났거나 잘못된 요청입니다. 다시 시도해 주세요.",
  TOKEN_EXCHANGE_FAILED: "Google 과 토큰을 바꾸지 못했습니다. 다시 시도해 주세요.", NO_CODE: "Google 응답에 인증 코드가 없습니다.",
};

export const SettingsView = {
  components: { Icon },
  props: { query: Object },
  setup(props) {
    const form = reactive({ home_address: "", budget_krw: "", arrival_buffer_min: 45, transfer_buffer_min: 10 });
    const saved = ref(null);
    const busy = ref(false);
    const candidates = ref([]);
    const warnings = ref([]);
    const banner = ref(null);
    const local = isLocalHost();

    async function load() {
      try {
        const s = (await api.get("/api/settings")).settings;
        saved.value = s;
        Object.assign(form, { home_address: s.home_address || "", budget_krw: s.budget_krw ?? "",
          arrival_buffer_min: s.arrival_buffer_min ?? 45, transfer_buffer_min: s.transfer_buffer_min ?? 10 });
      } catch (e) { toast(e.message); }
    }
    async function save(extra = {}) {
      busy.value = true; candidates.value = []; warnings.value = [];
      const body = { arrival_buffer_min: Number(form.arrival_buffer_min), transfer_buffer_min: Number(form.transfer_buffer_min),
        budget_krw: form.budget_krw === "" ? null : Number(form.budget_krw) };
      const addr = form.home_address.trim();
      const prevAddr = (saved.value && saved.value.home_address) || "";
      if (addr && (addr !== prevAddr || !(saved.value && saved.value.home_lat))) body.home_address = addr;
      else if (!addr && prevAddr) body.home_address = null;
      Object.assign(body, extra);
      try {
        const out = await api.put("/api/settings", body);
        saved.value = out.settings; warnings.value = out.warnings || [];
        toast("설정을 저장했습니다.");
      } catch (e) {
        if (e.code === "AMBIGUOUS_ADDRESS") candidates.value = e.extra.candidates || [];
        else toast(e.message);
      } finally { busy.value = false; }
    }
    const pick = (c) => { form.home_address = c.address || c.name; save({ home_address: form.home_address, home_lat: c.lat, home_lng: c.lng }); };

    onMounted(() => {
      load(); loadGoogle();
      const q = props.query || {};
      if (q.google === "connected") banner.value = ["ok", "Google 계정을 연결했습니다."];
      else if (q.google === "error") banner.value = ["bad", REASON[q.reason] || "Google 연결에 실패했습니다."];
    });

    const g = computed(() => store.google);
    return { form, saved, busy, candidates, warnings, banner, local, save, pick, g, mdhm };
  },
  template: `
  <section class="page" style="max-width:720px">
    <h1>설정</h1>
    <div v-if="banner" class="notice" :class="banner[0]" style="margin-bottom:16px">{{ banner[1] }}</div>

    <article class="card stack" style="margin-bottom:16px">
      <strong>출발지와 기본 조건</strong>
      <div class="field">
        <label for="home">출발지 (집 주소나 가까운 역)</label>
        <input id="home" class="input" v-model="form.home_address" placeholder="예: 반월당역" autocomplete="street-address">
        <span class="small muted" v-if="saved && saved.home_lat">좌표 확인됨 · 대화에서 출발지를 말하지 않으면 이 곳에서 출발합니다</span>
        <span class="small muted" v-else-if="saved && saved.home_address">좌표 미확인 · 동선을 찾을 때 다시 확인합니다</span>
      </div>
      <div v-if="candidates.length" class="stack">
        <div class="small muted">주소로 찾은 곳이 여러 곳입니다. 하나를 골라 주세요.</div>
        <button v-for="(c, i) in candidates" :key="i" class="chip" @click="pick(c)"><strong>{{ c.name }}</strong> <span class="muted small">{{ c.address }}</span></button>
      </div>
      <div class="grid2">
        <div class="field">
          <label for="budget">왕복 예산 (원)</label>
          <input id="budget" class="input" type="number" inputmode="numeric" min="0" step="1000" v-model="form.budget_krw" placeholder="비우면 예산 없음">
        </div>
        <div class="field">
          <label for="arr">도착 여유: {{ form.arrival_buffer_min }}분 전 도착</label>
          <input id="arr" type="range" min="30" max="60" step="5" v-model="form.arrival_buffer_min">
        </div>
        <div class="field">
          <label for="tr">환승 여유: {{ form.transfer_buffer_min }}분</label>
          <input id="tr" type="range" min="0" max="30" step="5" v-model="form.transfer_buffer_min">
        </div>
      </div>
      <div v-for="(w, i) in warnings" :key="i" class="notice warn small">{{ w }}</div>
      <div><button class="btn primary" :disabled="busy" @click="save()"><span v-if="busy" class="spin"></span>저장</button></div>
    </article>

    <article class="card stack">
      <div class="between"><strong>Google 계정 (Gmail 읽기 · Calendar 일정)</strong>
        <span v-if="g" class="badge" :class="g.status === 'CONNECTED' ? (g.expires_soon ? 'warn' : 'ok') : 'bad'">
          {{ g.status === 'CONNECTED' ? (g.expires_soon ? '곧 만료' : '연결됨') : '연결 안 됨' }}</span></div>
      <div v-if="g && g.status === 'CONNECTED'" class="small muted">
        연결 {{ mdhm(g.issued_at) }}<template v-if="g.expires_at"> · 만료 예정 {{ mdhm(g.expires_at) }} (테스트 모드는 7일)</template></div>
      <div v-if="g && g.expires_soon" class="notice warn small">연결이 곧 만료됩니다. 미리 다시 연결해 주세요.</div>
      <div v-if="g && g.status === 'CONNECTED' && g.calendar_category_ready === false" class="notice small">
        별도의 <strong>‘면접’</strong> 보조 캘린더로 일정을 분리 저장하려면 <strong>다시 연결</strong>을 한 번 눌러 Calendar 전체 권한을 허용해 주세요.
        (다시 연결 전에도 기본 캘린더에 카테고리·작성자 정보와 함께 저장됩니다.)
      </div>
      <div v-if="g && g.reason" class="small muted">{{ g.reason }}</div>
      <div v-if="local"><a class="btn" :class="g && g.status === 'CONNECTED' ? '' : 'primary'" href="/api/auth/google/start">
        {{ g && g.status === 'CONNECTED' ? '다시 연결' : 'Google 연결' }}</a></div>
      <div v-else class="notice small">Google 연결은 서버를 켠 PC 에서 <span class="mono">http://localhost:8000</span> 으로 열어 진행해 주세요.
        (Google 은 내부 IP 주소로 돌아오는 연결을 허용하지 않습니다.) 연결한 뒤에는 이 기기에서도 메일 검색을 쓸 수 있습니다.</div>
    </article>
  </section>`,
};
