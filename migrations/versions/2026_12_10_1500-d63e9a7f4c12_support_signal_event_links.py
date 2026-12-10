"""support signal event links

Revision ID: d63e9a7f4c12
Revises: c52d8f6e3b01
Create Date: 2026-12-10 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d63e9a7f4c12"
down_revision: str | Sequence[str] | None = "c52d8f6e3b01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "support_signal_event",
        sa.Column("signal_id", sa.String(length=64), nullable=False),
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["signal_id"],
            ["support_signal.signal_id"],
            name=op.f("fk_support_signal_event_signal_id_support_signal"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["question_cluster_event.event_id"],
            name=op.f("fk_support_signal_event_event_id_question_cluster_event"),
        ),
        sa.PrimaryKeyConstraint("signal_id", "event_id", name=op.f("pk_support_signal_event")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("support_signal_event")
