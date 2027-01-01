from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Description = Annotated[str, StringConstraints(pattern=r"\S")]

LicensePlate = Annotated[str, StringConstraints(pattern=r"^[0-9]{7,8}$")]


class LookupRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    license_plate: LicensePlate


class Vehicle(BaseModel):
    # Ignore new upstream fields rather than forwarding them to Encore.
    model_config = ConfigDict(strict=True, extra="ignore")

    license_plate: LicensePlate
    manufacturer: Description
    model: Description
    year: int = Field(ge=1886)
    color: Description

    @field_validator("year")
    @classmethod
    def check_model_year(cls, year: int) -> int:
        # Next year's models may already be on sale.
        if year > datetime.now(UTC).year + 1:
            raise ValueError("Unexpected future model year")
        return year


class LookupSuccess(BaseModel):
    model_config = ConfigDict(strict=True)

    success: Literal[True]
    data: Vehicle

    @field_validator("success", mode="before")
    @classmethod
    def require_true(cls, value: object) -> Literal[True]:
        # Literal equality alone can accept the integer 1.
        if value is not True:
            raise ValueError("Expected boolean true")
        return True


class ErrorCode(StrEnum):
    UNAUTHORIZED = "UNAUTHORIZED"
    INVALID_REQUEST = "INVALID_REQUEST"
    INVALID_PLATE = "INVALID_PLATE"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    REQUEST_TIMEOUT = "REQUEST_TIMEOUT"
    VEHICLE_NOT_FOUND = "VEHICLE_NOT_FOUND"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
    UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"


class ErrorDetail(BaseModel):
    code: ErrorCode
    retryable: bool


class LookupFailure(BaseModel):
    success: Literal[False] = False
    error: ErrorDetail


class LookupError(Exception):
    def __init__(self, status_code: int, code: ErrorCode, *, retryable: bool = False) -> None:
        super().__init__(code.value)
        self.status_code = status_code
        self.code = code
        self.retryable = retryable
        self.request_id: str | None = None

    def response(self) -> LookupFailure:
        return LookupFailure(error=ErrorDetail(code=self.code, retryable=self.retryable))
