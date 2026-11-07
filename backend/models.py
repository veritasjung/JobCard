"""ORM 모델.

엔티티: Employer, Worker, Task, Step, Assignment, PerformanceLog.
변경점(평가 반영):
- Employer.login_id/password_hash, Worker.access_code 추가 → 인증 가능
- 모든 FK에 index=True (조회 성능)
- PerformanceLog(assignment_id, step_id) UNIQUE → 단계당 1로그 보장(업서트)
- 미사용 SymbolAsset 테이블 제거(死 코드 정리). 자체 상징 DB는 도입 시점에 재설계한다.
- (0002) Employer.workplace_code 추가, Worker.access_code 평문 → access_code_hash(+힌트·길이).
  접속 코드는 사업장 안에서만 unique다(교차 테넌트 코드 오라클 제거).
- (0003) Worker.note/ai_note_allowed, WorkerConsent(동의 기록), AccessAuditLog(접근 감사, append-only).
  개인정보 보호(Phase 0.2) — docs/privacy/data-map.md 참고.
- (0004) MediaFile(사진·TTS 소유 레코드), Step.symbol_media_id/tts_media_id, Step.tts_audio_url 제거.
  파일은 단기 서명 URL로만 나간다(media.py). DB에는 URL이 아니라 media id와 상대 키만 둔다.
- (0005) Worker.access_code_cipher(사업주 화면에 접속 코드 전체를 보여 주기 위한 암호문).
- (0006) WorkerNameHistory(옛 표시 이름) — 이름을 바꾼 뒤에도 옛 실명을 가리기 위해.
- (0007) DeletedNameKey(삭제한 근로자 이름 키의 HMAC 묘비·앞 두 글자 HMAC),
  Task/Step.name_review_pending·Worker.note_review_pending
  (글에 삭제된 근로자 이름이 남아 사업주 확인이 필요한 행 — 이름 없는 플래그).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from auth import encrypt_access_code, hash_access_code
from codes import new_workplace_code
from database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Employer(Base):
    __tablename__ = "employers"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String, default="")
    org_name: Mapped[str] = mapped_column(String, default="")
    login_id: Mapped[str] = mapped_column(String, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String, default="")
    # 근로자 로그인용 사업장 식별자(codes.py). 서버가 만들고 사업주 화면에 보여 준다.
    # 근로자 접속 코드는 사업장 안에서만 unique이므로, 로그인은 이 코드로 사업장을 먼저 정한다.
    workplace_code: Mapped[str] = mapped_column(String, unique=True, index=True,
                                                default=new_workplace_code)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    tasks: Mapped[list["Task"]] = relationship(back_populates="employer")
    workers: Mapped[list["Worker"]] = relationship(back_populates="employer")


class Worker(Base):
    __tablename__ = "workers"
    __table_args__ = (
        # 접속 코드는 사업장 안에서만 겹치지 않으면 된다. 예전처럼 전역 unique면 다른 사업장이
        # 같은 코드를 못 쓰고, 그 "못 씀"(409)이 남의 사업장 코드를 알려 주는 오라클이 됐다.
        UniqueConstraint("employer_id", "access_code_hash", name="uq_worker_employer_code"),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    employer_id: Mapped[str] = mapped_column(ForeignKey("employers.id"), index=True)
    display_name: Mapped[str] = mapped_column(String, default="근로자")
    # 발달장애인 근로자는 비밀번호 대신 짧은 접속 코드로 로그인한다(현장 디바이스 공유 가정).
    # 평문은 저장하지 않는다 — 로그인 조회용 HMAC(JOBCARD_SECRET, "employer_id:code")(auth.hash_access_code)과
    # 사업주 화면 표시용 암호문(access_code_cipher)만 둔다. 둘 다 시크릿 없이 DB만으로는 코드를 알 수 없다.
    access_code_hash: Mapped[str] = mapped_column(String)
    # 사업주 화면에서 "어느 코드였는지" 알아보는 용도의 뒤 2자리와, 짧은(4~5자리) 예전 코드 경고용 길이.
    access_code_hint: Mapped[str] = mapped_column(String, default="")
    access_code_length: Mapped[int] = mapped_column(Integer, default=0)
    # 사업주 화면에 전체 코드를 보여 주기 위한 암호문(auth.encrypt_access_code, 0005). 로그인은 여전히 해시로 한다.
    # 0005 이전에 만든 근로자는 평문을 알 수 없어 비어 있다 — 그 근로자가 다음에 로그인하거나 코드를 재발급하면 채워진다.
    access_code_cipher: Mapped[str | None] = mapped_column(String, nullable=True)
    # 사업주가 적어 두는 근로자 특성 메모(예: "그림을 선호함"). 장애 특성 같은 민감한 내용이 들어가기 쉬워
    # 기본으로는 AI(해외 LLM)에 보내지 않는다. ai_note_allowed를 사업주가 켜고, 근로자(또는 보호자)의
    # AI 처리 동의(WorkerConsent)가 살아 있을 때만 보낸다(main._sendable_note).
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    ai_note_allowed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # (0006) 메모에 삭제된 근로자 이름이 남아 있다(최종 게이트의 묘비 검사에 걸린다). 이 플래그가 켜진 메모는 AI로
    # 보내지 않고(main._sendable_note), 사업주가 메모를 고치면 다시 계산한다. 이름 자체는 담지 않는다.
    note_review_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    employer: Mapped["Employer"] = relationship(back_populates="workers")

    def set_access_code(self, code: str) -> None:
        """평문 코드를 받아 해시·힌트·길이를 채운다. employer_id가 먼저 정해져 있어야 한다
        (해시에 사업장 id가 섞이므로, 없으면 엉뚱한 사업장 기준 해시가 된다)."""
        if not self.employer_id:
            raise ValueError("employer_id를 먼저 정해야 접속 코드를 해시할 수 있습니다.")
        self.access_code_hash = hash_access_code(self.employer_id, code)
        self.access_code_hint = code[-2:]
        self.access_code_length = len(code)
        self.access_code_cipher = encrypt_access_code(self.employer_id, code)


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    employer_id: Mapped[str] = mapped_column(ForeignKey("employers.id"), index=True)
    title: Mapped[str] = mapped_column(String, default="")
    raw_input: Mapped[str] = mapped_column(Text, default="")
    # 직무 생성 시 사업주가 입력한 현장 맥락. AAC 검색이 업종을 추론하는 데 쓴다.
    # 저장하지 않으면 나중에(검토 화면 후보 조회, 단계 직접 추가) 같은 조건으로
    # 재검색할 수 없어, 생성 시 판정과 후보 목록이 어긋난다.
    business_type: Mapped[str] = mapped_column(String, default="")
    work_environment: Mapped[str] = mapped_column(String, default="")
    # LLM이 생성한 canonical job. 직무 생성 시에만 사용되며, 이후에는 변경되지 않는다.
    job: Mapped[str] = mapped_column(String, default="")
    # (0006) 직무 칸(title·raw_input·business_type·work_environment)에 삭제된 근로자 이름이 남아 있다. 근로자 삭제는
    # 사업주 글을 고치지 않는다(예전 자동 치환이 낱말을 영구히 망가뜨렸다) — 대신 이 플래그로 사업주에게 알리고,
    # 그동안 최종 게이트가 그 글이 든 AI 요청을 막는다. 사업주가 글을 고치면 다시 계산한다.
    name_review_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    # draft -> published -> archived
    status: Mapped[str] = mapped_column(String, default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    employer: Mapped["Employer"] = relationship(back_populates="tasks")
    steps: Mapped[list["Step"]] = relationship(
        back_populates="task", order_by="Step.order_index",
        cascade="all, delete-orphan",
    )


class Step(Base):
    __tablename__ = "steps"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    order_index: Mapped[int] = mapped_column(Integer)
    sentence: Mapped[str] = mapped_column(Text)
    action_type: Mapped[str] = mapped_column(String, default="other")
    # LLM 분해가 준 구체 명사(["바닥","floor"] 등). 직무 생성 시 AAC 검색에 쓴 질의를
    # 그대로 저장한다. 검토 화면에서 후보를 다시 조회할 때 같은 질의를 써야 판정이
    # 어긋나지 않는다(안 그러면 "생성 땐 그림 없음, 후보 조회 땐 매칭 있음"이 된다).
    # 문장을 수정하면 이 값은 무의미해지므로 update_step 에서 비운다.
    symbol_query: Mapped[str] = mapped_column(Text, default="")  # "," 로 이은 문자열
    # 자체 AAC 그림(공개 자산)의 URL. 사업주가 올린 사진은 여기 두지 않고 symbol_media_id로 가리킨다.
    symbol_url: Mapped[str | None] = mapped_column(String, nullable=True)
    symbol_source: Mapped[str] = mapped_column(String, default="fallback")
    needs_fallback: Mapped[bool] = mapped_column(Boolean, default=False)
    # (0006) 단계 문장·검색어에 삭제된 근로자 이름이 남아 있다(Task.name_review_pending과 같은 뜻, 단계 단위).
    name_review_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # (0004) 사진·TTS는 소유 레코드(MediaFile)로 가리킨다. 응답 시점에 단기 서명 URL로 바꾼다(main._step_to_out).
    # 예전처럼 절대 URL을 저장하면 서버 주소가 바뀔 때 깨지고, URL만 알면 누구나 받을 수 있었다.
    symbol_media_id: Mapped[str | None] = mapped_column(ForeignKey("media_files.id"), nullable=True,
                                                        index=True)
    tts_media_id: Mapped[str | None] = mapped_column(ForeignKey("media_files.id"), nullable=True,
                                                     index=True)

    task: Mapped["Task"] = relationship(back_populates="steps")
    # 레코드가 GC로 지워졌으면 None이 된다 — 응답은 그림/음성 없음으로 나가고,
    # 근로자 화면은 브라우저 음성합성으로 대신한다.
    symbol_media: Mapped["MediaFile | None"] = relationship(foreign_keys=[symbol_media_id], lazy="selectin")
    tts_media: Mapped["MediaFile | None"] = relationship(foreign_keys=[tts_media_id], lazy="selectin")


class MediaFile(Base):
    """사업주 소유 파일(업로드 사진·서버 합성 TTS mp3)의 레코드 (Phase 0.3).

    - 파일은 kind별 디렉터리(PHOTO_DIR / TTS_CACHE_DIR) 아래 storage_key(상대 키, "<32hex>.<ext>")에 있다.
      절대 경로·URL은 저장하지 않는다 — 디렉터리나 서버 주소가 바뀌어도 레코드는 그대로 쓸 수 있다.
    - 이 레코드가 있어야 서명 URL을 만들 수 있고(media.signed_url), 단계에 붙일 수 있다(employer_id 일치).
    - 같은 storage_key를 여러 레코드가 가리킬 수 있다(같은 사업장의 같은 문장 TTS, 0004 이전부터 공유되던 파일).
      파일은 그 키를 가리키는 레코드가 하나도 없을 때만 지운다(media.release / media.gc).
    """
    __tablename__ = "media_files"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    employer_id: Mapped[str] = mapped_column(ForeignKey("employers.id"), index=True)
    kind: Mapped[str] = mapped_column(String)  # "photo" | "tts"
    storage_key: Mapped[str] = mapped_column(String, index=True)
    sha256: Mapped[str] = mapped_column(String, default="")
    bytes: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class Assignment(Base):
    __tablename__ = "assignments"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("workers.id"), index=True)
    assigned_date: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)
    status: Mapped[str] = mapped_column(String, default="assigned")


class PerformanceLog(Base):
    __tablename__ = "performance_logs"
    __table_args__ = (
        UniqueConstraint("assignment_id", "step_id", name="uq_log_assignment_step"),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    assignment_id: Mapped[str] = mapped_column(ForeignKey("assignments.id"), index=True)
    step_id: Mapped[str] = mapped_column(ForeignKey("steps.id"), index=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    replay_count: Mapped[int] = mapped_column(Integer, default=0)
    stuck: Mapped[bool] = mapped_column(Boolean, default=False)


class WorkerConsent(Base):
    """근로자(또는 보호자)에게서 받은 동의 기록.

    동의서 원본은 종이로 받는 경우가 많아, 서버에는 "누가(사업주) 언제 어떤 방침 버전으로 받았는지"만 남긴다.
    철회는 행을 지우지 않고 revoked_at을 채운다 — 언제까지 동의가 유효했는지가 나중에 근거가 된다.
    근로자를 삭제하면 이 기록도 함께 지운다(근로자를 식별하는 정보와 같이 묶여 있으므로).
    """
    __tablename__ = "worker_consents"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    worker_id: Mapped[str] = mapped_column(ForeignKey("workers.id"), index=True)
    # privacy.CONSENT_TYPES 중 하나. ai_processing이 있어야 AI 코칭(해외 LLM 전송) 대상이 된다.
    consent_type: Mapped[str] = mapped_column(String)
    # 동의한 사람: self(당사자) / guardian(보호자·법정대리인).
    subject: Mapped[str] = mapped_column(String, default="self")
    policy_version: Mapped[str] = mapped_column(String)
    granted_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 동의 수령을 기록한 사업주 id.
    recorded_by: Mapped[str] = mapped_column(ForeignKey("employers.id"), index=True)


class WorkerNameHistory(Base):
    """근로자의 옛 표시 이름(이름을 바꾸기 전 이름).

    왜: 이름을 바꿔도 이미 저장된 직무 원문·문장에는 옛 실명이 남아 있다. 가리기 명단이 현재 이름뿐이면
    그 옛 실명이 후보 검색·단계 추가·코칭 요청에 실려 해외 LLM으로 나갔다(검증 지적). 그래서 옛 이름도
    가리기·최종 게이트 대상에 넣는다(privacy.employer_people).
    근로자를 삭제하면 이 기록도 함께 지운다 — 삭제 뒤에는 이름을 어디에도 보관하지 않는다(main.delete_worker).
    """
    __tablename__ = "worker_name_history"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    worker_id: Mapped[str] = mapped_column(ForeignKey("workers.id"), index=True)
    # 사업장 단위로 한 번에 읽으므로(가리기 명단) 사업주 id도 둔다.
    employer_id: Mapped[str] = mapped_column(ForeignKey("employers.id"), index=True)
    name: Mapped[str] = mapped_column(String)
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class DeletedNameKey(Base):
    """삭제한 근로자 이름 키의 묘비(tombstone). 평문 이름은 담지 않는다.

    왜: 근로자를 지우면 그 이름이 가리기·게이트 명단에서 빠져, 직무 글·다른 근로자 메모에 남은 이름(특히 '유리'·'하나'
    같은 일반 낱말 이름)이 그 뒤의 AI 요청에 그대로 나갔다(5차 검증 라운드 3: 삭제 후 fail-open). 예전처럼 글을
    '근로자'로 바꿔 지우면 낱말 경계를 넘어 사업주 글이 영구히 망가졌다. 그래서 삭제할 때 그 근로자의 모든 가림 키
    (전체 이름·성 뺀 이름·이름 조각·옛 이름, 비교 사본 꼴)를 HMAC(JOBCARD_SECRET, "deleted-name:<사업주>:<키>")으로만
    남기고, 최종 게이트(ai_gateway)가 보낼 글의 같은 길이 부분 문자열을 모두 해시해 대조한다(privacy.DeletedNames).
    key_len은 대조할 부분 문자열 길이다(1이면 예전에 등록된 한 글자 이름 — 단독 낱말·조사 결합 자리만 본다).
    JOBCARD_SECRET를 바꾸면 이 해시는 더 맞지 않는다(docs/security/secrets.md) — 접속 코드 해시와 같은 제약이다.
    key_len=0인 행은 이름 키가 아니라 사업장마다 하나 두는 '키 세대 확인값'(고정 문자열의 HMAC)이다. 지금 시크릿과
    어긋나면 묘비가 낡았다고 보고 그 사업장의 AI·TTS를 끈다(fail-closed — privacy.DeletedNames.stale).
    """
    __tablename__ = "deleted_name_keys"
    __table_args__ = (
        # 같은 사업장에서 같은 키를 두 번 남기지 않는다(같은 이름의 근로자를 여러 번 지운 경우).
        Index("ix_deleted_name_keys_employer_hmac", "employer_id", "key_hmac", unique=True),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    employer_id: Mapped[str] = mapped_column(ForeignKey("employers.id"), index=True)
    key_len: Mapped[int] = mapped_column(Integer)
    key_hmac: Mapped[str] = mapped_column(String)  # hex 64자
    # 키 앞 두 글자의 HMAC(hex). 게이트가 글의 모든 위치에서 두 글자 HMAC 하나만 계산해 이 값과 맞는 자리에서만 전체
    # 길이를 대조하게 한다 — 길이 종류마다 모든 부분 문자열을 해시하면 긴 라틴 이름이 많은 사업장에서 수십 초가
    # 걸렸다(라운드 4-1 성능 지적). 이 컬럼이 없던 예전 행(None)은 예전처럼 그 길이 전체를 훑는다.
    key_prefix: Mapped[str | None] = mapped_column(String, nullable=True, default=None)
    # 이 행을 만든 시크릿의 키 세대 확인값(key_len=0 행의 key_hmac과 같은 값). 왜: 시크릿 교체 뒤 manage.py
    # forget-stale-deleted-names가 사업장의 묘비를 모두 지워, 교체 뒤 지운 근로자(새 시크릿의 정상 묘비)까지 보호가
    # 풀렸다(라운드 4-3 rotate2.py). forget은 지금 확인값과 다른 세대의 행만 지운다. 0008 이전 행은 None일 수 있다.
    key_gen: Mapped[str | None] = mapped_column(String, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class AccessAuditLog(Base):
    """사업주가 근로자 개인 데이터를 열람·내보내기·삭제한 기록(append-only).

    - 앱 코드에는 수정·삭제 경로가 없다. 아래 매퍼 이벤트가 ORM 수정·삭제를 막고, 행을 지우는 곳은
      보존기간 purge(retention.py) 하나뿐이다(Core delete는 매퍼 이벤트를 거치지 않는다).
    - worker_id에 FK를 걸지 않는다. 근로자를 삭제해도 "누가 언제 그 근로자 데이터를 봤는지"는
      보존기간 동안 남아야 하기 때문이다. 대신 이름 등 식별 정보는 담지 않는다(id만).
    """
    __tablename__ = "access_audit_logs"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    actor_id: Mapped[str] = mapped_column(String, index=True)
    actor_role: Mapped[str] = mapped_column(String, default="employer")
    action: Mapped[str] = mapped_column(String)
    worker_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)
    request_ip: Mapped[str] = mapped_column(String, default="")


def _reject_audit_mutation(_mapper, _connection, _target) -> None:
    raise PermissionError("접근 감사 로그는 고치거나 지울 수 없습니다(보존기간 purge만 허용).")


event.listen(AccessAuditLog, "before_update", _reject_audit_mutation)
event.listen(AccessAuditLog, "before_delete", _reject_audit_mutation)
