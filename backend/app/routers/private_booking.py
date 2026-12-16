"""Keep private booking responses and their errors out of caches."""

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException


class PrivateBookingRoute(APIRoute):
    def get_route_handler(self):
        handle_request = super().get_route_handler()

        async def private_response(request: Request):
            try:
                response = await handle_request(request)
            except RequestValidationError as error:
                response = await request.app.exception_handlers[RequestValidationError](request, error)
            except HTTPException as error:
                error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
                raise
            response.headers["Cache-Control"] = "no-store"
            return response

        return private_response
