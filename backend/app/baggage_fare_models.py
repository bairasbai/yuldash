"""Private consent snapshots for a separately negotiated baggage surcharge."""

from datetime import datetime

from sqlalchemy import CheckConstraint, Column, ForeignKey, Integer, JSON, UniqueConstraint
from sqlmodel import Field, SQLModel


class BookingBaggageFareAgreement(SQLModel, table=True):
    __table_args__ = (
        UniqueConstraint("booking_id", "version", name="uq_baggage_fare_booking_version"),
        CheckConstraint("passenger_id <> driver_id", name="ck_baggage_fare_distinct_parties"),
        CheckConstraint("agreed_at IS NULL OR (passenger_accepted_at IS NOT NULL AND driver_accepted_at IS NOT NULL)",
                        name="ck_baggage_fare_bilateral"),
    )

    id: int | None = Field(default=None, primary_key=True)
    booking_id: int = Field(sa_column=Column(Integer, ForeignKey("booking.id", ondelete="CASCADE"), nullable=False))
    passenger_id: int
    driver_id: int
    version: str = Field(max_length=64)
    breakdown: dict = Field(sa_column=Column(JSON, nullable=False))
    passenger_accepted_at: datetime | None = None
    driver_accepted_at: datetime | None = None
    agreed_at: datetime | None = None
