"""/api/settings, /api/auth/google/status (SPEC §6.4).

GET /api/settings
PUT /api/settings   {home_address?, home_lat?, home_lng?, budget_krw?, arrival_buffer_min?, transfer_buffer_min?}
    - 집 주소만 오면 T3(geocode_place)로 좌표를 찾아 함께 저장
      · 후보가 여러 곳(AMBIGUOUS) → 저장하지 않고 409 + candidates (골라서 home_lat·home_lng 와 다시 보냄)
      · 키 없음·검색 실패 → 주소만 저장하고 경고 (좌표는 동선을 찾을 때 다시 찾음)
    - budget_krw 를 null 로 보내면 예산을 지움
GET /api/auth/google/status → {status, issued_at, expires_at, expires_soon, reason}
    토큰 파일만 읽는다(네트워크 갱신 없음). 토큰 값은 응답에 넣지 않는다.
    Testing 모드 refresh token 은 발급 7일 뒤 만료 → 2일 이하로 남으면 expires_soon
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.errors import ApiProblem
from app.config import TZ
from app.repositories.settings import get_user_settings, update_user_settings

router = APIRouter(tags=["settings"])

TESTING_REFRESH_DAYS = 7
EXPIRES_SOON_DAYS = 2
PUBLIC_KEYS = ("home_address", "home_lat", "home_lng", "budget_krw", "arrival_buffer_min", "transfer_buffer_min",
               "google_status")


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    home_address: str | None = Field(default=None, min_length=1, max_length=200)
    home_lat: float | None = Field(default=None, ge=-90, le=90)
    home_lng: float | None = Field(default=None, ge=-180, le=180)
    budget_krw: int | None = Field(default=None, ge=0, le=10_000_000, description="왕복 기준. null 이면 지움")
    arrival_buffer_min: int | None = Field(default=None, ge=30, le=60)
    transfer_buffer_min: int | None = Field(default=None, ge=0, le=30)

    @model_validator(mode="after")
    def _coords_pair(self) -> "SettingsIn":
        if (self.home_lat is None) != (self.home_lng is None):
            raise ValueError("home_lat 과 home_lng 는 함께 보내야 합니다")
        if self.home_lat is not None and self.home_address is None:
            raise ValueError("좌표는 home_address 와 함께 보내야 합니다")
        return self


class SettingsOut(BaseModel):
    settings: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)


class GoogleStatus(BaseModel):
    status: Literal["CONNECTED", "DISCONNECTED"]
    issued_at: str | None = None
    expires_at: str | None = Field(default=None, description="Testing 모드 refresh token 만료 추정")
    expires_soon: bool = False
    calendar_category_ready: bool = False
    reason: str | None = None


def _public(s: dict[str, Any] | None) -> dict[str, Any]:
    return {k: (s or {}).get(k) for k in PUBLIC_KEYS}


def _agent(request: Request) -> Any:
    return request.app.state.agent


@router.get("/api/settings", response_model=SettingsOut, summary="설정")
def get_settings_api(request: Request) -> SettingsOut:
    return SettingsOut(settings=_public(get_user_settings(_agent(request).settings.db_path)))


@router.put("/api/settings", response_model=SettingsOut, summary="설정 저장 (집 주소는 좌표 찾기)")
def put_settings(body: SettingsIn, request: Request) -> SettingsOut:
    agent = _agent(request)
    fields = body.model_dump(exclude_unset=True)
    warnings: list[str] = []
    if "home_address" in fields and fields["home_address"] is None:
        fields.update(home_lat=None, home_lng=None)
    elif "home_address" in fields and "home_lat" not in fields:
        res = agent.registry.invoke("geocode_place", {"query": fields["home_address"]}, agent.settings)
        if res.ok:
            place = res.data["places"][0]
            fields.update(home_lat=place["lat"], home_lng=place["lng"])
        elif res.error.code.value == "AMBIGUOUS":
            cands = [{"name": c.get("name"), "address": c.get("address"), "lat": c.get("lat"), "lng": c.get("lng")}
                     for c in (res.error.details or {}).get("candidates", [])[:5]]
            raise ApiProblem(409, "AMBIGUOUS_ADDRESS", "주소로 찾은 곳이 여러 곳입니다. 하나를 골라 좌표와 함께 다시 보내 주세요.",
                             candidates=cands)
        else:
            fields.update(home_lat=None, home_lng=None)
            warnings.append("집 주소의 좌표를 찾지 못해 주소만 저장했습니다. 동선을 찾을 때 다시 확인합니다.")
    if not fields:
        raise ApiProblem(422, "INVALID_INPUT", "바꿀 항목이 없습니다.")
    saved = update_user_settings(fields, agent.settings.db_path)
    return SettingsOut(settings=_public(saved), warnings=warnings)


# ---- Google 연결 상태 ----

def _issued_at(path: Any, settings_row: dict[str, Any] | None) -> datetime | None:
    if settings_row and settings_row.get("google_token_issued_at"):
        return datetime.fromisoformat(settings_row["google_token_issued_at"]).astimezone(TZ)
    st = os.stat(path)
    created = getattr(st, "st_birthtime", None) or (st.st_ctime if os.name == "nt" else st.st_mtime)
    return datetime.fromtimestamp(created, TZ)   # 갱신은 내용만 덮어쓰므로 파일 생성 시각 ≈ 동의 시각


def google_status(settings: Any, now: datetime | None = None) -> GoogleStatus:
    from app.integrations.google_auth import has_calendar_manage_scope, has_required_scopes

    path = settings.google_token_file
    if not path.exists():
        return GoogleStatus(status="DISCONNECTED", reason="Google 계정이 연결되지 않았습니다.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return GoogleStatus(status="DISCONNECTED", reason="토큰 파일을 읽을 수 없습니다. 다시 연결하세요.")
    scopes = data.get("scopes") or []
    if isinstance(scopes, str):
        scopes = scopes.split()
    if not has_required_scopes(scopes):
        return GoogleStatus(status="DISCONNECTED", reason="Gmail·Calendar 권한이 부족합니다. 다시 연결하세요.")
    if not data.get("refresh_token"):
        return GoogleStatus(status="DISCONNECTED", reason="갱신 토큰이 없습니다. 다시 연결하세요.")
    issued = _issued_at(path, get_user_settings(settings.db_path))
    now = now or datetime.now(TZ)
    expires = issued + timedelta(days=TESTING_REFRESH_DAYS) if issued else None
    if expires and expires <= now:
        return GoogleStatus(status="DISCONNECTED", issued_at=issued.isoformat(timespec="seconds"),
                            expires_at=expires.isoformat(timespec="seconds"),
                            reason="연결한 지 7일이 지나 만료되었을 수 있습니다. 다시 연결하세요.")
    return GoogleStatus(status="CONNECTED", issued_at=issued.isoformat(timespec="seconds") if issued else None,
                        expires_at=expires.isoformat(timespec="seconds") if expires else None,
                        expires_soon=bool(expires and expires - now <= timedelta(days=EXPIRES_SOON_DAYS)),
                        calendar_category_ready=has_calendar_manage_scope(scopes))


@router.get("/api/auth/google/status", response_model=GoogleStatus, tags=["auth"], summary="Google 연결 상태")
def google_status_api(request: Request) -> GoogleStatus:
    return google_status(_agent(request).settings)
