"""Private storage for one current joint detour offer per booking."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, UniqueConstraint
from sqlmodel import Field, SQLModel


class PendingJointDetourCap(SQLModel, table=True):
    __table_args__ = (
        UniqueConstraint("booking_id", name="uq_pending_joint_detour_cap_booking"),
        CheckConstraint(
            "pickup_proposal_version > 0 AND dropoff_proposal_version > 0 "
            "AND pickup_proposal_version <> dropoff_proposal_version "
            "AND pickup_receipt_offer_id <> dropoff_receipt_offer_id "
            "AND pickup_proposal_version = CAST(pickup_proposal_version AS BIGINT) "
            "AND dropoff_proposal_version = CAST(dropoff_proposal_version AS BIGINT)",
            name="ck_pending_joint_detour_cap_sides",
        ),
        CheckConstraint(
            "maximum_rubles BETWEEN 0 AND 2147483647 AND rate_generation > 0 AND rubles_per_km > 0 "
            "AND maximum_rubles = CAST(maximum_rubles AS BIGINT) "
            "AND rate_generation = CAST(rate_generation AS BIGINT) "
            "AND rubles_per_km = CAST(rubles_per_km AS BIGINT)",
            name="ck_pending_joint_detour_cap_amount",
        ),
        CheckConstraint(
            "shown_at < expires_at AND (passenger_confirmed_at IS NULL OR "
            "(shown_at <= passenger_confirmed_at AND passenger_confirmed_at < expires_at))",
            name="ck_pending_joint_detour_cap_time",
        ),
        CheckConstraint(
            "length(id) = 24 AND length(snapshot_fingerprint) = 64 AND length(road_fingerprint) = 64",
            name="ck_pending_joint_detour_cap_proof",
        ),
    )

    id: str = Field(primary_key=True, max_length=24)
    booking_id: int = Field(foreign_key="booking.id", ondelete="CASCADE")
    pickup_receipt_offer_id: str = Field(max_length=24, foreign_key="detourcapreceipt.offer_id", ondelete="CASCADE", index=True)
    dropoff_receipt_offer_id: str = Field(max_length=24, foreign_key="detourcapreceipt.offer_id", ondelete="CASCADE", index=True)
    pickup_proposal_version: int = Field(sa_type=BigInteger)
    dropoff_proposal_version: int = Field(sa_type=BigInteger)
    rate_generation: int = Field(sa_type=BigInteger)
    rubles_per_km: int = Field(sa_type=BigInteger)
    maximum_rubles: int
    snapshot_fingerprint: str = Field(max_length=64)
    road_fingerprint: str = Field(max_length=64)
    shown_at: datetime
    expires_at: datetime = Field(index=True)
    passenger_confirmed_at: datetime | None = None
