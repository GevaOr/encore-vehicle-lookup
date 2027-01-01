import asyncio
import os
import re
import secrets
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.requests import ClientDisconnect

from app.models import ErrorCode, LookupError

MAX_REQUEST_BYTES = 512
REQUEST_BODY_TIMEOUT_SECONDS = 2.0
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43,128}", re.ASCII)


bearer = HTTPBearer(
    auto_error=False, description="Enter the token only, without the Bearer prefix."
)


ClientRole = Literal["agent", "reviewer"]


def reviewer_access_active(now: datetime) -> bool:
    expiry = os.getenv("VEHICLE_REVIEWER_EXPIRES_AT", "")
    try:
        deadline = datetime.strptime(expiry, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return False
    return expiry == deadline.isoformat().replace("+00:00", "Z") and now < deadline


def require_bearer_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)],
) -> ClientRole:
    agent = os.getenv("VEHICLE_LOOKUP_TOKEN", "")
    reviewer = os.getenv("VEHICLE_REVIEWER_TOKEN", "")
    # A shared key would let the reviewer bypass expiration via the agent path.
    if not TOKEN_PATTERN.fullmatch(agent) or agent == reviewer:
        raise LookupError(503, ErrorCode.SERVICE_UNAVAILABLE)

    if (
        credentials is None
        or len(request.headers.getlist("authorization")) != 1
        or not TOKEN_PATTERN.fullmatch(credentials.credentials)
    ):
        raise LookupError(401, ErrorCode.UNAUTHORIZED)

    token = credentials.credentials
    if secrets.compare_digest(token, agent):
        return "agent"
    if (
        TOKEN_PATTERN.fullmatch(reviewer)
        and secrets.compare_digest(token, reviewer)
        and reviewer_access_active(datetime.now(UTC))
    ):
        return "reviewer"
    raise LookupError(401, ErrorCode.UNAUTHORIZED)


async def read_json_body(request: Request) -> bytes:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    encoding = request.headers.get("content-encoding", "identity").strip().lower()
    if media_type != "application/json" or encoding != "identity":
        raise LookupError(415, ErrorCode.UNSUPPORTED_MEDIA_TYPE)

    # Enforce the limit on actual bytes; Content-Length can be absent.
    body = bytearray()
    try:
        async with asyncio.timeout(REQUEST_BODY_TIMEOUT_SECONDS):
            async for chunk in request.stream():
                if len(chunk) > MAX_REQUEST_BYTES - len(body):
                    raise LookupError(413, ErrorCode.PAYLOAD_TOO_LARGE)
                body.extend(chunk)
    except TimeoutError:
        raise LookupError(408, ErrorCode.REQUEST_TIMEOUT, retryable=True) from None
    except ClientDisconnect:
        raise LookupError(400, ErrorCode.INVALID_REQUEST) from None
    return bytes(body)
