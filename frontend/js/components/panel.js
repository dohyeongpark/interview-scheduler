// 오른쪽 분할 패널 (SPEC §6.5): 이동 동선 지도 + 구글 캘린더 스타일 일정 충돌 비교. PC(1024px~)에서만.
// 왼쪽 가장자리를 끌어 너비를 조절하고, X 로 접는다. 카드를 누르면 다시 열려 그 카드의 동선·충돌을 보여 준다.
import { closePanel, currentPanelW, setActive, setPanelTab, setPanelWidth, store } from "../store.js";
import { Icon } from "./common.js";
import { ConflictCalendar } from "./conflict_calendar.js";
import { RouteMap } from "./map.js";

const { computed } = Vue;

export const MapPanel = {
  components: { Icon, RouteMap, ConflictCalendar },
  setup() {
    const cur = computed(() => store.panel.items[store.panel.active] || null);
    const hasMap = computed(() => !!(cur.value && cur.value.map));
    const hasCal = computed(() => !!(cur.value && cur.value.calendar));
    const view = computed(() => {
      if (store.panel.tab === "conflict" && hasCal.value) return "conflict";
      if (hasMap.value) return "map";
      return hasCal.value ? "conflict" : "map";
    });
    const heading = computed(() => (view.value === "conflict" ? "일정 충돌 비교" : "이동 동선"));

    function startResize(e) {
      const handle = e.currentTarget;
      const startX = e.clientX;
      const startW = handle.parentElement.getBoundingClientRect().width;
      handle.setPointerCapture(e.pointerId);
      document.body.classList.add("resizing");
      const move = (ev) => setPanelWidth(startW + (startX - ev.clientX));   // 왼쪽으로 끌면 넓어진다
      const up = () => {
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("pointerup", up);
        handle.removeEventListener("pointercancel", up);
        document.body.classList.remove("resizing");
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", up);
      handle.addEventListener("pointercancel", up);
    }
    return { store, cur, hasMap, hasCal, view, heading, startResize, closePanel, setActive, setPanelTab, currentPanelW };
  },
  template: `
  <aside class="panel" aria-label="동선 및 일정 패널" :style="{ width: currentPanelW() + 'px' }">
    <div class="panel-resize" role="separator" aria-orientation="vertical" aria-label="패널 너비 조절" @pointerdown.prevent="startResize"></div>
    <header class="panel-head">
      <div style="min-width:0">
        <div class="panel-title">{{ heading }}</div>
        <div v-if="cur" class="small muted ellipsis">{{ cur.title }}<template v-if="cur.subtitle"> · {{ cur.subtitle }}</template></div>
      </div>
      <button class="icon-btn" aria-label="패널 닫기" title="패널 닫기" @click="closePanel()"><Icon name="x"/></button>
    </header>
    <div v-if="hasMap && hasCal" class="panel-mode" role="tablist" aria-label="보기 전환">
      <div class="seg-tabs">
        <button role="tab" :aria-selected="view === 'map'" :class="{ on: view === 'map' }" @click="setPanelTab('map')">
          <Icon name="map" :size="15"/> 지도
        </button>
        <button role="tab" :aria-selected="view === 'conflict'" :class="{ on: view === 'conflict' }" @click="setPanelTab('conflict')">
          <Icon name="calendar" :size="15"/> 일정 충돌
          <span v-if="cur && cur.conflictsCount" class="seg-count">{{ cur.conflictsCount }}</span>
        </button>
      </div>
    </div>
    <div v-if="store.panel.items.length > 1" class="panel-tabs" role="tablist">
      <button v-for="(it, i) in store.panel.items" :key="it.id" role="tab" :aria-selected="i === store.panel.active"
        class="chip" :class="{ on: i === store.panel.active }" @click="setActive(i)">
        {{ it.title }}<span v-if="it.conflictsCount" class="tab-dot" title="겹치는 일정 있음"></span>
      </button>
    </div>
    <div class="panel-body">
      <RouteMap v-if="cur && view === 'map' && cur.map" :map="cur.map" :key="'m_' + cur.id" zoomable/>
      <ConflictCalendar v-else-if="cur && cur.calendar" :calendar="cur.calendar" :key="'c_' + cur.id"/>
    </div>
  </aside>`,
};
