// 공통 부품: 마크다운 글, 아이콘, 예약 링크, 진행 과정
import { icon, renderMarkdown } from "../util.js";

const { computed } = Vue;

export const Md = {
  props: { text: String },
  setup(p) { return { html: computed(() => renderMarkdown(p.text)) }; },
  template: `<div class="md" v-html="html"></div>`,
};

export const Icon = {
  props: { name: String, size: { type: Number, default: 20 } },
  setup(p) { return { svg: computed(() => icon(p.name, p.size)) }; },
  template: `<span style="display:inline-flex" v-html="svg"></span>`,
};

/** 예약 링크. post_form 이 있으면(KOBUS 한글 머리, 티머니 POST 전용) 새 창으로 폼을 제출한다. 조건은 늘 함께 보인다. */
export const BookingLink = {
  components: { Icon },
  props: { link: Object, leg: String },
  setup(p) {
    const opensText = computed(() => ({ LIST: "목록이 바로 열림", FORM: "조건이 채워짐 · '조회'를 누르세요", HOME: "기본 페이지 · 조건을 직접 입력" }[
      (p.link.post_form && p.link.post_form.opens) || p.link.opens] || ""));
    function submitForm() {
      const f = p.link.post_form;
      const form = document.createElement("form");
      form.method = "POST"; form.action = f.action; form.target = "_blank"; form.acceptCharset = "UTF-8";
      Object.entries(f.fields || {}).forEach(([k, v]) => {
        const i = document.createElement("input");
        i.type = "hidden"; i.name = k; i.value = v; form.appendChild(i);
      });
      document.body.appendChild(form); form.submit(); form.remove();
    }
    return { opensText, submitForm };
  },
  template: `
    <div class="link-row">
      <button v-if="link.post_form" class="btn sm" type="button" @click="submitForm">
        {{ leg ? leg + ' · ' : '' }}{{ link.label }} <Icon name="ext" :size="14"/>
      </button>
      <a v-else class="btn sm" :href="link.url" target="_blank" rel="noopener noreferrer">
        {{ leg ? leg + ' · ' : '' }}{{ link.label }} <Icon name="ext" :size="14"/>
      </a>
      <span class="cond">{{ link.conditions }}<template v-if="opensText"> · {{ opensText }}</template></span>
    </div>`,
};

const NODE_LABEL = {
  analyze: "요청 이해하기", analyze_post: "기존 면접과 맞춰 보기", plan: "할 일 계획하기",
  execute: "교통·장소 조회하기", judge: "조건에 맞는 안 고르기", respond: "답변 쓰기",
};
const TOOL_LABEL = {
  geocode_place: "장소 좌표 찾기", search_intercity_routes: "도시 간 경로 찾기", get_timetable: "시간표 조회",
  search_city_route: "시내 이동 조회", search_lodging_area: "숙박 밀집 지역 찾기", search_interview_mails: "면접 메일 찾기",
};

/** 진행 과정 (생성형 AI 앱의 '생각 과정' 펼치기와 같은 자리).
 *  live: SSE step 이벤트 [{type,node,tool,ok,...}] / 없으면 응답의 steps·replan_points 로 요약 */
export const StepList = {
  components: { Icon },
  props: { live: Array, steps: Array, replans: Array, running: Boolean },
  setup(p) {
    const items = computed(() => {
      const out = [];
      if (p.live && p.live.length) {
        const tools = {};
        for (const e of p.live) {
          if (e.type === "node_start") out.push({ cls: "node", text: NODE_LABEL[e.node] || e.node, node: e.node });
          else if (e.type === "tool_call") {   // for_each 는 같은 task_id 로 여러 번 → 순서대로 짝 맞춤
            const it = { cls: "tool", text: TOOL_LABEL[e.tool] || e.tool, state: "…" };
            (tools[e.task_id] ||= []).push(it); out.push(it);
          } else if (e.type === "tool_result") {
            const it = (tools[e.task_id] || []).shift();
            const st = e.ok ? (e.cached ? "캐시" : "완료") : `실패 ${e.error_code || ""}`;
            if (it) { it.state = st; if (!e.ok) it.cls = "tool fail"; }
            else out.push({ cls: e.ok ? "tool" : "tool fail", text: TOOL_LABEL[e.tool] || e.tool, state: st });
          } else if (e.type === "replan") out.push({ cls: "replan", text: `다시 계획 ${e.count}회 — ${e.strategy || ""}` });
          else if (e.type === "error") out.push({ cls: "fail", text: `오류 ${e.code || ""}` });
        }
      } else {
        for (const s of p.steps || []) out.push({ cls: "node", text: NODE_LABEL[s.node] || s.node, state: s.duration_ms != null ? `${(s.duration_ms / 1000).toFixed(1)}초` : "" });
        for (const r of p.replans || []) out.push({ cls: "replan", text: `다시 계획 ${r.count}회 — ${r.strategy || ""}` });
      }
      return out;
    });
    const summary = computed(() => {
      if (p.running) {
        const last = [...items.value].reverse().find((i) => i.cls === "node");
        return last ? `${last.text}…` : "생각하는 중…";
      }
      const re = items.value.filter((i) => i.cls === "replan").length;
      const tail = re ? ` · 다시 계획 ${re}회` : "";
      if (p.live && p.live.length) {
        const tools = items.value.filter((i) => i.cls.startsWith("tool")).length;
        return `진행 과정 · ${tools ? `조회 ${tools}건` : "조회 없음"}${tail}`;
      }
      const ms = (p.steps || []).reduce((a, s) => a + (s.duration_ms || 0), 0);   // SSE 없이 받은 답: 단계·시간만
      return `진행 과정 · ${(p.steps || []).length}단계${ms ? ` · ${(ms / 1000).toFixed(1)}초` : ""}${tail}`;
    });
    return { items, summary };
  },
  template: `
    <details class="steps" :open="running">
      <summary><span v-if="running" class="spin"></span>{{ summary }}<Icon class="chev" name="chev" :size="16"/></summary>
      <ol>
        <li v-for="(it, i) in items" :key="i" :class="it.cls">
          <span class="dot"></span><span>{{ it.text }}</span>
          <span v-if="it.state" class="faint">{{ it.state }}</span>
        </li>
        <li v-if="!items.length" class="faint">기록 없음</li>
      </ol>
    </details>`,
};
