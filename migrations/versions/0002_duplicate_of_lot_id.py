"""cross-source dedup: lots.duplicate_of_lot_id (T-203)

Revision ID: 0002_duplicate_of_lot_id
Revises: 0001_initial
Create Date: 2026-04-26

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_duplicate_of_lot_id"
down_revision: str | Sequence[str] | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # SQLite needs batch_alter_table to add a column with FK.
    with op.batch_alter_table("lots") as batch_op:
        batch_op.add_column(sa.Column("duplicate_of_lot_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_lots_duplicate_of_lot_id",
            "lots",
            ["duplicate_of_lot_id"],
            ["id"],
            ondelete="SET NULL",
        )
    op.create_index("ix_lots_dedup", "lots", ["brand", "reference", "year"])
    op.create_index("ix_lots_duplicate_of", "lots", ["duplicate_of_lot_id"])


def downgrade() -> None:
    op.drop_index("ix_lots_duplicate_of", table_name="lots")
    op.drop_index("ix_lots_dedup", table_name="lots")
    with op.batch_alter_table("lots") as batch_op:
        batch_op.drop_constraint("fk_lots_duplicate_of_lot_id", type_="foreignkey")
        batch_op.drop_column("duplicate_of_lot_id")
