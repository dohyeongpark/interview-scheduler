"""1. Gmail API 점검 — T6 search_interview_mails.

확인할 것 (SPEC §10)
- OAuth 동의 → token.json 생성, 프로필 조회
- 면접 키워드 검색 결과의 message_id / thread_id / 제목 / 보낸 사람 / 수신 시각 / 본문
- 본문 디코딩 (text/plain 우선, 없으면 HTML 태그 제거, charset 처리)
- thread_id 로 같은 스레드 메일 묶음 조회 (면접 변경 안내 매칭용)
- 결과 0건일 때 응답 모양 → NO_RESULT

실행: python check_gmail.py [--days 7] [--query "..."] [--max 5] [--reauth]
"""
from __future__ import annotations

import argparse
import base64
import html
import re
from datetime import datetime, timedelta, timezone

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from common import Checker, SkipCheck, save_json, show
from google_auth import get_credentials

KST = timezone(timedelta(hours=9))
DEFAULT_KEYWORDS = "면접 OR 인터뷰 OR interview OR 전형"


def header(headers: list[dict], name: str) -> str:
    return next((h["value"] for h in headers if h["name"].lower() == name.lower()), "")


def decode_part(part: dict) -> str:
    data = part.get("body", {}).get("data")
    if not data:
        return ""
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    ctype = header(part.get("headers", []), "Content-Type")
    m = re.search(r'charset="?([\w-]+)"?', ctype, re.I)
    charset = m.group(1) if m else "utf-8"
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def extract_body(payload: dict) -> tuple[str, str]:
    """(본문, 출처 mimeType). text/plain 우선, 없으면 text/html 태그 제거."""
    plain: list[str] = []
    htmls: list[str] = []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        if mime == "text/plain":
            plain.append(decode_part(part))
        elif mime == "text/html":
            htmls.append(decode_part(part))
        for child in part.get("parts", []) or []:
            walk(child)

    walk(payload)
    if any(p.strip() for p in plain):
        return "\n".join(plain), "text/plain"
    if htmls:
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", "\n".join(htmls), flags=re.S | re.I)
        text = re.sub(r"<br\s*/?>|</p>|</div>", "\n", text, flags=re.I)
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
        return re.sub(r"[ \t]+", " ", text).strip(), "text/html"
    return "", "(없음)"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7, help="최근 N일 (T6 since 기본 7일)")
    ap.add_argument("--query", default=DEFAULT_KEYWORDS, help="Gmail 검색 키워드")
    ap.add_argument("--max", type=int, default=5, help="상세 조회할 메일 수")
    ap.add_argument("--reauth", action="store_true", help="token.json 무시하고 다시 동의")
    args = ap.parse_args()

    c = Checker("Gmail API")
    ctx: dict = {}

    def auth():
        creds = get_credentials(reauth=args.reauth)
        ctx["svc"] = build("gmail", "v1", credentials=creds, cache_discovery=False)
        profile = ctx["svc"].users().getProfile(userId="me").execute()
        email = profile["emailAddress"]
        show("계정", email[:3] + "***@" + email.split("@")[1])
        show("전체 메일 수", profile.get("messagesTotal"))

    def search():
        if "svc" not in ctx:
            raise SkipCheck("인증 실패")
        q = f"({args.query}) newer_than:{args.days}d"
        show("q", q)
        res = ctx["svc"].users().messages().list(userId="me", q=q, maxResults=20).execute()
        save_json("gmail_list", res)
        msgs = res.get("messages", [])
        show("resultSizeEstimate", res.get("resultSizeEstimate"))
        show("가져온 수", len(msgs))
        if not msgs:
            raise SkipCheck("검색 결과 0건 — --days 를 늘리거나 테스트 메일을 보내 보세요")
        ctx["ids"] = [m["id"] for m in msgs]

    def detail():
        if "ids" not in ctx:
            raise SkipCheck("검색 결과 없음")
        mails = []
        for i, mid in enumerate(ctx["ids"][: args.max]):
            msg = ctx["svc"].users().messages().get(userId="me", id=mid, format="full").execute()
            if i == 0:
                save_json("gmail_message_full", msg)
            hs = msg["payload"].get("headers", [])
            body, src = extract_body(msg["payload"])
            received = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, KST)
            mail = {
                "message_id": msg["id"],
                "thread_id": msg["threadId"],
                "subject": header(hs, "Subject"),
                "sender": header(hs, "From"),
                "received_at": received.isoformat(),
                "body_excerpt": body[:500],
            }
            mails.append(mail)
            print(f"    - [{mail['received_at'][:16]}] {mail['subject'][:60]}")
            show("message_id / thread_id", f"{mail['message_id']} / {mail['thread_id']}", 8)
            show("본문 출처 / 길이", f"{src} / {len(body)}자", 8)
            show("본문 앞부분", body[:120].replace("\n", " ") or "(비어 있음)", 8)
        ctx["mails"] = mails
        path = save_json("gmail_t6_output", {"mails": mails})
        show("T6 출력 형식 저장", path)

    def thread():
        if not ctx.get("mails"):
            raise SkipCheck("상세 조회 결과 없음")
        tid = ctx["mails"][0]["thread_id"]
        t = ctx["svc"].users().threads().get(
            userId="me", id=tid, format="metadata", metadataHeaders=["Subject", "Date"]
        ).execute()
        save_json("gmail_thread", t)
        show("thread_id", tid)
        show("스레드 메일 수", len(t.get("messages", [])))
        for m in t.get("messages", []):
            show("-", f"{m['id']}  {header(m['payload'].get('headers', []), 'Subject')[:50]}", 6)

    def no_result():
        if "svc" not in ctx:
            raise SkipCheck("인증 실패")
        res = ctx["svc"].users().messages().list(
            userId="me", q="zzqx_interview_scheduler_no_such_mail_8841", maxResults=5
        ).execute()
        show("응답", res)
        assert "messages" not in res, "0건이어야 하는데 결과가 있음"
        print("    → 'messages' 키가 없음 = NO_RESULT 로 변환")

    def bad_id():
        if "svc" not in ctx:
            raise SkipCheck("인증 실패")
        try:
            ctx["svc"].users().messages().get(userId="me", id="0000000000000000").execute()
        except HttpError as e:
            show("HTTP 상태", e.resp.status)
            show("reason", e.reason)
            return
        raise AssertionError("잘못된 id 인데 오류가 나지 않음")

    c.run("OAuth 인증 + 프로필 조회", auth)
    c.run("면접 메일 검색 (messages.list)", search)
    c.run("메일 상세·본문 추출 (messages.get)", detail)
    c.run("thread_id 로 스레드 조회 (threads.get)", thread)
    c.run("[기대 실패] 검색 0건 응답 모양", no_result)
    c.run("[기대 실패] 없는 message_id → HTTP 오류", bad_id)
    c.summary()


if __name__ == "__main__":
    main()
