"""End-to-end REST, WebSocket, and dashboard tests for Rynlo Remote."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server.config import Settings
from server.main import create_app

TEST_TOKEN = "super-secret-rynlo-token-123456"


@pytest.fixture()
def client():
    settings = Settings(
        access_token=TEST_TOKEN,
        bind_host="127.0.0.1",
        adapter_mode="mock",
        db_path=":memory:",
    )
    app = create_app(settings=settings)
    with TestClient(app) as tc:
        yield tc


def test_dashboard_and_health(client: TestClient):
    assert client.get("/api/health").json() == {"status": "ok"}
    html = client.get("/")
    assert html.status_code == 200
    assert "Rynlo Remote" in html.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200


def test_auth_required_on_protected_endpoints(client: TestClient):
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/runs").status_code == 401
    assert client.post("/api/runs/start", json={"prompt": "hi"}).status_code == 401

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/ws/events"):
            pass
    assert exc_info.value.code == 4401

    # Query-string token must not be accepted (prevents token leakage in server logs)
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(f"/ws/events?token={TEST_TOKEN}"):
            pass
    assert exc_info.value.code == 4401


def test_bearer_guessing_is_rate_limited_and_cf_ip_isolated(client: TestClient):
    # TestClient peer is "testclient" (non-IP); verify Bearer failures trigger 429
    for _ in range(10):
        resp = client.get("/api/runs", headers={"Authorization": "Bearer wrong-guess"})
        assert resp.status_code == 401

    blocked = client.get("/api/runs", headers={"Authorization": f"Bearer {TEST_TOKEN}"})
    assert blocked.status_code == 429


def test_cf_connecting_ip_isolates_tunnel_clients():
    from types import SimpleNamespace
    from server.auth import get_client_ip

    req_a = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"cf-connecting-ip": "203.0.113.10"},
    )
    req_b = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"cf-connecting-ip": "203.0.113.20"},
    )
    req_bridge = SimpleNamespace(
        client=SimpleNamespace(host="172.18.0.2"),
        headers={"cf-connecting-ip": "203.0.113.99"},
    )
    req_ts = SimpleNamespace(
        client=SimpleNamespace(host="100.64.1.5"),
        headers={"cf-connecting-ip": "203.0.113.99"},
    )
    assert get_client_ip(req_a) == "203.0.113.10"
    assert get_client_ip(req_b) == "203.0.113.20"
    # Non-loopback peers must NOT be allowed to spoof CF-Connecting-IP
    assert get_client_ip(req_bridge) == "172.18.0.2"
    assert get_client_ip(req_ts) == "100.64.1.5"


def test_valid_session_cookie_not_blocked_by_login_failures(client: TestClient):
    assert client.post("/api/auth/login", json={"token": TEST_TOKEN}).status_code == 200
    for _ in range(10):
        client.get("/api/runs", headers={"Authorization": "Bearer bad-token"})
    # Valid session cookie remains usable even while IP is rate-limited for new logins
    assert client.get("/api/status").status_code == 200


def test_websocket_closes_when_session_expires():
    settings = Settings(
        access_token=TEST_TOKEN,
        bind_host="127.0.0.1",
        adapter_mode="mock",
        db_path=":memory:",
        session_ttl_seconds=1,
    )
    app = create_app(settings=settings)
    with TestClient(app) as tc:
        assert tc.post("/api/auth/login", json={"token": TEST_TOKEN}).status_code == 200
        with tc.websocket_connect("/ws/events") as ws:
            snap = ws.receive_json()
            assert snap["type"] == "snapshot"
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_text()
            assert exc_info.value.code == 4401


def test_login_cookie_and_websocket_stream(client: TestClient):
    bad = client.post("/api/auth/login", json={"token": "wrong-token"})
    assert bad.status_code == 401

    ok = client.post("/api/auth/login", json={"token": TEST_TOKEN})
    assert ok.status_code == 200
    assert ok.json() == {"authenticated": True}
    assert client.get("/api/auth/me").json() == {"authenticated": True}

    status_resp = client.get("/api/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["adapter"]["adapter"] == "mock"

    with client.websocket_connect("/ws/events") as ws:
        snapshot = ws.receive_json()
        assert snapshot["type"] == "snapshot"

        # Ingest an event via REST and verify real-time WS broadcast
        ingest = client.post(
            "/api/events",
            json={
                "run_id": "run_live_1",
                "event_type": "token",
                "model": "rynlo-8b",
                "token": "Hello ",
            },
        )
        assert ingest.status_code == 200

        frame = ws.receive_json()
        assert frame["type"] == "event"
        assert frame["run"]["run_id"] == "run_live_1"
        assert frame["run"]["output"] == "Hello "
        assert frame["run"]["token_count"] == 1

        ws.send_text("ping")
        assert ws.receive_json() == {"type": "pong"}

    # Verify history endpoint
    runs = client.get("/api/runs").json()["runs"]
    assert any(r["run_id"] == "run_live_1" for r in runs)

    detail = client.get("/api/runs/run_live_1").json()
    assert detail["run"]["output"] == "Hello "
    assert len(detail["events"]) == 1


def test_bearer_auth_and_run_controls(client: TestClient):
    headers = {"Authorization": f"Bearer {TEST_TOKEN}"}
    started = client.post(
        "/api/runs/start",
        headers=headers,
        json={"prompt": "test prompt", "model": "rynlo-8b"},
    )
    assert started.status_code == 200
    run_id = started.json()["run_id"]

    cancelled = client.post(f"/api/runs/{run_id}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["cancelled"] is True

    deleted = client.delete("/api/runs", headers=headers)
    assert deleted.status_code == 200


def test_store_pruning_preserves_active_runs():
    from server.models import EventType, LLMEvent
    from server.store import RunStore

    store = RunStore(":memory:", max_history_runs=10)
    try:
        store.record_event(
            LLMEvent(
                run_id="active_old",
                event_type=EventType.TOKEN,
                token="still running",
                timestamp="2026-01-01T00:00:00+00:00",
            )
        )
        for i in range(15):
            store.record_event(
                LLMEvent(
                    run_id=f"done_{i}",
                    event_type=EventType.COMPLETED,
                    output=f"out {i}",
                    timestamp=f"2026-01-02T00:00:{i:02d}+00:00",
                )
            )
        active = store.get_run("active_old")
        assert active is not None
        assert active.output == "still running"
    finally:
        store.close()


def test_pair_code_endpoint_and_easy_login_flow(client: TestClient):
    # Unauthenticated cannot mint pairing codes
    assert client.post("/api/auth/pair-code").status_code == 401

    # Authenticated session can mint a 6-digit pairing code
    resp = client.post("/api/auth/pair-code", headers={"Authorization": f"Bearer {TEST_TOKEN}"})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["code"]) == 6
    assert data["formatted_code"] == f"{data['code'][:3]}-{data['code'][3:]}"

    # A separate browser/phone can log in with the formatted 6-digit code
    login_resp = client.post("/api/auth/login", json={"token": data["formatted_code"]})
    assert login_resp.status_code == 200
    assert client.get("/api/auth/me").json()["authenticated"] is True

    # Reusing the same single-use pairing code fails
    reuse_resp = client.post("/api/auth/login", json={"token": data["code"]})
    assert reuse_resp.status_code == 401
