// 카카오맵 JavaScript SDK 로더 (SPEC §6.5 이동 동선 지도).
// 키는 GET /api/config 로 받는다 — 브라우저 코드에 들어가는 공개용 JavaScript 키이고, 카카오 콘솔에 등록한 웹 도메인이 보호 수단이다.
// 키가 없거나 SDK 를 못 불러오면 null → 화면은 지도 대신 시각 목록을 보여 준다. 키는 로그·화면에 찍지 않는다.

const SDK_TIMEOUT_MS = 10000;
let loading = null;
let reason = "unknown";   // nokey(키 없음) | sdk(SDK 를 못 불러옴) | ok

/** loadKakao() 가 null 일 때 이유 — 화면이 안내 문구를 고른다 */
export const kakaoReason = () => reason;

async function load() {
  let cfg;
  try { cfg = await (await fetch("/api/config")).json(); } catch { reason = "sdk"; return null; }
  if (!cfg || !cfg.kakao_js_key) { reason = "nokey"; return null; }
  if (window.kakao && window.kakao.maps && window.kakao.maps.LatLng) { reason = "ok"; return window.kakao; }
  return new Promise((resolve) => {
    const s = document.createElement("script");
    s.async = true;
    s.src = `https://dapi.kakao.com/v2/maps/sdk.js?appkey=${encodeURIComponent(cfg.kakao_js_key)}&autoload=false`;
    const timer = setTimeout(() => { reason = "sdk"; resolve(null); }, SDK_TIMEOUT_MS);
    const done = (v) => { clearTimeout(timer); reason = v ? "ok" : "sdk"; resolve(v); };
    s.onerror = () => done(null);
    s.onload = () => {
      try { window.kakao.maps.load(() => done(window.kakao)); } catch { done(null); }
    };
    document.head.appendChild(s);
  });
}

export function loadKakao() {
  if (!loading) loading = load();
  return loading;
}
