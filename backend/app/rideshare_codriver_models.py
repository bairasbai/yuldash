"""Private invitations store an account reference without storing a phone number."""

from datetime import datetime

from sqlalchemy import CheckConstraint, Index, text
from sqlmodel import Field, SQLModel

from .timeutil import utcnow


_OCCUPIED_SLOT = text("status IN ('pending', 'accepted', 'declined')")


class RideCodriverInvitation(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("expires_at > created_at", name="ck_ride_codriver_expiry"),
        CheckConstraint(
            "status IN ('pending', 'accepted', 'declined', 'revoked', 'expired')",
            name="ck_ride_codriver_status",
        ),
        Index(
            "uq_ride_codriver_open", "ride_id", unique=True,
            sqlite_where=_OCCUPIED_SLOT, postgresql_where=_OCCUPIED_SLOT,
        ),
    )

    id: str = Field(primary_key=True, max_length=32)
    ride_id: int = Field(index=True, foreign_key="ride.id", ondelete="CASCADE")
    invitee_id: int | None = Field(default=None, index=True, foreign_key="user.id", ondelete="SET NULL")
    status: str = Field(default="pending", max_length=8)
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime
