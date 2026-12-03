"""Existing scenarios submit a version captured with the displayed fixture state."""
from sqlmodel import Session

from app.db import engine
from app.models import RequestResponse, RideRequest
from app.routers.requests import _displayed_offer_version


def displayed_offer_body(response_id):
    with Session(engine) as session:
        response = session.get(RequestResponse, response_id)
        if response is None:
            return {}
        request = session.get(RideRequest, response.request_id)
        return {"offer_version": _displayed_offer_version(request, response)}


def accept_displayed_offer(client, response_id, auth):
    return client.post(
        f"/responses/{response_id}/accept", headers=auth, json=displayed_offer_body(response_id),
    )
