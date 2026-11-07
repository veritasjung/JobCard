"""운영 관리 명령.

운영(JOBCARD_ENV=prod)에서는 데모 계정을 만들지 않으므로, 사업주 계정은 이 명령으로 만든다.
비밀번호는 명령줄 인자로 받지 않는다(셸 기록·프로세스 목록에 남는다). 입력 프롬프트나 표준입력으로 받는다.

사용 예 (docker compose):
    docker compose run --rm migrate          # 스키마를 head로(배포 때는 compose가 자동으로 먼저 실행)
    docker compose exec backend python manage.py create-employer --login itda --org "잇다 보호작업장"
    docker compose exec backend python manage.py set-password --login itda
    echo "$PW" | docker compose exec -T backend python manage.py create-employer --login itda --password-stdin
    docker compose exec backend python manage.py purge [--dry-run]   # 보존기간 지난 데이터 삭제(평소에는 scheduler 서비스가 매일 한다)
    docker compose exec backend python manage.py gc-media [--dry-run]  # 고아 사진·TTS만 정리(purge도 함께 한다)
    python manage.py schedule    # 하루 한 번 purge를 도는 루프(compose의 scheduler 서비스가 실행한다)
    docker compose exec backend python manage.py forget-stale-deleted-names [--dry-run] [--recompute-flags]  # 시크릿 교체 뒤 낡은 묘비 정리
"""
from __future__ import annotations

import argparse
import getpass
import signal
import sys
import threading

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from auth import hash_password
from codes import new_workplace_code
import db_migrate
from database import SessionLocal
import maintenance
import media
from models import Employer
import retention

MIN_PASSWORD_LEN = 8
# 사업장 코드(약 10억 가지)가 기존 사업장과 겹칠 때 다시 뽑는 횟수. 실제로는 거의 한 번에 끝난다.
_WORKPLACE_CODE_ATTEMPTS = 5


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        pw = sys.stdin.readline().rstrip("\n")
    else:
        pw = getpass.getpass("비밀번호: ")
        if pw != getpass.getpass("비밀번호 확인: "):
            raise SystemExit("두 비밀번호가 다릅니다.")
    if len(pw) < MIN_PASSWORD_LEN:
        raise SystemExit(f"비밀번호는 {MIN_PASSWORD_LEN}자 이상이어야 합니다.")
    return pw


def create_employer(login: str, name: str, org: str, password: str) -> tuple[str, str]:
    # 운영에서는 migrate 서비스가 먼저 돌았어야 한다(아니면 이유를 적고 멈춘다). 개발이면 여기서 올린다.
    db_migrate.ensure_schema_ready()
    password_hash = hash_password(password)
    with SessionLocal() as db:
        for _ in range(_WORKPLACE_CODE_ATTEMPTS):
            if db.scalar(select(Employer).where(Employer.login_id == login)) is not None:
                raise SystemExit(f"이미 있는 아이디입니다: {login}")
            # 사업장 코드는 서버가 만든다(codes.py). 근로자 기기에 입력해야 하므로 바로 보여 준다.
            emp = Employer(login_id=login, name=name or login, org_name=org,
                           password_hash=password_hash, workplace_code=new_workplace_code())
            db.add(emp)
            try:
                db.commit()
            except IntegrityError:
                # 사업장 코드가 기존 사업장과 우연히 겹쳤거나(전역 unique), 같은 아이디가 동시에
                # 만들어졌다. 롤백 후 아이디부터 다시 확인하고, 아이디 문제가 아니면 새 코드로 재시도한다.
                db.rollback()
                continue
            return emp.id, emp.workplace_code
    raise SystemExit("사업장 코드를 만들지 못했습니다. 다시 시도해 주세요.")


def set_password(login: str, password: str) -> None:
    with SessionLocal() as db:
        emp = db.scalar(select(Employer).where(Employer.login_id == login))
        if emp is None:
            raise SystemExit(f"없는 아이디입니다: {login}")
        emp.password_hash = hash_password(password)
        db.commit()


def migrate() -> None:
    """스키마를 head로 올린다. Alembic 도입 전 DB(alembic_version 없음)는 보정 후 baseline으로 stamp한다."""
    report = db_migrate.migrate()
    if report["adopted_legacy"]:
        added = ", ".join(report["repaired_columns"]) or "없음"
        tightened = ", ".join(report["tightened_columns"]) or "없음"
        print(f"기존(Alembic 도입 전) DB를 baseline으로 등록했습니다. 추가한 컬럼: {added}")
        # NOT NULL 조이기는 테이블을 다시 만들고 NULL을 ''로 채운다. logger.info만으로는 compose 출력에
        # 안 보이므로(로깅 미설정) 여기서 직접 적어 운영자가 백업과 대조할 수 있게 한다.
        print(f"NOT NULL로 바꾼 컬럼(기존 NULL은 빈 문자열로 채움): {tightened}")
    print(f"DB 스키마: {report['from_revision'] or '없음'} -> {report['to_revision']}")


def purge(dry_run: bool) -> None:
    """보존기간이 지난 수행 로그·접근 감사 로그와 어느 단계도 쓰지 않는 TTS 파일을 지운다(retention.py).

    요청을 받는 서버 안에 스케줄러를 두지 않는다 — 백엔드 프로세스가 여러 개가 되면 같은 삭제가 겹친다.
    compose의 scheduler 서비스(`manage.py schedule`)가 하루 한 번 같은 일을 한다. 이 명령은 수동 실행·
    dry-run 확인용이다(docs/privacy/data-map.md "삭제 스케줄").
    """
    db_migrate.ensure_schema_ready()
    with SessionLocal() as db:
        report = retention.purge(db, dry_run=dry_run)
    if not dry_run:
        # 손으로 돌린 purge도 마지막 성공으로 남긴다(/health의 purge, maintenance.py).
        maintenance.record_success(report)
    verb = "지울 대상" if dry_run else "지움"
    print(f"수행 로그 {report['performance_logs']}건 {verb} "
          f"(보존 {retention.performance_log_retention_days()}일)")
    print(f"접근 감사 로그 {report['access_audit_logs']}건 {verb} "
          f"(보존 {retention.access_audit_retention_days()}일)")
    _print_media_report(report, verb)
    if report.get("wal_checkpointed") is False:
        # 다른 연결이 읽는 중이라 WAL을 비우지 못했다. 지운 데이터가 -wal 파일에 남아 있을 수 있다.
        print("경고: WAL 체크포인트를 끝내지 못했습니다. 잠시 뒤 purge를 다시 실행해 주세요.")


def _print_media_report(report: dict, verb: str) -> None:
    print(f"참조 없는 사진·TTS 레코드 {report['media_records']}건 {verb}")
    print(f"레코드 없는 사진 파일 {report['photo_files']}개 {verb}")
    print(f"레코드 없는 TTS 파일 {report['tts_files']}개 {verb} "
          f"(유예 {media.orphan_grace_hours():g}시간)")


def _print_purge_report(report: dict) -> None:
    print(f"수행 로그 {report['performance_logs']}건 지움, 접근 감사 로그 {report['access_audit_logs']}건 지움")
    _print_media_report(report, "지움")
    if report.get("wal_checkpointed") is False:
        print("경고: WAL 체크포인트를 끝내지 못했습니다. 다음 실행에서 다시 합니다.")


def schedule() -> None:
    """purge를 주기마다(기본 24시간, PURGE_INTERVAL_HOURS) 돌리는 루프. compose의 scheduler 서비스가 실행한다.

    컨테이너의 PID 1은 핸들러 없는 SIGTERM을 무시한다(docker stop이 10초 뒤 강제 종료). 그래서 SIGTERM·SIGINT를
    받으면 stop 이벤트를 세워 대기 중이든 아니든 곧바로 끝나게 한다. 삭제 도중이면 그 한 번을 마치고 끝난다.
    """
    stop = threading.Event()

    def _stop(_signum, _frame) -> None:
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):  # 메인 스레드가 아닐 때(테스트) 등
            pass
    print(f"보존기간 삭제 스케줄 시작: {maintenance.default_interval_hours():g}시간마다, "
          f"상태 파일 {maintenance.status_path()}", flush=True)
    maintenance.loop(stop, on_report=_print_purge_report)
    print("보존기간 삭제 스케줄 종료", flush=True)


def stale_deleted_name_employers(db) -> list[str]:
    """삭제된 근로자 이름 묘비가 지금 JOBCARD_SECRET과 맞지 않는(시크릿 교체 전에 만든) 사업장 id들."""
    from models import DeletedNameKey
    from privacy import load_deleted_names

    ids = sorted(set(db.scalars(select(DeletedNameKey.employer_id)).all()))
    return [eid for eid in ids if load_deleted_names(db, eid).stale]


def _stale_rows_filter(db, employer_id: str):
    """이 사업장 묘비 중 지금 시크릿과 세대가 다른 행을 고르는 조건(forget이 지울 행).

    - key_gen이 있으면 지금 확인값과 다른 행(키 세대 확인값 행 key_len=0도 key_gen이 자기 값이다).
    - key_gen이 없는 예전 행(0008 이전, 이미 교체한 사업장)은 지금 시크릿 확인값 행보다 먼저 만든 행만. 지금 확인값
      행이 없으면(교체 뒤 아무도 지우지 않음) 모두 낡았다. 확인값 행 자체는 key_hmac으로 가린다.
    """
    from sqlalchemy import and_, or_
    from models import DeletedNameKey
    from privacy import DeletedNames

    current = DeletedNames.keycheck(employer_id)
    since = db.scalar(select(DeletedNameKey.created_at).where(
        DeletedNameKey.employer_id == employer_id, DeletedNameKey.key_len == 0,
        DeletedNameKey.key_hmac == current))
    legacy = DeletedNameKey.key_gen.is_(None)
    old_legacy = and_(legacy, DeletedNameKey.key_len == 0, DeletedNameKey.key_hmac != current)
    if since is None:
        old_legacy = or_(old_legacy, and_(legacy, DeletedNameKey.key_len != 0))
    else:
        old_legacy = or_(old_legacy, and_(legacy, DeletedNameKey.key_len != 0, DeletedNameKey.created_at < since))
    return and_(DeletedNameKey.employer_id == employer_id,
                or_(and_(DeletedNameKey.key_gen.is_not(None), DeletedNameKey.key_gen != current), old_legacy))


def _recompute_review_flags(db, employer_id: str) -> list[str]:
    """forget 뒤 남은(지금 세대) 묘비로 이 사업장의 직무·단계·메모 '이름 확인' 플래그를 처음부터 다시 계산한다.

    왜: 묘비가 낡은 동안에는 플래그를 다시 계산하지 않는다(main._refresh_task_review). 그래서 운영자가 문서 절차대로
    forget 전에 글을 고쳐도 플래그가 켜진 채 남았고, forget 뒤에도 꺼지지 않아 그 직무의 AI가 계속 꺼져 있었다(라운드
    4-3 rotate2.py minor). 다만 옛 세대 묘비를 지운 뒤에는 고치지 않은 글에 남은 옛 이름을 알아보지 못해, 다시 계산하면
    그 글의 플래그도 꺼진다. 그래서 운영자가 '플래그 켜진 글을 모두 고쳤다'고 확인했을 때만(--recompute-flags) 돈다.
    교체 뒤에 지운 근로자 이름이 남은 글은 지금 세대 묘비와 맞아 계속 켜진다.
    돌려주는 것: 떼어 낸 TTS media id들(커밋 뒤 media.release).
    """
    import main
    from models import Task, Worker
    from privacy import employer_people, load_deleted_names, Pseudonymizer

    masker = Pseudonymizer(employer_people(db, employer_id), deleted=load_deleted_names(db, employer_id))
    stale_tts: list[str] = []
    for task in db.scalars(select(Task).where(Task.employer_id == employer_id)).all():
        stale_tts.extend(main._refresh_task_review(task, masker))
    for worker in db.scalars(select(Worker).where(Worker.employer_id == employer_id)).all():
        worker.note_review_pending = masker.mentions_deleted(worker.note or "")
    return stale_tts


def forget_stale_deleted_names(dry_run: bool, recompute_flags: bool = False) -> None:
    """시크릿을 바꿔 대조할 수 없게 된(옛 세대) 묘비만 지운다(그 사업장의 AI·TTS가 다시 켜진다).

    왜: 묘비는 평문 없이 HMAC만 있어 새 시크릿으로 다시 만들 수 없다. 낡은 묘비가 있는 사업장은 AI·Google TTS가 모두
    꺼진다(fail-closed — privacy.DeletedNames.stale). 운영자가 그 사업장의 '이름 확인 필요' 직무·메모를 사업주와
    함께 고친 뒤 이 명령으로 낡은 묘비를 지운다.
    - 지금 시크릿으로 만든 묘비(교체 뒤에 지운 근로자)와 지금 시크릿 확인값 행은 남긴다. 예전에는 사업장의 묘비를 모두
      지워, 교체 뒤 지운 근로자 이름이 다시 AI·Google TTS로 나갔다(5차 검증 라운드 4-3 rotate2.py).
    - 이름 확인 플래그는 기본으로 그대로 둔다(fail-closed): 켜진 글은 사업주가 한 번 더 저장하면 지금 묘비로 다시
      계산된다. recompute_flags=True(--recompute-flags)면 남은 묘비로 바로 다시 계산한다(_recompute_review_flags) —
      고친 글은 풀리고 지금 세대 묘비와 맞는 글은 켜진 채 남지만, 고치지 않은 글에 남은 옛 세대 이름은 알아보지 못해
      그 플래그도 꺼진다. 플래그 켜진 글을 모두 고친 뒤에만 쓴다(docs/security/secrets.md 3절).
    """
    from models import DeletedNameKey
    from sqlalchemy import delete as sa_delete

    db_migrate.ensure_schema_ready()
    released: list[str] = []
    with SessionLocal() as db:
        stale = stale_deleted_name_employers(db)
        for eid in stale:
            cond = _stale_rows_filter(db, eid)
            n = len(db.scalars(select(DeletedNameKey.id).where(cond)).all())
            print(f"사업장 {eid}: 낡은 묘비 {n}행 {'지울 대상(dry-run)' if dry_run else '지움'}")
            if not dry_run:
                db.execute(sa_delete(DeletedNameKey).where(cond))
                if recompute_flags:
                    db.flush()
                    released.extend(_recompute_review_flags(db, eid))
        if not dry_run:
            db.commit()
            if released:
                media.release(db, released, unlink_tts=True)
    if not stale:
        print("낡은 묘비가 있는 사업장이 없습니다.")
    elif not dry_run and not recompute_flags:
        print("이름 확인 플래그는 그대로 둡니다. 고친 글은 사업주가 한 번 더 저장하면 풀립니다"
              "(모두 고쳤다면 --recompute-flags로 바로 다시 계산).")


def gc_media(dry_run: bool) -> None:
    """고아 사진·TTS 정리(media.gc)만 따로 돌린다. purge도 매번 같은 정리를 하므로, 보통은 scheduler의 매일 purge로 충분하다.

    디스크가 갑자기 찼거나 마이그레이션(0004) 직후 옛 파일을 바로 확인하고 싶을 때 쓴다. --dry-run으로 먼저 본다.
    """
    db_migrate.ensure_schema_ready()
    with SessionLocal() as db:
        report = media.gc(db, dry_run=dry_run)
    verb = "지울 대상(dry-run)" if dry_run else "지움"
    _print_media_report(report, verb)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="manage.py", description="JOB CARD 운영 관리")
    sub = parser.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("create-employer", help="사업주 계정 만들기")
    c.add_argument("--login", required=True)
    c.add_argument("--name", default="")
    c.add_argument("--org", default="")
    c.add_argument("--password-stdin", action="store_true")

    p = sub.add_parser("set-password", help="사업주 비밀번호 바꾸기")
    p.add_argument("--login", required=True)
    p.add_argument("--password-stdin", action="store_true")

    sub.add_parser("migrate", help="DB 스키마를 최신(head)으로 올리기 — 배포 때 migrate 서비스가 실행")

    g = sub.add_parser("purge", help="보존기간 지난 수행 로그·접근 감사 로그·미참조 TTS 파일 삭제")
    g.add_argument("--dry-run", action="store_true", help="지우지 않고 개수만 보여 주기")

    sub.add_parser("schedule", help="하루 한 번 purge를 도는 루프(compose scheduler 서비스용)")

    m = sub.add_parser("gc-media", help="레코드 없는 사진·TTS 파일과 어느 단계도 쓰지 않는 레코드 삭제")
    m.add_argument("--dry-run", action="store_true", help="지우지 않고 개수만 보여 주기")

    f = sub.add_parser("forget-stale-deleted-names",
                       help="JOBCARD_SECRET 교체로 대조할 수 없게 된 옛 세대 삭제 이름 묘비 지우기")
    f.add_argument("--dry-run", action="store_true", help="지우지 않고 대상만 보여 주기")
    f.add_argument("--recompute-flags", action="store_true",
                   help="플래그 켜진 글을 모두 고친 뒤: 남은 묘비로 이름 확인 플래그를 바로 다시 계산")

    args = parser.parse_args(argv)
    if args.cmd == "migrate":
        migrate()
        return
    if args.cmd == "purge":
        purge(args.dry_run)
        return
    if args.cmd == "schedule":
        schedule()
        return
    if args.cmd == "gc-media":
        gc_media(args.dry_run)
        return
    if args.cmd == "forget-stale-deleted-names":
        forget_stale_deleted_names(args.dry_run, args.recompute_flags)
        return
    pw = _read_password(args.password_stdin)
    if args.cmd == "create-employer":
        emp_id, workplace_code = create_employer(args.login, args.name, args.org, pw)
        print(f"사업주 계정을 만들었습니다: {args.login} ({emp_id})")
        print(f"사업장 코드: {workplace_code} (근로자 기기의 로그인 화면에 한 번 입력해 두세요)")
    else:
        set_password(args.login, pw)
        print(f"비밀번호를 바꿨습니다: {args.login}")


if __name__ == "__main__":
    main()
