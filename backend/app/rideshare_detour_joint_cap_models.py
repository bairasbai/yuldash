"""Private storage for a current joint detour offer and its accepted receipt."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, Text, UniqueConstraint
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



class JointDetourCapReceipt(SQLModel, table=True):
    __table_args__ = (
        UniqueConstraint(
            "booking_id", "pickup_proposal_version", "dropoff_proposal_version",
            name="uq_joint_detour_cap_receipt_pair",
        ),
        CheckConstraint(
            "ride_id > 0 AND passenger_id > 0 AND driver_id > 0 AND passenger_id <> driver_id "
            "AND ride_id = CAST(ride_id AS BIGINT) AND passenger_id = CAST(passenger_id AS BIGINT) "
            "AND driver_id = CAST(driver_id AS BIGINT)",
            name="ck_joint_detour_cap_receipt_scope",
        ),
        CheckConstraint(
            "pickup_proposal_version > 0 AND dropoff_proposal_version > 0 "
            "AND pickup_proposal_version <> dropoff_proposal_version "
            "AND pickup_receipt_offer_id <> dropoff_receipt_offer_id "
            "AND pickup_proposal_version = CAST(pickup_proposal_version AS BIGINT) "
            "AND dropoff_proposal_version = CAST(dropoff_proposal_version AS BIGINT)",
            name="ck_joint_detour_cap_receipt_sides",
        ),
        CheckConstraint(
            "maximum_rubles BETWEEN 0 AND 2147483647 AND rate_generation > 0 AND rubles_per_km > 0 "
            "AND maximum_rubles = CAST(maximum_rubles AS BIGINT) "
            "AND rate_generation = CAST(rate_generation AS BIGINT) "
            "AND rubles_per_km = CAST(rubles_per_km AS BIGINT)",
            name="ck_joint_detour_cap_receipt_amount",
        ),
        CheckConstraint(
            "shown_at <= passenger_confirmed_at AND passenger_confirmed_at <= driver_confirmed_at "
            "AND driver_confirmed_at < expires_at",
            name="ck_joint_detour_cap_receipt_time",
        ),
        CheckConstraint(
            "length(offer_id) = 24 AND length(snapshot_fingerprint) = 64 AND length(road_fingerprint) = 64 "
            "AND length(pickup_proposal_id) > 0 AND length(dropoff_proposal_id) > 0",
            name="ck_joint_detour_cap_receipt_proof",
        ),
    )

    offer_id: str = Field(primary_key=True, max_length=24)
    ride_id: int
    booking_id: int = Field(foreign_key="booking.id", ondelete="CASCADE")
    passenger_id: int
    driver_id: int
    pickup_receipt_offer_id: str = Field(max_length=24, foreign_key="detourcapreceipt.offer_id", ondelete="CASCADE", index=True)
    dropoff_receipt_offer_id: str = Field(max_length=24, foreign_key="detourcapreceipt.offer_id", ondelete="CASCADE", index=True)
    pickup_proposal_id: str = Field(sa_type=Text)
    dropoff_proposal_id: str = Field(sa_type=Text)
    pickup_proposal_version: int = Field(sa_type=BigInteger)
    dropoff_proposal_version: int = Field(sa_type=BigInteger)
    rate_generation: int = Field(sa_type=BigInteger)
    rubles_per_km: int = Field(sa_type=BigInteger)
    maximum_rubles: int
    snapshot_fingerprint: str = Field(max_length=64)
    road_fingerprint: str = Field(max_length=64)
    shown_at: datetime
    expires_at: datetime
    passenger_confirmed_at: datetime
    driver_confirmed_at: datetime
