"""canonical store counts and uniqueness

Revision ID: e74fab806d23
Revises: d63e9a7f4c12
Create Date: 2026-12-10 17:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e74fab806d23"
down_revision: str | Sequence[str] | None = "d63e9a7f4c12"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("fee_explainer") as batch_op:
        batch_op.add_column(
            sa.Column("offered_count", sa.Integer(), nullable=False, server_default="0")
        )
    # The weekly publisher already retires the previous canonical in the same transaction, so existing data
    # has at most one per topic; this makes the database refuse a second one.
    op.create_index(
        "uq_fee_explainer_one_canonical",
        "fee_explainer",
        ["fee_topic"],
        unique=True,
        sqlite_where=sa.text("is_canonical"),
        postgresql_where=sa.text("is_canonical"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("uq_fee_explainer_one_canonical", table_name="fee_explainer")
    with op.batch_alter_table("fee_explainer") as batch_op:
        batch_op.drop_column("offered_count")
