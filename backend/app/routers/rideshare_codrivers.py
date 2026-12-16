"""Owner and recipient commands for rideshare co-driver consent."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, SecretStr, StrictBool, StrictInt, UUID4
from sqlmodel import Session, select

from .. import rideshare_codrivers as crew
from ..db import get_session
from ..models import Ride, RideStatus, User
from ..observability import scrub_text
from ..rideshare_codriver_models import RideCodriverInvitation
from ..security import current_user
from ..timeutil import utcnow


router = APIRouter(tags=["rideshare codrivers"])


class InviteIn(BaseModel):
    invitation_id: UUID4
    phone: SecretStr = Field(min_length=1, max_length=64)


class AnswerIn(BaseModel):
    accept: StrictBool
    expected_terms_version: StrictInt | None = Field(default=None, ge=0)


class InviteReceipt(BaseModel):
    invitation_id: str


class AnswerOut(BaseModel):
    invitation_id: str
    status: Literal["accepted", "declined"]


class OwnerState(BaseModel):
    can_invite: bool
    invitation_id: str | None = None
    status: Literal["requested", "accepted"] | None = None
    expires_at: datetime | None = None


class ReceivedInvitation(BaseModel):
    invitation_id: str
    status: Literal["pending", "accepted"]
    ride_id: int
    driver_name: str
    from_city: str
    to_city: str
    depart_at: datetime
    expires_at: datetime
    terms_version: int


@router.get("/rides/{ride_id}/codriver", response_model=OwnerState)
def read_owner_state(
    ride_id: int, response: Response, user: User = Depends(current_user), session: Session = Depends(get_session),
) -> OwnerState:
    ride = session.get(Ride, ride_id)
    if ride is None or ride.driver_id != user.id:
        raise crew.invitation_not_found()
    response.headers["Cache-Control"] = "no-store"
    can_invite, invitation = crew.owner_state(session, ride)
    if invitation is None:
        return OwnerState(can_invite=can_invite)
    return OwnerState(
        can_invite=can_invite, invitation_id=invitation.id, expires_at=invitation.expires_at,
        status="accepted" if invitation.status == "accepted" else "requested",
    )


@router.post("/rides/{ride_id}/codriver/invitations", status_code=202, response_model=InviteReceipt)
def create_invitation(
    ride_id: int, body: InviteIn, response: Response, user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> InviteReceipt:
    invitation_id = body.invitation_id.hex
    crew.invite(session, ride_id, user.id, invitation_id, body.phone.get_secret_value())
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return InviteReceipt(invitation_id=invitation_id)


@router.delete("/rides/{ride_id}/codriver/invitations/{invitation_id}", status_code=204)
def revoke_invitation(
    ride_id: int, invitation_id: UUID4, user: User = Depends(current_user), session: Session = Depends(get_session),
) -> Response:
    crew.revoke(session, ride_id, user.id, invitation_id.hex)
    session.commit()
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/rideshare/codriver/invitations", response_model=list[ReceivedInvitation])
def received_invitations(
    response: Response, user: User = Depends(current_user), session: Session = Depends(get_session),
) -> list[ReceivedInvitation]:
    invitation = RideCodriverInvitation
    rows = session.exec(
        select(invitation, Ride, User)
        .join(Ride, Ride.id == invitation.ride_id).join(User, User.id == Ride.driver_id)
        .where(invitation.invitee_id == user.id, Ride.status == RideStatus.active,
               invitation.status.in_(("pending", "accepted")))
        .order_by(invitation.created_at.desc()),
    ).all()
    response.headers["Cache-Control"] = "no-store"
    now = utcnow()
    return [
        ReceivedInvitation(
            invitation_id=item.id, status=item.status, ride_id=ride.id, driver_name=scrub_text(owner.name),
            from_city=scrub_text(ride.from_city), to_city=scrub_text(ride.to_city),
            depart_at=ride.depart_at, expires_at=min(ride.depart_at, item.expires_at), terms_version=ride.terms_version,
        )
        for item, ride, owner in rows
        if item.status == "accepted" or crew.pending_for_invitee(session, item, ride, now)
    ]


@router.post("/rideshare/codriver/invitations/{invitation_id}/answer", response_model=AnswerOut)
def answer_invitation(
    invitation_id: UUID4, body: AnswerIn, response: Response, user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> AnswerOut:
    invitation = crew.answer(session, invitation_id.hex, user.id, accept=body.accept,
                             expected_terms_version=body.expected_terms_version)
    receipt = AnswerOut(invitation_id=invitation.id, status=invitation.status)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return receipt
