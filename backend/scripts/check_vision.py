"""스크린샷 글자 옮겨 적기 확인 (notice_input, VISION_MODEL).

backend/.env 의 LLM 설정과 VISION_MODEL(비우면 EXTRACT_MODEL)로 실제 스크린샷을 옮겨 적어 본다.
모델이 이미지 입력을 받지 않으면 VISION_UNSUPPORTED 로 알려 준다. 키는 출력하지 않는다.
옮겨 적은 글은 이 터미널에만 출력하고 파일로 남기지 않는다.

    cd backend
    .venv\\Scripts\\python scripts\\check_vision.py 면접문자.png [메일캡처.jpg ...]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from app.agents.notice_input import Attachment, AttachmentError, build_notice_input  # noqa: E402
from app.config import get_settings  # noqa: E402


def main(paths: list[str]) -> int:
    if not paths:
        print(__doc__)
        return 2
    s = get_settings()
    s.validate_llm()
    print(f"LLM_BASE_URL = {s.llm_base_url}")
    print(f"모델         = {s.vision_model_name}{' (EXTRACT_MODEL)' if not s.vision_model else ''}")
    atts = [Attachment(Path(p).name, Path(p).read_bytes()) for p in paths]
    t0 = time.perf_counter()
    try:
        res = build_notice_input(None, atts, settings=s)
    except AttachmentError as e:
        print(f"[FAIL] {e.code.value} {e.filename or ''}: {e.message}  ({time.perf_counter() - t0:.1f}s)")
        return 1
    print(f"[PASS] {time.perf_counter() - t0:.1f}s  {res.summary()}")
    print("\n--- 옮겨 적은 글 ---\n" + (res.notice_text or ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
