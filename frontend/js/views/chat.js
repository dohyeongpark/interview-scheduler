// 대화 화면 (SPEC §6.5). 첨부가 없으면 SSE 로 진행 단계를 보여 주고, 있으면 multipart POST.
import { sendChat } from "../api.js";
import { AnswerBlock, panelItems } from "../components/cards.js";
import { Icon, StepList, summarizeProgress } from "../components/common.js";
import { currentSession, loadGoogle, openPanel, store, toast, touch, upsertSession } from "../store.js";

const { ref, computed, nextTick, onMounted, watch } = Vue;
const MAX_FILES = 4;
const ACCEPT = "image/*,.txt,.eml,text/plain,message/rfc822";
const EXAMPLES = [
  "11월 24일 오후 2시 서울 강남구 테헤란로 212 면접(15시 종료), 반월당역 출발, 왕복 예산 12만 원",
  "메일함에서 면접 안내 메일 찾아줘",
  "이거 어떻게 쓰는 거야?",
];

const newSessionId = () => "s_" + Array.from(crypto.getRandomValues(new Uint8Array(6)), (b) => b.toString(16).padStart(2, "0")).join("");

export const ChatView = {
  components: { AnswerBlock, StepList, Icon },
  setup() {
    const text = ref("");
    const files = ref([]);          // [{file, url}]
    const busy = ref(false);
    const drag = ref(false);
    const box = ref(null);
    const picker = ref(null);
    const session = computed(() => currentSession());
    const messages = computed(() => (session.value ? session.value.messages : []));
    const googleOn = computed(() => store.google && store.google.status === "CONNECTED");
    const canSend = computed(() => !busy.value && (text.value.trim() || files.value.length));

    onMounted(() => { if (!store.google) loadGoogle(); focus(); });
    watch(() => store.currentId, () => { scrollEnd(); focus(); });

    function focus() { nextTick(() => box.value && window.matchMedia("(min-width: 600px)").matches && box.value.focus()); }
    function scrollEnd() { nextTick(() => window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" })); }
    function grow() {
      const el = box.value; if (!el) return;
      el.style.height = "auto"; el.style.height = Math.min(el.scrollHeight, 200) + "px";
    }

    function addFiles(list) {
      for (const f of list) {
        if (files.value.length >= MAX_FILES) { toast(`첨부는 ${MAX_FILES}개까지 올릴 수 있습니다.`); break; }
        files.value.push({ file: f, url: f.type.startsWith("image/") ? URL.createObjectURL(f) : null });
      }
    }
    function removeFile(i) { const [x] = files.value.splice(i, 1); if (x && x.url) URL.revokeObjectURL(x.url); }
    function onPick(e) { addFiles(e.target.files); e.target.value = ""; }
    function onDrop(e) { drag.value = false; if (e.dataTransfer && e.dataTransfer.files.length) addFiles(e.dataTransfer.files); }
    function onPaste(e) {
      const imgs = [...(e.clipboardData ? e.clipboardData.files : [])].filter((f) => f.type.startsWith("image/"));
      if (imgs.length) { e.preventDefault(); addFiles(imgs.map((f, i) => new File([f], f.name || `붙여넣은-이미지-${i + 1}.png`, { type: f.type }))); }
    }
    function onKey(e) {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); send(); }
    }

    async function send(preset) {
      const message = (typeof preset === "string" ? preset : text.value).trim() || (files.value.length ? "첨부한 면접 안내를 확인해 줘" : "");
      if (!message || busy.value) return;
      const sid = store.currentId || newSessionId();
      const s = upsertSession(sid, message);
      if (store.currentId !== sid) { store.currentId = sid; history.replaceState(null, "", `#/chat/${sid}`); }
      const attached = typeof preset === "string" ? [] : files.value.map((x) => x.file);
      s.messages.push({ role: "user", text: message, files: attached.map((f) => f.name) });
      const ai = Vue.reactive({ role: "ai", pending: true, live: [] });
      s.messages.push(ai);
      if (typeof preset !== "string") { text.value = ""; files.value = []; nextTick(grow); }
      busy.value = true;
      scrollEnd();
      try {
        const out = await sendChat({ sessionId: sid, message, files: attached }, (step) => ai.live.push(step));
        Object.assign(ai, {
          answer: out.answer, kind: out.kind, response: out.response, interview_id: out.interview_id,
          notice_input: out.notice_input, run_id: out.run_id,
          progress: summarizeProgress(ai.live, out.steps, out.replan_points),
        });
        ai.live = [];   // 실시간 이벤트는 요약만 남기고 비운다 (브라우저 저장 용량)
        if (store.wide && out.response && out.response.kind === "plan") {   // 새 동선이 나오면 오른쪽에 지도를 연다
          const items = panelItems(out.response);
          if (items.length) openPanel(`${sid}:${out.run_id}`, items, 0, { auto: true });
        }
      } catch (e) {
        ai.error = e.message;
      } finally {
        ai.pending = false; busy.value = false;
        touch(s); scrollEnd(); focus();
      }
    }

    const legacy = (m) => summarizeProgress([], m.steps, m.replan_points);   // 이전 형식으로 저장된 대화

    function mailSearch() {
      if (googleOn.value) send("메일함에서 면접 안내 메일 찾아줘");
      else { toast("메일 검색은 Google 연결 후 쓸 수 있습니다."); location.hash = "#/settings"; }
    }

    return { legacy, mailSearch, text, files, busy, drag, box, picker, messages, googleOn, canSend, EXAMPLES, ACCEPT,
      grow, onPick, onDrop, onPaste, onKey, removeFile, send, store };
  },
  template: `
  <section class="chat">
    <div v-if="!messages.length" class="welcome">
      <h2>어떤 면접에 가시나요?</h2>
      <p>면접 안내를 붙여 넣거나 일시·장소·출발지를 말해 주세요.<br>도착 기준 시각에 맞는 가는 편·귀가편과 비용, 예약 링크를 찾아 드립니다.</p>
      <div class="chips">
        <button v-for="ex in EXAMPLES" :key="ex" class="chip" @click="send(ex)">{{ ex }}</button>
      </div>
    </div>

    <div v-else class="thread">
      <template v-for="(m, i) in messages" :key="i">
        <div v-if="m.role === 'user'" class="msg-user">
          <div v-if="m.files && m.files.length" class="files">
            <span v-for="f in m.files" :key="f" class="file-chip"><Icon name="clip" :size="14"/><span>{{ f }}</span></span>
          </div>
          <div class="bubble">{{ m.text }}</div>
        </div>
        <div v-else class="msg-ai">
          <div class="avatar" aria-hidden="true">✦</div>
          <div class="body">
            <StepList v-if="m.pending || m.progress || m.steps" :live="m.live" :progress="m.progress || legacy(m)" :running="m.pending"/>
            <div v-if="m.error" class="notice bad">{{ m.error }}</div>
            <AnswerBlock v-else-if="!m.pending" :msg="m" :session-id="store.currentId" @send="send"/>
          </div>
        </div>
      </template>
    </div>

    <div class="composer-wrap">
      <div class="composer" :class="{ drag }" @dragover.prevent="drag = true" @dragleave="drag = false" @drop.prevent="onDrop">
        <div v-if="files.length" class="composer-files">
          <span v-for="(f, i) in files" :key="i" class="file-chip">
            <img v-if="f.url" :src="f.url" alt=""><Icon v-else name="clip" :size="14"/>
            <span>{{ f.file.name }}</span>
            <button class="icon-btn" style="width:28px;height:28px" :aria-label="f.file.name + ' 빼기'" @click="removeFile(i)"><Icon name="x" :size="14"/></button>
          </span>
        </div>
        <label class="sr-only" for="msg">메시지</label>
        <textarea id="msg" ref="box" rows="1" v-model="text" :placeholder="files.length ? '첨부와 함께 보낼 말 (비워도 됩니다)' : '면접 안내를 붙여 넣거나 물어보세요'"
          @input="grow" @keydown="onKey" @paste="onPaste"></textarea>
        <div class="tools">
          <button class="icon-btn" title="안내 첨부 (스크린샷·.txt·.eml)" aria-label="안내 첨부" @click="picker.click()"><Icon name="clip"/></button>
          <input ref="picker" type="file" multiple :accept="ACCEPT" hidden @change="onPick">
          <button class="icon-btn" :title="googleOn ? '메일함에서 면접 메일 찾기' : 'Google 연결 후 쓸 수 있습니다'" aria-label="메일함에서 찾기"
            :disabled="busy" @click="mailSearch"><Icon name="mail"/></button>
          <span class="spacer"></span>
          <button class="send" :disabled="!canSend" aria-label="보내기" @click="send()"><span v-if="busy" class="spin"></span><Icon v-else name="send" :size="18"/></button>
        </div>
      </div>
      <div class="composer-note">시각·요금은 조회 결과 기준입니다. 잔여석과 최종 운행 여부는 예약 화면에서 확인하세요.</div>
    </div>
  </section>`,
};
