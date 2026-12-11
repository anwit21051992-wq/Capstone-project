"""pulse structure json

Revision ID: f85b0c917e34
Revises: e74fab806d23
Create Date: 2026-12-12 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f85b0c917e34"
down_revision: str | Sequence[str] | None = "e74fab806d23"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("pulse") as batch_op:
        batch_op.add_column(sa.Column("structure_json", sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("pulse") as batch_op:
        batch_op.drop_column("structure_json")
