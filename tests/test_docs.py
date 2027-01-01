import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import ErrorCode, LookupFailure, LookupRequest, LookupSuccess


@pytest.mark.parametrize("path", ["/docs", "/swagger", "/redoc"])
def test_public_reference_links_to_schema(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VEHICLE_LOOKUP_TOKEN", raising=False)
    with TestClient(create_app()) as client:
        response = client.get(path)
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        assert "/openapi.json" in response.text
        if path == "/docs":
            assert 'href="/swagger"' in response.text
            assert "<script" not in response.text
            assert '"license_plate": "12345678"' in response.text
            assert all(code.value in response.text for code in ErrorCode)
        assert client.post("/vehicle-info").status_code == 503


def test_contract_is_public_but_lookup_requires_bearer(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "private_test_token_" + "x" * 32
    monkeypatch.setenv("VEHICLE_LOOKUP_TOKEN", secret)
    with TestClient(create_app()) as client:
        response = client.get("/openapi.json")
        assert response.status_code == 200
        assert secret not in response.text
        spec = response.json()
        operation = spec["paths"]["/vehicle-info"]["post"]
        auth = spec["components"]["securitySchemes"]["HTTPBearer"]
        assert auth["type"] == "http" and auth["scheme"] == "bearer"
        assert operation["security"] == [{"HTTPBearer": []}]
        body = operation["requestBody"]
        assert body["required"] is True
        media = body["content"]["application/json"]
        assert media["schema"] == LookupRequest.model_json_schema()
        request = LookupRequest.model_validate(media["example"])
        assert client.post("/vehicle-info", json=request.model_dump()).status_code == 401

    responses = operation["responses"]
    assert set(responses) == {"200", "400", "401", "404", "408", "413", "415", "502", "503", "504"}
    success = responses.pop("200")["content"]["application/json"]
    assert success["schema"]["$ref"] == "#/components/schemas/LookupSuccess"
    assert (
        LookupSuccess.model_validate(success["example"]).data.license_plate == request.license_plate
    )
    documented = set()
    for error in responses.values():
        media = error["content"]["application/json"]
        assert media["schema"]["$ref"] == "#/components/schemas/LookupFailure"
        for example in media["examples"].values():
            documented.add(LookupFailure.model_validate(example["value"]).error.code)
    assert documented == set(ErrorCode)
