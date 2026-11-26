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
