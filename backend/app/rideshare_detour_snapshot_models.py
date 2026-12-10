"""Private persistence for preliminary and sealed detour memberships."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Column, false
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
        CheckConstraint("generation > 0", name="ck_detour_observation_generation"),
        CheckConstraint("reference_revision IS NULL OR reference_revision >= 0", name="ck_detour_observation_reference"),
        CheckConstraint("policy_generation IS NULL OR policy_generation > 0", name="ck_detour_observation_policy"),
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
    generation: int = Field(default=1, sa_column=Column(BigInteger, nullable=False, server_default="1"))
    changes_tracked: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=false()))
    reference_revision: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    policy_generation: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))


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


class DetourGroupObservationChange(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("generation > 0", name="ck_detour_observation_change_generation"),
    )

    ride_id: int = Field(primary_key=True, foreign_key="detourgroupobservation.ride_id", ondelete="CASCADE")
    generation: int = Field(sa_column=Column(BigInteger, primary_key=True))
    first_change_at: datetime


class DetourReferenceRevision(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("id = 1 AND revision >= 0", name="ck_detour_reference_revision_singleton"),
    )

    id: int = Field(default=1, primary_key=True)
    revision: int = Field(default=0, sa_column=Column(BigInteger, nullable=False, server_default="0"))


class DetourScheduledPolicy(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint(
            "id = 1 AND ((generation = 0 AND fingerprint IS NULL) OR "
            "(generation > 0 AND fingerprint IS NOT NULL AND length(fingerprint) = 64))",
            name="ck_detour_scheduled_policy_binding",
        ),
    )

    id: int = Field(default=1, primary_key=True)
    generation: int = Field(default=0, sa_column=Column(BigInteger, nullable=False, server_default="0"))
    fingerprint: str | None = Field(default=None, max_length=64)

class DetourSchedulerCursor(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("stage IN ('seal', 'observe', 'price') AND after_ride_id >= 0", name="ck_detour_scheduler_cursor"),
    )

    stage: str = Field(primary_key=True, max_length=7)
    after_ride_id: int = Field(default=0, sa_column=Column(BigInteger, nullable=False, server_default="0"))
