"""삭제 이름 묘비 행마다 키 세대(그때 시크릿의 확인값) 컬럼 (Phase 0.2 개인정보 보호 보완).

Revision ID: 0008_deleted_name_key_gen
Revises: 0007_deleted_name_keys
Create Date: 2026-11-08

왜: JOBCARD_SECRET를 바꾼 뒤 지운 근로자의 묘비는 새 시크릿으로 만든 정상 묘비인데, manage.py
forget-stale-deleted-names가 낡은 사업장의 묘비를 모두 지워 그 근로자 이름이 다시 AI·Google TTS로 나갔다(5차 검증
라운드 4-3 rotate2.py). 행마다 그 행을 만든 시크릿의 확인값(deleted_name_keys의 key_len=0 행과 같은 값)을 남겨,
forget이 지금 시크릿과 세대가 다른 행만 지우게 한다.

기존 행: 사업장에 확인값 행이 하나뿐이면(교체한 적 없음) 그 값으로 채운다. 둘 이상이면(이미 교체함) 어느 세대인지
알 수 없어 비워 둔다 — forget은 그런 행을 '지금 시크릿 확인값 행보다 먼저 만든 행인지'로 가린다(manage.py).

0002~0007과 같이 "이미 돼 있으면 건너뛰기"로 써서, 중간에 멈춘 뒤 다시 돌려도 head에 도달한다.
이 파일은 배포 후 고치지 않는다.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0008_deleted_name_key_gen"
down_revision: Union[str, None] = "0007_deleted_name_keys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {c["name"] for c in sa.inspect(bind).get_columns("deleted_name_keys")}
    if "key_gen" not in columns:
        with op.batch_alter_table("deleted_name_keys") as batch:
            batch.add_column(sa.Column("key_gen", sa.String(), nullable=True))
    # 확인값 행이 하나뿐인 사업장은 모든 행이 그 세대다(교체한 적 없음).
    bind.execute(sa.text(
        "UPDATE deleted_name_keys SET key_gen = ("
        "  SELECT c.key_hmac FROM deleted_name_keys c"
        "  WHERE c.employer_id = deleted_name_keys.employer_id AND c.key_len = 0) "
        "WHERE key_gen IS NULL AND employer_id IN ("
        "  SELECT employer_id FROM deleted_name_keys WHERE key_len = 0"
        "  GROUP BY employer_id HAVING COUNT(*) = 1)"))


def downgrade() -> None:
    with op.batch_alter_table("deleted_name_keys") as batch:
        batch.drop_column("key_gen")
