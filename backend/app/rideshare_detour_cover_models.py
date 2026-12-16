"""Private receipts for explicit consent to a fixed detour shortfall."""

from datetime import datetime

from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlmodel import Field, SQLModel


class DetourShortfallCoverConsent(SQLModel, table=True):
    __table_args__ = (
        UniqueConstraint("booking_id", "payload_hash", name="uq_detour_cover_consent_payload"),
        CheckConstraint("length(terms_key) = 64 AND length(payload_hash) = 64", name="ck_detour_cover_consent_keys"),
        CheckConstraint("sides IN ('pickup', 'dropoff', 'pickup,dropoff')", name="ck_detour_cover_consent_sides"),
        CheckConstraint(
            "total_rubles BETWEEN 0 AND maximum_rubles AND maximum_rubles <= 2147483647 "
            "AND total_rubles = CAST(total_rubles AS BIGINT) AND maximum_rubles = CAST(maximum_rubles AS BIGINT)",
            name="ck_detour_cover_consent_amount",
        ),
    )

    booking_id: int = Field(primary_key=True, foreign_key="booking.id", ondelete="CASCADE")
    terms_key: str = Field(primary_key=True, max_length=64)
    owner_id: int = Field(foreign_key="user.id", ondelete="CASCADE", index=True)
    observation_id: int | None = Field(foreign_key="detourcontributionobservation.id", ondelete="SET NULL", index=True)
    payload_hash: str = Field(max_length=64)
    sides: str = Field(max_length=14)
    total_rubles: int
    maximum_rubles: int
    accepted_at: datetime

    def public_receipt(self) -> dict:
        return {
            "terms_key": self.terms_key, "sides": self.sides.split(","), "total_rubles": self.total_rubles,
            "maximum_rubles": self.maximum_rubles, "accepted_at": self.accepted_at.isoformat() + "Z",
        }
