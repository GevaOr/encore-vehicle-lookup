import json
from html import escape
from pathlib import Path
from string import Template
from typing import Any

from fastapi import FastAPI
from fastapi.responses import HTMLResponse


def example(value: object) -> str:
    return escape(json.dumps(value, indent=2), quote=False)


def error_row(status: str, response: dict[str, Any]) -> str:
    examples = response["content"]["application/json"]["examples"]
    blocks = "".join(f"<pre>{example(item['value'])}</pre>" for item in examples.values())
    return (
        f"<details><summary><code>{escape(status)}</code>"
        f"{escape(response['description'])}</summary>{blocks}</details>"
    )


def add_reference(app: FastAPI) -> None:
    template = Template(Path(__file__).with_name("reference.html").read_text(encoding="utf-8"))

    @app.get("/docs", include_in_schema=False)
    def reference() -> HTMLResponse:
        schema = app.openapi()
        path = "/vehicle-info"
        operation = schema["paths"][path]["post"]
        responses = operation["responses"]
        page = template.substitute(
            version=escape(schema["info"]["version"]),
            path=path,
            request=example(operation["requestBody"]["content"]["application/json"]["example"]),
            success=example(responses["200"]["content"]["application/json"]["example"]),
            errors="".join(
                error_row(status, response)
                for status, response in responses.items()
                if status != "200"
            ),
        )
        return HTMLResponse(
            page,
            headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                "frame-ancestors 'none'; base-uri 'none'",
            },
        )
