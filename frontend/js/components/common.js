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
    const opens = computed(() => (p.link.post_form && p.link.post_form.opens) || p.link.opens);
    // 목록이 바로 열리면 조건 문구는 마우스 올림(title)으로만. 조건을 직접 입력해야 하면 화면에 적어 둔다 (SPEC §7)
    const note = computed(() => (opens.value === "LIST" ? "" : `${p.link.conditions} · ${opens.value === "FORM" ? "'조회'를 누르세요" : "조건을 직접 입력"}`));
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
    return { note, submitForm };
  },
  template: `
    <div class="link-row">
      <button v-if="link.post_form" class="btn sm" type="button" :title="link.conditions" @click="submitForm">
        {{ leg ? leg + ' · ' : '' }}{{ link.label }} <Icon name="ext" :size="14"/>
      </button>
      <a v-else class="btn sm" :href="link.url" :title="link.conditions" target="_blank" rel="noopener noreferrer">
        {{ leg ? leg + ' · ' : '' }}{{ link.label }} <Icon name="ext" :size="14"/>
      </a>
      <span v-if="note" class="cond">{{ note }}</span>
    </div>`,
};

const NODE_LABEL = {
  analyze: "요청 이해하기", analyze_post: "기존 면접과 맞춰 보기", plan: "할 일 계획하기",
  execute: "교통·장소 조회하기", judge: "조건에 맞는 안 고르기", respond: "답변 쓰기",
};
const TOOL_LABEL = {
  geocode_place: "장소 좌표", search_intercity_routes: "도시 간 경로", get_timetable: "시간표",
  search_city_route: "시내 이동", search_lodging_area: "숙박 지역", search_interview_mails: "면접 메일",
};

/** 진행 과정 요약 (SPEC §6.5). 실시간 이벤트(수십~수백 건)를 단계별 개수로 줄인다 — 자세한 내용은 로그 화면.
 *  live: SSE step 이벤트 / steps: 응답의 노드별 시간 / replans: 응답의 다시 계획 지점 */
export function summarizeProgress(live, steps, replans) {
  const nodes = (steps || []).map((s) => ({ node: s.node, text: NODE_LABEL[s.node] || s.node, ms: s.duration_ms ?? null, tools: 0, failed: 0 }));
  const byNode = Object.fromEntries(nodes.map((n) => [n.node, n]));
  const fails = {};
  let counted = false;
  for (const e of live || []) {
    if (e.type !== "tool_result") continue;
    counted = true;
    const n = byNode[e.node];
    if (n) { n.tools += 1; if (!e.ok) n.failed += 1; }
    if (!e.ok) { const k = `${TOOL_LABEL[e.tool] || e.tool} ${e.error_code || ""}`.trim(); fails[k] = (fails[k] || 0) + 1; }
  }
  return {
    nodes, counted, tools: nodes.reduce((a, n) => a + n.tools, 0), failed: nodes.reduce((a, n) => a + n.failed, 0),
    ms: nodes.reduce((a, n) => a + (n.ms || 0), 0),
    fails: Object.entries(fails).map(([k, c]) => `${k}${c > 1 ? ` ×${c}` : ""}`),
    replans: (replans || []).map((r) => `다시 계획 ${r.count}회 — ${r.strategy || "다른 방법 시도"}`),
  };
}

/** 진행 과정 (생성형 AI 앱의 '생각 과정' 자리).
 *  진행 중: 지금 단계 한 줄만 / 끝난 뒤: 접힌 한 줄 요약, 펼치면 단계별 한 줄 (조회는 개수로만) */
export const StepList = {
  components: { Icon },
  props: { live: Array, progress: Object, running: Boolean },
  setup(p) {
    const current = computed(() => {
      const last = [...(p.live || [])].reverse().find((e) => e.type === "node_start");
      return last ? `${NODE_LABEL[last.node] || last.node}…` : "생각하는 중…";
    });
    const warn = computed(() => !!p.progress && (p.progress.failed > 0 || p.progress.replans.length > 0));
    const summary = computed(() => {
      const g = p.progress;
      if (!g) return "";
      const parts = ["진행 과정"];
      if (g.counted) parts.push(g.tools ? `조회 ${g.tools}건` : "조회 없음");
      if (g.ms) parts.push(`${(g.ms / 1000).toFixed(1)}초`);
      if (g.replans.length) parts.push(`다시 계획 ${g.replans.length}회`);
      if (g.failed) parts.push(`실패 ${g.failed}건`);
      return parts.join(" · ");
    });
    return { current, summary, warn };
  },
  template: `
    <div v-if="running" class="steps-now"><span class="spin"></span>{{ current }}</div>
    <details v-else-if="progress" class="steps">
      <summary :class="{ warn }">{{ summary }}<Icon class="chev" name="chev" :size="16"/></summary>
      <ol>
        <li v-for="n in progress.nodes" :key="n.node" class="node">
          <span class="dot"></span><span>{{ n.text }}</span>
          <span v-if="n.tools" class="faint">· {{ n.tools }}건<template v-if="n.failed"> (실패 {{ n.failed }})</template></span>
          <span v-if="n.ms" class="faint">· {{ (n.ms / 1000).toFixed(1) }}초</span>
        </li>
        <li v-for="(f, i) in progress.fails" :key="'f' + i" class="fail"><span class="dot"></span><span>조회 실패: {{ f }}</span></li>
        <li v-for="(r, i) in progress.replans" :key="'r' + i" class="replan"><span class="dot"></span><span>{{ r }}</span></li>
      </ol>
    </details>`,
};
