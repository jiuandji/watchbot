"""SQLAlchemy ORM models. Mirrors ТЗ §6 data model."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Lot(Base):
    __tablename__ = "lots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    source: Mapped[str] = mapped_column(String(32))
    source_lot_id: Mapped[str] = mapped_column(String(128))
    url: Mapped[str] = mapped_column(String(512))

    brand: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(String(512))
    description: Mapped[str | None] = mapped_column(nullable=True)

    seller_country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    seller_city: Mapped[str | None] = mapped_column(String(128), nullable=True)

    estimate_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    estimate_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    current_bid: Mapped[float | None] = mapped_column(Float, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)

    images_json: Mapped[str | None] = mapped_column(nullable=True)
    auction_end_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    raw_json: Mapped[str] = mapped_column()
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)
    last_checked_at: Mapped[datetime] = mapped_column(DateTime)

    notified: Mapped[bool] = mapped_column(Boolean, default=False)
    ignored: Mapped[bool] = mapped_column(Boolean, default=False)

    duplicate_of_lot_id: Mapped[int | None] = mapped_column(
        ForeignKey("lots.id", ondelete="SET NULL"), nullable=True
    )

    notifications: Mapped[list[Notification]] = relationship(
        back_populates="lot",
        cascade="all, delete-orphan",
    )
    reminders: Mapped[list[Reminder]] = relationship(
        back_populates="lot",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        UniqueConstraint("source", "source_lot_id", name="uq_lots_source_source_lot_id"),
        Index("ix_lots_brand", "brand"),
        Index("ix_lots_seller_country", "seller_country"),
        Index("ix_lots_first_seen_at", "first_seen_at"),
        Index("ix_lots_notified", "notified"),
        Index("ix_lots_dedup", "brand", "reference", "year"),
        Index("ix_lots_duplicate_of", "duplicate_of_lot_id"),
    )

    def __repr__(self) -> str:
        return (
            f"Lot(id={self.id}, source={self.source!r}, brand={self.brand!r}, "
            f"country={self.seller_country!r}, url={self.url!r})"
        )


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lot_id: Mapped[int] = mapped_column(ForeignKey("lots.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))
    telegram_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16))
    error: Mapped[str | None] = mapped_column(nullable=True)

    lot: Mapped[Lot] = relationship(back_populates="notifications")

    __table_args__ = (
        Index("ix_notifications_lot_id", "lot_id"),
        Index("ix_notifications_sent_at", "sent_at"),
    )

    def __repr__(self) -> str:
        return (
            f"Notification(id={self.id}, lot_id={self.lot_id}, "
            f"kind={self.kind!r}, status={self.status!r})"
        )


class Reminder(Base):
    __tablename__ = "reminders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lot_id: Mapped[int] = mapped_column(ForeignKey("lots.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))
    fire_at: Mapped[datetime] = mapped_column(DateTime)
    fired: Mapped[bool] = mapped_column(Boolean, default=False)

    lot: Mapped[Lot] = relationship(back_populates="reminders")

    __table_args__ = (Index("ix_reminders_fire_at_fired", "fire_at", "fired"),)

    def __repr__(self) -> str:
        return (
            f"Reminder(id={self.id}, lot_id={self.lot_id}, "
            f"kind={self.kind!r}, fire_at={self.fire_at!r}, fired={self.fired})"
        )


class SourceHealth(Base):
    __tablename__ = "source_health"

    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(nullable=True)

    def __repr__(self) -> str:
        return (
            f"SourceHealth(source={self.source!r}, "
            f"consecutive_failures={self.consecutive_failures})"
        )


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column()
    updated_at: Mapped[datetime] = mapped_column(DateTime)

    def __repr__(self) -> str:
        return f"Setting(key={self.key!r}, value={self.value!r})"
