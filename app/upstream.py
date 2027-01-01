import asyncio

import httpx
from pydantic import ValidationError

from app.models import ErrorCode, LookupError, LookupRequest, LookupSuccess

UPSTREAM_URL = "https://insurance-webhook-945894769129.us-central1.run.app/vehicle-info"
LOOKUP_DEADLINE_SECONDS = 3.0
MAX_RESPONSE_BYTES = 8 * 1024


async def lookup_vehicle(
    request: LookupRequest, *, transport: httpx.AsyncBaseTransport | None = None
) -> LookupSuccess:
    try:
        # No retries or redirects: one bounded call to the exact assignment endpoint.
        async with (
            asyncio.timeout(LOOKUP_DEADLINE_SECONDS),
            httpx.AsyncClient(
                transport=transport,
                timeout=httpx.Timeout(LOOKUP_DEADLINE_SECONDS, connect=1.5),
                follow_redirects=False,
                trust_env=False,
            ) as client,
            client.stream(
                "POST",
                UPSTREAM_URL,
                json=request.model_dump(),
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            ) as response,
        ):
            check_status(response.status_code)
            if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                raise LookupError(502, ErrorCode.UPSTREAM_ERROR)

            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(chunk) > MAX_RESPONSE_BYTES - len(body):
                    raise LookupError(502, ErrorCode.UPSTREAM_ERROR)
                body.extend(chunk)

        result = LookupSuccess.model_validate_json(body)
        if result.data.license_plate != request.license_plate:
            raise LookupError(502, ErrorCode.UPSTREAM_ERROR)
        return result
    except (TimeoutError, httpx.TimeoutException):
        raise LookupError(504, ErrorCode.UPSTREAM_TIMEOUT, retryable=True) from None
    except (httpx.NetworkError, httpx.ProxyError):
        raise LookupError(503, ErrorCode.UPSTREAM_UNAVAILABLE, retryable=True) from None
    except (httpx.RequestError, ValidationError):
        raise LookupError(502, ErrorCode.UPSTREAM_ERROR) from None


def check_status(status_code: int) -> None:
    if status_code == 200:
        return
    if status_code == 400:
        raise LookupError(400, ErrorCode.INVALID_PLATE)
    if status_code == 404:
        raise LookupError(404, ErrorCode.VEHICLE_NOT_FOUND)
    if status_code == 504:
        raise LookupError(504, ErrorCode.UPSTREAM_TIMEOUT, retryable=True)
    if status_code == 429 or status_code >= 500:
        raise LookupError(503, ErrorCode.UPSTREAM_UNAVAILABLE, retryable=True)
    # Other statuses (including upstream 422 after local validation) are integration failures.
    raise LookupError(502, ErrorCode.UPSTREAM_ERROR)
