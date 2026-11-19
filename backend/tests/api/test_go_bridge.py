"""/go/kobus·/go/tmoney — 조건이 채워진 배차 목록으로 가는 자동 제출 중간 페이지 (사용 후 수정 2026-11-19)."""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.agents.test_agent_e2e import agent_for


def client():
    agent, _ = agent_for({})
    return TestClient(create_app(agent.settings, agent=agent, validate=False))


def fields(html: str) -> dict[str, str]:
    return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', html))


def test_kobus_page_autosubmits_utf8_form_to_fixed_action():
    with client() as c:
        r = c.get("/go/kobus", params={"dep": "801", "arr": "010", "date": "20261124"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html") and r.headers["cache-control"] == "no-store"
    assert 'method="post" action="https://www.kobus.co.kr/mrs/alcnSrch.do" accept-charset="UTF-8"' in r.text
    assert 'document.getElementById("f").submit()' in r.text and "<noscript>" in r.text
    f = fields(r.text)
    assert (f["deprCd"], f["arvlCd"], f["deprNm"], f["arvlNm"], f["deprDtmAll"]) == ("801", "010", "동대구", "서울경부", "2026. 11. 24. 화")


def test_tmoney_page():
    with client() as c:
        r = c.get("/go/tmoney", params={"dep": "0511601", "arr": "2638201", "date": "2026-11-24", "time": "07:00", "adults": 2})
    assert r.status_code == 200 and 'action="https://txbus.t-money.co.kr/otck/readAlcnList.do"' in r.text
    f = fields(r.text)
    assert (f["depr_Trml_Nm"], f["arvl_Trml_Nm"], f["depr_Dt"], f["depr_Time"], f["ig"]) == ("동서울", "원주", "2026-11-24", "07:00", "2")


@pytest.mark.parametrize("path,params", [
    ("/go/kobus", {"dep": "999", "arr": "010", "date": "20261124"}),            # 모르는 코드
    ("/go/kobus", {"dep": "801", "arr": "801", "date": "20261124"}),            # 같은 터미널
    ("/go/kobus", {"dep": "801", "arr": "010", "date": "20261399"}),            # 없는 날짜
    ("/go/kobus", {"dep": "<s>", "arr": "010", "date": "20261124"}),            # 스크립트 시도
    ("/go/tmoney", {"dep": "0511601", "arr": "2638201", "date": "2026-11-24", "time": "99:99"}),
    ("/go/tmoney", {"dep": "1", "arr": "2638201", "date": "2026-11-24", "time": "07:00"}),
])
def test_bad_values_are_rejected_without_echo(path, params):
    with client() as c:
        r = c.get(path, params=params)
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_LINK"
    assert "<s>" not in r.text and "form" not in r.text


def test_missing_and_overlong_params_use_standard_error():
    with client() as c:
        assert c.get("/go/kobus").status_code == 422
        r = c.get("/go/kobus", params={"dep": "8010000", "arr": "010", "date": "20261124"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_INPUT"
