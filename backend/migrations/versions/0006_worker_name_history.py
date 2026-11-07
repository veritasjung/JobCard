"""근로자 옛 표시 이름 기록 (Phase 0.2 개인정보 보호 보완).

Revision ID: 0006_worker_name_history
Revises: 0005_access_code_cipher
Create Date: 2026-11-07

왜: 근로자 이름을 바꾸면 이미 저장된 직무 원문·문장에 남은 옛 실명을 가릴 수 없었다(가리기 명단이 현재 이름뿐).
옛 이름을 이 표에 남겨 가리기·AI 전송 직전 게이트 대상에 넣는다. 근로자를 삭제하면 이 행도 함께 지운다.

0002~0005와 같이 "이미 돼 있으면 건너뛰기"로 써서, 중간에 멈춘 뒤 다시 돌려도 head에 도달한다.
이 파일은 배포 후 고치지 않는다.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006_worker_name_history"
down_revision: Union[str, None] = "0005_access_code_cipher"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "worker_name_history" not in set(sa.inspect(bind).get_table_names()):
        op.create_table(
            "worker_name_history",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("worker_id", sa.String(), sa.ForeignKey("workers.id"), nullable=False),
            sa.Column("employer_id", sa.String(), sa.ForeignKey("employers.id"), nullable=False),
            sa.Column("name", sa.String(), nullable=False),
            sa.Column("changed_at", sa.DateTime(), nullable=False),
        )
    indexes = {i["name"] for i in sa.inspect(bind).get_indexes("worker_name_history")}
    for name, column in (("ix_worker_name_history_worker_id", "worker_id"),
                         ("ix_worker_name_history_employer_id", "employer_id")):
        if name not in indexes:
            op.create_index(name, "worker_name_history", [column])


def downgrade() -> None:
    op.drop_table("worker_name_history")
