"""Private proof of the maximum both parties accepted for a detour agreement."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, Text
from sqlmodel import Field, SQLModel


class DetourCapReceipt(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint(
            "kind IN ('pickup', 'dropoff') AND proposal_version > 0 AND ride_terms_version >= 0 "
            "AND ride_id > 0 AND passenger_id > 0 AND driver_id > 0 AND driver_id <> passenger_id",
            name="ck_detour_cap_receipt_scope",
        ),
        CheckConstraint(
            "travelers > 0 AND maximum_rubles >= 0 AND rate_generation > 0 AND rubles_per_km > 0",
            name="ck_detour_cap_receipt_amount",
        ),
        CheckConstraint(
            "shown_at <= passenger_confirmed_at AND passenger_confirmed_at <= driver_confirmed_at "
            "AND driver_confirmed_at < expires_at",
            name="ck_detour_cap_receipt_time",
        ),
        CheckConstraint(
            "length(offer_id) = 24 AND length(road_fingerprint) = 64 AND length(proposal_id) > 0",
            name="ck_detour_cap_receipt_proof",
        ),
    )

    booking_id: int = Field(primary_key=True, foreign_key="booking.id", ondelete="CASCADE")
    kind: str = Field(primary_key=True, max_length=7)
    proposal_version: int = Field(primary_key=True, sa_type=BigInteger)
    offer_id: str = Field(unique=True, max_length=24)
    ride_id: int
    ride_terms_version: int = Field(sa_type=BigInteger)
    passenger_id: int
    driver_id: int
    proposal_id: str = Field(sa_type=Text)
    travelers: int
    rate_generation: int = Field(sa_type=BigInteger)
    rubles_per_km: int = Field(sa_type=BigInteger)
    maximum_rubles: int = Field(sa_type=BigInteger)
    road_fingerprint: str = Field(max_length=64)
    shown_at: datetime
    expires_at: datetime
    passenger_confirmed_at: datetime
    driver_confirmed_at: datetime
