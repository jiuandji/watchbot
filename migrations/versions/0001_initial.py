"""initial schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-04-22

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "lots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("source_lot_id", sa.String(length=128), nullable=False),
        sa.Column("url", sa.String(length=512), nullable=False),
        sa.Column("brand", sa.String(length=64), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("reference", sa.String(length=64), nullable=True),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("seller_country", sa.String(length=2), nullable=True),
        sa.Column("seller_city", sa.String(length=128), nullable=True),
        sa.Column("estimate_low", sa.Float(), nullable=True),
        sa.Column("estimate_high", sa.Float(), nullable=True),
        sa.Column("current_bid", sa.Float(), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=True),
        sa.Column("images_json", sa.Text(), nullable=True),
        sa.Column("auction_end_at", sa.DateTime(), nullable=True),
        sa.Column("raw_json", sa.Text(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(), nullable=False),
        sa.Column("notified", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("ignored", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.UniqueConstraint("source", "source_lot_id", name="uq_lots_source_source_lot_id"),
    )
    op.create_index("ix_lots_brand", "lots", ["brand"])
    op.create_index("ix_lots_seller_country", "lots", ["seller_country"])
    op.create_index("ix_lots_first_seen_at", "lots", ["first_seen_at"])
    op.create_index("ix_lots_notified", "lots", ["notified"])

    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("lot_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("telegram_message_id", sa.Integer(), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["lot_id"], ["lots.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_notifications_lot_id", "notifications", ["lot_id"])
    op.create_index("ix_notifications_sent_at", "notifications", ["sent_at"])

    op.create_table(
        "reminders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("lot_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("fire_at", sa.DateTime(), nullable=False),
        sa.Column("fired", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.ForeignKeyConstraint(["lot_id"], ["lots.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_reminders_fire_at_fired", "reminders", ["fire_at", "fired"])

    op.create_table(
        "source_health",
        sa.Column("source", sa.String(length=32), primary_key=True),
        sa.Column("last_success_at", sa.DateTime(), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(), nullable=True),
        sa.Column(
            "consecutive_failures", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
    )

    op.create_table(
        "settings",
        sa.Column("key", sa.String(length=64), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("settings")
    op.drop_table("source_health")
    op.drop_index("ix_reminders_fire_at_fired", table_name="reminders")
    op.drop_table("reminders")
    op.drop_index("ix_notifications_sent_at", table_name="notifications")
    op.drop_index("ix_notifications_lot_id", table_name="notifications")
    op.drop_table("notifications")
    op.drop_index("ix_lots_notified", table_name="lots")
    op.drop_index("ix_lots_first_seen_at", table_name="lots")
    op.drop_index("ix_lots_seller_country", table_name="lots")
    op.drop_index("ix_lots_brand", table_name="lots")
    op.drop_table("lots")
