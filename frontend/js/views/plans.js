// 계획 관리 화면 (SPEC §6.5): 목록 | 상세. 모바일은 목록 → 상세 화면.
import { api } from "../api.js";
import { KIND_TITLE } from "../components/cards.js";
import { Icon } from "../components/common.js";
import { ConflictCalendar, calendarFromPlan } from "../components/conflict_calendar.js";
import { openPanel, resetPanel, store, toast } from "../store.js";
import { dateOnly, daysUntil, fromLocalInput, hm, mdhm, toLocalInput, won } from "../util.js";

const { ref, reactive, computed, watch, onMounted, onBeforeUnmount } = Vue;

const MODE = { TRAIN: "열차", EXPRESS_BUS: "고속버스", INTERCITY_BUS: "시외버스", CITY: "시내" };
const CAL_KIND = {
  interview: "면접 일정",
  booking_reminder_outbound: "가는 편 예매 알림",
  booking_reminder_return: "귀가편 예매 알림",
  outbound: "가는 편 이동",
  return: "귀가편 이동",
};

function badges(item) {
  const p = item.plan;
  const out = [];
  if (p.needs_review) out.push(["bad", "재검토 필요"]);
  if (item.overlaps && item.overlaps.length) out.push(["warn", "일정 겹침"]);
  if (p.over_budget) out.push(["bad", "예산 초과"]);
  if (!p.return_legs) out.push(["info", "편도"]);
  if (p.calendar_event_ids && Object.keys(p.calendar_event_ids).length) out.push(["ok", "캘린더 동기화"]);
  if (item.warnings && item.warnings.length && !p.needs_review) out.push(["warn", `경고 ${item.warnings.length}`]);
  return out;
}

const LegList = {
  props: { legs: Array },
  setup() { return { hm, won, MODE }; },
  template: `
  <div class="legs-detail">
    <div v-for="(l, i) in legs" :key="i" class="seg">
      <span class="tm">{{ l.depart_at ? hm(l.depart_at) : '' }}</span>
      <span v-if="l.mode === 'CITY'" class="muted">{{ l.from }} → {{ l.to }} 시내 이동<template v-if="l.duration_min"> · {{ l.duration_min }}분</template></span>
      <span v-else><strong>{{ l.name }} {{ l.service_no }}</strong> {{ l.from }} → {{ l.to }}
        <span class="muted">· {{ hm(l.arrive_at) }} 도착<template v-if="l.seat_class"> · {{ l.seat_class }}</template> · {{ won(l.fare_krw) }}</span></span>
    </div>
  </div>`,
};

export const PlansView = {
  components: { Icon, LegList, ConflictCalendar },
  props: { planId: Number },
  setup(props) {
    const list = ref(null);
    const detail = ref(null);
    const interview = ref(null);
    const error = ref(null);
    const busy = ref(false);
    const times = reactive({});
    const lodging = reactive({});
    const ivForm = reactive({});

    async function load() {
      error.value = null;
      try { list.value = await api.get("/api/plans"); } catch (e) { error.value = e.message; list.value = []; }
    }
    async function open(id) {
      detail.value = null; interview.value = null;
      if (!id) return;
      try {
        detail.value = await api.get(`/api/plans/${id}`);
        fill();
        interview.value = await api.get(`/api/interviews/${detail.value.plan.interview.id}`);
        Object.assign(ivForm, { company: interview.value.company || "", start_at: toLocalInput(interview.value.start_at),
          end_at: toLocalInput(interview.value.end_at), address: interview.value.address || "" });
      } catch (e) { toast(e.message); if (e.status === 404) location.hash = "#/plans"; }
    }
    function fill() {
      const p = detail.value.plan;
      for (const k of ["outbound_depart_at", "outbound_arrive_at", "return_depart_at", "return_arrive_at"]) times[k] = toLocalInput(p[k]);
      Object.assign(lodging, { lodging_name: p.lodging_name || "", lodging_address: p.lodging_address || "",
        check_in_date: p.check_in_date || "" });
    }
    async function patch(body, okText) {
      busy.value = true;
      try {
        const out = await api.patch(`/api/plans/${detail.value.plan.id}`, body);
        detail.value = { ...detail.value, plan: out.plan, warnings: out.warnings, overlaps: out.overlaps,
          schedule_conflicts: out.schedule_conflicts, day_events: out.day_events };
        fill(); syncConflictPanel(true); toast(okText || "저장했습니다."); load();
      } catch (e) { toast(e.message); } finally { busy.value = false; }
    }
    const toggle = (leg) => {
      const k = `${leg}_status`;
      patch({ [k]: detail.value.plan[k] === "BOOKED" ? "NOT_BOOKED" : "BOOKED" },
        detail.value.plan[k] === "BOOKED" ? "예매 전으로 바꿨습니다." : "예매 완료로 표시했습니다.");
    };
    function saveTimes() {
      const body = {};
      for (const [k, v] of Object.entries(times)) if (v && fromLocalInput(v) !== null) body[k] = fromLocalInput(v);
      if (!detail.value.plan.return_legs) { delete body.return_depart_at; delete body.return_arrive_at; }
      patch(body, "시각을 고쳤습니다.");
    }
    function saveLodging() {
      const body = { ...lodging, lodging_status: lodging.lodging_name ? "ENTERED" : "NOT_BOOKED" };
      if (!body.check_in_date) delete body.check_in_date;
      patch(body, "숙소 정보를 저장했습니다.");
    }
    async function remove() {
      if (!confirm("이 계획을 지울까요? 되돌릴 수 없습니다.")) return;
      try { await api.del(`/api/plans/${detail.value.plan.id}`); toast("계획을 지웠습니다."); location.hash = "#/plans"; load(); }
      catch (e) { toast(e.message); }
    }
    async function saveInterview(confirmIt) {
      const body = { company: ivForm.company || null, address: ivForm.address || null };
      if (ivForm.start_at) body.start_at = fromLocalInput(ivForm.start_at);
      if (ivForm.end_at) body.end_at = fromLocalInput(ivForm.end_at);
      if (confirmIt) body.confirm = true;
      try {
        const out = await api.patch(`/api/interviews/${interview.value.id}`, body);
        interview.value = out.interview;
        (out.warnings || []).forEach((w) => toast(w));
        if (!out.warnings || !out.warnings.length) toast(confirmIt ? "면접 정보를 확인했습니다." : "면접 정보를 고쳤습니다.");
        open(detail.value.plan.id); load();
      } catch (e) { toast(e.message); }
    }

    const planCalendar = computed(() => calendarFromPlan(detail.value));
    const conflictCount = computed(() => ((detail.value?.schedule_conflicts || []).length + (detail.value?.overlaps || []).length));

    function openConflictPanel({ auto = false } = {}) {
      if (!store.wide || !detail.value || !planCalendar.value) return;
      const p = detail.value.plan;
      openPanel(`plan:${p.id}`, [{
        id: `plan_${p.id}`,
        title: p.interview.company || "면접 계획",
        subtitle: KIND_TITLE[p.kind] || p.kind,
        map: null,
        calendar: planCalendar.value,
        conflictsCount: conflictCount.value,
      }], 0, { auto, tab: "conflict" });
    }
    function syncConflictPanel(forceUpdate = false) {
      if (!store.wide) return;
      if (!detail.value || !planCalendar.value) {
        if (store.panel.owner && store.panel.owner.startsWith("plan:")) resetPanel();
        return;
      }
      if (conflictCount.value > 0) openConflictPanel({ auto: !forceUpdate });
      else if (store.panel.owner === `plan:${detail.value.plan.id}`) openConflictPanel({ auto: false });
      else if (store.panel.owner && store.panel.owner.startsWith("plan:")) resetPanel();
    }

    const calBackend = ref("local");
    const calBusy = ref(false);
    const calKeys = computed(() => Object.keys((detail.value && detail.value.plan && detail.value.plan.calendar_event_ids) || {}));

    async function syncCalendar() {
      if (!detail.value) return;
      calBusy.value = true;
      try {
        const out = await api.post(`/api/plans/${detail.value.plan.id}/calendar`, {});
        detail.value = out;
        fill(); syncConflictPanel(true); load();
        const s = out.calendar_sync || {};
        toast(`${s.backend || '캘린더'}에 동기화했습니다 (등록 ${s.created || 0} · 갱신 ${s.updated || 0} · 유지 ${s.kept || 0}).`);
      } catch (e) { toast(e.message); } finally { calBusy.value = false; }
    }
    async function replaceConflicts() {
      if (!detail.value) return;
      const conflicts = detail.value.schedule_conflicts || [];
      const titles = [...new Set(conflicts.map((c) => c.title).filter(Boolean))];
      const msg = titles.length
        ? `겹치는 기존 일정(${titles.join(", ")})을 캘린더에서 삭제하고 이 계획을 저장할까요?`
        : "겹치는 기존 일정을 삭제하고 이 계획을 캘린더에 동기화할까요?";
      if (!confirm(msg)) return;
      calBusy.value = true;
      try {
        const out = await api.post(`/api/plans/${detail.value.plan.id}/replace-conflicts`, {});
        detail.value = out;
        fill(); syncConflictPanel(true); load();
        const s = out.calendar_sync || {};
        const delN = (s.deleted_conflicts || []).length;
        toast(delN
          ? `겹치는 기존 일정 ${delN}건을 삭제하고 ${s.backend || '캘린더'}에 동기화했습니다.`
          : `${s.backend || '캘린더'}에 동기화했습니다.`);
      } catch (e) { toast(e.message); } finally { calBusy.value = false; }
    }
    async function unsyncCalendar() {
      if (!detail.value || !confirm("에이전트가 캘린더에 등록한 이 계획의 일정을 모두 제거할까요?")) return;
      calBusy.value = true;
      try {
        const out = await api.del(`/api/plans/${detail.value.plan.id}/calendar`);
        detail.value = out;
        load();
        toast("캘린더에서 일정을 제거했습니다.");
      } catch (e) { toast(e.message); } finally { calBusy.value = false; }
    }

    onMounted(() => {
      load(); open(props.planId);
      api.get("/api/config").then((c) => { if (c && c.schedule_backend) calBackend.value = c.schedule_backend; }).catch(() => {});
    });
    watch(() => props.planId, (id) => { if (!id && store.panel.owner?.startsWith("plan:")) resetPanel(); open(id); });
    watch([detail, () => store.wide], () => syncConflictPanel(false));
    onBeforeUnmount(() => { if (store.panel.owner && store.panel.owner.startsWith("plan:")) resetPanel(); });

    const dueDays = computed(() => detail.value ? daysUntil(detail.value.plan.booking_due_date) : null);
    return { list, detail, interview, error, busy, times, lodging, ivForm, badges, toggle, saveTimes, saveLodging, remove,
      saveInterview, dueDays, planCalendar, conflictCount, openConflictPanel, calBackend, calBusy, calKeys,
      syncCalendar, replaceConflicts, unsyncCalendar, CAL_KIND, store, KIND_TITLE, mdhm, hm, won, dateOnly, daysUntil };
  },
  template: `
  <section class="page">
    <h1>이동 계획</h1>
    <div v-if="error" class="notice bad">{{ error }}</div>
    <div v-if="list === null" class="row muted"><span class="spin"></span> 불러오는 중</div>
    <div v-else-if="!list.length" class="empty">
      <p>저장한 계획이 없습니다.</p><a class="btn primary" href="#/chat">대화에서 동선 찾기</a>
    </div>
    <div v-else class="split" :class="{ 'has-detail': planId }">
      <div class="list-col stack">
        <a v-for="it in list" :key="it.plan.id" class="card plan-item" :class="{ on: it.plan.id === planId }"
           :href="'#/plans/' + it.plan.id" style="text-decoration:none;color:inherit">
          <div class="between"><strong>{{ it.plan.interview.company || '면접' }}</strong>
            <span class="small muted">{{ mdhm(it.plan.interview.start_at) }}</span></div>
          <div class="small muted">{{ KIND_TITLE[it.plan.kind] }} · 집 {{ hm(it.plan.outbound_depart_at) }} 출발 · {{ won(it.plan.round_trip_cost_krw) }}</div>
          <div class="row">
            <span class="badge" :class="it.plan.outbound_status === 'BOOKED' ? 'ok' : ''">가는 편 {{ it.plan.outbound_status === 'BOOKED' ? '예매함' : '예매 전' }}</span>
            <span v-if="it.plan.return_legs" class="badge" :class="it.plan.return_status === 'BOOKED' ? 'ok' : ''">귀가편 {{ it.plan.return_status === 'BOOKED' ? '예매함' : '예매 전' }}</span>
            <span v-for="b in badges(it)" :key="b[1]" class="badge" :class="b[0]">{{ b[1] }}</span>
          </div>
        </a>
      </div>

      <div v-if="planId" class="stack">
        <a class="btn ghost sm mobile-only" href="#/plans" style="align-self:flex-start"><Icon name="back" :size="16"/> 목록</a>
        <div v-if="!detail" class="row muted"><span class="spin"></span> 불러오는 중</div>
        <template v-else>
          <article class="card stack">
            <div class="between">
              <div><div class="opt-title">{{ detail.plan.interview.company || '면접' }}</div>
                <div class="small muted">{{ mdhm(detail.plan.interview.start_at) }}<template v-if="detail.plan.interview.end_at"> ~ {{ hm(detail.plan.interview.end_at) }}</template>
                  · {{ detail.plan.interview.address || detail.plan.interview.location_name }}</div></div>
              <div class="row">
                <button v-if="store.wide && planCalendar" class="btn sm" :class="conflictCount ? 'danger' : ''" @click="openConflictPanel()">
                  <Icon name="calendar" :size="15"/> {{ conflictCount ? '충돌 비교 (' + conflictCount + ')' : '일정 타임라인' }}
                </button>
                <span class="badge accent">{{ KIND_TITLE[detail.plan.kind] }}</span>
              </div>
            </div>
            <div class="row"><span v-for="b in badges(detail)" :key="b[1]" class="badge" :class="b[0]">{{ b[1] }}</span></div>
            <div v-for="(w, i) in detail.warnings" :key="'w' + i" class="notice warn small">{{ w }}</div>
            <div v-for="(o, i) in detail.overlaps" :key="'o' + i" class="notice warn small">{{ o.message }}</div>
            <div v-for="(o, i) in detail.schedule_conflicts || []" :key="'c' + i" class="notice warn small">
              {{ o.while_moving ? '조정 필요 — ' : '확인 필요 — ' }}{{ o.message }}</div>
            <details v-if="!store.wide && planCalendar && conflictCount" open>
              <summary class="small row" style="color:var(--bad);font-weight:600">일정 충돌 타임라인 <Icon class="chev" name="chev" :size="14"/></summary>
              <div style="margin-top:10px"><ConflictCalendar :calendar="planCalendar" compact/></div>
            </details>
            <div class="notice" :class="dueDays < 0 ? 'bad' : dueDays <= 3 ? 'warn' : ''">
              <div>예매 권장 기한 <strong>{{ dateOnly(detail.plan.booking_due_date) }}</strong> (면접 7일 전) ·
                {{ dueDays < 0 ? '기한이 지났으니 바로 예매하세요' : dueDays === 0 ? '오늘까지' : dueDays + '일 남음' }}</div>
            </div>
            <div class="notice between" :class="calKeys.length ? 'ok' : ''">
              <div class="small">
                <strong>{{ calBackend === 'google' ? 'Google 캘린더' : '로컬 캘린더' }}</strong> ·
                <template v-if="calKeys.length">
                  동기화됨 ({{ calKeys.map((k) => CAL_KIND[k] || k).join(' · ') }})
                </template>
                <template v-else>아직 캘린더에 등록되지 않았습니다</template>
                <div class="faint">카테고리: 면접 · 작성자: 면접 일정 에이전트</div>
              </div>
              <div class="row">
                <button v-if="(detail.schedule_conflicts || []).length" class="btn sm danger" :disabled="calBusy" @click="replaceConflicts">
                  <span v-if="calBusy" class="spin"></span><Icon v-else name="trash" :size="15"/>
                  충돌 일정 삭제 후 동기화
                </button>
                <button class="btn sm" :class="calKeys.length ? '' : 'primary'" :disabled="calBusy" @click="syncCalendar">
                  <span v-if="calBusy" class="spin"></span><Icon v-else name="calendar" :size="15"/>
                  {{ calKeys.length ? '다시 동기화' : '캘린더에 등록' }}
                </button>
                <button v-if="calKeys.length" class="btn sm ghost danger" :disabled="calBusy" @click="unsyncCalendar">제거</button>
              </div>
            </div>
          </article>

          <div class="grid2">
            <article class="card stack">
              <div class="between"><strong>가는 편</strong>
                <button class="btn sm" :class="detail.plan.outbound_status === 'BOOKED' ? 'primary' : ''" :disabled="busy" @click="toggle('outbound')">
                  <Icon v-if="detail.plan.outbound_status === 'BOOKED'" name="check" :size="16"/>{{ detail.plan.outbound_status === 'BOOKED' ? '예매함' : '예매 완료 표시' }}</button></div>
              <div class="small muted">집 {{ hm(detail.plan.outbound_depart_at) }} 출발 → {{ detail.plan.kind === 'OVERNIGHT' ? '숙소 근처' : '면접장' }} {{ hm(detail.plan.outbound_arrive_at) }} 도착</div>
              <LegList :legs="detail.plan.outbound_legs"/>
            </article>
            <article class="card stack">
              <template v-if="detail.plan.return_legs">
                <div class="between"><strong>귀가편</strong>
                  <button class="btn sm" :class="detail.plan.return_status === 'BOOKED' ? 'primary' : ''" :disabled="busy" @click="toggle('return')">
                    <Icon v-if="detail.plan.return_status === 'BOOKED'" name="check" :size="16"/>{{ detail.plan.return_status === 'BOOKED' ? '예매함' : '예매 완료 표시' }}</button></div>
                <div class="small muted">{{ hm(detail.plan.return_depart_at) }} 출발 → 집 {{ hm(detail.plan.return_arrive_at) }} 도착</div>
                <LegList :legs="detail.plan.return_legs"/>
              </template>
              <template v-else><strong>귀가편</strong><div class="muted">편도로 저장한 계획입니다.</div></template>
            </article>
          </div>

          <article class="card">
            <div class="cost"><span class="muted small">{{ detail.plan.return_legs ? '왕복' : '편도' }}</span>
              <span class="num">{{ won(detail.plan.round_trip_cost_krw) }}</span>
              <span class="small muted">가는 편 {{ won(detail.plan.outbound_cost_krw) }}<template v-if="detail.plan.return_legs"> · 귀가편 {{ won(detail.plan.return_cost_krw) }}</template></span></div>
            <div v-if="detail.plan.lodging_cap_krw > 0" class="small">숙소는 1박 {{ won(detail.plan.lodging_cap_krw) }} 이하 · {{ detail.plan.lodging_area }}</div>
          </article>

          <article v-if="detail.plan.kind === 'OVERNIGHT'" class="card stack">
            <strong>숙소</strong>
            <div class="grid2">
              <div class="field"><label for="ln">숙소 이름</label><input id="ln" class="input" v-model="lodging.lodging_name"></div>
              <div class="field"><label for="ci">체크인 날짜</label><input id="ci" class="input" type="date" v-model="lodging.check_in_date"></div>
            </div>
            <div class="field"><label for="la">주소</label><input id="la" class="input" v-model="lodging.lodging_address"></div>
            <div><button class="btn primary" :disabled="busy" @click="saveLodging">숙소 저장</button></div>
          </article>

          <details class="card">
            <summary class="between"><strong>시각 고치기</strong><Icon class="chev" name="chev" :size="16"/></summary>
            <div class="stack" style="margin-top:12px">
              <div class="grid2">
                <div class="field"><label>가는 편 출발</label><input class="input" type="datetime-local" v-model="times.outbound_depart_at"></div>
                <div class="field"><label>가는 편 도착</label><input class="input" type="datetime-local" v-model="times.outbound_arrive_at"></div>
                <template v-if="detail.plan.return_legs">
                  <div class="field"><label>귀가편 출발</label><input class="input" type="datetime-local" v-model="times.return_depart_at"></div>
                  <div class="field"><label>귀가편 도착</label><input class="input" type="datetime-local" v-model="times.return_arrive_at"></div>
                </template>
              </div>
              <div class="small muted">고친 뒤 도착 여유를 다시 검사해 경고를 보여 줍니다.</div>
              <div><button class="btn primary" :disabled="busy" @click="saveTimes">시각 저장</button></div>
            </div>
          </details>

          <details class="card" v-if="interview">
            <summary class="between"><strong>면접 정보</strong>
              <span class="row"><span class="badge" :class="interview.status === 'CONFIRMED' ? 'ok' : 'warn'">{{ interview.status === 'CONFIRMED' ? '확인됨' : '확인 전' }}</span>
                <Icon class="chev" name="chev" :size="16"/></span></summary>
            <div class="stack" style="margin-top:12px">
              <div class="grid2">
                <div class="field"><label>회사</label><input class="input" v-model="ivForm.company"></div>
                <div class="field"><label>주소</label><input class="input" v-model="ivForm.address"></div>
                <div class="field"><label>시작</label><input class="input" type="datetime-local" v-model="ivForm.start_at"></div>
                <div class="field"><label>종료</label><input class="input" type="datetime-local" v-model="ivForm.end_at"></div>
              </div>
              <div class="row">
                <button class="btn" @click="saveInterview(false)">고치기</button>
                <button v-if="interview.status !== 'CONFIRMED'" class="btn primary" @click="saveInterview(true)">확인</button>
              </div>
              <div v-if="interview.change_history && interview.change_history.length" class="stack">
                <div class="small muted">변경 이력</div>
                <div v-for="(h, i) in interview.change_history" :key="i" class="small">
                  {{ mdhm(h.at || h.changed_at) }} · {{ h.source === 'CHANGE_NOTICE' ? '변경 안내' : '직접 수정' }}
                  <span class="muted" v-for="c in (h.changes || [])" :key="c.field"> · {{ c.label || c.field }}</span></div>
              </div>
            </div>
          </details>

          <div><button class="btn danger" @click="remove"><Icon name="trash" :size="16"/> 계획 삭제</button></div>
        </template>
      </div>
    </div>
  </section>`,
};
