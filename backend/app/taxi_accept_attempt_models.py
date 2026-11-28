"""Private evidence for a versioned driver Accept; never an order projection."""

from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
)
from sqlmodel import Field, SQLModel

TABLE = "taxiacceptattempt"
STATE_CHECK = "state IN ('committed', 'retired')"
BINDING_CHECK = "length(binding) = 32"


class TaxiAcceptAttempt(SQLModel, table=True):
    __tablename__ = TABLE
    __table_args__ = (
        CheckConstraint(STATE_CHECK, name="ck_taxi_accept_attempt_state"),
        CheckConstraint(BINDING_CHECK, name="ck_taxi_accept_attempt_binding"),
        Index("ix_taxi_accept_attempt_order", "order_id"),
    )

    driver_id: int = Field(sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True))
    order_id: int = Field(sa_column=Column(Integer, ForeignKey("instantorder.id", ondelete="CASCADE"), primary_key=True))
    attempt_id: str = Field(sa_column=Column(String(36), primary_key=True))
    binding: bytes = Field(sa_column=Column(LargeBinary(32), nullable=False))
    state: str = Field(sa_column=Column(String(9), nullable=False))
