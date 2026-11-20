// 구글 캘린더 × Git Conflict 스타일 일정 충돌 비교 타임라인 (오른쪽 분할 패널 & 모바일 인라인 공용)
import { hm, parseDate } from "../util.js";
import { Icon } from "./common.js";

const { ref, computed, watch, onMounted, nextTick } = Vue;
const WEEK = "일월화수목금토";
const HOUR_H = 56;
const PHASE_LABEL = { OUTBOUND: "가는 길", RETURN: "귀갓길", INTERVIEW: "면접 시간" };

function kstParts(iso) {
  const d = parseDate(iso);
  if (!d) return null;
  const k = new Date(d.getTime() + (9 * 60 + d.getTimezoneOffset()) * 60000);
  const y = k.getFullYear(), m = k.getMonth() + 1, day = k.getDate();
  const key = `${y}-${String(m).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
  return {
    key,
    y, m, day,
    min: k.getHours() * 60 + k.getMinutes(),
    ms: d.getTime(),
    label: `${m}월 ${day}일 (${WEEK[k.getDay()]})`,
    short: `${m}/${day}(${WEEK[k.getDay()]})`,
  };
}

function fmtMin(m) {
  const clamped = Math.max(0, Math.min(1440, Math.round(m)));
  const h = Math.floor(clamped / 60), mm = clamped % 60;
  return `${String(h).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
}

function dayRangeMs(dayKey) {
  const start = new Date(`${dayKey}T00:00:00+09:00`).getTime();
  return [start, start + 86400000];
}

function clipToDay(startIso, endIso, dayKey) {
  const s = parseDate(startIso), e = parseDate(endIso);
  if (!s || !e) return null;
  const [d0, d1] = dayRangeMs(dayKey);
  const a = Math.max(s.getTime(), d0);
  const b = Math.min(e.getTime(), d1);
  if (b <= a) return null;
  return { startMin: (a - d0) / 60000, endMin: (b - d0) / 60000 };
}

/** 채팅 동선 안 카드 + 응답 → ConflictCalendar 입력 데이터 */
export function calendarFromOption(card, response) {
  if (!card || !response || !response.interview || !response.interview.start_at) return null;
  const sc = card.schedule || {};
  const ob = card.outbound || {};
  const rt = card.return || {};
  return {
    interview: response.interview,
    kind: card.kind,
    outbound: { depart_at: sc.outbound_depart_at, arrive_at: sc.outbound_arrive_at, service: ob.service || card.route },
    returnLeg: { depart_at: sc.return_depart_at, arrive_at: sc.return_arrive_at, service: rt.service, status: rt.status },
    conflicts: card.overlapping_events || [],
    planOverlaps: [],
    dayEvents: response.day_events || [],
  };
}

/** 저장된 계획 상세(PlanOut) → ConflictCalendar 입력 데이터 */
export function calendarFromPlan(detail) {
  if (!detail || !detail.plan || !detail.plan.interview || !detail.plan.interview.start_at) return null;
  const p = detail.plan;
  const firstOut = (p.outbound_legs || []).find((l) => l.mode !== "CITY") || (p.outbound_legs || [])[0];
  const firstRet = (p.return_legs || []).find((l) => l.mode !== "CITY") || (p.return_legs || [])[0];
  const legTitle = (l) => (l ? [l.name, l.service_no].filter(Boolean).join(" ") || (l.mode === "CITY" ? "시내 이동" : "") : "");
  return {
    interview: p.interview,
    kind: p.kind,
    outbound: { depart_at: p.outbound_depart_at, arrive_at: p.outbound_arrive_at, service: legTitle(firstOut) || "가는 편" },
    returnLeg: p.return_legs
      ? { depart_at: p.return_depart_at, arrive_at: p.return_arrive_at, service: legTitle(firstRet) || "귀가편", status: p.return_arrive_at ? "SELECTED" : "END_UNKNOWN" }
      : { status: "NOT_NEEDED" },
    conflicts: detail.schedule_conflicts || [],
    planOverlaps: detail.overlaps || [],
    dayEvents: detail.day_events || [],
  };
}

export const ConflictCalendar = {
  components: { Icon },
  props: { calendar: Object, compact: Boolean },
  setup(props) {
    const scroller = ref(null);
    const activeDay = ref(null);

    const proposedAll = computed(() => {
      const cal = props.calendar;
      if (!cal || !cal.interview || !cal.interview.start_at) return [];
      const iv = cal.interview;
      const out = [];
      const ob = cal.outbound || {};
      const rt = cal.returnLeg || {};
      const ivStartMs = parseDate(iv.start_at)?.getTime();
      const ivEndIso = iv.end_at || (ivStartMs ? new Date(ivStartMs + 60 * 60000).toISOString() : null);

      // 가는 길: 전날 이동(OVERNIGHT)은 도착 시각까지, 당일은 면접 시작까지
      const obEnd = cal.kind === "OVERNIGHT" ? (ob.arrive_at || iv.start_at) : iv.start_at;
      if (ob.depart_at && obEnd && parseDate(ob.depart_at) < parseDate(obEnd)) {
        out.push({
          id: "outbound", phase: "OUTBOUND", kind: "outbound",
          title: cal.kind === "OVERNIGHT" ? "전날 이동" : "가는 길",
          sub: ob.service || "",
          start_at: ob.depart_at, end_at: obEnd,
          timeText: `${hm(ob.depart_at)} ~ ${hm(obEnd)}`,
        });
      }
      if (iv.start_at && ivEndIso) {
        out.push({
          id: "interview", phase: "INTERVIEW", kind: "interview",
          title: iv.company ? `면접 · ${iv.company}` : "면접",
          sub: iv.end_at ? (iv.location_name || iv.address || "") : "종료 시각 미확인",
          start_at: iv.start_at, end_at: ivEndIso,
          estimated: !iv.end_at,
          timeText: iv.end_at ? `${hm(iv.start_at)} ~ ${hm(iv.end_at)}` : `${hm(iv.start_at)} ~ (미확인)`,
        });
      }
      if (iv.end_at && rt.arrive_at && parseDate(iv.end_at) < parseDate(rt.arrive_at)) {
        out.push({
          id: "return", phase: "RETURN", kind: "return",
          title: "귀갓길",
          sub: rt.service || "",
          start_at: iv.end_at, end_at: rt.arrive_at,
          timeText: `${hm(iv.end_at)} ~ ${hm(rt.arrive_at)}`,
        });
      }
      return out;
    });

    const existingAll = computed(() => {
      const cal = props.calendar || {};
      const byKey = new Map();
      for (const ev of cal.dayEvents || []) {
        const k = `${ev.title}|${ev.start_at}|${ev.end_at}`;
        byKey.set(k, {
          id: `ev_${byKey.size}`, title: ev.title || "(제목 없음)", start_at: ev.start_at, end_at: ev.end_at,
          conflict: false, while_moving: false, phase: null, source: "Google Calendar",
        });
      }
      for (const c of cal.conflicts || []) {
        const k = `${c.title}|${c.start_at}|${c.end_at}`;
        byKey.set(k, {
          id: `cf_${byKey.size}`, title: c.title || "(제목 없음)", start_at: c.start_at, end_at: c.end_at,
          conflict: true, while_moving: !!c.while_moving, phase: c.phase, message: c.message, source: "기존 일정",
        });
      }
      for (const o of cal.planOverlaps || []) {
        const k = `plan_${o.plan_id}|${o.start_at}|${o.end_at}`;
        byKey.set(k, {
          id: `pl_${o.plan_id}`, title: `${o.label || "다른 면접"} 이동 계획`, start_at: o.start_at, end_at: o.end_at,
          conflict: true, while_moving: true, phase: "OUTBOUND", message: o.message, source: "저장된 계획",
        });
      }
      return [...byKey.values()].sort((a, b) => (parseDate(a.start_at)?.getTime() || 0) - (parseDate(b.start_at)?.getTime() || 0));
    });

    const days = computed(() => {
      const map = new Map();
      const add = (iso) => { const p = kstParts(iso); if (p && !map.has(p.key)) map.set(p.key, p); };
      proposedAll.value.forEach((b) => { add(b.start_at); add(b.end_at); });
      existingAll.value.filter((e) => e.conflict).forEach((e) => add(e.start_at));
      return [...map.values()].sort((a, b) => a.key.localeCompare(b.key));
    });

    function pickDefaultDay() {
      const cal = props.calendar;
      if (!cal) return null;
      const firstMoving = existingAll.value.find((e) => e.conflict && e.while_moving);
      if (firstMoving) return kstParts(firstMoving.start_at)?.key || null;
      const firstAny = existingAll.value.find((e) => e.conflict);
      if (firstAny) return kstParts(firstAny.start_at)?.key || null;
      return kstParts(cal.interview?.start_at)?.key || (days.value[0] && days.value[0].key) || null;
    }

    const dayKey = computed(() => (activeDay.value && days.value.some((d) => d.key === activeDay.value) ? activeDay.value : pickDefaultDay()));
    const dayObj = computed(() => days.value.find((d) => d.key === dayKey.value) || null);

    const proposedDay = computed(() => {
      if (!dayKey.value) return [];
      return proposedAll.value.map((b) => {
        const clip = clipToDay(b.start_at, b.end_at, dayKey.value);
        return clip ? { ...b, ...clip } : null;
      }).filter(Boolean);
    });

    const existingDay = computed(() => {
      if (!dayKey.value) return [];
      return existingAll.value.map((e) => {
        const clip = clipToDay(e.start_at, e.end_at, dayKey.value);
        return clip ? { ...e, ...clip, timeText: `${hm(e.start_at)} ~ ${hm(e.end_at)}` } : null;
      }).filter(Boolean);
    });

    /** 양쪽 트랙이 실제로 겹치는 분 단위 구간 → Git Conflict Hunk 밴드 */
    const hunks = computed(() => {
      const out = [];
      for (const ex of existingDay.value) {
        if (!ex.conflict) continue;
        for (const pr of proposedDay.value) {
          const s = Math.max(ex.startMin, pr.startMin);
          const e = Math.min(ex.endMin, pr.endMin);
          if (e > s) {
            out.push({
              id: `${ex.id}_${pr.id}`,
              startMin: s, endMin: e, mins: Math.round(e - s),
              rangeText: `${fmtMin(s)} ~ ${fmtMin(e)}`,
              title: ex.title,
              phaseLabel: PHASE_LABEL[pr.phase] || pr.title,
              moving: pr.phase !== "INTERVIEW",
            });
          }
        }
      }
      return out.sort((a, b) => a.startMin - b.startMin);
    });

    const hourRange = computed(() => {
      const mins = [...proposedDay.value, ...existingDay.value].flatMap((b) => [b.startMin, b.endMin]);
      if (!mins.length) return { start: 8, end: 20 };
      const lo = Math.max(0, Math.floor(Math.min(...mins) / 60) - 1);
      const hi = Math.min(24, Math.ceil(Math.max(...mins) / 60) + 1);
      return { start: Math.min(lo, 18), end: Math.max(hi, Math.min(24, lo + 6)) };
    });

    const hours = computed(() => {
      const arr = [];
      for (let h = hourRange.value.start; h <= hourRange.value.end; h++) arr.push(h);
      return arr;
    });

    const gridHeight = computed(() => (hourRange.value.end - hourRange.value.start) * HOUR_H);
    const yOf = (min) => ((min - hourRange.value.start * 60) / 60) * HOUR_H;
    const hOf = (startMin, endMin, minPx = 28) => Math.max(minPx, ((endMin - startMin) / 60) * HOUR_H);

    const summary = computed(() => {
      const all = existingAll.value.filter((e) => e.conflict);
      const moving = all.filter((e) => e.while_moving).length;
      return { total: all.length, moving, interview: all.length - moving };
    });

    function scrollToMin(min) {
      nextTick(() => {
        const el = scroller.value;
        if (!el) return;
        const target = Math.max(0, yOf(min) - 72);
        el.scrollTo({ top: target, behavior: "smooth" });
      });
    }

    function autoScroll() {
      if (hunks.value.length) scrollToMin(hunks.value[0].startMin);
      else if (proposedDay.value.length) scrollToMin(proposedDay.value[0].startMin);
    }

    onMounted(autoScroll);
    watch(() => [props.calendar, dayKey.value], () => { activeDay.value = dayKey.value; autoScroll(); });

    return {
      scroller, days, dayKey, dayObj, activeDay, proposedDay, existingDay, hunks,
      hours, gridHeight, yOf, hOf, HOUR_H, summary, PHASE_LABEL, scrollToMin,
    };
  },
  template: `
  <div class="gcal" :class="{ compact }">
    <div class="gcal-head">
      <div class="between">
        <div class="row" style="gap:6px">
          <strong class="gcal-date">{{ dayObj ? dayObj.label : '일정 비교' }}</strong>
          <span v-if="summary.moving" class="badge bad">이동 충돌 {{ summary.moving }}건 · 조정 필요</span>
          <span v-else-if="summary.interview" class="badge warn">면접 시간 겹침 {{ summary.interview }}건</span>
          <span v-else class="badge ok">겹치는 일정 없음</span>
        </div>
        <div v-if="days.length > 1" class="gcal-days" role="tablist">
          <button v-for="d in days" :key="d.key" class="chip" :class="{ on: d.key === dayKey }"
            @click="activeDay = d.key">{{ d.short }}</button>
        </div>
      </div>

      <div v-if="hunks.length" class="gcal-hunk-pills">
        <button v-for="hk in hunks" :key="hk.id" class="gcal-pill" :class="{ warn: !hk.moving }"
          @click="scrollToMin(hk.startMin)">
          <span class="gcal-pill-dot"></span>
          <span>{{ hk.title }}</span>
          <span class="mono">{{ hk.rangeText }}</span>
          <span class="faint">({{ hk.mins }}분)</span>
        </button>
      </div>

      <div class="gcal-cols-head">
        <div class="gcal-gutter-head">시간</div>
        <div class="gcal-col-title existing"><span class="gcal-dot existing"></span>기존 일정 <span class="mono faint">HEAD</span></div>
        <div class="gcal-col-title proposed"><span class="gcal-dot proposed"></span>새 면접 동선 <span class="mono faint">NEW</span></div>
      </div>
    </div>

    <div ref="scroller" class="gcal-scroll">
      <div class="gcal-canvas" :style="{ height: gridHeight + 'px' }">
        <!-- 시간 눈금 & 가로선 -->
        <div v-for="h in hours" :key="h" class="gcal-hour" :style="{ top: ((h - hours[0]) * HOUR_H) + 'px' }">
          <span class="gcal-hour-lbl mono">{{ String(h).padStart(2, '0') }}:00</span>
          <span class="gcal-hour-line"></span>
        </div>

        <!-- 두 트랙 컨테이너 -->
        <div class="gcal-tracks">
          <!-- Git Conflict 겹침 하이라이트 밴드 (양쪽 트랙 관통) -->
          <div v-for="hk in hunks" :key="'band_' + hk.id" class="gcal-conflict-band" :class="{ warn: !hk.moving }"
            :style="{ top: yOf(hk.startMin) + 'px', height: hOf(hk.startMin, hk.endMin, 24) + 'px' }">
            <span class="gcal-conflict-tag">
              {{ hk.moving ? '충돌' : '겹침' }} · {{ hk.rangeText }} ({{ hk.mins }}분)
            </span>
          </div>

          <!-- 왼쪽 트랙: 기존 일정 (Google Calendar) -->
          <div class="gcal-track existing">
            <div v-for="ev in existingDay" :key="ev.id" class="gcal-ev existing"
              :class="{ conflict: ev.conflict && ev.while_moving, warn: ev.conflict && !ev.while_moving }"
              :style="{ top: yOf(ev.startMin) + 'px', height: hOf(ev.startMin, ev.endMin, 32) + 'px' }"
              :title="ev.message || (ev.title + ' ' + ev.timeText)">
              <div class="gcal-ev-title">{{ ev.title }}</div>
              <div class="gcal-ev-meta mono">{{ ev.timeText }}</div>
              <span v-if="ev.conflict" class="gcal-ev-tag">{{ PHASE_LABEL[ev.phase] || '충돌' }}</span>
            </div>
            <div v-if="!existingDay.length" class="gcal-empty-col faint small">등록된 기존 일정 없음</div>
          </div>

          <!-- 오른쪽 트랙: 새 면접 이동 동선 -->
          <div class="gcal-track proposed">
            <div v-for="pr in proposedDay" :key="pr.id" class="gcal-ev proposed" :class="pr.kind"
              :style="{ top: yOf(pr.startMin) + 'px', height: hOf(pr.startMin, pr.endMin, 32) + 'px' }"
              :title="pr.title + ' ' + pr.timeText + (pr.sub ? ' · ' + pr.sub : '')">
              <div class="gcal-ev-title">{{ pr.title }}</div>
              <div class="gcal-ev-meta mono">{{ pr.timeText }}</div>
              <div v-if="pr.sub" class="gcal-ev-sub">{{ pr.sub }}</div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>`,
};
