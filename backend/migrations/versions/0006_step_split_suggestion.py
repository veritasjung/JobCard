"""단계 나누기 제안 컬럼(steps.split_suggestion, steps.split_reason).

Revision ID: 0006_step_split_suggestion
Revises: 0005_access_code_cipher
Create Date: 2026-11-08

왜: 한 단계에는 그림이 하나다. AI 하네스의 규칙 분해기(ai_service/step_split.py)는 확실한 두 동작 문장만 자동으로
나누고, 나머지 여러 동작 단계에는 나누기 제안(초안 문장 목록과 사유)을 붙인다. 검토 화면이 그 단계에 힌트를 띄우고
사업주가 고쳐 확정하면 단계를 바꾼다. 제안은 직무 생성 때 한 번만 나오므로 단계에 저장한다.

- split_suggestion: 나누기 정보(JSON 객체 문자열) — {"drafts": 초안 문장 목록, "gaps": 대상이 빠진 초안 칸 번호,
  "source": 자동 분할 전 원문}. 이 리비전의 첫 모양은 초안 문장 배열이었고 앱은 그 모양도 읽는다. 초안이 없으면
  drafts가 없다(부정 문장 등 — 사업주가 직접 쓴다). 아무 정보도 없으면 NULL.
- split_reason: "multi_action" | "negation"(나누기 힌트) | "auto_split"(AI가 자동으로 나눈 단계 — 검토 화면이
  확인을 받는다). NULL이면 힌트·표시가 없다.
기존 행은 NULL(힌트 없음)로 둔다. 이 리비전은 앱 모듈을 import하지 않는다.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006_step_split_suggestion"
down_revision: Union[str, None] = "0005_access_code_cipher"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("steps")}
    with op.batch_alter_table("steps") as batch:  # 중간에 멈춘 뒤 다시 돌려도 head에 도달하게
        if "split_suggestion" not in cols:
            batch.add_column(sa.Column("split_suggestion", sa.Text(), nullable=True))
        if "split_reason" not in cols:
            batch.add_column(sa.Column("split_reason", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("steps") as batch:
        batch.drop_column("split_reason")
        batch.drop_column("split_suggestion")
