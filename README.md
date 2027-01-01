# Encore vehicle lookup API

[API reference](https://encore-api.go-tinker.com/docs) · [Swagger UI](https://encore-api.go-tinker.com/swagger) · [ReDoc](https://encore-api.go-tinker.com/redoc) · [OpenAPI](https://encore-api.go-tinker.com/openapi.json)

A stateless FastAPI service for an Encore insurance voice agent. It accepts a license plate, checks the response from a fixed vehicle service, and returns five vehicle fields or a structured error. It needs no database and receives no customer contact details.

## Integration with Encore

Encore handles speech, coverage choices and caller confirmation. The `lookup_vehicle` tool sends `POST https://encore-api.go-tinker.com/vehicle-info` with one text field. Keeping the plate as text preserves leading zeros. The agent can describe the vehicle in English even when the source returns Hebrew values; the API itself does not translate them.

The wrapper checks that the returned plate matches the request. It cannot tell whether speech recognition heard the caller correctly, so the agent confirms the plate and vehicle together. A missing vehicle calls for checking the digits; a temporary outage calls for offering a retry, not declaring the vehicle missing.

## Run locally

From the directory containing `pyproject.toml`, with [uv](https://docs.astral.sh/uv/) installed:

```sh
uv sync --locked
export VEHICLE_LOOKUP_TOKEN="$(uv run --locked python -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run --locked uvicorn app.main:app --host 127.0.0.1 --no-access-log
```

This generates a **local-only** token. Use a separately generated token for deployment and store it as a sensitive Vercel environment variable. Configure the matching credential privately in Encore; never put it in source, prompts, URLs, logs, or the recording. A missing or malformed server token disables the lookup route rather than making it public.

## Credential lifecycle

Both clients send `Authorization: Bearer <token>`. Neither Swagger nor the API issues credentials. Generate each token independently with `secrets.token_urlsafe(32)` and store it in the appropriate secret manager. Keep preview and production keys separate.

| Environment variable | Purpose |
| --- | --- |
| `VEHICLE_LOOKUP_TOKEN` | Required agent secret. Configure only in Vercel and the private Encore tool, never Swagger. |
| `VEHICLE_REVIEWER_TOKEN` | Optional, distinct sensitive value shared privately with the reviewer. |
| `VEHICLE_REVIEWER_EXPIRES_AT` | Required for reviewer access. UTC timestamp in `YYYY-MM-DDTHH:MM:SSZ` format. |

The reviewer has the same lookup permission as the agent but only until the configured deadline. Missing, malformed or expired reviewer configuration disables reviewer access. A missing or malformed agent key, or identical keys, disables both clients with 503. Logs identify the credential role (`agent` or `reviewer`), not the person using it.

The deadline is exclusive. Rotating a key does not require extending its deadline.

On Vercel, set both reviewer variables and **redeploy** to enable access. To revoke early, remove the reviewer secret and redeploy; verify the old token returns 401 and the agent still works. Check previously accessible deployment URLs too: earlier builds retain their configuration. Protect or remove those deployments if needed. Expiry itself is checked on every reviewer request and needs no redeploy. To rotate either key, replace only its secret, redeploy, and update the corresponding client.

## Public API documentation

With the server running, open the [vehicle lookup reference](http://127.0.0.1:8000/docs) for a self-contained overview, [Swagger UI](http://127.0.0.1:8000/swagger) for interactive examples, [ReDoc](http://127.0.0.1:8000/redoc) for a readable reference, or [OpenAPI JSON](http://127.0.0.1:8000/openapi.json) for tooling. The same paths apply on the deployed host. Only Swagger UI and ReDoc load external assets; the JSON contract is available directly.

Reviewers can inspect the contract without credentials. **Executing a lookup still requires a token.** In Swagger UI, choose **Authorize** and enter only a dedicated test token. A valid request makes a real upstream call. Use synthetic data and don't show credentials in recordings.

## API contract

`POST /vehicle-info`, with `Authorization: Bearer <token>` and `Content-Type: application/json`:

```json
{"license_plate":"12345678"}
```

The plate must contain 7 or 8 ASCII digits. Extra fields are rejected. A successful upstream response requires boolean `true`, a matching plate, nonblank descriptions and an integer model year from 1886 through next year. Unknown response fields are discarded. Example `200` response (illustrative English values):

```json
{
  "success": true,
  "data": {
    "license_plate": "12345678",
    "manufacturer": "Toyota",
    "model": "Corolla",
    "year": 2020,
    "color": "White"
  }
}
```

Application errors use `{"success":false,"error":{"code":"VEHICLE_NOT_FOUND","retryable":false}}`. `retryable` means a later retry may help; the wrapper itself never retries.

| HTTP | Application code | Meaning |
| --- | --- | --- |
| 400 | `INVALID_REQUEST`, `INVALID_PLATE` | Malformed JSON, wrong request shape, or bad plate |
| 401 | `UNAUTHORIZED` | Missing, invalid or expired client credential |
| 404 | `VEHICLE_NOT_FOUND` | Upstream returned no match |
| 408 | `REQUEST_TIMEOUT` | Couldn't read the request body in time |
| 413 | `PAYLOAD_TOO_LARGE` | Request body exceeds 512 bytes |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | Body is not uncompressed JSON |
| 502 | `UPSTREAM_ERROR` | Unexpected status or response (including upstream `422` after local validation) |
| 503 | `UPSTREAM_UNAVAILABLE`, `SERVICE_UNAVAILABLE` | Upstream could not serve the request, or server auth is not configured |
| 504 | `UPSTREAM_TIMEOUT` | Upstream deadline exceeded or upstream reported a gateway timeout |

Responses for attempted upstream lookups carry a generated `X-Request-ID` for correlation. The application emits one log line per lookup with ID, client role, duration and outcome; it does not log raw request or response data. The connect budget is 1.5 seconds and the whole upstream call is bounded at 3 seconds. The destination is fixed, redirects are disabled, upstream body reads are capped at 8 KiB, and lookup responses are not cacheable. Check HTTP status first: a hosting provider may return a different error body.

## Verify before deployment

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy app tests
uv run --locked pytest -q
uv export --locked --no-dev --no-emit-project --no-hashes --no-header --format requirements-txt \
  | uv run --locked pip-audit --disable-pip --no-deps -r /dev/stdin
```

Tests use a synthetic upstream through HTTPX's mock transport. They do not prove the service contract, Vercel logs, routing, cold-start behavior, or Encore behavior in a deployed environment.

## Deployment

Deploy the directory containing `vercel.json` and `app/main.py` as a Python 3.12 FastAPI project. Set the agent secret before deploying. Verify that documentation is public, unauthenticated requests return `401`, and a synthetic lookup works with a dedicated credential.

The hosted instance uses a [Vercel firewall rule](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting) configured separately from this repository: 50 requests per source IP per fixed 60-second window for `POST /vehicle-info`. Documentation is excluded. Shared callers can hit the same limit; handle `429` even if the response lacks `retryable`.
