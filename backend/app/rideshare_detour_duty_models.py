"""The duty assignment for a single detour review."""

from datetime import datetime

from sqlmodel import Field, SQLModel


class DetourReviewFollowup(SQLModel, table=True):
    incident_id: int = Field(primary_key=True, foreign_key="incident.id", ondelete="CASCADE")
    responsible_id: int | None = Field(default=None, index=True, foreign_key="user.id", ondelete="SET NULL")
    accepted_at: datetime | None = None
    delay_reason: str = Field(default="", max_length=500)
    next_review_at: datetime | None = Field(default=None, index=True)
    handoff_to_id: int | None = Field(default=None, index=True, foreign_key="user.id", ondelete="SET NULL")
    handoff_offered_at: datetime | None = None
