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
