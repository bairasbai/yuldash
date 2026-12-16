"""Structured statements from the owner of an existing booking for someone else."""

from datetime import datetime

from sqlalchemy import CheckConstraint
from sqlmodel import Field, SQLModel


class DetourOwnerResponse(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("kind IN ('pickup', 'dropoff') AND proposal_version > 0 AND version > 0",
                        name="ck_detour_owner_response_version"),
        CheckConstraint("outcome IN ('fulfilled', 'not_fulfilled', 'cannot_verify') "
                        "AND effect IN ('fulfilled', 'under_review', 'recorded')",
                        name="ck_detour_owner_response_outcome"),
    )

    key_hash: str = Field(primary_key=True, max_length=64)
    booking_id: int | None = Field(default=None, index=True, foreign_key="booking.id", ondelete="SET NULL")
    incident_id: int | None = Field(default=None, index=True, foreign_key="incident.id", ondelete="CASCADE")
    owner_id: int = Field(index=True, foreign_key="user.id", ondelete="CASCADE")
    kind: str = Field(max_length=7)
    proposal_version: int
    boarding_at: datetime
    version: int
    outcome: str = Field(max_length=15)
    effect: str = Field(max_length=12)
    contact_claimed: bool
    responded_at: datetime
