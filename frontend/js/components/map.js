// 이동 동선 지도 (SPEC §6.5): 집·출발 터미널·도착 터미널·면접장을 점으로, 점마다 출·도착 시각만. 시내는 점선, 도시 간은 실선.
// map = { points: [{key, name, lat, lng, times: [{label, at}]}], lines: [{style: "city"|"intercity", a, b}] } (서버 route_map.py)
// 지도를 못 불러오면(키 없음·도메인 미등록·네트워크) 같은 정보를 시각 목록으로 보여 준다.
import { kakaoReason, loadKakao } from "../kakao.js";
import { hm } from "../util.js";
import { Icon } from "./common.js";

const { ref, onMounted, onBeforeUnmount } = Vue;
const NEAR_DEG = 0.25;   // 이 안에 모인 점은 라벨을 좌우로 갈라 놓는다 (예: 집과 동대구역)

/** 가까운 점끼리 묶어 좌우(경도) + 상하(위도)로 라벨을 갈라 놓는다 (예: 수서와 면접장). 혼자인 점은 오른쪽 */
export function labelSides(points) {
  const side = new Array(points.length).fill(null);
  points.forEach((p, i) => {
    if (side[i]) return;
    const group = points.map((q, j) => ({ j, lat: q.lat, lng: q.lng })).filter(({ j }) =>
      !side[j] && Math.abs(points[j].lat - p.lat) < NEAR_DEG && Math.abs(points[j].lng - p.lng) < NEAR_DEG);
    if (group.length === 1) { side[i] = "right"; return; }
    const byLng = [...group].sort((a, b) => a.lng - b.lng);
    const byLat = [...group].sort((a, b) => b.lat - a.lat);   // 북쪽(위도 큼)이 위, 남쪽이 아래
    const vPos = new Map(byLat.map(({ j }, k) => [j, k % 2 === 0 ? "up" : "down"]));
    byLng.forEach(({ j }, k) => { side[j] = `${k % 2 === 0 ? "left" : "right"} ${vPos.get(j)}`; });
  });
  return side;
}

function labelEl(point, side) {
  const root = document.createElement("div");
  root.className = `mk ${side} ${point.key}`;
  const dot = document.createElement("i");
  dot.className = "dot";
  const card = document.createElement("div");
  card.className = "card";
  const nm = document.createElement("div");
  nm.className = "nm";
  nm.textContent = point.name;
  card.appendChild(nm);
  for (const t of point.times) {
    const row = document.createElement("div");
    row.className = "tm";
    row.textContent = `${t.label} ${hm(t.at)}`;
    card.appendChild(row);
  }
  root.append(dot, card);
  return root;
}

const MIN_LEVEL = 1, MAX_LEVEL = 14;   // 카카오맵 축척 단계 (작을수록 확대)

export const RouteMap = {
  components: { Icon },
  // zoomable: 마우스 휠 확대·축소 (오른쪽 패널처럼 페이지 스크롤과 겹치지 않는 곳에서만). 버튼은 늘 쓸 수 있다
  props: { map: Object, zoomable: Boolean },
  setup(props) {
    const el = ref(null);
    const status = ref("loading");   // loading | ready | fallback
    const why = ref("nokey");        // fallback 이유: nokey | sdk | tiles
    let kakao = null, kmap = null, bounds = null, observer = null, zoomTarget = null, zooming = false;
    const shapes = [];
    const fit = () => {
      if (!kmap || !bounds) return;
      zoomTarget = null;
      zooming = false;
      kmap.relayout();
      kmap.setBounds(bounds, 84, 96, 84, 96);
      if (el.value) el.value.dataset.level = String(kmap.getLevel());
    };

    // 지도 그림(타일)이 실제로 뜨는지 본다. 카카오 콘솔에 이 주소(도메인)가 등록되지 않으면 SDK 는 열려도 그림이 안 온다.
    // 8초 안에 안 뜨면 이유와 시각 목록을 보여 주고, 늦게라도 뜨면 지도로 돌아온다.
    let tileTimer = null;
    const tilesLoaded = () => !!el.value && [...el.value.querySelectorAll("img")].some((i) => i.complete && i.naturalWidth >= 128);
    function watchTiles() {
      const started = Date.now();
      tileTimer = setInterval(() => {
        if (tilesLoaded()) {
          clearInterval(tileTimer);
          if (status.value !== "ready") { status.value = "ready"; setTimeout(fit, 50); }
        } else if (Date.now() - started > 8000 && status.value === "ready") {
          why.value = "tiles";
          status.value = "fallback";
        }
        if (Date.now() - started > 45000) clearInterval(tileTimer);
      }, 700);
    }

    onMounted(async () => {
      kakao = await loadKakao();
      if (!kakao || !el.value) { why.value = kakaoReason() === "nokey" ? "nokey" : "sdk"; status.value = "fallback"; return; }
      try {
        const { points, lines } = props.map;
        const ll = points.map((p) => new kakao.maps.LatLng(p.lat, p.lng));
        kmap = new kakao.maps.Map(el.value, { center: ll[0], level: 8 });
        kmap.setZoomable(!!props.zoomable);   // 카드 안 지도는 휠 확대를 끈다 — 휠로 줌되면 페이지 스크롤이 막힌다
        kakao.maps.event.addListener(kmap, "zoom_changed", () => {
          if (el.value) el.value.dataset.level = String(kmap.getLevel());
          if (zooming) applyZoom();   // 버튼으로 시작한 변경이 끝났다 → 남은 목표가 있으면 이어서
        });
        bounds = new kakao.maps.LatLngBounds();
        ll.forEach((x) => bounds.extend(x));
        for (const ln of lines) {
          const line = new kakao.maps.Polyline({
            path: [ll[ln.a], ll[ln.b]], strokeWeight: ln.style === "intercity" ? 5 : 3, strokeColor: "#0071e3",
            strokeOpacity: ln.style === "intercity" ? 0.9 : 0.78, strokeStyle: ln.style === "intercity" ? "solid" : "shortdash",
          });
          line.setMap(kmap);
          shapes.push(line);
        }
        const sides = labelSides(points);
        points.forEach((p, i) => {
          const ov = new kakao.maps.CustomOverlay({ position: ll[i], content: labelEl(p, sides[i]), xAnchor: 0.5, yAnchor: 0.5, zIndex: 3 });
          ov.setMap(kmap);
          shapes.push(ov);
        });
        status.value = "ready";
        fit();
        watchTiles();
        window.addEventListener("resize", fit);
        if (typeof ResizeObserver !== "undefined") {   // 패널 너비·왼쪽 메뉴 접기로 크기가 바뀔 때
          let raf = 0;
          observer = new ResizeObserver(() => { cancelAnimationFrame(raf); raf = requestAnimationFrame(fit); });
          observer.observe(el.value);
        }
      } catch {
        why.value = "sdk";
        status.value = "fallback";
      }
    });
    onBeforeUnmount(() => {
      window.removeEventListener("resize", fit);
      clearInterval(tileTimer);
      if (observer) observer.disconnect();
      shapes.forEach((s) => s.setMap(null));
    });
    const origin = location.origin;
    // 확대·축소 버튼 (오른쪽 위). 전체 보기는 점 4개가 모두 보이는 처음 크기로 되돌린다
    // 카카오 지도는 애니메이션 중에 들어온 단계 변경을 무시한다 → 가려는 단계(zoomTarget)만 기억해 두고,
    // 지금 변경이 끝나면(zoom_changed) 이어서 적용한다. 빠르게 여러 번 눌러도 누른 만큼 움직인다
    function zoom(step) {
      if (!kmap) return;
      const next = Math.min(MAX_LEVEL, Math.max(MIN_LEVEL, (zoomTarget ?? kmap.getLevel()) + step));
      if (zoomTarget === null && next === kmap.getLevel()) return;
      zoomTarget = next;
      if (!zooming) applyZoom();
    }
    function applyZoom() {
      if (zoomTarget === null || zoomTarget === kmap.getLevel()) { zoomTarget = null; zooming = false; return; }
      zooming = true;
      kmap.setLevel(zoomTarget, { animate: true });
    }
    return { el, status, why, origin, hm, zoom, fitAll: fit };
  },
  template: `
    <div class="route-map-wrap">
      <div v-show="status !== 'fallback'" ref="el" class="route-map" role="img" aria-label="이동 동선 지도"></div>
      <div v-if="status === 'loading'" class="map-loading"><span class="spin"></span></div>
      <div v-if="status === 'ready'" class="map-zoom" role="group" aria-label="지도 확대·축소">
        <button type="button" aria-label="확대" title="확대" @click="zoom(-1)">+</button>
        <button type="button" aria-label="축소" title="축소" @click="zoom(1)">−</button>
        <button type="button" aria-label="전체 보기" title="전체 보기" @click="fitAll"><Icon name="fit" :size="18"/></button>
      </div>
      <div v-if="status === 'fallback'" class="stack" style="gap:8px">
        <ul class="map-fallback">
          <li v-for="p in map.points" :key="p.key"><span class="nm">{{ p.name }}</span>
            <span class="muted"><template v-for="(t, i) in p.times" :key="i">{{ i ? ' · ' : '' }}{{ t.label }} {{ hm(t.at) }}</template></span></li>
        </ul>
        <div class="notice small">
          <div v-if="why === 'nokey'">지도 키(KAKAO_JS_KEY)가 설정되지 않아 시각 목록으로 보여 드립니다.</div>
          <div v-else-if="why === 'tiles'">지도 그림을 불러오지 못했습니다. 카카오 개발자 콘솔 → 플랫폼 → Web 의 사이트 도메인에
            <strong>{{ origin }}</strong> 이 등록되어 있는지, 카카오맵 사용 설정이 켜져 있는지 확인해 주세요. 그동안 시각 목록으로 보여 드립니다.</div>
          <div v-else>지도를 불러오지 못해(네트워크 또는 키 문제) 시각 목록으로 보여 드립니다.</div>
        </div>
      </div>
    </div>`,
};
