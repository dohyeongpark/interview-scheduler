"""외부 API 점검 스크립트 공통 함수.

- .env 로딩, 필수 키 확인
- 원본 응답 JSON 저장 (out/ 아래)
- 점검 항목 실행·요약 (PASS / FAIL / 기대한 실패)
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "out"

load_dotenv(ROOT / ".env")

# 결과를 파일로 리디렉션해도 한글이 깨지지 않게 (Windows 기본 cp949 대신 UTF-8)
for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")


class SkipCheck(Exception):
    """사전 조건이 없어 건너뛰는 항목."""


def env(name: str, required: bool = True) -> str:
    value = os.getenv(name, "").strip()
    if required and not value:
        print(f"[MISSING_API_KEY] {name} 값이 없습니다. {ROOT / '.env'} 에 넣으세요 (.env.example 참고).")
        sys.exit(2)
    return value


def save_json(name: str, data: Any) -> Path:
    """원본 응답을 out/<name>_<시각>.json 으로 저장하고 경로를 돌려준다."""
    OUT_DIR.mkdir(exist_ok=True)
    path = OUT_DIR / f"{name}_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def show(label: str, value: Any, indent: int = 4) -> None:
    print(" " * indent + f"{label}: {value}")


class Checker:
    """점검 항목을 순서대로 실행하고 마지막에 요약을 출력한다."""

    def __init__(self, title: str) -> None:
        self.title = title
        self.results: list[tuple[str, str, str]] = []  # (이름, 상태, 설명)
        print(f"=== {title} ===")

    def run(self, name: str, fn: Callable[[], Any]) -> Any:
        print(f"\n[RUN ] {name}")
        try:
            value = fn()
        except SkipCheck as e:
            self.results.append((name, "SKIP", str(e)))
            print(f"[SKIP] {e}")
            return None
        except Exception as e:  # noqa: BLE001 - 점검 스크립트라 모든 예외를 기록한다
            self.results.append((name, "FAIL", f"{type(e).__name__}: {e}"))
            print(f"[FAIL] {type(e).__name__}: {e}")
            if os.getenv("API_CHECK_DEBUG"):
                traceback.print_exc()
            return None
        self.results.append((name, "PASS", ""))
        print("[PASS]")
        return value

    def summary(self) -> None:
        print(f"\n=== 요약: {self.title} ===")
        for name, status, detail in self.results:
            print(f"  {status:4}  {name}" + (f"  ({detail})" if detail else ""))
        failed = sum(1 for _, s, _ in self.results if s == "FAIL")
        print(f"  결과 파일: {OUT_DIR}")
        sys.exit(1 if failed else 0)
