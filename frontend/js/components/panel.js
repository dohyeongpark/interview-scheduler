// 오른쪽 분할 패널 (SPEC §6.5): 이동 동선 지도를 화면 오른쪽 전체 높이에 크게 보여 준다. PC(1024px~)에서만.
// 왼쪽 가장자리를 끌어 너비를 조절하고, X 로 접는다. 카드를 누르면 다시 열려 그 카드의 동선을 보여 준다.
import { closePanel, currentPanelW, setActive, setPanelWidth, store } from "../store.js";
import { Icon } from "./common.js";
import { RouteMap } from "./map.js";

const { computed } = Vue;

export const MapPanel = {
  components: { Icon, RouteMap },
  setup() {
    const cur = computed(() => store.panel.items[store.panel.active] || null);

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
    return { store, cur, startResize, closePanel, setActive, currentPanelW };
  },
  template: `
  <aside class="panel" aria-label="이동 동선 지도" :style="{ width: currentPanelW() + 'px' }">
    <div class="panel-resize" role="separator" aria-orientation="vertical" aria-label="지도 너비 조절" @pointerdown.prevent="startResize"></div>
    <header class="panel-head">
      <div style="min-width:0">
        <div class="panel-title">이동 동선</div>
        <div v-if="cur" class="small muted ellipsis">{{ cur.title }} · {{ cur.subtitle }}</div>
      </div>
      <button class="icon-btn" aria-label="지도 닫기" title="지도 닫기" @click="closePanel()"><Icon name="x"/></button>
    </header>
    <div v-if="store.panel.items.length > 1" class="panel-tabs" role="tablist">
      <button v-for="(it, i) in store.panel.items" :key="it.id" role="tab" :aria-selected="i === store.panel.active"
        class="chip" :class="{ on: i === store.panel.active }" @click="setActive(i)">{{ it.title }}</button>
    </div>
    <div class="panel-body">
      <RouteMap v-if="cur" :map="cur.map" :key="cur.id" zoomable/>
    </div>
  </aside>`,
};
