"""Read the current authority for a two-point detour cap under the caller's PostgreSQL locks."""

from dataclasses import dataclass
from typing import Literal

from sqlmodel import Session

from . import geo, rideshare_detour_seasonal as seasonal
from .config import Settings
from .errors import herr
from .models import Booking, Ride, User
from .rideshare_detour_cap_api import DetourCapApiPolicy, read_detour_cap_api_policy
from .rideshare_detour_cap_receipt import read_detour_cap_receipt
from .rideshare_detour_joint_cap import JointDetourCapEvidence, prepare_joint_detour_cap_evidence
from .rideshare_detour_observation import detour_observation_time, detour_reference_revision
from .rideshare_detour_osrm import DetourMeasurementUnavailable
from .rideshare_detour_scheduled_policy import active_scheduled_policy
from .rideshare_detour_snapshot import lock_detour_group_inputs
from .rideshare_detour_snapshot_models import DetourGroupObservation, DetourGroupSnapshot
from .services import lock_booking_and_ride_for_user


@dataclass(frozen=True, repr=False)
class LockedJointDetourCapRequest:
    ride: Ride
    booking: Booking
    evidence: JointDetourCapEvidence
    policy: DetourCapApiPolicy

    def require_passage(self, session: Session, config: Settings) -> None:
        seasonal.require_available(session, self.ride, seasonal.stored_choices(self.booking),
                                   config=config, now=detour_observation_time(session))


def lock_current_joint_detour_cap_request(
    session: Session,
    booking_id: int,
    user: User,
    *,
    pickup_proposal_id: str,
    pickup_proposal_version: int,
    dropoff_proposal_id: str,
    dropoff_proposal_version: int,
    role: Literal["passenger", "driver", "participant"],
    config: Settings,
    require_passage: bool = True,
) -> LockedJointDetourCapRequest | None:
    """Capture both stored agreements and the current policy, leaving all locks to the caller."""
    if (
        role not in ("passenger", "driver", "participant")
        or any(type(value) is not int or value < 1 for value in (pickup_proposal_version, dropoff_proposal_version))
        or any(not isinstance(value, str) or not value.strip() for value in (pickup_proposal_id, dropoff_proposal_id))
    ):
        return None
    connection = session.connection()
    if connection.dialect.name != "postgresql" or connection.get_isolation_level() != "READ COMMITTED":
        return None

    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if (role == "passenger" and user.id != booking.passenger_id) or (role == "driver" and user.id != ride.driver_id):
        raise herr(403, "Нет доступа к этой брони", "Был урын һаҡлауға инеү юҡ")
    if session.get(DetourGroupSnapshot, ride.id, populate_existing=True) is not None:
        return None

    effective = config.model_copy()
    try:
        policy = read_detour_cap_api_policy(effective)
    except DetourMeasurementUnavailable:
        return None
    active = active_scheduled_policy(session)
    revision = detour_reference_revision(session)
    if active is None or active[1] != policy.axes_fingerprint or revision is None:
        return None

    catalog = geo.fresh_catalog(session)
    inputs = lock_detour_group_inputs(session, ride, config=effective, locked_detours=(booking,), catalog=catalog)
    # The two landmarks are locked before the reference and policy rows, as in the shared-route capture.
    if (
        inputs is None
        or detour_reference_revision(session, shared_lock=True) != revision
        or active_scheduled_policy(session, shared_lock=True) != active
    ):
        return None
    pickup = read_detour_cap_receipt(session, booking.id, "pickup", pickup_proposal_version)
    dropoff = read_detour_cap_receipt(session, booking.id, "dropoff", dropoff_proposal_version)
    if (pickup is None or dropoff is None
            or (pickup.proposal_id, dropoff.proposal_id) != (pickup_proposal_id, dropoff_proposal_id)):
        return None

    prior = session.get(DetourGroupObservation, ride.id, populate_existing=True)
    observed_at = detour_observation_time(session)
    try:
        if read_detour_cap_api_policy(config.model_copy()) != policy:
            return None
    except DetourMeasurementUnavailable:
        return None
    evidence = prepare_joint_detour_cap_evidence(
        ride, booking, pickup_receipt=pickup, dropoff_receipt=dropoff, catalog=catalog, axis=inputs.axis,
        landmarks=inputs.landmarks, policy_generation=active[0], reference_revision=revision,
        observed_at=observed_at, prior_observation=prior,
    )
    if evidence is None:
        return None
    current = LockedJointDetourCapRequest(ride, booking, evidence, policy)
    if require_passage:
        current.require_passage(session, config)
    return current
