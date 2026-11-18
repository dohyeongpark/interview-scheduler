"""4. 카카오 로컬 API 점검 — T3 geocode_place, T5 search_lodging_area.

확인할 것 (SPEC §10, §12)
- 주소 검색 → 좌표 (x=경도, y=위도 문자열)
- 주소로 안 나오는 장소명은 키워드 검색으로 보완
- 결과 여러 건(AMBIGUOUS) / 0건(NO_RESULT) 응답 모양
- 숙박(AD5) 카테고리 검색: total_count / pageable_count / is_end
- 제한 값: radius 최대 20000m, size 최대 15, page 최대 45 → 넘기면 400 인지

실행: python check_kakao.py [--place "멀티캠퍼스 역삼"] [--radius 1000]
"""
from __future__ import annotations

import argparse
from typing import Any

import requests

from common import Checker, env, save_json, show

BASE = "https://dapi.kakao.com/v2/local"
GANGNAM_STATION = (37.4979, 127.0276)  # (lat, lng)


class KakaoError(Exception):
    def __init__(self, status: int, body: Any):
        super().__init__(f"HTTP {status} {body}")
        self.status, self.body = status, body


def call(path: str, key: str | None = None, **params: Any) -> dict:
    key = key if key is not None else env("KAKAO_REST_API_KEY")
    r = requests.get(f"{BASE}/{path}", params=params,
                     headers={"Authorization": f"KakaoAK {key}"}, timeout=10)
    try:
        body = r.json()
    except ValueError:
        body = r.text[:200]
    if r.status_code != 200:
        raise KakaoError(r.status_code, body)
    return body


def to_place(doc: dict) -> dict:
    return {
        "name": doc.get("place_name") or doc.get("address_name"),
        "address": doc.get("road_address_name") or doc.get("address_name")
                   or (doc.get("road_address") or {}).get("address_name"),
        "lat": float(doc["y"]),
        "lng": float(doc["x"]),
        "place_url": doc.get("place_url"),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--address", default="서울 강남구 테헤란로 212", help="주소 검색 예")
    ap.add_argument("--place", default="멀티캠퍼스 역삼", help="키워드 검색 예 (장소명)")
    ap.add_argument("--radius", type=int, default=1000, help="숙박 검색 반경 m (T5 기본 1000)")
    args = ap.parse_args()
    env("KAKAO_REST_API_KEY")

    c = Checker("카카오 로컬 API")

    def address():
        data = call("search/address.json", query=args.address)
        save_json("kakao_address", data)
        show("meta", data["meta"])
        for d in data["documents"][:3]:
            show("-", f"{d['address_name']} ({d.get('address_type')})  lat={d['y']} lng={d['x']}", 6)
        assert data["documents"], "주소 검색 결과 0건"
        show("T3 출력 예", to_place(data["documents"][0]))

    def keyword():
        data = call("search/keyword.json", query=args.place, size=5)
        save_json("kakao_keyword", data)
        show("meta.total_count", data["meta"]["total_count"])
        for d in data["documents"]:
            show("-", f"{d['place_name']} | {d['road_address_name'] or d['address_name']} | {d['category_group_name']}", 6)
        # 주소 검색은 장소명을 못 찾는다는 점도 같이 확인 → T3 는 주소 → 키워드 순으로 보완
        addr = call("search/address.json", query=args.place)
        show(f"같은 질의 '{args.place}' 주소 검색 결과 수", len(addr["documents"]))

    def ambiguous():
        data = call("search/keyword.json", query="스타벅스", size=15)
        meta = data["meta"]
        show("total_count / pageable_count", f"{meta['total_count']} / {meta['pageable_count']}")
        show("same_name", meta.get("same_name"))
        assert len(data["documents"]) >= 2
        print("    → 2곳 이상이고 구분할 수 없으면 AMBIGUOUS")

    def no_result():
        a = call("search/address.json", query="존재하지않는주소 99999번길 99999")
        k = call("search/keyword.json", query="zzqx면접장없는장소8841")
        show("주소 / 키워드 documents 수", f"{len(a['documents'])} / {len(k['documents'])}")
        assert not a["documents"] and not k["documents"]
        print("    → documents 가 빈 배열 = NO_RESULT (HTTP 는 200)")

    def lodging():
        lat, lng = GANGNAM_STATION
        data = call("search/category.json", category_group_code="AD5",
                    x=lng, y=lat, radius=args.radius, size=15, sort="distance")
        save_json("kakao_lodging", data)
        meta = data["meta"]
        show("반경", f"{args.radius}m")
        show("total_count / pageable_count / is_end", f"{meta['total_count']} / {meta['pageable_count']} / {meta['is_end']}")
        for d in data["documents"][:5]:
            show("-", f"{d['place_name']} | {d['distance']}m | {d['place_url']}", 6)
        print("    → T5 count 는 total_count, samples 는 documents 앞 5개 (가격 필드 없음)")

    def limit(name: str, **params: Any):
        def run():
            lat, lng = GANGNAM_STATION
            base = {"category_group_code": "AD5", "x": lng, "y": lat, "radius": 1000, "size": 15, "page": 1}
            base.update(params)
            try:
                data = call("search/category.json", **base)
            except KakaoError as e:
                if e.status != 400:
                    raise
                show("결과", f"{e} → INVALID_INPUT (Tool 에서 미리 막기)")
                return
            show("결과", f"오류 없이 응답 (documents {len(data['documents'])}건) → 제한 값 재확인 필요")
        return run

    def bad_key():
        try:
            call("search/address.json", key="invalid-key", query=args.address)
        except KakaoError as e:
            show("결과", f"{e} → AUTH_FAILED")
            assert e.status in (401, 403)
            return
        raise AssertionError("잘못된 키인데 성공")

    c.run("T3 주소 검색 → 좌표", address)
    c.run("T3 키워드(장소명) 검색", keyword)
    c.run("[실패 코드] 여러 건 → AMBIGUOUS", ambiguous)
    c.run("[실패 코드] 0건 → NO_RESULT", no_result)
    c.run(f"T5 숙박(AD5) 카테고리 검색 (강남역 {args.radius}m)", lodging)
    c.run("[제한] radius=20001", limit("radius", radius=20001))
    c.run("[제한] size=16", limit("size", size=16))
    c.run("[제한] page=46", limit("page", page=46))
    c.run("[기대 실패] 잘못된 REST 키", bad_key)
    c.summary()


if __name__ == "__main__":
    main()
