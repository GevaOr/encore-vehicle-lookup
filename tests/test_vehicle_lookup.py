import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import NoReturn

import httpx
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from starlette.types import Message

from app import security, upstream
from app.main import create_app
from app.models import ErrorCode, LookupError

PLATE = "01234567"
TOKEN = "test_token_" + "x" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
REVIEWER = "synthetic_reviewer_" + "y" * 32
REVIEW_AUTH = {"Authorization": f"Bearer {REVIEWER}"}
FUTURE = "2099-01-01T00:00:00Z"
PAYLOAD = {"license_plate": PLATE}
VEHICLE = {
    "license_plate": PLATE,
    "manufacturer": "Toyota",
    "model": "Corolla",
    "year": 2020,
    "color": "White",
}


@pytest.fixture(autouse=True)
def lookup_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VEHICLE_LOOKUP_TOKEN", TOKEN)
    monkeypatch.delenv("VEHICLE_REVIEWER_TOKEN", raising=False)
    monkeypatch.delenv("VEHICLE_REVIEWER_EXPIRES_AT", raising=False)


def unexpected_upstream(_request: httpx.Request) -> NoReturn:
    pytest.fail("The upstream must not be called for a rejected request")


@pytest.fixture
def guarded_client() -> TestClient:
    return TestClient(create_app(transport=httpx.MockTransport(unexpected_upstream)))


def assert_error(response: httpx.Response, status: int, code: str, retryable: bool = False) -> None:
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"success": False, "error": {"code": code, "retryable": retryable}}


@pytest.mark.parametrize(("headers", "role"), [(AUTH, "agent"), (REVIEW_AUTH, "reviewer")])
def test_success_sends_only_plate_and_returns_allowed_fields(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, str],
    role: str,
) -> None:
    monkeypatch.setenv("VEHICLE_REVIEWER_TOKEN", REVIEWER)
    monkeypatch.setenv("VEHICLE_REVIEWER_EXPIRES_AT", FUTURE)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.method == "POST"
        assert str(request.url) == upstream.UPSTREAM_URL
        assert json.loads(request.content) == PAYLOAD
        assert "authorization" not in request.headers
        return httpx.Response(200, json={"success": True, "data": {**VEHICLE, "extra": "secret"}})

    client = TestClient(create_app(transport=httpx.MockTransport(handler)))
    response = client.post("/vehicle-info", json=PAYLOAD, headers=headers)

    assert len(calls) == 1
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"success": True, "data": VEHICLE}
    log = capsys.readouterr().out
    event = json.loads(log)
    assert event["request_id"] == response.headers["x-request-id"]
    assert event["outcome"] == "FOUND"
    assert event["client"] == role
    assert PLATE not in log and TOKEN not in log and REVIEWER not in log
    for path in ("/docs", "/openapi.json", "/swagger", "/redoc"):
        reference = client.get(path).text
        assert TOKEN not in reference and REVIEWER not in reference


@pytest.mark.parametrize(
    "expiry",
    [
        None,
        "invalid",
        "2099-01-01T00:00:00",
        "2000-01-01T00:00:00Z",
        "2099-1-01T00:00:00Z",
        "2099-01-01T0:00:00Z",
        "2099-02-29T00:00:00Z",
        "2099-01-01t00:00:00z",
    ],
)
def test_missing_invalid_or_expired_deadline_only_disables_reviewer(
    guarded_client: TestClient, monkeypatch: pytest.MonkeyPatch, expiry: str | None
) -> None:
    monkeypatch.setenv("VEHICLE_REVIEWER_TOKEN", REVIEWER)
    if expiry is not None:
        monkeypatch.setenv("VEHICLE_REVIEWER_EXPIRES_AT", expiry)
    result = guarded_client.post("/vehicle-info", json=PAYLOAD, headers=REVIEW_AUTH)
    assert_error(result, 401, "UNAUTHORIZED")
    # A validation error proves the agent passed authentication without a real lookup.
    assert_error(guarded_client.post("/vehicle-info", json={}, headers=AUTH), 400, "INVALID_PLATE")


def test_reviewer_expires_at_exact_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VEHICLE_REVIEWER_EXPIRES_AT", "2030-01-01T00:00:00Z")
    assert security.reviewer_access_active(datetime(2029, 12, 31, 23, 59, 59, tzinfo=UTC))
    assert not security.reviewer_access_active(datetime(2030, 1, 1, tzinfo=UTC))


def test_revoke_reviewer_without_rotating_agent(
    guarded_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEHICLE_REVIEWER_TOKEN", REVIEWER)
    monkeypatch.setenv("VEHICLE_REVIEWER_EXPIRES_AT", FUTURE)
    assert_error(
        guarded_client.post("/vehicle-info", json={}, headers=REVIEW_AUTH), 400, "INVALID_PLATE"
    )
    monkeypatch.delenv("VEHICLE_REVIEWER_TOKEN")
    assert_error(
        guarded_client.post("/vehicle-info", json=PAYLOAD, headers=REVIEW_AUTH), 401, "UNAUTHORIZED"
    )
    assert_error(guarded_client.post("/vehicle-info", json={}, headers=AUTH), 400, "INVALID_PLATE")


def test_identical_keys_fail_closed(
    guarded_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEHICLE_REVIEWER_TOKEN", TOKEN)
    assert_error(
        guarded_client.post("/vehicle-info", json=PAYLOAD, headers=AUTH), 503, "SERVICE_UNAVAILABLE"
    )


@pytest.mark.parametrize("header", [None, "Basic invalid", "Bearer wrong", "Bearer " + "z" * 43])
def test_rejects_missing_or_wrong_auth(guarded_client: TestClient, header: str | None) -> None:
    headers = {} if header is None else {"Authorization": header}
    result = guarded_client.post("/vehicle-info", content="not JSON", headers=headers)
    assert_error(result, 401, "UNAUTHORIZED")
    assert result.headers["www-authenticate"] == "Bearer"


def test_duplicate_authorization_is_rejected(guarded_client: TestClient) -> None:
    headers = [("Authorization", f"Bearer {TOKEN}")] * 2
    assert_error(
        guarded_client.post("/vehicle-info", json=PAYLOAD, headers=headers), 401, "UNAUTHORIZED"
    )


@pytest.mark.parametrize("setting", [None, "too-short"])
def test_auth_fails_closed(
    guarded_client: TestClient, monkeypatch: pytest.MonkeyPatch, setting: str | None
) -> None:
    if setting is None:
        monkeypatch.delenv("VEHICLE_LOOKUP_TOKEN")
    else:
        monkeypatch.setenv("VEHICLE_LOOKUP_TOKEN", setting)
    assert_error(
        guarded_client.post("/vehicle-info", json=PAYLOAD, headers=AUTH), 503, "SERVICE_UNAVAILABLE"
    )


@pytest.mark.parametrize(
    "value", [12345678, "123456", "123456789", "１２３４５６７", "1234567\n", None]
)
def test_rejects_invalid_plates(guarded_client: TestClient, value: object) -> None:
    result = guarded_client.post("/vehicle-info", json={"license_plate": value}, headers=AUTH)
    assert_error(result, 400, "INVALID_PLATE")


def test_rejects_extra_fields_and_malformed_json(guarded_client: TestClient) -> None:
    assert_error(
        guarded_client.post("/vehicle-info", json={**PAYLOAD, "name": "Synthetic"}, headers=AUTH),
        400,
        "INVALID_REQUEST",
    )
    assert_error(
        guarded_client.post(
            "/vehicle-info", content="{", headers={**AUTH, "Content-Type": "application/json"}
        ),
        400,
        "INVALID_REQUEST",
    )


def test_rejects_non_json_and_compressed_input(guarded_client: TestClient) -> None:
    assert_error(
        guarded_client.post("/vehicle-info", content="not JSON", headers=AUTH),
        415,
        "UNSUPPORTED_MEDIA_TYPE",
    )
    assert_error(
        guarded_client.post(
            "/vehicle-info", json=PAYLOAD, headers={**AUTH, "Content-Encoding": "gzip"}
        ),
        415,
        "UNSUPPORTED_MEDIA_TYPE",
    )


def json_request_scope() -> dict[str, object]:
    return {"type": "http", "headers": [(b"content-type", b"application/json")]}


def test_body_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    async def stalled() -> Message:
        await asyncio.Event().wait()
        raise AssertionError("Unexpected resume")

    monkeypatch.setattr(security, "REQUEST_BODY_TIMEOUT_SECONDS", 0.0)
    request = Request(json_request_scope(), receive=stalled)
    with pytest.raises(LookupError) as failure:
        asyncio.run(security.read_json_body(request))
    error = failure.value
    assert (error.status_code, error.code, error.retryable) == (
        408,
        ErrorCode.REQUEST_TIMEOUT,
        True,
    )


def test_disconnect_during_body() -> None:
    messages: Iterator[Message] = iter(
        [{"type": "http.request", "body": b"{", "more_body": True}, {"type": "http.disconnect"}]
    )

    async def receive() -> Message:
        return next(messages)

    request = Request(json_request_scope(), receive=receive)
    with pytest.raises(LookupError) as failure:
        asyncio.run(security.read_json_body(request))
    error = failure.value
    assert (error.status_code, error.code, error.retryable) == (
        400,
        ErrorCode.INVALID_REQUEST,
        False,
    )


def test_size_limit_without_content_length(guarded_client: TestClient) -> None:
    def chunks() -> Iterator[bytes]:
        yield b"x" * (security.MAX_REQUEST_BYTES // 2)
        yield b"x" * security.MAX_REQUEST_BYTES

    assert_error(
        guarded_client.post(
            "/vehicle-info", content=chunks(), headers={**AUTH, "Content-Type": "application/json"}
        ),
        413,
        "PAYLOAD_TOO_LARGE",
    )


@pytest.mark.parametrize(
    ("status", "expected", "code", "retryable"),
    [
        (301, 502, "UPSTREAM_ERROR", False),
        (400, 400, "INVALID_PLATE", False),
        (404, 404, "VEHICLE_NOT_FOUND", False),
        (422, 502, "UPSTREAM_ERROR", False),
        (429, 503, "UPSTREAM_UNAVAILABLE", True),
        (500, 503, "UPSTREAM_UNAVAILABLE", True),
        (504, 504, "UPSTREAM_TIMEOUT", True),
    ],
)
def test_upstream_status_mapping(status: int, expected: int, code: str, retryable: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == upstream.UPSTREAM_URL
        return httpx.Response(status, text="private upstream error", headers={"Location": "/other"})

    result = TestClient(create_app(transport=httpx.MockTransport(handler))).post(
        "/vehicle-info", json=PAYLOAD, headers=AUTH
    )
    assert_error(result, expected, code, retryable)
    assert result.headers["x-request-id"]


@pytest.mark.parametrize(
    "body",
    [
        b"no JSON",
        b"x" * (upstream.MAX_RESPONSE_BYTES + 1),
        json.dumps({"success": False, "data": VEHICLE}).encode(),
        json.dumps({"success": 1, "data": VEHICLE}).encode(),
        *[
            json.dumps({"success": True, "data": {**VEHICLE, field: " \t"}}).encode()
            for field in ("manufacturer", "model", "color")
        ],
        *[
            json.dumps({"success": True, "data": {**VEHICLE, "year": year}}).encode()
            for year in (0, 1885, datetime.now(UTC).year + 2)
        ],
        json.dumps({"success": True, "data": {**VEHICLE, "year": "2020"}}).encode(),
        json.dumps({"success": True, "data": {**VEHICLE, "license_plate": "9876543"}}).encode(),
    ],
)
def test_rejects_unusable_upstream_response(body: bytes) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    result = TestClient(create_app(transport=httpx.MockTransport(handler))).post(
        "/vehicle-info", json=PAYLOAD, headers=AUTH
    )
    assert_error(result, 502, "UPSTREAM_ERROR")


def test_connection_failure_is_not_not_found() -> None:
    def handler(request: httpx.Request) -> NoReturn:
        raise httpx.ConnectError("private error", request=request)

    result = TestClient(create_app(transport=httpx.MockTransport(handler))).post(
        "/vehicle-info", json=PAYLOAD, headers=AUTH
    )
    assert_error(result, 503, "UPSTREAM_UNAVAILABLE", True)


def test_deadline_bounds_even_a_slow_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upstream, "LOOKUP_DEADLINE_SECONDS", 0.01)

    async def handler(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json={"success": True, "data": VEHICLE})

    result = TestClient(create_app(transport=httpx.MockTransport(handler))).post(
        "/vehicle-info", json=PAYLOAD, headers=AUTH
    )
    assert_error(result, 504, "UPSTREAM_TIMEOUT", True)
