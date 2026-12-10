"""Private contribution evidence measured before the cutoff of a shared detour."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, Text, UniqueConstraint, false
from sqlmodel import Field, SQLModel


class DetourContributionObservation(SQLModel, table=True):
    __table_args__ = (
        UniqueConstraint("ride_id", "branch_id", "route_fingerprint", "passage", name="uq_detour_contribution_passage"),
        CheckConstraint(
            "passage > 0 AND observed_at < cutoff_at AND cutoff_at < planned_depart_at AND ride_terms_version >= 0 "
            "AND composition_generation > 0 AND policy_generation > 0 AND reference_revision >= 0 "
            "AND rate_generation > 0 AND rubles_per_km > 0",
            name="ck_detour_contribution_scope",
        ),
        CheckConstraint(
            "length(route_fingerprint) = 64 AND length(road_fingerprint) = 64 AND length(proof_fingerprint) = 64 "
            "AND length(graph_fingerprint) = 64",
            name="ck_detour_contribution_fingerprints",
        ),
        CheckConstraint(
            "total_rubles BETWEEN 0 AND 2147483647 AND total_rubles = CAST(total_rubles AS BIGINT) AND member_count > 0",
            name="ck_detour_contribution_amount",
        ),
        CheckConstraint(
            "confirmed_travelers IS NULL OR (confirmed_travelers BETWEEN member_count AND 2147483647 "
            "AND confirmed_travelers = CAST(confirmed_travelers AS BIGINT))",
            name="ck_detour_contribution_people",
        ),
        CheckConstraint(
            "minimum_travelers IS NULL OR (confirmed_travelers IS NOT NULL "
            "AND minimum_travelers BETWEEN 1 AND 2147483647 "
            "AND minimum_travelers = CAST(minimum_travelers AS BIGINT))",
            name="ck_detour_contribution_minimum",
        ),
        CheckConstraint(
            "(fixed_at IS NULL AND fixed_reason IS NULL) OR "
            "(fixed_at IS NOT NULL AND fixed_reason IS NOT NULL AND fixed_at >= observed_at AND "
            "((fixed_reason = 'scheduled' AND fixed_at >= cutoff_at) OR "
            "(fixed_reason = 'early_departure' AND fixed_at < cutoff_at)))",
            name="ck_detour_contribution_fixed",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    ride_id: int = Field(foreign_key="ride.id", ondelete="CASCADE")
    branch_id: str = Field(max_length=64)
    route_fingerprint: str = Field(max_length=64)
    passage: int
    ride_terms_version: int = Field(sa_type=BigInteger)
    composition_generation: int = Field(sa_type=BigInteger)
    planned_depart_at: datetime
    cutoff_at: datetime
    observed_at: datetime
    policy_generation: int = Field(sa_type=BigInteger)
    reference_revision: int = Field(sa_type=BigInteger)
    rate_generation: int = Field(sa_type=BigInteger)
    rubles_per_km: int = Field(sa_type=BigInteger)
    road_fingerprint: str = Field(max_length=64)
    graph_fingerprint: str = Field(max_length=64)
    proof_fingerprint: str = Field(max_length=64)
    total_rubles: int
    member_count: int
    split_available: bool
    confirmed_travelers: int | None = None
    minimum_travelers: int | None = None
    junction_checked: bool = Field(default=False, sa_column_kwargs={"server_default": false()})
    junction_proof_json: str | None = Field(default=None, repr=False, sa_type=Text)
    fixed_at: datetime | None = None
    fixed_reason: str | None = Field(default=None, max_length=16)


class DetourContributionObservationMember(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint(
            "traveler_count > 0 AND booking_meet_version > 0 AND length(cap_offer_id) = 24 "
            "AND maximum_rubles BETWEEN 0 AND 2147483647 AND maximum_rubles = CAST(maximum_rubles AS BIGINT) "
            "AND (amount_rubles IS NULL OR (amount_rubles BETWEEN 0 AND maximum_rubles "
            "AND amount_rubles = CAST(amount_rubles AS BIGINT)))",
            name="ck_detour_contribution_member_amount",
        ),
        CheckConstraint(
            "(pickup_proposal_version IS NULL AND pickup_receipt_offer_id IS NULL AND pickup_proposal_id IS NULL OR "
            "pickup_proposal_version IS NOT NULL AND pickup_receipt_offer_id IS NOT NULL AND pickup_proposal_id IS NOT NULL "
            "AND pickup_proposal_version > 0 AND pickup_proposal_version < booking_meet_version "
            "AND length(pickup_receipt_offer_id) = 24 AND length(pickup_proposal_id) > 0) "
            "AND (dropoff_proposal_version IS NULL AND dropoff_receipt_offer_id IS NULL AND dropoff_proposal_id IS NULL OR "
            "dropoff_proposal_version IS NOT NULL AND dropoff_receipt_offer_id IS NOT NULL AND dropoff_proposal_id IS NOT NULL "
            "AND dropoff_proposal_version > 0 AND dropoff_proposal_version < booking_meet_version "
            "AND length(dropoff_receipt_offer_id) = 24 AND length(dropoff_proposal_id) > 0) "
            "AND (pickup_proposal_version IS NULL AND cap_offer_id = dropoff_receipt_offer_id "
            "OR dropoff_proposal_version IS NULL AND cap_offer_id = pickup_receipt_offer_id "
            "OR pickup_proposal_version IS NOT NULL AND dropoff_proposal_version IS NOT NULL "
            "AND pickup_proposal_version <> dropoff_proposal_version AND pickup_receipt_offer_id <> dropoff_receipt_offer_id "
            "AND cap_offer_id <> pickup_receipt_offer_id AND cap_offer_id <> dropoff_receipt_offer_id) "
            "AND (pickup_proposal_version IS NOT NULL OR dropoff_proposal_version IS NOT NULL)",
            name="ck_detour_contribution_member_sides",
        ),
    )

    observation_id: int = Field(primary_key=True, foreign_key="detourcontributionobservation.id", ondelete="CASCADE")
    booking_id: int = Field(primary_key=True, foreign_key="booking.id", ondelete="CASCADE", index=True)
    booking_meet_version: int = Field(sa_type=BigInteger)
    traveler_count: int
    cap_offer_id: str = Field(max_length=24)
    maximum_rubles: int
    amount_rubles: int | None = None
    pickup_proposal_id: str | None = Field(default=None, sa_type=Text)
    pickup_proposal_version: int | None = Field(default=None, sa_type=BigInteger)
    pickup_receipt_offer_id: str | None = Field(default=None, max_length=24)
    dropoff_proposal_id: str | None = Field(default=None, sa_type=Text)
    dropoff_proposal_version: int | None = Field(default=None, sa_type=BigInteger)
    dropoff_receipt_offer_id: str | None = Field(default=None, max_length=24)
