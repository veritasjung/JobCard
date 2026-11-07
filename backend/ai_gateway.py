"""AI 하네스로 나가는 모든 요청의 최종 개인정보 게이트 (Phase 0.2).

왜: 실명 가리기(privacy.Pseudonymizer)는 호출 경로마다 따로 불렸고, 한 경로라도 빠뜨리거나(AAC 검색의 job 칸,
단계 추가의 검색어) 가리기 규칙이 어떤 꼴을 놓치면 실명이 그대로 해외 LLM·임베딩 API로 나갔다(검증 지적).
그래서 ai_client를 부르는 곳을 이 모듈 하나로 모으고, 보내기 직전에 페이로드(dict/list 안의 모든 문자열)를
정규화해 등록 이름·옛 이름이 부분 문자열로 남았는지 마지막으로 검사한다. 남아 있으면 AI를 부르지 않고 각 기능의
기존 폴백으로 처리한다(분해: 오류, 그림: 폴백 그림, AAC 검색: 빈 결과, 코칭: 빈 제안).

삭제된 근로자 이름 게이트(deleted-name gate): 근로자를 지우면 이름이 명단에서 빠지지만 직무 글·다른 근로자 메모에는
남을 수 있다(근로자 삭제는 사업주 글을 고치지 않는다). 그래서 같은 경계에서 삭제된 이름의 HMAC 묘비
(privacy.DeletedNames)와도 대조해, 걸리면 똑같이 폴백으로 처리한다. 이 로그에는 근로자 id도 남기지 않는다
(이미 지운 사람이다) — "deleted-name gate" 사유만 남긴다.

Google TTS(speech_allowed): 근로자가 들을 문장이라 가린 글을 보낼 수 없다. 현재 등록 이름이나 삭제된 이름이 든
문장은 Google로 보내지 않고 음성 파일 없이 둔다 → 근로자 화면이 브라우저 음성합성(기기 안)으로 읽는다.

main.py는 ai_client를 직접 부르지 않는다(tests/test_privacy_fuzz.py가 확인한다). 새 AI 호출 경로를 만들 때도
이 모듈에 함수를 더해, 게이트를 거치지 않는 길이 생기지 않게 한다.
로그에는 실명을 남기지 않는다(근로자 id만).
"""
from __future__ import annotations

import logging
from typing import Any

import ai_client
from privacy import Pseudonymizer

logger = logging.getLogger("jobcard.ai_gateway")


class PrivacyBlocked(Exception):
    """보낼 글에 실명이 남아 AI 호출을 막았다. 메시지에 이름을 넣지 않는다.

    reason: "name"(현재 근로자 이름) 또는 "deleted-name"(삭제된 근로자 이름) — 사업주 안내 문구를 고르는 데 쓴다.
    """

    def __init__(self, kind: str, reason: str = "name"):
        super().__init__(kind)
        self.reason = reason


def _block_reason(masker: Pseudonymizer, kind: str, payload: Any) -> str | None:
    if masker.hold_reason:
        # 이름 확인 플래그가 켜진 직무·단계(삭제된 근로자 이름이 남음): 묘비 대조와 상관없이 막는다 — 시크릿 교체로
        # 묘비가 맞지 않아도 플래그가 AI를 끈다(라운드 4-2). 사유만 남긴다.
        logger.warning("AI 전송 차단(%s): %s gate", kind, masker.hold_reason)
        return "deleted-name"
    leaked = masker.leaked_workers(payload)
    if leaked is not None:
        ids = sorted({w for w in leaked if w}) or ["(id 없음)"]
        logger.warning("AI 전송 차단(%s): 보낼 글에 근로자 실명이 남아 있습니다. worker_ids=%s", kind, ids)
        return "name"
    if masker.deleted_name_hit(payload):
        logger.warning("AI 전송 차단(%s): deleted-name gate", kind)
        return "deleted-name"
    return None


def _blocked(masker: Pseudonymizer, kind: str, payload: Any) -> bool:
    return _block_reason(masker, kind, payload) is not None


def speech_allowed(masker: Pseudonymizer, text: str) -> bool:
    """이 문장을 Google TTS로 보내도 되는지. 막으면 로그에 사유만 남긴다(이름·id 없음)."""
    reason = masker.speech_blocked(text)
    if reason is None:
        return True
    logger.info("Google TTS 전송 차단: %s gate (브라우저 음성합성으로 대신합니다)", reason)
    return False


def speech_held(reason: str) -> None:
    """이름 확인 플래그가 켜진 단계라 Google TTS로 보내지 않았다는 로그(사유만)."""
    logger.info("Google TTS 전송 차단: %s gate (브라우저 음성합성으로 대신합니다)", reason)


def decompose(masker: Pseudonymizer, raw_input: str, context: dict | None = None) -> dict:
    """분해. 막히면 PrivacyBlocked — 분해에는 규칙 기반 대체가 없으므로 호출한 쪽이 사업주에게 알린다."""
    reason = _block_reason(masker, "decompose", {"raw_input": raw_input, "context": context})
    if reason is not None:
        raise PrivacyBlocked("decompose", reason)
    return ai_client.decompose(raw_input, context)


def _fallback_symbols(keywords: list[str]) -> dict:
    # ai_client.map_symbols가 하네스 장애 때 돌려주는 것과 같은 모양(폴백 그림).
    return {"symbols": [
        {"keyword": k, "image_url": None, "source": "fallback", "confidence": 0.0, "needs_fallback": True}
        for k in keywords
    ]}


def map_symbols(masker: Pseudonymizer, keywords: list[str], context: dict | None = None) -> dict:
    if _blocked(masker, "map_symbols", {"keywords": keywords, "context": context}):
        # 폴백 결과의 keyword는 화면에 쓰이지 않지만, 실명이 섞인 글을 돌려주지 않게 비운다.
        return _fallback_symbols(["" for _ in keywords])
    return ai_client.map_symbols(keywords, context=context)


def search_aac(masker: Pseudonymizer, query: str, context: dict | None = None, limit: int = 5) -> dict:
    if _blocked(masker, "search_aac", {"query": query, "context": context}):
        # query를 비워 두면 호출한 쪽이 사업주가 입력한 검색어를 그대로 돌려준다(이 응답은 AI로 가지 않는다).
        return {"matches": []}
    return ai_client.search_aac(query, context=context, limit=limit)


def coaching(masker: Pseudonymizer, task_title: str, steps: list[dict], context: dict | None = None,
             allow_llm: bool = True) -> dict:
    if _blocked(masker, "coaching", {"task_title": task_title, "steps": steps, "context": context}):
        return {"summary": "AI 코칭을 불러오지 못했습니다.", "suggestions": []}
    return ai_client.coaching(task_title, steps, context, allow_llm=allow_llm)
