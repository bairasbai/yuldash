"""Private persistence for one sealed set of detour memberships per ride."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, Column
from sqlmodel import Field, SQLModel


class DetourGroupSnapshot(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("ride_terms_version >= 0 AND cutoff_at < planned_depart_at",
                        name="ck_detour_snapshot_schedule"),
        CheckConstraint(
            "(reason = 'scheduled' AND captured_at >= cutoff_at) OR "
            "(reason = 'early_departure' AND captured_at < cutoff_at)",
            name="ck_detour_snapshot_reason",
        ),
    )

    ride_id: int = Field(primary_key=True, foreign_key="ride.id", ondelete="CASCADE")
    ride_terms_version: int = Field(sa_column=Column(BigInteger, nullable=False))
    planned_depart_at: datetime
    cutoff_at: datetime
    captured_at: datetime
    reason: str = Field(max_length=16)


class DetourGroupSnapshotMember(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("passage > 0 AND traveler_count > 0 AND length(route_fingerprint) = 64",
                        name="ck_detour_snapshot_membership"),
        CheckConstraint("proposal_version > 0 AND booking_meet_version > proposal_version "
                        "AND kind IN ('pickup', 'dropoff')", name="ck_detour_snapshot_agreement"),
    )

    ride_id: int = Field(primary_key=True, foreign_key="detourgroupsnapshot.ride_id", ondelete="CASCADE")
    branch_id: str = Field(primary_key=True, max_length=64)
    route_fingerprint: str = Field(primary_key=True, max_length=64)
    passage: int = Field(primary_key=True)
    booking_id: int = Field(primary_key=True, foreign_key="booking.id", ondelete="CASCADE", index=True)
    traveler_count: int
    booking_meet_version: int
    kind: str = Field(max_length=7)
    proposal_version: int


class DetourGroupObservation(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint(
            "ride_terms_version >= 0 AND observed_at < cutoff_at AND cutoff_at < planned_depart_at "
            "AND member_count >= 0 AND length(axes_fingerprint) = 64",
            name="ck_detour_observation_evidence",
        ),
    )

    ride_id: int = Field(primary_key=True, foreign_key="ride.id", ondelete="CASCADE")
    ride_terms_version: int = Field(sa_column=Column(BigInteger, nullable=False))
    planned_depart_at: datetime
    cutoff_at: datetime
    observed_at: datetime
    axes_fingerprint: str = Field(max_length=64)
    member_count: int


class DetourGroupObservationMember(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("passage > 0 AND traveler_count > 0 AND length(route_fingerprint) = 64",
                        name="ck_detour_observation_membership"),
        CheckConstraint("proposal_version > 0 AND booking_meet_version > proposal_version "
                        "AND kind IN ('pickup', 'dropoff')", name="ck_detour_observation_agreement"),
    )

    ride_id: int = Field(primary_key=True, foreign_key="detourgroupobservation.ride_id", ondelete="CASCADE")
    branch_id: str = Field(primary_key=True, max_length=64)
    route_fingerprint: str = Field(primary_key=True, max_length=64)
    passage: int = Field(primary_key=True)
    booking_id: int = Field(primary_key=True, foreign_key="booking.id", ondelete="CASCADE", index=True)
    traveler_count: int
    booking_meet_version: int
    kind: str = Field(max_length=7)
    proposal_version: int
