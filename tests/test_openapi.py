import ast
from pathlib import Path

from app.errors import ERROR_CODES

ROOT = Path(__file__).parent.parent
DOMAIN_ERRORS = {
    "DomainError",
    "ValidationFailed",
    "NotFound",
    "Forbidden",
    "Unauthenticated",
    "Conflict",
}


def _str(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _name(func) -> str | None:
    return func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)


def codes_used_in_app() -> set[str]:
    """String-literal error codes emitted anywhere under app/ (AST walk, not regex).

    Sources: `code="X"` keywords; the first argument of DomainError and its subclasses;
    the second argument of the local `error(field, code, message)` helpers; the third
    argument of `problem_response`; and the HTTP_STATUS_CODES table in main.py.
    """
    used: set[str] = set()
    for path in (ROOT / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                name = _name(node.func)
                used.update(v for kw in node.keywords if kw.arg == "code" and (v := _str(kw.value)))
                positions = {"error": 1, "problem_response": 3}
                if name in DOMAIN_ERRORS:
                    positions[name] = 0
                if name in positions and len(node.args) > positions[name]:
                    used.update(filter(None, [_str(node.args[positions[name]])]))
            elif isinstance(node, ast.Assign) and _name(node.targets[0]) == "HTTP_STATUS_CODES":
                used.update(_str(v) for v in node.value.values)
                used.add("HTTP_ERROR")  # the fallback in http_exception_handler
    return used


def test_every_route_documents_problem_responses(client):
    spec = client.get("/openapi.json").json()
    for path, operations in spec["paths"].items():
        if path == "/v1/health":
            continue
        for method, op in operations.items():
            problems = [
                status
                for status, resp in op["responses"].items()
                if status.startswith("4") and "application/problem+json" in resp.get("content", {})
            ]
            assert problems, f"{method.upper()} {path} documents no problem+json response"
            assert op.get("summary") and op.get("description"), f"{method.upper()} {path}"


def test_every_error_code_used_is_registered():
    used = codes_used_in_app()
    assert used - ERROR_CODES.keys() == set()
    assert ERROR_CODES.keys() - used == set(), "registered but never emitted"


def test_partner_guide_lists_every_error_code():
    guide = (ROOT / "docs" / "partner-guide.md").read_text()
    missing = [code for code in ERROR_CODES if f"`{code}`" not in guide]
    assert missing == []


def test_openapi_describes_submit_body_and_codes(client):
    spec = client.get("/openapi.json").json()
    assert spec["info"]["title"] == "Prior Authorization API" and spec["info"]["version"] == "1.0.0"
    assert "SubmissionIn" in spec["components"]["schemas"]
    body = spec["paths"]["/v1/provider/requests"]["post"]["requestBody"]
    assert "SubmissionIn" in str(body)
    assert all(code in spec["info"]["description"] for code in ERROR_CODES)
