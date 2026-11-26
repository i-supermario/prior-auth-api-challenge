def test_health_echoes_request_id(client):
    r = client.get("/v1/health", headers={"X-Request-ID": "abc123"})
    assert r.status_code == 200 and r.headers["X-Request-ID"] == "abc123"


def test_generates_request_id(client):
    assert len(client.get("/v1/health").headers["X-Request-ID"]) == 32


def test_unknown_route_is_problem_json(client):
    r = client.get("/v1/nope")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["request_id"] == r.headers["X-Request-ID"]


def test_pydantic_list_index_renders_as_brackets():
    from app.errors import field_errors_from_pydantic

    [error] = field_errors_from_pydantic(
        [{"loc": ("body", "procedures", 0, "units"), "msg": "bad"}]
    )
    assert error.field == "procedures[0].units" and error.code == "INVALID_FIELD"


def test_jwt_secret_is_required(monkeypatch):
    import pytest
    from pydantic import ValidationError

    from app.config import Settings

    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValidationError):
        Settings()


def test_unhandled_error_logs_request_id_and_type_only(caplog):
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app()

    @app.get("/v1/boom")
    def boom():
        raise RuntimeError("member mem_alice secret")

    client = TestClient(app, raise_server_exceptions=False)
    with caplog.at_level("INFO", logger="priorauth"):
        r = client.get("/v1/boom", headers={"X-Request-ID": "req-boom"})
    assert r.status_code == 500 and r.json()["request_id"] == "req-boom"
    assert "request_id=req-boom unhandled=RuntimeError" in caplog.messages
    assert not any("mem_alice" in m for m in caplog.messages)
