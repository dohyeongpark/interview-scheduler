"""면접 안내 첨부 → notice_text (notice_input) — 가짜 LLM 으로 검사 (실제 LLM 호출 없음)."""
from __future__ import annotations

import base64
from pathlib import Path

import pytest

from app.agents.notice_input import (MAX_FILES, MAX_IMAGE_BYTES, MAX_NOTICE_CHARS, Attachment, AttachmentError,
                                     AttachmentErrorCode, ImageTranscript, build_notice_input, decode_text,
                                     email_to_text, sniff_image)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 32
HEIC = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 32

SMS = """보낸 사람: 가나다전자 인사팀
받은 시각: 오후 3:12
[가나다전자] 1차 면접 안내
일시: 11월 24일(화) 오후 2시
장소: 서울 강남구 테헤란로 212 멀티캠퍼스 역삼 12층"""


class BadRequestError(Exception):
    """openai.BadRequestError 와 이름만 같은 가짜 (코드는 이름으로 판정)."""


class FakeVisionLLM:
    """with_structured_output(...).invoke(...) 흉내. 큐 원소: ImageTranscript / 'bad' / 예외."""

    def __init__(self, queue: list, log: list):
        self.queue, self.log = queue, log

    def with_structured_output(self, schema, method, include_raw, **kw):
        assert schema is ImageTranscript and include_raw is True
        llm = self

        class Runner:
            def invoke(self, messages):
                llm.log.append((method, messages))
                item = llm.queue.pop(0)
                if isinstance(item, Exception):
                    raise item
                if item == "bad":
                    return {"raw": None, "parsed": None, "parsing_error": ValueError("x")}
                return {"raw": None, "parsed": item, "parsing_error": None}
        return Runner()


def transcript(text=SMS, kind="sms", legible=True) -> ImageTranscript:
    return ImageTranscript(kind=kind, legible=legible, text=text)


def build(pasted=None, attachments=None, queue=None):
    log: list = []
    calls = {"n": 0}

    def factory():
        calls["n"] += 1
        return FakeVisionLLM(queue if queue is not None else [], log)
    result = build_notice_input(pasted, attachments, llm_factory=factory)
    return result, log, calls


# ---- 붙여넣기만 ----

def test_paste_only_is_unchanged_and_llm_not_called():
    res, _, calls = build("  면접 안내\r\n일시: 11/24 14:00  \n")
    assert res.notice_text == "면접 안내\n일시: 11/24 14:00"
    assert calls["n"] == 0
    assert [s["kind"] for s in res.sources] == ["paste"]


def test_nothing_given_is_empty_input():
    with pytest.raises(AttachmentError) as e:
        build("   ")
    assert e.value.code is AttachmentErrorCode.EMPTY_INPUT


# ---- 스크린샷 ----

def test_screenshot_is_transcribed_and_labeled():
    res, log, calls = build(attachments=[Attachment("sms.png", PNG, "image/png")], queue=[transcript()])
    assert calls["n"] == 1
    assert res.notice_text == "[1. 스크린샷 (문자)]\n" + SMS
    method, messages = log[0]
    assert method == "json_schema"
    image_part = messages[1].content[1]
    assert image_part["image_url"]["url"] == "data:image/png;base64," + base64.b64encode(PNG).decode()
    assert res.warnings == []


def test_paste_and_screenshot_are_combined_in_order():
    res, _, _ = build("이 문자 받았어요", [Attachment("a.jpg", JPEG)], queue=[transcript()])
    assert res.notice_text.startswith("[1. 붙여넣은 내용]\n이 문자 받았어요\n\n[2. 스크린샷 (문자)]\n")


def test_mime_is_sniffed_not_trusted():
    # 이름은 .png 지만 실제는 텍스트 → 텍스트로 읽고 LLM 을 부르지 않음
    res, _, calls = build(attachments=[Attachment("fake.png", "면접 안내 본문".encode(), "image/png")])
    assert calls["n"] == 0 and res.sources[0]["kind"] == "text"
    assert sniff_image(WEBP) == "image/webp" and sniff_image(JPEG) == "image/jpeg"


@pytest.mark.parametrize("data, word", [(HEIC, "HEIC"), (b"%PDF-1.7\n...", "PDF"), (b"\x00\x01\x02binary", "지원하지")])
def test_unsupported_files(data, word):
    with pytest.raises(AttachmentError) as e:
        build(attachments=[Attachment("x.bin", data, "application/octet-stream")])
    assert e.value.code is AttachmentErrorCode.UNSUPPORTED_TYPE and word in e.value.message
    assert e.value.code.http_status == 415


def test_unreadable_screenshot():
    with pytest.raises(AttachmentError) as e:
        build(attachments=[Attachment("blur.png", PNG)], queue=[transcript("", kind="no_text", legible=False)])
    assert e.value.code is AttachmentErrorCode.UNREADABLE


def test_partly_unreadable_screenshot_warns():
    text = "일시: 11월 24일 [판독 불가]\n장소: 테헤란로 212"
    res, _, _ = build(attachments=[Attachment("a.png", PNG)], queue=[transcript(text, legible=False)])
    assert "[판독 불가]" in res.notice_text
    assert len(res.warnings) == 1 and "확인" in res.warnings[0]


def test_one_unreadable_among_several_warns_but_continues():
    res, _, _ = build(attachments=[Attachment("a.png", PNG), Attachment("b.png", PNG)],
                      queue=[transcript("", kind="no_text"), transcript()])
    assert res.notice_text == "[1. 스크린샷 (문자)]\n" + SMS
    assert any("a.png" in w for w in res.warnings)


def test_json_schema_rejected_falls_back_to_function_calling():
    res, log, _ = build(attachments=[Attachment("a.png", PNG)],
                        queue=[BadRequestError("response_format json_schema not supported"), transcript()])
    assert [m for m, _ in log] == ["json_schema", "function_calling"]
    assert SMS in res.notice_text


def test_model_without_image_input():
    with pytest.raises(AttachmentError) as e:
        build(attachments=[Attachment("a.png", PNG)], queue=[BadRequestError("Invalid content type. image_url is only supported by certain models")])
    assert e.value.code is AttachmentErrorCode.VISION_UNSUPPORTED
    assert "VISION_MODEL" in e.value.message


def test_vision_call_failure_hides_details():
    with pytest.raises(AttachmentError) as e:
        build(attachments=[Attachment("a.png", PNG)], queue=[TimeoutError("secret-ish detail")])
    assert e.value.code is AttachmentErrorCode.VISION_FAILED
    assert "secret" not in e.value.message


def test_two_bad_outputs_fail():
    with pytest.raises(AttachmentError) as e:
        build(attachments=[Attachment("a.png", PNG)], queue=["bad", "bad"])
    assert e.value.code is AttachmentErrorCode.VISION_FAILED


# ---- 텍스트·메일 파일 ----

def test_cp949_text_file():
    res, _, _ = build(attachments=[Attachment("sms.txt", "면접 일시: 11월 24일".encode("cp949"), "text/plain")])
    assert res.notice_text == "[1. 텍스트 파일]\n면접 일시: 11월 24일"


def test_decode_text_variants():
    assert decode_text("가나다".encode("utf-8-sig")) == "가나다"
    assert decode_text("가나다".encode("utf-16")) == "가나다"


EML = """From: =?UTF-8?B?7J247IKs7YyA?= <hr@example.com>
To: me@example.com
Subject: =?UTF-8?B?W+qwgOuCmOuLpOyghOyekF0gMeywqCDrqbTsoJEg7JWI64K0?=
Date: Wed, 18 Nov 2026 10:00:00 +0900
MIME-Version: 1.0
Content-Type: text/html; charset="utf-8"
Content-Transfer-Encoding: 8bit

<html><body><p>면접 일시: 2026년 11월 24일 14:00</p><p>장소: 테헤란로 212</p></body></html>
""".encode("utf-8")


def test_eml_file_html_body():
    text = email_to_text(EML)
    assert "제목: [가나다전자] 1차 면접 안내" in text
    assert "보낸 사람: 인사팀 <hr@example.com>" in text
    assert "면접 일시: 2026년 11월 24일 14:00" in text and "<p>" not in text


def test_eml_detected_without_extension():
    res, _, calls = build(attachments=[Attachment("mail", EML)])
    assert res.sources[0]["kind"] == "email" and calls["n"] == 0
    assert res.notice_text.startswith("[1. 메일 파일]\n제목:")


# ---- 제한 ----

def test_too_many_files():
    with pytest.raises(AttachmentError) as e:
        build(attachments=[Attachment(f"{i}.txt", b"x") for i in range(MAX_FILES + 1)])
    assert e.value.code is AttachmentErrorCode.TOO_MANY_FILES


def test_image_too_large():
    with pytest.raises(AttachmentError) as e:
        build(attachments=[Attachment("big.png", PNG + b"\x00" * MAX_IMAGE_BYTES)])
    assert e.value.code is AttachmentErrorCode.FILE_TOO_LARGE and "10MB" in e.value.message
    assert e.value.code.http_status == 413


def test_empty_file():
    with pytest.raises(AttachmentError) as e:
        build(attachments=[Attachment("e.txt", b"")])
    assert e.value.code is AttachmentErrorCode.EMPTY_INPUT


def test_long_text_is_truncated_with_warning():
    res, _, _ = build("가" * (MAX_NOTICE_CHARS + 50))
    assert len(res.notice_text) == MAX_NOTICE_CHARS and res.warnings


# ---- 개인 정보 (NFR-02) ----

def test_summary_has_no_text():
    res, _, _ = build("붙여넣은 본문", [Attachment("a.png", PNG)], queue=[transcript()])
    s = res.summary()
    assert "붙여넣은 본문" not in repr(s) and "테헤란로" not in repr(s)
    assert [x["kind"] for x in s["sources"]] == ["paste", "image"]
    assert s["chars"] == len(res.notice_text)
    assert "data=" not in repr(Attachment("a.png", PNG))


# ---- 설정 ----

def test_vision_model_falls_back_to_extract(monkeypatch):
    from app.config import load_settings

    monkeypatch.setenv("EXTRACT_MODEL", "model-extract")
    monkeypatch.delenv("VISION_MODEL", raising=False)
    assert load_settings(Path("does-not-exist.env")).vision_model_name == "model-extract"
    monkeypatch.setenv("VISION_MODEL", "model-vision")
    s = load_settings(Path("does-not-exist.env"))
    assert s.vision_model_name == "model-vision"
    assert "VISION_MODEL" not in s.missing_llm_vars()   # 선택 변수
