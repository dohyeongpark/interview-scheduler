// 답변 카드: 응답 kind 마다 다르게 그린다 (SPEC §6.5). 계산·판정은 서버가 했고 화면은 보여 주기만 한다.
import { api } from "../api.js";
import { toast } from "../store.js";
import { daysUntil, hm, mdhm, parseDate, won } from "../util.js";
import { BookingLink, Icon, Md } from "./common.js";

const { ref, computed } = Vue;

export const KIND_TITLE = { SAME_DAY: "당일 이동", OVERNIGHT: "전날 이동 + 1박", BUDGET: "저렴한 안" };
const MODE = { TRAIN: "열차", EXPRESS_BUS: "고속버스", INTERCITY_BUS: "시외버스" };
export const routeText = (r) => {
  const [mode, ...rest] = String(r || "").split(" ");
  return `${MODE[mode] || mode} ${rest.join(" ")}`.trim();
};
const FIELD = { company: "회사", start_at: "시작", end_at: "종료", location_name: "장소", address: "주소",
  dress_code: "복장", items_to_bring: "준비물", notes: "메모" };
const show = (v) => {
  if (v === null || v === undefined || v === "") return null;
  if (Array.isArray(v)) return v.length ? v.join(", ") : null;
  if (typeof v === "string" && /^\d{4}-\d\d-\d\dT/.test(v) && parseDate(v)) return mdhm(v);
  return String(v);
};

/** 동선 안 카드 — 가는 편·귀가편, 비용·예산, 대안, 겹치는 일정, 예약 링크, 타임라인, 저장 */
export const OptionCard = {
  components: { BookingLink, Icon },
  props: { card: Object, rec: Boolean, booking: Object, sessionId: String, interviewId: Number },
  emits: ["send"],
  setup(p) {
    const saving = ref(false);
    const saved = ref(null);
    const ret = computed(() => p.card.return || {});
    const oneWay = computed(() => ret.value.status === "NOT_NEEDED");
    const budget = computed(() => p.card.budget || {});
    const budgetBadge = computed(() => ({ WITHIN: ["ok", "예산 안"], OVER: ["bad", "예산 초과"], PENDING: ["warn", "판단 보류"] }[budget.value.status]));
    const timeline = computed(() => [...(p.card.timeline_outbound || []), ...(p.card.timeline_return || [])]);
    const due = computed(() => p.booking ? daysUntil(p.booking.due_date) : null);
    async function save() {
      if (!p.interviewId) return toast("면접 정보가 아직 없어 저장할 수 없습니다.");
      saving.value = true;
      try {
        const out = await api.post("/api/plans", { session_id: p.sessionId, interview_id: p.interviewId, route_option_id: p.card.option_id });
        saved.value = out;
        toast("계획에 저장했습니다.");
      } catch (e) { toast(e.message); } finally { saving.value = false; }
    }
    return { ret, oneWay, budget, budgetBadge, timeline, due, save, saving, saved, KIND_TITLE, routeText, won, hm };
  },
  template: `
  <article class="card opt" :class="{ rec }">
    <div class="opt-head">
      <div>
        <div class="row">
          <span class="opt-title">{{ KIND_TITLE[card.kind] || card.kind }}</span>
          <span v-if="rec" class="badge accent">추천</span>
          <span v-if="card.variant === 'CHEAPER_CLASS'" class="badge info">저렴한 등급</span>
          <span v-if="oneWay" class="badge info">편도</span>
        </div>
        <div class="muted small">{{ routeText(card.route) }}</div>
      </div>
      <span v-if="budgetBadge" class="badge" :class="budgetBadge[0]">{{ budgetBadge[1] }}</span>
    </div>

    <div class="legs">
      <div class="leg">
        <div class="k">가는 편 · {{ card.outbound.service }}</div>
        <div class="v t">집 {{ card.outbound.home_depart }} 출발 → 면접장 {{ card.outbound.venue_arrive }} 도착</div>
        <div class="small muted" v-if="card.kind !== 'OVERNIGHT'">도착 기준 {{ card.outbound.deadline }} · 여유 {{ card.outbound.slack_min }}분</div>
        <div class="small muted" v-if="card.lodging_depart_by">면접 당일 숙소에서 늦어도 {{ hm(card.lodging_depart_by) }} 출발</div>
      </div>
      <div class="leg">
        <template v-if="oneWay">
          <div class="k">귀가편</div>
          <div class="v">편도로 계산했습니다</div>
          <button class="btn sm ghost" style="padding-left:0" @click="$emit('send', '왕복으로 봐줘')">왕복으로 보기</button>
        </template>
        <template v-else-if="ret.service">
          <div class="k">귀가편 · {{ ret.service }}</div>
          <div class="v t">집 {{ ret.home_arrive }} 도착</div>
        </template>
        <template v-else-if="ret.status === 'END_UNKNOWN'">
          <div class="k">귀가편</div><div class="v">종료 시각 미확인</div>
          <div class="small muted">요금은 대표 요금으로 넣었습니다</div>
        </template>
        <template v-else><div class="k">귀가편</div><div class="v" style="color:var(--bad)">당일 귀가편 없음</div></template>
      </div>
    </div>

    <div>
      <div class="cost"><span class="muted small">{{ oneWay ? '편도' : '왕복' }}</span>
        <span class="num">{{ won(card.cost && card.cost.round_trip_krw) }}</span></div>
      <div class="small muted" v-if="budget.status === 'WITHIN' && !(budget.lodging_cap_krw > 0)">예산 {{ won(budget.budget_krw) }} · {{ won(budget.budget_krw - budget.round_trip_krw) }} 남음</div>
      <div class="small muted" v-else-if="budget.status !== 'NO_BUDGET'">{{ budget.message }}</div>
      <div class="small" v-if="budget.lodging_cap_krw > 0">숙소는 1박 {{ won(budget.lodging_cap_krw) }} 이하로 찾으세요</div>
    </div>

    <div v-if="card.overlapping_events && card.overlapping_events.length" class="notice warn">
      <div><strong>겹치는 일정</strong>
        <div v-for="(e, i) in card.overlapping_events" :key="i" class="small">{{ e.message || e.title }}</div></div>
    </div>
    <div v-if="card.notes && card.notes.length" class="small muted">
      <div v-for="(n, i) in card.notes" :key="i">· {{ n }}</div>
    </div>

    <div class="links" v-if="card.links && card.links.length">
      <BookingLink v-for="(lk, i) in card.links" :key="i" :link="lk" :leg="lk.leg"/>
    </div>
    <div v-if="booking && rec" class="notice small" :class="due < 0 ? 'bad' : due <= 3 ? 'warn' : ''">
      <div>{{ booking.text }} · <strong>{{ due < 0 ? '기한이 지났으니 바로 예매하세요' : due === 0 ? '오늘까지' : due + '일 남음' }}</strong>
        <div class="muted">잔여석은 예약 화면에서 확인하세요</div></div>
    </div>

    <details v-if="card.alternatives && card.alternatives.length">
      <summary class="small muted row">앞뒤 대안 편 {{ card.alternatives.length }}개 <Icon class="chev" name="chev" :size="14"/></summary>
      <div class="small" v-for="(a, i) in card.alternatives" :key="i" style="margin-top:4px">
        {{ a.service }} · 집 {{ a.home_depart }} → 면접장 {{ a.venue_arrive }}
        <span class="badge" :class="a.ok ? 'ok' : 'bad'">{{ a.ok ? '기준 충족' : '기준 넘음' }}</span>
      </div>
    </details>
    <details v-if="timeline.length">
      <summary class="small muted row">시간표 펼치기 <Icon class="chev" name="chev" :size="14"/></summary>
      <ul class="timeline">
        <li v-for="(s, i) in timeline" :key="i" :class="s.kind"><span class="tm">{{ hm(s.start_at) }}</span>
          <span>{{ s.label }}<span v-if="s.duration_min" class="faint"> · {{ s.duration_min }}분</span></span></li>
      </ul>
    </details>

    <div class="row">
      <button v-if="!saved" class="btn primary" :disabled="saving" @click="save">
        <span v-if="saving" class="spin"></span>이 안으로 계획 저장</button>
      <template v-else>
        <span class="badge ok">저장됨</span>
        <a class="btn sm" :href="'#/plans/' + saved.plan.id">계획 보기</a>
        <span v-for="(w, i) in saved.warnings" :key="i" class="small muted">{{ w }}</span>
      </template>
    </div>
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
  components: { Md, OptionCard, NoticeCard, ChangeCard, Icon },
  props: { msg: Object, sessionId: String },
  emits: ["send"],
  setup(p) {
    const r = computed(() => p.msg.response || {});
    const cards = computed(() => (r.value.recommended ? [r.value.recommended, ...(r.value.others || [])] : []));
    const sources = computed(() => (r.value.evidence || []).filter((e) => e.ok).map((e) => e.source));
    return { r, cards, sources, mdhm };
  },
  template: `
  <div class="stack">
    <Md :text="msg.answer"/>

    <template v-if="msg.kind === 'plan'">
      <div class="options" :class="{ many: cards.length > 1 }">
        <OptionCard v-for="(c, i) in cards" :key="c.option_id" :card="c" :rec="i === 0" :booking="r.booking"
          :session-id="sessionId" :interview-id="msg.interview_id" @send="$emit('send', $event)"/>
      </div>
    </template>

    <NoticeCard v-else-if="msg.kind === 'notice'" :res="r" :session-id="sessionId" :interview-id="msg.interview_id"
      :notice-input="msg.notice_input"/>
    <ChangeCard v-else-if="msg.kind === 'change'" :res="r" :session-id="sessionId" @send="$emit('send', $event)"/>

    <article v-else-if="msg.kind === 'ask'" class="card stack">
      <div v-for="(q, i) in r.questions" :key="i">{{ q }}</div>
      <div v-if="r.candidates && r.candidates.length" class="stack">
        <div class="small muted">어느 곳인가요?</div>
        <button v-for="(c, i) in r.candidates" :key="i" class="chip" @click="$emit('send', c.address || c.name)">
          <strong>{{ c.name }}</strong> <span class="muted small">{{ c.address }}</span></button>
      </div>
      <div v-if="r.interviews && r.interviews.length" class="stack">
        <div v-for="iv in r.interviews" :key="iv.id" class="small">· {{ iv.company || '면접' }} {{ mdhm(iv.start_at) }} {{ iv.address }}</div>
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
      <div v-for="(m, i) in r.mails" :key="m.message_id" class="between">
        <div style="min-width:0"><div>{{ i + 1 }}. {{ m.subject }}</div><div class="small muted">{{ m.sender }} · {{ mdhm(m.received_at) }}</div></div>
        <span v-if="m.processed" class="badge">처리함</span>
      </div>
      <div class="small faint">메일을 번호로 골라 등록하는 기능은 준비 중입니다. 메일 본문을 붙여 넣어 주세요.</div>
    </article>

    <article v-else-if="msg.kind === 'error'" class="notice bad">답변을 만드는 중 문제가 생겼습니다. 다시 보내 주세요.</article>

    <details v-if="r.excluded && r.excluded.length">
      <summary class="small muted row">비교에서 뺀 안 {{ r.excluded.length }}개 <Icon class="chev" name="chev" :size="14"/></summary>
      <div v-for="(x, i) in r.excluded" :key="i" class="small muted">· {{ x }}</div>
    </details>
    <div v-if="sources.length" class="small faint">출처: {{ [...new Set(sources)].join(', ') }}</div>
  </div>`,
};
