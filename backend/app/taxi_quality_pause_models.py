"""Independent quality deadlines owned by one driver profile."""

from datetime import datetime

from sqlalchemy import CheckConstraint
from sqlmodel import Field, SQLModel


class TaxiQualityPause(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("reason IN ('admin', 'reports', 'review')", name="ck_taxi_quality_pause_reason"),
    )

    profile_id: int = Field(foreign_key="driverprofile.id", ondelete="CASCADE", primary_key=True)
    reason: str = Field(primary_key=True, max_length=12)
    until: datetime
