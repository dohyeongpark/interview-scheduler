"""응답 캐시와 픽스처 저장소 (SPEC §8.2, PLAN §3.1).

- 키: api + endpoint + 정규화한 파라미터(좌표 소수점 넷째 자리 반올림, 키 정렬). API 키는 넣지 않는다.
- ResponseCache: cache_entries 테이블. 정상 응답만 저장. 캐시 실패는 무시한다 (Tool 동작에 영향 없음).
- FixtureStore: tests/fixtures/<api>/<endpoint>_<hash>.json. HTTP 상태와 원본 본문을 그대로 저장한다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import TZ
from app.db import connect, now_iso

log = logging.getLogger(__name__)

COORD_DIGITS = 4


def normalize_params(params: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in sorted(params):
        v = params[k]
        if isinstance(v, float):
            v = round(v, COORD_DIGITS)
        out[k] = v
    return out


def make_key(api: str, endpoint: str, params: dict[str, Any]) -> str:
    canonical = json.dumps(normalize_params(params), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(f"{api}|{endpoint}|{canonical}".encode()).hexdigest()[:16]
    return f"{api}:{endpoint}:{digest}"


class ResponseCache:
    def __init__(self, db_path: Path, ttl_hours: int, ignore_expiry: bool = False):
        self.db_path = db_path
        self.ttl = timedelta(hours=ttl_hours)
        self.ignore_expiry = ignore_expiry

    def get(self, key: str) -> Any | None:
        try:
            conn = connect(self.db_path)
            try:
                row = conn.execute(
                    "SELECT response_json, expires_at FROM cache_entries WHERE key = ?", (key,)
                ).fetchone()
            finally:
                conn.close()
        except sqlite3.Error as e:
            log.warning("cache get 실패 (무시): %s", e)
            return None
        if row is None:
            return None
        if not self.ignore_expiry and datetime.fromisoformat(row["expires_at"]) <= datetime.now(TZ):
            return None
        return json.loads(row["response_json"])

    def set(self, key: str, api: str, response: Any) -> None:
        expires = (datetime.now(TZ) + self.ttl).isoformat(timespec="seconds")
        try:
            conn = connect(self.db_path)
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO cache_entries (key, api, response_json, created_at, expires_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (key, api, json.dumps(response, ensure_ascii=False), now_iso(), expires),
                )
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error as e:
            log.warning("cache set 실패 (무시): %s", e)


@dataclass
class RawResponse:
    status: int
    body: Any  # JSON 이면 dict/list, 아니면 앞부분 문자열


class FixtureStore:
    def __init__(self, root: Path):
        self.root = root

    def path_for(self, key: str) -> Path:
        api, endpoint, digest = key.split(":")
        return self.root / api / f"{endpoint}_{digest}.json"

    def load(self, key: str) -> RawResponse | None:
        path = self.path_for(key)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return RawResponse(status=data["status"], body=data["body"])

    def save(self, key: str, request: dict[str, Any], raw: RawResponse) -> Path:
        path = self.path_for(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {"request": normalize_params(request), "status": raw.status, "body": raw.body}
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
