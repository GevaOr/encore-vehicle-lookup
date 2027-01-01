import json
from time import perf_counter
from typing import Annotated
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.docs import DESCRIPTION, REQUEST_BODY, RESPONSES
from app.models import ErrorCode, LookupError, LookupRequest, LookupSuccess
from app.reference import add_reference
from app.security import ClientRole, read_json_body, require_bearer_token
from app.upstream import lookup_vehicle


def parse_lookup(body: bytes) -> LookupRequest:
    try:
        return LookupRequest.model_validate_json(body)
    except ValidationError as error:
        problems = error.errors(include_input=False, include_context=False, include_url=False)
        if len(problems) == 1 and problems[0]["loc"] == ("license_plate",):
            raise LookupError(400, ErrorCode.INVALID_PLATE) from None
        raise LookupError(400, ErrorCode.INVALID_REQUEST) from None


def create_app(*, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    application = FastAPI(
        title="Vehicle lookup API",
        version="0.1.0",
        description=DESCRIPTION,
        docs_url="/swagger",
        swagger_ui_oauth2_redirect_url=None,
        redirect_slashes=False,
        swagger_ui_parameters={"persistAuthorization": False, "validatorUrl": None},
    )

    @application.exception_handler(LookupError)
    async def lookup_error(_request: Request, exc: LookupError) -> JSONResponse:
        headers = {"Cache-Control": "no-store"}
        if exc.status_code == 401:
            headers["WWW-Authenticate"] = "Bearer"
        if exc.request_id is not None:
            headers["X-Request-ID"] = exc.request_id
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.response().model_dump(mode="json"),
            headers=headers,
        )

    @application.post(
        "/vehicle-info",
        tags=["Vehicles"],
        summary="Look up a vehicle by license plate",
        openapi_extra={"requestBody": REQUEST_BODY},
        responses=RESPONSES,
    )
    async def vehicle_info(
        request: Request,
        response: Response,
        client: Annotated[ClientRole, Depends(require_bearer_token)],
    ) -> LookupSuccess:
        """Send only the plate as a string of 7 or 8 ASCII digits.

        A lookup attempt returns an `X-Request-ID` for troubleshooting. The API never
        retries automatically. `retryable: true` means a later attempt may succeed.
        A timeout or service error does **not** mean the vehicle was not found.
        """
        lookup = parse_lookup(await read_json_body(request))

        lookup_id = uuid4().hex
        started_at = perf_counter()
        outcome = "UNEXPECTED_ERROR"
        try:
            result = await lookup_vehicle(lookup, transport=transport)
            outcome = "FOUND"
        except LookupError as exc:
            exc.request_id = lookup_id
            outcome = exc.code.value
            raise
        finally:
            # No request bodies, header values, plates, or raw upstream error text.
            print(
                json.dumps(
                    {
                        "event": "vehicle_lookup",
                        "client": client,
                        "request_id": lookup_id,
                        "outcome": outcome,
                        "duration_ms": round((perf_counter() - started_at) * 1000, 1),
                    }
                ),
                flush=True,
            )

        response.headers["X-Request-ID"] = lookup_id
        response.headers["Cache-Control"] = "no-store"
        return result

    add_reference(application)
    return application


app = create_app()
