"""support signal key and consumed

Revision ID: c52d8f6e3b01
Revises: b41c7e5d2a90
Create Date: 2026-12-10 13:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c52d8f6e3b01"
down_revision: str | Sequence[str] | None = "b41c7e5d2a90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # The table was never written before task 4.2, so the placeholder defaults only satisfy NOT NULL.
    with op.batch_alter_table("support_signal") as batch_op:
        batch_op.add_column(
            sa.Column("cluster_key", sa.String(length=128), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("taxonomy_version", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("consumed", sa.Boolean(), nullable=False, server_default=sa.false())
        )
    op.create_index(
        "uq_support_signal_one_open",
        "support_signal",
        ["cluster_key", "taxonomy_version"],
        unique=True,
        sqlite_where=sa.text("NOT consumed"),
        postgresql_where=sa.text("NOT consumed"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("uq_support_signal_one_open", table_name="support_signal")
    with op.batch_alter_table("support_signal") as batch_op:
        batch_op.drop_column("consumed")
        batch_op.drop_column("taxonomy_version")
        batch_op.drop_column("cluster_key")
