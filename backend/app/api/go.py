"""예약 사이트 중간 페이지 (SPEC §7, 사용 후 수정 2026-11-19).

GET /go/kobus?dep&arr&date            고속버스(KOBUS) 배차 목록
GET /go/tmoney?dep&arr&date&time&adults  시외버스(티머니) 배차 목록

두 사이트는 조건(한글 표시값·POST 전용)을 GET 링크로 다 채울 수 없다. 이 페이지가 UTF-8 POST 폼을 자동 제출해 사용자의
브라우저가 사이트에 조건을 채운 배차 목록을 연다. 서버는 예매 사이트를 호출하지 않는다(NFR-07).
- 코드·날짜는 코드표(terminals.py)와 형식으로 검증한다. 폼의 주소는 고정이고 값은 모두 이스케이프한다 (임의 주소로 보내지 않음)
"""
from __future__ import annotations

from html import escape

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse

from app.agents.links import NAME, PostForm, kobus_form, tmoney_form
from app.api.errors import ApiProblem

router = APIRouter(prefix="/go", tags=["links"])


def auto_submit_page(provider_name: str, form: PostForm) -> str:
    inputs = "\n".join(f'<input type="hidden" name="{escape(k, quote=True)}" value="{escape(v, quote=True)}">'
                       for k, v in form["fields"].items())
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(provider_name)}로 이동 중</title>
<style>body{{font:16px/1.6 system-ui,"Malgun Gothic",sans-serif;text-align:center;padding:48px 16px;color:#24231f}}
button{{font:inherit;padding:10px 20px;border-radius:999px;border:1px solid #ccc;background:#fff}}</style></head>
<body><p>{escape(provider_name)}로 이동합니다…</p>
<form id="f" method="post" action="{escape(form['action'], quote=True)}" accept-charset="UTF-8">
{inputs}
<noscript><button type="submit">{escape(provider_name)}로 이동</button></noscript>
</form>
<script>document.getElementById("f").submit();</script></body></html>"""


def _page(provider: str, form: PostForm | None) -> HTMLResponse:
    if form is None:
        raise ApiProblem(422, "INVALID_LINK", "예약 링크 값이 올바르지 않습니다. 대화에서 동선을 다시 찾아 주세요.")
    return HTMLResponse(auto_submit_page(NAME[provider], form), headers={"Cache-Control": "no-store"})


@router.get("/kobus", summary="고속버스 배차 목록으로 이동 (조건 자동 입력)", response_class=HTMLResponse)
def go_kobus(dep: str = Query(max_length=3), arr: str = Query(max_length=3), date: str = Query(max_length=8)) -> HTMLResponse:
    return _page("KOBUS", kobus_form(dep, arr, date))


@router.get("/tmoney", summary="시외버스 배차 목록으로 이동 (조건 자동 입력)", response_class=HTMLResponse)
def go_tmoney(dep: str = Query(max_length=7), arr: str = Query(max_length=7), date: str = Query(max_length=10),
              time: str = Query(max_length=5), adults: int = Query(default=1, ge=1, le=9)) -> HTMLResponse:
    return _page("TMONEY_BUS", tmoney_form(dep, arr, date, time, adults))
