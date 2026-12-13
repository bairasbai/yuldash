"""The driver's immutable acknowledgement of an early shortfall assessment."""

from datetime import datetime

from sqlalchemy import CheckConstraint, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


class DetourDeparturePreparation(SQLModel, table=True):
    __table_args__ = (
        UniqueConstraint("ride_id", "proof_key", name="uq_detour_departure_preparation_proof"),
        CheckConstraint("length(proof_key) = 64", name="ck_detour_departure_preparation_key"),
        CheckConstraint("prepared_at < cutoff_at", name="ck_detour_departure_preparation_time"),
    )

    id: int | None = Field(default=None, primary_key=True)
    ride_id: int = Field(foreign_key="ride.id", ondelete="CASCADE")
    proof_key: str = Field(max_length=64)
    proof_manifest: str = Field(sa_type=Text, repr=False)
    prepared_at: datetime
    cutoff_at: datetime
