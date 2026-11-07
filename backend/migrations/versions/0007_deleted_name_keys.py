"""삭제한 근로자 이름 키의 HMAC 묘비 + 이름 확인 필요 플래그 (Phase 0.2 개인정보 보호 보완).

Revision ID: 0007_deleted_name_keys
Revises: 0006_worker_name_history
Create Date: 2026-11-07

왜: 근로자를 지울 때 직무 글 속 그 이름을 '근로자'로 바꾸던 방식은 (1) 일반 낱말 이름('유리'·'하나')은 건너뛰어
삭제 뒤 그 이름이 AI로 그대로 나갔고(명단에서 빠져 게이트도 몰랐다), (2) 그 밖의 이름은 낱말 경계를 넘어 사업주 글을
영구히 망가뜨렸다('컵도 현장' → '컵근로자장'). 이 리비전은
1. deleted_name_keys: 삭제한 근로자의 가림 키를 HMAC으로만 남긴다(평문 없음). 최종 게이트가 이것과 대조한다.
   key_prefix는 키 앞 두 글자의 HMAC이다 — 게이트가 글의 위치마다 두 글자 HMAC 하나로 후보 자리를 고른 뒤에만
   전체 길이를 대조하게 해, 묘비가 많아도 글 길이에 비례하는 시간으로 끝난다(라운드 4-1 성능 지적).
2. tasks.name_review_pending, steps.name_review_pending, workers.note_review_pending: 글에 삭제된 이름이 남아 사업주가
   고쳐야 하는 행(이름 없는 플래그). 기존 행은 모두 false로 시작한다.

0002~0006과 같이 "이미 돼 있으면 건너뛰기"로 써서, 중간에 멈춘 뒤 다시 돌려도 head에 도달한다.
이 파일은 배포 후 고치지 않는다.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_deleted_name_keys"
down_revision: Union[str, None] = "0006_worker_name_history"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_FLAGS = (("tasks", "name_review_pending"), ("steps", "name_review_pending"), ("workers", "note_review_pending"))


def _columns(bind, table: str) -> set[str]:
    # 매번 새 Inspector를 만든다(캐시된 Inspector는 DDL 뒤의 모양을 못 본다).
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if "deleted_name_keys" not in set(sa.inspect(bind).get_table_names()):
        op.create_table(
            "deleted_name_keys",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("employer_id", sa.String(), sa.ForeignKey("employers.id"), nullable=False),
            sa.Column("key_len", sa.Integer(), nullable=False),
            sa.Column("key_hmac", sa.String(), nullable=False),
            sa.Column("key_prefix", sa.String(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
    if "key_prefix" not in _columns(bind, "deleted_name_keys"):
        # 이 리비전의 앞선 초안(key_prefix 없음)으로 만든 표에도 붙인다. 예전 행은 None — 게이트가 전체를 훑는다.
        with op.batch_alter_table("deleted_name_keys") as batch:
            batch.add_column(sa.Column("key_prefix", sa.String(), nullable=True))
    indexes = {i["name"] for i in sa.inspect(bind).get_indexes("deleted_name_keys")}
    if "ix_deleted_name_keys_employer_id" not in indexes:
        op.create_index("ix_deleted_name_keys_employer_id", "deleted_name_keys", ["employer_id"])
    if "ix_deleted_name_keys_employer_hmac" not in indexes:
        op.create_index("ix_deleted_name_keys_employer_hmac", "deleted_name_keys", ["employer_id", "key_hmac"],
                        unique=True)
    # NOT NULL 컬럼을 기존 행이 있는 테이블에 붙이므로 server_default가 필요하다(SQLite ADD COLUMN 규칙).
    for table, column in _FLAGS:
        if column not in _columns(bind, table):
            with op.batch_alter_table(table) as batch:
                batch.add_column(sa.Column(column, sa.Boolean(), nullable=False, server_default=sa.text("0")))


def downgrade() -> None:
    for table, column in _FLAGS:
        with op.batch_alter_table(table) as batch:
            batch.drop_column(column)
    op.drop_table("deleted_name_keys")
