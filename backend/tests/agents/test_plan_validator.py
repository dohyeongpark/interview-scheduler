

def test_place_query_keeps_the_name_when_address_is_only_a_region():
    """주소가 '대구 동구'뿐이면 이름과 합쳐 검색한다 (주소만 쓰면 구청 근처로 잡힘, 2026-11-20)."""
    from app.agents.plan_validator import place_query
    assert place_query({"address": "대구 동구", "location_name": "한국감정원"}) == "대구 동구 한국감정원"
    assert place_query({"address": "대구 동구 동대구로 441", "location_name": "한국부동산원"}) == "대구 동구 동대구로 441"
    assert place_query({"address": "대구 동구 한국감정원", "location_name": "한국감정원"}) == "대구 동구 한국감정원"
    assert place_query({"location_name": "동대구역"}) == "동대구역" and place_query({"address": "대구 동구"}) == "대구 동구"
    assert place_query({}) is None
