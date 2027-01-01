"""OpenAPI metadata for the manually streamed request and custom error responses."""

from typing import Any

from app.models import ErrorCode, LookupError, LookupFailure, LookupRequest
from app.security import MAX_REQUEST_BYTES

DESCRIPTION = """Look up a vehicle by plate for insurance onboarding.

The reference is public. **Vehicle lookup requires a bearer token.** In Swagger UI,
select **Authorize**, enter a temporary reviewer token without the `Bearer` prefix,
then use **Try it out**. This dialog does not issue tokens. Never enter the agent key.
Use synthetic plates only. Never include customer contact details or credentials in the body.
"""

# Declare the body for documentation only. FastAPI must not buffer or validate it before auth.
REQUEST_BODY = {
    "required": True,
    "description": f"Uncompressed JSON, at most {MAX_REQUEST_BYTES} bytes. Preserve leading zeros.",
    "content": {
        "application/json": {
            "schema": LookupRequest.model_json_schema(),
            "example": {"license_plate": "12345678"},
        }
    },
}


def error_response(description: str, *errors: LookupError) -> dict[str, Any]:
    examples = {
        error.code.value: {"value": error.response().model_dump(mode="json")} for error in errors
    }
    return {
        "description": description,
        "model": LookupFailure,
        "content": {"application/json": {"examples": examples}},
    }


RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "Vehicle found. Confirm the details with the caller.",
        "content": {
            "application/json": {
                "example": {
                    "success": True,
                    "data": {
                        "license_plate": "12345678",
                        "manufacturer": "Toyota",
                        "model": "Corolla",
                        "year": 2020,
                        "color": "White",
                    },
                }
            }
        },
    },
    400: error_response(
        "Correct the request shape or plate before resubmitting.",
        LookupError(400, ErrorCode.INVALID_REQUEST),
        LookupError(400, ErrorCode.INVALID_PLATE),
    ),
    401: error_response(
        "Missing, invalid or expired bearer token.", LookupError(401, ErrorCode.UNAUTHORIZED)
    ),
    404: error_response(
        "No vehicle matched. Confirm the plate with the caller.",
        LookupError(404, ErrorCode.VEHICLE_NOT_FOUND),
    ),
    408: error_response(
        "Request body timed out.", LookupError(408, ErrorCode.REQUEST_TIMEOUT, retryable=True)
    ),
    413: error_response(
        f"Body exceeds {MAX_REQUEST_BYTES} bytes.", LookupError(413, ErrorCode.PAYLOAD_TOO_LARGE)
    ),
    415: error_response(
        "Send uncompressed application/json.", LookupError(415, ErrorCode.UNSUPPORTED_MEDIA_TYPE)
    ),
    502: error_response(
        "Unexpected response from the vehicle service.", LookupError(502, ErrorCode.UPSTREAM_ERROR)
    ),
    503: error_response(
        "Vehicle service temporarily unavailable or wrapper configuration missing.",
        LookupError(503, ErrorCode.UPSTREAM_UNAVAILABLE, retryable=True),
        LookupError(503, ErrorCode.SERVICE_UNAVAILABLE),
    ),
    504: error_response(
        "Vehicle service timed out.", LookupError(504, ErrorCode.UPSTREAM_TIMEOUT, retryable=True)
    ),
}
