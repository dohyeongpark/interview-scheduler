// 실행 로그 화면 (SPEC §6.5, FR-14): 세션 목록 → 턴(run)별 이벤트 순서. 수정 기능은 없고 세션 단위 삭제만.
import { api } from "../api.js";
import { Icon } from "../components/common.js";
import { removeSession, toast } from "../store.js";
import { mdhm } from "../util.js";

const { ref, computed, watch, onMounted } = Vue;
const TYPE = { node_start: "노드 시작", node_end: "노드 끝", tool_call: "도구 호출", tool_result: "도구 결과",
  llm_decision: "LLM 판단", replan: "다시 계획", error: "오류" };

function brief(e) {
  const p = e.payload || {};
  if (e.type === "tool_call") return p.tool;
  if (e.type === "tool_result") return `${p.tool} ${p.ok ? "성공" : "실패 " + (p.error_code || "")}${p.cached ? " (캐시)" : ""}`;
  if (e.type === "llm_decision") return `${p.decision || p.label || ""} ${p.reason ? "— " + p.reason : ""}`;
  if (e.type === "replan") return `${p.count}회 · ${p.strategy || ""}`;
  if (e.type === "node_end") return p.duration_ms != null ? `${p.duration_ms}ms` : "";
  if (e.type === "error") return p.code || "";
  return "";
}

export const LogsView = {
  components: { Icon },
  props: { sessionId: String },
  setup(props) {
    const sessions = ref(null);
    const data = ref(null);
    const type = ref("");
    const node = ref("");
    const openRow = ref(null);

    async function load() {
      try { sessions.value = await api.get("/api/logs"); } catch (e) { toast(e.message); sessions.value = []; }
    }
    async function open(id) {
      data.value = null; openRow.value = null;
      if (!id) return;
      try { data.value = await api.get(`/api/logs/${encodeURIComponent(id)}`); }
      catch (e) { toast(e.message); location.hash = "#/logs"; }
    }
    async function remove() {
      if (!confirm("이 세션의 실행 기록을 지울까요? 되돌릴 수 없습니다.")) return;
      try {
        await api.del(`/api/logs/${encodeURIComponent(props.sessionId)}`);
        if (confirm("이 브라우저에 남은 대화 내용도 지울까요?")) removeSession(props.sessionId);
        toast("실행 기록을 지웠습니다."); location.hash = "#/logs"; load();
      } catch (e) { toast(e.message); }
    }
    const runs = computed(() => {
      if (!data.value) return [];
      const ev = data.value.events.filter((e) => (!type.value || e.type === type.value) && (!node.value || e.node === node.value));
      return data.value.runs.map((r, i) => ({ id: r, n: i + 1, events: ev.filter((e) => e.run_id === r) })).filter((r) => r.events.length);
    });
    const nodes = computed(() => data.value ? [...new Set(data.value.events.map((e) => e.node).filter(Boolean))] : []);
    const pretty = (p) => JSON.stringify(p, null, 2);

    onMounted(() => { load(); open(props.sessionId); });
    watch(() => props.sessionId, open);
    return { sessions, data, runs, nodes, type, node, openRow, remove, mdhm, TYPE, brief, pretty };
  },
  template: `
  <section class="page">
    <h1>실행 로그</h1>
    <div class="split" :class="{ 'has-detail': sessionId }">
      <div class="list-col stack">
        <div v-if="sessions === null" class="row muted"><span class="spin"></span> 불러오는 중</div>
        <div v-else-if="!sessions.length" class="empty">실행 기록이 없습니다.</div>
        <a v-for="s in sessions || []" :key="s.session_id" class="card plan-item" :class="{ on: s.session_id === sessionId }"
           :href="'#/logs/' + s.session_id" style="text-decoration:none;color:inherit">
          <div class="between"><span class="mono">{{ s.session_id }}</span><span class="small muted">{{ mdhm(s.last_at) }}</span></div>
          <div class="row small">
            <span class="badge">턴 {{ s.runs }}</span><span class="badge">이벤트 {{ s.events }}</span>
            <span v-if="s.replans" class="badge warn">다시 계획 {{ s.replans }}</span>
            <span v-if="s.errors" class="badge bad">오류 {{ s.errors }}</span>
          </div>
        </a>
      </div>

      <div v-if="sessionId" class="stack">
        <div class="between">
          <a class="btn ghost sm mobile-only" href="#/logs"><Icon name="back" :size="16"/> 목록</a>
          <button class="btn danger sm" @click="remove"><Icon name="trash" :size="16"/> 세션 기록 삭제</button>
        </div>
        <div v-if="!data" class="row muted"><span class="spin"></span> 불러오는 중</div>
        <template v-else>
          <div class="row">
            <select class="input" style="width:auto" v-model="type" aria-label="종류">
              <option value="">모든 종류</option><option v-for="(v, k) in TYPE" :key="k" :value="k">{{ v }}</option></select>
            <select class="input" style="width:auto" v-model="node" aria-label="노드">
              <option value="">모든 노드</option><option v-for="n in nodes" :key="n" :value="n">{{ n }}</option></select>
          </div>
          <article v-for="r in runs" :key="r.id" class="card stack">
            <div class="between"><strong>{{ r.n }}번째 턴</strong><span class="mono faint">{{ r.id }}</span></div>
            <div class="table-wrap events-wrap">
              <table class="events">
                <thead><tr><th>#</th><th>시각</th><th>종류</th><th>노드</th><th>내용</th></tr></thead>
                <tbody>
                  <template v-for="e in r.events" :key="e.seq">
                    <tr @click="openRow = openRow === r.id + e.seq ? null : r.id + e.seq" style="cursor:pointer">
                      <td class="mono">{{ e.seq }}</td><td class="mono">{{ e.ts.slice(11, 19) }}</td>
                      <td class="nowrap" :class="'t-' + e.type">{{ TYPE[e.type] || e.type }}</td><td class="nowrap">{{ e.node }}</td><td>{{ brief(e) }}</td>
                    </tr>
                    <tr v-if="openRow === r.id + e.seq"><td colspan="5"><pre class="payload">{{ pretty(e.payload) }}</pre></td></tr>
                  </template>
                </tbody>
              </table>
            </div>
            <div class="ev-cards">
              <details v-for="e in r.events" :key="e.seq" class="card" style="padding:10px 12px">
                <summary class="small"><span class="mono faint">{{ e.seq }}</span> <span :class="'t-' + e.type">{{ TYPE[e.type] }}</span>
                  <span class="muted">{{ e.node }}</span> {{ brief(e) }}</summary>
                <pre class="payload">{{ pretty(e.payload) }}</pre>
              </details>
            </div>
          </article>
        </template>
      </div>
    </div>
  </section>`,
};
