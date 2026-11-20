// 답변 카드: 응답 kind 마다 다르게 그린다 (SPEC §6.5). 계산·판정은 서버가 했고 화면은 보여 주기만 한다.
import { api } from "../api.js";
import { openPanel, store, toast } from "../store.js";
import { daysUntil, hm, mdhm, parseDate, won } from "../util.js";
import { BookingLink, Icon, Md } from "./common.js";
import { ConflictCalendar, calendarFromOption } from "./conflict_calendar.js";
import { RouteMap } from "./map.js";

const { ref, computed } = Vue;


export const KIND_TITLE = { SAME_DAY: "당일 이동", OVERNIGHT: "전날 이동 + 1박", BUDGET: "저렴한 안" };
const MODE = { TRAIN: "열차", EXPRESS_BUS: "고속버스", INTERCITY_BUS: "시외버스", CITY: "시내" };
/** 카드 제목: 같은 도시 안 이동은 "시내 이동", 그 밖은 안 종류 */
export const cardTitle = (c) => (String(c.route || "").startsWith("CITY") ? "시내 이동" : (KIND_TITLE[c.kind] || c.kind));
export const routeText = (r) => {
  const [mode, ...rest] = String(r || "").split(" ");
  return `${MODE[mode] || mode} ${rest.join(" ")}`.trim();
};

/** 오른쪽 분할 패널에 올릴 항목 (지도·일정 충돌 비교) */
export const panelItems = (response) => [response.recommended, ...(response.others || [])]
  .filter((c) => c && (c.map || (response.interview && response.interview.start_at)))
  .map((c) => {
    const calendar = calendarFromOption(c, response);
    return {
      id: c.option_id, title: cardTitle(c), subtitle: routeText(c.route),
      map: c.map || null, calendar,
      conflictsCount: (c.overlapping_events || []).length,
    };
  });
const FIELD = { company: "회사", start_at: "시작", end_at: "종료", location_name: "장소", address: "주소",
  dress_code: "복장", items_to_bring: "준비물", notes: "메모" };
const show = (v) => {
  if (v === null || v === undefined || v === "") return null;
  if (Array.isArray(v)) return v.length ? v.join(", ") : null;
  if (typeof v === "string" && /^\d{4}-\d\d-\d\dT/.test(v) && parseDate(v)) return mdhm(v);
  return String(v);
};

/** 동선 안 카드 (SPEC §6.5, 사용 후 수정 2026-11-19) — 판단에 필요한 것만:
 *  당일 이동·추천·예산·편도·겹침 배지, 집 출발 → 면접장 도착, 귀가 집 도착, 왕복(편도) 비용, 조회 링크, 앞뒤 대안, 저장.
 *  도착 기준·예산 설명·메모·예매 기한은 답변 문장과 계획 화면에 있다. 이동 동선은 지도(작업 ④)에서 본다. */
export const OptionCard = {
  components: { BookingLink, Icon, RouteMap, ConflictCalendar },
  props: { card: Object, calendar: Object, rec: Boolean, selected: Boolean, inlineMap: Boolean, sessionId: String, interviewId: Number },
  emits: ["send", "select", "conflict"],
  setup(p) {
    const mapOpen = ref(false);   // 지도는 펼칠 때 만든다 (접힌 곳에서는 크기가 0이라 지도가 깨짐)
    const onToggle = (e) => { if (e.target.open) mapOpen.value = true; };
    const saving = ref(false);
    const saved = ref(null);
    const ret = computed(() => p.card.return || {});
    const oneWay = computed(() => ret.value.status === "NOT_NEEDED");
    const overnight = computed(() => p.card.kind === "OVERNIGHT");
    const budget = computed(() => p.card.budget || {});
    const budgetBadge = computed(() => ({ WITHIN: ["ok", "예산 안"], OVER: ["bad", "예산 초과"], PENDING: ["warn", "예산 판단 보류"] }[budget.value.status]));
    const overlaps = computed(() => p.card.overlapping_events || []);
    const movingOverlaps = computed(() => overlaps.value.filter((e) => e.while_moving));
    const savedConflicts = computed(() => (saved.value && saved.value.schedule_conflicts) || []);
    async function save() {
      if (!p.interviewId) return toast("면접 정보가 아직 없어 저장할 수 없습니다.");
      saving.value = true;
      try {
        saved.value = await api.post("/api/plans", { session_id: p.sessionId, interview_id: p.interviewId, route_option_id: p.card.option_id });
        toast("계획에 저장했습니다.");
      } catch (e) { toast(e.message); } finally { saving.value = false; }
    }
    return { ret, oneWay, overnight, budget, budgetBadge, overlaps, movingOverlaps, savedConflicts, save, saving, saved, mapOpen, onToggle, store, cardTitle, routeText, won };
  },
  template: `
  <article class="card opt" :class="{ rec, sel: selected }" @click="$emit('select')">
    <div>
      <div class="row">
        <span class="opt-title">{{ cardTitle(card) }}</span>
        <span v-if="rec" class="badge accent">추천</span>
        <span v-if="budgetBadge" class="badge" :class="budgetBadge[0]">{{ budgetBadge[1] }}</span>
        <span v-if="card.variant === 'CHEAPER_CLASS'" class="badge info">저렴한 등급</span>
        <span v-if="oneWay" class="badge info">편도</span>
        <span v-if="movingOverlaps.length" class="badge bad">일정 조정 필요</span>
        <span v-else-if="overlaps.length" class="badge warn">일정 겹침 {{ overlaps.length }}</span>
      </div>
      <div class="muted small">{{ routeText(card.route) }}</div>
    </div>

    <div class="legs">
      <div class="leg">
        <div class="k">{{ overnight ? '전날 가는 편' : '가는 편' }} · {{ card.outbound.service }}</div>
        <div class="v t">집 {{ card.outbound.home_depart }} 출발 → {{ overnight ? '숙소 근처' : '면접장' }} {{ card.outbound.venue_arrive }} 도착</div>
      </div>
      <div class="leg">
        <template v-if="oneWay">
          <div class="k">귀가편</div><div class="v muted">편도 — 귀가편 없음</div>
          <button class="btn sm ghost" style="padding-left:0" @click="$emit('send', '왕복으로 봐줘')">왕복으로 보기</button>
        </template>
        <template v-else-if="ret.service">
          <div class="k">귀가편 · {{ ret.service }}</div><div class="v t">집 {{ ret.home_arrive }} 도착</div>
        </template>
        <template v-else-if="ret.status === 'END_UNKNOWN'">
          <div class="k">귀가편</div><div class="v muted">면접 종료 시각 미확인</div>
        </template>
        <template v-else><div class="k">귀가편</div><div class="v" style="color:var(--bad)">당일 귀가편 없음</div></template>
      </div>
    </div>

    <div class="cost"><span class="muted small">{{ oneWay ? '편도' : '왕복' }}</span>
      <span class="num">{{ won(card.cost && card.cost.round_trip_krw) }}</span>
      <button v-if="store.wide && card.map" class="btn sm ghost map-btn" :class="{ on: selected }" @click.stop="$emit('select')">
        <Icon name="map" :size="16"/>{{ selected ? '지도에 표시 중' : '지도에서 보기' }}</button>
      <span v-if="overnight && budget.lodging_cap_krw > 0" class="small muted">숙소 1박 {{ won(budget.lodging_cap_krw) }} 이하</span></div>

    <div class="links" v-if="card.links && card.links.length">
      <BookingLink v-for="(lk, i) in card.links" :key="i" :link="lk" :leg="lk.leg"/>
    </div>

    <details v-if="inlineMap && card.map" class="map-details" @toggle="onToggle">
      <summary class="small row" style="color:var(--accent);font-weight:600">이동 동선 지도 <Icon class="chev" name="chev" :size="14"/></summary>
      <div style="margin-top:8px"><RouteMap v-if="mapOpen" :map="card.map"/></div>
    </details>

    <details v-if="card.alternatives && card.alternatives.length">
      <summary class="small muted row">앞뒤 대안 편 {{ card.alternatives.length }}개 <Icon class="chev" name="chev" :size="14"/></summary>
      <div class="small" v-for="(a, i) in card.alternatives" :key="i" style="margin-top:4px">
        {{ a.service }} · 집 {{ a.home_depart }} → {{ overnight ? '숙소 근처' : '면접장' }} {{ a.venue_arrive }}
        <span class="badge" :class="a.ok ? 'ok' : 'bad'">{{ a.ok ? '기준 충족' : '기준 넘음' }}</span>
      </div>
    </details>
    <div v-if="movingOverlaps.length" class="notice warn small between">
      <span>기존 일정과 이동 시간이 겹칩니다. 일정을 옮기거나 다른 동선을 골라 주세요.</span>
      <button v-if="store.wide && calendar" class="btn sm" @click.stop="$emit('conflict')">
        <Icon name="calendar" :size="15"/> 충돌 비교 보기</button>
    </div>
    <details v-if="overlaps.length" :open="movingOverlaps.length > 0">
      <summary class="small row" style="color:var(--warn)">겹치는 일정 보기 <Icon class="chev" name="chev" :size="14"/></summary>
      <div v-for="(e, i) in overlaps" :key="i" class="small muted" style="margin-top:4px">{{ e.message || e.title }}</div>
      <div v-if="!store.wide && calendar" style="margin-top:10px"><ConflictCalendar :calendar="calendar" compact/></div>
      <button v-else-if="store.wide && calendar && !movingOverlaps.length" class="btn sm" style="margin-top:8px" @click.stop="$emit('conflict')">
        <Icon name="calendar" :size="15"/> 오른쪽에서 일정 비교</button>
    </details>

    <div class="row">
      <button v-if="!saved" class="btn primary" :disabled="saving" @click="save">
        <span v-if="saving" class="spin"></span>이 안으로 계획 저장</button>
      <template v-else>
        <span class="badge ok">저장됨</span>
        <span v-if="saved.calendar_sync && saved.calendar_sync.synced" class="badge accent">캘린더 동기화됨</span>
        <a class="btn sm" :href="'#/plans/' + saved.plan.id">계획 보기</a>
      </template>
    </div>
    <div v-if="savedConflicts.length" class="notice warn small">저장한 계획이 기존 일정 {{ savedConflicts.length }}건과 겹칩니다. 계획 보기에서 확인하세요.</div>
    <div v-if="saved && saved.warnings && saved.warnings.length" class="small muted">
      <div v-for="(w, i) in saved.warnings" :key="i">· {{ w }}</div></div>
  </article>`,
};

/** 추출 결과 확인 카드 — 필드마다 원문 인용, 없으면 "원문에 없음" */
export const NoticeCard = {
  props: { res: Object, sessionId: String, interviewId: Number, noticeInput: Object },
  setup(p) {
    const busy = ref(false);
    const confirmed = ref(false);
    const rows = computed(() => Object.entries(FIELD).map(([k, label]) => ({
      k, label, value: show((p.res.draft || {})[k]), quote: (p.res.source_quotes || {})[k],
    })));
    async function confirm() {
      if (!p.interviewId) return;
      busy.value = true;
      try {
        await api.patch(`/api/interviews/${p.interviewId}`, { confirm: true, session_id: p.sessionId });
        confirmed.value = true; toast("면접 정보를 확인했습니다.");
      } catch (e) { toast(e.message); } finally { busy.value = false; }
    }
    return { rows, confirm, busy, confirmed };
  },
  template: `
  <article class="card stack">
    <div v-if="noticeInput && noticeInput.warnings && noticeInput.warnings.length" class="notice warn">
      <div><div v-for="(w, i) in noticeInput.warnings" :key="i" class="small">{{ w }}</div></div>
    </div>
    <template v-if="res.notice_type === 'CONFIRMED' || !res.text">
      <div class="between"><strong>안내에서 찾은 면접 정보</strong>
        <span class="badge" :class="confirmed ? 'ok' : 'warn'">{{ confirmed ? '확인됨' : '확인 전' }}</span></div>
      <dl class="kv">
        <template v-for="r in rows" :key="r.k">
          <dt>{{ r.label }}</dt>
          <dd><span v-if="r.value">{{ r.value }}</span><span v-else class="faint">원문에 없음</span>
            <div v-if="r.quote && r.value" class="quote">“{{ r.quote }}”</div></dd>
        </template>
      </dl>
      <div v-if="res.unverified_quotes && res.unverified_quotes.length" class="notice warn small">
        원문에서 확인하지 못한 값이 있어 비워 두었습니다: {{ res.unverified_quotes.join(', ') }}</div>
      <div class="row" v-if="interviewId && !confirmed">
        <button class="btn primary" :disabled="busy" @click="confirm">면접 정보 확인</button>
        <span class="small muted">틀린 값은 계획 화면의 면접 정보에서 고칠 수 있습니다</span>
      </div>
    </template>
    <div v-else class="muted">{{ res.text }}</div>
  </article>`,
};

/** 변경 안내 — 이전 → 새 값, 예매한 표 경고, "변경 반영" */
export const ChangeCard = {
  props: { res: Object, sessionId: String },
  emits: ["send"],
  setup(p) {
    const busy = ref(false);
    const out = ref(null);
    async function apply() {
      busy.value = true;
      try {
        out.value = await api.patch(`/api/interviews/${p.res.interview_id}`, { session_id: p.sessionId, apply_change: true });
        toast("면접 정보를 바꿨습니다.");
      } catch (e) { toast(e.message); } finally { busy.value = false; }
    }
    return { busy, out, apply, show };
  },
  template: `
  <article class="card stack">
    <div class="between"><strong>{{ res.company || '면접' }} 변경 안내</strong>
      <span class="badge" :class="out ? 'ok' : 'warn'">{{ out ? '반영됨' : '반영 전' }}</span></div>
    <div v-for="(c, i) in res.changes" :key="i">
      <div class="small muted">{{ c.label }}</div>
      <div class="diff"><span class="old">{{ show(c.old) || '없음' }}</span> → <strong>{{ show(c.new) || '없음' }}</strong></div>
    </div>
    <div v-if="res.booked_plans && res.booked_plans.length" class="notice warn small">
      이미 예매한 승차권이 있습니다. 변경·취소가 필요합니다.</div>
    <div class="row" v-if="!out">
      <button class="btn primary" :disabled="busy" @click="apply">변경 반영</button>
      <span class="small muted">반영 전에는 저장된 면접이 바뀌지 않습니다</span>
    </div>
    <template v-else>
      <div v-for="(w, i) in out.warnings" :key="i" class="small muted">{{ w }}</div>
      <div class="row" v-if="out.replan_suggested">
        <button class="chip" @click="$emit('send', '바뀐 일정으로 동선 다시 찾아줘')">바뀐 일정으로 동선 다시 찾기</button>
      </div>
    </template>
  </article>`,
};

/** 한 답변 블록: 문장 + kind 별 카드 */
export const AnswerBlock = {
  components: { Md, OptionCard, NoticeCard, ChangeCard, Icon, RouteMap },
  props: { msg: Object, sessionId: String },
  emits: ["send"],
  setup(p) {
    const r = computed(() => p.msg.response || {});
    const cards = computed(() => (r.value.recommended ? [r.value.recommended, ...(r.value.others || [])] : []));
    // PC: 카드를 누르면 오른쪽 분할 패널에 그 카드의 지도를 연다
    const owner = computed(() => `${p.sessionId}:${p.msg.run_id}`);
    const items = computed(() => panelItems(r.value));
    const isSelected = (c) => store.wide && store.panel.open && store.panel.owner === owner.value
      && (items.value[store.panel.active] || {}).id === c.option_id;
    function select(c, tab = null) {
      if (!store.wide || (!c.map && !items.value.length)) return;
      const idx = items.value.findIndex((x) => x.id === c.option_id);
      if (idx < 0) return;
      openPanel(owner.value, items.value, idx, { tab });
    }
    const calendarOf = (c) => (items.value.find((x) => x.id === c.option_id) || {}).calendar || null;
    const sources = computed(() => (r.value.evidence || []).filter((e) => e.ok).map((e) => e.source));
    return { r, cards, sources, mdhm, routeText, store, isSelected, select, calendarOf };
  },
  template: `
  <div class="stack">
    <Md v-if="msg.kind !== 'ask'" :text="msg.answer"/>

    <template v-if="msg.kind === 'plan'">
      <div class="options" :class="{ many: cards.length > 1 && !store.wide }">
        <OptionCard v-for="(c, i) in cards" :key="c.option_id" :card="c" :calendar="calendarOf(c)" :rec="i === 0"
          :selected="isSelected(c)" :inline-map="!store.wide"
          :session-id="sessionId" :interview-id="msg.interview_id"
          @select="select(c, 'map')" @conflict="select(c, 'conflict')" @send="$emit('send', $event)"/>
      </div>
    </template>

    <NoticeCard v-else-if="msg.kind === 'notice'" :res="r" :session-id="sessionId" :interview-id="msg.interview_id"
      :notice-input="msg.notice_input"/>
    <ChangeCard v-else-if="msg.kind === 'change'" :res="r" :session-id="sessionId" @send="$emit('send', $event)"/>

    <article v-else-if="msg.kind === 'saved' && r.ok" class="card stack">
      <div class="between">
        <div>
          <div class="opt-title">{{ r.option_title || '이동 계획' }}</div>
          <div class="small muted">{{ routeText(r.route) }}<template v-if="r.outbound_service"> · {{ r.outbound_service }}</template></div>
        </div>
        <div class="row">
          <span class="badge ok">{{ r.already_saved ? '저장됨 (갱신)' : '저장됨' }}</span>
          <span v-if="r.calendar_sync && r.calendar_sync.synced" class="badge accent">{{ r.calendar_sync.backend || '캘린더' }} 동기화됨</span>
          <span v-else-if="r.calendar_sync" class="badge warn">캘린더 동기화 실패</span>
        </div>
      </div>
      <div v-if="r.deleted_conflicts && r.deleted_conflicts.length" class="notice ok small">
        기존 충돌 일정 {{ r.deleted_conflicts.length }}건 삭제됨:
        {{ r.deleted_conflicts.map((d) => d.title).join(', ') }}
      </div>
      <div v-else-if="r.delete_error" class="notice warn small">
        기존 충돌 일정 삭제 실패: {{ r.delete_error }}
      </div>
      <div v-if="r.calendar_sync && r.calendar_sync.synced" class="small muted">
        카테고리: <strong>{{ r.calendar_sync.category || '면접' }}</strong> · 작성자: <strong>{{ r.calendar_sync.author || '면접 일정 에이전트' }}</strong>
      </div>
      <div v-if="r.calendar_sync && r.calendar_sync.synced && !r.calendar_sync.dedicated_calendar && String(r.calendar_sync.backend || '').includes('Google')" class="small muted">
        별도의 ‘면접’ 보조 캘린더로 분리 저장하려면 <a href="#/settings">설정에서 Google 다시 연결</a>을 한 번 진행해 주세요.
      </div>
      <div v-if="r.calendar_sync && !r.calendar_sync.synced && r.calendar_sync.error_message" class="notice warn small">
        {{ r.calendar_sync.error_message }}</div>
      <div v-for="(w, i) in r.warnings || []" :key="i" class="small muted">· {{ w }}</div>
      <div class="row">
        <a class="btn primary sm" :href="'#/plans/' + r.plan_id">계획 보기</a>
      </div>
    </article>

    <article v-else-if="msg.kind === 'ask'" class="card stack">
      <div v-for="(q, i) in r.questions" :key="i">{{ q }}</div>
      <div v-if="r.candidates && r.candidates.length" class="stack">
        <div class="small muted">{{ r.role === 'venue_geocode' ? '면접 장소' : '장소' }}로 찾은 곳이 여러 곳입니다. 어느 곳인가요?</div>
        <button v-for="(c, i) in r.candidates" :key="i" class="chip" @click="$emit('send', c.address || c.name)">
          <strong>{{ c.name }}</strong> <span class="muted small">{{ c.address }}</span></button>
      </div>
      <div v-if="r.interviews && r.interviews.length" class="stack">
        <button v-for="iv in r.interviews" :key="iv.id" class="chip"
          @click="$emit('send', (iv.company || '면접') + ' ' + mdhm(iv.start_at))">
          <strong>{{ iv.company || '면접' }}</strong> <span class="muted small">{{ mdhm(iv.start_at) }} · {{ iv.address }}</span></button>
      </div>
    </article>

    <article v-else-if="msg.kind === 'blocked'" class="notice bad">
      <div><strong>지금은 조회할 수 없습니다</strong>
        <div class="small">{{ r.hint }} 설정을 확인해 주세요 ({{ r.code }}).</div>
        <a v-if="r.tool === 'search_interview_mails'" class="btn sm" href="#/settings" style="margin-top:8px">Google 연결하러 가기</a></div>
    </article>

    <article v-else-if="msg.kind === 'unsatisfied'" class="card stack">
      <strong>조건을 모두 지키는 안이 없습니다</strong>
      <div v-if="r.relax && r.relax.length"><div class="small muted">이렇게 바꾸면 가능합니다</div>
        <div v-for="(x, i) in r.relax" :key="i">· {{ x }}</div></div>
    </article>

    <article v-else-if="msg.kind === 'mails'" class="card stack">
      <strong>찾은 면접 메일 {{ (r.mails || []).length }}통</strong>
      <div v-if="!(r.mails || []).length" class="muted small">면접 안내로 보이는 메일이 없습니다. 안내 내용을 붙여 넣어 주셔도 됩니다.</div>
      <div v-for="(m, i) in r.mails" :key="m.message_id" class="between">
        <div style="min-width:0"><div>{{ i + 1 }}. {{ m.subject }}</div><div class="small muted">{{ m.sender }} · {{ mdhm(m.received_at) }}</div></div>
        <span class="row" style="gap:4px">
          <span v-if="m.source === 'unsure'" class="badge warn" title="면접 메일인지 확실하지 않아 남겼습니다">확실하지 않음</span>
          <span v-else-if="m.label" class="badge accent">{{ m.label }}</span>
          <span v-if="m.processed" class="badge">처리함</span>
        </span>
      </div>
      <details v-if="r.dropped && r.dropped.length">
        <summary class="small muted row">면접과 관계없어 보이는 메일 {{ r.dropped.length }}통 <Icon class="chev" name="chev" :size="14"/></summary>
        <div v-for="m in r.dropped" :key="m.message_id" style="margin-top:8px">
          <div class="small">{{ m.subject }}</div>
          <div class="small faint">{{ m.sender }} · {{ m.reason }}</div>
        </div>
      </details>
      <div v-if="(r.mails || []).length" class="small faint">메일을 번호로 골라 등록하는 기능은 준비 중입니다. 메일 본문을 붙여 넣어 주세요.</div>
    </article>

    <article v-else-if="msg.kind === 'error'" class="notice bad">답변을 만드는 중 문제가 생겼습니다. 다시 보내 주세요.</article>

    <details v-if="r.excluded && r.excluded.length">
      <summary class="small muted row">비교에서 뺀 안 {{ r.excluded.length }}개 <Icon class="chev" name="chev" :size="14"/></summary>
      <div v-for="(x, i) in r.excluded" :key="i" class="small muted">· {{ x }}</div>
    </details>
    <div v-if="sources.length" class="small faint">출처: {{ [...new Set(sources)].join(', ') }}</div>
  </div>`,
};
