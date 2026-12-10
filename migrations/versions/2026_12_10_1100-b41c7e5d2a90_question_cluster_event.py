"""question cluster event

Revision ID: b41c7e5d2a90
Revises: a83d328e66d1
Create Date: 2026-12-10 11:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b41c7e5d2a90"
down_revision: str | Sequence[str] | None = "a83d328e66d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "question_cluster_event",
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("question_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=64), nullable=True),
        sa.Column("cluster_key", sa.String(length=128), nullable=False),
        sa.Column("taxonomy_version", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("counted", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["question.question_id"],
            name=op.f("fk_question_cluster_event_question_id_question"),
        ),
        sa.PrimaryKeyConstraint("event_id", name=op.f("pk_question_cluster_event")),
        sa.UniqueConstraint("question_id", name=op.f("uq_question_cluster_event_question_id")),
    )
    op.create_index(
        "ix_qce_key_time", "question_cluster_event", ["cluster_key", "occurred_at"], unique=False
    )
    op.create_index(
        "ix_qce_session_key_time",
        "question_cluster_event",
        ["session_id", "cluster_key", "occurred_at"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_qce_session_key_time", table_name="question_cluster_event")
    op.drop_index("ix_qce_key_time", table_name="question_cluster_event")
    op.drop_table("question_cluster_event")
